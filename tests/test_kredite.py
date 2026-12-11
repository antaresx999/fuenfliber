"""Etappe E7: Kredite – Zins und Tilgung aus den Buchungen, Restschuld, Sichtbarkeit."""
from datetime import date

import pytest

from app import db, loans

from . import musterdateien as m
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx
from .test_import import confirm, import_id, upload

pytestmark = pytest.mark.usefixtures("clean")


def loan(**kw):
    base = {"name": "Kredit", "amount": "10000", "start_on": "2026-01-01"}
    base.update(kw)
    with db.get() as conn:
        return loans.save(conn, base, 1)


def view(today="2026-03-10", user=1):
    with db.get() as conn:
        return {entry["name"]: entry for entry in loans.overview(conn, user, today)}


def pay(c, account, amount, day, counterparty="Kreditbank AG", **kw):
    add_tx(c, account, amount, type="loan", counterparty=counterparty, booked_on=day, **kw)


def test_zinstage_wie_die_bank():
    d = date.fromisoformat
    assert loans.days360(d("2026-01-01"), d("2026-02-01")) == 30
    assert loans.days360(d("2026-01-31"), d("2026-02-28")) == 28 and loans.days360(d("2026-02-28"), d("2026-03-31")) == 32
    assert loans.days360(d("2025-12-31"), d("2026-03-31")) == 90 and loans.days360(d("2025-03-15"), d("2026-03-15")) == 360
    assert loans.days360(d("2026-03-15"), d("2026-03-01")) == 0                  # rückwärts gibt es keinen Zins


def test_ratenkredit_teilt_in_zins_und_tilgung(admin):
    konto = add_account(admin)
    loan(name="Auto", rate="6", instalment="500", pattern="Kreditbank")
    pay(admin, konto, "500", "2026-02-01")          # 30 Tage auf 10'000 zu 6 %: 50.00 Zins, 450.00 Tilgung
    pay(admin, konto, "500", "2026-03-01")          # 30 Tage auf 9'550: 47.75 Zins, 452.25 Tilgung
    pay(admin, konto, "500", "2025-12-15")          # vor dem Beginn
    pay(admin, konto, "80", "2026-02-10", counterparty="Bäckerei Korn")
    add_tx(admin, konto, "10000", direction="in", type="loan", counterparty="Kreditbank AG", booked_on="2026-01-02")   # die Auszahlung
    auto = view()["Auto"]
    assert [(r["day"], r["interest"], r["principal"], r["remaining"]) for r in auto["rows"]] == [
        ("2026-02-01", 5000, 45000, 955000), ("2026-03-01", 4775, 45225, 909775)]
    assert (auto["remaining"], auto["repaid"], auto["interest"], auto["percent"], auto["state"]) == (909775, 90225, 9775, 9, "open")
    assert auto["paid_year"] == 100000 and view("2027-01-05")["Auto"]["paid_year"] == 0


def test_hypothek_zahlt_nur_zins(admin):
    konto = add_account(admin)
    loan(name="Haus", kind="mortgage", amount="500000", rate="1.5", start_on="2025-12-31", instalment="625", pattern="Hypothekarzins")
    pay(admin, konto, "1875", "2026-03-31", counterparty="Kantonalbank", text="Hypothekarzins 1. Quartal")
    pay(admin, konto, "1875", "2026-06-30", counterparty="Kantonalbank", text="Hypothekarzins 2. Quartal")
    haus = view("2026-07-10")["Haus"]
    assert (haus["remaining"], haus["interest"], haus["repaid"], haus["percent"]) == (50000000, 375000, 0, 0)
    assert haus["payoff"] == ""                     # die Rate deckt nur den Zins: nie abbezahlt


def test_unbezahlter_zins_wird_vorgetragen(admin):
    konto = add_account(admin)
    loan(name="Knapp", rate="6", pattern="Kreditbank")
    pay(admin, konto, "20", "2026-02-01")           # 50.00 Zins fällig, 20.00 bezahlt, 30.00 bleiben stehen
    pay(admin, konto, "500", "2026-03-01")          # 50.00 + 30.00 Zins, 420.00 Tilgung
    rows = view()["Knapp"]["rows"]
    assert [(r["interest"], r["principal"], r["remaining"]) for r in rows] == [(2000, 0, 1000000), (8000, 42000, 958000)]


