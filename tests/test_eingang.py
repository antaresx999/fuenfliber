"""Etappe E5: der Eingangsordner – was dort abgelegt wird, liest Fünfliber von selbst ein."""
import os
import time

import pytest

from app import config, db, inbox, llm

from . import musterdateien as m
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, balance
from .test_import import NOVEMBER, confirm, counts, documents, import_id, upload

pytestmark = pytest.mark.usefixtures("clean")


def drop(name, data, age=60):
    """Legt eine Datei in den Eingang, als läge sie dort schon ``age`` Sekunden."""
    path = config.INBOX_DIR / name
    path.write_bytes(data)
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def run():
    """Zwei Durchgänge: Im ersten merkt sich der Eingang die Datei, im zweiten liest er sie (wenn sie unverändert ist)."""
    inbox._seen.clear()
    inbox.scan()
    return inbox.scan()


def imports():
    with db.get() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM imports ORDER BY id")]


def test_auszug_wird_von_selbst_eingelesen(admin, monkeypatch):
    acc = add_account(admin, iban=m.IBAN)
    asked = []
    monkeypatch.setattr(llm, "start_in_background", lambda tenant_ids: asked.append(tenant_ids))
    path = drop("november.sta", m.mt940(NOVEMBER))
    assert "Im Eingang warten Dateien: 1" in admin.get("/import").text
    assert run() == 1
    assert not path.exists() and inbox.waiting() == []                      # aus der Freigabe verschwunden
    imp, = imports()
    assert (imp["status"], imp["account_id"], imp["user_id"]) == ("done", acc, None)
    assert balance(acc) == 736265 and documents() == ["konto-{}/2026/november.sta".format(acc)]
    with db.get() as conn:
        assert {tuple(r) for r in conn.execute("SELECT source, created_by FROM transactions")} == {("import", None)}
    assert asked == [[1]]                    # danach geht Unbekanntes ans Sprachmodell – für den Mandanten des Kontos
    html = admin.get("/import").text
    assert "november.sta" in html and "Eingangsordner" in html and "warten Dateien" not in html
    # dieselbe Datei noch einmal: alles schon vorhanden, es wird nichts doppelt gebucht
    drop("november.sta", m.mt940(NOVEMBER))
    assert run() == 1 and balance(acc) == 736265 and counts(imports()[-1]["id"]) == {"duplicate": 4}


def test_was_noch_kopiert_wird_bleibt_liegen(admin):
    add_account(admin, iban=m.IBAN)
    path = drop("gross.sta", m.mt940(NOVEMBER), age=2)          # eben erst geschrieben
    assert run() == 0 and path.exists()
    path.write_bytes(m.mt940(NOVEMBER[:1]))                     # ändert sich noch
    os.utime(path, (time.time() - 60, time.time() - 60))
    assert inbox.scan() == 0 and path.exists()                  # geändert seit dem letzten Durchgang: abwarten
    assert inbox.scan() == 1 and not path.exists()
    # Hilfsdateien von Finder und Explorer und Unterordner liest der Eingang nicht (frische bleiben auch liegen)
    for name in (".DS_Store", "~$auszug.sta", "Thumbs.db", "._november.sta"):
        drop(name, b"x")
    (config.INBOX_DIR / "ordner").mkdir()
    assert run() == 0 and len(list(config.INBOX_DIR.iterdir())) == 5 and len(imports()) == 1


def test_ohne_passendes_konto_bleibt_es_zu_pruefen(admin, make_user):
    other = make_user("zweiteeingang", {"import": 2, "haushalt": 2})
    acc = add_account(admin)                                    # ohne IBAN
    drop("november.sta", m.mt940(NOVEMBER))
    assert run() == 1
    imp, = imports()
    assert (imp["status"], imp["account_id"], imp["user_id"]) == ("pending", None, None) and balance(acc) == 0
    assert documents() and documents()[0].startswith("_eingang/")
    # was aus dem Eingang kommt, hat keinen Absender: Alle mit Recht am Import sehen es und können es zuordnen
    for c in (admin, other):
        assert "november.sta" in c.get("/import").text and c.get("/import/{}".format(imp["id"])).status_code == 200
    other.post("/import/{}".format(imp["id"]), data={"csrf": other.csrf, "action": "account", "account_id": str(acc)})
    assert "Eingelesen: 4 Buchungen" in confirm(other, imp["id"]).text and balance(acc) == 636265


def test_mögliche_dubletten_bleiben_zu_pruefen(admin):
    acc = add_account(admin, iban=m.IBAN)
    add_tx(admin, acc, "84.35", booked_on="2026-11-03")
    drop("november.sta", m.mt940(NOVEMBER))
    run()
    imp, = imports()
    assert imp["status"] == "pending" and counts(imp["id"]) == {"possible": 1, "new": 3} and balance(acc) == -8435


def test_private_konten_bedient_der_eingang_nicht(admin, make_user):
    anna = make_user("annaeingang", {"haushalt": 2, "import": 2})
    secret = add_account(anna, "Annas Konto", iban=m.IBAN, sharing="private")
    drop("november.sta", m.mt940(NOVEMBER))
    run()
    imp, = imports()
    assert (imp["status"], imp["account_id"]) == ("pending", None) and balance(secret) == 0
    # Anna kann den Auszug ihrem privaten Konto zuordnen; danach sieht ihn nur noch sie
    anna.post("/import/{}".format(imp["id"]), data={"csrf": anna.csrf, "action": "account", "account_id": str(secret)})
    confirm(anna, imp["id"], take_opening="1")
    assert balance(secret) == 736265 and admin.get("/import/{}".format(imp["id"])).status_code == 404


