"""Depots: echte Depots und Musterdepots – Einträge, Bestand, Aufträge, Bewertung, Verlauf.

Übernommen aus dem Programm «Musterdepot» und um echte Depots ergänzt:

- Ein **echtes Depot** bildet ab, was bei der Bank liegt. Käufe, Verkäufe und Dividenden trägt man mit Datum und
  den Zahlen der Abrechnung ein. Es führt kein Bargeld; das Geld dazu liegt auf einem Konto im Haushaltsbuch.
- Ein **Musterdepot** ist ein Spiel mit Spielgeld: Aufträge (bestens, Limit, Stop) werden zum laufenden Kurs
  ausgeführt, Gebühren nach der Regel des Depots gerechnet.

Der Bestand ist nie die Quelle der Wahrheit: Er folgt aus den Einträgen (``trades``) und wird nach jeder Änderung
der Reihe nach neu gerechnet (``recompute``). Darum lassen sich Einträge von Hand auch wieder löschen.

Geld steht in der kleinsten Einheit der Depotwährung, Stückzahlen und Kurse sind Kommazahlen.
Wie bei den Konten gilt: Jede Abfrage über Depots trägt die Bedingung ``VISIBLE`` (Alias ``p``).
"""
import logging
import math
import sqlite3
import threading
import urllib.parse
from datetime import date, datetime, timedelta, timezone

from . import config, db, fx, ledger, money, quotes

log = logging.getLogger("fuenfliber.depots")

KINDS = ["real", "paper"]
SIDES = ["buy", "sell"]
ORDER_TYPES = ["market", "limit", "stop"]
ENTRY_KINDS = ["buy", "sell", "dividend"]
EPS = 1e-9
RANGES = {"1m": 31, "3m": 92, "6m": 183, "1y": 366, "3y": 1096, "5y": 1827, "max": 100000}
Invalid = ledger.Invalid

# Platzhalter: die Nummer des Benutzers
VISIBLE = ("(p.tenant_id=tenant() AND (p.private=0 OR EXISTS (SELECT 1 FROM portfolio_users pu WHERE pu.portfolio_id=p.id "
           "AND pu.user_id=?)))")


def half_up(value):
    """Kaufmännisch runden (0.5 weg von null) – ``round`` rundet 592.5 auf 592."""
    return int(math.floor(abs(value) + 0.5)) * (1 if value >= 0 else -1)


def to_minor(value, currency):
    return half_up(value * 10 ** money.exponent(currency))


def major(amount, currency):
    return amount / 10 ** money.exponent(currency)


def qty_text(value):
    """Stückzahl ohne überflüssige Nullen: 12, 0.5, 1’234.25"""
    if value is None:
        return "–"
    return "{:,.8f}".format(value).rstrip("0").rstrip(".").replace(",", money.THIN) or "0"


def price_text(value, currency=None):
    """Kurs: grosse Werte mit zwei, kleine (Krypto) mit mehr Nachkommastellen."""
    if value is None:
        return "–"
    size = abs(value)
    # sehr kleine Kurse (0.00001234) mit vier gültigen Stellen
    decimals = 2 if size >= 1 or size == 0 else 4 if size >= 0.01 else min(12, 3 - int(math.floor(math.log10(size))))
    text = "{:,.{}f}".format(value, decimals).replace(",", money.THIN)
    return "{} {}".format(currency, text) if currency else text


def pct_text(value):
    if value is None:
        return "–"
    return ("+" if value > 0.004 else "") + "{:.2f} %".format(value)


# --------------------------------------------------------------------------- #
# Depots
# --------------------------------------------------------------------------- #

def portfolios(conn, user_id):
    """Die Depots, die der Benutzer sieht: echte zuerst, dann die Musterdepots."""
    return db.all_(conn, "SELECT p.* FROM portfolios p WHERE " + VISIBLE +
                   " ORDER BY p.kind='paper', p.name COLLATE NOCASE, p.id", (user_id,))


def portfolio(conn, portfolio_id, user_id):
    return db.one(conn, "SELECT p.* FROM portfolios p WHERE p.id=? AND " + VISIBLE, (portfolio_id, user_id))


def owner_candidates(conn):
    """Wer ein privates Depot sehen kann: aktive Benutzer mit Recht am Modul Depots dieses Mandanten."""
    return db.all_(conn,
                   "SELECT u.id, u.username, u.display_name FROM users u WHERE u.active=1 AND (u.role='admin' OR EXISTS "
                   "(SELECT 1 FROM tenant_users m WHERE m.user_id=u.id AND m.tenant_id=tenant() AND m.role='admin') OR EXISTS "
                   "(SELECT 1 FROM user_rights r WHERE r.user_id=u.id AND r.tenant_id=tenant() AND r.module='depot')) "
                   "ORDER BY COALESCE(NULLIF(u.display_name, ''), u.username) COLLATE NOCASE")


def owners(conn, portfolio_id):
    return db.all_(conn,
                   "SELECT u.id, u.username, u.display_name FROM portfolio_users pu JOIN users u ON u.id=pu.user_id "
                   "WHERE pu.portfolio_id=? ORDER BY COALESCE(NULLIF(u.display_name, ''), u.username) COLLATE NOCASE",
                   (portfolio_id,))


def sole_owner_count(conn, user_id):
    """Zahl der privaten Depots, die nur dieser Benutzer sieht – in allen Mandanten. Mit seinem Konto wären sie für
    alle verloren."""
    return conn.execute(
        "SELECT COUNT(*) FROM portfolios p WHERE p.private=1 "
        "AND EXISTS (SELECT 1 FROM portfolio_users pu WHERE pu.portfolio_id=p.id AND pu.user_id=?) "
        "AND NOT EXISTS (SELECT 1 FROM portfolio_users pu WHERE pu.portfolio_id=p.id AND pu.user_id<>?)",
        (user_id, user_id)).fetchone()[0]


