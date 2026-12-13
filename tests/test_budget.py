"""Etappe E6: Budget – Jahresraster, Ist aus den Buchungen, Rückstellungstopf."""
from datetime import date
from html import unescape

import pytest

from app import budget, db, goals, ledger, loans, taxes

from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, category

pytestmark = pytest.mark.usefixtures("clean")
YEAR = 2026
TODAY = "2026-07-15"         # sechs Monate des Jahres sind vorbei


def line(c, expect=303, **data):
    form = {"csrf": c.csrf, "year": str(YEAR), "block": "fixed", "rhythm": "M", "first": "1"}
    form.update(data)
    r = c.post("/budget/zeile/neu", data=form, follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def grid(user="admin"):
    with db.get() as conn:
        uid = conn.execute("SELECT id FROM users WHERE username=?", (user,)).fetchone()[0]
        return budget.grid(conn, uid, YEAR, TODAY)


def block(data, key):
    return next(b for b in data["blocks"] if b["key"] == key)


def setup(admin):
    """Ein kleines Budget im Aufbau des Vorbilds: Einnahmen, feste Ausgaben, unregelmässige, Sparen."""
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(YEAR)})
    line(admin, block="income", name="Gehalt", fill="8'500")
    line(admin, block="income", name="13. Monatslohn", rhythm="Y", fill="6000", first="12")
    line(admin, block="fixed", grp="Wohnung", name="Miete", fill="1850", method="DA", category_id=str(category("Miete oder Hypothek")))
    line(admin, block="fixed", grp="Telefon", name="Handy Petra", fill="34", category_id=str(category("Telefon und Internet")), pattern="Mobil Petra")
    line(admin, block="fixed", grp="Telefon", name="Internet", fill="60", category_id=str(category("Telefon und Internet")))
    line(admin, block="irregular", grp="Haus", name="Nebenkosten", rhythm="Q", fill="900", first="3", method="UE")
    line(admin, block="irregular", grp="Versicherungen", name="Lebensversicherung", rhythm="Y", fill="9000", first="6")
    line(admin, block="saving", name="Säule 3a", rhythm="X", m2="700", m3="700")


def test_betrag_nach_rhythmus_verteilen():
    assert budget.distribute(100, "M", 1) == [100] * 12
    assert budget.distribute(100, "Q", 3) == [0, 0, 100, 0, 0, 100, 0, 0, 100, 0, 0, 100]
    assert budget.distribute(100, "H", 2) == [0, 100, 0, 0, 0, 0, 0, 100, 0, 0, 0, 0]
    assert budget.distribute(100, "Y", 12) == [0] * 11 + [100]
    assert budget.distribute(100, "X", 1) == [0] * 12 and budget.distribute(100, "M", 99) == [0] * 11 + [100]


def test_raster_und_saldo(admin):
    assert "Budget {} anlegen".format(2099) in admin.get("/budget?jahr=2099").text
    setup(admin)
    data = grid()
    assert block(data, "income")["plan"] == [850000] * 11 + [1450000]
    assert block(data, "fixed")["plan"] == [194400] * 12 and [g["name"] for g in block(data, "fixed")["groups"]] == ["Telefon", "Wohnung"]
    assert block(data, "irregular")["plan"] == [0, 0, 90000, 0, 0, 990000, 0, 0, 90000, 0, 0, 90000]
    # Rückstellung: ein Zwölftel von 12'600, auf 100 aufgerundet = 1'100 – als Zeile unter «Rückstellungen und Sparen»
    saving = block(data, "saving")
    assert [l["key"] if l["virtual"] else l["name"] for g in saving["groups"] for l in g["lines"]] == ["Säule 3a", "provision"]
    assert saving["plan"] == [110000, 180000, 180000] + [110000] * 9
    # Saldo = Einnahmen − Steuern − Sparen − feste Ausgaben − variable Ausgaben (die unregelmässigen zahlt der Topf)
    assert data["plan_saldo"][0] == 850000 - 110000 - 194400 and data["plan_saldo"][1] == 850000 - 180000 - 194400
    html = admin.get("/budget?jahr={}".format(YEAR)).text
    assert "Saldo nach Plan" in html and "Feste Ausgaben, unregelmässig" in html and "Rückstellung für unregelmässige Ausgaben" in html
    assert "Lebensversicherung" in html and "vierteljährlich · Überweisung" in html and ">8’500<" in html
    assert "Der Topf fällt ins Minus" in html                         # siehe nächster Test


def test_rueckstellungstopf(admin):
    setup(admin)
    pot = grid()["pot"]
    assert (pot["mode"], pot["twelfth"], pot["monthly"]) == ("twelfth", 110000, [110000] * 12)
    # Ende Juni: 6 × 1'100 − (900 + 900 + 9'000) = −4'200
    assert pot["pot"][:6] == [110000, 220000, 240000, 350000, 460000, -420000] and pot["lowest"] == -420000
    assert pot["safe"] == 180000                                      # 10'800 bis Juni ÷ 6 Monate
    r = admin.post("/budget", data={"csrf": admin.csrf, "action": "provision", "year": str(YEAR), "provision_mode": "safe"})
    assert "Die Rückstellung ist gespeichert" in r.text and "Der Topf fällt ins Minus" not in r.text
    pot = grid()["pot"]
    assert pot["monthly"] == [180000] * 12 and min(pot["pot"]) == 0 and pot["pot"][5] == 0
    # mit einem Polster aus dem Vorjahr reicht auch das Zwölftel
    admin.post("/budget", data={"csrf": admin.csrf, "action": "provision", "year": str(YEAR), "provision_mode": "twelfth",
                                "provision_start": "4'200"})
    pot = grid()["pot"]
    assert pot["lowest"] == 0 and pot["safe"] == 110000               # nie unter dem Zwölftel: sonst leert sich der Topf
    admin.post("/budget", data={"csrf": admin.csrf, "action": "provision", "year": str(YEAR), "provision_mode": "manual",
                                "provision_amount": "2000", "provision_start": "0"})
    assert grid()["pot"]["monthly"] == [200000] * 12
    assert "kein gültiger Betrag" in admin.post("/budget", data={"csrf": admin.csrf, "action": "provision", "year": str(YEAR),
                                                                 "provision_start": "viel"}).text


def test_pfeil_vergleicht_geplant_und_gebucht():
    """Der Pfeil vor der Zahl eines Monats: grün, wenn gebucht und im Plan; rot, wenn mehr hinausging oder weniger
    hereinkam als geplant – oder wenn der Monat vorbei ist und nichts gebucht wurde."""
    cases = {("variable", 24000, 9100, True, True): "ok", ("variable", 24000, 24000, True, False): "ok",
             ("variable", 24000, 31700, True, True): "over", ("fixed", 24000, 24001, False, False): "over",
             ("saving", 41000, 45000, True, True): "over", ("income", 610000, 610000, True, True): "ok",
             ("income", 610000, 640000, True, True): "ok", ("income", 610000, 570000, True, False): "short",
             ("variable", 24000, 0, True, True): "missing", ("variable", 24000, 0, True, False): "",      # der Monat läuft noch
             ("variable", 24000, 0, False, True): "", ("variable", 0, 3300, True, True): "", ("income", 0, 0, True, True): ""}
    for args, wanted in cases.items():
        assert budget.mark(*args) == wanted, args


