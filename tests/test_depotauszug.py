"""Depotauszug der Bank (SWIFT MT571): lesen, mit dem Depot abgleichen, buchen. Die Dateien sind erfunden."""
import pytest

from app import config, db, depots, importers, inbox, quotes
from app.importers import mt571

from . import musterdateien as m
from .test_depots import chart, depot, entry, hold, manual, new_depot, row, trade_ids, value
from .test_geld import clean  # noqa: F401

pytestmark = pytest.mark.usefixtures("clean")


def upload(c, pid, data, name="depot.mt571", follow=True):
    return c.post("/depots/{}/auszug".format(pid), data={"csrf": c.csrf}, files={"file": (name, data)}, follow_redirects=follow)


def statement_id(pid):
    return row("SELECT id FROM depot_statements WHERE portfolio_id=? ORDER BY id DESC LIMIT 1", pid)["id"]


def book(c, pid, picks, action="book"):
    return c.post("/depots/{}/auszug/{}".format(pid, statement_id(pid)), data={"csrf": c.csrf, "action": action, "pick": picks})


def title(isin):
    return row("SELECT * FROM instruments WHERE isin=?", isin)


def test_datei_lesen():
    data = m.mt571(m.DEPOT, total="CHF20674,25")
    assert mt571.looks_like(data) and not mt571.looks_like(m.mt940([("261103", "-84.35", "Einkauf")]))
    (st,) = mt571.parse(data)
    assert (st.account, st.day, st.total, st.total_currency, st.notes) == ("1234.5678-9", "2026-12-07", 20674.25, "CHF", [])
    food, etf, bond, share = st.positions
    assert (food.isin, food.name, food.quantity, food.unit, food.price, food.price_currency, food.value) == \
        ("CH0000000019", "MUSTERFOOD N", 100.0, "SHS", 88.1, "CHF", 8810.0)
    assert (etf.isin, etf.name, etf.quantity, etf.price, etf.price_currency, etf.value_currency) == \
        ("IE0000000021", "MUSTER WELT ETF", 12.5, 101.4, "USD", "CHF")
    assert (bond.quantity, bond.unit, bond.percent, bond.price, bond.price_currency) == (10000.0, "FMT", True, 0.985, "CHF")   # Prozentkurs
    assert (share.isin, share.name, share.price, share.price_currency) == ("CH-Valor 7654321", "GENOSSENSCHAFT MUSTER ANTEIL", 200.0, "CHF")
    # zwei Seiten desselben Auszugs werden eine; ein anderes Depot bleibt für sich
    pages = m.mt571(m.DEPOT[:2], page="1/2") + m.mt571(m.DEPOT[2:], page="2/2") + m.mt571(m.DEPOT[:1], account="999")
    both = mt571.parse(pages)
    assert [(s.account, len(s.positions)) for s in both] == [("1234.5678-9", 4), ("999", 1)]
    # Eigenheiten: Minus vor der Menge, Menge ohne Art, Stichtag als Zeitraum, was sich nicht lesen lässt
    odd = mt571.parse(m.mt571([("NSHS3,", "ISIN CH0000000019 LEER VERKAUFT", "CHF10,", "NCHF30,"), ("7,", "TITEL OHNE ISIN", None, None),
                               ("???", "ISIN CH0000000035 X", "CHF1,", None)]).replace(b":67A:261207", b":67A:261101/261130"))[0]
    assert odd.day == "2026-11-30" and (odd.positions[0].quantity, odd.positions[0].value) == (-3.0, -30.0)
    assert (odd.positions[1].isin, odd.positions[1].quantity, odd.positions[1].price) == ("", 7.0, None)
    assert odd.positions[2].quantity is None and odd.notes == ["dep.stmt_note_price", "dep.stmt_note_quantity"]
    for junk, key in ((b":20:X\r\n:83C:/1\r\n-}", "dep.stmt_err_empty"), (b"nur text", "dep.stmt_err_empty")):
        with pytest.raises(importers.ParseError) as info:
            mt571.parse(junk)
        assert info.value.key == key
    # auf der Seite für Bankdateien weist Fünfliber den Auszug an den richtigen Ort
    with pytest.raises(importers.ParseError) as info:
        importers.parse(data, "depot.mt571")
    assert info.value.key == "imp.err_depot_statement"