def account_key(text):
    """Depotnummer zum Vergleichen: nur Buchstaben und Ziffern, gross geschrieben."""
    return "".join(ch for ch in str(text or "").upper() if ch.isalnum())[:40]


def _amount(form, field, currency):
    text = (form.get(field) or "").strip()
    if not text:
        return 0
    try:
        value = money.parse(text, currency)
    except ValueError:
        raise Invalid("hh.amount_invalid", value=text)
    if value < 0:
        raise Invalid("dep.err_negative")
    return value


def save_portfolio(conn, form, user_id, portfolio_id=None, owner_ids=(), cash_accounts=None):
    """Legt ein Depot an oder ändert es. Art und Währung stehen nach dem Anlegen fest.

    ``cash_accounts``: die Nummern der Konten, die der Benutzer als Verrechnungskonto wählen darf. Ohne die Angabe
    (oder ohne das Feld im Formular) bleibt das Verrechnungskonto, wie es ist – auch eines, das er nicht sieht.
    """
    name = (form.get("name") or "").strip()[:80]
    if not name:
        raise Invalid("hh.name_required")
    existing = portfolio(conn, portfolio_id, user_id) if portfolio_id else None
    kind = existing["kind"] if existing else form.get("kind") if form.get("kind") in KINDS else "real"
    currency = existing["currency"] if existing else form.get("currency")
    if currency not in money.CURRENCIES:
        raise Invalid("hh.currency_invalid")
    private = 1 if form.get("sharing") == "private" else 0
    fee_fixed, fee_min = _amount(form, "fee_fixed", currency), _amount(form, "fee_min", currency)
    fee_pct = quotes.number(form.get("fee_pct")) or 0.0
    if not 0 <= fee_pct <= 100:
        raise Invalid("dep.err_negative")
    if kind == "real":
        fee_fixed, fee_pct, fee_min = 0, 0.0, 0      # die Gebühr steht auf jeder Abrechnung
    values = (name, (form.get("institution") or "").strip()[:80], (form.get("note") or "").strip()[:500], private,
              fee_fixed, fee_pct, fee_min, account_key(form.get("account_no")) if kind == "real" else "")
    if existing:
        conn.execute("UPDATE portfolios SET name=?, institution=?, note=?, private=?, fee_fixed=?, fee_pct=?, fee_min=?, "
                     "account_no=? WHERE id=? AND tenant_id=tenant()", values + (portfolio_id,))
    else:
        start = _amount(form, "start_cash", currency) if kind == "paper" else 0
        portfolio_id = conn.execute(
            "INSERT INTO portfolios (tenant_id, name, institution, note, private, fee_fixed, fee_pct, fee_min, account_no, kind, "
            "currency) VALUES (tenant(),?,?,?,?,?,?,?,?,?,?)", values + (kind, currency)).lastrowid
        if start:
            conn.execute("INSERT INTO trades (portfolio_id, kind, traded_on, amount) VALUES (?,'deposit',?,?)",
                         (portfolio_id, date.today().isoformat(), start))
            recompute(conn, db.one(conn, "SELECT * FROM portfolios WHERE id=? AND tenant_id=tenant()", (portfolio_id,)))
    if kind != "real":
        conn.execute("UPDATE portfolios SET account_id=NULL WHERE id=? AND tenant_id=tenant()", (portfolio_id,))
    elif cash_accounts is not None and form.get("cash_account") is not None:
        wanted = ledger._int(form.get("cash_account"))
        if wanted and wanted not in cash_accounts:
            raise Invalid("hh.account_required")
        current = existing["account_id"] if existing else None
        if wanted or not current or current in cash_accounts:      # ein unsichtbares Konto löst niemand aus Versehen
            conn.execute("UPDATE portfolios SET account_id=? WHERE id=? AND tenant_id=tenant()", (wanted or None, portfolio_id))
    allowed = {c["id"] for c in owner_candidates(conn)} | {o["id"] for o in owners(conn, portfolio_id)}
    conn.execute("DELETE FROM portfolio_users WHERE portfolio_id=?", (portfolio_id,))
    if private:      # wer das Depot ändert, gehört immer dazu
        for uid in ({u for u in owner_ids if u in allowed} | {user_id}):
            conn.execute("INSERT INTO portfolio_users (portfolio_id, user_id) VALUES (?,?)", (portfolio_id, uid))
    return portfolio_id


def delete_portfolio(conn, portfolio_id):
    conn.execute("DELETE FROM holdings WHERE portfolio_id=?", (portfolio_id,))
    conn.execute("DELETE FROM portfolios WHERE id=? AND tenant_id=tenant()", (portfolio_id,))


# --------------------------------------------------------------------------- #
# Einträge und Bestand
# --------------------------------------------------------------------------- #

def fee_for(pf, gross):
    """Gebühr nach der Regel des Depots: fester Betrag plus Prozent vom Kurswert, mindestens die Mindestgebühr."""
    if not (pf["fee_fixed"] or pf["fee_pct"] or pf["fee_min"]):
        return 0
    return max(pf["fee_min"], pf["fee_fixed"] + half_up(gross * pf["fee_pct"] / 100))