def test_leasing_ohne_zins_und_voraussichtliches_ende(admin):
    konto = add_account(admin)
    loan(name="Leasing", kind="leasing", amount="14400", instalment="400", pattern="Autoleasing")       # 36 Raten zu 400
    for day in ("2026-01-05", "2026-02-05", "2026-03-05"):
        pay(admin, konto, "400", day, counterparty="Muster Autoleasing AG")
    lease = view("2026-03-10")["Leasing"]
    assert (lease["remaining"], lease["interest"], lease["percent"]) == (1320000, 0, 8)
    assert lease["payoff"] == "2028-12"             # März ist bezahlt: 33 Raten von April 2026 an
    assert view("2026-04-10")["Leasing"]["payoff"] == "2028-12"      # April steht noch aus und zählt mit
    assert view("2026-05-10")["Leasing"]["payoff"] == "2029-01"      # ein Monat ausgelassen: einen Monat später
    assert loans.payoff({"instalment": 0, "rate": 0, "done": 0}, 1000, "2026-03-10") is None


def test_schon_getilgt_und_letzte_zahlung(admin):
    konto = add_account(admin)
    loan(name="Von Hand", amount="20000", paid_start="5000")
    loan(name="Fast fertig", amount="1000", pattern="Onkel", kind="private")
    loan(name="Erledigt", amount="3000", done="1")
    pay(admin, konto, "1200", "2026-02-01", counterparty="Onkel Karl")          # mehr als geschuldet
    v = view()
    assert (v["Von Hand"]["remaining"], v["Von Hand"]["repaid"], v["Von Hand"]["percent"], v["Von Hand"]["rows"]) == (1500000, 500000, 25, [])
    assert (v["Fast fertig"]["remaining"], v["Fast fertig"]["repaid"], v["Fast fertig"]["percent"], v["Fast fertig"]["state"]) == (0, 100000, 100, "done")
    assert v["Erledigt"]["state"] == "done" and list(v)[-1] == "Erledigt"       # Abbezahltes steht am Schluss
    for bad, key in (({"amount": "0"}, "loan.err_amount"), ({"paid_start": "10001"}, "loan.err_amount"), ({"rate": "45"}, "loan.err_rate"),
                     ({"rate": "hoch"}, "loan.err_rate"), ({"end_on": "2025-06-30"}, "loan.err_dates"), ({"name": " "}, "hh.name_required"),
                     ({"amount": "viel"}, "hh.amount_invalid"), ({"start_on": "bald"}, "hh.date_invalid")):
        with pytest.raises(Exception) as info:
            loan(**bad)
        assert info.value.key == key


def test_konto_und_fremdwaehrung(admin):
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9), ("USD", "2020-01-01", 1.2)])
    chf, eur, yen = add_account(admin), add_account(admin, "Sparkasse", currency="EUR"), add_account(admin, "Yen", currency="JPY")
    loan(name="Überall", pattern="Kreditbank")
    loan(name="Nur Sparkasse", pattern="kreditbank ag", account_id=str(eur))
    pay(admin, chf, "300", "2026-02-01")
    pay(admin, eur, "100", "2026-02-02")            # 100 EUR = 90 CHF
    pay(admin, yen, "5000", "2026-02-03")           # ohne Kurs lässt sich die Zahlung nicht anrechnen
    v = view()
    assert v["Überall"]["repaid"] == 39000 and v["Nur Sparkasse"]["repaid"] == 9000
    assert v["Nur Sparkasse"]["account_name"] == "Sparkasse"