def test_unlesbares_landet_im_ordner_fehler(admin, monkeypatch):
    add_account(admin, iban=m.IBAN)
    drop("notizen.txt", b"irgendein Text ohne Tabelle")
    drop("scan.pdf", m.pdf([[]]))
    monkeypatch.setattr(config, "UPLOAD_MAX_MB", 1)
    drop("riesig.sta", b":20:X\r\n" + b"x" * (1024 * 1024 + 10))
    assert run() == 0 and inbox.waiting() == [] and imports() == []
    failed = {f["name"]: f["reason"] for f in inbox.failures()}
    assert set(failed) == {"notizen.txt", "scan.pdf", "riesig.sta"}
    assert "Format nicht erkannt" in failed["notizen.txt"] and "keinen Text" in failed["scan.pdf"] and "grösser als 1 MB" in failed["riesig.sta"]
    assert (config.INBOX_DIR / "fehler" / "scan.pdf.grund.txt").read_text().startswith("Das PDF enthält keinen Text")
    html = admin.get("/import").text
    assert "liessen sich nicht lesen" in html and "notizen.txt" in html and "Format nicht erkannt" in html
    # dieselbe Datei nochmals: Die frühere bleibt liegen, die neue bekommt einen eigenen Namen
    drop("notizen.txt", b"wieder nichts")
    run()
    assert len([f for f in inbox.failures() if f["name"].endswith("notizen.txt")]) == 2


def test_pdf_ueber_den_eingang_und_konten_je_waehrung(admin):
    """Yuh führt unter einer IBAN je Währung ein Konto: Die Währung entscheidet, wohin ein Abschnitt gehört."""
    chf = add_account(admin, "Yuh CHF", iban="CH56 0483 5012 3456 7800 9")
    eur = add_account(admin, "Yuh EUR", iban="CH56 0483 5012 3456 7800 9", currency="EUR")
    karte = add_account(admin, "Kreditkarte", kind="card", iban="1001 0000 123")
    drop("yuh.pdf", m.pdf(m.YUH))
    drop("swisscard.pdf", m.pdf(m.SWISSCARD))
    assert run() == 3                                             # zwei Abschnitte von Yuh, eine Kartenrechnung
    assert [(i["format"], i["status"]) for i in imports()] == [("pdf_swisscard", "done"), ("pdf_yuh", "done"), ("pdf_yuh", "done")]
    assert (balance(chf), balance(eur), balance(karte)) == (35000, 17000, -120910)
    assert documents() == sorted(["konto-{}/2025/swisscard.pdf".format(karte), "konto-{}/2026/yuh.pdf".format(chf),
                                  "konto-{}/2026/yuh.pdf".format(eur)])
    html = admin.get("/import/{}".format(imports()[1]["id"])).text
    assert "PDF · Yuh" in html and "schliesst das Sparguthaben ein" in html and "stimmt mit dem der Bank überein" in html
    # über die Weboberfläche geht dasselbe PDF genauso – und ist dann schon vorhanden
    again = import_id(upload(admin, ("karte.pdf", m.pdf(m.SWISSCARD))))
    assert counts(again) == {"duplicate": 9}


def test_hilfsdateien_des_finders_werden_weggeraeumt(admin):
    add_account(admin, iban=m.IBAN)
    box = config.INBOX_DIR
    drop("november.sta", m.mt940(NOVEMBER), age=600)
    for name in (".DS_Store", "._.DS_Store", "._november.sta", "._laengst-eingelesen.xml", ".eigene-notiz", "Thumbs.db"):
        drop(name, b"x", age=600)
    drop("._eben-kopiert.xml", b"x", age=5)
    (box / "._ordner").mkdir()
    # Erster Durchgang: «.DS_Store» und verwaiste Begleitdateien gehen; wer noch eine Datei begleitet, bleibt
    inbox._seen.clear()
    inbox.scan()
    left = sorted(p.name for p in box.iterdir() if p.name != inbox.FAILED)
    assert left == ["._.DS_Store", "._eben-kopiert.xml", "._november.sta", "._ordner", ".eigene-notiz", "Thumbs.db", "november.sta"]
    # Zweiter Durchgang: Der Auszug wird eingelesen …
    assert inbox.scan() == 1 and not (box / "november.sta").exists()
    # … und im nächsten sind auch seine Begleitdatei und die von «.DS_Store» weg. Unbekanntes bleibt.
    assert inbox.tidy() == 1 and inbox.tidy() == 0
    left = sorted(p.name for p in box.iterdir() if p.name != inbox.FAILED)
    assert left == ["._eben-kopiert.xml", "._ordner", ".eigene-notiz", "Thumbs.db"]
    assert len(imports()) == 1
    # Aufräumen fürs nächste Mal
    (box / "._ordner").rmdir()
    for name in left:
        (box / name).unlink(missing_ok=True)
