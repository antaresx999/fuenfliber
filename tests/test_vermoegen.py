"""Etappe E10: Vermögen auf der Übersicht – Konten, echte Depots und Schulden, heute und im Verlauf."""
from datetime import date, timedelta

import pytest

from app import db, loans, wealth

from .test_depots import entry, manual, new_depot
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx

pytestmark = pytest.mark.usefixtures("clean")


def user_of(name):
    with db.get() as conn:
        row = db.one(conn, "SELECT id, role FROM users WHERE username=?", (name,))
        rights = {r["module"]: r["level"] for r in conn.execute("SELECT module, level FROM user_rights WHERE user_id=? AND tenant_id=1", (row["id"],))}
    if row["role"] == "admin":
        rights = {key: 2 for key in ("haushalt", "depot", "kredit")}
    return {"id": row["id"], "rights": rights}


def test_tage_der_reihe():
    days = wealth._days(date(2025, 1, 15), date(2026, 3, 10), 3660)
    assert days[0] == date(2025, 1, 31) and days[-2:] == [date(2026, 2, 28), date(2026, 3, 10)] and len(days) == 15
    weekly = wealth._days(date(2020, 1, 1), date(2026, 3, 10), 366)
    assert weekly[-1] == date(2026, 3, 10) and weekly[-2] == date(2026, 3, 3) and len(weekly) == 53
    assert wealth._days(date(2026, 3, 1), date(2026, 3, 10), 366) == [date(2026, 3, 3), date(2026, 3, 10)]


def test_vermoegen_heute_nach_rechten(admin, make_user):
    assert "Vermögen" not in admin.get("/").text                    # ohne Daten keine Zeile und keine Grafik
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9)])
        loans.save(conn, {"name": "Autokredit", "amount": "5000", "paid_start": "1000", "start_on": "2026-01-01"}, 1)
        loans.save(conn, {"name": "Abbezahlt", "amount": "900", "start_on": "2026-01-01", "done": "1"}, 1)
    add_account(admin, opening_balance="1000")
    add_account(admin, "Sparkasse", currency="EUR", opening_balance="100")          # 90 CHF
    add_account(admin, "Altes Konto", opening_balance="50", closed="1")
    iid = manual(admin, "omega", "60")
    entry(admin, new_depot(admin), iid, quantity="10", price="50")
    paper = new_depot(admin, "Spiel", kind="paper", start_cash="99999")          # Spielgeld zählt nicht
    me = user_of("admin")
    with db.get() as conn:
        total = wealth.parts(conn, me)
    assert total["rows"] == [("accounts", 109000, "/haushalt"), ("depots", 60000, "/depots"), ("loans", -400000, "/kredite")]
    assert (total["net"], total["base"], total["incomplete"]) == (-231000, "CHF", False) and paper
    page = admin.get("/").text
    assert "Vermögen netto" in page and "CHF -2’310.00" in page and "Schulden" in page and "CHF -4’000.00" in page
    assert 'id="chart-wealth"' in page and "/static/depot.js" in page

    # wer nur ein Modul sieht, bekommt nur dessen Teil – und keine Summe, die nichts Neues sagt
    only_accounts, only_loans = make_user("nurkonten", {"haushalt": 1}), make_user("nurkredite", {"kredit": 1})
    page = only_accounts.get("/").text
    assert "Vermögen netto" not in page and "CHF 1’090.00" in page and "Schulden" not in page and 'id="chart-wealth"' in page
    page = only_loans.get("/").text
    assert "Schulden" in page and "CHF -4’000.00" in page and "CHF 1’090.00" not in page
    assert "Vermögen" not in make_user("nurimport", {"import": 2}).get("/").text
    # private Konten anderer zählen nicht; fehlt ein Wechselkurs, sagt es die Übersicht
    anna = make_user("annavermoegen", {"haushalt": 2})
    add_account(anna, "Annas Konto", opening_balance="7000", sharing="private")
    add_account(anna, "Yen", currency="JPY", opening_balance="1000")
    her = user_of("annavermoegen")
    with db.get() as conn:
        mine, hers = wealth.parts(conn, me), wealth.parts(conn, her)
    assert mine["rows"][0][1] == 109000 and hers["rows"] == [("accounts", 109000 + 700000, "/haushalt")] and hers["incomplete"]
    assert "unvollständig – es fehlt ein Kurs" in admin.get("/").text