def test_ist_aus_den_buchungen(admin):
    setup(admin)
    acc = add_account(admin)
    euro = add_account(admin, "Euro", currency="EUR")
    with db.get() as conn:
        conn.execute("INSERT INTO fx_rates VALUES ('CHF', '2020-01-01', 0.9)")
    add_tx(admin, acc, "8500", direction="in", type="salary", counterparty="Arbeitgeber", booked_on="2026-01-25",
           category_id=category("Lohn"))
    add_tx(admin, acc, "1850", counterparty="Verwaltung", booked_on="2026-01-02", category_id=category("Miete oder Hypothek"))
    add_tx(admin, acc, "1850", counterparty="Verwaltung", booked_on="2026-02-02", category_id=category("Miete oder Hypothek"))
    add_tx(admin, acc, "34", counterparty="Mobil Petra AG", booked_on="2026-01-05", category_id=category("Telefon und Internet"))
    add_tx(admin, acc, "75", counterparty="Netzbetreiber", booked_on="2026-01-06", category_id=category("Telefon und Internet"))
    add_tx(admin, euro, "100", counterparty="Supermarkt", booked_on="2026-01-10", category_id=category("Lebensmittel"))   # 90 CHF
    add_tx(admin, acc, "500", counterparty="Sparkonto", booked_on="2026-01-12", type="transfer")           # zählt nirgends
    add_tx(admin, acc, "40", counterparty="Laden", booked_on="2025-12-30", category_id=category("Lebensmittel"))   # anderes Jahr
    # Gehalt hat noch keine Kategorie an der Zeile: Die Buchung erscheint als «ohne Budgetzeile»
    data = grid()
    assert block(data, "income")["loose"][0] == 850000 and block(data, "income")["actual"][0] == 0
    lohn = category("Lohn")
    with db.get() as conn:
        conn.execute("UPDATE budget_lines SET category_id=? WHERE name='Gehalt'", (lohn,))
    data = grid()
    lines = {l["name"]: l for b in data["blocks"] for g in b["groups"] for l in g["lines"] if not l["virtual"]}
    assert lines["Gehalt"]["actual"][0] == 850000 and block(data, "income")["loose"][0] == 0
    assert lines["Miete"]["actual"][:3] == [185000, 185000, 0]
    assert lines["Handy Petra"]["actual"][0] == 3400              # das Stichwort trennt zwei Zeilen derselben Kategorie
    assert lines["Internet"]["actual"][0] == 7500
    assert block(data, "variable")["loose"][0] == 9000            # Lebensmittel: nicht budgetiert, in Leitwährung umgerechnet
    # Haken: gebucht, wo geplant war; «fehlt», wenn der Monat vorbei ist (heute ist Mitte Juli)
    assert lines["Miete"]["marks"][:8] == ["ok", "ok", "missing", "missing", "missing", "missing", "", ""]
    # eine Zeile ohne Kategorie und Stichwort kann keine Buchung bekommen: kein «fehlt»
    assert lines["Nebenkosten"]["marks"][2] == "" and lines["Nebenkosten"]["marks"][8] == ""
    # Saldo nach Buchungen im Januar: 8'500 − 1'850 − 34 − 75 − 90 (ohne den Übertrag)
    assert data["actual_saldo"][0] == 850000 - 185000 - 3400 - 7500 - 9000 and data["has_actual"]
    html = admin.get("/budget?jahr={}".format(YEAR)).text
    assert "Saldo nach Buchungen" in html and "Ausgaben ohne Budgetzeile" in html and "mark-ok" in html
    # geplant gegen gebucht: ein Pfeil gleich vor der Zahl des Monats, kein Rand an der Zelle
    marks = [mark for b in data["main"] + [data["irregular"]] for g in b["groups"] for line in g["lines"] for mark in line["marks"]]
    assert html.count('<span class="trend ok" role="img" aria-label="Gebucht und im Plan"') == marks.count("ok") >= 2
    # die Seite rechnet mit dem echten Heute, «grid» oben mit Mitte Juli: Auf der Seite fehlt darum eher mehr
    assert html.count('<span class="trend missing" role="img" aria-label="Geplant, aber der Monat ist vorbei und nichts gebucht"') \
        >= marks.count("missing") >= 4
    assert '<span class="trend ok" role="img" aria-label="Gebucht und im Plan" title="Gebucht und im Plan"></span>1’850' in html
    # der Pfeil vergleicht den Betrag: mehr ausgegeben oder weniger eingenommen als geplant zeigt rot nach unten
    assert lines["Internet"]["marks"][0] == "over" and lines["Handy Petra"]["marks"][0] == "ok"         # 75 statt 60; 34 wie geplant
    assert 'title="Mehr gebucht als geplant"></span>60<span class="ist over">75</span>' in html and 'class="trend short"' not in html
    add_tx(admin, acc, "1900", counterparty="Verwaltung", booked_on="2026-03-02", category_id=category("Miete oder Hypothek"))
    add_tx(admin, acc, "8000", direction="in", type="salary", counterparty="Arbeitgeber", booked_on="2026-02-25", category_id=lohn)
    data = grid()
    lines = {l["name"]: l for b in data["blocks"] for g in b["groups"] for l in g["lines"] if not l["virtual"]}
    assert lines["Miete"]["marks"][:4] == ["ok", "ok", "over", "missing"] and lines["Gehalt"]["marks"][:2] == ["ok", "short"]
    html = admin.get("/budget?jahr={}".format(YEAR)).text
    assert html.count('<span class="trend over" role="img" aria-label="Mehr gebucht als geplant"') == 2
    assert html.count('<span class="trend short" role="img" aria-label="Weniger eingenommen als geplant"') == 1
    # wo der Pfeil rot ist, weil der Betrag abweicht, ist es auch die kleine Zahl darunter
    assert 'title="Mehr gebucht als geplant"></span>1’850<span class="ist over">1’900</span>' in html
    assert 'title="Weniger eingenommen als geplant"></span>8’500<span class="ist over">8’000</span>' in html
    assert 'class="num mark-"' not in html and 'class="num mark- ' not in html
    assert 'class="ist over">75<' in html                         # mehr ausgegeben als geplant


