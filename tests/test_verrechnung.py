"""Verrechnungskonto eines Depots: Käufe aus dem Konto ins Depot übernehmen."""
import pytest

from app import db, quotes, settlement

from . import musterdateien as m
from .test_depots import chart, depot, hold, manual, new_depot, trade_ids
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx
from .test_import import upload
from .test_unterkonten import imports_of, tx_of

pytestmark = pytest.mark.usefixtures("clean")

FUND = m.yuh_row("12/03/2026", "INVEST_ORDER_EXECUTED", "1,5x Musterfonds", debit="-151.00 CHF", fees="1.00", side="BUY",
                 quantity="1.5", asset="MUSTER SW Equity", price="100")
COIN = m.yuh_row("14/03/2026", "INVEST_ORDER_EXECUTED", "0,002x Bitcoin", debit="-202.00 USD", fees="2", side="BUY",
                 quantity="0.002", asset="XBT", price="100000")
MORE = m.yuh_row("20/03/2026", "INVEST_ORDER_EXECUTED", "2x Musterfonds", debit="-202.00 CHF", fees="1.00", side="BUY",
                 quantity="2", asset="MUSTER SW Equity", price="100.5")


def rates():
    with db.get() as conn:      # 1 EUR = 0.9 CHF = 1.2 USD, also 1 USD = 0.75 CHF
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9), ("USD", "2020-01-01", 1.2)])


def read_in(c, name, rows):
    upload(c, (name, m.yuh_csv(rows)))
    c.post("/import/alle", data={"csrf": c.csrf})


