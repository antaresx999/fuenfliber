"""Etappe E8: Steuern – erwartete Steuer, Zahlungen aus den Buchungen, Rückstellung."""
import pytest

from app import budget, db, taxes

from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, category

pytestmark = pytest.mark.usefixtures("clean")
TODAY = "2026-07-15"


def year(y, **values):
    with db.get() as conn:
        taxes.ensure_year(conn, y)
        for key, value in values.items():
            conn.execute("UPDATE tax_years SET {}=? WHERE year=?".format(key), (value, y))


def view(today=TODAY):
    with db.get() as conn:
        return {y["year"]: y for y in taxes.overview(conn, 1, today)}


def test_kategorie_der_steuerzahlungen_ist_voreingestellt():
    with db.get() as conn:
        assert taxes.tax_category(conn) == conn.execute("SELECT id FROM categories WHERE name='Steuern'").fetchone()[0]


def test_erwartete_steuer(admin):
    acc = add_account(admin)
    year(2024, final_cantonal=2000000, final_federal=400000, income=20000000)
    year(2025)
    year(2026)
    add_tx(admin, acc, "110000", direction="in", type="salary", counterparty="Arbeitgeber", booked_on="2025-06-25")   # Jahr 2025
    add_tx(admin, acc, "60000", direction="in", type="salary", counterparty="Arbeitgeber", booked_on="2026-03-25")    # bis Juli 2026
    v = view()
    # 2024: definitiv. 2025: hochgerechnet aus 2024 im Verhältnis des Einkommens (220'000 zu 200'000 – nein: 110'000 zu 200'000)
    assert (v[2024]["cantonal"]["expected"], v[2024]["cantonal"]["basis"]) == (2000000, "final")
    assert (v[2025]["income_value"], v[2025]["income_basis"]) == (11000000, "booked")
    assert (v[2025]["cantonal"]["expected"], v[2025]["cantonal"]["basis"], v[2025]["cantonal"]["base"]) == (1100000, "projected", 2024)
    assert v[2025]["federal"]["expected"] == 220000
    # 2026 läuft noch: Gehalt bis Juli aufs Jahr hochgerechnet (60'000 × 12 ÷ 7)
    assert (v[2026]["income_value"], v[2026]["income_basis"]) == (6000000 * 12 // 7, "projected")
    assert v[2026]["cantonal"]["expected"] == 2000000 * (6000000 * 12 // 7) // 20000000
    # eine eigene Schätzung geht vor der Hochrechnung, die definitive Veranlagung vor allem
    year(2026, own_cantonal=1500000)
    assert (view()[2026]["cantonal"]["expected"], view()[2026]["cantonal"]["basis"]) == (1500000, "own")
    year(2026, final_cantonal=1444400)
    assert (view()[2026]["cantonal"]["expected"], view()[2026]["cantonal"]["basis"]) == (1444400, "final")
    # das Budget liefert fürs laufende Jahr das Einkommen, wenn eines geplant ist
    with db.get() as conn:
        budget.save_line(conn, 2026, {"block": "income", "name": "Gehalt", "rhythm": "M", "fill": "10000", "first": "1"})
    assert (view()[2026]["income_value"], view()[2026]["income_basis"]) == (12000000, "budget")
    assert view()[2026]["federal"]["expected"] == 400000 * 12000000 // 20000000
    # ohne Einkommen im Vergleichsjahr: wie zuletzt; ganz ohne Vorjahr: keine Angabe
    year(2024, income=0)
    assert view()[2025]["cantonal"]["basis"] in ("last", "projected")
    year(2010)
    assert (view()[2010]["cantonal"]["expected"], view()[2010]["cantonal"]["basis"]) == (0, "none")


def test_zahlungen_aus_den_buchungen(admin):
    acc = add_account(admin)
    steuern = category("Steuern")
    add_tx(admin, acc, "5215", counterparty="Steueramt Musterwil", text="Provisorische Rate Gemeinde 2026", booked_on="2026-05-31", category_id=steuern)
    add_tx(admin, acc, "1396", counterparty="Eidg. Steuerverwaltung", text="Direkte Bundessteuer 2025 definitiv", booked_on="2026-03-28", category_id=steuern)
    add_tx(admin, acc, "443.80", direction="in", counterparty="Steueramt Musterwil", text="Rückerstattung Veranlagung 2024", booked_on="2026-02-17",
           category_id=steuern, type="expense")
    add_tx(admin, acc, "80", counterparty="Supermarkt", booked_on="2026-05-30", category_id=category("Lebensmittel"))
    with db.get() as conn:
        found = {s["counterparty"] + "|" + s["text"][:12]: s for s in taxes.suggestions(conn, 1)}
    assert len(found) == 3
    rate = found["Steueramt Musterwil|Provisorisch"]
    assert (rate["year"], rate["level"], rate["kind"], rate["paid"]) == (2026, "cantonal", "provisional", 521500)
    bund = found["Eidg. Steuerverwaltung|Direkte Bund"]
    assert (bund["year"], bund["level"], bund["kind"], bund["paid"]) == (2025, "federal", "final", 139600)
    back = found["Steueramt Musterwil|Rückerstattu"]
    assert (back["year"], back["kind"], back["paid"]) == (2024, "final", -44380)          # eine Rückerstattung ist negativ

    html = admin.get("/steuern").text
    assert "Zahlungen aus den Buchungen" in html and "Provisorische Rate Gemeinde 2026" in html and "Übernehmen" in html
    r = admin.post("/steuern", data={"csrf": admin.csrf, "action": "take", "id": str(rate["id"]), "year": "2026", "level": "cantonal",
                                     "kind": "provisional"})
    assert "Die Zahlung ist dem Steuerjahr zugeordnet" in r.text and "Provisorische Rate Gemeinde 2026" not in r.text
    admin.post("/steuern", data={"csrf": admin.csrf, "action": "take", "id": str(bund["id"]), "year": "2025", "level": "federal", "kind": "final"})
    assert "schon zugeordnet" in admin.post("/steuern", data={"csrf": admin.csrf, "action": "take", "id": str(rate["id"]), "year": "2026"}).text
    year(2026, own_cantonal=3129000, own_federal=600000)
    v = view()
    assert (v[2026]["cantonal"]["paid"], v[2026]["cantonal"]["open"]) == (521500, 2607500)
    # offen bis zur Fälligkeit Ende Oktober: Juli bis Oktober = 4 Monate
    assert (v[2026]["cantonal"]["months"], v[2026]["cantonal"]["monthly"]) == (4, 651875)
    # Bund: fällig Ende März 2027 = 9 Monate ab Juli
    assert (v[2026]["federal"]["months"], v[2026]["federal"]["monthly"], v[2026]["monthly"]) == (9, 66667, 651875 + 66667)
    assert v[2025]["federal"]["paid"] == 139600
    page = admin.get("/steuern/2026").text
    assert "CHF 5’215.00" in page and "Steueramt Musterwil" in page and "zur Buchung" in page and "noch 4 Monate" in page
    # nach der Fälligkeit ist Offenes überfällig
    assert view("2026-11-05")[2026]["cantonal"]["overdue"] and view("2026-11-05")[2026]["cantonal"]["monthly"] == 2607500
    # Zahlung entfernen: Die Buchung bleibt und steht wieder zum Zuordnen
    with db.get() as conn:
        pid = conn.execute("SELECT id FROM tax_payments WHERE year=2026").fetchone()[0]
    assert "Die Zahlung ist entfernt" in admin.post("/steuern", data={"csrf": admin.csrf, "action": "payment_delete", "id": str(pid)}).text
    assert "Provisorische Rate Gemeinde 2026" in admin.get("/steuern").text


def test_zahlung_von_hand_und_steuerjahr_pflegen(admin):
    r = admin.post("/steuern", data={"csrf": admin.csrf, "action": "year", "year": "2019"}, follow_redirects=False)
    assert r.headers["location"] == "/steuern/2019"
    r = admin.post("/steuern/2019", data={"csrf": admin.csrf, "final_cantonal": "36'289.60", "final_federal": "14794", "income": "",
                                          "due_cantonal": "2019-10-31", "due_federal": "2020-03-31", "note": "abgeschlossen"})
    assert "Steuerjahr 2019 ist gespeichert" in r.text and 'name="final_cantonal" value="36289.60"' in r.text
    for paid_on, level, kind, amount in (("2019-02-25", "cantonal", "provisional", "21442.50"), ("2021-01-25", "cantonal", "final", "14847.10"),
                                         ("2020-02-28", "federal", "provisional", "11947"), ("2021-03-30", "federal", "final", "2847")):
        r = admin.post("/steuern", data={"csrf": admin.csrf, "action": "payment", "year": "2019", "paid_on": paid_on, "level": level,
                                         "kind": kind, "amount": amount, "detail": "Steuerrechnung"})
        assert "Die Zahlung ist erfasst" in r.text
    v = view()[2019]
    assert (v["expected_total"], v["paid_total"], v["open_total"], v["monthly"]) == (5108360, 5108360, 0, 0)
    assert "definitive Veranlagung" in admin.get("/steuern").text
    r = admin.post("/steuern/2019", data={"csrf": admin.csrf, "final_cantonal": "viel"})
    assert r.status_code == 400 and "«viel» ist kein gültiger Betrag" in r.text
    assert "Bitte gib ein Steuerjahr an" in admin.post("/steuern", data={"csrf": admin.csrf, "action": "payment", "year": "", "amount": "5",
                                                                         "paid_on": "2020-01-01"}).text
    assert "Steuerjahr 2019 ist gelöscht" in admin.post("/steuern/2019", data={"csrf": admin.csrf, "action": "delete"}).text
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM tax_payments").fetchone()[0] == 0
    assert admin.get("/steuern/2019").status_code == 404


def test_rueckstellung_fuers_budget(admin):
    year(2026, own_cantonal=3129000, own_federal=1396000)
    with db.get() as conn:
        assert taxes.monthly_provision(conn, 1, 2026, TODAY) == [378000] * 12      # 45'250 ÷ 12 = 3'770.83, auf 10 aufgerundet
        assert taxes.monthly_provision(conn, 1, 2030, TODAY) == [0] * 12


def test_rechte_und_private_konten(admin, make_user):
    anna = make_user("annasteuer", {"haushalt": 2, "steuer": 2})
    reader, nobody = make_user("steuerleser", {"steuer": 1}), make_user("ohnesteuer", {"haushalt": 2})
    secret = add_account(anna, "Annas Konto", sharing="private")
    add_tx(anna, secret, "900", counterparty="Steueramt", text="Rate 2026", booked_on="2026-05-31", category_id=category("Steuern"))
    assert "Rate 2026" in anna.get("/steuern").text
    assert "Rate 2026" not in admin.get("/steuern").text and "Annas Konto" not in admin.get("/steuern").text
    html = reader.get("/steuern").text
    assert "Steuerjahr" in html and "Steuerjahr öffnen" not in html and "Kategorie der Steuerzahlungen" not in html
    for data in ({"action": "year", "year": "2020"}, {"action": "category"}, {"action": "take", "id": "1"}, {"action": "payment"}):
        assert reader.post("/steuern", data=dict(data, csrf=reader.csrf)).status_code == 403
    assert reader.post("/steuern/2026", data={"csrf": reader.csrf}).status_code == 403
    assert nobody.get("/steuern").status_code == 403 and admin.get("/steuern/1999").status_code == 404
    assert admin.post("/steuern", data={"csrf": admin.csrf, "action": "quatsch"}).status_code == 400
    # ohne Kategorie gibt es keine Vorschläge, aber einen Hinweis
    admin.post("/steuern", data={"csrf": admin.csrf, "action": "category", "category_id": ""})
    assert "Es ist keine Kategorie für Steuern gewählt" in admin.get("/steuern").text
    admin.post("/steuern", data={"csrf": admin.csrf, "action": "category", "category_id": str(category("Steuern"))})