def recompute(conn, pf):
    """Rechnet Bestand, Einstand, Gewinn der Verkäufe und Bargeld neu – aus den Einträgen, der Reihe nach.

    Der Einstand eines Titels ist der Durchschnitt seiner Käufe; ein Verkauf nimmt den Anteil mit.
    Wirft Invalid, wenn die Einträge nicht aufgehen (mehr verkauft als vorhanden, Bargeld im Minus).
    """
    hold, cash = {}, 0
    for t in conn.execute("SELECT * FROM trades WHERE portfolio_id=? ORDER BY traded_on, id", (pf["id"],)).fetchall():
        cash += t["amount"]
        if t["kind"] == "buy":
            quantity, cost = hold.get(t["instrument_id"], (0.0, 0))
            hold[t["instrument_id"]] = (quantity + t["quantity"], cost - t["amount"])
        elif t["kind"] == "sell":
            quantity, cost = hold.get(t["instrument_id"], (0.0, 0))
            if t["quantity"] > quantity + EPS:
                raise Invalid("dep.err_qty_day", day=".".join(reversed(t["traded_on"].split("-"))), have=qty_text(quantity))
            part = half_up(cost * min(t["quantity"] / quantity, 1.0))
            if t["realized"] != t["amount"] - part:
                conn.execute("UPDATE trades SET realized=? WHERE id=?", (t["amount"] - part, t["id"]))
            if quantity - t["quantity"] > EPS:
                hold[t["instrument_id"]] = (quantity - t["quantity"], cost - part)
            else:
                del hold[t["instrument_id"]]
    if pf["kind"] != "paper":
        cash = 0
    elif cash < 0:
        raise Invalid("dep.err_cash")
    conn.execute("DELETE FROM holdings WHERE portfolio_id=?", (pf["id"],))
    conn.executemany("INSERT INTO holdings (portfolio_id, instrument_id, quantity, cost) VALUES (?,?,?,?)",
                     [(pf["id"], iid, round(q, 8), c) for iid, (q, c) in hold.items()])
    conn.execute("UPDATE portfolios SET cash=? WHERE id=? AND tenant_id=tenant()", (cash, pf["id"]))


def holding(conn, portfolio_id, instrument_id):
    return db.one(conn, "SELECT * FROM holdings WHERE portfolio_id=? AND instrument_id=?", (portfolio_id, instrument_id))


def free_quantity(conn, portfolio_id, instrument_id):
    """Stück im Depot, die nicht schon in einem offenen Verkaufsauftrag stecken."""
    hold = holding(conn, portfolio_id, instrument_id)
    pending = conn.execute("SELECT COALESCE(SUM(quantity),0) FROM orders WHERE portfolio_id=? AND instrument_id=? "
                           "AND side='sell' AND status='open'", (portfolio_id, instrument_id)).fetchone()[0]
    return max((hold["quantity"] if hold else 0) - pending, 0)


def cash_booking(conn, pf, kind, amount, note=""):
    """Ein- oder Auszahlung von Spielgeld im Musterdepot."""
    if pf["kind"] != "paper":
        raise Invalid("dep.err_paper_only")
    if kind not in ("deposit", "withdraw") or amount <= 0:
        raise Invalid("dep.err_amount")
    conn.execute("INSERT INTO trades (portfolio_id, kind, traded_on, amount, note) VALUES (?,?,?,?,?)",
                 (pf["id"], kind, date.today().isoformat(), amount if kind == "deposit" else -amount, note[:200]))
    recompute(conn, pf)