def test_zeile_aendern_und_loeschen(admin):
    setup(admin)
    with db.get() as conn:
        lid = conn.execute("SELECT id FROM budget_lines WHERE name='Miete'").fetchone()[0]
    html = admin.get("/budget/zeile/{}".format(lid)).text
    assert 'name="m1" value="1850.00"' in html and 'value="Wohnung"' in html
    months = {"m{}".format(m): "1900" for m in range(1, 13)}
    months["m7"] = ""
    r = admin.post("/budget/zeile/{}".format(lid), data=dict(months, csrf=admin.csrf, name="Miete neu", block="fixed", rhythm="M",
                                                           grp="Wohnung"), follow_redirects=False)
    assert r.status_code == 303 and budget.line(db.connect(), lid)["months"] == [190000] * 6 + [0] + [190000] * 5
    r = admin.post("/budget/zeile/{}".format(lid), data={"csrf": admin.csrf, "name": "Miete neu", "m1": "abc"})
    assert r.status_code == 400 and "«abc» ist kein gültiger Betrag" in r.text
    assert line(admin, name=" ", expect=400).status_code == 400
    assert "«Miete neu» ist gelöscht" in admin.post("/budget/zeile/{}".format(lid), data={"csrf": admin.csrf, "action": "delete"}).text
    assert admin.get("/budget/zeile/{}".format(lid)).status_code == 404


def test_jahr_uebernehmen(admin):
    setup(admin)
    r = admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": "2027", "copy_from": str(YEAR)})
    assert "Budget 2027 angelegt: 8 Zeilen aus 2026 übernommen" in r.text
    with db.get() as conn:
        assert budget.grid(conn, 1, 2027, TODAY)["plan_saldo"] == budget.grid(conn, 1, YEAR, TODAY)["plan_saldo"]
    assert "Das Budget 2027 hat schon Zeilen" in admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": "2027",
                                                                             "copy_from": str(YEAR)}).text
    assert 'href="/budget?jahr=2027"' in admin.get("/budget").text


def test_jahr_loeschen(admin, make_user):
    setup(admin)
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": "2027", "copy_from": str(YEAR)})
    html = unescape(admin.get("/budget?jahr=2027").text)
    assert "Budget 2027 löschen" in html and "Budget 2027 mit 8 Zeilen löschen?" in html
    reader = make_user("jahrleser", {"budget": 1})
    assert "Budget 2027 löschen" not in unescape(reader.get("/budget?jahr=2027").text)
    assert reader.post("/budget", data={"csrf": reader.csrf, "action": "delete_year", "year": "2027"}).status_code == 403
    r = admin.post("/budget", data={"csrf": admin.csrf, "action": "delete_year", "year": "2027"})
    assert "Budget 2027 ist gelöscht (8 Zeilen)" in unescape(r.text) and 'href="/budget?jahr=2027"' not in r.text
    with db.get() as conn:
        assert budget.years(conn) == [YEAR] and budget.line_count(conn, YEAR) == 8
        assert conn.execute("SELECT COUNT(*) FROM budget_lines").fetchone()[0] == 8
        assert conn.execute("SELECT COUNT(*) FROM budget_amounts a LEFT JOIN budget_lines l ON l.id=a.line_id "
                            "WHERE l.id IS NULL").fetchone()[0] == 0
        before = budget.grid(conn, 1, YEAR, TODAY)["plan_saldo"]
    # ein Jahr, das es nicht (mehr) gibt
    r = admin.post("/budget", data={"csrf": admin.csrf, "action": "delete_year", "year": "2027"})
    assert "Für dieses Jahr gibt es noch kein Budget" in unescape(r.text)
    assert grid()["plan_saldo"] == before


def test_raster_zum_aufklappen_mit_symbolen(admin, make_user):
    setup(admin)
    with db.get() as conn:
        lid = conn.execute("SELECT id FROM budget_lines WHERE name='Miete'").fetchone()[0]
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    # Blöcke und Gruppen klappen; die Zeilen hängen an ihrer Gruppe, sonst am Block
    assert 'data-key="b-fixed" data-parent=""' in html and 'data-key="g-fixed-Telefon" data-parent="b-fixed"' in html
    assert html.count('data-parent="g-fixed-Telefon"') == 2 and html.count('data-parent="b-income"') == 2
    assert html.count('class="tw"') == 8                      # vier Blöcke mit Zeilen, vier Gruppen
    assert [g["plan"] for g in block(grid(), "fixed")["groups"] if g["name"] == "Telefon"] == [[9400] * 12]
    # zwei Symbole vor jeder eigenen Zeile – nicht vor der Rückstellung, die von selbst entsteht
    assert '<a href="/budget/zeile/{}" title="Zeile bearbeiten"'.format(lid) in html
    assert 'action="/budget/zeile/{}" data-confirm="Zeile «Miete» löschen?"'.format(lid) in html
    assert html.count('title="Zeile bearbeiten"') == 8 == html.count('title="Zeile löschen"')
    assert "Rückstellung für unregelmässige Ausgaben" in html
    # der Topf hat dieselben Spalten wie das Raster, mit der Summe des Jahres
    assert html.count('<colgroup><col class="c-name">') == 2 and html.count(">Jahr</th>") == 2
    pot = html[html.index("Rückstellungstopf</h2>"):]
    assert ">13’200</td>" in pot and ">12’600</td>" in pot and 'title="Stand am Jahresende">600</td>' in pot
    # wer nur liest, klappt auch – aber ohne Symbole
    html = unescape(make_user("rasterleser", {"budget": 1}).get("/budget?jahr={}".format(YEAR)).text)
    assert html.count('class="tw"') == 8 and "Zeile bearbeiten" not in html and "row-tools" not in html


def lines_of(data, key):
    return {g["name"]: [l["name"] for l in g["lines"]] for g in block(data, key)["groups"]}


def test_zeilen_verschieben(admin, make_user):
    setup(admin)
    with db.get() as conn:
        ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM budget_lines")}
    before = grid()

    def move(c, name, block_key, grp, order, expect=200):
        r = c.post("/budget", data={"csrf": c.csrf, "action": "move", "year": str(YEAR), "line": str(ids.get(name, name)),
                                    "block": block_key, "grp": grp, "order": ",".join(str(ids[n]) for n in order)})
        assert r.status_code == expect, r.text
    # in eine andere Gruppe desselben Blocks, vor die Zeile, die dort schon steht
    move(admin, "Internet", "fixed", "Wohnung", ["Internet", "Miete"])
    assert lines_of(grid(), "fixed") == {"Wohnung": ["Internet", "Miete"], "Telefon": ["Handy Petra"]}
    move(admin, "Internet", "fixed", "Wohnung", ["Miete", "Internet"])                    # … und dahinter
    assert lines_of(grid(), "fixed")["Wohnung"] == ["Miete", "Internet"] and grid()["plan_saldo"] == before["plan_saldo"]
    # in einen anderen Block, ohne Gruppe: Die Beträge wandern mit
    move(admin, "Miete", "variable", "", ["Miete"])
    data = grid()
    assert lines_of(data, "variable") == {"": ["Miete"]} and block(data, "variable")["plan"] == [185000] * 12
    assert data["plan_saldo"] == before["plan_saldo"]                                       # beide Blöcke zählen im Saldo
    # zu den unregelmässigen: Die zahlt der Topf, im Saldo fehlen sie – dafür steigt die Rückstellung
    move(admin, "Miete", "irregular", "Haus", ["Nebenkosten", "Miete"])
    data = grid()
    assert lines_of(data, "irregular")["Haus"] == ["Nebenkosten", "Miete"]
    # 12'600 + 12 × 1'850 = 34'800 im Jahr: ein Zwölftel sind 2'900 statt 1'100
    assert data["pot"]["twelfth"] == 290000 and data["plan_saldo"][0] == before["plan_saldo"][0] + 185000 - 180000
    # wer nur liest, verschiebt nichts; eine fremde Zeile, ein Block, den es nicht gibt
    reader = make_user("schiebeleser", {"budget": 1})
    move(reader, "Internet", "fixed", "", ["Internet"], expect=403)
    move(admin, 99999, "fixed", "", [], expect=400)
    move(admin, "Internet", "quatsch", "", ["Internet"], expect=400)
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": "2027"})
    r = admin.post("/budget", data={"csrf": admin.csrf, "action": "move", "year": "2027", "line": str(ids["Internet"]),
                                    "block": "fixed", "grp": "", "order": ""})
    assert r.status_code == 400 and lines_of(grid(), "fixed") == {"Wohnung": ["Internet"], "Telefon": ["Handy Petra"]}


