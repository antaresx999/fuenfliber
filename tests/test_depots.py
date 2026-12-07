"""Etappe E9: Depots – echte Depots, Musterdepots, Kurse, Verlauf, Sichtbarkeit. Ohne Internet: Titel mit Kurs von Hand."""
from datetime import date, timedelta

import pytest

from app import db, depots, quotes

from .test_geld import clean  # noqa: F401

pytestmark = pytest.mark.usefixtures("clean")
TODAY = date.today().isoformat()


def new_depot(c, name="Depot", kind="real", expect=303, **kw):
    data = {"csrf": c.csrf, "name": name, "kind": kind, "currency": "CHF", "sharing": "shared"}
    data.update(kw)
    r = c.post("/depots/neu", data=data, follow_redirects=False)
    assert r.status_code == expect, r.text
    return int(r.headers["location"].rsplit("/", 1)[1]) if expect == 303 else r


def manual(c, ticker, price, currency="CHF", **kw):
    data = {"csrf": c.csrf, "name": "Test " + ticker, "ticker": ticker, "kind": "stock", "currency": currency, "price": price}
    data.update(kw)
    r = c.post("/depots/titel/neu", data=data, follow_redirects=False)
    assert r.status_code == 303, r.text
    with db.get() as conn:
        return conn.execute("SELECT id FROM instruments WHERE provider='manual' AND symbol=?", (ticker.upper(),)).fetchone()[0]


def set_price(c, iid, price):
    return c.post("/depots/titel/{}".format(iid), data={"csrf": c.csrf, "action": "price", "price": price})