def book_entry(conn, pf, inst, form):
    """Trägt einen Kauf, einen Verkauf oder eine Dividende mit Datum ein – mit den Zahlen der Abrechnung.

    Es wird kein Auftrag ausgeführt und kein laufender Kurs gebraucht. Im Musterdepot kommt das Geld für einen Kauf
    wahlweise als Einzahlung dazu (``funding=deposit``, das Bargeld bleibt gleich) oder vom Bargeld.
    """
    kind = form.get("kind") if form.get("kind") in ENTRY_KINDS else "buy"
    day = ledger.valid_day(form.get("day"))
    if day > date.today().isoformat():
        raise Invalid("dep.err_future")
    if day < "1970-01-01":
        raise Invalid("hh.date_invalid")
    ccy, note = pf["currency"], (form.get("note") or "").strip()[:200]
    fee, tax = _amount(form, "fee", ccy), _amount(form, "tax", ccy)
    if kind == "dividend":
        gross = _amount(form, "gross", ccy)
        if gross <= 0:
            raise Invalid("dep.err_amount")
        if tax > gross:
            raise Invalid("dep.err_tax")
        if not conn.execute("SELECT 1 FROM trades WHERE portfolio_id=? AND instrument_id=? LIMIT 1",
                            (pf["id"], inst["id"])).fetchone():
            raise Invalid("dep.err_never_held")
        conn.execute("INSERT INTO trades (portfolio_id, instrument_id, kind, traded_on, tax, amount, note) "
                     "VALUES (?,?,'dividend',?,?,?,?)", (pf["id"], inst["id"], day, tax, gross - tax, note))
        recompute(conn, pf)
        return
    quantity, price = quotes.number(form.get("quantity")), quotes.number(form.get("price"))
    if not quantity or quantity <= 0:
        raise Invalid("dep.err_quantity")
    if not price or price <= 0:
        raise Invalid("dep.err_price")
    rate = 1.0 if inst["currency"] == ccy else quotes.number(form.get("fx"))
    if not rate or rate <= 0:
        raise Invalid("dep.err_fx")
    quantity = round(quantity, 8)
    gross = to_minor(quantity * price * rate, ccy)
    if (form.get("fee") or "").strip() == "" and pf["kind"] == "paper":
        fee = fee_for(pf, gross)        # leer heisst im Musterdepot: nach der Regel des Depots
    if kind == "buy":
        amount = -(gross + fee)
        if pf["kind"] == "paper" and form.get("funding") != "cash":
            conn.execute("INSERT INTO trades (portfolio_id, kind, traded_on, amount, note) VALUES (?,'deposit',?,?,?)",
                         (pf["id"], day, gross + fee, inst["name"][:200]))
    else:
        amount = gross - fee - tax
    conn.execute("INSERT INTO trades (portfolio_id, instrument_id, kind, traded_on, quantity, price, fx, fee, tax, amount, "
                 "note) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                 (pf["id"], inst["id"], kind, day, quantity, price, rate, fee, tax if kind == "sell" else 0, amount, note))
    conn.execute("INSERT OR IGNORE INTO price_history (instrument_id, day, close) VALUES (?,?,?)", (inst["id"], day, price))
    recompute(conn, pf)


def delete_trade(conn, pf, trade_id):
    """Löscht einen Eintrag von Hand. Ausgeführte Aufträge bleiben – sie gehören zum Spiel des Musterdepots."""
    row = db.one(conn, "SELECT * FROM trades WHERE id=? AND portfolio_id=?", (trade_id, pf["id"]))
    if not row:
        return None
    if row["order_id"]:
        raise Invalid("dep.err_order_trade")
    conn.execute("DELETE FROM trades WHERE id=?", (trade_id,))
    recompute(conn, pf)
    return row


def trades(conn, portfolio_id, limit=None):
    return db.all_(conn, "SELECT t.*, i.name, i.ticker, i.currency AS inst_currency FROM trades t "
                         "LEFT JOIN instruments i ON i.id=t.instrument_id WHERE t.portfolio_id=? "
                         "ORDER BY t.traded_on DESC, t.id DESC" + (" LIMIT {}".format(int(limit)) if limit else ""),
                   (portfolio_id,))


# --------------------------------------------------------------------------- #
# Aufträge im Musterdepot
# --------------------------------------------------------------------------- #

def triggered(order, price):
    """Ist die Bedingung des Auftrags beim Kurs erfüllt?"""
    kind, side = order["order_type"], order["side"]
    if kind == "market":
        return True
    if kind == "limit":
        return price <= order["limit_price"] if side == "buy" else price >= order["limit_price"]
    if kind == "stop":
        return price >= order["stop_price"] if side == "buy" else price <= order["stop_price"]
    return False


# Was beim Auftrag stehen bleibt, wenn er (noch) nicht auszuführen war – Texte ohne Platzhalter
_STORED = {"dep.err_cash_need": "dep.o_cash", "dep.err_qty": "dep.o_qty", "dep.err_no_quote": "dep.o_quote",
           "dep.err_no_fx": "dep.o_fx"}


def _execute(conn, order, inst, rate):
    """Führt einen Auftrag zum laufenden Kurs aus. Wirft Invalid, wenn das nicht geht."""
    pf = db.one(conn, "SELECT * FROM portfolios WHERE id=? AND tenant_id=tenant()", (order["portfolio_id"],))
    quantity, price, ccy = order["quantity"], inst["price"], pf["currency"]
    if price is None or price <= 0:
        raise Invalid("dep.err_no_quote", name=inst["name"])
    if rate is None:
        raise Invalid("dep.err_no_fx", currency=inst["currency"])
    gross = to_minor(quantity * price * rate, ccy)
    fee = fee_for(pf, gross)
    if order["side"] == "buy":
        amount = -(gross + fee)
        if gross + fee > pf["cash"]:
            raise Invalid("dep.err_cash_need", need=money.fmt(gross + fee, ccy), have=money.fmt(pf["cash"], ccy))
    else:
        hold = holding(conn, pf["id"], inst["id"])
        if not hold or hold["quantity"] + EPS < quantity:
            raise Invalid("dep.err_qty", have=qty_text(hold["quantity"] if hold else 0))
        amount = gross - fee
    conn.execute("INSERT INTO trades (portfolio_id, instrument_id, order_id, kind, traded_on, quantity, price, fx, fee, "
                 "amount) VALUES (?,?,?,?,?,?,?,?,?,?)",
                 (pf["id"], inst["id"], order["id"], order["side"], date.today().isoformat(), quantity, price, rate, fee, amount))
    recompute(conn, pf)
    conn.execute("UPDATE orders SET status='filled', closed_at=?, message='' WHERE id=?", (quotes.now(), order["id"]))


def _prepare(instrument_id, currency):
    """Kurs auffrischen (Netz, ausserhalb der Transaktion) und den Wechselkurs von heute dazu."""
    inst = quotes.refresh_one(instrument_id)
    with db.get() as conn:
        return inst, fx.factor(conn, inst["currency"], currency)


def _order(order_id):
    with db.get() as conn:
        return db.one(conn, "SELECT * FROM orders WHERE id=?", (order_id,))


def _try_fill(order_id, inst, rate, reject_on_error=True):
    error = None
    with db.get() as conn:
        order = db.one(conn, "SELECT * FROM orders WHERE id=?", (order_id,))
        if order["status"] != "open":
            return order
        if inst["price"] is not None and not triggered(order, inst["price"]):
            return order
        conn.execute("SAVEPOINT fill")
        try:
            _execute(conn, order, inst, rate)
        except Invalid as exc:
            conn.execute("ROLLBACK TO fill")
            error = exc
            stored = _STORED.get(exc.key, "dep.o_failed")
            if reject_on_error:
                conn.execute("UPDATE orders SET status='rejected', message=?, closed_at=? WHERE id=?",
                             (stored, quotes.now(), order_id))
            else:
                conn.execute("UPDATE orders SET message=? WHERE id=?", (stored, order_id))
        conn.execute("RELEASE fill")
    if error and reject_on_error:
        raise error
    return _order(order_id)


def place_order(pf, instrument_id, side, order_type, quantity, limit_price=None, stop_price=None, valid_until=None):
    """Legt einen Auftrag an und führt ihn aus, wenn der Kurs passt. Gibt den Auftrag zurück."""
    if pf["kind"] != "paper":
        raise Invalid("dep.err_paper_only")
    if side not in SIDES or order_type not in ORDER_TYPES:
        raise Invalid("error.400")
    if not quantity or quantity <= 0:
        raise Invalid("dep.err_quantity")
    quantity = round(quantity, 8)
    if order_type == "limit" and not (limit_price and limit_price > 0):
        raise Invalid("dep.err_limit")
    if order_type == "stop" and not (stop_price and stop_price > 0):
        raise Invalid("dep.err_stop")
    valid_until = ledger.valid_day(valid_until, required=False)
    if valid_until and valid_until < date.today().isoformat():
        raise Invalid("dep.err_valid_until")
    with db.get() as conn:
        if side == "sell":
            free = free_quantity(conn, pf["id"], instrument_id)
            if quantity > free + EPS:
                raise Invalid("dep.err_qty", have=qty_text(free))
        order_id = conn.execute(
            "INSERT INTO orders (portfolio_id, instrument_id, side, order_type, quantity, limit_price, stop_price, "
            "valid_until, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (pf["id"], instrument_id, side, order_type, quantity, limit_price if order_type == "limit" else None,
             stop_price if order_type == "stop" else None, valid_until, quotes.now())).lastrowid
    inst, rate = _prepare(instrument_id, pf["currency"])
    return _try_fill(order_id, inst, rate, reject_on_error=(order_type == "market"))


