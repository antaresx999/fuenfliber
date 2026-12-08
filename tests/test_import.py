"""Etappe E2: Hochladen, Dubletten erkennen, einlesen, Dokumente ablegen, Rechte."""
import re
import time

import pytest
from fastapi.testclient import TestClient

from app import config, db
from app.main import app

from . import musterdateien as m
from .conftest import GERMAN, login
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, balance

pytestmark = pytest.mark.usefixtures("clean")

NOVEMBER = [("261103", "-84.35", "Einkauf Lebensmittel Muster"), ("261110", "-1.50", "Parkuhr Bahnhof"),
            ("261110", "-1.50", "Parkuhr Bahnhof"), ("261125", "6450", "Lohn November")]


def upload(c, *files, expect=303):
    """files: (Name, Inhalt). Gibt die Antwort zurück; nach einer einzigen guten Datei zeigt sie auf deren Import."""
    r = c.post("/import/hochladen", data={"csrf": c.csrf},
               files=[("files", (name, data, "application/octet-stream")) for name, data in files], follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def import_id(r):
    return int(re.fullmatch(r"/import/(\d+)", r.headers["location"]).group(1))


def confirm(c, imp, **data):
    return c.post("/import/{}".format(imp), data=dict(data, csrf=c.csrf, action="confirm"))


def counts(imp):
    with db.get() as conn:
        return dict(conn.execute("SELECT status, COUNT(*) FROM import_rows WHERE import_id=? GROUP BY status", (imp,)).fetchall())


def texts(account_id):
    with db.get() as conn:
        return [r[0] for r in conn.execute("SELECT text FROM transactions WHERE account_id=? ORDER BY booked_on, id", (account_id,))]


def documents():
    return sorted(str(p.relative_to(config.DOCS_DIR)) for p in config.DOCS_DIR.rglob("*") if p.is_file())


def test_auszug_einlesen(admin):
    acc = add_account(admin, iban="CH56 0483 5012 3456 7800 9")
    data = m.mt940(NOVEMBER)
    r = upload(admin, ("Auszug November.sta", data))
    imp = import_id(r)
    html = admin.get("/import/{}".format(imp)).text
    assert "MT940" in html and m.IBAN in html and "03.11.2026 – 25.11.2026" in html
    assert counts(imp) == {"new": 4} and "Neue Buchungen einlesen (4)" in html
    assert "Anfangssaldo des Auszugs übernehmen: CHF 1’000.00 am 30.11.2026" in html
    assert "Lohnkonto (CHF)\" selected" not in html and re.search(r'<option value="{}" selected>Lohnkonto'.format(acc), html)
    assert documents() == ["_eingang/{}".format(p.name) for p in (config.DOCS_DIR / "_eingang").iterdir()] and len(documents()) == 1
    assert balance(acc) == 0                                         # noch ist nichts gebucht

    html = confirm(admin, imp, take_opening="1").text
    assert "Eingelesen: 4 Buchungen" in html
    assert "stimmt mit dem der Bank überein" in html and "CHF 7’362.65" in html
    assert balance(acc) == 736265 and counts(imp) == {"imported": 4}
    assert texts(acc) == ["Einkauf Lebensmittel Muster", "Parkuhr Bahnhof", "Parkuhr Bahnhof", "Lohn November"]
    with db.get() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id")]
    assert {r["source"] for r in rows} == {"import"} and {r["import_id"] for r in rows} == {imp}
    assert [r["type"] for r in rows] == ["expense", "expense", "expense", "income"]
    # das Dokument liegt beim Konto, der Eingang ist leer
    assert documents() == ["konto-{}/2026/Auszug November.sta".format(acc)]
    r = admin.get("/import/{}/datei".format(imp))
    assert r.content == data and "attachment" in r.headers["content-disposition"]
    # Verlauf, Kachel, Herkunft an der Buchung
    assert "Auszug November.sta" in admin.get("/import").text and "Zuletzt eingelesen" in admin.get("/").text
    assert "Aus einer Bankdatei eingelesen" in admin.get("/haushalt/buchungen/{}".format(rows[0]["id"])).text
    # ein zweites Bestätigen ändert nichts
    assert "schon eingelesen" in confirm(admin, imp).text and balance(acc) == 736265


def test_dubletten(admin):
    acc = add_account(admin, iban=m.IBAN, opening_balance="1000")
    confirm(admin, import_id(upload(admin, ("november.sta", m.mt940(NOVEMBER)))))
    assert balance(acc) == 736265

    # dieselbe Datei noch einmal: alles schon vorhanden
    again = import_id(upload(admin, ("november.sta", m.mt940(NOVEMBER))))
    html = admin.get("/import/{}".format(again)).text
    assert counts(again) == {"duplicate": 4} and "schon einmal eingelesen" in html and "einlesen (0)" in html
    assert "Eingelesen: 0 Buchungen" in confirm(admin, again).text and balance(acc) == 736265

    # ein Auszug, der sich überschneidet: nur das Neue kommt dazu – auch die dritte gleiche Parkgebühr
    more = NOVEMBER + [("261110", "-1.50", "Parkuhr Bahnhof"), ("261128", "-42.50", "Pizzeria Beispiel")]
    third = import_id(upload(admin, ("november-ganz.sta", m.mt940(more))))
    assert counts(third) == {"duplicate": 4, "new": 2}
    confirm(admin, third)
    assert balance(acc) == 736265 - 150 - 4250 and texts(acc).count("Parkuhr Bahnhof") == 3
    assert documents() == ["konto-{}/2026/november-ganz.sta".format(acc), "konto-{}/2026/november.sta".format(acc)]

    # Eine Zeile, die als schon vorhanden gilt, lässt sich ausdrücklich doch einlesen (etwa eine vierte Parkgebühr,
    # die in einer anderen Datei steht als die ersten drei)
    fourth = import_id(upload(admin, ("nachtrag.sta", m.mt940([("261110", "-1.50", "Parkuhr Bahnhof")]))))
    assert counts(fourth) == {"duplicate": 1}
    with db.get() as conn:
        row = conn.execute("SELECT id FROM import_rows WHERE import_id=?", (fourth,)).fetchone()[0]
    confirm(admin, fourth, row=str(row))
    assert texts(acc).count("Parkuhr Bahnhof") == 4
    with db.get() as conn:
        conn.execute("DELETE FROM transactions WHERE id=(SELECT MAX(id) FROM transactions)")

    # gelöschte Buchung: Die Datei bringt sie wieder
    with db.get() as conn:
        conn.execute("DELETE FROM transactions WHERE text='Pizzeria Beispiel'")
    assert counts(import_id(upload(admin, ("november-ganz.sta", m.mt940(more))))) == {"duplicate": 5, "new": 1}


def test_nummer_der_bank_schlaegt_den_text(admin):
    acc = add_account(admin, iban=m.IBAN)
    entry = {"day": "2026-11-03", "amount": "-84.35", "name": "Lebensmittel Muster AG", "text": "Einkauf", "ref": "REF-1"}
    confirm(admin, import_id(upload(admin, ("a.xml", m.camt053([entry])))))
    # die Bank liefert dieselbe Buchung später mit anderem Text, aber derselben Nummer
    later = dict(entry, text="Einkauf vom 03.11.2026, Karte 1234")
    imp = import_id(upload(admin, ("b.xml", m.camt053([later, dict(entry, ref="REF-2", amount="-10.00")]))))
    assert counts(imp) == {"duplicate": 1, "new": 1}
    confirm(admin, imp)
    assert balance(acc) == -9435


def test_moegliche_dubletten(admin):
    acc = add_account(admin, iban=m.IBAN)
    add_tx(admin, acc, "84.35", counterparty="Migros (Kassenzettel)", booked_on="2026-11-02")       # von Hand erfasst
    imp = import_id(upload(admin, ("november.sta", m.mt940(NOVEMBER))))
    html = admin.get("/import/{}".format(imp)).text
    assert counts(imp) == {"possible": 1, "new": 3}
    assert "Ähnelt der Buchung vom 02.11.2026: Migros (Kassenzettel) (von Hand erfasst)" in html
    assert "trotzdem einlesen" in html and "einlesen (3)" in html
    assert html.index("Einkauf Lebensmittel Muster") < html.index("Parkuhr Bahnhof")       # was zu entscheiden ist, steht oben
    confirm(admin, imp)                                                # nicht angekreuzt: bleibt draussen
    assert counts(imp) == {"skipped": 1, "imported": 3} and texts(acc).count("Einkauf Lebensmittel Muster") == 0

    # beim nächsten Mal angekreuzt: wird eingelesen
    imp = import_id(upload(admin, ("november.sta", m.mt940(NOVEMBER))))
    with db.get() as conn:
        row = conn.execute("SELECT id FROM import_rows WHERE import_id=? AND status='possible'", (imp,)).fetchone()[0]
    confirm(admin, imp, row=str(row))
    assert counts(imp) == {"imported": 1, "duplicate": 3} and texts(acc).count("Einkauf Lebensmittel Muster") == 1


def test_anderes_format_aehnlicher_text(admin):
    acc = add_account(admin, iban=m.IBAN)
    # Umsätze des Tages (MT942) …
    confirm(admin, import_id(upload(admin, ("heute.mt942", m.mt942(
        [("-9.95", "Einkauf Dorfladen Musterwil", "03.12.2026, 18:35"), ("-5.70", "Einkauf Kantine Beispiel", "04.12.2026, 08:48")])))))
    # … und am Tag darauf wieder die Kantine zum selben Preis: im selben Format keine Dublette
    next_day = import_id(upload(admin, ("morgen.mt942", m.mt942([("-5.70", "Einkauf Kantine Beispiel", "05.12.2026, 08:51")], day="261208"))))
    assert counts(next_day) == {"new": 1}
    confirm(admin, next_day)
    # … später der Monatsauszug als camt: gleicher Betrag, naher Tag, ähnlicher Text -> mögliche Dublette
    entries = [{"day": "2026-12-07", "amount": "-9.95", "name": "Dorfladen Musterwil", "text": "Einkauf Dorfladen Musterwil 03.12.2026"},
               {"day": "2026-12-07", "amount": "-9.95", "name": "Buchhandlung Lesezeichen", "text": "Taschenbuch"}]
    imp = import_id(upload(admin, ("dezember.xml", m.camt053(entries))))
    with db.get() as conn:
        states = dict(conn.execute("SELECT counterparty, status FROM import_rows WHERE import_id=?", (imp,)).fetchall())
    assert states == {"Dorfladen Musterwil": "possible", "Buchhandlung Lesezeichen": "new"}
    assert balance(acc) == -995 - 570 - 570


def test_csv_ohne_kontonummer_und_falsche_waehrung(admin, make_user):
    chf, eur = add_account(admin), add_account(admin, "Eurokonto", currency="EUR")
    other = make_user("zweite", {"import": 2, "haushalt": 2})
    data = b"Datum;Text;Betrag;W\xe4hrung\n03.11.2026;Einkauf Muster;-84.35;EUR\n04.11.2026;Zins;0.125;EUR\n"
    imp = import_id(upload(admin, ("umsatz.csv", data)))
    html = admin.get("/import/{}".format(imp)).text
    assert "CSV" in html and "nennt keine Kontonummer" in html and "Neue Buchungen einlesen" not in html
    assert "Konto wählen" in admin.get("/import").text
    assert "wähle ein Konto" in confirm(admin, imp).text
    # solange kein Konto zugeordnet ist, sieht ihn nur, wer ihn hochgeladen hat
    assert other.get("/import/{}".format(imp)).status_code == 404 and "umsatz.csv" not in other.get("/import").text

    admin.post("/import/{}".format(imp), data={"csrf": admin.csrf, "action": "account", "account_id": str(chf)})
    html = admin.get("/import/{}".format(imp)).text
    assert "Die Datei ist in EUR, das Konto in CHF" in html and "Neue Buchungen einlesen" not in html
    assert "Die Datei ist in EUR, das Konto in CHF" in confirm(admin, imp).text and balance(chf) == 0
    assert other.get("/import/{}".format(imp)).status_code == 200            # das Konto ist gemeinsam

    admin.post("/import/{}".format(imp), data={"csrf": admin.csrf, "action": "account", "account_id": str(eur)})
    html = admin.get("/import/{}".format(imp)).text
    assert counts(imp) == {"new": 1, "error": 1} and "1 Zeilen haben einen Betrag, der nicht zur Währung" in html
    assert "Eingelesen: 1 Buchungen" in confirm(admin, imp).text
    assert balance(eur) == -8435 and counts(imp) == {"imported": 1, "skipped": 1}


def test_mehrere_dateien_auf_einmal(admin):
    acc = add_account(admin, iban=m.IBAN)
    euro = add_account(admin, "Giro", currency="EUR", iban="DE89 5005 0201 1234 5678 90")
    r = upload(admin, ("a.sta", m.mt940(NOVEMBER[:2])), ("b.xml", m.camt053(
        [{"day": "2026-11-05", "amount": "-20", "name": "Laden", "text": "x", "ref": "E1"}], iban=m.IBAN_EUR, currency="EUR")),
        ("auszug.pdf", b"%PDF-1.7 Inhalt"), ("leer.txt", b""),
        ("c.sta", m.mt940([("261111", "-2.00", "Parkhaus Zentrum"), NOVEMBER[3]])))
    assert r.headers["location"] == "/import"
    html = admin.get("/import").text
    assert "auszug.pdf: Das PDF lässt sich nicht lesen" in html and "leer.txt: Die Datei ist leer" in html
    assert all(name in html for name in ("a.sta", "b.xml", "c.sta")) and "Alle einlesen" in html
    html = admin.post("/import/alle", data={"csrf": admin.csrf}).text
    assert "Eingelesen: 3 Dateien, 5 Buchungen" in html
    assert balance(acc) == 736215 and balance(euro) == 98000        # 1000 − 84.35 − 1.50 − 2.00 + 6450; Euro: 1000 − 20
    assert "Bitte wähle mindestens eine Datei" in admin.post("/import/hochladen", data={"csrf": admin.csrf}).text


def test_alle_einlesen_laesst_strittiges_stehen(admin):
    acc = add_account(admin, iban=m.IBAN)
    add_tx(admin, acc, "84.35", booked_on="2026-11-03")
    upload(admin, ("a.sta", m.mt940(NOVEMBER[:1])), ("b.sta", m.mt940(NOVEMBER[3:])))
    assert "Eingelesen: 1 Dateien, 1 Buchungen" in admin.post("/import/alle", data={"csrf": admin.csrf}).text
    html = admin.get("/import").text
    assert "Zu prüfen" in html and html.count('href="/import/') >= 2


def test_verwerfen(admin):
    add_account(admin, iban=m.IBAN)
    imp = import_id(upload(admin, ("a.sta", m.mt940(NOVEMBER))))
    assert len(documents()) == 1
    r = admin.post("/import/{}".format(imp), data={"csrf": admin.csrf, "action": "discard"})
    assert "«a.sta» ist verworfen" in r.text and documents() == []
    assert admin.get("/import/{}".format(imp)).status_code == 404
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM import_rows").fetchone()[0] == 0


def test_rechte(admin, make_user):
    acc = add_account(admin, iban=m.IBAN)
    imp = import_id(upload(admin, ("a.sta", m.mt940(NOVEMBER))))
    reader, nobody = make_user("nurlesen", {"import": 1}), make_user("ohneimport", {"haushalt": 2})
    html = reader.get("/import").text
    assert "a.sta" in html and "Hochladen" not in html
    html = reader.get("/import/{}".format(imp)).text
    assert "Parkuhr Bahnhof" in html and "Neue Buchungen einlesen" not in html and "Verwerfen" not in html
    for c in (reader, nobody):
        assert upload(c, ("x.sta", m.mt940(NOVEMBER)), expect=403).status_code == 403
        for action in ("confirm", "discard", "account"):
            assert c.post("/import/{}".format(imp), data={"csrf": c.csrf, "action": action}).status_code == 403
        assert c.post("/import/alle", data={"csrf": c.csrf}).status_code == 403
    assert nobody.get("/import").status_code == 403 and nobody.get("/import/{}".format(imp)).status_code == 403
    assert nobody.get("/import/{}/datei".format(imp)).status_code == 403
    assert admin.post("/import/hochladen", files=[("files", ("x.sta", m.mt940(NOVEMBER)))]).status_code == 400    # ohne Token
    assert balance(acc) == 0 and counts(imp) == {"new": 4}


def test_private_konten_beim_import(admin, make_user):
    anna = make_user("annaimp", {"haushalt": 2, "import": 2})
    secret = add_account(anna, "Annas Konto", iban=m.IBAN, sharing="private")
    # Der Administrator lädt Annas Auszug hoch: Für ihn gibt es das Konto nicht – die Datei bleibt ohne Konto
    mine = import_id(upload(admin, ("anna.sta", m.mt940(NOVEMBER))))
    html = admin.get("/import/{}".format(mine)).text
    assert "Annas Konto" not in html and "nennt keine Kontonummer, die zu einem deiner Konten passt" in html
    r = admin.post("/import/{}".format(mine), data={"csrf": admin.csrf, "action": "account", "account_id": str(secret)})
    assert "wähle ein Konto" in r.text and balance(secret) == 0
    admin.post("/import/{}".format(mine), data={"csrf": admin.csrf, "action": "discard"})

    # Anna liest selbst ein: Import, Buchungen und Dokument sieht nur sie
    imp = import_id(upload(anna, ("anna.sta", m.mt940(NOVEMBER))))
    confirm(anna, imp, take_opening="1")
    assert balance(secret) == 736265 and "anna.sta" in anna.get("/import").text
    assert "anna.sta" not in admin.get("/import").text and "Zuletzt eingelesen" not in admin.get("/").text
    assert admin.get("/import/{}".format(imp)).status_code == 404
    assert admin.get("/import/{}/datei".format(imp)).status_code == 404
    assert anna.get("/import/{}/datei".format(imp)).status_code == 200


def test_grenze_fuer_die_dateigroesse(admin, monkeypatch):
    add_account(admin, iban=m.IBAN)
    monkeypatch.setattr(config, "UPLOAD_MAX_MB", 1)
    big = m.mt940([("261103", "-1.00", "Zeile {} ".format(i) + "x" * 60) for i in range(11000)])
    assert len(big) > 1024 * 1024
    r = upload(admin, ("gross.sta", big))
    assert "gross.sta: Die Datei ist grösser als 1 MB" in admin.get(r.headers["location"]).text and documents() == []


def test_grosse_datei_in_echter_groesse(admin):
    """Knapp unter der Grenze von 20 MB: 150’000 Buchungen hochladen, ansehen, einlesen, noch einmal hochladen."""
    acc = add_account(admin, iban=m.IBAN)
    rows = [("26{:02d}{:02d}".format(1 + i % 12, 1 + i % 28), "-{}.{:02d}".format(1 + i % 900, i % 100),
             "Buchung Nummer {} bei einem Laden mit recht langem Namen und Ort".format(i)) for i in range(150000)]
    data = m.mt940(rows, opening="99999999.00")
    assert 15 * 1024 * 1024 < len(data) < config.UPLOAD_MAX_MB * 1024 * 1024
    start = time.monotonic()
    imp = import_id(upload(admin, ("jahr.sta", data)))
    html = admin.get("/import/{}".format(imp)).text
    assert "Gezeigt sind 500 von 150000 Zeilen" in html and "einlesen (150000)" in html
    assert "Eingelesen: 150000 Buchungen" in confirm(admin, imp, take_opening="1").text
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id=?", (acc,)).fetchone()[0] == 150000
    assert "stimmt mit dem der Bank überein" in admin.get("/import/{}".format(imp)).text
    again = import_id(upload(admin, ("jahr.sta", data)))
    assert counts(again) == {"duplicate": 150000}
    assert admin.get("/haushalt/konten/{}".format(acc)).status_code == 200
    print("150’000 Buchungen: {:.1f} s".format(time.monotonic() - start))


# --------------------------------------------------------------------------- #
# Import zurücknehmen
# --------------------------------------------------------------------------- #

def undo(c, imp, **data):
    return c.post("/import/{}".format(imp), data=dict(data, csrf=c.csrf, action="undo"), follow_redirects=False)


def test_import_zuruecknehmen(admin):
    acc = add_account(admin, iban="CH56 0483 5012 3456 7800 9")
    add_tx(admin, acc, "15", counterparty="Von Hand erfasst", booked_on="2026-11-05")
    data = m.mt940(NOVEMBER)
    imp = import_id(upload(admin, ("Auszug November.sta", data)))
    # Solange der Import offen ist, gibt es nichts zurückzunehmen
    assert "Import zurücknehmen" not in admin.get("/import/{}".format(imp)).text
    r = undo(admin, imp, sure="1")
    assert "noch nicht eingelesen" in admin.get(r.headers["location"]).text
    confirm(admin, imp)
    assert len(texts(acc)) == 5
    # Eine Buchung daraus hat der Benutzer seither geändert, eine einzeln gelöscht
    with db.get() as conn:
        first, second = [r[0] for r in conn.execute("SELECT id FROM transactions WHERE import_id=? ORDER BY id LIMIT 2", (imp,))]
    admin.post("/haushalt/buchungen/{}".format(first), data={"csrf": admin.csrf, "account_id": str(acc), "amount": "84.35",
                                                             "direction": "out", "booked_on": "2026-11-03", "note": "geändert"})
    admin.post("/haushalt/buchungen/{}".format(second), data={"csrf": admin.csrf, "action": "delete"})
    html = admin.get("/import/{}".format(imp)).text
    assert "Import zurücknehmen" in html and "Ja, die Buchungen aus dieser Datei löschen (3)" in html

    # Ohne Häkchen passiert nichts
    r = undo(admin, imp)
    assert "Setze das Häkchen" in admin.get(r.headers["location"]).text and len(texts(acc)) == 4
    r = undo(admin, imp, sure="1")
    assert r.headers["location"] == "/import"
    html = admin.get("/import").text
    assert "«Auszug November.sta» ist zurückgenommen. Gelöschte Buchungen: 3." in html
    # Geblieben ist, was von Hand erfasst war; der Import ist weg, das Dokument liegt noch beim Konto
    with db.get() as conn:
        assert [r[0] for r in conn.execute("SELECT counterparty FROM transactions")] == ["Von Hand erfasst"]
        assert conn.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM import_rows").fetchone()[0] == 0
    assert admin.get("/import/{}".format(imp)).status_code == 404
    assert documents() == ["konto-{}/2026/Auszug November.sta".format(acc)]
    # Dieselbe Datei lässt sich danach wieder einlesen: alle Zeilen sind neu
    again = import_id(upload(admin, ("Auszug November.sta", data)))
    assert counts(again) == {"new": 4}
    assert "Eingelesen: 4 Buchungen" in confirm(admin, again).text and len(texts(acc)) == 5


def test_zuruecknehmen_laesst_andere_importe_und_meldet_den_anfangssaldo(admin):
    acc = add_account(admin, iban="CH56 0483 5012 3456 7800 9")
    first = import_id(upload(admin, ("November.sta", m.mt940(NOVEMBER))))
    confirm(admin, first, take_opening="1")
    second = import_id(upload(admin, ("Dezember.sta", m.mt940([("261202", "-20", "Blumen Muster")]))))
    confirm(admin, second)
    assert len(texts(acc)) == 5
    undo(admin, first, sure="1")
    assert texts(acc) == ["Blumen Muster"] and "Dezember.sta" in admin.get("/import").text
    # Der letzte Import: Das Konto ist danach leer, der übernommene Anfangssaldo steht noch
    r = undo(admin, second, sure="1")
    html = admin.get(r.headers["location"]).text
    assert "Gelöschte Buchungen: 1. «Lohnkonto» hat jetzt keine Buchungen mehr; der Anfangssaldo von CHF 1’000.00 gilt weiter." in html
    assert texts(acc) == [] and balance(acc) == 100000


def test_zuruecknehmen_rechte(admin, make_user):
    anna = make_user("annazurueck", {"haushalt": 2, "import": 2})
    reader, ben = make_user("lesezurueck", {"import": 1, "haushalt": 2}), make_user("benzurueck", {"haushalt": 2, "import": 2})
    shared = add_account(admin, iban="CH56 0483 5012 3456 7800 9")
    imp = import_id(upload(admin, ("Gemeinsam.sta", m.mt940(NOVEMBER))))
    confirm(admin, imp)
    # Nur lesen: kein Knopf, kein Zurücknehmen
    assert "Import zurücknehmen" not in reader.get("/import/{}".format(imp)).text
    assert undo(reader, imp, sure="1").status_code == 403 and len(texts(shared)) == 4
    # Der Import in ein privates Konto ist für andere nicht da – auch nicht für den Administrator
    secret = add_account(anna, "Annas Geheimkonto", sharing="private")
    private = import_id(upload(anna, ("Geheim.sta", m.mt940([("261104", "-50", "Juwelier Glanz")]))))
    anna.post("/import/{}".format(private), data={"csrf": anna.csrf, "action": "account", "account_id": str(secret)})
    confirm(anna, private)
    for c in (ben, admin):
        assert undo(c, private, sure="1").status_code == 404
    assert texts(secret) == ["Juwelier Glanz"]
    # Eine Buchung des gemeinsamen Imports, die Anna auf ihr privates Konto verschoben hat, bleibt für Ben unberührt
    with db.get() as conn:
        moved = conn.execute("SELECT id FROM transactions WHERE import_id=? ORDER BY id LIMIT 1", (imp,)).fetchone()[0]
    anna.post("/haushalt/buchungen/{}".format(moved), data={"csrf": anna.csrf, "account_id": str(secret), "amount": "84.35",
                                                            "direction": "out", "booked_on": "2026-11-03"})
    assert "Ja, die Buchungen aus dieser Datei löschen (3)" in ben.get("/import/{}".format(imp)).text
    assert undo(ben, imp, sure="1").status_code == 303
    assert texts(shared) == [] and len(texts(secret)) == 2
    with db.get() as conn:
        assert conn.execute("SELECT import_id FROM transactions WHERE id=?", (moved,)).fetchone()[0] is None


def test_kontoinhaber_aus_camt(admin):
    acc = add_account(admin, iban="CH56 0483 5012 3456 7800 9")
    entry = [dict(day="2026-11-03", amount="-20", name="Kiosk", text="Zeitung")]
    imp = import_id(upload(admin, ("november.xml", m.camt053(entry, owner="Anna  Muster und Ben Muster"))))
    assert "· Anna Muster und Ben Muster" in admin.get("/import/{}".format(imp)).text
    assert raw_holder(acc) == ""                     # erst das Einlesen trägt ihn ein
    confirm(admin, imp)
    assert raw_holder(acc) == "Anna Muster und Ben Muster"
    assert "Anna Muster und Ben Muster" in admin.get("/haushalt").text
    # Was beim Konto steht, bleibt: Ein späterer Auszug überschreibt es nicht
    admin.post("/haushalt/konten/{}/bearbeiten".format(acc), data={"csrf": admin.csrf, "name": "Lohnkonto", "kind": "bank",
               "currency": "CHF", "iban": "CH56 0483 5012 3456 7800 9", "holder": "Familie"})
    entry = [dict(day="2026-12-03", amount="-30", name="Markt", text="Gemüse")]
    confirm(admin, import_id(upload(admin, ("dezember.xml", m.camt053(entry, owner="Jemand Anderes", day="2026-12-31")))))
    assert raw_holder(acc) == "Familie"
    # Formate ohne Kontoinhaber lassen das Feld leer
    other = add_account(admin, "Zweitkonto", iban="CH93 0076 2011 6238 5295 7")
    imp = import_id(upload(admin, ("a.sta", m.mt940(NOVEMBER, iban="CH9300762011623852957"))))
    confirm(admin, imp)
    assert raw_holder(other) == ""


def raw_holder(account_id):
    with db.get() as conn:
        return conn.execute("SELECT holder FROM accounts WHERE id=?", (account_id,)).fetchone()[0]