def entry(c, pid, iid, expect=303, **kw):
    data = {"csrf": c.csrf, "kind": "buy", "day": TODAY}
    data.update(kw)
    r = c.post("/depots/{}/eintrag/{}".format(pid, iid), data=data, follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def order(c, pid, iid, side, qty, order_type="market", limit="", stop="", valid=""):
    return c.post("/depots/{}/handel/{}".format(pid, iid), data={
        "csrf": c.csrf, "side": side, "order_type": order_type, "quantity": qty, "limit_price": limit, "stop_price": stop,
        "valid_until": valid})


def row(sql, *args):
    with db.get() as conn:
        return db.one(conn, sql, args)


def depot(pid):
    return row("SELECT * FROM portfolios WHERE id=?", pid)


def hold(pid, iid):
    return row("SELECT * FROM holdings WHERE portfolio_id=? AND instrument_id=?", pid, iid)


def value(pid):
    with db.get() as conn:
        return depots.valuation(conn, db.one(conn, "SELECT * FROM portfolios WHERE id=?", (pid,)))


def trade_ids(pid):
    with db.get() as conn:
        return [r[0] for r in conn.execute("SELECT id FROM trades WHERE portfolio_id=? ORDER BY traded_on, id", (pid,))]


# --------------------------------------------------------------------------- #
# Rechnen und Lesen
# --------------------------------------------------------------------------- #

def test_gebuehr_ausloeser_und_zahlen():
    pf = {"fee_fixed": 500, "fee_pct": 0.5, "fee_min": 900}
    assert depots.fee_for(pf, 100000) == 1000 and depots.fee_for(pf, 10000) == 900
    assert depots.fee_for({"fee_fixed": 0, "fee_pct": 0, "fee_min": 0}, 100000) == 0
    limit_buy = {"order_type": "limit", "side": "buy", "limit_price": 90.0}
    stop_sell = {"order_type": "stop", "side": "sell", "stop_price": 80.0}
    assert depots.triggered(limit_buy, 90.0) and not depots.triggered(limit_buy, 90.01)
    assert depots.triggered(stop_sell, 79.0) and not depots.triggered(stop_sell, 80.5)
    assert depots.triggered({"order_type": "limit", "side": "sell", "limit_price": 90.0}, 91)
    assert depots.triggered({"order_type": "stop", "side": "buy", "stop_price": 90.0}, 91)
    assert depots.triggered({"order_type": "market", "side": "buy"}, 1)
    assert (depots.qty_text(1234.25), depots.qty_text(0.00012345), depots.qty_text(10.0)) == ("1’234.25", "0.00012345", "10")
    assert (depots.price_text(1234.5, "CHF"), depots.price_text(0.5), depots.price_text(0.00001234)) == ("CHF 1’234.50", "0.5000", "0.00001234")
    assert (depots.pct_text(1.234), depots.pct_text(-0.5), depots.pct_text(None)) == ("+1.23 %", "-0.50 %", "–")
    assert (quotes.number("1’234,5"), quotes.number("0.00012"), quotes.number(" "), quotes.number(None)) == (1234.5, 0.00012, None, None)
    for bad in ("zwölf", "1.2.3", "nan", "1e400"):
        with pytest.raises(Exception) as info:
            quotes.number(bad)
        assert info.value.key == "dep.err_number"


def chart(currency="CHF", price=101.5, closes=(99.0, 100.0, 101.5)):
    day, start = 86400, 1761782400      # 30.10.2025 00:00 UTC
    return {"meta": {"currency": currency, "symbol": "TEST.SW", "regularMarketPrice": price,
                     "regularMarketTime": start + 2 * day + 15 * 3600, "chartPreviousClose": 98.0, "gmtoffset": 3600,
                     "longName": "Test AG", "fullExchangeName": "SIX Swiss", "instrumentType": "EQUITY"},
            "timestamp": [start + i * day + 8 * 3600 for i in range(len(closes))],
            "indicators": {"quote": [{"close": list(closes)}]}}


def test_antworten_der_kursquellen_lesen():
    q = quotes.parse_yahoo_quote(chart())
    assert (q["price"], q["prev_close"]) == (101.5, 100.0)          # Schluss des Vortags, nicht chartPreviousClose
    assert (q["currency"], q["kind"], q["name"], q["price_time"]) == ("CHF", "stock", "Test AG", "2025-11-01 15:00:00")
    pence = quotes.parse_yahoo_quote(chart("GBp", 2500.0, (2400.0, 2450.0, 2500.0)))
    assert (pence["currency"], pence["price"], pence["prev_close"]) == ("GBP", 25.0, 24.5)
    assert quotes.parse_yahoo_history(chart("GBp", 2500.0, (2400.0, None, 2500.0))) == [("2025-10-30", 24.0), ("2025-11-01", 25.0)]
    with pytest.raises(quotes.QuoteError) as info:
        quotes.parse_yahoo_quote({"meta": {}})
    assert info.value.key == "dep.q_nodata"
    coins = quotes.parse_coingecko_quotes({"bitcoin": {"usd": 50000.0, "usd_24h_change": 25.0, "last_updated_at": 1761782400},
                                           "ohne": {"eur": 1}})
    assert coins == {"bitcoin": {"price": 50000.0, "prev_close": 40000.0, "price_time": "2025-10-30 00:00:00", "currency": "USD"}}


def test_kursquelle_nachgestellt(admin, monkeypatch):
    """Suchen, aufnehmen, Kurs nachführen, Verlauf und Kurs an einem Tag – gegen eine nachgestellte Kursquelle."""
    calls = []

    def fake(url, params=None, headers=None, service=""):
        calls.append((service, url.rsplit("/", 1)[-1], dict(params or {})))
        if "search" in url and service == "yahoo":
            return {"quotes": [{"symbol": "TEST.SW", "longname": "Test AG", "quoteType": "EQUITY", "exchDisp": "Swiss"},
                               {"symbol": "X", "quoteType": "INDEX"}]}
        if "search" in url:
            return {"coins": [{"id": "testcoin", "symbol": "tst", "name": "Testcoin"}]}
        if service == "yahoo":
            return {"chart": {"result": [chart()]}}
        raise quotes.QuoteError("dep.q_busy")

    monkeypatch.setattr(quotes, "_get_json", fake)
    monkeypatch.setattr("app.routes_depots.config.OFFLINE", False)
    page = admin.get("/depots/titel?q=test").text
    assert "Test AG" in page and "Testcoin" in page and "Yahoo Finance" in page and "CoinGecko" in page and ">X<" not in page
    r = admin.post("/depots/titel/aufnehmen", data={"csrf": admin.csrf, "provider": "yahoo", "symbol": "TEST.SW", "ticker": "TEST.SW",
                                                    "name": "Test", "kind": "stock", "exchange": "", "depot": "0"})
    assert "Test AG" in r.text and "CHF 101.50" in r.text and "SIX Swiss" in r.text
    inst = row("SELECT * FROM instruments WHERE symbol='TEST.SW'")
    assert (inst["price"], inst["prev_close"], inst["currency"], inst["kind"]) == (101.5, 100.0, "CHF", "stock")
    # ein zweites Aufnehmen legt nichts doppelt an; der Titel steht jetzt unter den bekannten
    admin.post("/depots/titel/aufnehmen", data={"csrf": admin.csrf, "provider": "yahoo", "symbol": "TEST.SW"})
    assert row("SELECT COUNT(*) AS n FROM instruments")["n"] == 1
    assert "Bekannte Titel" in admin.get("/depots/titel?q=test").text
    r = admin.post("/depots/titel/aufnehmen", data={"csrf": admin.csrf, "provider": "coingecko", "symbol": "testcoin"})
    assert "zu viele Anfragen" in r.text and row("SELECT COUNT(*) AS n FROM instruments")["n"] == 1
    assert admin.post("/depots/titel/aufnehmen", data={"csrf": admin.csrf, "provider": "boerse", "symbol": "X"}).status_code == 200
    # Verlauf (einmal am Tag) und Kurs an einem Tag
    data = admin.get("/depots/api/titel/{}/verlauf?range=5y".format(inst["id"])).json()
    assert data["error"] is None and ["2025-10-30", 99.0] in data["points"] and ["2025-11-01", 101.5] in data["points"]
    before = len(calls)
    admin.get("/depots/api/titel/{}/verlauf".format(inst["id"]))
    assert len(calls) == before                                    # heute schon geholt
    pid = new_depot(admin)
    got = admin.get("/depots/api/titel/{}/kurs?tag=2025-10-31&depot={}".format(inst["id"], pid)).json()
    assert got == {"price": 100.0, "price_day": "2025-10-31", "fx": 1.0}
    assert admin.get("/depots/api/titel/{}/kurs?tag=2999-01-01&depot={}".format(inst["id"], pid)).status_code == 400
    # eine Störung der Quelle bleibt beim Titel stehen, der letzte Kurs gilt weiter
    monkeypatch.setattr(quotes, "_get_json", lambda *a, **kw: (_ for _ in ()).throw(quotes.QuoteError("dep.q_unreachable")))
    r = admin.post("/depots/titel/{}".format(inst["id"]), data={"csrf": admin.csrf, "action": "refresh"})
    assert "Die Kursquelle ist nicht erreichbar" in r.text and "Die letzte Kursabfrage ist misslungen" in r.text and "CHF 101.50" in r.text


# --------------------------------------------------------------------------- #
# Echtes Depot
# --------------------------------------------------------------------------- #

def test_echtes_depot_mit_eintraegen(admin):
    assert "Noch kein Depot" in admin.get("/depots").text
    pid = new_depot(admin, "Bankdepot", institution="Musterbank")
    iid = manual(admin, "alpha", "120")
    assert "Eintrag: Test alpha" in admin.get("/depots/{}/eintrag/{}".format(pid, iid)).text
    entry(admin, pid, iid, day="2026-01-15", quantity="10", price="100", fee="20")
    entry(admin, pid, iid, day="2026-02-15", quantity="10", price="110", fee="20")
    assert (hold(pid, iid)["quantity"], hold(pid, iid)["cost"]) == (20, 214000)
    entry(admin, pid, iid, kind="sell", day="2026-03-01", quantity="5", price="130", fee="15")
    entry(admin, pid, iid, kind="dividend", day="2026-04-01", gross="45", tax="15.75", note="=SUMME(A1)")
    assert (hold(pid, iid)["quantity"], hold(pid, iid)["cost"], depot(pid)["cash"]) == (15, 160500, 0)
    sale = row("SELECT * FROM trades WHERE portfolio_id=? AND kind='sell'", pid)
    assert (sale["amount"], sale["realized"], sale["fee"]) == (63500, 10000, 1500)
    v = value(pid)
    assert (v["securities"], v["value"], v["cash"], v["cost"]) == (180000, 180000, 0, 160500)
    assert (v["unrealized"], v["realized"], v["dividends"], v["fees"], v["invested"]) == (19500, 10000, 2925, 5500, 147575)
    assert v["gain"] == v["unrealized"] + v["realized"] + v["dividends"] == 32425 and v["gain_pct"] is None
    assert round(v["unrealized_pct"], 2) == 12.15 and v["positions"][0]["avg_price"] == 107.0 and v["complete"]
    page = admin.get("/depots/{}".format(pid)).text
    assert "Bankdepot" in page and "Musterbank" in page and "Echtes Depot" in page and "CHF 1’800.00" in page
    assert "+324.25" in page and "Test alpha" in page and "Spielgeld" not in page and "Dividende" in page
    assert "CHF 1’800.00" in admin.get("/depots").text and "Echte Depots, Wert" in admin.get("/").text

    # ein früherer Kauf, nachträglich eingetragen: Der Einstand des Verkaufs wird neu gerechnet
    entry(admin, pid, iid, day="2025-12-01", quantity="5", price="80")
    assert row("SELECT realized FROM trades WHERE portfolio_id=? AND kind='sell'", pid)["realized"] == 63500 - 50800
    assert (hold(pid, iid)["quantity"], hold(pid, iid)["cost"]) == (20, 203200)

    # was nicht aufgeht, wird abgewiesen und ändert nichts
    r = entry(admin, pid, iid, 400, kind="sell", day="2025-12-15", quantity="6", price="90")
    assert "Am 15.12.2025 wären mehr Stück verkauft als vorhanden (vorhanden: 5)" in r.text and 'value="6"' in r.text
    for bad, text in (({"day": (date.today() + timedelta(days=1)).isoformat(), "quantity": "1", "price": "1"}, "Das Datum liegt in der Zukunft"),
                      ({"quantity": "0", "price": "1"}, "Stückzahl grösser als null"), ({"quantity": "1", "price": ""}, "Kurs grösser als null"),
                      ({"quantity": "1", "price": "1", "fee": "-3"}, "nicht negativ"), ({"quantity": "eins", "price": "1"}, "keine gültige Zahl"),
                      ({"kind": "dividend", "gross": "10", "tax": "11"}, "Die Steuer kann nicht höher sein"),
                      ({"kind": "dividend", "gross": ""}, "Betrag grösser als null"), ({"day": "gestern", "quantity": "1", "price": "1"}, "Datum")):
        assert text in entry(admin, pid, iid, 400, **bad).text
    other = manual(admin, "beta", "50")
    assert "war nie in diesem Depot" in entry(admin, pid, other, 400, kind="dividend", gross="10").text
    assert len(trade_ids(pid)) == 5 and hold(pid, iid)["cost"] == 203200

    # Einträge löschen: geht, solange der Rest aufgeht
    ids = trade_ids(pid)
    listing = admin.get("/depots/{}/buchungen".format(pid)).text
    assert listing.count("/loeschen") == 5 and "Kauf" in listing and "Verkauf" in listing
    r = admin.post("/depots/{}/buchungen/{}/loeschen".format(pid, ids[1]), data={"csrf": admin.csrf})
    assert "Der Eintrag ist gelöscht" in r.text and hold(pid, iid)["quantity"] == 10
    admin.post("/depots/{}/buchungen/{}/loeschen".format(pid, ids[0]), data={"csrf": admin.csrf})
    r = admin.post("/depots/{}/buchungen/{}/loeschen".format(pid, ids[2]), data={"csrf": admin.csrf})
    assert "Die Einträge gehen nicht auf" in r.text and len(trade_ids(pid)) == 3
    assert admin.post("/depots/{}/buchungen/99999/loeschen".format(pid), data={"csrf": admin.csrf}).status_code == 404

    # im echten Depot gibt es weder Aufträge noch Spielgeld
    assert admin.get("/depots/{}/handel/{}".format(pid, iid), follow_redirects=False).headers["location"].endswith("/eintrag/{}".format(iid))
    assert "Das geht nur in einem Musterdepot" in order(admin, pid, iid, "buy", "1").text
    assert "Das geht nur in einem Musterdepot" in admin.post("/depots/{}/geld".format(pid), data={"csrf": admin.csrf, "kind": "deposit", "amount": "5"}).text

    csv = admin.get("/depots/{}/buchungen?format=csv".format(pid))
    assert csv.headers["content-type"].startswith("text/csv") and "Bankdepot-" in csv.headers["content-disposition"]
    lines = csv.text.lstrip("﻿").splitlines()
    assert lines[0].startswith("Datum;Art;Titel;Kürzel;Stück;Kurs") and len(lines) == 4
    assert lines[2].split(";")[:6] == ["2026-03-01", "Verkauf", "Test alpha", "ALPHA", "5.0", "130.0"] and lines[2].split(";")[10] == "635.00"
    assert lines[3].endswith(";'=SUMME(A1)")                       # nichts, was eine Tabellenkalkulation als Formel läse


def test_fremdwaehrung_und_fehlender_kurs(admin):
    pid = new_depot(admin)
    usd = manual(admin, "usco", "200", currency="USD")
    entry(admin, pid, usd, day="2026-01-15", quantity="4", price="150", fx="0.8", fee="10")
    assert hold(pid, usd)["cost"] == 49000                         # 4 × 150 × 0.8 + 10
    v = value(pid)
    assert not v["complete"] and v["value"] == 0 and v["positions"][0]["value"] is None and v["day_change"] is None
    page = admin.get("/depots/{}".format(pid)).text
    assert "fehlt ein Kurs oder ein Wechselkurs" in page
    assert "gültigen Wechselkurs" in entry(admin, pid, usd, 400, quantity="1", price="1", fx="").text
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9), ("USD", "2020-01-01", 1.2),
                                                                 ("CHF", "2026-01-15", 0.96), ("USD", "2026-01-15", 1.2)])
    v = value(pid)                                                 # 1 USD = 0.96 / 1.2 = 0.8 CHF
    assert v["complete"] and (v["value"], v["unrealized"]) == (64000, 15000)
    assert admin.get("/depots/api/titel/{}/kurs?tag=2025-06-01&depot={}".format(usd, pid)).json()["fx"] == pytest.approx(0.75)
    got = admin.get("/depots/api/titel/{}/kurs?tag=2026-01-16&depot={}".format(usd, pid)).json()
    assert (got["price"], got["price_day"]) == (150.0, "2026-01-15") and got["fx"] == pytest.approx(0.8)
    # die Übersicht rechnet in die Leitwährung; ein Depot in Dollar zählt zum Tageskurs
    dollar = new_depot(admin, "Dollar-Depot", currency="USD")
    entry(admin, dollar, usd, quantity="1", price="100")
    with db.get() as conn:
        parts, base = depots.totals(conn, 1)
    assert base == "CHF" and parts["real"] == {"count": 2, "value": 64000 + 16000, "gain": 15000 + 8000, "complete": True}