def test_seiten_und_rechte(admin, make_user):
    konto = add_account(admin)
    assert "Noch kein Kredit" in admin.get("/kredite").text and "Offene Kredite" not in admin.get("/").text
    r = admin.post("/kredite/neu", data={"csrf": admin.csrf, "name": "Auto", "kind": "leasing", "lender": "Muster Leasing", "amount": "14'400",
                                         "instalment": "400", "rate": "", "start_on": "2026-01-01", "end_on": "2028-12-31",
                                         "pattern": "Muster Leasing", "account_id": str(konto)})
    assert "Kredit «Auto» ist gespeichert" in r.text and 'name="amount" value="14400.00"' in r.text
    assert 'name="pattern" value="muster leasing"' in r.text and "Noch keine Buchung mit diesem Stichwort" in r.text
    with db.get() as conn:
        lid = conn.execute("SELECT id FROM loans").fetchone()[0]
    pay(admin, konto, "400", date.today().replace(day=1).isoformat(), counterparty="Muster Leasing AG")
    page = admin.get("/kredite/{}".format(lid)).text
    assert "CHF 14’000.00" in page and "davon Tilgung" in page and "/haushalt/buchungen/" in page and "31.12.2028" in page
    html = admin.get("/kredite").text
    assert "CHF 14’000.00" in html and "400.00 / 14’400.00" in html and ">Leasing<" in html
    start = admin.get("/").text
    assert "Offene Kredite" in start and "CHF 14’000.00" in start and "CHF 400.00" in start

    for bad, text in (({"amount": "0"}, "Die Kredithöhe muss grösser als null sein"), ({"rate": "45"}, "Der Zinssatz muss zwischen 0 und 30"),
                      ({"end_on": "2025-01-01"}, "Das Vertragsende liegt vor dem Beginn")):
        data = {"csrf": admin.csrf, "name": "Falsch", "amount": "100", "start_on": "2026-01-01"}
        data.update(bad)
        r = admin.post("/kredite/neu", data=data)
        assert r.status_code == 400 and text in r.text and 'value="Falsch"' in r.text
    assert admin.post("/kredite/neu", data={"name": "Ohne Token", "amount": "100", "start_on": "2026-01-01"}).status_code == 400
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM loans").fetchone()[0] == 1                 # ohne Formular-Token entsteht nichts

    r = admin.post("/kredite/{}".format(lid), data={"csrf": admin.csrf, "name": "Auto", "kind": "leasing", "amount": "14400",
                                                    "start_on": "2026-01-01", "rate": "2,5", "done": "1"})
    assert 'name="rate" value="2.5"' in r.text and ">abbezahlt<" in admin.get("/kredite").text
    assert "Offene Kredite" not in admin.get("/").text

    reader, nobody = make_user("kreditleser", {"kredit": 1}), make_user("ohnekredit", {"haushalt": 2})
    assert "Auto" in reader.get("/kredite").text and "Neuer Kredit" not in reader.get("/kredite").text
    detail = reader.get("/kredite/{}".format(lid))
    assert detail.status_code == 200 and "Angaben zum Kredit" not in detail.text and "/haushalt/buchungen/" not in detail.text
    assert reader.get("/kredite/neu").status_code == 403
    assert reader.post("/kredite/{}".format(lid), data={"csrf": reader.csrf, "action": "delete"}).status_code == 403
    assert nobody.get("/kredite").status_code == 403 and nobody.get("/kredite/{}".format(lid)).status_code == 403
    assert "ist gelöscht" in admin.post("/kredite/{}".format(lid), data={"csrf": admin.csrf, "action": "delete"}).text
    assert admin.get("/kredite/{}".format(lid)).status_code == 404
    assert admin.post("/kredite/{}".format(lid), data={"csrf": admin.csrf, "action": "delete"}).status_code == 404
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1          # die Buchung bleibt


def test_kredit_auf_privatem_konto_bleibt_privat(admin, make_user):
    anna = make_user("annakredit", {"haushalt": 2, "kredit": 2})
    with db.get() as conn:
        anna_id = conn.execute("SELECT id FROM users WHERE username='annakredit'").fetchone()[0]
        admin_id = conn.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
    secret = add_account(anna, "Annas Konto", sharing="private")
    anna.post("/kredite/neu", data={"csrf": anna.csrf, "name": "Geheimer Kredit", "amount": "5000", "start_on": "2026-01-01",
                                    "pattern": "Geldgeber", "account_id": str(secret)})
    anna.post("/kredite/neu", data={"csrf": anna.csrf, "name": "Gemeinsamer Kredit", "amount": "5000", "start_on": "2026-01-01",
                                    "pattern": "Geldgeber"})
    pay(anna, secret, "1000", "2026-02-01", counterparty="Geldgeber Diskret")
    assert "Geheimer Kredit" in anna.get("/kredite").text
    assert "Geheimer Kredit" not in admin.get("/kredite").text and "Annas Konto" not in admin.get("/kredite/neu").text
    with db.get() as conn:
        secret_id = conn.execute("SELECT id FROM loans WHERE name='Geheimer Kredit'").fetchone()[0]
        shared_id = conn.execute("SELECT id FROM loans WHERE name='Gemeinsamer Kredit'").fetchone()[0]
    assert admin.get("/kredite/{}".format(secret_id)).status_code == 404
    assert admin.post("/kredite/{}".format(secret_id), data={"csrf": admin.csrf, "action": "delete"}).status_code == 404
    # der Kredit ohne Konto gehört allen – die Zahlung vom privaten Konto sieht und zählt aber nur Anna
    assert view(user=anna_id)["Gemeinsamer Kredit"]["repaid"] == 100000
    assert view(user=admin_id)["Gemeinsamer Kredit"]["repaid"] == 0
    assert "Geldgeber Diskret" not in admin.get("/kredite/{}".format(shared_id)).text
    assert "Geldgeber Diskret" in anna.get("/kredite/{}".format(shared_id)).text
    # ein fremdes privates Konto lässt sich einem Kredit nicht unterschieben
    admin.post("/kredite/neu", data={"csrf": admin.csrf, "name": "Versuch", "amount": "500", "start_on": "2026-01-01",
                                     "pattern": "Geldgeber", "account_id": str(secret)})
    with db.get() as conn:
        assert conn.execute("SELECT account_id FROM loans WHERE name='Versuch'").fetchone()[0] is None
    assert view(user=admin_id)["Versuch"]["repaid"] == 0


