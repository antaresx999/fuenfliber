"""Etappe E7: Kredite – Zins und Tilgung aus den Buchungen, Restschuld, Sichtbarkeit."""
from datetime import date

import pytest

from app import db, loans

from . import musterdateien as m
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, uid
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


def test_hinweis_auf_buchungen_vor_dem_beginn(admin, make_user):
    """Zahlungen zählen ab dem Beginn. Liegen Buchungen mit dem Stichwort davor, sagt es die Seite des Kredits –
    sonst sucht man den Fehler beim Stichwort."""
    konto = add_account(admin, "Hypokonto früh", sharing="private")
    r = admin.post("/kredite/neu", data={"csrf": admin.csrf, "name": "Haus", "kind": "mortgage", "amount": "250000", "rate": "1.4",
                                         "start_on": "2026-11-01", "mode": "separate", "rhythm": "Q", "first_month": "3",
                                         "pattern": "Festkredit"})
    assert "Noch keine Buchung mit diesem Stichwort" in r.text and "liegen vor dem Beginn" not in r.text
    for day in ("2025-06-30", "2025-09-30", "2026-09-30"):
        pay(admin, konto, "870", day, counterparty="Zins Festkredit Nr. 40.218")
    add_tx(admin, konto, "55", type="income", counterparty="Festkredit Rückvergütung", booked_on="2025-07-01", direction="in")
    with db.get() as conn:
        lid = conn.execute("SELECT id FROM loans").fetchone()[0]
        mine = loans.get(conn, lid, 1)
        assert mine["rows"] == [] and len(loans.payments(conn, mine, 1, early=True)) == 3      # nur Ausgänge
    page = admin.get("/kredite/{}".format(lid)).text
    assert "3 Buchungen mit diesem Stichwort liegen vor dem Beginn (01.11.2026), die erste am 30.06.2025" in page
    assert "Noch keine Buchung mit diesem Stichwort" in page and "liegen vor dem Beginn" not in admin.get("/kredite").text
    # wer das private Konto nicht sieht, erfährt auch so nichts von dessen Buchungen
    reader = make_user("hinweisleser", {"kredit": 1})
    seen = reader.get("/kredite/{}".format(lid))
    assert seen.status_code == 200 and "Haus" in seen.text and "liegen vor dem Beginn" not in seen.text
    # mit dem früheren Beginn zählen sie, und der Hinweis fällt weg
    r = admin.post("/kredite/{}".format(lid), data={"csrf": admin.csrf, "name": "Haus", "kind": "mortgage", "amount": "250000",
                                                    "rate": "1.4", "start_on": "2025-01-01", "mode": "separate", "rhythm": "Q",
                                                    "first_month": "3", "pattern": "Festkredit"})
    assert "liegen vor dem Beginn" not in r.text and "30.06.2025" in r.text and "Noch keine Buchung" not in r.text
    assert [row["amount"] for row in view("2026-12-01")["Haus"]["rows"]] == [87000, 87000, 87000]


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