def test_verlauf_aus_eintraegen_und_kursen(admin):
    pid = new_depot(admin)
    iid = manual(admin, "gamma", "130")
    start = date.today() - timedelta(days=40)
    days = [(start + timedelta(days=n)).isoformat() for n in range(41)]
    entry(admin, pid, iid, day=days[0], quantity="10", price="100", fee="5")
    entry(admin, pid, iid, kind="sell", day=days[20], quantity="4", price="120")
    with db.get() as conn:
        conn.executemany("INSERT OR REPLACE INTO price_history VALUES (?,?,?)", [(iid, days[10], 110.0), (iid, days[30], 125.0)])
        points, basis = depots.history(conn, db.one(conn, "SELECT * FROM portfolios WHERE id=?", (pid,)))
    points, basis = dict(points), dict(basis)
    assert list(points)[0] == days[0] and list(points)[-1] == days[40] and len(points) == 41
    assert (points[days[0]], points[days[9]], points[days[10]], points[days[19]]) == (1000.0, 1000.0, 1100.0, 1100.0)
    assert (points[days[20]], points[days[30]], points[days[40]]) == (720.0, 750.0, 780.0)      # 6 Stück zu 120, 125, 130
    assert (basis[days[0]], basis[days[19]], basis[days[20]], basis[days[40]]) == (1005.0, 1005.0, 525.0, 525.0)
    data = admin.get("/depots/api/{}/verlauf?range=1m".format(pid)).json()
    assert data["points"][0][0] == days[9] and data["points"][-1] == [days[40], 780.0] and len(data["invested"]) == 32
    assert admin.get("/depots/api/{}/verlauf".format(new_depot(admin, "Leer"))).json() == {"points": [], "invested": []}
    assert 'id="chart-depot"' in admin.get("/depots/{}".format(pid)).text


