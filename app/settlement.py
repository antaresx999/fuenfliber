"""Käufe und Verkäufe vom Verrechnungskonto ins Depot übernehmen.

Ein echtes Depot kann ein Verrechnungskonto haben: das Konto (samt Unterkonten), von dem die Käufe abgehen. Buchungen
der Art «Geldanlage» auf diesem Konto warten dann beim Depot, bis sie übernommen oder als erledigt abgehakt sind.

Nennt die Bankdatei Titel, Stückzahl und Kurs (der Export von Yuh schreibt sie in den Buchungstext), wird daraus mit
einem Klick ein Eintrag im Depot: Die Gebühr ist, was über Stückzahl mal Kurs hinaus vom Konto abging. Der Titel
kommt von der Kursquelle (Börsenkürzel der Bank → Yahoo, bekannte Kryptowährungen → CoinGecko) oder wird mit dem
Kurs der Abrechnung von Hand geführt; die Zuordnung merkt sich Fünfliber je Kennung der Bank.

Wer die Liste sieht, sieht Buchungen des Kontos: Sie zeigt sich nur dem, der das Konto sieht und das Haushaltsbuch
lesen darf.
"""
import re

from . import db, depot_import, depots, fx, ledger, modules, money, quotes
from .ledger import Invalid

# « · BUY 1.0984 CHDVD SW Equity @ 182.08» am Ende des Buchungstexts (siehe importers/yuhcsv.py)
_TRADE = re.compile(r" · (BUY|SELL) (\d+(?:\.\d+)?) (.+?) @ (\d+(?:\.\d+)?)$")
_BLOOMBERG = re.compile(r"([A-Z0-9][A-Z0-9./-]{0,11}) ([A-Z]{2}) EQUITY")
# Börsenkürzel der Bank (Bloomberg) -> Endung bei Yahoo
EXCHANGES = {"SW": ".SW", "SE": ".SW", "VX": ".SW", "US": "", "UW": "", "UN": "", "UQ": "", "UP": "", "UA": "", "GY": ".DE",
             "GR": ".DE", "LN": ".L", "FP": ".PA", "NA": ".AS", "IM": ".MI", "SM": ".MC", "AV": ".VI", "BB": ".BR", "DC": ".CO",
             "SS": ".ST", "NO": ".OL", "FH": ".HE", "ID": ".IR", "PL": ".LS", "CN": ".TO", "CT": ".TO", "JP": ".T", "JT": ".T",
             "HK": ".HK", "AU": ".AX", "AT": ".AX"}
# Kürzel der Bank -> Kennung bei CoinGecko
CRYPTO = {"XBT": "bitcoin", "BTC": "bitcoin", "ETH": "ethereum", "SOL": "solana", "ADA": "cardano", "XRP": "ripple",
          "DOT": "polkadot", "LTC": "litecoin", "LINK": "chainlink", "AVAX": "avalanche-2", "DOGE": "dogecoin",
          "BNB": "binancecoin", "UNI": "uniswap", "XLM": "stellar", "ATOM": "cosmos", "ALGO": "algorand", "XTZ": "tezos",
          "AAVE": "aave", "BCH": "bitcoin-cash"}
NEW_MANUAL = "new:manual"


def candidate(asset):
    """Die Notierung bei einer Kursquelle zur Kennung der Bank: (Quelle, Kennung) oder None. Ohne Netzzugriff."""
    code = " ".join(asset.upper().split())
    if code in CRYPTO:
        return "coingecko", CRYPTO[code]
    match = _BLOOMBERG.fullmatch(code)
    if match and match.group(2) in EXCHANGES:
        return "yahoo", match.group(1) + EXCHANGES[match.group(2)]
    return None


def _may(user):
    return user["rights"].get("haushalt", modules.NONE) >= modules.READ


def heads(conn, user):
    """Konten, die als Verrechnungskonto zur Wahl stehen: die Hauptkonten, die der Benutzer sieht."""
    return [a for a in ledger.accounts(conn, user["id"]) if not a["sub"]] if _may(user) else []


def family(conn, pf, user):
    """Das Verrechnungskonto des Depots mit seinen Unterkonten – leer, wenn der Benutzer es nicht sieht."""
    if pf["kind"] != "real" or not pf["account_id"] or not _may(user):
        return []
    return [a for a in ledger.accounts(conn, user["id"]) if a["id"] == pf["account_id"] or a["parent_id"] == pf["account_id"]]