def test_erster_auszug_legt_den_bestand_an(admin):
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9), ("USD", "2020-01-01", 1.125)])
    pid = new_depot(admin, "Bankdepot")
    assert "Depotauszug der Bank einlesen" in admin.get("/depots/{}".format(pid)).text
    r = upload(admin, pid, m.mt571(m.DEPOT, total="CHF20674,25"))
    assert "Depotauszug vom 07.12.2026" in r.text and "wartet auf den Abgleich" in r.text and "Depotnummer 1234.5678-9" in r.text
    assert r.text.count('name="pick"') == 4 and r.text.count("neuer Titel") == 4 and "Kurs der Bank" in r.text
    assert "MUSTERFOOD N" in r.text and "CH0000000019" in r.text and "CHF 88.10" in r.text and "0.9850" in r.text
    assert row("SELECT COUNT(*) AS n FROM instruments")["n"] == 0 and trade_ids(pid) == []      # die Vorschau legt nichts an
    assert "Ein Depotauszug vom 07.12.2026 wartet" in admin.get("/depots/{}".format(pid)).text and "Auszug wartet" in admin.get("/depots").text
    # dieselbe Datei noch einmal: kein zweiter Auszug
    upload(admin, pid, m.mt571(m.DEPOT, total="CHF20674,25"))
    assert row("SELECT COUNT(*) AS n FROM depot_statements")["n"] == 1

    r = book(admin, pid, ["p0", "p1", "p2", "p3"])
    assert "Der Depotauszug ist abgeglichen. Neue Einträge: 4" in r.text and "Auszug wartet" not in admin.get("/depots").text
    food, etf, bond, share = (title(isin) for isin in ("CH0000000019", "IE0000000021", "CH0000000035", "CH-Valor 7654321"))
    assert (food["provider"], food["symbol"], food["currency"], food["price"], food["price_time"]) == \
        ("manual", "CH0000000019", "CHF", 88.1, "2026-12-07 12:00:00")
    assert (etf["currency"], bond["price"], share["symbol"], share["price"]) == ("USD", 0.985, "CH-VALOR-7654321", 200.0)
    assert [(hold(pid, t["id"])["quantity"], hold(pid, t["id"])["cost"]) for t in (food, etf, bond, share)] == \
        [(100, 881000), (12.5, 101425), (10000, 985000), (5, 100000)]      # der ETF zum Wechselkurs der Bank
    buy = row("SELECT * FROM trades WHERE instrument_id=?", etf["id"])
    assert (buy["traded_on"], buy["price"], buy["note"]) == ("2026-12-07", 101.4, "Depotauszug vom 07.12.2026") and buy["fx"] == pytest.approx(0.8002, abs=1e-4)
    v = value(pid)
    assert v["complete"] and v["value"] == 881000 + 101400 + 985000 + 100000 and v["cost"] == 2067425
    assert (depot(pid)["account_no"], row("SELECT state FROM depot_statements")["state"]) == ("123456789", "booked")
    page = admin.get("/depots/{}/auszug/{}".format(pid, statement_id(pid))).text
    assert "abgeglichen" in page and 'name="pick"' not in page and "Angekreuztes buchen" not in page and page.count("stimmt") == 4
    assert "schon abgeglichen oder verworfen" in book(admin, pid, ["p0"]).text and len(trade_ids(pid)) == 4