# --------------------------------------------------------------------------- #
# Musterdepot
# --------------------------------------------------------------------------- #

def test_musterdepot_auftraege(admin):
    pid = new_depot(admin, "Spiel", kind="paper", start_cash="10'000", fee_fixed="5", fee_pct="0.5", fee_min="9")
    assert depot(pid)["cash"] == 1000000
    iid = manual(admin, "delta", "100")
    form = admin.get("/depots/{}/handel/{}".format(pid, iid)).text
    assert 'data-price="100.0"' in form and 'data-cash="10000.0"' in form and 'data-fee-fixed="5.0"' in form

    assert "Kauf von 10 Test delta: ausgeführt" in order(admin, pid, iid, "buy", "10").text
    assert depot(pid)["cash"] == 1000000 - 101000 and hold(pid, iid)["cost"] == 101000          # Gebühr 5 + 0.5 % = 10
    # Limit: wartet, bis der Kurs auf oder unter das Limit fällt
    assert "Der Auftrag ist offen" in order(admin, pid, iid, "buy", "10", "limit", limit="90").text
    assert row("SELECT status FROM orders WHERE order_type='limit'")["status"] == "open"
    set_price(admin, iid, "95")
    assert row("SELECT status FROM orders WHERE order_type='limit'")["status"] == "open"
    set_price(admin, iid, "89")
    assert row("SELECT status FROM orders WHERE order_type='limit'")["status"] == "filled"
    assert depot(pid)["cash"] == 899000 - 89945 and hold(pid, iid)["quantity"] == 20             # 890 + 5 + 4.45
    # Stop-Loss: verkauft, sobald der Kurs auf oder unter den Stop fällt; die Stücke sind bis dahin gebunden
    order(admin, pid, iid, "sell", "15", "stop", stop="80")
    assert "frei: 5" in order(admin, pid, iid, "sell", "6").text
    assert row("SELECT COUNT(*) AS n FROM orders WHERE status='rejected'")["n"] == 0             # gar nicht erst angelegt
    set_price(admin, iid, "79")
    sale = row("SELECT * FROM trades WHERE kind='sell'")
    assert (sale["quantity"], sale["price"], sale["fee"], sale["amount"]) == (15, 79.0, 1093, 118500 - 1093)
    assert sale["realized"] == sale["amount"] - round(190945 * 15 / 20) and hold(pid, iid)["quantity"] == 5
    v = value(pid)
    assert v["value"] == depot(pid)["cash"] + 5 * 7900 and v["invested"] == 1000000 and v["gain"] == v["value"] - 1000000
    assert round(v["gain_pct"], 2) == round(v["gain"] / 10000, 2)

    # zu wenig Geld: abgelehnt, nichts gebucht
    cash = depot(pid)["cash"]
    r = order(admin, pid, iid, "buy", "1000")
    assert "Zu wenig Bargeld: nötig CHF 79’400.00" in r.text and depot(pid)["cash"] == cash
    rejected = row("SELECT * FROM orders WHERE status='rejected'")
    assert rejected["message"] == "dep.o_cash" and "Zu wenig Bargeld" in admin.get("/depots/{}".format(pid)).text
    # ein Limit ohne Deckung bleibt offen und sagt, woran es liegt; löschen und verfallen
    order(admin, pid, iid, "buy", "1000", "limit", limit="80")
    waiting = row("SELECT * FROM orders WHERE status='open'")
    assert waiting["message"] == "dep.o_cash"
    assert "Der Auftrag ist gelöscht" in admin.post("/depots/{}/auftrag/{}/loeschen".format(pid, waiting["id"]), data={"csrf": admin.csrf}).text
    assert "nicht mehr offen" in admin.post("/depots/{}/auftrag/{}/loeschen".format(pid, waiting["id"]), data={"csrf": admin.csrf}).text
    order(admin, pid, iid, "buy", "1", "limit", limit="10", valid=TODAY)
    with db.get() as conn:
        conn.execute("UPDATE orders SET valid_until='2020-01-01' WHERE status='open'")
    assert depots.process_open_orders() == 0 and row("SELECT status FROM orders ORDER BY id DESC LIMIT 1")["status"] == "expired"
    for bad, text in ((dict(qty="0"), "Stückzahl grösser als null"), (dict(qty="1", order_type="limit"), "Limitkurs"),
                      (dict(qty="1", order_type="stop"), "Stopkurs"), (dict(qty="1", order_type="limit", limit="5", valid="2020-01-01"), "Vergangenheit")):
        assert text in order(admin, pid, iid, "buy", **bad).text
    listing = admin.get("/depots/{}/buchungen".format(pid)).text
    assert "abgelaufen" in listing and "abgelehnt" in listing and "ausgeführt" in listing and "Stop" in listing

    # ausgeführte Aufträge lassen sich nicht löschen
    r = admin.post("/depots/{}/buchungen/{}/loeschen".format(pid, sale["id"]), data={"csrf": admin.csrf})
    assert "Ein ausgeführter Auftrag lässt sich nicht löschen" in r.text and row("SELECT COUNT(*) AS n FROM trades WHERE kind='sell'")["n"] == 1