def test_stichwort_mit_ziffern():
    assert loans.keyword("  Leasing Nr. 4711-08 ") == "leasing nr 4711 08" and loans.keyword(None) == ""
    assert loans.keyword("21 00000 00003 13947 14300 09017") == "21 00000 00003 13947 14300 09017"
    hit = loans.matches
    # die Referenz: mit oder ohne Leerzeichen, auch als Stück einer längeren Nummer
    assert hit("21 00000 00003 13947 14300 09017", "Muster Leasing AG", "Rate 210000000003139471430009017")
    assert hit("210000000003139471430009017", "", "21 00000 00003 13947 14300 09017")
    assert hit("3139471430009017", "Muster Leasing AG", "210000000003139471430009017")
    assert hit("rf18 5390 0754 7034", "", "Ref. RF18539007547034") and hit("4711 08", "Bank", "Vertrag 4711/08")
    assert not hit("210000000003139471430009018", "Muster Leasing AG", "210000000003139471430009017")
    assert not hit("4711", "Muster Leasing AG", "Vertrag 4712")
    # Wörter bleiben ganze Wörter; ohne Ziffern im Stichwort zählen die Ziffern der Buchung nicht (wie bisher)
    assert hit("kreditbank ag", "Kreditbank AG", "") and not hit("kredit", "Kreditbank AG", "")
    assert hit("leasing", "Leasing2026", "") and hit("muster leasing", "Muster-Leasing 33", "")


def test_referenznummer_aus_camt_als_stichwort(admin):
    """Zwei Verträge beim selben Geldgeber: Auseinanderhalten lassen sie sich nur über die Referenz der Zahlung."""
    acc = add_account(admin, iban="CH56 0483 5012 3456 7800 9")
    first, second = "210000000003139471430009017", "210000000003139471430550021"
    entries = [dict(day="2026-11-0{}".format(n), amount="-400", name="Muster Leasing AG", text="", creditor_ref=first)
               for n in (2, 3)]
    entries.append(dict(day="2026-11-04", amount="-250", name="Muster Leasing AG", text="", creditor_ref=second))
    confirm(admin, import_id(upload(admin, ("auszug.xml", m.camt053(entries)))))
    r = admin.post("/kredite/neu", data={"csrf": admin.csrf, "name": "Auto", "kind": "leasing", "amount": "14400",
                                         "start_on": "2026-01-01", "pattern": "21 00000 00003 13947 14300 09017"})
    # das Stichwort bleibt mit seinen Ziffern stehen
    assert 'name="pattern" value="21 00000 00003 13947 14300 09017"' in r.text
    assert "Noch keine Buchung mit diesem Stichwort" not in r.text and "ohne Stichwort" not in admin.get("/kredite").text
    loan(name="Velo", kind="leasing", amount="3000", pattern=second)
    v = view("2026-12-01")
    assert v["Auto"]["repaid"] == 80000 and v["Velo"]["repaid"] == 25000