def test_reihenfolge_der_bloecke(admin, make_user):
    setup(admin)
    assert [b["key"] for b in grid()["main"]] == ["income", "tax", "saving", "fixed", "variable"] == budget.MAIN
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    main, pot = html.split("Rückstellungstopf</h2>")
    # die unregelmässigen stehen beim Topf, mit ihren Zeilen; das Raster darüber hat die übrigen fünf Blöcke
    assert 'data-block="irregular"' in pot and "Lebensversicherung" in pot and 'data-block="irregular"' not in main
    assert [main.index('data-block="{}"'.format(k)) for k in budget.MAIN] == sorted(main.index('data-block="{}"'.format(k)) for k in budget.MAIN)
    assert "Rückstellungen und Sparen" in main and "Sparen und Anlage" not in html
    assert main.count(" data-drag ") == 5 and " data-drag " not in pot and '<tr class="saldo plan" ' in main

    def order(c, keys):
        return c.post("/budget", data={"csrf": c.csrf, "action": "blocks", "year": str(YEAR), "order": keys})
    assert order(admin, "income,fixed,variable,tax,saving").status_code == 200
    assert [b["key"] for b in grid()["main"]] == ["income", "fixed", "variable", "tax", "saving"]
    main = unescape(admin.get("/budget?jahr={}".format(YEAR)).text).split("Rückstellungstopf</h2>")[0]
    assert main.index('data-block="variable"') < main.index('data-block="tax"') < main.index('data-block="saving"')
    # die Reihenfolge gilt für alle Jahre; der Saldo bleibt, wie er ist
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": "2027"})
    with db.get() as conn:
        assert [b["key"] for b in budget.grid(conn, 1, 2027, TODAY)["main"]] == ["income", "fixed", "variable", "tax", "saving"]
    # nur ganze Reihenfolgen: jeder Block des Rasters genau einmal, kein fremder
    for bad in ("income,fixed", "income,fixed,variable,tax,saving,irregular", "income,income,fixed,variable,tax", ""):
        assert order(admin, bad).status_code == 400
    assert order(make_user("blockleser", {"budget": 1}), "income,tax,saving,fixed,variable").status_code == 403
    assert [b["key"] for b in grid()["main"]] == ["income", "fixed", "variable", "tax", "saving"]


def test_rechnung_des_saldos(admin):
    setup(admin)
    data = grid()
    steps = data["formula"]
    assert [s["key"] for s in steps] == ["income", "tax", "saving", "fixed", "variable", "saldo"]
    amounts = {s["key"]: s["amount"] for s in steps}
    assert amounts["income"] == 10800000 and amounts["fixed"] == 12 * 194400 and amounts["saving"] == 140000 + 12 * 110000
    assert amounts["saldo"] == amounts["income"] - amounts["tax"] - amounts["saving"] - amounts["fixed"] - amounts["variable"]
    assert amounts["saldo"] == sum(data["plan_saldo"])
    # die Treppe: Einnahmen über die ganze Breite, jeder Abzug schliesst links an den vorigen an, der Saldo beginnt bei null
    assert (steps[0]["x"], steps[0]["w"]) == (0, 100) and steps[-1]["x"] == 0
    assert all(0 <= s["x"] <= 100 and 0 <= s["x"] + s["w"] <= 100.5 for s in steps)
    assert steps[2]["x"] + steps[2]["w"] == pytest.approx(steps[1]["x"], abs=0.02)
    # mehr geplant, als hereinkommt: Der Saldo steht links der Null
    below = budget.formula([{"key": "income", "plan": [1000] * 12}, {"key": "fixed", "plan": [1500] * 12}])
    assert below[-1]["amount"] == -6000 and below[0]["x"] > 0 and below[-1]["x"] == 0 and below[-1]["w"] == pytest.approx(below[0]["x"], abs=0.02)
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    assert "So entsteht der Saldo nach Plan" in html and html.count('<svg class="calc-bar"') == 6
    assert '<span class="op">=</span>Saldo nach Plan' in html and '<span class="op">−</span>Steuern' in html


def test_kredite_stehen_in_ihrer_gruppe(admin):
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(YEAR)})
    line(admin, block="fixed", grp="Wohnung", name="Miete", fill="1850")
    line(admin, block="fixed", name="Ohne Gruppe", fill="10")
    with db.get() as conn:
        loans.save(conn, {"name": "Auto-Leasing", "kind": "leasing", "amount": "14400", "start_on": "2026-03-01",
                          "instalment": "400"}, 1)
        data = budget.grid(conn, 1, YEAR, TODAY, loan_group="Kredite")
    assert lines_of(data, "fixed") == {"": ["Ohne Gruppe"], "Wohnung": ["Miete"], "Kredite": ["Auto-Leasing"]}
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    assert 'data-key="g-fixed-Kredite" data-parent="b-fixed" data-group="Kredite"' in html
    assert html.count('data-parent="g-fixed-Kredite"') == 1
    # eine eigene Zeile darf in dieselbe Gruppe; die Zeile des Kredits selbst lässt sich nicht ziehen
    line(admin, block="fixed", grp="Kredite", name="Privatdarlehen", fill="100")
    with db.get() as conn:
        assert lines_of(budget.grid(conn, 1, YEAR, TODAY, loan_group="Kredite"), "fixed")["Kredite"] == ["Privatdarlehen", "Auto-Leasing"]
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    assert html.count("data-line=") == 3 and html.count('title="Zeile verschieben"') == 3


def test_durchschnitt_je_monat(admin):
    setup(admin)
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    main, pot = html.split("Rückstellungstopf</h2>")
    # beide Tabellen haben rechts von «Jahr» die Spalte «Ø Monat»: die Summe des Jahres durch zwölf
    assert main.count(">Ø Monat</th>") == 1 == pot.count(">Ø Monat</th>") and html.count('<col class="c-avg">') == 2
    assert '<td class="num total ">108’000</td><td class="num avg ">9’000</td>' in main          # Einnahmen
    assert '<td class="num total">6’000</td>\n    <td class="num avg">500</td>' in main          # 13. Monatslohn
    saldo = sum(grid()["plan_saldo"])
    assert '<td class="num avg pos">{}</td>'.format(budget.money.whole(round(saldo / 12))) in main
    assert '<td class="num total">13’200</td><td class="num avg">1’100</td>' in pot                # Einlage
    assert '<td class="num total ">12’600</td><td class="num avg ">1’050</td>' in pot              # unregelmässige
    # beim Stand: der Durchschnitt der zwölf Stände, nicht ein Zwölftel des Jahresendes
    levels = grid()["pot"]["pot"]
    assert 'title="Durchschnitt der zwölf Stände">{}</td>'.format(budget.money.whole(round(sum(levels) / 12))) in pot


