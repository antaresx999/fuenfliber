"""Vermögen über alle Module: Guthaben der Konten, Wert der echten Depots, Schulden aus den Krediten.

Gerechnet wird in der Leitwährung und immer nur mit dem, was der Benutzer sieht: Module ohne Recht fehlen ganz,
was anderen Mandanten gehört ebenso. Musterdepots zählen nicht – Spielgeld ist kein Vermögen.
"""
import calendar
from collections import Counter
from datetime import date, timedelta

from . import db, depots, fx, ledger, loans, modules

RANGES = {"1y": 366, "3y": 1096, "max": 3660}
PARTS = ("accounts", "depots", "loans")         # die Teile des Vermögens, wie sie die Übersicht nennt


def chosen(text):
    """Die Auswahl der Teile für den Verlauf aus der Adresse: «accounts,depots» -> {accounts, depots}.

    Unbekanntes fällt weg; bleibt nichts übrig (oder steht nichts da), zählen alle Teile.
    """
    picked = {part for part in (text or "").split(",") if part in PARTS}
    return picked or set(PARTS)


def _may(user, key):
    return user["rights"].get(key, modules.NONE) >= modules.READ


def parts(conn, user):
    """Stand heute: {base, rows: [(Teil, Betrag, Adresse)], net, incomplete}. Schulden stehen mit Minus."""
    base = ledger.base_currency(conn)
    rows, incomplete = [], False
    if _may(user, "haushalt"):
        accounts = ledger.accounts(conn, user["id"])
        if accounts:
            total, _, missing = ledger.wealth(conn, user["id"], accounts)
            rows.append(("accounts", total, "/haushalt"))
            incomplete = incomplete or bool(missing)
    if _may(user, "depot"):
        real = depots.totals(conn, user["id"])[0].get("real")
        if real:
            rows.append(("depots", real["value"], "/depots"))
            incomplete = incomplete or not real["complete"]
    if _may(user, "kredit"):
        open_loans = [loan for loan in loans.overview(conn, user["id"]) if loan["state"] == "open"]
        if open_loans:
            rows.append(("loans", -sum(loan["remaining"] for loan in open_loans), "/kredite"))
    return {"base": base, "rows": rows, "net": sum(amount for _, amount, _ in rows), "incomplete": incomplete}


def across(conn, user):
    """Alle Mandanten des Benutzers nebeneinander: {base, rows, total, incomplete, mixed} – oder None bei nur einem.

    Je Mandant sein Vermögen, wie es dort die Übersicht zeigt: in seiner Leitwährung und mit den Rechten, die der
    Benutzer dort hat. ``value`` ist das Netto in der Leitwährung des Mandanten, in dem er gerade arbeitet, zum Kurs
    von heute (None ohne Kurs); ``total`` ihre Summe. ``mixed``: Die Mandanten rechnen nicht alle in derselben Währung.
    """
    if len(user.get("tenants") or ()) < 2:
        return None
    base = ledger.base_currency(conn)
    convert = fx.Converter(conn, base)
    rows, total, incomplete = [], 0, False
    for tenant in user["tenants"]:
        with db.use_tenant(tenant["id"]):
            there = parts(conn, dict(user, rights=modules.rights_of(conn, user, tenant["id"])))
        amounts = {key: amount for key, amount, _ in there["rows"]}
        value = convert(there["net"], there["base"])
        incomplete = incomplete or there["incomplete"] or value is None
        total += value or 0
        rows.append({"id": tenant["id"], "name": tenant["name"], "base": there["base"], "net": there["net"], "value": value,
                     "accounts": amounts.get("accounts"), "depots": amounts.get("depots"), "loans": amounts.get("loans"),
                     "empty": not there["rows"], "active": tenant["id"] == user["tenant"]["id"]})
    return {"base": base, "rows": rows, "total": total, "incomplete": incomplete, "mixed": any(r["base"] != base for r in rows)}


def by_holder(conn, user):
    """Guthaben der offenen Konten je Eigentümer, in der Leitwährung: [{holder, total, accounts: [Namen]}].

    Leer, solange kein sichtbares Konto einen Eigentümer trägt. Konten ohne Eigentümer stehen am Schluss
    (``holder`` leer). Gross- und Kleinschreibung trennt nicht: «anna» und «Anna» sind dieselbe; angezeigt wird
    die häufigste Schreibweise, bei Gleichstand die mit Grossbuchstaben.
    """
    if not _may(user, "haushalt"):
        return []
    convert = fx.Converter(conn, ledger.base_currency(conn))
    groups = {}
    rows = [acc for acc in ledger.accounts(conn, user["id"]) if not acc["closed"]]
    open_heads = {acc["id"] for acc in rows if not acc["sub"]}
    for acc in rows:
        group = groups.setdefault(acc["holder"].casefold(), {"spellings": Counter(), "total": 0, "accounts": []})
        group["spellings"][acc["holder"]] += 1
        group["total"] += convert(acc["balance"], acc["currency"]) or 0
        if not acc["sub"] or acc["parent_id"] not in open_heads:      # ein Hauptkonto steht für seine Unterkonten
            group["accounts"].append(acc["name"])
    if not any(groups):
        return []
    for group in groups.values():
        spellings = group.pop("spellings")
        group["holder"] = min(spellings, key=lambda name: (-spellings[name], name))
    return sorted(groups.values(), key=lambda g: (not g["holder"], g["holder"].casefold()))