def order(c, expect=303, **data):
    r = c.post("/kredite/reihenfolge", data=dict(data, csrf=c.csrf), follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def names(c):
    """Die Kacheln der Seite in ihrer Reihenfolge, je Bereich."""
    import re
    html = c.get("/kredite").text
    parts = re.split(r'<details class="section" data-remember="kredite-(open|done)"', html)[1:]
    return {key: re.findall(r"<h2>([^<]+)</h2>", body.split("</summary>", 1)[1]) for key, body in zip(parts[::2], parts[1::2])}


def test_zwei_bereiche_und_eigene_reihenfolge(admin, make_user):
    a = loan(name="Auto", start_on="2026-03-01")
    b = loan(name="Boot", start_on="2026-01-01")
    c = loan(name="Chalet", start_on="2026-02-01")
    old = loan(name="Alt", start_on="2020-01-01", done="1")
    older = loan(name="Uralt", start_on="2019-01-01", done="1")
    # ein neuer Kredit steht am Schluss; aktive und abgeschlossene haben je ihren Bereich
    assert names(admin) == {"open": ["Auto", "Boot", "Chalet"], "done": ["Alt", "Uralt"]}
    html = admin.get("/kredite").text
    assert 'data-remember="kredite-open" open>' in html and 'data-remember="kredite-done">' in html
    assert "<h2>Aktive Kredite</h2>" in html and "<h2>Abgeschlossene Kredite</h2>" in html and "data-sortable" in html
    # mit den Pfeilen: ein Platz nach vorne oder hinten, nur im eigenen Bereich
    order(admin, move="{}:-1".format(b))
    assert names(admin)["open"] == ["Boot", "Auto", "Chalet"]
    order(admin, move="{}:1".format(a))
    assert names(admin)["open"] == ["Boot", "Chalet", "Auto"]
    order(admin, move="{}:1".format(a))                 # am Rand geht es nicht weiter
    order(admin, move="{}:-1".format(old))
    assert names(admin) == {"open": ["Boot", "Chalet", "Auto"], "done": ["Alt", "Uralt"]}
    # gezogen: die ganze Reihenfolge eines Bereichs; Fremdes, Doppeltes und Unsinn fallen weg
    order(admin, order="{},{},{}".format(a, b, c))
    assert names(admin)["open"] == ["Auto", "Boot", "Chalet"]
    order(admin, order="{},{},999999,x,{}".format(older, old, older))
    assert names(admin) == {"open": ["Auto", "Boot", "Chalet"], "done": ["Uralt", "Alt"]}
    order(admin, order="{},{}".format(c, a))            # nur zwei genannt: Sie tauschen ihre Plätze, Boot bleibt
    assert names(admin)["open"] == ["Chalet", "Boot", "Auto"]
    order(admin, move="unsinn")
    # die Reihenfolge ist gespeichert und gilt für alle
    reader = make_user("kreditreihe", {"kredit": 1})
    assert names(reader)["open"] == ["Chalet", "Boot", "Auto"] and "data-sortable" not in reader.get("/kredite").text
    assert 'name="move"' not in reader.get("/kredite").text
    order(reader, expect=403, move="{}:1".format(c))
    assert admin.post("/kredite/reihenfolge", data={"move": "{}:1".format(c)}, follow_redirects=False).status_code == 400
    # wird ein Kredit abgeschlossen, wechselt er den Bereich und behält dort seinen Platz in der Reihe;
    # ein einzelner Kredit hat nichts zu verschieben
    admin.post("/kredite/{}".format(b), data={"csrf": admin.csrf, "name": "Boot", "amount": "10000", "start_on": "2026-01-01", "done": "1"})
    assert names(admin) == {"open": ["Chalet", "Auto"], "done": ["Boot", "Uralt", "Alt"]}
    admin.post("/kredite/{}".format(a), data={"csrf": admin.csrf, "action": "delete"})
    assert names(admin)["open"] == ["Chalet"] and admin.get("/kredite").text.count("data-sortable") == 1


def test_reihenfolge_laesst_unsichtbare_kredite_stehen(admin, make_user):
    anna = make_user("kreditanna", {"kredit": 2, "haushalt": 2})
    secret = add_account(anna, "Annas Konto", sharing="private")
    first = loan(name="Erster")
    anna.post("/kredite/neu", data={"csrf": anna.csrf, "name": "Geheimer Kredit", "amount": "5000", "start_on": "2026-01-01",
                                    "account_id": str(secret)})
    last = loan(name="Letzter")
    assert names(admin)["open"] == ["Erster", "Letzter"] and names(anna)["open"] == ["Erster", "Geheimer Kredit", "Letzter"]
    order(admin, order="{},{}".format(last, first))
    assert names(admin)["open"] == ["Letzter", "Erster"] and names(anna)["open"] == ["Letzter", "Geheimer Kredit", "Erster"]