def parse(text, amount, currency):
    """Kauf oder Verkauf aus dem Buchungstext: {side, quantity, asset, price, fee, name} oder None.

    ``fee`` ist in der kleinsten Einheit der Währung der Buchung: was über Stückzahl mal Kurs hinaus abging (Kauf)
    oder davon fehlte (Verkauf).
    """
    match = _TRADE.search(text or "")
    if not match:
        return None
    quantity, price = float(match.group(2)), float(match.group(4))
    if quantity <= 0 or price <= 0:
        return None
    side = match.group(1).lower()
    gross = depots.to_minor(quantity * price, currency)
    fee = (abs(amount) - gross) if side == "buy" else (gross - amount)
    name = re.sub(r"^\d+(?:[.,]\d+)?x\s+", "", text[:match.start()].split(" · ")[0]).strip()
    return {"side": side, "quantity": quantity, "asset": " ".join(match.group(3).split()), "price": price,
            "fee": max(fee, 0), "name": name or match.group(3)}


def pending(conn, pf, user):
    """Was auf dem Verrechnungskonto aufs Depot wartet: (Zeilen mit Titel, Stückzahl und Kurs; übrige Geldanlagen)."""
    accounts = {a["id"]: a for a in family(conn, pf, user)}
    if not accounts:
        return [], []
    known, loose = [], []
    for tx in conn.execute(
            "SELECT t.id, t.account_id, t.booked_on, t.amount, t.counterparty, t.text FROM transactions t "
            "LEFT JOIN cash_trades c ON c.transaction_id=t.id WHERE t.type='investment' AND t.account_id IN ({}) "
            "AND c.trade_id IS NULL AND COALESCE(c.skipped, 0)=0 ORDER BY t.booked_on, t.id".format(
                ",".join("?" * len(accounts))), list(accounts)).fetchall():
        acc = accounts[tx["account_id"]]
        row = dict(tx, account=acc["name"], currency=acc["currency"])
        row["trade"] = parse(tx["text"], tx["amount"], acc["currency"])
        (known if row["trade"] else loose).append(row)
    return known, loose


def assets(conn, rows, user_id):
    """Je Kennung der Bank unter den wartenden Zeilen: der gemerkte Titel, der Vorschlag der Kursquelle und was sonst
    zur Wahl steht. ``value`` ist die Vorgabe fürs Auswahlfeld."""
    known = depots.known_instruments(conn, user_id)
    result = {}
    for row in rows:
        asset = row["trade"]["asset"]
        if asset in result:
            continue
        linked = db.one(conn, "SELECT i.* FROM asset_links l JOIN instruments i ON i.id=l.instrument_id WHERE l.asset=?", (asset,))
        cand = candidate(asset)
        existing = db.one(conn, "SELECT * FROM instruments WHERE provider=? AND symbol=?", cand) if cand else None
        if not linked and not existing and not cand:      # ein Titel mit Kurs von Hand, der so heisst
            existing = db.one(conn, "SELECT * FROM instruments WHERE provider='manual' AND symbol=?", (_manual_symbol(asset),))
        chosen = linked or existing
        result[asset] = {
            "asset": asset, "name": row["trade"]["name"], "candidate": None if existing or not cand else cand,
            "value": "i:{}".format(chosen["id"]) if chosen else "new:{}:{}".format(*cand) if cand else NEW_MANUAL,
            "instruments": ([chosen] if chosen and chosen["id"] not in {i["id"] for i in known} else []) + known}
    return list(result.values())


def _manual_symbol(asset):
    return re.sub(r"[^A-Z0-9]+", "-", asset.upper()).strip("-")[:30] or "TITEL"


def _resolve(asset, value, first, user_id):
    """Der Titel zur Wahl des Benutzers. Legt ihn nötigenfalls an – mit Netzzugriff, darum nie in einer Transaktion."""
    if value.startswith("i:"):
        with db.get() as conn:
            inst = next((i for i in depots.known_instruments(conn, user_id) if i["id"] == ledger._int(value[2:])), None)
            if not inst:        # der gemerkte Titel liegt vielleicht nur in einem Depot, das der Benutzer nicht sieht
                inst = db.one(conn, "SELECT i.* FROM asset_links l JOIN instruments i ON i.id=l.instrument_id "
                                    "WHERE l.asset=? AND i.id=?", (asset, ledger._int(value[2:])))
        if not inst:
            raise Invalid("dep.stl_err_title", asset=asset)
        return inst
    cand = candidate(asset)
    if cand and value == "new:{}:{}".format(*cand):          # nur der eigene Vorschlag, keine frei gewählte Kennung
        return quotes.get_or_create(cand[0], cand[1], name=first["trade"]["name"])
    if value != NEW_MANUAL:
        raise Invalid("dep.stl_err_title", asset=asset)
    symbol, price, day = _manual_symbol(asset), first["trade"]["price"], first["booked_on"]
    with db.get() as conn:
        row = db.one(conn, "SELECT * FROM instruments WHERE provider='manual' AND symbol=?", (symbol,))
        if not row:
            stamp = "{} 12:00:00".format(day)
            conn.execute(
                "INSERT INTO instruments (provider, symbol, ticker, name, kind, currency, price, prev_close, price_time, "
                "updated_at) VALUES ('manual',?,?,?,'other',?,?,?,?,?)",
                (symbol, symbol, first["trade"]["name"][:120], first["currency"], price, price, stamp, quotes.now()))
            row = db.one(conn, "SELECT * FROM instruments WHERE provider='manual' AND symbol=?", (symbol,))
            conn.execute("INSERT OR REPLACE INTO price_history VALUES (?,?,?)", (row["id"], day, price))
        return row