def test_hypothek_mit_getrennter_rueckzahlung(admin, make_user):
    """Indirekte Amortisation: Vom Hypothekenkonto geht nur der Zins ab, alle drei Monate; angespart wird auf Vorsorgekonten."""
    hypo = add_account(admin, "Hypothekenkonto")
    saeule = add_account(admin, "Säule 3a Anna", kind="pillar3a", opening_balance="20000")
    anna = make_user("hypoanna", {"kredit": 2, "haushalt": 2})
    geheim = add_account(anna, "Säule 3a Ben", kind="pillar3a", opening_balance="15000", sharing="private")
    r = anna.post("/kredite/neu", data={
        "csrf": anna.csrf, "name": "Hypothek Haus", "kind": "mortgage", "amount": "420000", "rate": "1.4", "start_on": "2026-01-01",
        "mode": "separate", "rhythm": "Q", "first_month": "3", "account_id": str(hypo), "pattern": "Hypozins 77",
        "saving": "450", "saving_rhythm": "M", "saving_first": "1", "saving_accounts": [str(saeule), str(geheim), "999999"]},
        follow_redirects=False)
    assert r.status_code == 303
    pay(admin, hypo, "1470", "2026-03-31", counterparty="Hypozins 77")
    pay(admin, hypo, "1480", "2026-06-30", counterparty="Hypozins 77")              # etwas mehr: bleibt Zins
    add_tx(admin, saeule, "450", direction="in", booked_on="2026-02-05")
    mine = view("2026-07-15", user=uid("hypoanna"))["Hypothek Haus"]
    # jede Zahlung ist Zins, die Schuld bleibt stehen; ein Ende aus der Rate gibt es nicht
    assert [(row["interest"], row["principal"], row["remaining"]) for row in mine["rows"]] == [(147000, 0, 42000000), (148000, 0, 42000000)]
    assert (mine["remaining"], mine["interest"], mine["repaid"], mine["payoff"], mine["state"]) == (42000000, 295000, 0, None, "open")
    # der Zins je Fälligkeit folgt aus Restschuld und Zinssatz, wenn keiner eingetragen ist: 420'000 × 1.4 % ÷ 4
    assert (mine["due"], mine["per_month"], mine["rhythm"], mine["first_month"]) == (147000, 49000, "Q", 3)
    # angespart: das Guthaben der gewählten Konten, soweit man sie sieht – es mindert die Schuld nicht
    assert [(a["name"], a["value"]) for a in mine["saving_accounts"]] == [("Säule 3a Anna", 2045000), ("Säule 3a Ben", 1500000)]
    assert (mine["saved"], mine["percent"]) == (3545000, 8) and len(mine["deposits"]) == 1
    seen = view("2026-07-15")["Hypothek Haus"]                     # der Administrator sieht Bens Konto nicht
    assert (seen["saved"], [a["name"] for a in seen["saving_accounts"]]) == (2045000, ["Säule 3a Anna"])

    with db.get() as conn:
        lid = conn.execute("SELECT id FROM loans WHERE name='Hypothek Haus'").fetchone()[0]
    page = anna.get("/kredite/{}".format(lid)).text
    assert "Für die Rückzahlung angespart" in page and "CHF 35’450.00" in page and "Zins je Fälligkeit" in page
    assert "CHF 1’470.00" in page and "vierteljährlich · je Monat zurücklegen: CHF 490.00" in page
    assert "jede Zahlung Zins" in page and "Säule 3a Ben" in page
    assert 'name="saving_accounts" value="{}" checked'.format(geheim) in page and '<option value="separate" selected>' in page
    tile = admin.get("/kredite").text
    assert "Für die Rückzahlung angespart" in tile and "20’450.00 / 420’000.00" in tile and "Zins je Fälligkeit" in tile
    assert "Säule 3a Ben" not in admin.get("/kredite/{}".format(lid)).text

    # der Administrator speichert: Das Konto, das er nicht sieht, bleibt verbunden; seine eigene Wahl gilt
    form = {"csrf": admin.csrf, "name": "Hypothek Haus", "kind": "mortgage", "amount": "420000", "rate": "1.4", "start_on": "2026-01-01",
            "mode": "separate", "rhythm": "Q", "first_month": "3", "account_id": str(hypo), "pattern": "Hypozins 77",
            "instalment": "1460", "saving": "600", "saving_rhythm": "Y", "saving_first": "12"}
    admin.post("/kredite/{}".format(lid), data=form)
    mine = view("2026-07-15", user=uid("hypoanna"))["Hypothek Haus"]
    assert [a["name"] for a in mine["saving_accounts"]] == ["Säule 3a Ben"] and (mine["due"], mine["saving"]) == (146000, 60000)
    # zurück zu «Rate mit Zins und Tilgung»: Die sichtbaren Konten fallen weg, die Zahlungen tilgen wieder
    admin.post("/kredite/{}".format(lid), data=dict(form, mode="combined", saving_accounts=[str(saeule)]))
    back = view("2026-07-15")["Hypothek Haus"]
    assert (back["mode"], back["saving"], back["saving_accounts"], back["saved"]) == ("combined", 0, [], 0)
    # 89 Zinstage bis Ende März: 1'453.67 Zins, der Rest von 1'470 tilgt wieder
    assert (back["rows"][0]["interest"], back["rows"][0]["principal"]) == (145367, 1633) and back["remaining"] < 42000000