def cancel_order(conn, portfolio_id, order_id):
    done = conn.execute("UPDATE orders SET status='cancelled', closed_at=?, message='' WHERE id=? AND portfolio_id=? "
                        "AND status='open'", (quotes.now(), order_id, portfolio_id)).rowcount
    if not done:
        raise Invalid("dep.err_order_closed")


def process_open_orders():
    """Prüft alle offenen Limit- und Stop-Aufträge – in allen Mandanten, jeden in seinem. Gibt zurück, wie viele
    ausgeführt wurden."""
    today = date.today().isoformat()
    with db.get() as conn:
        conn.execute("UPDATE orders SET status='expired', closed_at=?, message='' WHERE status='open' "
                     "AND valid_until IS NOT NULL AND valid_until < ?", (quotes.now(), today))
        todo = db.all_(conn, "SELECT o.id, o.instrument_id, p.currency, p.tenant_id FROM orders o JOIN portfolios p "
                             "ON p.id=o.portfolio_id WHERE o.status='open' ORDER BY o.id")
    filled = 0
    for order in todo:
        with db.use_tenant(order["tenant_id"]):
            inst, rate = _prepare(order["instrument_id"], order["currency"])
            if _try_fill(order["id"], inst, rate, reject_on_error=False)["status"] == "filled":
                filled += 1
    return filled


def orders(conn, portfolio_id, recent_only=False):
    where = " AND (o.status='open' OR o.closed_at > datetime('now','-3 days'))" if recent_only else ""
    return db.all_(conn, "SELECT o.*, i.name, i.ticker, i.currency, i.price FROM orders o JOIN instruments i "
                         "ON i.id=o.instrument_id WHERE o.portfolio_id=?" + where +
                   " ORDER BY o.status='open' DESC, o.id DESC" + (" LIMIT 30" if recent_only else ""), (portfolio_id,))


# --------------------------------------------------------------------------- #
# Bewertung
# --------------------------------------------------------------------------- #

def valuation(conn, pf):
    """Bewertet ein Depot zum letzten bekannten Kurs: Positionen, Wert, Gewinne. Ohne Netzzugriff.

    Musterdepot: Wert = Titel + Bargeld, eingesetzt = Einzahlungen minus Auszahlungen.
    Echtes Depot: Wert = Titel, eingesetzt = Käufe minus Verkaufserlöse und Dividenden.
    In beiden gilt: Gewinn = Wert − eingesetzt = offener Kursgewinn + Gewinn der Verkäufe + Dividenden.
    """
    ccy = pf["currency"]
    rows = db.all_(conn, "SELECT h.quantity, h.cost, i.* FROM holdings h JOIN instruments i ON i.id=h.instrument_id "
                         "WHERE h.portfolio_id=? ORDER BY i.name COLLATE NOCASE", (pf["id"],))
    positions, total, day_change, complete = [], 0, 0, True
    for row in rows:
        rate = fx.factor(conn, row["currency"], ccy)
        value = to_minor(row["quantity"] * row["price"] * rate, ccy) if rate and row["price"] is not None else None
        pos = dict(row, fx=rate, value=value, avg_price=major(row["cost"], ccy) / row["quantity"] if row["quantity"] else 0,
                   gain=None, gain_pct=None, day_change=None, day_pct=None)
        if value is None:
            complete = False
        else:
            total += value
            pos["gain"] = value - row["cost"]
            pos["gain_pct"] = pos["gain"] / row["cost"] * 100 if row["cost"] > 0 else None
            if row["prev_close"]:
                pos["day_change"] = to_minor(row["quantity"] * (row["price"] - row["prev_close"]) * rate, ccy)
                pos["day_pct"] = (row["price"] / row["prev_close"] - 1) * 100
                day_change += pos["day_change"]
        positions.append(pos)
    sums = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN kind IN ('deposit','withdraw') THEN amount END),0), COALESCE(SUM(realized),0), "
        "COALESCE(SUM(CASE WHEN kind='dividend' THEN amount END),0), COALESCE(SUM(fee),0), "
        "COALESCE(SUM(CASE WHEN kind IN ('buy','sell','dividend') THEN amount END),0), COUNT(*) "
        "FROM trades WHERE portfolio_id=?", (pf["id"],)).fetchone()
    paper = pf["kind"] == "paper"
    cash = pf["cash"] if paper else 0
    value, invested = total + cash, sums[0] if paper else -sums[4]
    cost = sum(p["cost"] for p in positions)
    for pos in positions:
        pos["weight"] = pos["value"] / value * 100 if pos["value"] and value > 0 else None
    before = value - day_change
    return {
        "positions": positions, "securities": total, "cash": cash, "value": value, "invested": invested, "cost": cost,
        "gain": value - invested, "gain_pct": (value - invested) / invested * 100 if paper and invested > 0 else None,
        "unrealized": total - cost, "unrealized_pct": (total - cost) / cost * 100 if cost > 0 and complete else None,
        "realized": sums[1], "dividends": sums[2], "fees": sums[3], "entries": sums[5],
        "day_change": day_change if complete else None,
        "day_pct": day_change / before * 100 if complete and before > 0 and positions else None,
        "complete": complete,
    }