def _entry(conn, pf, inst, row):
    """Die Zahlen eines Eintrags im Depot aus einer Buchung: Kurs in der Währung des Titels, Wechselkurs in die
    Depotwährung, Gebühr in der Depotwährung."""
    trade, cash, day = row["trade"], row["currency"], row["booked_on"]
    price = trade["price"]
    if inst["currency"] != cash:
        factor = fx.factor(conn, cash, inst["currency"], day)
        if not factor:
            raise Invalid("dep.stmt_err_fx", name=inst["name"], currency=cash)
        price = trade["price"] * factor
    rate, fee = 1.0, trade["fee"]
    if inst["currency"] != pf["currency"]:
        # ging das Geld in der Depotwährung ab, gilt der Kurs, zu dem wirklich bezahlt wurde
        rate = trade["price"] / price if cash == pf["currency"] else fx.factor(conn, inst["currency"], pf["currency"], day)
        if not rate:
            raise Invalid("dep.stmt_err_fx", name=inst["name"], currency=inst["currency"])
    if cash != pf["currency"]:
        factor = fx.factor(conn, cash, pf["currency"], day)
        if not factor:
            raise Invalid("dep.stmt_err_fx", name=inst["name"], currency=cash)
        fee = depots.to_minor(depots.major(fee, cash) * factor, pf["currency"])
    return {"kind": trade["side"], "day": day, "quantity": repr(trade["quantity"]), "price": repr(price), "fx": repr(rate),
            "fee": money.plain(fee, pf["currency"]), "note": row["text"][:200]}


def book(pf, user, picked, chosen):
    """Bucht die angekreuzten Zeilen ins Depot. ``chosen``: {Kennung der Bank: Wahl des Titels}. Gibt die Zahl zurück."""
    with db.get() as conn:
        rows = [r for r in pending(conn, pf, user)[0] if r["id"] in picked]
        defaults = {a["asset"]: a["value"] for a in assets(conn, rows, user["id"])}
    if not rows:
        raise Invalid("dep.stl_err_none")
    instruments = {}
    for row in rows:                                 # zuerst die Titel: Die Kursquelle braucht das Netz
        asset = row["trade"]["asset"]
        if asset not in instruments:
            instruments[asset] = _resolve(asset, str(chosen.get(asset) or defaults[asset]), row, user["id"])
    with db.get() as conn:
        still = {r["id"] for r in pending(conn, pf, user)[0]}       # inzwischen von jemand anderem gebucht?
        count = 0
        for row in rows:
            if row["id"] not in still:
                continue
            # frisch gelesen: Ein Titel mit Kurs von Hand folgt dem Kurs der neusten Abrechnung
            inst = quotes.instrument(conn, instruments[row["trade"]["asset"]]["id"])
            depots.book_entry(conn, pf, inst, _entry(conn, pf, inst, row))
            depot_import._follow_price(conn, inst, {"price": row["trade"]["price"], "price_currency": row["currency"]},
                                       row["booked_on"])
            trade_id = conn.execute("SELECT MAX(id) FROM trades WHERE portfolio_id=? AND instrument_id=?",
                                    (pf["id"], inst["id"])).fetchone()[0]
            conn.execute("INSERT INTO cash_trades (transaction_id, trade_id) VALUES (?,?) ON CONFLICT(transaction_id) "
                         "DO UPDATE SET trade_id=excluded.trade_id, skipped=0", (row["id"], trade_id))
            conn.execute("INSERT OR REPLACE INTO asset_links (asset, instrument_id) VALUES (?,?)",
                         (row["trade"]["asset"], inst["id"]))
            count += 1
    return count


def skip(conn, pf, user, tx_id):
    """Hakt eine wartende Buchung ab: Sie gehört nicht ins Depot oder ist dort schon von Hand erfasst."""
    known, loose = pending(conn, pf, user)
    if tx_id not in {r["id"] for r in known + loose}:
        raise Invalid("dep.stl_err_none")
    conn.execute("INSERT INTO cash_trades (transaction_id, skipped) VALUES (?,1) ON CONFLICT(transaction_id) "
                 "DO UPDATE SET skipped=1", (tx_id,))
