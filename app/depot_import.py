"""Depotauszüge der Bank (SWIFT MT571) einlesen und mit einem echten Depot abgleichen.

Ein Auszug nennt den Bestand an einem Stichtag, keine Käufe und Verkäufe. Der Abgleich vergleicht ihn mit dem
Bestand des Depots am selben Tag und schlägt für jeden Unterschied einen Eintrag vor: einen Kauf oder Verkauf der
fehlenden Stück zum Kurs des Auszugs. Gebucht wird erst, was der Benutzer bestätigt.

Was das heisst: Der Einstand einer so entstandenen Position ist der Kurs des Stichtags, nicht der wirkliche
Kaufpreis. Wer den genauen Einstand will, trägt die Käufe mit den Zahlen der Abrechnung ein – der nächste Auszug
findet dann nichts mehr zu tun.

Titel werden über die ISIN verbunden. Für eine ISIN, die Fünfliber noch nicht kennt, sucht es bei Yahoo Finance
eine Notierung in der Währung des Auszugs; findet es keine, entsteht ein Titel mit Kurs von Hand, den jeder
neue Auszug nachführt.
"""
import hashlib
import json
import logging
import re
from dataclasses import asdict
from datetime import date

from . import db, depots, fx, ledger, money, quotes
from .importers import ParseError, mt571

log = logging.getLogger("fuenfliber.depot_import")
Invalid = ledger.Invalid
EPS = 1e-6
MAX_LOOKUPS = 80

# Börsenkürzel von Yahoo -> Währung der Notierung (ohne Kürzel: USA)
_SUFFIX = {"SW": "CHF", "DE": "EUR", "F": "EUR", "BE": "EUR", "DU": "EUR", "HM": "EUR", "MU": "EUR", "SG": "EUR", "HA": "EUR",
           "PA": "EUR", "AS": "EUR", "BR": "EUR", "MI": "EUR", "MC": "EUR", "VI": "EUR", "LS": "EUR", "IR": "EUR", "HE": "EUR",
           "L": "GBP", "TO": "CAD", "V": "CAD", "ST": "SEK", "CO": "DKK", "OL": "NOK", "T": "JPY", "HK": "HKD", "AX": "AUD",
           "SI": "SGD", "": "USD"}
_REAL_ISIN = re.compile(r"[A-Z]{2}[A-Z0-9]{9}\d")


def _listing_currency(symbol):
    return _SUFFIX.get(symbol.rsplit(".", 1)[1].upper() if "." in symbol else "")


def candidate(isin, currency):
    """Sucht zur ISIN eine Notierung bei der Kursquelle, in der Währung des Auszugs. Netzzugriff; None, wenn keine passt."""
    if not _REAL_ISIN.fullmatch(isin or "") or not currency:
        return None
    results, _ = quotes.search(isin)
    for hit in results:
        if hit["provider"] == "yahoo" and _listing_currency(hit["symbol"]) == currency:
            return {"symbol": hit["symbol"], "name": hit["name"], "kind": hit["kind"], "exchange": hit["exchange"]}
    return None


def _pick(statements, pf):
    """Der Auszug zum Depot: der mit seiner Depotnummer, sonst der einzige der Datei."""
    wanted = pf["account_no"]
    if wanted:
        for statement in statements:
            if depots.account_key(statement.account) == wanted:
                return statement
    if len(statements) == 1:
        return statements[0]
    raise ParseError("dep.stmt_err_many", n=len(statements))


def _merge(positions):
    """Dieselbe ISIN zweimal im Auszug (etwa frei und gesperrt) ist für den Abgleich eine Position."""
    merged, order = {}, []
    for p in positions:
        key = p["isin"] or "name:" + p["name"]
        if key in merged and p["quantity"] is not None and merged[key]["quantity"] is not None:
            merged[key]["quantity"] += p["quantity"]
            if p["value"] is not None and merged[key]["value"] is not None:
                merged[key]["value"] += p["value"]
        elif key not in merged:
            merged[key] = p
            order.append(key)
    return [merged[key] for key in order]


