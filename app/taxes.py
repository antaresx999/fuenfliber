"""Steuern: je Steuerjahr die erwartete Steuer, die Zahlungen ans Steueramt und die Rückstellung.

Die erwartete Steuer ist – in dieser Reihenfolge – die definitive Veranlagung, die eigene Schätzung oder eine
Hochrechnung: die letzte definitive Steuer im Verhältnis des Einkommens. Das ist eine Faustregel, keine
Steuerberechnung nach Tarif.
"""
import re
from datetime import date

from . import db, fx, ledger, money

LEVELS = ["federal", "cantonal"]
KINDS = ["provisional", "final", "other"]


def tax_category(conn):
    return ledger._int(db.setting(conn, "tax_category"))


def ensure_year(conn, year):
    """Legt ein Steuerjahr an, falls es fehlt. Fälligkeit nach Schweizer Brauch: Kanton und Gemeinde Ende Oktober
    des Steuerjahrs, der Bund Ende März danach – beides lässt sich ändern."""
    conn.execute("INSERT OR IGNORE INTO tax_years (tenant_id, year, due_federal, due_cantonal) VALUES (tenant(),?,?,?)",
                 (year, "{}-03-31".format(year + 1), "{}-10-31".format(year)))


def _amount(form, field, currency):
    text = (form.get(field) or "").strip()
    if not text:
        return None
    try:
        return money.parse(text, currency)
    except ValueError:
        raise ledger.Invalid("hh.amount_invalid", value=text)


def save_year(conn, year, form):
    currency = ledger.base_currency(conn)
    ensure_year(conn, year)
    conn.execute(
        "UPDATE tax_years SET own_federal=?, own_cantonal=?, final_federal=?, final_cantonal=?, income=?, due_federal=?, "
        "due_cantonal=?, note=? WHERE tenant_id=tenant() AND year=?",
        (_amount(form, "own_federal", currency), _amount(form, "own_cantonal", currency),
         _amount(form, "final_federal", currency), _amount(form, "final_cantonal", currency),
         _amount(form, "income", currency), ledger.valid_day(form.get("due_federal"), required=False),
         ledger.valid_day(form.get("due_cantonal"), required=False), (form.get("note") or "").strip()[:500], year))


# --------------------------------------------------------------------------- #
# Einkommen und erwartete Steuer
# --------------------------------------------------------------------------- #

def income_of(conn, user_id, year, row=None, today=None):
    """Einkommen des Jahres und woher die Zahl kommt: (Betrag, 'own' | 'budget' | 'booked' | 'projected' | 'none')."""
    row = row or conn.execute("SELECT * FROM tax_years WHERE tenant_id=tenant() AND year=?", (year,)).fetchone()
    if row and row["income"] is not None:
        return row["income"], "own"
    today = today or date.today().isoformat()
    planned = conn.execute("SELECT SUM(a.amount) FROM budget_amounts a JOIN budget_lines l ON l.id=a.line_id "
                           "WHERE l.tenant_id=tenant() AND l.year=? AND l.block='income'", (year,)).fetchone()[0]
    if planned and year >= int(today[:4]):          # fürs laufende und künftige Jahr ist der Plan die beste Zahl
        return planned, "budget"
    convert = fx.Converter(conn, ledger.base_currency(conn))
    booked = 0
    for currency, day, total in conn.execute(
            "SELECT a.currency, t.booked_on, SUM(t.amount) FROM transactions t JOIN accounts a ON a.id=t.account_id "
            "WHERE t.type='salary' AND t.booked_on BETWEEN ? AND ? AND " + ledger.VISIBLE + " GROUP BY 1, 2",
            ("{}-01-01".format(year), "{}-12-31".format(year), user_id)):
        booked += convert(total, currency, day) or 0
    if not booked:
        return (planned, "budget") if planned else (0, "none")
    if year == int(today[:4]) and int(today[5:7]) < 12:     # laufendes Jahr: aufs ganze Jahr hochgerechnet
        return booked * 12 // int(today[5:7]), "projected"
    return booked, "booked"