def book(c, pid, picks, expect="/depots/{}", **titles):
    data = {"csrf": c.csrf, "pick": [str(p) for p in picks]}
    data.update({"title:" + asset: value for asset, value in titles.items()})
    r = c.post("/depots/{}/konto".format(pid), data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == expect.format(pid), r.text
    return c.get(r.headers["location"]).text


def trades_of(pid):
    with db.get() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM trades WHERE portfolio_id=? ORDER BY traded_on, id", (pid,))]


def waiting(pid, name="admin"):
    with db.get() as conn:
        user = db.one(conn, "SELECT id FROM users WHERE username=?", (name,))
        user["rights"] = {"haushalt": 2}
        pf = db.one(conn, "SELECT * FROM portfolios WHERE id=?", (pid,))
        known, loose = settlement.pending(conn, pf, user)
        return [r["id"] for r in known], [r["id"] for r in loose]


def settings(c, pid, expect=303, **kw):
    row = depot(pid)
    data = {"csrf": c.csrf, "name": row["name"], "sharing": "private" if row["private"] else "shared"}
    data.update(kw)
    r = c.post("/depots/{}/einstellungen".format(pid), data=data, follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def test_kennung_der_bank_und_buchungstext():
    assert settlement.candidate("MUSTER SW Equity") == ("yahoo", "MUSTER.SW")
    assert settlement.candidate("aapl us equity") == ("yahoo", "AAPL") and settlement.candidate("SAP GY Equity") == ("yahoo", "SAP.DE")
    assert settlement.candidate("XBT") == ("coingecko", "bitcoin") and settlement.candidate("ETH") == ("coingecko", "ethereum")
    assert settlement.candidate("Irgendein Fonds") is None and settlement.candidate("ABC ZZ Equity") is None
    # Kauf: Die Gebühr ist, was über Stückzahl mal Kurs hinaus abging
    buy = settlement.parse("1,5x Musterfonds · BUY 1.5 MUSTER SW Equity @ 100", -15100, "CHF")
    assert buy == {"side": "buy", "quantity": 1.5, "asset": "MUSTER SW Equity", "price": 100.0, "fee": 100, "name": "Musterfonds"}
    # Verkauf: was vom Erlös fehlt; nie negativ
    sell = settlement.parse("3x Musterfonds · SELL 3 MUSTER SW Equity @ 50.5", 15000, "CHF")
    assert (sell["side"], sell["fee"]) == ("sell", 150)
    assert settlement.parse("x · BUY 1 A @ 10", -900, "CHF")["fee"] == 0
    assert settlement.parse("Überweisung an Bank", -900, "CHF") is None and settlement.parse("x · BUY 0 A @ 10", -1, "CHF") is None


def test_kaeufe_aus_dem_konto_ins_depot(admin):
    rates()
    head = add_account(admin, "Yuh")
    usd = add_account(admin, "Yuh USD", currency="USD", parent_id=str(head))
    read_in(admin, "yuh.csv", [FUND, COIN])
    pid = new_depot(admin, "Yuh-Depot", cash_account=str(head))
    assert depot(pid)["account_id"] == head
    fund_tx, coin_tx = tx_of(head)[0]["id"], tx_of(usd)[0]["id"]
    assert waiting(pid) == ([fund_tx, coin_tx], [])
    page = admin.get("/depots/{}".format(pid)).text
    assert "Geldanlagen auf dem Konto «Yuh», die aufs Depot warten: 2." in page and 'href="/depots/{}/konto"'.format(pid) in page
    html = admin.get("/depots/{}/konto".format(pid)).text
    assert "Käufe aus dem Konto" in html and "<b>Musterfonds</b>" in html and "MUSTER SW Equity" in html and "Yuh USD" in html
    assert "Neu anlegen: Yahoo Finance · MUSTER.SW" in html and "Neu anlegen: CoinGecko · bitcoin" in html
    assert "Neu anlegen mit Kurs von Hand" in html and "CHF 1.00" in html and "USD 2.00" in html
    # ohne Netz gibt es den Titel der Kursquelle nicht: Es wird nichts gebucht
    assert "aus dem Internet ist ausgeschaltet" in book(admin, pid, [fund_tx, coin_tx], expect="/depots/{}/konto")
    # eine frei gewählte Kennung gilt nicht, nur der eigene Vorschlag
    wrong = book(admin, pid, [fund_tx, coin_tx], expect="/depots/{}/konto", **{"MUSTER SW Equity": "new:manual", "XBT": "new:yahoo:BOESE.SW"})
    assert "Für «XBT» ist kein gültiger Titel gewählt." in wrong and trade_ids(pid) == []
    assert "Nichts angekreuzt" in book(admin, pid, [], expect="/depots/{}/konto")

    # der Fonds mit dem Kurs der Abrechnung, Bitcoin auf einen vorhandenen Titel in Dollar
    coin = manual(admin, "BTC", "100000", currency="USD")
    done = book(admin, pid, [fund_tx, coin_tx], **{"MUSTER SW Equity": "new:manual", "XBT": "i:{}".format(coin)})
    assert "2 Einträge ins Depot gebucht." in done and "aufs Depot warten" not in done
    first, second = trades_of(pid)
    with db.get() as conn:
        fund = db.one(conn, "SELECT * FROM instruments WHERE provider='manual' AND symbol='MUSTER-SW-EQUITY'")
        links = dict(conn.execute("SELECT asset, instrument_id FROM asset_links").fetchall())
        linked = dict(conn.execute("SELECT transaction_id, trade_id FROM cash_trades").fetchall())
    assert (fund["name"], fund["currency"], fund["price"]) == ("Musterfonds", "CHF", 100.0)
    assert (first["kind"], first["traded_on"], first["quantity"], first["price"], first["fx"], first["fee"], first["amount"]) == (
        "buy", "2026-03-12", 1.5, 100.0, 1.0, 100, -15100) and first["instrument_id"] == fund["id"]
    assert first["note"] == "1,5x Musterfonds · BUY 1.5 MUSTER SW Equity @ 100"
    # 0.002 × 100'000 USD zu 0.75 = 150.00 CHF, dazu 2 USD Gebühr = 1.50 CHF
    assert (second["traded_on"], second["quantity"], second["price"], second["fx"], second["fee"], second["amount"]) == (
        "2026-03-14", 0.002, 100000.0, 0.75, 150, -15150) and second["instrument_id"] == coin
    assert links == {"MUSTER SW Equity": fund["id"], "XBT": coin} and linked == {fund_tx: first["id"], coin_tx: second["id"]}
    assert hold(pid, fund["id"])["quantity"] == 1.5 and waiting(pid) == ([], [])
    assert "wartet nichts aufs Depot" in admin.get("/depots/{}/konto".format(pid)).text
    # am Konto hat sich nichts geändert
    assert [(r["amount"], r["type"]) for r in tx_of(head)] == [(-15100, "investment")]

    # der nächste Export: Die Zuordnung ist gemerkt, ein Klick genügt
    read_in(admin, "yuh-2.csv", [FUND, COIN, MORE])
    more_tx = tx_of(head)[1]["id"]
    assert waiting(pid) == ([more_tx], [])
    assert '<option value="i:{}" selected>Musterfonds'.format(fund["id"]) in admin.get("/depots/{}/konto".format(pid)).text
    book(admin, pid, [more_tx])
    third = trades_of(pid)[2]
    assert (third["quantity"], third["price"], third["fee"], third["amount"]) == (2.0, 100.5, 100, -20200)
    assert hold(pid, fund["id"])["quantity"] == 3.5
    # der Titel mit Kurs von Hand folgt dem Kurs der neusten Abrechnung
    with db.get() as conn:
        assert db.one(conn, "SELECT price, price_time FROM instruments WHERE id=?", (fund["id"],)) == {"price": 100.5, "price_time": "2026-03-20 12:00:00"}

    # wird der Eintrag im Depot gelöscht, wartet die Buchung wieder; «Nicht übernehmen» hakt sie ab
    admin.post("/depots/{}/buchungen/{}/loeschen".format(pid, third["id"]), data={"csrf": admin.csrf})
    assert waiting(pid) == ([more_tx], []) and hold(pid, fund["id"])["quantity"] == 1.5
    r = admin.post("/depots/{}/konto".format(pid), data={"csrf": admin.csrf, "skip": str(more_tx)}, follow_redirects=True)
    assert "Abgehakt" in r.text and waiting(pid) == ([], [])
    # eine Geldanlage ohne Einzelheiten: von Hand erfassen, hier abhaken
    add_tx(admin, head, "500", type="investment", counterparty="Vorsorgestiftung", booked_on="2026-04-01")
    loose_tx = tx_of(head)[2]["id"]
    assert waiting(pid) == ([], [loose_tx])
    html = admin.get("/depots/{}/konto".format(pid)).text
    assert "Geldanlagen ohne Einzelheiten" in html and "Vorsorgestiftung" in html and 'name="pick"' not in html
    assert "aufs Depot warten: 1." in admin.get("/depots/{}".format(pid)).text
    admin.post("/depots/{}/konto".format(pid), data={"csrf": admin.csrf, "skip": str(loose_tx)})
    assert waiting(pid) == ([], [])
    assert "Nichts angekreuzt" in admin.post("/depots/{}/konto".format(pid), data={"csrf": admin.csrf, "skip": "999999"},
                                             follow_redirects=True).text
    # wird der Import zurückgenommen, verschwindet die Verbindung; die Einträge im Depot bleiben
    for imp in imports_of("yuh.csv") + imports_of("yuh-2.csv"):
        admin.post("/import/{}".format(imp["id"]), data={"csrf": admin.csrf, "action": "undo", "sure": "1"})
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM cash_trades").fetchone()[0] == 1          # nur noch die von Hand erfasste
    assert len(trades_of(pid)) == 2


def test_titel_von_der_kursquelle(admin, monkeypatch):
    """Der Vorschlag der Kursquelle wird angelegt; notiert der Titel in einer anderen Währung, rechnet der Tageskurs um."""
    rates()
    calls = []

    def fake(url, params=None, headers=None, service=""):
        calls.append((service, url.rsplit("/", 1)[-1]))
        return {"chart": {"result": [chart("USD")]}}

    monkeypatch.setattr(quotes, "_get_json", fake)
    head = add_account(admin, "Yuh")
    read_in(admin, "yuh.csv", [FUND])
    pid = new_depot(admin, "Yuh-Depot", cash_account=str(head))
    book(admin, pid, [tx_of(head)[0]["id"]])
    assert ("yahoo", "MUSTER.SW") in calls
    trade = trades_of(pid)[0]
    with db.get() as conn:
        inst = db.one(conn, "SELECT * FROM instruments WHERE id=?", (trade["instrument_id"],))
    assert (inst["provider"], inst["symbol"], inst["currency"]) == ("yahoo", "MUSTER.SW", "USD")
    # 100 CHF = 133.33 USD; bezahlt wurden Franken, also gilt der Kurs der Abrechnung: 1.5 × 100.00 + 1.00
    assert round(trade["price"], 4) == 133.3333 and round(trade["fx"], 6) == 0.75 and (trade["fee"], trade["amount"]) == (100, -15100)
    # beim nächsten Mal ist der Titel schon da und vorgewählt
    read_in(admin, "yuh-2.csv", [FUND, MORE])
    html = admin.get("/depots/{}/konto".format(pid)).text
    assert '<option value="i:{}" selected>'.format(inst["id"]) in html and "Neu anlegen: Yahoo" not in html


def test_ohne_wechselkurs_wird_nichts_gebucht(admin):
    head = add_account(admin, "Yuh")
    add_account(admin, "Yuh USD", currency="USD", parent_id=str(head))
    read_in(admin, "yuh.csv", [COIN])
    pid = new_depot(admin, "Yuh-Depot", cash_account=str(head))
    coin_tx = waiting(pid)[0][0]
    assert "fehlt ein Wechselkurs für USD" in book(admin, pid, [coin_tx], expect="/depots/{}/konto", XBT="new:manual")
    assert trade_ids(pid) == [] and waiting(pid) == ([coin_tx], [])


def test_verrechnungskonto_rechte_und_private_konten(admin, make_user):
    head = add_account(admin, "Yuh")
    sub = add_account(admin, "Yuh USD", currency="USD", parent_id=str(head))
    read_in(admin, "yuh.csv", [FUND])
    pid = new_depot(admin, "Yuh-Depot", cash_account=str(head))
    fund_tx = waiting(pid)[0][0]
    # ein Unterkonto oder ein Konto, das es nicht gibt, ist kein Verrechnungskonto; ein Musterdepot hat keines
    settings(admin, pid, expect=400, cash_account=str(sub))
    settings(admin, pid, expect=400, cash_account="999999")
    assert depot(pid)["account_id"] == head
    paper = new_depot(admin, "Spiel", kind="paper", cash_account=str(head))
    assert depot(paper)["account_id"] is None
    form = admin.get("/depots/{}/einstellungen".format(pid)).text
    assert '<option value="{}" selected>Yuh (CHF)</option>'.format(head) in form and "Yuh USD" not in form

    # lesen: Die Liste ist zu sehen, aber nichts lässt sich buchen oder abhaken
    reader = make_user("stlleser", {"depot": 1, "haushalt": 1})
    html = reader.get("/depots/{}/konto".format(pid)).text
    assert "Musterfonds" in html and 'name="pick"' not in html and 'name="skip"' not in html and "<select" not in html
    r = reader.post("/depots/{}/konto".format(pid), data={"csrf": reader.csrf, "pick": str(fund_tx)})
    assert r.status_code == 403
    # ohne Recht am Haushaltsbuch: kein Hinweis, keine Liste, kein Auswahlfeld – und Speichern lässt das Konto stehen
    blind = make_user("stlblind", {"depot": 2})
    assert "aufs Depot warten" not in blind.get("/depots/{}".format(pid)).text and blind.get("/depots/{}/konto".format(pid)).status_code == 404
    assert 'name="cash_account"' not in blind.get("/depots/{}/einstellungen".format(pid)).text
    r = blind.post("/depots/{}/konto".format(pid), data={"csrf": blind.csrf, "pick": str(fund_tx), "title:MUSTER SW Equity": "new:manual"})
    assert r.status_code == 404 and trade_ids(pid) == []
    settings(blind, pid, name="Yuh-Depot neu")
    assert (depot(pid)["name"], depot(pid)["account_id"]) == ("Yuh-Depot neu", head)

    # privates Konto: Wer es nicht sieht, erfährt beim gemeinsamen Depot nichts davon und löst es nicht aus Versehen
    anna = make_user("stlanna", {"depot": 2, "haushalt": 2})
    secret = add_account(anna, "Annas Konto bei Yuh", sharing="private")
    add_tx(anna, secret, "300", type="investment", counterparty="Geheimer Kauf", booked_on="2026-04-02")
    hers = new_depot(anna, "Annas Depot", cash_account=str(secret))
    assert "aufs Depot warten: 1." in anna.get("/depots/{}".format(hers)).text
    page = admin.get("/depots/{}".format(hers)).text
    assert "aufs Depot warten" not in page and "Annas Konto" not in page and admin.get("/depots/{}/konto".format(hers)).status_code == 404
    assert "Annas Konto" not in admin.get("/depots/{}/einstellungen".format(hers)).text
    settings(admin, hers, cash_account="")
    assert depot(hers)["account_id"] == secret
    settings(admin, pid, expect=400, cash_account=str(secret))
    # Anna selbst kann es lösen; mit dem Konto verschwindet die Verbindung von selbst
    settings(anna, hers, cash_account="")
    assert depot(hers)["account_id"] is None
    settings(anna, hers, cash_account=str(secret))
    with db.get() as conn:
        conn.execute("DELETE FROM transactions WHERE account_id=?", (secret,))
        conn.execute("DELETE FROM accounts WHERE id=?", (secret,))
    assert depot(hers)["account_id"] is None