def _days(first, today, span):
    """Die Tage, für die gerechnet wird: bis gut ein Jahr jede Woche, darüber jedes Monatsende – und immer heute."""
    start = max(first, today - timedelta(days=span))
    if span <= 400:
        count = (today - start).days // 7
        return [today - timedelta(days=7 * n) for n in range(count, -1, -1)]
    days, year, month = [], start.year, start.month
    while (year, month) < (today.year, today.month):
        days.append(date(year, month, calendar.monthrange(year, month)[1]))
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return [d for d in days if d >= start] + [today]


def history(conn, user, span=3660, today=None, include=None):
    """Vermögen netto im Verlauf: [[Tag, Betrag in ganzen Einheiten der Leitwährung]].

    ``include``: welche Teile zählen (``PARTS``), ohne Angabe alle. Gezeigt wird ihre Summe – Schulden mit Minus,
    auch allein. Der Verlauf beginnt mit dem ersten Tag, den einer der gewählten Teile kennt.

    Konten: Anfangssaldo plus Buchungen bis zum Tag, ab dem ersten Tag, den das Konto kennt (geschlossene Konten
    zählen wie im Stand von heute nicht). Depots: Wert aus Einträgen und Kursverlauf. Kredite: Kredithöhe minus,
    was bis zum Tag getilgt ist, ab dem Beginn. Umgerechnet wird zum Wechselkurs des jeweiligen Tages.
    """
    today = today or date.today()
    include = set(PARTS) if include is None else include
    base, uid = ledger.base_currency(conn), user["id"]
    convert = fx.Converter(conn, base)
    accounts, account_tx, portfolios, debts, starts = [], {}, [], [], []
    if "accounts" in include and _may(user, "haushalt"):
        accounts = [dict(r) for r in conn.execute(
            "SELECT a.id, a.currency, a.opening_balance, a.opening_date FROM accounts a WHERE a.closed=0 AND " + ledger.VISIBLE, (uid,))]
        for r in conn.execute("SELECT t.account_id, t.booked_on, t.amount FROM transactions t JOIN accounts a ON a.id=t.account_id "
                              "WHERE a.closed=0 AND " + ledger.VISIBLE + " ORDER BY t.booked_on, t.id", (uid,)):
            account_tx.setdefault(r["account_id"], []).append((r["booked_on"], r["amount"]))
        for acc in accounts:
            known = [d for d in (acc["opening_date"], account_tx.get(acc["id"], [(None, 0)])[0][0]) if d]
            acc["since"] = min(known) if known else None      # ohne Datum und ohne Buchung: von Anfang an
            if known:
                starts.append(min(known))
    if "depots" in include and _may(user, "depot"):
        for pf in depots.portfolios(conn, uid):
            if pf["kind"] == "real":
                points = dict(depots.history(conn, pf, span + 40, step=1)[0])
                if points:
                    portfolios.append((pf["currency"], points))
                    starts.append(min(points))
    if "loans" in include and _may(user, "kredit"):
        for loan in loans.overview(conn, uid, today.isoformat()):
            if not loan["done"]:
                debts.append(loan)
                starts.append(loan["start_on"])
    if not starts:
        return []
    result = []
    for current in _days(date.fromisoformat(min(starts)), today, span):
        day, total = current.isoformat(), 0
        for acc in accounts:
            if acc["since"] is None or acc["since"] <= day:
                balance = acc["opening_balance"] + sum(amount for booked, amount in account_tx.get(acc["id"], []) if booked <= day)
                total += convert(balance, acc["currency"], day) or 0
        for currency, points in portfolios:
            if day in points:
                total += convert(depots.to_minor(points[day], currency), currency, day) or 0
        for loan in debts:
            if loan["start_on"] <= day:
                repaid = loan["paid_start"] + sum(r["principal"] for r in loan["rows"] if r["day"] <= day)
                total -= max(loan["amount"] - repaid, 0)
        result.append([day, depots.major(total, base)])
    return result