def test_musterdepot_geld_und_eintraege(admin):
    pid = new_depot(admin, "Spiel", kind="paper", start_cash="1000", fee_fixed="10")
    iid = manual(admin, "eps", "50")
    post = lambda **kw: admin.post("/depots/{}/geld".format(pid), data=dict(csrf=admin.csrf, **kw))      # noqa: E731
    assert "CHF 500.00 eingezahlt" in post(kind="deposit", amount="500", note="Nachschub").text and depot(pid)["cash"] == 150000
    assert "CHF 200.00 ausgezahlt" in post(kind="withdraw", amount="200").text and depot(pid)["cash"] == 130000
    assert "reicht das Bargeld im Musterdepot nicht" in post(kind="withdraw", amount="5000").text and depot(pid)["cash"] == 130000
    assert "Betrag grösser als null" in post(kind="deposit", amount="0").text and "ist kein gültiger Betrag" in post(kind="deposit", amount="x").text
    # Kauf mit Datum: als Einzahlung dazu (das Bargeld bleibt) oder vom Bargeld; ohne Gebühr gilt die Regel des Depots
    entry(admin, pid, iid, day="2026-01-10", quantity="10", price="40", funding="deposit")
    assert depot(pid)["cash"] == 130000 and hold(pid, iid)["cost"] == 41000 and value(pid)["invested"] == 130000 + 41000
    entry(admin, pid, iid, day="2026-01-11", quantity="10", price="40", fee="0", funding="cash")
    assert depot(pid)["cash"] == 90000 and hold(pid, iid)["cost"] == 81000
    assert "reicht das Bargeld im Musterdepot nicht" in entry(admin, pid, iid, 400, quantity="100", price="40", funding="cash").text
    entry(admin, pid, iid, kind="sell", day="2026-02-01", quantity="20", price="45", tax="5")
    assert depot(pid)["cash"] == 90000 + 90000 - 1000 - 500 and hold(pid, iid) is None
    v = value(pid)
    assert (v["realized"], v["value"], v["positions"]) == (88500 - 81000, 178500, []) and v["gain"] == 7500
    page = admin.get("/depots/{}".format(pid)).text
    assert "Musterdepot" in page and "Spielgeld ein- oder auszahlen" in page and "Noch keine Positionen" in page
    assert "Woher kommt das Geld?" in admin.get("/depots/{}/eintrag/{}".format(pid, iid)).text
    # die Einzahlung zum ersten Kauf lässt sich nicht herauslöschen, wenn das Bargeld dann fehlte
    post(kind="withdraw", amount="1700")
    assert depot(pid)["cash"] == 8500 and len(trade_ids(pid)) == 8
    funding = row("SELECT id, amount, note FROM trades WHERE portfolio_id=? AND kind='deposit' AND traded_on='2026-01-10'", pid)
    assert (funding["amount"], funding["note"]) == (41000, "Test eps")
    r = admin.post("/depots/{}/buchungen/{}/loeschen".format(pid, funding["id"]), data={"csrf": admin.csrf})
    assert "reicht das Bargeld im Musterdepot nicht" in r.text and len(trade_ids(pid)) == 8 and depot(pid)["cash"] == 8500


# --------------------------------------------------------------------------- #
# Depots verwalten, Rechte, Sichtbarkeit
# --------------------------------------------------------------------------- #

def test_depot_anlegen_aendern_loeschen(admin):
    assert "Art des Depots" in admin.get("/depots/neu").text and 'value="paper" checked' in admin.get("/depots/neu?art=paper").text
    for bad, text in (({"name": " "}, "Bitte gib einen Namen an"), ({"currency": "XXX"}, "Währung"), ({"kind": "paper", "fee_fixed": "-1"}, "nicht negativ"),
                      ({"kind": "paper", "start_cash": "viel"}, "ist kein gültiger Betrag"), ({"kind": "paper", "fee_pct": "150"}, "nicht negativ")):
        r = new_depot(admin, expect=400, **dict({"name": "Falsch"}, **bad))
        assert text in r.text, text
    pid = new_depot(admin, "Altes Depot", kind="paper", start_cash="500", fee_fixed="7.50", fee_pct="0,25", note="Probe")
    edit = admin.get("/depots/{}/einstellungen".format(pid)).text
    assert 'name="fee_fixed" value="7.50"' in edit and 'name="fee_pct" value="0.25"' in edit and "Musterdepot – Art und Währung" in edit
    r = admin.post("/depots/{}/einstellungen".format(pid), data={"csrf": admin.csrf, "name": "Neues Depot X", "kind": "real", "currency": "USD",
                                                                 "sharing": "shared", "fee_min": "3"})
    assert "Depot «Neues Depot X» ist gespeichert" in r.text
    pf = depot(pid)
    assert (pf["kind"], pf["currency"], pf["fee_fixed"], pf["fee_min"], pf["cash"]) == ("paper", "CHF", 0, 300, 50000)   # Art und Währung bleiben
    r = admin.post("/depots/{}/einstellungen".format(pid), data={"csrf": admin.csrf, "name": ""})
    assert r.status_code == 400 and "Bitte gib einen Namen an" in r.text
    # ein echtes Depot kennt keine Gebührenregel
    real = new_depot(admin, "Echt", fee_fixed="9", start_cash="100")
    assert (depot(real)["fee_fixed"], depot(real)["cash"]) == (0, 0) and trade_ids(real) == []
    iid = manual(admin, "zeta", "10")
    entry(admin, pid, iid, quantity="1", price="10", funding="cash")
    assert "Anzahl: 2" in admin.get("/depots/{}/einstellungen".format(pid)).text
    r = admin.post("/depots/{}/einstellungen".format(pid), data={"csrf": admin.csrf, "action": "delete"})
    assert "Depot «Neues Depot X» ist gelöscht" in r.text and depot(pid) is None
    assert row("SELECT COUNT(*) AS n FROM trades")["n"] == 0 and admin.get("/depots/{}".format(pid)).status_code == 404