def test_vermoegen_im_verlauf(admin, make_user):
    today = date.today()
    day = lambda n: (today - timedelta(days=56 - n)).isoformat()      # noqa: E731  (Tag n nach dem Anfang vor acht Wochen)
    konto = add_account(admin, opening_balance="1000", opening_date=day(0))
    add_tx(admin, konto, "200", counterparty="Laden", booked_on=day(10))
    add_tx(admin, konto, "300", type="loan", counterparty="Kreditbank AG", booked_on=day(25))
    add_tx(admin, konto, "500", direction="in", type="income", counterparty="Fund", booked_on=day(30))
    with db.get() as conn:
        loans.save(conn, {"name": "Kredit", "amount": "3000", "start_on": day(5), "pattern": "Kreditbank"}, 1)
    iid = manual(admin, "sigma", "60")
    pid = new_depot(admin)
    entry(admin, pid, iid, day=day(20), quantity="10", price="50")
    me = user_of("admin")
    with db.get() as conn:
        conn.execute("INSERT OR REPLACE INTO price_history VALUES (?,?,?)", (iid, day(40), 60.0))
        points = wealth.history(conn, me, 366)
    assert [p[0] for p in points] == [day(n) for n in range(0, 57, 7)]
    assert [p[1] for p in points] == [1000.0, -2000.0, -2200.0, -1700.0, -1700.0, -1200.0, -1100.0, -1100.0, -1100.0]
    data = admin.get("/api/vermoegen/verlauf?range=1y").json()
    assert data["points"] == points and len(admin.get("/api/vermoegen/verlauf?range=max").json()["points"]) in (2, 3, 4)
    # die Auswahl der Teile: einzeln oder zusammen, Schulden mit Minus; der Verlauf beginnt mit dem ersten gewählten Teil
    api = lambda teile: admin.get("/api/vermoegen/verlauf?range=1y&teile=" + teile).json()["points"]      # noqa: E731
    assert [p[1] for p in api("accounts")] == [1000.0, 1000.0, 800.0, 800.0, 500.0, 1000.0, 1000.0, 1000.0, 1000.0]
    assert [p for p in api("loans")] == [[day(n), value] for n, value in zip(range(7, 57, 7), [-3000.0] * 3 + [-2700.0] * 5)]
    assert [p[1] for p in api("depots")] == [500.0, 500.0, 500.0, 600.0, 600.0, 600.0] and api("depots")[0][0] == day(21)
    assert [p[1] for p in api("accounts,depots")] == [1000.0, 1000.0, 800.0, 1300.0, 1000.0, 1500.0, 1600.0, 1600.0, 1600.0]
    assert [p[1] for p in api("depots,loans")][-1] == -2100.0
    assert api("accounts,depots,loans") == points and api("") == points and api("unsinn,,") == points
    assert wealth.chosen("loans,accounts,x") == {"loans", "accounts"} and wealth.chosen(None) == set(wealth.PARTS)
    only_depots = api("depots")
    with db.get() as conn:
        assert wealth.history(conn, me, 366, include={"depots"}) == only_depots
    home = admin.get("/").text
    assert all('data-part="{}"'.format(part) in home for part in wealth.PARTS) and 'data-chart-parts="chart-wealth"' in home
    # je nach Recht ein anderer Verlauf; ohne Anmeldung keiner
    with db.get() as conn:
        accounts_only = wealth.history(conn, {"id": 1, "rights": {"haushalt": 1}}, 366)
        nothing = wealth.history(conn, {"id": 1, "rights": {"import": 2}}, 366)
    assert [p[1] for p in accounts_only] == [1000.0, 1000.0, 800.0, 800.0, 500.0, 1000.0, 1000.0, 1000.0, 1000.0] and nothing == []
    reader = make_user("verlaufleser", {"kredit": 1})
    assert [p[1] for p in reader.get("/api/vermoegen/verlauf").json()["points"]][-1] == -2700.0
    # die Auswahl gibt nichts frei, was das Recht nicht hergibt; mit einem einzigen Teil gibt es nichts zu wählen
    assert reader.get("/api/vermoegen/verlauf?teile=accounts,depots").json()["points"] == []
    assert "data-chart-parts" not in reader.get("/").text and 'id="chart-wealth"' in reader.get("/").text
    from fastapi.testclient import TestClient
    from app.main import app
    assert TestClient(app).get("/api/vermoegen/verlauf").status_code == 401


def test_konten_nach_eigentuemer(admin, make_user):
    anna, nobody = make_user("annaeigen", {"haushalt": 2}), make_user("ohnehaushalt", {"budget": 2})
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9)])
    add_account(admin, opening_balance="1000")
    add_account(admin, "Sparkonto", kind="savings", opening_balance="500")
    # ohne Eigentümer keine Aufstellung
    assert "Konten nach Eigentümer" not in admin.get("/").text
    me, her, other = user_of("admin"), user_of("annaeigen"), user_of("ohnehaushalt")
    with db.get() as conn:
        assert wealth.by_holder(conn, me) == []
        conn.execute("UPDATE accounts SET holder='Anna Muster' WHERE name='Lohnkonto'")
    add_account(admin, "Euro", currency="EUR", opening_balance="100", holder="anna muster")       # 90 CHF, gleiche Person
    add_account(admin, "Säule", kind="pillar3a", opening_balance="7000", holder="Ben Muster")
    add_account(admin, "Überzogen", opening_balance="-50", holder="Ben Muster")
    closed = add_account(admin, "Altes Konto", opening_balance="9999", holder="Ben Muster")
    admin.post("/haushalt/konten/{}/bearbeiten".format(closed), data={"csrf": admin.csrf, "name": "Altes Konto", "kind": "bank",
               "currency": "CHF", "opening_balance": "9999", "holder": "Ben Muster", "closed": "1"})
    add_account(anna, "Annas Geheimkonto", sharing="private", opening_balance="4000", holder="Anna Muster")
    with db.get() as conn:
        rows, mine = wealth.by_holder(conn, me), wealth.by_holder(conn, her)
        assert wealth.by_holder(conn, other) == []
    # nach Namen geordnet, ohne Eigentümer am Schluss; geschlossene und fremde private Konten zählen nicht
    assert [(g["holder"], g["total"], g["accounts"]) for g in rows] == [
        ("Anna Muster", 109000, ["Euro", "Lohnkonto"]), ("Ben Muster", 695000, ["Überzogen", "Säule"]), ("", 50000, ["Sparkonto"])]
    assert mine[0]["total"] == 509000 and "Annas Geheimkonto" in mine[0]["accounts"]
    html = admin.get("/").text
    assert "Konten nach Eigentümer" in html and "<b>Anna Muster</b>" in html and "CHF 1’090.00" in html
    assert "<b>ohne Eigentümer</b>" in html and "CHF 6’950.00" in html and "Geheimkonto" not in html
    assert "CHF 5’090.00" in anna.get("/").text
    assert "Konten nach Eigentümer" not in nobody.get("/").text