def expected(conn, user_id, year, today=None):
    """Erwartete Steuer je Ebene: {'federal': (Betrag, Grundlage), 'cantonal': (…)}.

    Grundlage: final (definitiv), own (eigene Schätzung), projected (hochgerechnet aus dem Jahr ``base``),
    last (wie im letzten definitiven Jahr, weil ein Einkommen fehlt) oder none.
    """
    rows = {r["year"]: r for r in conn.execute("SELECT * FROM tax_years WHERE tenant_id=tenant() AND year<=? ORDER BY year", (year,))}
    row = rows.get(year)
    result = {}
    for level in LEVELS:
        if row and row["final_" + level] is not None:
            result[level] = (row["final_" + level], "final", None)
            continue
        if row and row["own_" + level] is not None:
            result[level] = (row["own_" + level], "own", None)
            continue
        base = next((y for y in sorted(rows, reverse=True) if y < year and rows[y]["final_" + level] is not None), None)
        if base is None:
            result[level] = (0, "none", None)
            continue
        then, _ = income_of(conn, user_id, base, rows[base], today)
        now, _ = income_of(conn, user_id, year, row, today)
        if then > 0 and now > 0:
            result[level] = (rows[base]["final_" + level] * now // then, "projected", base)
        else:
            result[level] = (rows[base]["final_" + level], "last", base)
    return result


# --------------------------------------------------------------------------- #
# Zahlungen
# --------------------------------------------------------------------------- #

def payments(conn, year=None):
    where, args = (" AND p.year=?", (year,)) if year else ("", ())
    return [dict(r) for r in conn.execute("SELECT p.* FROM tax_payments p WHERE p.tenant_id=tenant()" + where +
                                          " ORDER BY p.paid_on DESC, p.id DESC", args)]


def add_payment(conn, form, transaction_id=None, amount=None, paid_on=None):
    """Hält eine Zahlung ans Steueramt fest – von Hand oder aus einer Buchung übernommen."""
    currency = ledger.base_currency(conn)
    year = ledger._int(form.get("year"))
    if not year or not 1990 <= year <= 2100:
        raise ledger.Invalid("tax.err_year")
    level = form.get("level") if form.get("level") in LEVELS else "cantonal"
    kind = form.get("kind") if form.get("kind") in KINDS else "provisional"
    if amount is None:
        amount = _amount(form, "amount", currency)
        if amount is None:
            raise ledger.Invalid("hh.amount_invalid", value="")
        paid_on = ledger.valid_day(form.get("paid_on"))
    ensure_year(conn, year)
    return conn.execute("INSERT INTO tax_payments (tenant_id, paid_on, year, level, kind, detail, amount, transaction_id) "
                        "VALUES (tenant(),?,?,?,?,?,?,?)", (paid_on, year, level, kind, (form.get("detail") or "").strip()[:200],
                                                   amount, transaction_id)).lastrowid


def guess(counterparty, text, booked_on):
    """Vermutung aus dem Buchungstext: (Steuerjahr, Ebene, Art)."""
    words = "{} {}".format(counterparty, text)
    low = words.lower()
    years = [int(y) for y in re.findall(r"\b(20\d\d)\b", words) if int(y) <= int(booked_on[:4])]
    year = max(years) if years else int(booked_on[:4])
    level = "federal" if re.search(r"bund|féd|feder", low) else "cantonal"
    kind = "final" if re.search(r"definitiv|schlussrechnung|veranlagung|définitif", low) else \
        "provisional" if re.search(r"provisor|rate|akonto|vorauszahlung", low) else "provisional"
    return year, level, kind


def suggestions(conn, user_id):
    """Buchungen der Steuer-Kategorie, die noch keiner Zahlung zugeordnet sind – mit einer Vermutung zum Steuerjahr."""
    category = tax_category(conn)
    if not category:
        return []
    ids = ledger.category_ids(conn, category)
    base = ledger.base_currency(conn)
    convert = fx.Converter(conn, base)
    result = []
    for tx in conn.execute(
            "SELECT t.id, t.booked_on, t.amount, t.counterparty, t.text, a.currency, a.name AS account_name "
            "FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE t.category_id IN ({}) AND ".format(
                ",".join("?" * len(ids))) + ledger.VISIBLE + " AND NOT EXISTS (SELECT 1 FROM tax_payments p WHERE "
            "p.tenant_id=tenant() AND p.transaction_id=t.id) ORDER BY t.booked_on DESC, t.id DESC LIMIT 200", ids + [user_id]).fetchall():
        year, level, kind = guess(tx["counterparty"], tx["text"], tx["booked_on"])
        paid = convert(-tx["amount"], tx["currency"], tx["booked_on"])
        if paid is not None:
            result.append(dict(tx, year=year, level=level, kind=kind, paid=paid))
    return result


def take(conn, tx_id, user_id, form):
    """Übernimmt eine Buchung als Zahlung ans Steueramt."""
    for item in suggestions(conn, user_id):
        if item["id"] == tx_id:
            detail = (item["counterparty"] or item["text"])[:200]
            return add_payment(conn, dict(form, detail=form.get("detail") or detail), tx_id, item["paid"], item["booked_on"])
    raise ledger.Invalid("tax.err_gone")


# --------------------------------------------------------------------------- #
# Übersicht und Rückstellung
# --------------------------------------------------------------------------- #

def _months_until(due, today):
    """Monate von heute bis zur Fälligkeit, der laufende mitgezählt; 0 wenn sie vorbei ist."""
    if not due or due < today:
        return 0
    return (int(due[:4]) - int(today[:4])) * 12 + int(due[5:7]) - int(today[5:7]) + 1


def overview(conn, user_id, today=None):
    """Je Steuerjahr (neueste zuerst): erwartet, bezahlt, offen und was bis zur Fälligkeit monatlich zurückzulegen ist."""
    today = today or date.today().isoformat()
    paid = {}
    for row in conn.execute("SELECT year, level, SUM(amount) FROM tax_payments WHERE tenant_id=tenant() GROUP BY 1, 2"):
        paid[(row[0], row[1])] = row[2]
    result = []
    for row in conn.execute("SELECT * FROM tax_years WHERE tenant_id=tenant() ORDER BY year DESC").fetchall():
        item = dict(row)
        item["income_value"], item["income_basis"] = income_of(conn, user_id, row["year"], row, today)
        estimate = expected(conn, user_id, row["year"], today)
        item["expected_total"] = item["paid_total"] = item["open_total"] = item["monthly"] = 0
        for level in LEVELS:
            value, basis, base = estimate[level]
            done = paid.get((row["year"], level), 0)
            still = max(value - done, 0)
            months = _months_until(row["due_" + level], today)
            item[level] = {"expected": value, "basis": basis, "base": base, "paid": done, "open": still,
                           "due": row["due_" + level], "months": months,
                           "monthly": -(-still // months) if months and still else (still if still else 0),
                           "overdue": bool(still and not months and basis != "none")}
            item["expected_total"] += value
            item["paid_total"] += done
            item["open_total"] += still
            item["monthly"] += item[level]["monthly"] if months else 0
        result.append(item)
    return result


def monthly_provision(conn, user_id, year, today=None):
    """Fürs Budget: ein Zwölftel der erwarteten Steuer des Jahres je Monat, auf zehn aufgerundet. [12 Beträge]"""
    estimate = expected(conn, user_id, year, today)
    total = sum(value for value, basis, _ in estimate.values())
    if total <= 0:
        return [0] * 12
    step = 10 * 10 ** money.exponent(ledger.base_currency(conn))
    return [-(-(total // 12) // step) * step] * 12


def summary(conn, user, t):
    rows = [r for r in overview(conn, user["id"]) if r["open_total"] or r["paid_total"]]
    if not rows:
        return []
    base = ledger.base_currency(conn)
    return [(t("tax.open"), money.fmt(sum(r["open_total"] for r in rows), base)),
            (t("tax.monthly"), money.fmt(sum(r["monthly"] for r in rows), base))]