def allocation(v, cash_label="cash"):
    """Aufteilung nach Art der Titel (und Bargeld): [(Art, Betrag, Prozent)], das Grösste zuerst."""
    parts = {}
    for pos in v["positions"]:
        if pos["value"]:
            parts[pos["kind"]] = parts.get(pos["kind"], 0) + pos["value"]
    if v["cash"] > 0:
        parts[cash_label] = v["cash"]
    total = sum(parts.values()) or 1
    return sorted(((kind, amount, amount / total * 100) for kind, amount in parts.items()), key=lambda part: -part[1])


def history(conn, pf, days=100000, step=None):
    """Wert und eingesetztes Geld des Depots Tag für Tag, gerechnet aus Einträgen, Kursverlauf und Wechselkursen.

    Gibt ([[Tag, Wert]], [[Tag, eingesetzt]]) in ganzen Einheiten der Depotwährung zurück. Fehlt für einen Tag der
    Kurs eines Titels, gilt sein letzter bekannter – notfalls der Kurs des Kaufs; fehlt ein Wechselkurs, der des
    letzten Eintrags.
    """
    rows = conn.execute("SELECT * FROM trades WHERE portfolio_id=? ORDER BY traded_on, id", (pf["id"],)).fetchall()
    if not rows:
        return [], []
    ccy, paper = pf["currency"], pf["kind"] == "paper"
    first, today = date.fromisoformat(rows[0]["traded_on"]), date.today()
    ids = sorted({t["instrument_id"] for t in rows if t["instrument_id"]})
    marks = ",".join("?" * len(ids))
    currency_of = {r["id"]: r["currency"] for r in conn.execute(
        "SELECT id, currency FROM instruments WHERE id IN ({})".format(marks), ids)} if ids else {}
    prices = {iid: {} for iid in ids}
    if ids:
        for r in conn.execute("SELECT instrument_id, day, close FROM price_history WHERE instrument_id IN ({}) AND day>=? "
                              "ORDER BY day".format(marks), ids + [(first - timedelta(days=14)).isoformat()]):
            prices[r["instrument_id"]][r["day"]] = r["close"]
    rates = {}
    for currency in set(currency_of.values()) | {ccy}:
        rates[currency] = {} if currency == "EUR" else {r["day"]: r["rate"] for r in conn.execute(
            "SELECT day, rate FROM fx_rates WHERE currency=? AND day>=? ORDER BY day",
            (currency, (first - timedelta(days=14)).isoformat()))}
    since = max(first, today - timedelta(days=days))
    total_days = (today - first).days + 1
    step = step or max(1, ((today - since).days + 1) // 800)      # lange Zeiträume nicht Tag für Tag zeichnen
    hold, cash, invested, index = {}, 0, 0, 0
    start = first.isoformat()
    last_fx, last_rate = {}, {c: (1.0 if c == "EUR" else None) for c in rates}
    for currency, table in rates.items():      # der letzte Kurs vor dem ersten Eintrag
        for day in table:
            if day < start:
                last_rate[currency] = table[day]
    last_price = {iid: [close for day, close in prices[iid].items() if day < start][-1]
                  for iid in ids if any(day < start for day in prices[iid])}
    values, basis = [], []
    for offset in range(total_days):
        current = first + timedelta(days=offset)
        day = current.isoformat()
        while index < len(rows) and rows[index]["traded_on"] <= day:
            t = rows[index]
            index += 1
            cash += t["amount"]
            if t["kind"] in ("deposit", "withdraw"):
                invested += t["amount"] if paper else 0
            else:
                invested -= 0 if paper else t["amount"]
            if t["kind"] == "buy":
                hold[t["instrument_id"]] = hold.get(t["instrument_id"], 0.0) + t["quantity"]
            elif t["kind"] == "sell":
                hold[t["instrument_id"]] = hold.get(t["instrument_id"], 0.0) - t["quantity"]
            if t["price"]:
                last_price.setdefault(t["instrument_id"], t["price"])
                last_fx[t["instrument_id"]] = t["fx"] or 1.0
        for iid in ids:
            if day in prices[iid]:
                last_price[iid] = prices[iid][day]
        for currency, table in rates.items():
            if day in table:
                last_rate[currency] = table[day]
        if current < since or ((today - current).days % step and current != today):
            continue
        value = cash if paper else 0
        for iid, quantity in hold.items():
            if quantity <= EPS:
                continue
            src, dst = last_rate.get(currency_of.get(iid)), last_rate.get(ccy)
            rate = 1.0 if currency_of.get(iid) == ccy else dst / src if src and dst else last_fx.get(iid, 1.0)
            value += to_minor(quantity * last_price.get(iid, 0.0) * rate, ccy)
        values.append([day, major(value, ccy)])
        basis.append([day, major(invested, ccy)])
    return values, basis


# --------------------------------------------------------------------------- #
# Titel
# --------------------------------------------------------------------------- #

_USED = ("EXISTS (SELECT 1 FROM trades t WHERE t.instrument_id=i.id) OR EXISTS (SELECT 1 FROM orders o WHERE "
         "o.instrument_id=i.id) OR EXISTS (SELECT 1 FROM watchlist w WHERE w.instrument_id=i.id)")


def known_instruments(conn, user_id, like=None):
    """Titel, die der Benutzer kennen darf: seine Beobachtungsliste, Titel aus sichtbaren Depots und solche,
    die noch niemand braucht. Was nur in fremden privaten Depots liegt, bleibt aus der Liste."""
    sql = ("SELECT i.*, (" + _USED + ") AS used FROM instruments i WHERE ("
           "EXISTS (SELECT 1 FROM watchlist w WHERE w.instrument_id=i.id AND w.user_id=?) "
           "OR EXISTS (SELECT 1 FROM trades t JOIN portfolios p ON p.id=t.portfolio_id WHERE t.instrument_id=i.id AND " + VISIBLE + ") "
           "OR EXISTS (SELECT 1 FROM orders o JOIN portfolios p ON p.id=o.portfolio_id WHERE o.instrument_id=i.id AND " + VISIBLE + ") "
           "OR NOT (" + _USED + "))")
    args = [user_id, user_id, user_id]
    if like:
        sql += " AND (i.name LIKE ? OR i.symbol LIKE ? OR i.ticker LIKE ?)"
        args += ["%" + like + "%"] * 3
    return db.all_(conn, sql + " ORDER BY i.name COLLATE NOCASE LIMIT 200", args)


def instrument_used(conn, instrument_id):
    return conn.execute("SELECT (" + _USED + ") FROM instruments i WHERE i.id=?", (instrument_id,)).fetchone()[0]


def watchlist(conn, user_id):
    return db.all_(conn, "SELECT i.* FROM watchlist w JOIN instruments i ON i.id=w.instrument_id WHERE w.user_id=? "
                         "ORDER BY i.name COLLATE NOCASE", (user_id,))


def toggle_watch(conn, user_id, instrument_id):
    if not conn.execute("DELETE FROM watchlist WHERE user_id=? AND instrument_id=?", (user_id, instrument_id)).rowcount:
        conn.execute("INSERT INTO watchlist (user_id, instrument_id) VALUES (?,?)", (user_id, instrument_id))
        return True
    return False


# --------------------------------------------------------------------------- #
# Übersicht
# --------------------------------------------------------------------------- #

def totals(conn, user_id):
    """Summen über die sichtbaren Depots in der Leitwährung, je Art: {kind: {count, value, gain, complete}}."""
    base = ledger.base_currency(conn)
    result = {}
    for pf in portfolios(conn, user_id):
        v = valuation(conn, pf)
        rate = fx.factor(conn, pf["currency"], base)
        part = result.setdefault(pf["kind"], {"count": 0, "value": 0, "gain": 0, "complete": True})
        part["count"] += 1
        if rate is None or not v["complete"]:
            part["complete"] = False
        if rate is not None:
            part["value"] += to_minor(major(v["value"], pf["currency"]) * rate, base)
            part["gain"] += to_minor(major(v["gain"], pf["currency"]) * rate, base)
    return result, base


def summary(conn, user, t):
    parts, base = totals(conn, user["id"])
    figures = []
    for kind in KINDS:
        if kind in parts:
            figures.append((t("dep.sum_value_" + kind), money.fmt(parts[kind]["value"], base)))
            figures.append((t("dep.sum_gain_" + kind), money.fmt(parts[kind]["gain"], base, plus=True)))
    return figures[:4]


# --------------------------------------------------------------------------- #
# Übernahme aus dem Programm «Musterdepot»
# --------------------------------------------------------------------------- #

_SOURCE_TABLES = {"users", "portfolios", "instruments", "price_history", "orders", "transactions", "watchlist"}


def _local_day(stamp):
    """Zeitpunkt aus der fremden Datenbank (UTC) -> Tag in der Zeitzone des Servers."""
    try:
        return datetime.strptime(str(stamp)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone().date().isoformat()
    except ValueError:
        return date.today().isoformat()


def import_musterdepot(conn, path, user_id):
    """Übernimmt die Depots einer Datenbank des Programms «Musterdepot» als Musterdepots.

    Titel, Kursverlauf, Buchungen, Aufträge und Beobachtungslisten kommen mit. Jedes Depot wird privat und gehört
    dem Benutzer mit demselben Benutzernamen; gibt es den hier nicht, dem, der übernimmt. Bestand und Bargeld
    werden aus den Buchungen neu gerechnet. Gibt (Zahl der Depots, Zahl der Einträge) zurück.
    """
    try:
        src = sqlite3.connect("file:{}?mode=ro".format(urllib.parse.quote(str(path))), uri=True)
    except sqlite3.Error:
        raise Invalid("dep.err_import")
    src.row_factory = sqlite3.Row
    try:
        src.execute("PRAGMA trusted_schema = OFF")      # die Datei kommt von aussen: keine Funktionen aus ihrem Schema
        if not _SOURCE_TABLES <= {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}:
            raise Invalid("dep.err_import")
        here = {r["username"].lower(): r["id"] for r in conn.execute("SELECT id, username FROM users")}
        owner_of = {r["id"]: here.get(str(r["username"]).lower(), user_id) for r in src.execute("SELECT id, username FROM users")}
        instrument_of = {}
        for i in src.execute("SELECT * FROM instruments"):
            if i["provider"] not in ("yahoo", "coingecko", "manual"):
                continue
            known = conn.execute("SELECT id FROM instruments WHERE provider=? AND symbol=?", (i["provider"], i["symbol"])).fetchone()
            instrument_of[i["id"]] = known[0] if known else conn.execute(
                "INSERT INTO instruments (provider, symbol, ticker, name, kind, currency, exchange, price, prev_close, price_time, "
                "updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (i["provider"], i["symbol"], i["ticker"], i["name"], i["kind"] if i["kind"] in quotes.KINDS else "other",
                 i["currency"], i["exchange"], i["price"], i["prev_close"], i["price_time"], i["updated_at"])).lastrowid
        conn.executemany("INSERT OR IGNORE INTO price_history (instrument_id, day, close) VALUES (?,?,?)",
                         [(instrument_of[r["instrument_id"]], r["day"], r["close"]) for r in src.execute("SELECT * FROM price_history")
                          if r["instrument_id"] in instrument_of])
        count, entries = 0, 0
        for p in src.execute("SELECT * FROM portfolios ORDER BY id").fetchall():
            ccy = p["currency"]
            if ccy not in money.CURRENCIES:
                raise Invalid("dep.err_import_depot", name=p["name"])
            owner = owner_of.get(p["user_id"], user_id)
            pid = conn.execute(
                "INSERT INTO portfolios (tenant_id, name, kind, currency, note, private, fee_fixed, fee_pct, fee_min, created_at) "
                "VALUES (tenant(),?,'paper',?,?,1,?,?,?,?)",
                (p["name"][:80], ccy, (p["description"] or "")[:500], to_minor(p["fee_fixed"] or 0, ccy), p["fee_pct"] or 0,
                 to_minor(p["fee_min"] or 0, ccy), p["created_at"])).lastrowid
            conn.execute("INSERT INTO portfolio_users (portfolio_id, user_id) VALUES (?,?)", (pid, owner))
            order_of = {}
            for o in src.execute("SELECT * FROM orders WHERE portfolio_id=? ORDER BY id", (p["id"],)):
                if o["instrument_id"] in instrument_of:
                    order_of[o["id"]] = conn.execute(
                        "INSERT INTO orders (portfolio_id, instrument_id, side, order_type, quantity, limit_price, stop_price, "
                        "valid_until, status, created_at, closed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (pid, instrument_of[o["instrument_id"]], o["side"], o["order_type"], o["quantity"], o["limit_price"],
                         o["stop_price"], o["valid_until"], o["status"], o["created_at"], o["closed_at"])).lastrowid
            for t in src.execute("SELECT * FROM transactions WHERE portfolio_id=? ORDER BY created_at, id", (p["id"],)):
                if t["instrument_id"] and t["instrument_id"] not in instrument_of:
                    raise Invalid("dep.err_import_depot", name=p["name"])
                conn.execute(
                    "INSERT INTO trades (portfolio_id, instrument_id, order_id, kind, traded_on, quantity, price, fx, fee, tax, "
                    "amount, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pid, instrument_of.get(t["instrument_id"]), order_of.get(t["order_id"]), t["kind"], _local_day(t["created_at"]),
                     t["quantity"] if t["kind"] in ("buy", "sell") else None, t["price"], t["fx"], to_minor(t["fee"] or 0, ccy),
                     to_minor(t["tax"] or 0, ccy), to_minor(t["amount"], ccy), (t["note"] or "")[:200], t["created_at"]))
                entries += 1
            try:
                recompute(conn, db.one(conn, "SELECT * FROM portfolios WHERE id=? AND tenant_id=tenant()", (pid,)))
            except Invalid:
                raise Invalid("dep.err_import_depot", name=p["name"])
            count += 1
        for w in src.execute("SELECT * FROM watchlist"):
            if w["instrument_id"] in instrument_of:
                conn.execute("INSERT OR IGNORE INTO watchlist (user_id, instrument_id) VALUES (?,?)",
                             (owner_of.get(w["user_id"], user_id), instrument_of[w["instrument_id"]]))
        return count, entries
    except (sqlite3.Error, TypeError, KeyError, IndexError) as exc:
        if isinstance(exc, sqlite3.IntegrityError):
            log.info("Übernahme aus Musterdepot abgewiesen: %s", exc)
        raise Invalid("dep.err_import")
    finally:
        src.close()