def test_teilhypotheken(admin):
    """Eine Hypothek aus Teilen mit eigener Laufzeit: Höhe und Zins kommen aus den Teilen, die gerade laufen;
    Zahlungen und Restschuld gelten dem Ganzen."""
    hypo = add_account(admin, "Hypokonto Teile")
    form = {"csrf": admin.csrf, "name": "Hypothek Teile", "kind": "mortgage", "amount": "1", "rate": "9", "start_on": "2024-01-01",
            "mode": "separate", "rhythm": "Q", "first_month": "3", "account_id": str(hypo), "pattern": "Hypozins 88",
            "part_name": ["Fest lang", "Fest kurz", "Verlängerung", "", ""],
            "part_amount": ["310000", "170000", "170000", "64000", ""], "part_rate": ["1.25", "2,1 %", "1.6", "0.95", ""],
            "part_start_on": ["", "2024-01-01", "2026-06-01", "2095-01-01", ""],
            "part_end_on": ["2090-06-30", "2026-05-31", "", "", ""]}
    assert admin.post("/kredite/neu", data=form, follow_redirects=False).status_code == 303
    mine = view("2026-03-10")["Hypothek Teile"]
    lid = mine["id"]
    # Kredithöhe ist die Summe der Teile, die laufen, der Zinssatz ihr gewichteter Schnitt – das Formular zählt nicht
    assert (mine["amount"], mine["rate"], mine["rate_text"], mine["remaining"]) == (48000000, 1.551, "1.551", 48000000)
    assert [(p["name"], p["amount"], p["rate"], p["start_on"], p["end_on"], p["state"]) for p in mine["parts"]] == [
        ("Fest lang", 31000000, 1.25, None, "2090-06-30", "running"), ("Fest kurz", 17000000, 2.1, "2024-01-01", "2026-05-31", "running"),
        ("Verlängerung", 17000000, 1.6, "2026-06-01", None, "future"), ("", 6400000, 0.95, "2095-01-01", None, "future")]
    # der Zins der nächsten Fälligkeit (Januar bis März) ist die Summe der laufenden Teile: 968.75 + 892.50
    assert (mine["due"], mine["per_month"], mine["interest_year"]) == (186125, 62042, 744500)
    assert [p["interest_year"] for p in mine["parts"]] == [387500, 357000, 0, 0]
    assert (mine["next_end"], mine["lapsed_on"]) == ("2026-05-31", None)
    # im zweiten Vierteljahr wechselt ein Teil: zwei Monate zum alten, ein Monat zum neuen Satz (595.00 + 226.67)
    assert loans.due_amount(mine, mine["remaining"], 2026, 5) == 96875 + 59500 + 22667
    # nach dem Wechsel: Der abgelaufene Teil zählt nicht mehr, seine Verlängerung läuft
    later = view("2026-07-15")["Hypothek Teile"]
    assert (later["amount"], later["rate_text"], later["due"], later["next_end"], later["lapsed_on"]) == (
        48000000, "1.374", 96875 + 68000, "2090-06-30", None)
    assert [(p["state"], p["lapsed"], p["remaining"]) for p in later["parts"]] == [
        ("running", False, 31000000), ("expired", False, 0), ("running", False, 17000000), ("future", False, 0)]
    # ein Teil, der später dazukommt, hebt die Hypothek erst dann
    assert view("2095-02-01")["Hypothek Teile"]["amount"] == 17000000 + 6400000

    page = admin.get("/kredite/{}".format(lid)).text
    assert "Teilhypotheken" in page and "Fest lang" in page and "Teil 4" in page and "Ø 1.374 %" in page
    assert "beginnt erst" in page and '<span class="tag grey">abgelaufen</span>' in page and "warn-tag" not in page
    assert 'name="amount" value="480000.00"' in page and "data-parts-sum readonly" in page and "data-parts-rate readonly" in page
    assert page.count('name="part_amount"') == 6 and 'name="part_start_on" value="2026-06-01"' in page   # vier Teile, zwei leere Zeilen
    tile = admin.get("/kredite").text
    assert "Nächster Ablauf" in tile and "30.06.2090" in tile and "Teil abgelaufen" not in tile and "1’648.75" in tile

    # ohne die Verlängerung fehlt der abgelaufene Teil: Die Hypothek ist kleiner, und die Seite warnt
    gone = dict(form, part_amount=["310000", "170000", "", "64000", ""])
    admin.post("/kredite/{}".format(lid), data=gone)
    short = view("2026-07-15")["Hypothek Teile"]
    assert (short["amount"], short["lapsed_on"], [p["lapsed"] for p in short["parts"]]) == (31000000, "2026-05-31", [False, True, False])
    assert "Teil abgelaufen" in admin.get("/kredite").text and "warn-tag" in admin.get("/kredite/{}".format(lid)).text
    # sind alle Teile abgelaufen, bleibt der letzte Stand als Schuld stehen – ohne Zins, bis die Verlängerung eingetragen ist
    admin.post("/kredite/{}".format(lid), data=dict(form, part_amount=["", "170000", "", "", ""]))
    old = view("2026-07-15")["Hypothek Teile"]
    assert (old["amount"], old["remaining"], old["due"], old["state"], old["lapsed_on"]) == (17000000, 17000000, 0, "open", "2026-05-31")

    # «Rate mit Zins und Tilgung»: Der Zins läuft je Teil für die Tage seiner Laufzeit auf, die Zahlung gilt dem Ganzen
    admin.post("/kredite/{}".format(lid), data=dict(form, mode="combined", start_on="2026-04-01"))
    pay(admin, hypo, "5000", "2026-07-01", counterparty="Hypozins 88")
    both = view("2026-07-15")["Hypothek Teile"]
    row, = both["rows"]
    accrued = 96875 + 59500 + 22667          # drei Monate lang, zwei Monate kurz, ein Monat Verlängerung
    assert (row["interest"], row["principal"], row["remaining"]) == (accrued, 500000 - accrued, 48000000 - 500000 + accrued)
    assert abs(sum(p["remaining"] for p in both["parts"]) - both["remaining"]) <= 1 and both["parts"][0]["remaining"] < 31000000

    # ohne Angabe zu den Teilen (etwa aus anderem Code) bleiben sie, und die Kredithöhe folgt ihnen weiter
    with db.get() as conn:
        loans.save(conn, {"name": "Hypothek Teile", "kind": "mortgage", "amount": "5", "start_on": "2024-01-01"}, 1, lid)
    assert (view("2026-07-15")["Hypothek Teile"]["amount"], len(view()["Hypothek Teile"]["parts"])) == (48000000, 4)
    # ein ungültiger Zinssatz oder ein Ende vor dem Beginn weist das Formular ab und behält die Eingaben
    bad = admin.post("/kredite/{}".format(lid), data=dict(form, part_rate=["1.25", "44", "1.6", "0.95", ""]))
    assert bad.status_code == 400 and "zwischen 0 und 30" in bad.text and 'name="part_rate" value="44"' in bad.text
    bad = admin.post("/kredite/{}".format(lid), data=dict(form, part_end_on=["2090-06-30", "2023-05-31", "", "", ""]))
    assert bad.status_code == 400 and 'name="part_end_on" value="2023-05-31"' in bad.text and len(view()["Hypothek Teile"]["parts"]) == 4
    # eine andere Kreditart kennt keine Teile: Sie fallen weg, und Höhe und Zinssatz kommen wieder aus dem Formular
    admin.post("/kredite/{}".format(lid), data=dict(form, kind="loan", amount="374000", rate="1.5"))
    plain = view()["Hypothek Teile"]
    assert (plain["kind"], plain["parts"], plain["amount"], plain["rate"], plain["next_end"]) == ("loan", [], 37400000, 1.5, None)
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM loan_parts").fetchone()[0] == 0
        loans.save(conn, {"name": "Hypothek Teile", "kind": "mortgage", "amount": "1", "start_on": "2024-01-01"}, 1, lid,
                   parts=[{"amount": "100000", "rate": "1"}])
        conn.execute("DELETE FROM loans WHERE id=?", (lid,))                    # mit der Hypothek gehen ihre Teile
        assert conn.execute("SELECT COUNT(*) FROM loan_parts").fetchone()[0] == 0


def test_rate_im_vierteljahr_und_ende(admin):
    loan(name="Quartalskredit", amount="1200", start_on="2026-01-01", instalment="300", rhythm="Q", first_month="2")
    loan(name="Monatskredit", amount="1200", start_on="2026-01-01", instalment="300")
    both = view("2026-03-10")
    # fällig im Februar, Mai, August, November: Die nächste Rate fällt in den Mai, die vierte in den Februar darauf
    assert (both["Quartalskredit"]["payoff"], both["Quartalskredit"]["per_month"]) == ("2027-02", 10000)
    assert both["Monatskredit"]["payoff"] == "2026-06" and loans.due_months("Q", 2) == {1, 4, 7, 10}
    assert loans.due_months("Y", 12) == {11} and loans.due_months("M", 1) == set(range(12))
    html = admin.get("/kredite").text
    assert "Rate je Fälligkeit" in html and "vierteljährlich" in html