def test_spaeterer_auszug_schlaegt_unterschiede_vor(admin):
    pid = new_depot(admin)
    upload(admin, pid, m.mt571(m.DEPOT, day="261101"))
    book(admin, pid, ["p0", "p1", "p2", "p3"])
    later = [("SHS120,", "ISIN CH0000000019\r\nMUSTERFOOD N", "CHF90,", "CHF10800,"),
             ("FMT10000,", "ISIN CH0000000035\r\n2 MUSTERBUND 14-34", "PCT99,", "CHF9900,"),
             ("SHS3,", "/CH/7654321\r\nGENOSSENSCHAFT MUSTER ANTEIL", None, "CHF630,")]
    r = upload(admin, pid, m.mt571(later, day="261201"))
    assert r.text.count('name="pick"') == 3 and r.text.count("stimmt") == 1 and "neuer Titel" not in r.text
    assert 'value="p0" checked' in r.text and 'value="p2" checked' in r.text and "fehlt im Auszug" in r.text
    etf = title("IE0000000021")
    assert 'value="m{}" aria-label'.format(etf["id"]) in r.text          # das Fehlende ist nicht angekreuzt
    food, bond, share = title("CH0000000019"), title("CH0000000035"), title("CH-Valor 7654321")
    assert "Neue Einträge: 2" in book(admin, pid, ["p0", "p2"]).text
    assert (hold(pid, food["id"])["quantity"], hold(pid, share["id"])["quantity"], hold(pid, etf["id"])["quantity"]) == (120, 3, 12.5)
    added = row("SELECT * FROM trades WHERE instrument_id=? ORDER BY id DESC LIMIT 1", food["id"])
    assert (added["kind"], added["quantity"], added["price"], added["traded_on"]) == ("buy", 20.0, 90.0, "2026-12-01")
    sold = row("SELECT * FROM trades WHERE instrument_id=? AND kind='sell'", share["id"])
    assert (sold["quantity"], sold["price"], sold["realized"]) == (2.0, 210.0, 42000 - 40000)
    # Titel mit Kurs von Hand folgen dem Auszug – auch wo nichts zu buchen war
    food, bond = title("CH0000000019"), title("CH0000000035")
    assert (food["price"], food["prev_close"], bond["price"], bond["prev_close"], bond["price_time"]) == (90.0, 88.1, 0.99, 0.985, "2026-12-01 12:00:00")
    assert row("SELECT close FROM price_history WHERE instrument_id=? AND day='2026-11-01'", bond["id"])["close"] == 0.985
    # ein älterer Auszug überschreibt keinen neueren Kurs und vergleicht mit dem Bestand von damals
    r = upload(admin, pid, m.mt571([("SHS100,", "ISIN CH0000000019 MUSTERFOOD N", "CHF70,", "CHF7000,")], day="261115"))
    assert r.text.count("stimmt") == 1 and "fehlt im Auszug" in r.text
    book(admin, pid, [])
    assert title("CH0000000019")["price"] == 90.0 and len(trade_ids(pid)) == 6
    # der ETF ist wirklich verkauft: ankreuzen – verkauft wird zum letzten bekannten Kurs
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9), ("USD", "2020-01-01", 1.125)])
    upload(admin, pid, m.mt571(later, day="261205"))
    r = book(admin, pid, ["m{}".format(etf["id"])])
    import re as _re
    assert "Neue Einträge: 1" in r.text, _re.findall(r'class="flash[^>]*>([^<]*)', r.text)
    assert hold(pid, etf["id"]) is None
    gone = row("SELECT * FROM trades WHERE instrument_id=? AND kind='sell'", etf["id"])
    assert (gone["quantity"], gone["price"], gone["fx"], gone["amount"]) == (12.5, 101.4, pytest.approx(0.8), 101400)
    # verwerfen
    upload(admin, pid, m.mt571(later, day="261206"))
    assert "Der Depotauszug ist verworfen" in book(admin, pid, [], action="drop").text
    assert row("SELECT state FROM depot_statements ORDER BY id DESC LIMIT 1")["state"] == "dropped" and len(trade_ids(pid)) == 7