def _insert(conn, pf, statement, positions, filename, digest, user_id):
    notes = list(statement.notes)
    if statement.day and statement.day > date.today().isoformat():
        raise ParseError("dep.err_future")
    if not statement.day:
        notes.append("dep.stmt_note_day")
    if pf["account_no"] and statement.account and depots.account_key(statement.account) != pf["account_no"]:
        notes.append("dep.stmt_note_account")
    waiting = conn.execute("SELECT id FROM depot_statements WHERE portfolio_id=? AND sha256=? AND state='new'",
                           (pf["id"], digest)).fetchone()
    if waiting:        # dieselbe Datei wartet schon
        return waiting[0]
    return conn.execute(
        "INSERT INTO depot_statements (portfolio_id, day, account, filename, sha256, positions, notes, user_id) VALUES (?,?,?,?,?,?,?,?)",
        (pf["id"], statement.day or date.today().isoformat(), statement.account[:40], (filename or "")[:120], digest,
         json.dumps(positions, ensure_ascii=False), ",".join(sorted(set(notes))), user_id)).lastrowid


def _prepare(statement):
    """Positionen des Auszugs als einfache Wörterbücher, je mit der Notierung der Kursquelle, wo eine passt (Netz)."""
    positions = _merge([asdict(p) for p in statement.positions])
    with db.get() as conn:
        known = {r[0] for r in conn.execute("SELECT isin FROM instruments WHERE isin<>''")}
    lookups = 0
    for p in positions:
        p["candidate"] = None
        if p["isin"] and p["isin"] not in known and lookups < MAX_LOOKUPS:
            lookups += 1
            p["candidate"] = candidate(p["isin"], p["price_currency"])
    return positions


def store(pf, data, filename, user_id):
    """Liest eine hochgeladene Datei und legt den Auszug zum Abgleich bereit. Gibt seine Nummer zurück. Wirft ParseError."""
    if pf["kind"] != "real":
        raise ParseError("dep.stmt_err_real_only")
    statement = _pick(mt571.parse(data), pf)
    positions = _prepare(statement)
    with db.get() as conn:
        return _insert(conn, pf, statement, positions, filename, hashlib.sha256(data).hexdigest(), user_id)


def store_from_inbox(data, filename):
    """Auszug aus dem Eingangsordner: Er findet sein Depot über die Depotnummer – nur gemeinsame, echte Depots, in
    welchem Mandanten auch immer (tragen zwei die Nummer, das im älteren).

    Gibt die Zahl der bereitgelegten Auszüge zurück. Wirft ParseError, wenn kein Depot die Nummer trägt.
    """
    statements, done = mt571.parse(data), 0
    digest = hashlib.sha256(data).hexdigest()
    for statement in statements:
        key = depots.account_key(statement.account)
        with db.get() as conn:
            pf = db.one(conn, "SELECT * FROM portfolios WHERE kind='real' AND private=0 AND account_no<>'' AND account_no=? "
                              "ORDER BY tenant_id, id LIMIT 1", (key,))
        if not pf:
            raise ParseError("dep.stmt_err_no_depot", account=statement.account or "–")
        positions = _prepare(statement)
        with db.use_tenant(pf["tenant_id"]), db.get() as conn:
            _insert(conn, pf, statement, positions, filename, digest, None)
        done += 1
    return done


def get(conn, pf, statement_id):
    row = db.one(conn, "SELECT * FROM depot_statements WHERE id=? AND portfolio_id=?", (statement_id, pf["id"]))
    if row:
        row["positions"] = json.loads(row["positions"])
        row["notes"] = [n for n in row["notes"].split(",") if n]
    return row


def waiting(conn, portfolio_id):
    return db.all_(conn, "SELECT id, day, filename, created_at FROM depot_statements WHERE portfolio_id=? AND state='new' "
                         "ORDER BY day, id", (portfolio_id,))


def _held_on(conn, portfolio_id, day):
    """Bestand je Titel am Ende des Tages, gerechnet aus den Einträgen bis dahin."""
    return {r[0]: r[1] for r in conn.execute(
        "SELECT instrument_id, SUM(CASE WHEN kind='buy' THEN quantity ELSE -quantity END) FROM trades "
        "WHERE portfolio_id=? AND kind IN ('buy','sell') AND traded_on<=? GROUP BY instrument_id", (portfolio_id, day))}


def _manual_symbol(position):
    """Kennung eines Titels mit Kurs von Hand: die ISIN, ohne ISIN der Name."""
    return re.sub(r"[^A-Z0-9]+", "-", (position["isin"] or position["name"]).upper()).strip("-")[:30] or "TITEL"


def _instrument_for(conn, position):
    """Der Titel im Bestand von Fünfliber zu einer Position: über die ISIN, sonst über die Notierung der Kursquelle,
    sonst – für Positionen ohne ISIN – über den Namen eines Titels mit Kurs von Hand."""
    if position["isin"]:
        inst = db.one(conn, "SELECT * FROM instruments WHERE isin=? ORDER BY provider='manual', id LIMIT 1", (position["isin"],))
        if inst:
            return inst
    if position.get("candidate"):
        inst = db.one(conn, "SELECT * FROM instruments WHERE provider='yahoo' AND symbol=?", (position["candidate"]["symbol"],))
        if inst:
            return inst
    return db.one(conn, "SELECT * FROM instruments WHERE provider='manual' AND symbol=?", (_manual_symbol(position),))