def test_titel_von_hand_und_beobachten(admin):
    pid = new_depot(admin)
    iid = manual(admin, "eta", "12.50", currency="EUR", kind="fund")
    r = admin.post("/depots/titel/neu", data={"csrf": admin.csrf, "name": "Doppelt", "ticker": "ETA", "currency": "CHF", "price": "1"})
    assert "Das Kürzel «ETA» gibt es schon" in r.text
    for bad in ({"price": "0"}, {"name": ""}, {"currency": "XXX"}):
        data = {"csrf": admin.csrf, "name": "Neu", "ticker": "NEU", "currency": "CHF", "price": "1"}
        data.update(bad)
        admin.post("/depots/titel/neu", data=data)
    assert row("SELECT COUNT(*) AS n FROM instruments")["n"] == 1
    # mit gewähltem Depot führt ein neuer Titel gleich zum Eintrag
    r = admin.post("/depots/titel/neu", data={"csrf": admin.csrf, "name": "Theta AG", "ticker": "theta", "currency": "CHF", "price": "5",
                                              "depot": str(pid)}, follow_redirects=False)
    assert "/depots/{}/eintrag/".format(pid) in r.headers["location"]
    page = admin.get("/depots/titel/{}".format(iid)).text
    assert "EUR 12.50" in page and "Fonds" in page and "Kurs von Hand" in page and "Kurs setzen" in page and "Titel löschen" in page
    assert "Kurs von «Test eta» ist gesetzt" in set_price(admin, iid, "13").text
    inst = row("SELECT * FROM instruments WHERE id=?", iid)
    assert (inst["price"], inst["prev_close"]) == (13.0, 12.5)
    set_price(admin, iid, "14")                                    # am selben Tag bleibt der Vortageskurs
    assert row("SELECT prev_close FROM instruments WHERE id=?", iid)["prev_close"] == 12.5
    assert "Kurs grösser als null" in set_price(admin, iid, "0").text
    assert admin.post("/depots/titel/{}".format(iid), data={"csrf": admin.csrf, "action": "unsinn"}).status_code == 400
    assert admin.get("/depots/titel/99999").status_code == 404
    # Beobachtungsliste
    watch = lambda c: c.post("/depots/titel/{}".format(iid), data={"csrf": c.csrf, "action": "watch"})      # noqa: E731
    assert "steht auf deiner Beobachtungsliste" in watch(admin).text and "Beobachtungsliste" in admin.get("/depots").text
    assert "+12.00 %" in admin.get("/depots").text
    assert "wird in einem Depot oder auf einer Beobachtungsliste gebraucht" in admin.post(
        "/depots/titel/{}".format(iid), data={"csrf": admin.csrf, "action": "delete"}).text
    assert "von deiner Beobachtungsliste genommen" in watch(admin).text
    r = admin.post("/depots/titel/{}".format(iid), data={"csrf": admin.csrf, "action": "delete"})
    assert "Titel «Test eta» ist gelöscht" in r.text and row("SELECT COUNT(*) AS n FROM instruments")["n"] == 1
    # ohne Internet sagt die Suche, woran es liegt
    page = admin.get("/depots/titel?q=nestle").text
    assert "Der Abruf von Kursen aus dem Internet ist ausgeschaltet" in page and "Nichts gefunden für «nestle»" in page
    assert "Theta AG" in admin.get("/depots/titel?q=theta&depot={}".format(pid)).text
    r = admin.post("/depots/titel/aufnehmen", data={"csrf": admin.csrf, "provider": "yahoo", "symbol": "NESN.SW"})
    assert "Der Abruf von Kursen aus dem Internet ist ausgeschaltet" in r.text


def test_rechte(admin, make_user):
    pid = new_depot(admin, "Gemeinsam", kind="paper", start_cash="1000")
    iid = manual(admin, "iota", "10")
    order(admin, pid, iid, "buy", "5")
    reader, nobody = make_user("depotleser", {"depot": 1}), make_user("ohnedepot", {"haushalt": 2})
    page = reader.get("/depots/{}".format(pid)).text
    assert "Test iota" in page and "Titel kaufen" not in page and "Einstellungen" not in page and "Spielgeld ein- oder auszahlen" not in page
    assert "Neues Depot" not in reader.get("/depots").text and "/loeschen" not in reader.get("/depots/{}/buchungen".format(pid)).text
    assert 'action="/depots/titel/neu"' not in reader.get("/depots/titel").text and "Kurs setzen" not in reader.get("/depots/titel/{}".format(iid)).text
    for path in ("/depots/neu", "/depots/{}/einstellungen".format(pid), "/depots/{}/handel/{}".format(pid, iid),
                 "/depots/{}/eintrag/{}".format(pid, iid)):
        assert reader.get(path).status_code == 403, path
    posts = [("/depots/neu", {"name": "X"}), ("/depots/{}/einstellungen".format(pid), {"action": "delete"}),
             ("/depots/{}/geld".format(pid), {"kind": "deposit", "amount": "5"}), ("/depots/{}/handel/{}".format(pid, iid), {"side": "buy", "quantity": "1"}),
             ("/depots/{}/eintrag/{}".format(pid, iid), {"quantity": "1", "price": "1"}), ("/depots/titel/neu", {"name": "X"}),
             ("/depots/titel/aufnehmen", {"provider": "yahoo", "symbol": "X"}), ("/depots/titel/{}".format(iid), {"action": "price", "price": "1"}),
             ("/depots/{}/buchungen/1/loeschen".format(pid), {}), ("/depots/{}/auftrag/1/loeschen".format(pid), {})]
    for path, data in posts:
        assert reader.post(path, data=dict(csrf=reader.csrf, **data)).status_code == 403, path
        assert admin.post(path, data=data).status_code == 400, path          # ohne Formular-Token
    assert depot(pid)["cash"] == 95000 and row("SELECT price FROM instruments WHERE id=?", iid)["price"] == 10.0
    # lesen heisst auch: Kurse holen und die eigene Beobachtungsliste führen
    assert "Die Kurse sind nachgeführt" in reader.post("/depots/{}/aktualisieren".format(pid), data={"csrf": reader.csrf}).text
    assert "steht auf deiner Beobachtungsliste" in reader.post("/depots/titel/{}".format(iid), data={"csrf": reader.csrf, "action": "watch"}).text
    assert reader.get("/depots/api/{}/verlauf".format(pid)).status_code == 200
    for path in ("/depots", "/depots/{}".format(pid), "/depots/titel", "/depots/titel/{}".format(iid)):
        assert nobody.get(path).status_code == 403, path
    assert nobody.get("/depots/api/{}/verlauf".format(pid)).status_code == 401
    assert nobody.get("/depots/api/titel/{}/verlauf".format(iid)).status_code == 401
    french = make_user("depotfr", {"depot": 2}, lang="fr")
    assert "Dépôts fictifs" in french.get("/depots").text and "Passer l’ordre d’achat" in french.get("/depots/{}/handel/{}".format(pid, iid)).text