def test_kurse_von_der_kursquelle(admin, monkeypatch):
    """Mit erreichbarer Kursquelle: Die ISIN findet eine Notierung in der Währung des Auszugs – sonst gilt der Kurs der Bank."""
    def fake(url, params=None, headers=None, service=""):
        query = (params or {}).get("q") or (params or {}).get("query") or ""
        if "search" in url and service == "yahoo":
            hits = {"CH0000000019": [("MUFO", "Musterfood ADR"), ("MUFO.SW", "Musterfood AG")],        # USA zuerst, Schweiz danach
                    "IE0000000021": [("MWLD.DE", "Muster Welt ETF")],                                   # nur in Euro notiert
                    "CH0000000035": [("FALSCH.SW", "Meldet eine andere Währung")]}.get(query, [])
            return {"quotes": [{"symbol": s, "longname": n, "quoteType": "EQUITY", "exchDisp": "Börse"} for s, n in hits]}
        if "search" in url:
            return {"coins": []}
        if url.endswith("MUFO.SW"):
            return {"chart": {"result": [chart()]}}
        if url.endswith("FALSCH.SW"):
            return {"chart": {"result": [chart("EUR")]}}
        raise quotes.QuoteError("dep.q_nodata")

    monkeypatch.setattr(quotes, "_get_json", fake)
    pid = new_depot(admin)
    known = manual(admin, "alt", "50")                      # ein Titel, den es schon gibt – ohne ISIN, im Depot
    entry(admin, pid, known, day="2026-11-01", quantity="4", price="50")
    r = upload(admin, pid, m.mt571(m.DEPOT[:3], day="261201"))
    assert "Yahoo Finance" in r.text and "MUFO.SW" in r.text and "MUFO<" not in r.text and "MWLD.DE" not in r.text
    assert "Ohne ISIN im Depot und darum nicht abgeglichen: Test alt (4)" in r.text and "fehlt im Auszug" not in r.text
    assert "Neue Einträge: 3" in book(admin, pid, ["p0", "p1", "p2"]).text
    food, etf, bond = title("CH0000000019"), title("IE0000000021"), title("CH0000000035")
    assert (food["provider"], food["symbol"], food["name"], food["price"]) == ("yahoo", "MUFO.SW", "Test AG", 101.5)      # Kurs der Quelle
    assert row("SELECT price FROM trades WHERE instrument_id=?", food["id"])["price"] == 88.1                           # gebucht zum Kurs des Auszugs
    assert (etf["provider"], etf["currency"]) == ("manual", "USD")                # keine Notierung in Dollar: Kurs der Bank
    assert (bond["provider"], bond["price"]) == ("manual", 0.985)                 # die Quelle meldet Euro statt Franken: Kurs der Bank
    assert row("SELECT COUNT(*) AS n FROM instruments WHERE symbol='FALSCH.SW'")["n"] == 1      # aufgenommen, aber nicht verbunden
    # der nächste Auszug kennt die Titel über die ISIN und fragt nicht mehr
    monkeypatch.setattr(quotes, "_get_json", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("keine Anfrage erwartet")))
    r = upload(admin, pid, m.mt571(m.DEPOT[:3], day="261205"))
    assert r.text.count("stimmt") == 3 and "neuer Titel" not in r.text
    # ein Titel von der Kursquelle, den es ohne ISIN schon gab, wird über die Notierung erkannt und bekommt die ISIN
    with db.get() as conn:
        conn.execute("UPDATE instruments SET isin='' WHERE id=?", (food["id"],))
        conn.execute("DELETE FROM depot_statements")
    monkeypatch.setattr(quotes, "_get_json", fake)
    r = upload(admin, pid, m.mt571(m.DEPOT[:3], day="261207"))
    assert r.text.count("stimmt") == 3
    book(admin, pid, [])
    assert title("CH0000000019")["id"] == food["id"]