# --------------------------------------------------------------------------- #
# Hintergrunddienst: Kurse holen, offene Aufträge prüfen
# --------------------------------------------------------------------------- #

_stop = threading.Event()
_thread = None


def run_once():
    with db.get() as conn:
        active = db.all_(conn, "SELECT * FROM instruments WHERE id IN (SELECT instrument_id FROM holdings "
                               "UNION SELECT instrument_id FROM orders WHERE status='open' "
                               "UNION SELECT instrument_id FROM watchlist)")
        held = [r[0] for r in conn.execute("SELECT DISTINCT instrument_id FROM holdings")]
    errors = quotes.refresh(active, max_age=max(30, config.QUOTE_SECONDS - 30))
    if errors:
        log.info("Kursabfrage: %d Titel ohne neuen Kurs", len(errors))
    for instrument_id in held:      # der Verlauf für die Grafik, je Titel höchstens einmal am Tag
        quotes.load_history(instrument_id)
    filled = process_open_orders()
    if filled:
        log.info("%d Aufträge ausgeführt", filled)


def _loop():
    while not _stop.is_set():
        try:
            run_once()
        except Exception:      # der Dienst darf nie sterben
            log.exception("Fehler beim Nachführen der Kurse")
        _stop.wait(config.QUOTE_SECONDS)


def start():
    global _thread
    if config.OFFLINE or config.QUOTE_SECONDS <= 0 or _thread:
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="quotes", daemon=True)
    _thread.start()


def stop():
    global _thread
    _stop.set()
    _thread = None