def test_private_depots_bleiben_privat(admin, make_user):
    anna, ben = make_user("annadepot", {"depot": 2}), make_user("bendepot", {"depot": 2})
    with db.get() as conn:
        ids = {r["username"]: r["id"] for r in conn.execute("SELECT id, username FROM users")}
    secret = new_depot(anna, "Annas Depot", sharing="private")
    iid = manual(anna, "kappa", "100")
    entry(anna, secret, iid, quantity="3", price="90")
    shared = new_depot(admin, "Familie")
    assert "Annas Depot" in anna.get("/depots").text and ">privat<" in anna.get("/depots").text
    assert "Sichtbar nur für: Annadepot" in anna.get("/depots/{}".format(secret)).text
    for other in (admin, ben):
        assert "Annas Depot" not in other.get("/depots").text and "Familie" in other.get("/depots").text
        for path in ("/depots/{}", "/depots/{}/buchungen", "/depots/{}/buchungen?format=csv", "/depots/{}/einstellungen",
                     "/depots/{}/eintrag/" + str(iid), "/depots/{}/handel/" + str(iid), "/depots/api/{}/verlauf"):
            assert other.get(path.format(secret)).status_code == 404, path
        assert other.post("/depots/{}/einstellungen".format(secret), data={"csrf": other.csrf, "action": "delete"}).status_code == 404
        assert other.post("/depots/{}/eintrag/{}".format(secret, iid), data={"csrf": other.csrf, "quantity": "1", "price": "1"}).status_code == 404
        assert other.post("/depots/{}/buchungen/1/loeschen".format(secret), data={"csrf": other.csrf}).status_code == 404
        assert other.get("/depots/api/titel/{}/kurs?tag=2026-01-01&depot={}".format(iid, secret)).status_code == 404
        # der Titel, der nur in Annas Depot liegt, steht nicht in der Liste der anderen; die Titelseite nennt ihr Depot nicht
        assert "Test kappa" not in other.get("/depots/titel").text and "Annas Depot" not in other.get("/depots/titel/{}".format(iid)).text
        assert "Echte Depots, Wert" not in other.get("/").text or "CHF 0.00" in other.get("/").text
    assert "Test kappa" in anna.get("/depots/titel").text and "CHF 300.00" in anna.get("/").text
    with db.get() as conn:
        assert depots.totals(conn, ids["admin"])[0]["real"]["value"] == 0 and depots.totals(conn, ids["annadepot"])[0]["real"]["value"] == 30000
    assert depot(secret) is not None and len(trade_ids(secret)) == 1
    # löschen lässt sich der Titel von anderen nicht – er wird gebraucht
    assert "wird in einem Depot" in admin.post("/depots/titel/{}".format(iid), data={"csrf": admin.csrf, "action": "delete"}).text

    # Anna nimmt Ben dazu; ein Benutzer ohne Recht lässt sich nicht unterschieben
    stranger = make_user("fremder", {"haushalt": 1})
    with db.get() as conn:
        stranger_id = conn.execute("SELECT id FROM users WHERE username='fremder'").fetchone()[0]
    form = anna.get("/depots/{}/einstellungen".format(secret)).text
    assert "Bendepot" in form and "Fremder" not in form
    anna.post("/depots/{}/einstellungen".format(secret), data={"csrf": anna.csrf, "name": "Annas Depot", "sharing": "private",
                                                               "owners": [str(ids["bendepot"]), str(stranger_id), "99999"]})
    with db.get() as conn:
        assert [o["username"] for o in depots.owners(conn, secret)] == ["annadepot", "bendepot"]
    assert "Annas Depot" in ben.get("/depots").text and admin.get("/depots/{}".format(secret)).status_code == 404
    assert stranger.get("/depots").status_code == 403

    # wer als Einziger ein privates Depot sieht, lässt sich nicht löschen
    mine = new_depot(ben, "Bens Depot", sharing="private")
    r = admin.post("/admin/benutzer/{}".format(ids["bendepot"]), data={"csrf": admin.csrf, "action": "delete"})
    assert "sieht als einzige Person private Depots (Anzahl: 1)" in r.text and "Bens Depot" not in r.text
    ben.post("/depots/{}/einstellungen".format(mine), data={"csrf": ben.csrf, "name": "Bens Depot", "sharing": "shared"})
    assert "Bens Depot" in admin.get("/depots").text
    r = admin.post("/admin/benutzer/{}".format(ids["bendepot"]), data={"csrf": admin.csrf, "action": "delete"})
    assert "sieht als einzige Person" not in r.text
    with db.get() as conn:
        assert [o["username"] for o in depots.owners(conn, secret)] == ["annadepot"]


# --------------------------------------------------------------------------- #
# Übernahme aus dem Programm «Musterdepot»
# --------------------------------------------------------------------------- #