def test_rechte_und_grenzen(admin, make_user):
    pid = new_depot(admin, "Gemeinsam")
    paper = new_depot(admin, "Spiel", kind="paper", start_cash="100")
    reader, anna = make_user("auszugleser", {"depot": 1}), make_user("annaauszug", {"depot": 2})
    data = m.mt571(m.DEPOT[:1])
    for bad, text in ((b"Datum;Betrag\n2026-01-01;5\n", "kein Depotauszug im Format SWIFT MT571"), (b"  ", "Die Datei ist leer"),
                      (m.mt940([("261103", "-84.35", "Einkauf")]), "kein Depotauszug im Format SWIFT MT571"),
                      (b":20:X\r\n:83C:/1\r\n:35B:\r\n-}", "keine Position eines Depots")):
        assert text in upload(admin, pid, bad).text, text
    assert "Das Datum liegt in der Zukunft" in upload(admin, pid, m.mt571(m.DEPOT[:1], day="991231")).text
    assert "nur in ein echtes Depot" in upload(admin, paper, data).text and "Depotauszug der Bank einlesen" not in admin.get("/depots/{}".format(paper)).text
    assert "mehrere Depots (Anzahl: 2)" in upload(admin, pid, data + m.mt571(m.DEPOT[:1], account="999")).text
    assert row("SELECT COUNT(*) AS n FROM depot_statements")["n"] == 0
    assert upload(reader, pid, data).status_code == 403 and "Depotauszug der Bank einlesen" not in reader.get("/depots/{}".format(pid)).text
    assert admin.post("/depots/{}/auszug".format(pid), files={"file": ("x", data)}).status_code == 400          # ohne Formular-Token
    upload(admin, pid, data)
    sid = statement_id(pid)
    page = reader.get("/depots/{}/auszug/{}".format(pid, sid)).text
    assert "MUSTERFOOD N" in page and 'name="pick"' not in page and "Angekreuztes buchen" not in page
    assert reader.post("/depots/{}/auszug/{}".format(pid, sid), data={"csrf": reader.csrf, "action": "book", "pick": "p0"}).status_code == 403
    assert admin.get("/depots/{}/auszug/99999".format(pid)).status_code == 404
    assert admin.get("/depots/{}/auszug/{}".format(paper, sid)).status_code == 404             # der Auszug gehört zu einem anderen Depot
    # mit hinterlegter Depotnummer: der passende Auszug aus einer Datei mit mehreren; eine fremde Nummer gibt einen Hinweis
    admin.post("/depots/{}/einstellungen".format(pid), data={"csrf": admin.csrf, "name": "Gemeinsam", "sharing": "shared", "account_no": "999"})
    assert depot(pid)["account_no"] == "999"
    r = upload(admin, pid, data + m.mt571(m.DEPOT[:2], account="999", day="261205"))
    assert "Depotauszug vom 05.12.2026" in r.text and r.text.count('name="pick"') == 2
    assert "nennt eine andere Depotnummer" in upload(admin, pid, m.mt571(m.DEPOT[:1], account="555", day="261206")).text
    # privates Depot: Auszug und Abgleich bleiben privat
    secret = new_depot(anna, "Annas Depot", sharing="private")
    upload(anna, secret, data)
    hidden = statement_id(secret)
    assert admin.get("/depots/{}/auszug/{}".format(secret, hidden)).status_code == 404
    assert admin.post("/depots/{}/auszug/{}".format(secret, hidden), data={"csrf": admin.csrf, "action": "drop"}).status_code == 404
    assert upload(admin, secret, data, follow=False).status_code == 404
    assert "Neue Einträge: 1" in book(anna, secret, ["p0"]).text and "MUSTERFOOD" not in admin.get("/depots/titel").text


def test_auszug_aus_dem_eingangsordner(admin, make_user):
    anna = make_user("annadepoteingang", {"depot": 2})
    shared = new_depot(admin, "Familie", account_no="1234.5678-9")
    new_depot(anna, "Annas Depot", sharing="private", account_no="777")
    assert depot(shared)["account_no"] == "123456789"
    (config.INBOX_DIR / "depot.mt571").write_bytes(m.mt571(m.DEPOT))
    assert inbox.process(config.INBOX_DIR / "depot.mt571") == (1, 0) and not (config.INBOX_DIR / "depot.mt571").exists()
    waiting = row("SELECT * FROM depot_statements")
    assert (waiting["portfolio_id"], waiting["state"], waiting["user_id"], waiting["filename"]) == (shared, "new", None, "depot.mt571")
    assert "Ein Depotauszug vom 07.12.2026 wartet" in admin.get("/depots/{}".format(shared)).text and trade_ids(shared) == []
    assert "Neue Einträge: 4" in book(admin, shared, ["p0", "p1", "p2", "p3"]).text
    # ohne passendes Depot – oder für ein privates – bleibt die Datei mit dem Grund im Ordner «fehler»
    for name, account in (("fremd.mt571", "42"), ("privat.mt571", "777")):
        (config.INBOX_DIR / name).write_bytes(m.mt571(m.DEPOT[:1], account=account))
        assert inbox.process(config.INBOX_DIR / name) == (0, 0)
    failed = config.INBOX_DIR / "fehler"
    assert sorted(p.name for p in failed.iterdir()) == ["fremd.mt571", "fremd.mt571.grund.txt", "privat.mt571", "privat.mt571.grund.txt"]
    assert "Depotnummer 42: Kein gemeinsames, echtes Depot trägt diese Nummer" in (failed / "fremd.mt571.grund.txt").read_text()
    assert "Depotnummer 777" in (failed / "privat.mt571.grund.txt").read_text()
    assert row("SELECT COUNT(*) AS n FROM depot_statements")["n"] == 1
    # auf der Seite für Bankdateien sagt Fünfliber, wohin der Auszug gehört
    r = admin.post("/import/hochladen", data={"csrf": admin.csrf}, files={"files": ("depot.mt571", m.mt571(m.DEPOT))})
    assert "Das ist ein Depotauszug (SWIFT MT571)" in r.text