def test_gruppe_aus_dem_haushaltsbuch(admin, make_user):
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(YEAR)})
    with db.get() as conn:
        top = [g["name"] for g in ledger.categories(conn, 1)]
    assert len(top) > 2
    line(admin, name="Alt", grp="Nur hier")                                    # eine Gruppe, die es nur im Budget gibt
    html = unescape(admin.get("/budget/zeile/neu?jahr={}".format(YEAR)).text)
    # die Gruppe ist eine Auswahl: die oberste Ebene der Kategorien, daneben was es nur im Budget gibt
    assert '<select name="grp" id="grp">' in html and 'name="grp" value=' not in html and "<datalist" not in html
    assert all('<option value="{0}">{0}</option>'.format(name) in html for name in top)
    ledger_part, budget_part = html.split('<optgroup label="Nur im Budget">')
    assert '<optgroup label="Gruppen aus dem Haushaltsbuch">' in ledger_part and '<option value="Nur hier">' in budget_part
    assert 'data-grp-add title="Neue Gruppe anlegen"' in html and 'name="grp_category"' in html
    # gewählt ist die Gruppe der Zeile, Gross- und Kleinschreibung gleich
    line(admin, name="Gewählt", grp=top[1].upper())
    with db.get() as conn:
        lid = conn.execute("SELECT id FROM budget_lines WHERE name='Gewählt'").fetchone()[0]
    assert '<option value="{0}" selected>{0}</option>'.format(top[1]) in unescape(admin.get("/budget/zeile/{}".format(lid)).text)
    # eine neue Gruppe geht der Auswahl vor – und entsteht auf Wunsch auch im Haushaltsbuch
    def saved(**data):                                                       # speichern und der Weiterleitung folgen
        form = {"csrf": admin.csrf, "year": str(YEAR), "block": "fixed", "rhythm": "M", "first": "1"}
        return unescape(admin.post("/budget/zeile/neu", data=dict(form, **data)).text)
    assert "«Hund» ist gespeichert. Die Gruppe «Haustiere» gibt es jetzt auch im Haushaltsbuch" in saved(name="Hund", grp=top[0], grp_new=" Haustiere ",
                                                                                 grp_category="1")
    with db.get() as conn:
        assert conn.execute("SELECT grp FROM budget_lines WHERE name='Hund'").fetchone()[0] == "Haustiere"
        assert conn.execute("SELECT COUNT(*) FROM categories WHERE name='Haustiere' AND parent_id IS NULL").fetchone()[0] == 1
    html = unescape(admin.get("/budget/zeile/neu?jahr={}".format(YEAR)).text)
    assert '<option value="Haustiere">' in html.split('<optgroup label="Nur im Budget">')[0]
    # ein zweites Mal entsteht nichts doppelt; ohne Haken bleibt die Gruppe im Budget
    assert "gibt es jetzt auch" not in saved(name="Katze", grp_new="haustiere", grp_category="1")
    line(admin, name="Fisch", grp_new="Aquarium")
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM categories WHERE name IN ('Haustiere', 'Aquarium')").fetchone()[0] == 1
        conn.execute("DELETE FROM categories WHERE name='Haustiere'")
    # wer im Haushaltsbuch nicht schreiben darf, bekommt den Haken nicht – und legt dort auch nichts an
    writer = make_user("nurbudget", {"budget": 2})
    assert 'name="grp_category"' not in writer.get("/budget/zeile/neu?jahr={}".format(YEAR)).text
    line(writer, name="Pferd", grp_new="Stall", grp_category="1")
    with db.get() as conn:
        assert conn.execute("SELECT grp FROM budget_lines WHERE name='Pferd'").fetchone()[0] == "Stall"
        assert conn.execute("SELECT COUNT(*) FROM categories WHERE name='Stall'").fetchone()[0] == 0


def note(c, row, month, text, year=YEAR, **more):
    return c.post("/budget", data=dict({"csrf": c.csrf, "action": "note", "year": str(year), "row": row, "month": str(month),
                                        "text": text}, **more))


def test_anmerkungen(admin, make_user):
    setup(admin)
    with db.get() as conn:
        miete = conn.execute("SELECT id FROM budget_lines WHERE name='Miete'").fetchone()[0]
    row = "l{}".format(miete)
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    # beide Tabellen haben am Ende die Spalte «Anmerkungen»; jede Zeile hat ihren Schlüssel und ihren Namen
    assert html.count('<th class="note">Anmerkungen</th>') == 2 == html.count('<col class="c-note">')
    assert 'data-row="{}" data-label="Miete"'.format(row) in html and 'data-row="saldo-plan" data-label="Saldo nach Plan"' in html
    assert 'data-row="pot-in"' in html and 'data-row="b-fixed" data-label="Feste Ausgaben, monatlich"' in html
    assert "noted" not in html and "<dialog" in html
    # zur ganzen Zeile, zu einem Monatsfeld, zu einer Summenzeile – mit Verfasser und Zeit
    assert "Die Anmerkung ist gespeichert" in unescape(note(admin, row, 0, " Vertrag läuft bis Ende 2028 ").text)
    note(admin, row, 3, "Im März einmalig mehr:\r\nNachzahlung")
    note(admin, "saldo-plan", 12, "mit 13. Monatslohn")
    with db.get() as conn:
        found = budget.notes(conn, YEAR)
    assert found[row][0]["text"] == "Vertrag läuft bis Ende 2028" and found[row][3]["text"] == "Im März einmalig mehr:\nNachzahlung"
    assert found[row][0]["author"] == "Administrator" and len(found[row][0]["changed_at"]) == 19
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    assert '<td class="note noted" data-note="Vertrag läuft bis Ende 2028" data-by="Administrator, ' in html
    assert '>Vertrag läuft bis Ende 2028</td>' in html
    assert html.count('data-note="Im März einmalig mehr:') == 1 and html.count('data-note="mit 13. Monatslohn"') == 1
    assert html.count(' noted"') == 3
    line_row = html[html.index('data-row="{}"'.format(row)):]
    line_row = line_row[:line_row.index("</tr>")]
    cells = line_row.split("<td ")[1:]
    assert "noted" in cells[2] and "noted" not in cells[1] and "noted" not in cells[3]           # das Feld vom März
    # ändern durch jemand anders: Verfasser und Zeit gehen mit; ein leerer Text oder «löschen» nimmt sie weg
    lea = make_user("notizlea", {"budget": 2})
    note(lea, row, 3, "doch erst im April")
    with db.get() as conn:
        assert budget.notes(conn, YEAR)[row][3]["author"] == "Notizlea"
    assert "Die Anmerkung ist gelöscht" in unescape(note(admin, row, 3, "   ").text)
    note(admin, "saldo-plan", 12, "bleibt stehen", delete="1")
    with db.get() as conn:
        assert sorted(budget.notes(conn, YEAR)) == [row] and list(budget.notes(conn, YEAR)[row]) == [0]
    # wer nur liest, sieht sie, schreibt aber keine; Unsinn wird abgewiesen
    reader = make_user("notizleser", {"budget": 1})
    seen = unescape(reader.get("/budget?jahr={}".format(YEAR)).text)
    assert 'data-note="Vertrag läuft bis Ende 2028"' in seen and "readonly" in seen and "Anmerkung löschen" not in seen
    assert note(reader, row, 0, "nein").status_code == 403
    for bad in ({"row": "", "month": "0"}, {"row": row, "month": "13"}, {"row": row, "month": "x"}, {"row": "x" * 121, "month": "0"},
                {"row": "page-pot", "month": "2"}):
        assert admin.post("/budget", data=dict({"csrf": admin.csrf, "action": "note", "year": str(YEAR), "text": "x"}, **bad)).status_code == 400
    assert note(admin, row, 0, "kein Jahr", year=2031).status_code == 400
    # ins nächste Jahr wandert die Anmerkung zur Zeile mit, die zu einzelnen Monaten nicht
    note(admin, row, 5, "nur dieses Jahr")
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": "2027", "copy_from": str(YEAR)})
    with db.get() as conn:
        new_id = conn.execute("SELECT id FROM budget_lines WHERE name='Miete' AND year=2027").fetchone()[0]
        copied = budget.notes(conn, 2027)
        assert list(copied) == ["l{}".format(new_id)] and list(copied["l{}".format(new_id)]) == [0]
        assert copied["l{}".format(new_id)][0]["text"] == "Vertrag läuft bis Ende 2028"
    # mit der Zeile gehen ihre Anmerkungen, mit dem Jahr alle
    admin.post("/budget/zeile/{}".format(miete), data={"csrf": admin.csrf, "action": "delete"})
    with db.get() as conn:
        assert budget.notes(conn, YEAR) == {} and len(budget.notes(conn, 2027)) == 1
    admin.post("/budget", data={"csrf": admin.csrf, "action": "delete_year", "year": "2027"})
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM budget_notes").fetchone()[0] == 0


