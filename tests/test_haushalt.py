"""Etappe E1: Konten, Buchungen, Kategorien, Währungen, Rechte im Haushaltsbuch."""
import re
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import db, ledger
from app.main import app

from .conftest import GERMAN, login, user_id
from .test_geld import clean  # noqa: F401  (leert Konten, Buchungen und Kurse vor und nach jedem Test)

pytestmark = pytest.mark.usefixtures("clean")
TODAY = date.today().isoformat()


def add_account(c, name="Lohnkonto", **kw):
    data = {"csrf": c.csrf, "name": name, "kind": "bank", "currency": "CHF"}
    data.update(kw)
    r = c.post("/haushalt/konten/neu", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    return int(r.headers["location"].rsplit("/", 1)[1])


def add_tx(c, account_id, amount, direction="out", expect=303, **kw):
    data = {"csrf": c.csrf, "account_id": str(account_id), "amount": amount, "direction": direction,
            "booked_on": TODAY, "type": ""}
    data.update(kw)
    r = c.post("/haushalt/buchungen/neu", data=data, follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def raw_account(account_id):
    """Das Konto, wie es in der Datenbank steht – unabhängig davon, wer es sieht."""
    with db.get() as conn:
        return dict(conn.execute(
            "SELECT a.*, a.opening_balance + COALESCE((SELECT SUM(amount) FROM transactions WHERE account_id=a.id), 0) "
            "AS balance FROM accounts a WHERE a.id=?", (account_id,)).fetchone())


def balance(account_id):
    return raw_account(account_id)["balance"]


def uid(name):
    with db.get() as conn:
        return conn.execute("SELECT id FROM users WHERE username=?", (name,)).fetchone()[0]


def category(name):
    with db.get() as conn:
        return conn.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()[0]


def kpis(c):
    """Die vier Kennzahlen der Übersicht als Liste von Texten."""
    return re.findall(r'<div class="kpi"><span>[^<]+</span><b[^>]*>([^<]+)</b>', c.get("/haushalt").text)


def test_leere_uebersicht(admin):
    html = admin.get("/haushalt").text
    assert "Noch kein Konto" in html and 'href="/haushalt/konten/neu"' in html
    assert "Noch keine Daten erfasst" in admin.get("/").text


def test_konto_und_buchungen(admin):
    acc = add_account(admin, opening_balance="1'000.00", institution="Kantonalbank", iban="CH93 0076 2011 6238 5295 7")
    html = admin.get("/haushalt/konten/{}".format(acc)).text
    assert "CHF 1’000.00" in html and "Kantonalbank" in html and "Keine Buchungen" in html

    add_tx(admin, acc, "45.50", counterparty="Migros", text="Einkauf", category_id=category("Lebensmittel"))
    add_tx(admin, acc, "5'000", direction="in", type="salary", counterparty="Arbeitgeber AG")
    add_tx(admin, acc, "120", direction="in", counterparty="Ricardo")          # Art ergibt sich aus der Richtung
    assert balance(acc) == 100000 - 4550 + 500000 + 12000
    with db.get() as conn:
        types = dict(conn.execute("SELECT counterparty, type FROM transactions"))
    assert types == {"Migros": "expense", "Arbeitgeber AG": "salary", "Ricardo": "income"}

    html = admin.get("/haushalt/konten/{}".format(acc)).text
    assert "CHF 6’074.50" in html                                   # Saldo im Kopf
    assert "CHF -45.50" in html and "CHF +5’000.00" in html
    assert "Haushalt ›</span> Lebensmittel" in html
    assert ">954.50<" in html and ">5’954.50<" in html and ">6’074.50<" in html     # Saldo nach jeder Buchung
    assert kpis(admin) == ["CHF 6’074.50", "CHF 5’120.00", "CHF 45.50", "CHF +5’074.50"]
    dash = admin.get("/").text
    assert "Guthaben auf den Konten" in dash and "CHF 6’074.50" in dash and "CHF 45.50" in dash


def test_minus_im_betrag_heisst_ausgang(admin):
    acc = add_account(admin)
    add_tx(admin, acc, "-20", direction="in")
    assert balance(acc) == -2000


def test_eingaben_werden_geprueft(admin):
    acc = add_account(admin)
    r = add_tx(admin, acc, "zwölf", expect=400, counterparty="Bäckerei Müller")
    assert "«zwölf» ist kein gültiger Betrag" in r.text and 'value="Bäckerei Müller"' in r.text
    assert "gültiges Datum" in add_tx(admin, acc, "5", expect=400, booked_on="2026-02-31").text
    assert "wähle ein Konto" in add_tx(admin, "", "5", expect=400).text
    assert "wähle ein Konto" in add_tx(admin, 99999, "5", expect=400).text
    assert "kein gültiger Betrag" in add_tx(admin, acc, "1.234", expect=400).text
    assert balance(acc) == 0
    r = admin.post("/haushalt/konten/neu", data={"csrf": admin.csrf, "name": " ", "kind": "bank", "currency": "CHF"})
    assert r.status_code == 400 and "Bitte gib einen Namen an" in r.text
    r = admin.post("/haushalt/konten/neu", data={"csrf": admin.csrf, "name": "X", "kind": "bank", "currency": "XXX"})
    assert r.status_code == 400
    r = admin.post("/haushalt/konten/neu", data={"csrf": admin.csrf, "name": "X", "currency": "CHF",
                                                 "opening_balance": "viel"})
    assert r.status_code == 400 and "«viel»" in r.text


def test_buchung_aendern_und_loeschen(admin):
    acc = add_account(admin)
    add_tx(admin, acc, "30", counterparty="Kiosk")
    with db.get() as conn:
        tx = conn.execute("SELECT id FROM transactions").fetchone()[0]
    url = "/haushalt/buchungen/{}".format(tx)
    html = admin.get(url).text
    assert 'name="amount" value="30.00"' in html and 'value="Kiosk"' in html
    r = admin.post(url, data={"csrf": admin.csrf, "account_id": str(acc), "amount": "35.20", "direction": "out",
                              "booked_on": "2026-01-15", "type": "expense", "counterparty": "Kiosk am Bahnhof",
                              "category_id": str(category("Freizeit")), "note": "Zeitung",
                              "next": "/haushalt/buchungen?art=expense"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/haushalt/buchungen?art=expense"
    me = uid("admin")
    with db.get() as conn:
        row = ledger.transaction(conn, tx, me)
    assert (row["amount"], row["booked_on"], row["counterparty"], row["note"]) == (-3520, "2026-01-15", "Kiosk am Bahnhof", "Zeitung")
    # «zurück»-Adressen ausserhalb des Moduls werden nicht befolgt
    r = admin.post(url, data={"csrf": admin.csrf, "action": "delete", "next": "//boese.example"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/haushalt/konten/{}".format(acc)
    assert balance(acc) == 0 and admin.get(url).status_code == 404


def test_filter_und_summen(admin):
    acc, cash = add_account(admin), add_account(admin, "Portemonnaie", kind="cash")
    add_tx(admin, acc, "80", counterparty="Coop", category_id=category("Lebensmittel"), booked_on="2026-03-03")
    add_tx(admin, acc, "20", counterparty="Drogerie Müller", category_id=category("Drogerie"), booked_on="2026-03-10")
    add_tx(admin, acc, "60", counterparty="Pizzeria 100%", category_id=category("Restaurant"), booked_on="2026-04-01")
    add_tx(admin, cash, "5", counterparty="Parkuhr", booked_on="2026-04-02")
    add_tx(admin, acc, "4000", direction="in", type="salary", counterparty="Lohn März", booked_on="2026-03-25")

    def listed(query):
        html = admin.get("/haushalt/buchungen?" + query).text
        return set(re.findall(r'class="row-link" href="[^"]+">([^<]+)<', html)), html

    assert listed("")[0] == {"Coop", "Drogerie Müller", "Pizzeria 100%", "Parkuhr", "Lohn März"}
    names, html = listed("kategorie={}".format(category("Haushalt")))         # Gruppe: alles darunter
    assert names == {"Coop", "Drogerie Müller"} and "Buchungen: 2" in html and "CHF -100.00" in html
    assert listed("kategorie={}".format(category("Drogerie")))[0] == {"Drogerie Müller"}
    assert listed("kategorie=none")[0] == {"Parkuhr", "Lohn März"}
    assert listed("art=salary")[0] == {"Lohn März"}
    assert listed("von=2026-03-05&bis=2026-03-31")[0] == {"Drogerie Müller", "Lohn März"}
    assert listed("konto={}".format(cash))[0] == {"Parkuhr"}
    assert listed("q=müller")[0] == {"Drogerie Müller"}
    assert listed("q=100%25")[0] == {"Pizzeria 100%"}                          # % ist hier ein Zeichen, kein Platzhalter
    assert listed("q=_")[0] == set()
    names, html = listed("q=gibtesnicht")
    assert not names and "Keine Buchungen" in html and "Zurücksetzen" in html
    assert listed("von=kaputt&seite=x&kategorie=abc")[0] == listed("")[0]      # Unsinn in der Adresse stört nicht
    # Kontoseite mit Filter: kein laufender Saldo (er wäre lückenhaft)
    assert "<th class=\"num hide-sm\">Saldo</th>" in admin.get("/haushalt/konten/{}".format(acc)).text
    assert "<th class=\"num hide-sm\">Saldo</th>" not in admin.get("/haushalt/konten/{}?art=expense".format(acc)).text


def test_blaettern(admin):
    acc = add_account(admin)
    with db.get() as conn:
        conn.executemany("INSERT INTO transactions (account_id, booked_on, amount, counterparty, type) "
                         "VALUES (?, '2026-05-01', -100, ?, 'expense')", [(acc, "Nr {}".format(i)) for i in range(150)])
    first = admin.get("/haushalt/konten/{}".format(acc)).text
    assert first.count('class="row-link"') == 100 and "Ältere" in first and "Neuere" not in first
    assert "Buchungen: 150" in first and ">-150.00<" in first                 # Saldo nach der neuesten Buchung
    second = admin.get("/haushalt/konten/{}?seite=2".format(acc)).text
    assert second.count('class="row-link"') == 50 and "Neuere" in second and "Ältere" not in second
    assert ">-1.00<" in second                                                 # Saldo nach der ältesten


def test_uebertrag_zwischen_eigenen_konten(admin):
    acc, spar = add_account(admin, opening_balance="1000"), add_account(admin, "Sparkonto", kind="savings")
    add_tx(admin, acc, "300", type="transfer", peer_account_id=str(spar), text="Sparen")
    assert balance(acc) == 70000 and balance(spar) == 30000
    with db.get() as conn:
        a, b = [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY id")]
    assert a["peer_id"] == b["id"] and b["peer_id"] == a["id"] and a["type"] == b["type"] == "transfer"
    assert (a["counterparty"], b["counterparty"]) == ("Sparkonto", "Lohnkonto")
    assert kpis(admin) == ["CHF 1’000.00", "CHF 0.00", "CHF 0.00", "CHF 0.00"]     # weder Einnahme noch Ausgabe
    assert "Gegenbuchung auf «Sparkonto»" in admin.get("/haushalt/buchungen/{}".format(a["id"])).text
    # Gegenkonto = Konto: abgewiesen, und es bleibt nichts Halbes zurück
    assert "müssen verschieden sein" in add_tx(admin, acc, "5", type="transfer", peer_account_id=str(acc), expect=400).text
    assert balance(acc) == 70000
    # Ohne Gegenkonto wird nur diese Seite gebucht; das Gegenkonto zählt nur bei der Art «Übertrag»
    add_tx(admin, acc, "10", type="transfer")
    add_tx(admin, acc, "10", type="expense", peer_account_id=str(spar))
    assert balance(acc) == 68000 and balance(spar) == 30000
    # Löschen einer Seite lässt die andere stehen
    admin.post("/haushalt/buchungen/{}".format(a["id"]), data={"csrf": admin.csrf, "action": "delete"})
    with db.get() as conn:
        assert conn.execute("SELECT peer_id FROM transactions WHERE id=?", (b["id"],)).fetchone()[0] is None


def test_mehrere_waehrungen(admin):
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9), ("USD", "2020-01-01", 1.2)])
    chf = add_account(admin, opening_balance="1000")
    eur = add_account(admin, "Sparkasse", currency="EUR", opening_balance="100")
    usd = add_account(admin, "Dollar", currency="USD")
    yen = add_account(admin, "Yen", currency="JPY", opening_balance="1500")
    add_tx(admin, eur, "50", counterparty="Bäcker")                       # 50 EUR = 45 CHF
    add_tx(admin, usd, "120", direction="in", counterparty="Verkauf")     # 120 USD = 100 EUR = 90 CHF
    html = admin.get("/haushalt").text
    # 1000 + (100 − 50) × 0.9 + 90 = 1135; Yen ohne Kurs fehlt in der Summe
    assert kpis(admin) == ["CHF 1’135.00", "CHF 90.00", "CHF 45.00", "CHF +45.00"]
    assert "Für JPY fehlt ein Wechselkurs" in html and "JPY 1’500" in html and "EUR 50.00" in html

    # Übertrag in andere Währung braucht den Betrag auf dem Gegenkonto
    r = add_tx(admin, chf, "92", type="transfer", peer_account_id=str(eur), expect=400)
    assert "läuft in EUR" in r.text
    add_tx(admin, chf, "92", type="transfer", peer_account_id=str(eur), peer_amount="100")
    assert balance(chf) == 100000 - 9200 and balance(eur) == 5000 + 10000

    # Leitwährung wechseln: nur Administratoren
    r = admin.post("/admin/einstellungen", data={"csrf": admin.csrf, "base_currency": "EUR"})
    assert "Einstellungen sind gespeichert" in r.text and "Stand 01.01.2020" in r.text
    assert kpis(admin)[0] == "EUR 1’258.89"            # 908 / 0.9 + 150 + 100
    assert admin.post("/admin/einstellungen", data={"csrf": admin.csrf, "base_currency": "ABC"}).status_code == 400


def test_konto_aendern_schliessen_loeschen(admin):
    acc = add_account(admin, opening_balance="50")
    url = "/haushalt/konten/{}/bearbeiten".format(acc)
    form = {"csrf": admin.csrf, "name": "Privatkonto", "kind": "bank", "currency": "EUR", "opening_balance": "-75.50"}
    assert admin.post(url, data=form, follow_redirects=False).status_code == 303
    row = raw_account(acc)
    assert (row["name"], row["currency"], row["opening_balance"]) == ("Privatkonto", "EUR", -7550)
    assert 'name="opening_balance" value="-75.50"' in admin.get(url).text

    add_tx(admin, acc, "10")
    admin.post(url, data=dict(form, currency="USD"))                     # mit Buchungen bleibt die Währung
    assert "lässt sich nicht mehr ändern" in admin.get(url).text
    assert raw_account(acc)["currency"] == "EUR"
    r = admin.post(url, data={"csrf": admin.csrf, "action": "delete"})
    assert r.status_code == 400 and "lässt sich nicht löschen" in r.text

    # geschlossen: zählt nicht mehr zum Guthaben und steht nicht mehr zur Wahl
    other = add_account(admin, "Zweites", opening_balance="10")
    admin.post(url, data=dict(form, closed="1"))
    assert kpis(admin)[0] == "CHF 10.00"
    new = admin.get("/haushalt/buchungen/neu").text
    assert "Privatkonto" not in new and "Zweites (CHF)" in new
    assert "geschlossen" in admin.get("/haushalt").text

    r = admin.post("/haushalt/konten/{}/bearbeiten".format(other), data={"csrf": admin.csrf, "action": "delete"})
    assert "ist gelöscht" in r.text
    assert admin.get("/haushalt/konten/{}".format(other)).status_code == 404


def test_kategorien_verschieben_und_umhaengen(admin, make_user):
    def change(c=admin, **kw):
        return c.post("/haushalt/kategorien", data=dict(kw, csrf=c.csrf))

    for name in ("Tiere", "Garten"):
        change(action="add", name=name)
    tiere, garten = category("Tiere"), category("Garten")
    for name, parent in (("Futter", tiere), ("Tierarzt", tiere), ("Spielzeug", tiere), ("Pflanzen", garten)):
        change(action="add", name=name, parent_id=str(parent))
    futter, arzt, spiel, pflanzen = (category(n) for n in ("Futter", "Tierarzt", "Spielzeug", "Pflanzen"))

    def children(parent):
        with db.get() as conn:
            return [c["name"] for g in ledger.categories(conn, 1) if g["id"] == parent for c in g["children"]]

    def tops():
        with db.get() as conn:
            return [g["name"] for g in ledger.categories(conn, 1)]

    # Reihenfolge in der Gruppe
    assert children(tiere) == ["Futter", "Tierarzt", "Spielzeug"]
    assert change(action="move", id=str(spiel), parent=str(tiere), order="{},{},{}".format(spiel, futter, arzt)).status_code == 200
    assert children(tiere) == ["Spielzeug", "Futter", "Tierarzt"]
    # in eine andere Gruppe, an eine bestimmte Stelle
    change(action="move", id=str(arzt), parent=str(garten), order="{},{}".format(arzt, pflanzen))
    assert children(garten) == ["Tierarzt", "Pflanzen"] and children(tiere) == ["Spielzeug", "Futter"]
    # Reihenfolge der Gruppen: «Garten» ganz nach vorn
    before = tops()
    with db.get() as conn:
        ids = [g["id"] for g in ledger.categories(conn, 1)]
    change(action="move", id=str(garten), parent="", order=",".join(str(i) for i in [garten] + [i for i in ids if i != garten]))
    assert tops() == ["Garten"] + [n for n in before if n != "Garten"]
    # umhängen über das Feld beim Umbenennen; der Name darf dort nicht schon vergeben sein
    change(action="rename", id=str(spiel), name="Spielsachen", parent_id=str(garten))
    assert children(garten) == ["Tierarzt", "Pflanzen", "Spielsachen"]
    change(action="add", name="Pflanzen", parent_id=str(tiere))
    assert "gibt es an dieser Stelle schon" in change(action="move", id=str(pflanzen), parent=str(tiere), order="").text
    assert "Pflanzen" in children(garten)
    # Gruppen bleiben Gruppen, Kategorien hängen nur an Gruppen; Unsinn wird abgewiesen
    assert "nur zwei Ebenen" in change(action="move", id=str(garten), parent=str(tiere), order="").text
    assert change(action="move", id=str(futter), parent=str(arzt), order="").status_code == 400
    assert change(action="move", id="99999", parent="", order="").status_code == 400
    assert change(make_user("katleser", {"haushalt": 1}), action="move", id=str(futter), parent=str(garten), order="").status_code == 403
    # die Seite: Symbole und Griffe wie im Budget, je Gruppe ein eigener Abschnitt
    html = admin.get("/haushalt/kategorien").text
    assert '<tbody data-group="{}">'.format(garten) in html and 'data-cat="{}"'.format(futter) in html
    assert html.count("data-cat-edit") >= 5 and "data-cat-move" in html and 'title="Verschieben"' in html
    assert '<option value="{}" selected>Garten</option>'.format(garten) in html
    reader = make_user("katleser2", {"haushalt": 1}).get("/haushalt/kategorien").text
    assert "data-cat=" not in reader and "data-cat-move" not in reader and "Spielsachen" in reader
    with db.get() as conn:
        conn.execute("DELETE FROM categories WHERE id IN (?,?)", (tiere, garten))


def test_kategorien_aendern_das_budget_mit(admin):
    def change(**kw):
        return admin.post("/haushalt/kategorien", data=dict(kw, csrf=admin.csrf))

    for name in ("Tiere", "Garten"):
        change(action="add", name=name)
    tiere, garten = category("Tiere"), category("Garten")
    change(action="add", name="Futter", parent_id=str(tiere))
    futter = category("Futter")
    acc = add_account(admin)
    add_tx(admin, acc, "25", category_id=str(futter), counterparty="Zoohandel")
    from app import budget
    with db.get() as conn:
        budget.ensure_year(conn, 2026)
        budget.ensure_year(conn, 2027)
        for year in (2026, 2027):
            budget.save_line(conn, year, {"block": "variable", "grp": "Tiere", "name": "Futter", "fill": "40", "category_id": str(futter)})
        budget.save_line(conn, 2026, {"block": "variable", "grp": "tiere", "name": "Hundeschule", "fill": "60"})
        budget.save_line(conn, 2026, {"block": "variable", "grp": "Tiere", "name": "Futter für Gäste", "fill": "5", "category_id": str(futter)})
        budget.save_note(conn, 2026, {"id": 1, "display_name": "Admin"}, {"row": "g-variable-Tiere", "month": "0", "text": "Gruppe"})

    def lines(year=2026):
        with db.get() as conn:
            return sorted((r["grp"], r["name"]) for r in budget.lines(conn, year))

    # die Gruppe heisst neu: Im Budget heisst sie in allen Jahren mit, samt der Anmerkung zu ihrer Zeile
    change(action="rename", id=str(tiere), name="Haustiere")
    assert lines() == [("Haustiere", "Futter"), ("Haustiere", "Futter für Gäste"), ("Haustiere", "Hundeschule")]
    assert lines(2027) == [("Haustiere", "Futter")]
    with db.get() as conn:
        assert list(budget.notes(conn, 2026)) == ["g-variable-Haustiere"]
    # die Kategorie heisst neu: Zeilen, die an ihr hängen und wie sie hiessen, heissen mit – andere nicht
    change(action="rename", id=str(futter), name="Tierfutter")
    assert lines() == [("Haustiere", "Futter für Gäste"), ("Haustiere", "Hundeschule"), ("Haustiere", "Tierfutter")]
    # die Kategorie wechselt die Gruppe: Ihre Zeilen wechseln mit, die übrigen der alten Gruppe bleiben
    change(action="move", id=str(futter), parent=str(garten), order="")
    assert lines() == [("Garten", "Futter für Gäste"), ("Garten", "Tierfutter"), ("Haustiere", "Hundeschule")]
    assert lines(2027) == [("Garten", "Tierfutter")]
    # die Buchung folgt von selbst: Sie hängt an der Kategorie, nicht an ihrem Namen
    assert "Garten ›</span> Tierfutter" in admin.get("/haushalt/buchungen").text
    with db.get() as conn:
        conn.execute("DELETE FROM transactions")
        conn.execute("DELETE FROM categories WHERE id IN (?,?)", (tiere, garten))


def test_kategorien(admin):
    acc = add_account(admin)

    def change(**kw):
        return admin.post("/haushalt/kategorien", data=dict(kw, csrf=admin.csrf)).text

    assert "Die Kategorie ist gespeichert" in change(action="add", name="Haustiere")
    group = category("Haustiere")
    change(action="add", name="Futter", parent_id=str(group))
    change(action="add", name="Tierarzt", parent_id=str(group))
    assert "gibt es an dieser Stelle schon" in change(action="add", name="futter", parent_id=str(group))
    assert "gibt es an dieser Stelle schon" in change(action="add", name="HAUSTIERE")
    assert "nur zwei Ebenen" in change(action="add", name="Trockenfutter", parent_id=str(category("Futter")))
    assert "Bitte gib einen Namen an" in change(action="add", name="  ")
    assert "gibt es an dieser Stelle schon" in change(action="rename", id=str(category("Tierarzt")), name="Futter")
    change(action="rename", id=str(category("Tierarzt")), name="Tierärztin")
    html = admin.get("/haushalt/kategorien").text
    assert 'value="Tierärztin"' in html and 'value="Tierarzt"' not in html

    add_tx(admin, acc, "25", category_id=str(category("Futter")), counterparty="Fressnapf")
    assert "Haustiere ›</span> Futter" in admin.get("/haushalt/buchungen").text
    assert "Die Kategorie ist gelöscht" in change(action="delete", id=str(group))     # Gruppe samt Kategorien
    with db.get() as conn:
        assert not conn.execute("SELECT 1 FROM categories WHERE name IN ('Haustiere','Futter','Tierärztin')").fetchone()
        assert conn.execute("SELECT category_id FROM transactions").fetchone()[0] is None    # Buchung bleibt
    assert balance(acc) == -2500
    assert admin.post("/haushalt/kategorien", data={"csrf": admin.csrf, "action": "quatsch"}).status_code == 400


def test_nur_lesen(admin, make_user):
    acc = add_account(admin, opening_balance="500")
    add_tx(admin, acc, "12", counterparty="Bäckerei")
    with db.get() as conn:
        tx = conn.execute("SELECT id FROM transactions").fetchone()[0]
    c = make_user("leserin", {"haushalt": 1})
    for path in ("/haushalt", "/haushalt/buchungen", "/haushalt/konten/{}".format(acc), "/haushalt/kategorien",
                 "/haushalt/buchungen/{}".format(tx)):
        html = c.get(path)
        assert html.status_code == 200, path
        for word in ("Buchung erfassen", "Neues Konto", "Konto bearbeiten", "Umbenennen", "Buchung löschen", "Speichern"):
            assert word not in html.text, (path, word)
    assert "CHF 488.00" in c.get("/").text and "Bäckerei" in c.get("/haushalt").text
    assert "<fieldset class=\"plain\" disabled>" in c.get("/haushalt/buchungen/{}".format(tx)).text
    # Schreibwege sind zu – die Formulare und das Absenden
    for path in ("/haushalt/konten/neu", "/haushalt/buchungen/neu", "/haushalt/konten/{}/bearbeiten".format(acc)):
        assert c.get(path).status_code == 403, path
    posts = {"/haushalt/konten/neu": {"name": "X", "currency": "CHF"},
             "/haushalt/buchungen/neu": {"account_id": str(acc), "amount": "1", "booked_on": TODAY},
             "/haushalt/buchungen/{}".format(tx): {"action": "delete"},
             "/haushalt/konten/{}/bearbeiten".format(acc): {"name": "Y", "currency": "CHF"},
             "/haushalt/kategorien": {"action": "add", "name": "Neu"}}
    for path, data in posts.items():
        r = c.post(path, data=dict(data, csrf=c.csrf))
        assert r.status_code == 403 and "nichts ändern" in r.text, path
    assert balance(acc) == 48800
    assert c.get("/admin/einstellungen").status_code == 403
    assert c.post("/admin/einstellungen", data={"csrf": c.csrf, "base_currency": "EUR"}).status_code == 403


def test_ohne_recht_und_ohne_token(admin, make_user):
    acc = add_account(admin)
    c = make_user("fremd", {"budget": 2})
    for path in ("/haushalt", "/haushalt/buchungen", "/haushalt/konten/{}".format(acc), "/haushalt/kategorien"):
        assert c.get(path).status_code == 403, path
    assert c.post("/haushalt/buchungen/neu", data={"csrf": c.csrf, "account_id": str(acc), "amount": "1",
                                                   "booked_on": TODAY}).status_code == 403
    r = admin.post("/haushalt/buchungen/neu", data={"account_id": str(acc), "amount": "1", "booked_on": TODAY})
    assert r.status_code == 400 and balance(acc) == 0


def test_schreiben_als_benutzer_und_konto_loeschen(admin, make_user):
    c = make_user("schreiberin", {"haushalt": 2})
    acc = add_account(c, "Gemeinsames Konto")
    add_tx(c, acc, "99", counterparty="Baumarkt")
    assert "Baumarkt" in admin.get("/haushalt").text               # alle mit Recht am Modul sehen alle Konten
    # Wird das Konto der Benutzerin gelöscht, bleiben ihre Buchungen
    admin.post("/admin/benutzer/{}".format(user_id(admin, "schreiberin")), data={"csrf": admin.csrf, "action": "delete"})
    with db.get() as conn:
        assert conn.execute("SELECT created_by FROM transactions").fetchone()[0] is None
    assert balance(acc) == -9900


def test_weitere_erfassen(admin):
    acc = add_account(admin)
    r = add_tx(admin, acc, "5", again="1", next="/haushalt")
    assert r.headers["location"] == "/haushalt/buchungen/neu?konto={}&next=%2Fhaushalt".format(acc)
    html = admin.get(r.headers["location"]).text
    assert "Die Buchung ist gespeichert" in html and 'name="next" value="/haushalt"' in html
    assert re.search(r'<option value="{}"[^>]* selected'.format(acc), html)


def test_kredit_zaehlt_in_die_monatssummen(admin):
    acc = add_account(admin)
    add_tx(admin, acc, "400", type="loan", counterparty="Bank, Rate Autokredit")
    add_tx(admin, acc, "100", type="expense")
    assert kpis(admin)[1:] == ["CHF 0.00", "CHF 500.00", "CHF -500.00"]         # die Rate ist eine Ausgabe
    add_tx(admin, acc, "10000", direction="in", type="loan", counterparty="Bank, Auszahlung")
    assert kpis(admin)[1:] == ["CHF 10’000.00", "CHF 500.00", "CHF +9’500.00"]   # die Auszahlung eine Einnahme
    add_tx(admin, acc, "2000", type="investment")
    add_tx(admin, acc, "300", direction="in", type="investment")
    add_tx(admin, acc, "50", type="transfer")
    assert kpis(admin)[1:] == ["CHF 10’000.00", "CHF 500.00", "CHF +9’500.00"]   # Geldanlage und Übertrag nicht


def test_private_konten(admin, make_user):
    anna, ben = make_user("anna", {"haushalt": 2}), make_user("ben", {"haushalt": 2})
    shared = add_account(admin, "Haushaltskonto", opening_balance="1000")
    secret = add_account(anna, "Annas Geheimkonto", opening_balance="5000", sharing="private")
    add_tx(anna, secret, "77", counterparty="Juwelier Glanz", category_id=category("Geschenke"))
    with db.get() as conn:
        tx = conn.execute("SELECT id FROM transactions").fetchone()[0]
        assert [o["username"] for o in ledger.owners(conn, secret)] == ["anna"]

    # Anna sieht ihr Konto, gekennzeichnet als privat
    html = anna.get("/haushalt").text
    assert "Annas Geheimkonto" in html and ">privat<" in html and kpis(anna)[0] == "CHF 5’923.00"
    assert "Sichtbar nur für: Anna" in anna.get("/haushalt/konten/{}".format(secret)).text
    assert "CHF 5’923.00" in anna.get("/").text

    # Ben und der Administrator sehen weder Konto noch Buchung – nirgends
    for c in (ben, admin):
        for path in ("/haushalt", "/haushalt/buchungen", "/haushalt/buchungen?konto={}".format(secret),
                     "/haushalt/buchungen?q=Juwelier", "/haushalt/buchungen/neu", "/haushalt/kategorien", "/"):
            html = c.get(path).text
            # («Juwelier» steht als Suchwort in der Seite – geprüft wird das zweite Wort der Gegenpartei)
            assert "Geheimkonto" not in html and "Glanz" not in html, path
        assert kpis(c) == ["CHF 1’000.00", "CHF 0.00", "CHF 0.00", "CHF 0.00"]
        assert "CHF 1’000.00" in c.get("/").text and "5’923" not in c.get("/").text
        assert c.get("/haushalt/konten/{}".format(secret)).status_code == 404
        assert c.get("/haushalt/konten/{}/bearbeiten".format(secret)).status_code == 404
        assert c.get("/haushalt/buchungen/{}".format(tx)).status_code == 404
        # auch die Schreibwege: ändern, löschen, darauf buchen, als Gegenkonto wählen
        assert c.post("/haushalt/buchungen/{}".format(tx), data={"csrf": c.csrf, "action": "delete"}).status_code == 404
        assert c.post("/haushalt/buchungen/{}".format(tx), data={"csrf": c.csrf, "account_id": str(shared), "amount": "1",
                                                                 "booked_on": TODAY}).status_code == 404
        assert c.post("/haushalt/konten/{}/bearbeiten".format(secret),
                      data={"csrf": c.csrf, "name": "Meins", "currency": "CHF"}).status_code == 404
        assert "wähle ein Konto" in add_tx(c, secret, "5", expect=400).text
        assert "müssen verschieden" in add_tx(c, shared, "5", type="transfer", peer_account_id=str(secret), expect=400).text
        # die Zahl der Buchungen je Kategorie zählt Annas Buchung nicht mit
        assert re.search(r'kategorie={}">0<'.format(category("Geschenke")), c.get("/haushalt/kategorien").text)
    assert re.search(r'kategorie={}">1<'.format(category("Geschenke")), anna.get("/haushalt/kategorien").text)
    assert balance(secret) == 492300 and balance(shared) == 100000 and raw_account(secret)["name"] == "Annas Geheimkonto"

    # Übertrag vom privaten aufs gemeinsame Konto: Die anderen sehen ihre Seite, aber nicht den Namen des privaten
    add_tx(anna, secret, "200", type="transfer", peer_account_id=str(shared), text="Beitrag Haushalt")
    with db.get() as conn:
        mirror = dict(conn.execute("SELECT * FROM transactions WHERE account_id=?", (shared,)).fetchone())
    assert mirror["amount"] == 20000 and mirror["counterparty"] == ""
    html = ben.get("/haushalt/buchungen/{}".format(mirror["id"])).text
    assert "Konto, das du nicht siehst" in html and "Geheimkonto" not in html
    assert "Geheimkonto" not in ben.get("/haushalt").text and "Beitrag Haushalt" in ben.get("/haushalt").text
    assert "Gegenbuchung auf «Annas Geheimkonto»" in anna.get("/haushalt/buchungen/{}".format(mirror["id"])).text

    # Anna nimmt Ben dazu: Er sieht das Konto, der Administrator weiterhin nicht
    form = {"csrf": anna.csrf, "name": "Annas Geheimkonto", "kind": "bank", "currency": "CHF",
            "opening_balance": "5000", "sharing": "private", "owners": [str(uid("ben")), "99999"]}      # eine erfundene Nummer wird übergangen
    assert anna.post("/haushalt/konten/{}/bearbeiten".format(secret), data=form, follow_redirects=False).status_code == 303
    with db.get() as conn:
        assert [o["username"] for o in ledger.owners(conn, secret)] == ["anna", "ben"]     # Anna bleibt immer dabei
    assert "Annas Geheimkonto" in ben.get("/haushalt").text
    assert "Sichtbar nur für: Anna, Ben" in ben.get("/haushalt/konten/{}".format(secret)).text
    assert admin.get("/haushalt/konten/{}".format(secret)).status_code == 404
    # Ben ändert das Konto: Auch er bleibt dabei, selbst wenn er nur Anna ankreuzt – und Anna bleibt, weil angekreuzt
    ben.post("/haushalt/konten/{}/bearbeiten".format(secret), data=dict(form, csrf=ben.csrf, owners=[str(uid("anna"))]))
    with db.get() as conn:
        assert [o["username"] for o in ledger.owners(conn, secret)] == ["anna", "ben"]

    # gemeinsam machen: jetzt sehen es alle
    anna.post("/haushalt/konten/{}/bearbeiten".format(secret), data=dict(form, sharing="shared"))
    assert "Annas Geheimkonto" in admin.get("/haushalt").text and ">privat<" not in admin.get("/haushalt").text
    with db.get() as conn:
        assert ledger.owners(conn, secret) == []


def test_privates_konto_und_benutzer_loeschen(admin, make_user):
    carla, dario = make_user("carla", {"haushalt": 2}), make_user("dario", {"haushalt": 1})
    secret = add_account(carla, "Carlas Konto", sharing="private")
    url = "/admin/benutzer/{}".format(user_id(admin, "carla"))
    r = admin.post(url, data={"csrf": admin.csrf, "action": "delete"})
    assert "sieht als einzige Person private Konten (Anzahl: 1)" in r.text and "Carlas Konto" not in r.text
    assert carla.get("/haushalt").status_code == 200                     # das Konto gibt es noch

    # Gesperrt oder ohne Recht am Modul: Das Konto bleibt privat und fällt niemandem zu
    admin.post(url, data={"csrf": admin.csrf, "action": "save", "role": "user"})      # ohne active, ohne Rechte
    assert admin.get("/haushalt/konten/{}".format(secret)).status_code == 404
    assert dario.get("/haushalt/konten/{}".format(secret)).status_code == 404
    admin.post(url, data={"csrf": admin.csrf, "action": "save", "role": "user", "active": "1", "member_1": "1", "right_1_haushalt": "2"})
    carla = TestClient(app, headers=GERMAN)      # ihre alte Sitzung endete mit dem Sperren
    assert login(carla, "carla", "benutzer-passwort").status_code == 303
    assert "Carlas Konto" in carla.get("/haushalt").text

    # Carla nimmt Dario dazu – dann lässt sie sich löschen, und Dario behält das Konto
    carla.post("/haushalt/konten/{}/bearbeiten".format(secret), data={
        "csrf": carla.csrf, "name": "Carlas Konto", "currency": "CHF", "sharing": "private",
        "owners": [str(uid("dario"))]})
    assert "ist gelöscht" in admin.post(url, data={"csrf": admin.csrf, "action": "delete"}).text
    assert "Sichtbar nur für: Dario" in dario.get("/haushalt/konten/{}".format(secret)).text
    assert admin.get("/haushalt/konten/{}".format(secret)).status_code == 404


# --------------------------------------------------------------------------- #
# Mehrere Buchungen löschen
# --------------------------------------------------------------------------- #

def tx_ids(account_id):
    with db.get() as conn:
        return [r[0] for r in conn.execute("SELECT id FROM transactions WHERE account_id=? ORDER BY id", (account_id,))]


def bulk(c, expect=303, **data):
    r = c.post("/haushalt/buchungen/loeschen", data=dict(data, csrf=c.csrf), follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def test_ausgewaehlte_buchungen_loeschen(admin):
    acc = add_account(admin)
    for amount, party in (("10", "Kiosk"), ("20", "Kiosk"), ("30", "Bäckerei"), ("40", "Markt")):
        add_tx(admin, acc, amount, counterparty=party, booked_on="2026-03-0{}".format(int(amount) // 10))
    ids = tx_ids(acc)
    html = admin.get("/haushalt/konten/{}".format(acc)).text
    assert html.count('name="tx"') == 4 and "Ausgewählte löschen" in html and "Alle 4 dieser Liste löschen" in html
    assert 'name="tx"' not in admin.get("/haushalt").text                 # die Übersicht bleibt ohne Kästchen

    # Erst die Seite, die zeigt, was es trifft – gelöscht ist damit noch nichts
    r = bulk(admin, expect=200, tx=[str(ids[0]), str(ids[2])], next="/haushalt/konten/{}".format(acc))
    assert "Buchungen, die gelöscht werden: 2" in r.text and "01.03.2026 – 03.03.2026" in r.text
    assert "CHF -40.00" in r.text and 'name="expected" value="2"' in r.text
    assert len(tx_ids(acc)) == 4
    # Bestätigt: weg sind genau diese zwei
    r = bulk(admin, tx=[str(ids[0]), str(ids[2])], confirm="1", expected="2", next="/haushalt/konten/{}".format(acc))
    assert r.headers["location"] == "/haushalt/konten/{}".format(acc)
    assert "Gelöschte Buchungen: 2." in admin.get(r.headers["location"]).text
    assert tx_ids(acc) == [ids[1], ids[3]] and balance(acc) == -6000

    # Nichts angekreuzt, unbekannte Nummern, Unsinn: Meldung statt Fehler
    for chosen in ([], ["999999"], ["abc"]):
        r = bulk(admin, tx=chosen, confirm="1", expected="0")
        assert "Es ist keine Buchung ausgewählt." in admin.get(r.headers["location"]).text
    # Hat sich die Auswahl seit der Bestätigungsseite geändert, wird nichts gelöscht
    r = bulk(admin, tx=[str(ids[1]), str(ids[3]), str(ids[0])], confirm="1", expected="3")
    assert "Es wurde nichts gelöscht." in admin.get(r.headers["location"]).text and len(tx_ids(acc)) == 2
    # ohne Token nichts
    assert admin.post("/haushalt/buchungen/loeschen", data={"tx": str(ids[1]), "confirm": "1", "expected": "1"}).status_code == 400
    assert len(tx_ids(acc)) == 2


def test_alle_gefilterten_buchungen_loeschen(admin):
    acc, other = add_account(admin, opening_balance="1000"), add_account(admin, "Zweitkonto")
    for day in range(1, 8):
        add_tx(admin, acc, "5", counterparty="Kiosk" if day % 2 else "Markt", booked_on="2026-04-0{}".format(day))
    add_tx(admin, other, "9", counterparty="Kiosk", booked_on="2026-04-02")
    # Die Seite: nur für ein einzelnes Konto
    assert admin.get("/haushalt/buchungen/loeschen?q=Kiosk").status_code == 400
    assert "dieser Liste löschen" not in admin.get("/haushalt/buchungen?q=Kiosk").text
    assert "Alle 4 dieser Liste löschen" in admin.get("/haushalt/buchungen?konto={}&q=Kiosk".format(acc)).text
    r = admin.get("/haushalt/buchungen/loeschen?konto={}&q=Kiosk&von=2026-04-02".format(acc))
    assert "Buchungen, die gelöscht werden: 3" in r.text and "03.04.2026 – 07.04.2026" in r.text
    assert 'name="scope" value="filter"' in r.text and 'name="q" value="Kiosk"' in r.text
    # falsche erwartete Anzahl: nichts; ohne Konto: abgewiesen
    r = bulk(admin, scope="filter", konto=str(acc), q="Kiosk", von="2026-04-02", confirm="1", expected="4")
    assert "Es wurde nichts gelöscht." in admin.get(r.headers["location"]).text and len(tx_ids(acc)) == 7
    bulk(admin, expect=400, scope="filter", q="Kiosk", confirm="1", expected="5")
    r = bulk(admin, scope="filter", konto=str(acc), q="Kiosk", von="2026-04-02", confirm="1", expected="3")
    assert "Gelöschte Buchungen: 3." in admin.get(r.headers["location"]).text
    assert len(tx_ids(acc)) == 4 and len(tx_ids(other)) == 1
    # Das ganze Konto leeren: Der Anfangssaldo bleibt, die Meldung sagt es
    r = bulk(admin, scope="filter", konto=str(acc), confirm="1", expected="4", next="/haushalt/konten/{}?seite=3".format(acc))
    html = admin.get(r.headers["location"]).text
    assert "Gelöschte Buchungen: 4. «Lohnkonto» hat jetzt keine Buchungen mehr; der Anfangssaldo von CHF 1’000.00 gilt weiter." in html
    assert tx_ids(acc) == [] and balance(acc) == 100000 and "Keine Buchungen." in html
    # ein leeres Ergebnis gibt keine Bestätigungsseite
    r = admin.get("/haushalt/buchungen/loeschen?konto={}".format(acc), follow_redirects=False)
    assert r.status_code == 303


def test_blaettern_nach_dem_loeschen(admin):
    acc = add_account(admin)
    with db.get() as conn:
        conn.executemany("INSERT INTO transactions (account_id, booked_on, amount, type) VALUES (?,?,?,'expense')",
                         [(acc, "2026-01-01", -100 - i) for i in range(ledger.PAGE + 5)])
    html = admin.get("/haushalt/konten/{}?seite=2".format(acc)).text
    assert html.count('name="tx"') == 5
    ids = tx_ids(acc)[:5]            # die ältesten fünf stehen auf Seite 2
    r = bulk(admin, tx=[str(i) for i in ids], confirm="1", expected="5", next="/haushalt/konten/{}?seite=2".format(acc))
    html = admin.get(r.headers["location"]).text
    assert html.count('name="tx"') == ledger.PAGE and "Keine Buchungen." not in html      # zeigt wieder Seite 1


def test_uebertrag_beim_massenloeschen(admin):
    acc, spar = add_account(admin, opening_balance="1000"), add_account(admin, "Sparkonto", kind="savings")
    add_tx(admin, acc, "300", type="transfer", peer_account_id=str(spar), text="Sparen")
    add_tx(admin, acc, "20", counterparty="Kiosk")
    r = admin.get("/haushalt/buchungen/loeschen?konto={}".format(acc))
    assert "Gegenbuchung auf einem anderen Konto stehen bleibt: 1." in r.text
    # beide Seiten zusammen gewählt: kein Hinweis
    r = bulk(admin, expect=200, tx=[str(i) for i in tx_ids(acc) + tx_ids(spar)])
    assert "stehen bleibt" not in r.text and "Buchungen, die gelöscht werden: 3" in r.text
    assert r.text.count("<td>Lohnkonto</td>") == 1 and r.text.count("<td>Sparkonto</td>") == 1
    bulk(admin, scope="filter", konto=str(acc), confirm="1", expected="2")
    with db.get() as conn:
        assert [tuple(r) for r in conn.execute("SELECT account_id, peer_id, amount FROM transactions")] == [(spar, None, 30000)]


def test_massenloeschen_rechte_und_private_konten(admin, make_user):
    anna, ben = make_user("annaweg", {"haushalt": 2}), make_user("benweg", {"haushalt": 2})
    reader = make_user("leserweg", {"haushalt": 1})
    shared = add_account(admin, "Haushaltskonto")
    secret = add_account(anna, "Annas Geheimkonto", sharing="private")
    add_tx(admin, shared, "11", counterparty="Markt")
    add_tx(anna, secret, "77", counterparty="Juwelier Glanz")
    hidden, seen = tx_ids(secret)[0], tx_ids(shared)[0]

    # Nur lesen: keine Kästchen, keine Seite, kein Löschen
    html = reader.get("/haushalt/konten/{}".format(shared)).text
    assert 'name="tx"' not in html and "löschen" not in html
    assert reader.get("/haushalt/buchungen/loeschen?konto={}".format(shared)).status_code == 403
    bulk(reader, expect=403, tx=[str(seen)], confirm="1", expected="1")
    bulk(reader, expect=403, scope="filter", konto=str(shared), confirm="1", expected="1")

    # Ben und der Administrator kommen an Annas privates Konto nicht heran – weder über Nummern noch über Filter
    for c in (ben, admin):
        r = bulk(c, tx=[str(hidden)], confirm="1", expected="1")
        assert "Es ist keine Buchung ausgewählt." in c.get(r.headers["location"]).text
        r = bulk(c, expect=200, tx=[str(hidden), str(seen)])
        assert "Buchungen, die gelöscht werden: 1" in r.text and "Geheimkonto" not in r.text and "Glanz" not in r.text
        r = bulk(c, scope="filter", konto=str(secret), confirm="1", expected="1")
        assert "Es ist keine Buchung ausgewählt." in c.get(r.headers["location"]).text
        r = c.get("/haushalt/buchungen/loeschen?konto={}".format(secret), follow_redirects=False)
        assert r.status_code == 303
    assert tx_ids(secret) == [hidden] and tx_ids(shared) == [seen]
    # Anna selbst darf
    bulk(anna, scope="filter", konto=str(secret), confirm="1", expected="1")
    assert tx_ids(secret) == [] and tx_ids(shared) == [seen]


# --------------------------------------------------------------------------- #
# Eigentümer und Kontoart
# --------------------------------------------------------------------------- #

def test_eigentuemer_und_vorsorgekonto(admin, make_user):
    anna = make_user("annainhaber", {"haushalt": 2})
    lohn = add_account(admin, holder="  Anna   Muster ")
    spar = add_account(admin, "Sparkonto", kind="savings")
    saeule = add_account(admin, "Säule", kind="pillar3a", holder="Ben Muster")
    add_account(admin, "Karte", kind="card")
    assert raw_account(lohn)["holder"] == "Anna Muster" and raw_account(spar)["holder"] == ""
    assert raw_account(saeule)["kind"] == "pillar3a"
    # Übersicht: Spalte mit den Eigentümern, das Vorsorgekonto mit seinem Namen zwischen Spar- und Kartenkonto
    html = admin.get("/haushalt").text
    assert "<th>Eigentümer</th>" in html and "<td>Anna Muster</td>" in html and "<td>–</td>" in html
    assert "Vorsorgekonto 3a" in html
    assert html.index("Lohnkonto") < html.index("Sparkonto</a>") < html.index("Säule") < html.index("Karte</a>")
    assert "Vorsorgekonto 3a · Ben Muster" in admin.get("/haushalt/konten/{}".format(saeule)).text
    # Formular: Feld mit dem Wert, die neue Art in der Auswahl, vorhandene Eigentümer als Vorschlag
    html = admin.get("/haushalt/konten/{}/bearbeiten".format(lohn)).text
    assert 'name="holder" value="Anna Muster"' in html and '<option value="pillar3a">Vorsorgekonto 3a</option>' in html
    assert '<option value="Anna Muster">' in html and '<option value="Ben Muster">' in html
    # Ändern und leeren
    data = {"csrf": admin.csrf, "name": "Lohnkonto", "kind": "bank", "currency": "CHF", "holder": "Anna und Ben"}
    admin.post("/haushalt/konten/{}/bearbeiten".format(lohn), data=data)
    assert raw_account(lohn)["holder"] == "Anna und Ben"
    admin.post("/haushalt/konten/{}/bearbeiten".format(lohn), data=dict(data, holder=""))
    assert raw_account(lohn)["holder"] == ""
    # Der Eigentümer eines privaten Kontos taucht bei anderen nicht als Vorschlag auf
    add_account(anna, "Annas Geheimkonto", sharing="private", holder="Tante Geheim")
    assert "Tante Geheim" in anna.get("/haushalt/konten/neu").text
    for path in ("/haushalt/konten/neu", "/haushalt", "/"):
        assert "Tante Geheim" not in admin.get(path).text, path
    # ohne Eigentümer bleibt die Übersicht ohne die Spalte
    admin.post("/haushalt/konten/{}/bearbeiten".format(saeule), data={"csrf": admin.csrf, "name": "Säule", "kind": "pillar3a", "currency": "CHF"})
    assert "<th>Eigentümer</th>" not in admin.get("/haushalt").text and "<th>Eigentümer</th>" in anna.get("/haushalt").text


# --------------------------------------------------------------------------- #
# Kontoarten in den Einstellungen
# --------------------------------------------------------------------------- #

@pytest.fixture
def kinds_reset():
    """Die Kontoarten gehören zu den Einstellungen und überleben das Leeren der Konten: nach dem Test zurückstellen."""
    yield
    with db.get() as conn:
        conn.execute("DELETE FROM account_kinds")
        conn.executemany("INSERT INTO account_kinds (key, sort) VALUES (?,?)", [(k, n) for n, k in enumerate(ledger.KINDS, start=1)])


def kind(c, action, expect=303, **data):
    r = c.post("/admin/einstellungen", data=dict(data, csrf=c.csrf, action="kind_" + action), follow_redirects=False)
    assert r.status_code == expect, r.text
    return c.get("/admin/einstellungen").text if expect == 303 else r.text


def kind_rows():
    with db.get() as conn:
        return [(k["key"], k["name"]) for k in ledger.kinds(conn)]


def test_kontoarten_aendern_hinzufuegen_loeschen(admin, make_user, kinds_reset):
    assert kind_rows() == [(k, "") for k in ledger.KINDS]
    html = admin.get("/admin/einstellungen").text
    assert "Kontoarten" in html and 'value="Vorsorgekonto 3a"' in html and html.count('value="kind_rename"') == 6

    # Hinzufügen: ans Ende, mit eigenem Schlüssel; Namen sind einmalig und nicht leer
    assert "Die Kontoart ist hinzugefügt." in kind(admin, "add", name="  Freizügigkeit   2. Säule ")
    key, name = kind_rows()[-1]
    assert name == "Freizügigkeit 2. Säule" and key.startswith("k") and key not in ledger.KINDS
    assert "Eine Kontoart «freizügigkeit 2. säule» gibt es schon." in kind(admin, "add", name="freizügigkeit 2. säule")
    assert "braucht einen Namen" in kind(admin, "add", name="   ") and len(kind_rows()) == 7

    # Ein Konto dieser Art: Auswahl im Formular, Name in Übersicht und Kontoseite
    acc = add_account(admin, "Pensionskasse", kind=key)
    assert '<option value="{}" selected>Freizügigkeit 2. Säule</option>'.format(key) in admin.get("/haushalt/konten/{}/bearbeiten".format(acc)).text
    assert "Freizügigkeit 2. Säule" in admin.get("/haushalt").text
    assert "<p class=\"muted\">Freizügigkeit 2. Säule" in admin.get("/haushalt/konten/{}".format(acc)).text
    # eine unbekannte Art im Formular wird nicht gespeichert: Es gilt die erste der Liste
    assert raw_account(add_account(admin, "Unsinn", kind="gibtsnicht"))["kind"] == "bank"

    # Umbenennen: eigene und mitgelieferte; die mitgelieferte folgt danach nicht mehr der Sprache
    kind(admin, "rename", key=key, name="Freizügigkeit")
    assert "braucht einen Namen" in kind(admin, "rename", key=key, name="")
    assert "Die Kontoart ist gespeichert." in kind(admin, "rename", key="savings", name="Sparen")
    assert dict(kind_rows())["savings"] == "Sparen"
    english = TestClient(app, headers={"accept-language": "en"})
    assert login(english, "admin", "admin-test-passwort").status_code == 303
    html = english.get("/haushalt/konten/neu").text
    assert ">Sparen</option>" in html and ">Bank account</option>" in html and ">Freizügigkeit</option>" in html
    # Leeres Feld – oder der mitgelieferte Name in der eigenen Sprache – stellt die Übersetzung wieder her
    kind(admin, "rename", key="savings", name="")
    assert dict(kind_rows())["savings"] == "" and ">Savings account</option>" in english.get("/haushalt/konten/neu").text
    kind(admin, "rename", key="cash", name="Bargeld")
    assert dict(kind_rows())["cash"] == ""

    # Reihenfolge: nach oben und unten, an den Rändern ohne Wirkung; die Konten folgen ihr
    spar = add_account(admin, "Sparkonto", kind="savings")
    kind(admin, "up", key=key)
    kind(admin, "up", key=key)
    kind(admin, "down", key="bank")
    kind(admin, "up", key=kind_rows()[0][0])
    assert [k for k, _ in kind_rows()] == ["savings", "bank", "pillar3a", "card", key, "cash", "other"]
    html = admin.get("/haushalt").text
    assert html.index("Sparkonto</a>") < html.index("Unsinn</a>") < html.index("Pensionskasse</a>")

    # Löschen: Konten der Art bleiben, stehen ohne Art da und am Schluss; im Formular bleibt das so, bis man wählt
    assert "Die Kontoart ist gelöscht." in kind(admin, "delete", key=key)
    assert raw_account(acc)["kind"] == key and balance(acc) == 0
    html = admin.get("/haushalt").text
    assert html.index("Unsinn</a>") < html.index("Pensionskasse</a>") and "Freizügigkeit" not in html
    assert "<p class=\"muted\">–" in admin.get("/haushalt/konten/{}".format(acc)).text
    form = admin.get("/haushalt/konten/{}/bearbeiten".format(acc)).text
    assert '<option value="{}" selected>–</option>'.format(key) in form
    data = {"csrf": admin.csrf, "name": "Pensionskasse", "currency": "CHF"}
    admin.post("/haushalt/konten/{}/bearbeiten".format(acc), data=dict(data, kind=key))
    assert raw_account(acc)["kind"] == key
    admin.post("/haushalt/konten/{}/bearbeiten".format(acc), data=dict(data, kind="pillar3a"))
    assert raw_account(acc)["kind"] == "pillar3a"
    # eine mitgelieferte Art lässt sich ebenso löschen – die letzte nicht
    for k in ("bank", "pillar3a", "card", "cash", "other"):
        kind(admin, "delete", key=k)
    assert "Die letzte Kontoart lässt sich nicht löschen." in kind(admin, "delete", key="savings")
    assert kind_rows() == [("savings", "")]
    assert raw_account(add_account(admin, "Neu", kind="bank"))["kind"] == "savings"
    assert spar and admin.get("/haushalt").status_code == 200 and admin.get("/").status_code == 200

    # Unbekannter Schlüssel, unbekannte Aktion, kein Administrator
    kind(admin, "delete", expect=404, key="gibtsnicht")
    kind(admin, "sonstwas", expect=400, key="savings")
    user = make_user("keinadmin", {"haushalt": 2})
    assert user.get("/admin/einstellungen").status_code == 403
    kind(user, "add", expect=403, name="Heimlich")
    assert kind_rows() == [("savings", "")]