def plan(conn, pf, statement):
    """Der Abgleich: je Position des Auszugs ein Vorschlag, dazu was im Depot liegt und im Auszug fehlt.

    Gibt (Zeilen, fehlende, nicht zuordenbare) zurück. Jede Zeile trägt ``key`` (zum Ankreuzen), ``action``
    (ok, buy, sell), die Stückzahlen und ``bookable``.
    """
    held = _held_on(conn, pf["id"], statement["day"])
    rows = []
    for index, p in enumerate(statement["positions"]):
        inst = _instrument_for(conn, p)
        have = held.pop(inst["id"], 0.0) if inst else 0.0
        quantity = p["quantity"]
        diff = (quantity - have) if quantity is not None else 0.0
        bookable = quantity is not None and p["price"] is not None and p["price_currency"] in money.CURRENCIES
        action = "ok" if abs(diff) < EPS else "buy" if diff > 0 else "sell"
        rows.append({
            "key": "p{}".format(index), "position": p, "instrument": inst, "have": have, "diff": abs(diff), "action": action,
            "bookable": bookable, "checked": bookable and action != "ok",
            "source": (inst["provider"] if inst else "yahoo" if p.get("candidate") else "manual"),
            "symbol": inst["ticker"] if inst else p["candidate"]["symbol"] if p.get("candidate") else "",
        })
    missing, loose = [], []
    for instrument_id, quantity in held.items():
        if quantity <= EPS:
            continue
        inst = quotes.instrument(conn, instrument_id)
        if not inst["isin"]:
            loose.append({"instrument": inst, "have": quantity})
            continue
        close = conn.execute("SELECT close FROM price_history WHERE instrument_id=? AND day<=? ORDER BY day DESC LIMIT 1",
                             (instrument_id, statement["day"])).fetchone()
        price = close[0] if close else inst["price"]
        missing.append({"key": "m{}".format(instrument_id), "instrument": inst, "have": quantity, "price": price,
                        "bookable": price is not None, "checked": False})
    return rows, missing, loose


def _ensure_instrument(position, day):
    """Sorgt dafür, dass es den Titel einer Position gibt, und gibt ihn zurück. Netzzugriff; nie in einer Transaktion."""
    with db.get() as conn:
        inst = _instrument_for(conn, position)
    cand, isin, currency = position.get("candidate"), position["isin"], position["price_currency"]
    if not inst and cand:
        try:
            inst = quotes.get_or_create("yahoo", cand["symbol"], cand["symbol"], cand["name"], cand["kind"], cand["exchange"])
        except Invalid:
            inst = None
        if inst and inst["currency"] != currency:       # andere Währung als im Auszug: lieber der Kurs der Bank
            inst = None
    if inst:
        if isin and not inst["isin"]:
            with db.get() as conn:
                conn.execute("UPDATE instruments SET isin=? WHERE id=? AND isin=''", (isin, inst["id"]))
        return inst
    symbol = _manual_symbol(position)
    stamp = "{} 12:00:00".format(day)
    with db.get() as conn:
        row = db.one(conn, "SELECT * FROM instruments WHERE provider='manual' AND symbol=?", (symbol,))
        if not row:
            conn.execute(
                "INSERT INTO instruments (provider, symbol, ticker, name, kind, currency, price, prev_close, price_time, updated_at, "
                "isin) VALUES ('manual',?,?,?,'other',?,?,?,?,?,?)",
                (symbol, symbol, position["name"] or symbol, currency, position["price"], position["price"], stamp, quotes.now(), isin))
            row = db.one(conn, "SELECT * FROM instruments WHERE provider='manual' AND symbol=?", (symbol,))
            conn.execute("INSERT OR REPLACE INTO price_history VALUES (?,?,?)", (row["id"], day, position["price"]))
        return row