def test_notizen_unter_den_tabellen(admin, make_user):
    setup(admin)
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    main, pot = html.split("Rückstellungstopf</h2>")
    assert "Notizen zum Budget 2026" in main and 'name="row" value="page-budget"' in main
    assert "Notizen zum Rückstellungstopf" in pot and 'name="row" value="page-pot"' in pot
    note(admin, "page-budget", 0, "Budget im Januar\nmit Petra besprochen")
    note(admin, "page-pot", 0, "Topf: Einlage ab Juli prüfen")
    html = unescape(admin.get("/budget?jahr={}".format(YEAR)).text)
    main, pot = html.split("Rückstellungstopf</h2>")
    assert ">Budget im Januar\nmit Petra besprochen</textarea>" in main and "Zuletzt geändert von Administrator, " in main
    assert ">Topf: Einlage ab Juli prüfen</textarea>" in pot
    # wer nur liest, sieht den Text ohne Feld; ohne Notiz steht für ihn nichts da
    reader = make_user("notizenleser", {"budget": 1})
    seen = unescape(reader.get("/budget?jahr={}".format(YEAR)).text)
    assert "Budget im Januar\nmit Petra besprochen</p>" in seen and "page-budget" not in seen and "<textarea name=\"text\" rows=\"3\"" not in seen
    note(admin, "page-budget", 0, "")
    seen = unescape(reader.get("/budget?jahr={}".format(YEAR)).text)
    assert "Notizen zum Budget 2026" not in seen and "Notizen zum Rückstellungstopf" in seen
    # je Jahr eigene Notizen
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": "2027"})
    assert "Topf: Einlage ab Juli prüfen" not in unescape(admin.get("/budget?jahr=2027").text)


def test_vorschlag_fuer_variable_ausgaben(admin):
    setup(admin)
    acc = add_account(admin)
    for month, amount in (("01", "600"), ("02", "540"), ("03", "660")):
        add_tx(admin, acc, amount, counterparty="Supermarkt", booked_on="2026-{}-10".format(month), category_id=category("Lebensmittel"))
    add_tx(admin, acc, "120", counterparty="Kino", booked_on="2026-06-10", category_id=category("Kultur und Ausgang"))
    add_tx(admin, acc, "1850", counterparty="Verwaltung", booked_on="2026-06-02", category_id=category("Miete oder Hypothek"))  # schon budgetiert
    add_tx(admin, acc, "999", counterparty="Laden", booked_on="2026-07-10", category_id=category("Lebensmittel"))      # laufender Monat
    with db.get() as conn:
        assert budget.suggest_variable(conn, 1, YEAR, TODAY) == 2
        made = {r["name"]: (r["grp"], r["months"]) for r in budget.lines(conn, YEAR) if r["block"] == "variable"}
        assert made == {"Lebensmittel": ("Haushalt", [30000] * 12), "Kultur und Ausgang": ("Freizeit", [2000] * 12)}
        assert budget.suggest_variable(conn, 1, YEAR, TODAY) == 0      # ein zweiter Lauf schlägt nichts doppelt vor
    assert "Neue Zeilen aus dem Vorschlag: 0" in admin.post("/budget", data={"csrf": admin.csrf, "action": "suggest", "year": str(YEAR)}).text


def test_sparziele_und_steuern_erscheinen_im_budget(admin):
    setup(admin)
    with db.get() as conn:
        goals.save(conn, {"name": "Ferien", "amount": "3000", "start_on": "2026-03-01", "due_on": "2026-04-30"}, 1)
        taxes.ensure_year(conn, YEAR)
        conn.execute("UPDATE tax_years SET own_cantonal=?, own_federal=? WHERE year=?", (1200000, 240000, YEAR))
    saving = block(grid(), "saving")
    by_key = {l["key"]: l["months"] for g in saving["groups"] for l in g["lines"] if l["virtual"]}
    assert by_key["goals"] == [0, 0, 150000, 150000] + [0] * 8
    assert by_key["tax"] == [120000] * 12                             # 14'400 ÷ 12
    html = admin.get("/budget?jahr={}".format(YEAR)).text
    assert '<span class="virtual">Sparziele</span>' in html and "Steuerrückstellung (aus den Steuern)" in html