def musterdepot_file(tmp_path, with_data=True):
    """Eine Datenbank, wie sie das Programm «Musterdepot» führt (die Tabellen, die Fünfliber liest)."""
    import sqlite3
    path = tmp_path / "musterdepot.db"
    path.unlink(missing_ok=True)
    src = sqlite3.connect(path)
    src.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT, password_hash TEXT);
        CREATE TABLE portfolios (id INTEGER PRIMARY KEY, user_id INTEGER, name TEXT, description TEXT, currency TEXT, cash REAL,
                                 fee_fixed REAL, fee_pct REAL, fee_min REAL, created_at TEXT);
        CREATE TABLE instruments (id INTEGER PRIMARY KEY, provider TEXT, symbol TEXT, ticker TEXT, name TEXT, kind TEXT, currency TEXT,
                                  exchange TEXT, price REAL, prev_close REAL, price_time TEXT, updated_at TEXT);
        CREATE TABLE price_history (instrument_id INTEGER, day TEXT, close REAL);
        CREATE TABLE orders (id INTEGER PRIMARY KEY, portfolio_id INTEGER, instrument_id INTEGER, side TEXT, order_type TEXT, quantity REAL,
                             limit_price REAL, stop_price REAL, valid_until TEXT, status TEXT, message TEXT, created_at TEXT, closed_at TEXT);
        CREATE TABLE transactions (id INTEGER PRIMARY KEY, portfolio_id INTEGER, instrument_id INTEGER, order_id INTEGER, kind TEXT,
                                   quantity REAL, price REAL, fx REAL, fee REAL, tax REAL, amount REAL, realized REAL, note TEXT, created_at TEXT);
        CREATE TABLE watchlist (user_id INTEGER, instrument_id INTEGER);
    """)
    if with_data:
        src.executescript("""
            INSERT INTO users VALUES (1, 'Admin', 'x'), (2, 'altdepot', 'x'), (3, 'gibtesnicht', 'x');
            INSERT INTO portfolios VALUES (1, 2, 'Altes Spiel', 'von früher', 'CHF', 9565.0, 5, 0.5, 9, '2026-01-01 08:00:00'),
                                          (2, 3, 'Verwaist', '', 'EUR', 100.0, 0, 0, 0, '2026-01-01 08:00:00');
            INSERT INTO instruments VALUES (7, 'manual', 'ALT', 'ALT', 'Alt AG', 'stock', 'CHF', '', 120.0, 118.0, '2026-03-01 10:00:00', '2026-03-01 10:00:00'),
                                           (8, 'yahoo', 'OLD.SW', 'OLD.SW', 'Old SA', 'etf', 'CHF', 'SIX', 50.0, 49.0, '2026-03-01 10:00:00', '2026-03-01 10:00:00');
            INSERT INTO price_history VALUES (7, '2026-01-10', 100.0), (7, '2026-02-10', 115.0), (8, '2026-02-10', 48.0);
            INSERT INTO orders VALUES (1, 1, 7, 'buy', 'market', 10, NULL, NULL, NULL, 'filled', 'Ausgeführt zu 100.0000 CHF', '2026-01-10 09:00:00', '2026-01-10 09:00:01'),
                                      (2, 1, 8, 'buy', 'limit', 5, 40.0, NULL, NULL, 'open', '', '2026-02-01 09:00:00', NULL);
            INSERT INTO transactions VALUES
                (1, 1, NULL, NULL, 'deposit', NULL, NULL, NULL, 0, 0, 10000.0, NULL, 'Startkapital', '2026-01-01 08:00:00'),
                (2, 1, 7, 1, 'buy', 10, 100.0, 1.0, 10.0, 0, -1010.0, NULL, '', '2026-01-10 09:00:01'),
                (3, 1, 7, NULL, 'sell', 4, 120.0, 1.0, 9.0, 0, 471.0, 67.0, '', '2026-02-10 12:00:00'),
                (4, 1, 7, NULL, 'dividend', 6, NULL, NULL, 0, 6.0, 104.0, NULL, 'Dividende 2025', '2026-02-20 12:00:00'),
                (5, 2, NULL, NULL, 'deposit', NULL, NULL, NULL, 0, 0, 100.0, NULL, '', '2026-01-01 08:00:00');
            INSERT INTO watchlist VALUES (2, 8), (3, 7);
        """)
    src.commit()
    src.close()
    return path


def test_uebernahme_aus_dem_musterdepot(admin, make_user, tmp_path):
    old = make_user("altdepot", {"depot": 2})
    upload = lambda path: admin.post("/depots/uebernehmen", data={"csrf": admin.csrf}, files={"file": ("musterdepot.db", path.read_bytes())})   # noqa: E731
    assert "musterdepot.db" in admin.get("/depots/uebernehmen").text and "Aus «Musterdepot» übernehmen" in admin.get("/depots").text
    assert old.get("/depots/uebernehmen").status_code == 403 and "Aus «Musterdepot» übernehmen" not in old.get("/depots").text
    r = upload(musterdepot_file(tmp_path))
    assert "Übernommen: 2 Depots mit 5 Einträgen" in r.text
    # das Depot gehört dem Benutzer mit demselben Namen und ist privat – der Administrator sieht nur das verwaiste
    assert "Verwaist" in r.text and "Altes Spiel" not in r.text and ">privat<" in r.text
    page = old.get("/depots").text
    assert "Altes Spiel" in page and "Verwaist" not in page and "Old SA" in page          # samt Beobachtungsliste
    pf = row("SELECT * FROM portfolios WHERE name='Altes Spiel'")
    assert (pf["kind"], pf["currency"], pf["cash"], pf["fee_fixed"], pf["fee_pct"], pf["fee_min"], pf["note"]) == \
        ("paper", "CHF", 956500, 500, 0.5, 900, "von früher")
    inst = row("SELECT * FROM instruments WHERE symbol='ALT'")
    assert (hold(pf["id"], inst["id"])["quantity"], hold(pf["id"], inst["id"])["cost"]) == (6, 60600)
    sale = row("SELECT * FROM trades WHERE portfolio_id=? AND kind='sell'", pf["id"])
    assert (sale["traded_on"], sale["amount"], sale["fee"], sale["realized"]) == ("2026-02-10", 47100, 900, 47100 - 40400)
    assert row("SELECT order_id FROM trades WHERE portfolio_id=? AND kind='buy'", pf["id"])["order_id"] is not None
    assert row("SELECT COUNT(*) AS n FROM orders WHERE portfolio_id=? AND status='open'", pf["id"])["n"] == 1
    assert row("SELECT COUNT(*) AS n FROM price_history")["n"] == 3
    v = value(pf["id"])
    assert (v["value"], v["invested"], v["dividends"]) == (956500 + 6 * 12000, 1000000, 10400)
    assert "Alt AG" in old.get("/depots/{}".format(pf["id"])).text and admin.get("/depots/{}".format(pf["id"])).status_code == 404
    # ein zweites Mal: Titel bleiben einmalig, die Depots kommen noch einmal
    upload(musterdepot_file(tmp_path))
    assert row("SELECT COUNT(*) AS n FROM instruments")["n"] == 2 and row("SELECT COUNT(*) AS n FROM portfolios")["n"] == 4
    # was keine Musterdepot-Datenbank ist, wird abgewiesen und hinterlässt nichts
    junk = tmp_path / "anderes.db"
    junk.write_bytes(b"SQLite format 3\x00" + b"\x00" * 200)
    text = tmp_path / "text.db"
    text.write_text("kein sqlite")
    for path in (junk, text, musterdepot_file(tmp_path, with_data=False).rename(tmp_path / "leer.db")):
        r = upload(path)
        assert ("keine Datenbank des Programms Musterdepot" in r.text) == (path.name != "leer.db"), path.name
    assert "Übernommen: 0 Depots" in r.text and row("SELECT COUNT(*) AS n FROM portfolios")["n"] == 4
    assert admin.post("/depots/uebernehmen", data={}, files={"file": ("x.db", b"x")}).status_code == 400
    from app import config
    assert not list(config.DATA_DIR.glob("musterdepot-*.db"))