def _numbers(conn, pf, inst, position, day):
    """Kurs in der Währung des Titels und Wechselkurs in die Depotwährung für einen Eintrag aus dem Auszug."""
    unit, currency = position["price"], position["price_currency"]
    price = unit
    if inst["currency"] != currency:
        factor = fx.factor(conn, currency, inst["currency"], day)
        if not factor:
            raise Invalid("dep.stmt_err_fx", name=inst["name"], currency=currency)
        price = unit * factor
    if inst["currency"] == pf["currency"]:
        return price, 1.0
    value, quantity = position["value"], position["quantity"]
    if value and quantity and position["value_currency"] == pf["currency"] and inst["currency"] == currency:
        return price, abs(value) / abs(quantity * unit)        # der Kurs, mit dem die Bank selbst gerechnet hat
    factor = fx.factor(conn, inst["currency"], pf["currency"], day)
    if not factor:
        raise Invalid("dep.stmt_err_fx", name=inst["name"], currency=inst["currency"])
    return price, factor


def _follow_price(conn, inst, position, day):
    """Ein Titel mit Kurs von Hand folgt dem Kurs des Auszugs – ausser er hat schon einen neueren."""
    if inst["provider"] != "manual" or position["price"] is None or inst["currency"] != position["price_currency"]:
        return
    conn.execute("INSERT OR REPLACE INTO price_history VALUES (?,?,?)", (inst["id"], day, position["price"]))
    if (inst["price_time"] or "")[:10] <= day:
        previous = inst["price"] if (inst["price_time"] or "")[:10] < day else inst["prev_close"]
        conn.execute("UPDATE instruments SET price=?, prev_close=?, price_time=?, updated_at=?, last_error='' WHERE id=?",
                     (position["price"], previous, "{} 12:00:00".format(day), quotes.now(), inst["id"]))


def book(pf, statement_id, picked, note):
    """Bucht die angekreuzten Vorschläge eines Auszugs. Gibt die Zahl der Einträge zurück. Wirft Invalid.

    Erst entstehen – ausserhalb jeder Transaktion, weil dazu die Kursquelle gefragt wird – die Titel, die es noch
    nicht gibt. Dann wird in einer Transaktion neu abgeglichen und gebucht: alles oder nichts.
    """
    picked = set(picked)
    with db.get() as conn:
        statement = get(conn, pf, statement_id)
        if not statement or statement["state"] != "new":
            raise Invalid("dep.stmt_err_closed")
        rows, _, _ = plan(conn, pf, statement)
    day = statement["day"]
    for row in rows:
        if row["instrument"] is None and row["bookable"] and row["key"] in picked:
            _ensure_instrument(row["position"], day)
    booked = 0
    with db.get() as conn:
        pf = db.one(conn, "SELECT * FROM portfolios WHERE id=? AND tenant_id=tenant()", (pf["id"],))
        rows, missing, _ = plan(conn, pf, statement)
        for row in rows:
            inst, position = row["instrument"], row["position"]
            if inst:
                if position["isin"] and not inst["isin"]:      # über die Kursquelle gefunden: die ISIN fürs nächste Mal merken
                    conn.execute("UPDATE instruments SET isin=? WHERE id=? AND isin=''", (position["isin"], inst["id"]))
                _follow_price(conn, inst, position, day)
            if row["key"] not in picked or row["action"] == "ok" or not row["bookable"] or not inst:
                continue
            price, rate = _numbers(conn, pf, inst, position, day)
            depots.book_entry(conn, pf, inst, {"kind": row["action"], "day": day, "quantity": repr(row["diff"]),
                                               "price": repr(price), "fx": repr(rate), "fee": "0", "note": note})
            booked += 1
        for row in missing:
            if row["key"] not in picked or not row["bookable"]:
                continue
            inst = row["instrument"]
            rate = 1.0 if inst["currency"] == pf["currency"] else fx.factor(conn, inst["currency"], pf["currency"], day)
            if not rate:
                raise Invalid("dep.stmt_err_fx", name=inst["name"], currency=inst["currency"])
            depots.book_entry(conn, pf, inst, {"kind": "sell", "day": day, "quantity": repr(row["have"]),
                                               "price": repr(row["price"]), "fx": repr(rate), "fee": "0", "note": note})
            booked += 1
        if not pf["account_no"] and statement["account"]:
            conn.execute("UPDATE portfolios SET account_no=? WHERE id=? AND tenant_id=tenant()",
                         (depots.account_key(statement["account"]), pf["id"]))
        conn.execute("UPDATE depot_statements SET state='booked', closed_at=datetime('now') WHERE id=?", (statement_id,))
    fx.wake()
    return booked


def drop(conn, pf, statement_id):
    done = conn.execute("UPDATE depot_statements SET state='dropped', closed_at=datetime('now') WHERE id=? AND portfolio_id=? "
                        "AND state='new'", (statement_id, pf["id"])).rowcount
    if not done:
        raise Invalid("dep.stmt_err_closed")