def test_rechte_und_kachel(admin, make_user):
    setup(admin)
    reader, nobody = make_user("budgetleser", {"budget": 1}), make_user("ohnebudget", {"haushalt": 2})
    html = reader.get("/budget?jahr={}".format(YEAR)).text
    assert "Miete" in html and "Neue Zeile" not in html and "Variable Ausgaben vorschlagen" not in html
    assert reader.get("/budget/zeile/neu").status_code == 403 and nobody.get("/budget").status_code == 403
    for data in ({"action": "create", "year": "2030"}, {"action": "provision", "year": str(YEAR)}, {"action": "suggest"}):
        assert reader.post("/budget", data=dict(data, csrf=reader.csrf)).status_code == 403
    assert reader.post("/budget/zeile/neu", data={"csrf": reader.csrf, "name": "x"}).status_code == 403
    assert admin.post("/budget", data={"action": "create"}).status_code == 400            # ohne Token
    assert admin.post("/budget", data={"csrf": admin.csrf, "action": "quatsch"}).status_code == 400
    # die Kachel der Übersicht zeigt Plan, Gebuchtes und den Topf – wenn es fürs laufende Jahr ein Budget gibt
    this_year = date.today().year
    with db.get() as conn:
        if this_year != YEAR:
            assert budget.summary(conn, {"id": 1}, lambda key, **kw: key) == []
            budget.copy_year(conn, YEAR, this_year)
        assert [label for label, _ in budget.summary(conn, {"id": 1}, lambda key, **kw: key)] == [
            "bud.dash_plan", "bud.dash_actual", "bud.dash_pot"]


def test_kachel_zeigt_ein_anderes_jahr_wenn_das_laufende_fehlt(admin):
    """Gibt es fürs laufende Jahr kein Budget, zeigt die Übersicht das nächste, das es gibt – sonst das letzte."""
    this_year = date.today().year
    labels = lambda: [label for label, _ in budget.summary(db.connect(), {"id": 1}, lambda key, **kw: key + str(kw.get("year", "")))]  # noqa: E731
    assert labels() == []
    for year in (this_year - 1, this_year + 2, this_year + 1):
        admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(year)})
        line(admin, year=str(year), block="income", name="Gehalt", fill="5000")
        line(admin, year=str(year), block="fixed", name="Miete", fill="1500")
    assert labels() == ["bud.dash_year_plan{}".format(this_year + 1), "bud.dash_year_avg", "bud.dash_year_pot{}".format(this_year + 1)]
    html = unescape(admin.get("/").text)
    assert "Saldo {} nach Plan".format(this_year + 1) in html and "CHF +42’000.00" in html and "CHF +3’500.00" in html
    for year in (this_year + 1, this_year + 2):
        admin.post("/budget", data={"csrf": admin.csrf, "action": "delete_year", "year": str(year)})
    assert labels()[0] == "bud.dash_year_plan{}".format(this_year - 1)
    # mit einem Budget fürs laufende Jahr gilt wieder der laufende Monat
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(this_year)})
    line(admin, year=str(this_year), block="income", name="Gehalt", fill="5000")
    assert labels() == ["bud.dash_plan", "bud.dash_actual", "bud.dash_pot"]


def test_referenznummer_als_stichwort(admin):
    """Zwei Leasingverträge beim selben Geldgeber, beide ohne Kategorie: Die Referenz der Zahlung trennt sie."""
    acc = add_account(admin)
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(YEAR)})
    line(admin, name="Leasing Auto", fill="400", pattern="21 00000 00003 13947 14300 09017")
    line(admin, name="Leasing Velo", fill="250", pattern="210000000003139471430550021")
    line(admin, name="Handy", fill="34", pattern="Mobil Petra")
    with db.get() as conn:
        patterns = dict(conn.execute("SELECT name, pattern FROM budget_lines WHERE year=?", (YEAR,)).fetchall())
    assert patterns == {"Leasing Auto": "21 00000 00003 13947 14300 09017", "Leasing Velo": "210000000003139471430550021",
                        "Handy": "mobil petra"}
    add_tx(admin, acc, "400", type="loan", counterparty="Muster Leasing AG", text="210000000003139471430009017", booked_on="2026-01-05")
    add_tx(admin, acc, "400", type="loan", counterparty="Muster Leasing AG", text="21 00000 00003 13947 14300 09017", booked_on="2026-02-05")
    add_tx(admin, acc, "250", type="loan", counterparty="Muster Leasing AG", text="Ref. 210000000003139471430550021", booked_on="2026-01-06")
    add_tx(admin, acc, "99", type="loan", counterparty="Muster Leasing AG", text="210000000003139471430777777", booked_on="2026-01-07")
    add_tx(admin, acc, "34", counterparty="Mobil-Petra 0791234567", booked_on="2026-01-08")      # ohne Ziffern wie bisher
    lines = {l["name"]: l["actual"] for g in block(grid(), "fixed")["groups"] for l in g["lines"]}
    assert lines["Leasing Auto"][:3] == [40000, 40000, 0] and lines["Leasing Velo"][:2] == [25000, 0]
    assert lines["Handy"][0] == 3400
    assert block(grid(), "variable")["loose"][0] == 9900          # die fremde Referenz trifft keine Zeile
    # das Formular zeigt das Stichwort mit seinen Ziffern
    with db.get() as conn:
        lid = conn.execute("SELECT id FROM budget_lines WHERE name='Leasing Auto'").fetchone()[0]
    assert 'name="pattern" value="21 00000 00003 13947 14300 09017"' in admin.get("/budget/zeile/{}".format(lid)).text


def test_raten_der_kredite_stehen_von_selbst_im_budget(admin, make_user):
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(YEAR)})
    acc = add_account(admin)
    with db.get() as conn:
        leasing = loans.save(conn, {"name": "Auto-Leasing", "kind": "leasing", "amount": "14400", "start_on": "2026-03-01",
                                    "instalment": "400", "pattern": "Muster Leasing 4711"}, 1)
        loans.save(conn, {"name": "Hypothek", "kind": "mortgage", "amount": "400000", "start_on": "2020-01-01", "rate": "1.5",
                          "instalment": "500", "end_on": "2026-09-30"}, 1)
        loans.save(conn, {"name": "Abbezahlt", "amount": "1000", "start_on": "2025-01-01", "instalment": "100", "done": "1"}, 1)
        loans.save(conn, {"name": "Ohne Rate", "amount": "1000", "start_on": "2025-01-01"}, 1)
    add_tx(admin, acc, "400", type="loan", counterparty="Muster Leasing 4711", booked_on="2026-03-28")
    add_tx(admin, acc, "400", type="loan", counterparty="Muster Leasing 4711", booked_on="2026-04-28")
    add_tx(admin, acc, "50", counterparty="Kiosk", booked_on="2026-04-02")
    data = grid()
    fixed = block(data, "fixed")
    rows = {l["name"]: l for g in fixed["groups"] for l in g["lines"]}
    # nur aktive Kredite mit einer Rate; geplant ab Beginn und bis zum vereinbarten Ende
    assert sorted(rows) == ["Auto-Leasing", "Hypothek"] and all(l["virtual"] and l["key"] == "loan" for l in rows.values())
    assert rows["Auto-Leasing"]["months"] == [0, 0] + [40000] * 10 and rows["Auto-Leasing"]["loan_id"] == leasing
    assert rows["Hypothek"]["months"] == [50000] * 9 + [0] * 3
    assert fixed["plan"] == [50000, 50000] + [90000] * 7 + [40000] * 3
    # Ist: was der Kredit sich aus den Buchungen holt – und diese Buchungen zählen nicht noch einmal als «ohne Budget»
    assert rows["Auto-Leasing"]["actual"] == [0, 0, 40000, 40000] + [0] * 8
    assert rows["Auto-Leasing"]["marks"][:7] == ["", "", "ok", "ok", "missing", "missing", ""]
    assert block(data, "variable")["loose"] == [0, 0, 0, 5000] + [0] * 8
    assert data["plan_saldo"][3] == -90000 and data["actual_saldo"][3] == -45000
    html = admin.get("/budget?jahr={}".format(YEAR)).text
    assert '<a class="virtual" href="/kredite/{}">Auto-Leasing</a>'.format(leasing) in html and "Rate aus «Kredite»" in html
    # ohne Recht an den Krediten steht der Name da, aber kein Verweis
    plain = make_user("budgetohnekredit", {"budget": 1}).get("/budget?jahr={}".format(YEAR)).text
    assert '<span class="virtual">Auto-Leasing</span>' in plain and "/kredite/" not in plain

    # führt eine eigene Budgetzeile dasselbe Stichwort, bleibt sie – und die Rate kommt nicht doppelt
    line(admin, block="fixed", name="Leasing von Hand", fill="410", pattern="muster leasing 4711")
    data = grid()
    rows = {l["name"]: l for g in block(data, "fixed")["groups"] for l in g["lines"]}
    assert sorted(rows) == ["Hypothek", "Leasing von Hand"] and rows["Leasing von Hand"]["actual"][2:4] == [40000, 40000]
    assert block(data, "variable")["loose"] == [0, 0, 0, 5000] + [0] * 8
    # eine Zeile mit anderem Stichwort, die dieselbe Buchung trifft, geht vor: Die Rate zählt bei ihr, nicht zweimal
    with db.get() as conn:
        conn.execute("UPDATE budget_lines SET pattern='muster leasing' WHERE name='Leasing von Hand'")
    data = grid()
    rows = {l["name"]: l for g in block(data, "fixed")["groups"] for l in g["lines"]}
    assert rows["Leasing von Hand"]["actual"][2:4] == [40000, 40000] and rows["Auto-Leasing"]["actual"] == [0] * 12
    assert rows["Auto-Leasing"]["months"][2] == 40000


def test_rate_laeuft_bis_der_kredit_abbezahlt_waere(admin):
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(YEAR)})
    with db.get() as conn:      # 1'000 ab Mai zu 300 im Monat, ohne Zins: Juli (laufender Monat), August, September, Oktober
        loans.save(conn, {"name": "Kleinkredit", "amount": "1000", "start_on": "2026-05-01", "instalment": "300"}, 1)
        row = next(l for g in block(budget.grid(conn, 1, YEAR, TODAY), "fixed")["groups"] for l in g["lines"])
    assert row["months"] == [0] * 4 + [30000] * 6 + [0, 0] and row["marks"] == [""] * 12       # ohne Stichwort fehlt nichts


def test_teilhypotheken_im_budget(admin):
    """Der Zins einer Hypothek aus Teilen ist die Summe der Teile, die in der Periode laufen – eine Zeile für das Ganze."""
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(YEAR)})
    with db.get() as conn:
        loans.save(conn, {"name": "Hypothek Teile", "kind": "mortgage", "start_on": "2020-01-01", "mode": "separate",
                          "rhythm": "Q", "first_month": "3"}, 1,
                   parts=[{"amount": "310000", "rate": "1.25"}, {"amount": "170000", "rate": "2.1", "end_on": "2026-05-31"},
                          {"amount": "170000", "rate": "1.6", "start_on": "2026-06-01"},
                          {"amount": "64000", "rate": "0.95", "start_on": "2027-01-01"}])
    data = grid()
    line, = [l for g in block(data, "irregular")["groups"] for l in g["lines"]]
    assert (line["key"], line["name"]) == ("loan", "Hypothek Teile")
    # März: 968.75 + 892.50; Juni: der kurze Teil zwei Monate (595.00), seine Verlängerung einen (226.67); danach 968.75 + 680.00
    assert line["months"] == [0, 0, 186125, 0, 0, 179042, 0, 0, 164875, 0, 0, 164875]
    with db.get() as conn:              # im Jahr darauf kommt der neue Teil dazu: 152.00 je Vierteljahr mehr
        plan, = budget.loan_plans(conn, 1, YEAR + 1, TODAY, [])
    assert plan["months"] == [0, 0, 180075] * 4


def test_hypothek_mit_getrennter_rueckzahlung_im_budget(admin):
    """Der Zins alle drei Monate ist eine unregelmässige Ausgabe, für die der Topf vorsorgt; das Ansparen steht bei «Sparen»."""
    admin.post("/budget", data={"csrf": admin.csrf, "action": "create", "year": str(YEAR)})
    hypo = add_account(admin, "Hypothekenkonto")
    saeule = add_account(admin, "Säule 3a", kind="pillar3a")
    with db.get() as conn:
        loans.save(conn, {"name": "Hypothek", "kind": "mortgage", "amount": "400000", "rate": "1.5", "start_on": "2020-01-01",
                          "mode": "separate", "rhythm": "Q", "first_month": "3", "account_id": str(hypo), "pattern": "Hypozins 77",
                          "saving": "500", "saving_rhythm": "M", "saving_first": "1"}, 1, saving_accounts=[saeule])
    add_tx(admin, hypo, "1500", type="loan", counterparty="Hypozins 77", booked_on="2026-03-31")
    add_tx(admin, saeule, "500", direction="in", booked_on="2026-02-05")            # als «Einnahme» gebucht
    add_tx(admin, saeule, "500", direction="in", booked_on="2026-03-05")
    data = grid()
    interest, = [l for g in block(data, "irregular")["groups"] for l in g["lines"]]
    assert (interest["key"], interest["name"], interest["loan_mode"]) == ("loan", "Hypothek", "separate")
    assert interest["months"] == [0, 0, 150000] * 4 and interest["actual"][2] == 150000
    assert interest["marks"][:6] == ["", "", "ok", "", "", "missing"] and block(data, "fixed")["count"] == 0
    # der Rückstellungstopf rechnet den Zins mit: 6'000 im Jahr, ein Zwölftel = 500 im Monat
    assert (data["pot"]["twelfth"], data["pot"]["monthly"]) == (50000, [50000] * 12)
    saving = next(l for g in block(data, "saving")["groups"] for l in g["lines"] if l["key"] == "loan_saving")
    assert saving["months"] == [50000] * 12 and saving["actual"][:4] == [0, 50000, 50000, 0]
    assert saving["marks"][:4] == ["missing", "ok", "ok", "missing"]
    # die Einzahlungen aufs Vorsorgekonto zählen nicht als Einnahme ohne Budgetzeile
    assert block(data, "income")["loose"] == [0] * 12 and block(data, "variable")["loose"] == [0] * 12
    html = admin.get("/budget?jahr={}".format(YEAR)).text
    assert "Zins aus «Kredite»" in html and "Ansparen der Rückzahlung aus «Kredite»" in html
