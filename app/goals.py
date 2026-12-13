"""Sparziele: ein Betrag bis zu einem Tag, die Rate dazu und der Stand aus den Buchungen."""
from datetime import date

from . import classify, ledger, money

def month_no(day):
    """«2026-03-15» -> fortlaufende Monatsnummer."""
    return int(day[:4]) * 12 + int(day[5:7]) - 1


def _months(goal):
    """Anzahl Sparmonate vom Start bis zur Fälligkeit, beide Monate mitgezählt."""
    return max(month_no(goal["due_on"]) - month_no(goal["start_on"]) + 1, 1)


def _ceil_div(amount, parts):
    return -(-amount // parts) if amount > 0 else 0


def plan_rate(goal):
    """Monatliche Rate nach Plan: was beim Start noch fehlte, gleichmässig auf die Sparmonate verteilt."""
    return _ceil_div(goal["amount"] - goal["saved_start"], _months(goal))


def save(conn, form, user_id, goal_id=None):
    name = (form.get("name") or "").strip()[:80]
    if not name:
        raise ledger.Invalid("hh.name_required")
    currency = ledger.base_currency(conn)
    try:
        amount = money.parse(form.get("amount"), currency)
        saved_start = money.parse(form.get("saved_start") or "0", currency)
    except ValueError:
        raise ledger.Invalid("hh.amount_invalid", value=form.get("amount") or "")
    if amount <= 0 or saved_start < 0:
        raise ledger.Invalid("goal.err_amount")
    start_on, due_on = ledger.valid_day(form.get("start_on")), ledger.valid_day(form.get("due_on"))
    if due_on < start_on:
        raise ledger.Invalid("goal.err_dates")
    account_id = ledger._int(form.get("account_id"))
    if account_id and not ledger.account(conn, account_id, user_id):
        account_id = None
    values = (name, (form.get("topic") or "").strip()[:60], amount, start_on, due_on, saved_start, account_id,
              classify.keyword(form.get("pattern")), 1 if form.get("done") == "1" else 0,
              (form.get("note") or "").strip()[:500], 0 if str(form.get("in_budget")) == "0" else 1)
    if goal_id:
        conn.execute("UPDATE goals SET name=?, topic=?, amount=?, start_on=?, due_on=?, saved_start=?, account_id=?, "
                     "pattern=?, done=?, note=?, in_budget=? WHERE id=? AND tenant_id=tenant()", values + (goal_id,))
        return goal_id
    return conn.execute("INSERT INTO goals (tenant_id, name, topic, amount, start_on, due_on, saved_start, account_id, pattern, done, "
                        "note, in_budget) VALUES (tenant(),?,?,?,?,?,?,?,?,?,?,?)", values).lastrowid


def _visible(conn, user_id):
    """Die Ziele des Mandanten, die der Benutzer sieht: ohne Konto alle; mit Konto nur, wenn er das Konto sieht."""
    return [dict(r) for r in conn.execute(
        "SELECT g.*, a.name AS account_name, a.currency AS account_currency FROM goals g "
        "LEFT JOIN accounts a ON a.id=g.account_id WHERE g.tenant_id=tenant() AND (g.account_id IS NULL OR " + ledger.VISIBLE +
        ") ORDER BY g.done, g.due_on, g.id", (user_id,))]


def get(conn, goal_id, user_id):
    for goal in _visible(conn, user_id):
        if goal["id"] == goal_id:
            return goal
    return None


def _saved(conn, goals):
    """Wie viel je Ziel schon gespart ist: {Nummer: Betrag}.

    Ohne Konto gilt, was beim Ziel eingetragen ist. Mit Konto zählen dessen Buchungen seit dem Start – mit
    Stichwort nur die passenden. Teilen sich mehrere Ziele ohne Stichwort ein Konto, wird das Geld der Reihe
    nach verteilt: Das früher fällige Ziel wird zuerst gefüllt.
    """
    result = {g["id"]: g["saved_start"] for g in goals}
    by_account = {}
    for goal in goals:
        if goal["account_id"]:
            by_account.setdefault(goal["account_id"], []).append(goal)
    for account_id, group in by_account.items():
        rows = conn.execute("SELECT booked_on, amount, counterparty, text FROM transactions WHERE account_id=? "
                            "ORDER BY booked_on, id", (account_id,)).fetchall()
        free = []           # Buchungen, die kein Stichwort eines Ziels beansprucht
        keyed = [g for g in group if g["pattern"]]
        for row in rows:
            owner = next((g for g in keyed if classify.keyword_matches(g["pattern"], row["counterparty"], row["text"])
                          and row["booked_on"] >= g["start_on"]), None)
            if owner:
                result[owner["id"]] += row["amount"]
            else:
                free.append((row["booked_on"], row["amount"]))
        given = 0
        for goal in sorted((g for g in group if not g["pattern"]), key=lambda g: (g["due_on"], g["id"])):
            pool = sum(amount for day, amount in free if day >= goal["start_on"])
            share = min(max(pool - given, 0), max(goal["amount"] - goal["saved_start"], 0))
            result[goal["id"]] += share
            given += share
    return result


def overview(conn, user_id, today=None):
    """Alle sichtbaren Ziele mit Stand, Rate und Urteil.

    state: done (bezahlt), reached (Betrag beisammen), ahead (im Plan), behind (im Rückstand), overdue (fällig, zu wenig).
    """
    today = today or date.today().isoformat()
    now = month_no(today)
    goals = _visible(conn, user_id)
    saved = _saved(conn, goals)
    for goal in goals:
        start, due = month_no(goal["start_on"]), month_no(goal["due_on"])
        goal["months"] = _months(goal)
        goal["plan_rate"] = plan_rate(goal)
        goal["saved"] = saved[goal["id"]]
        goal["open"] = max(goal["amount"] - goal["saved"], 0)
        goal["percent"] = min(100, int(goal["saved"] * 100 / goal["amount"])) if goal["amount"] else 0
        # Soll bis heute: nach Plan ist am Ende jedes Sparmonats eine Rate mehr beisammen
        elapsed = min(max(now - start + 1, 0), goal["months"])
        goal["expected"] = min(goal["saved_start"] + goal["plan_rate"] * elapsed, goal["amount"])
        goal["months_left"] = max(due - max(now, start) + 1, 0)
        goal["rate_now"] = _ceil_div(goal["open"], goal["months_left"]) if goal["months_left"] else goal["open"]
        if goal["done"]:
            goal["state"] = "done"
        elif goal["open"] == 0:
            goal["state"] = "reached"
        elif now > due:
            goal["state"] = "overdue"
        else:
            goal["state"] = "ahead" if goal["saved"] >= goal["expected"] - goal["plan_rate"] else "behind"
    return goals


def monthly_plan(conn, user_id, year):
    """Geplante Sparrate je Monat des Jahres – aller offenen Ziele, die im Budget stehen sollen: [12 Beträge]"""
    plan = [0] * 12
    for goal in _visible(conn, user_id):
        if goal["done"] or not goal["in_budget"]:
            continue
        start, due, rate = month_no(goal["start_on"]), month_no(goal["due_on"]), plan_rate(goal)
        for month in range(12):
            if start <= year * 12 + month <= due:
                plan[month] += rate
    return plan


def summary(conn, user, t):
    goals = [g for g in overview(conn, user["id"]) if not g["done"]]
    if not goals:
        return []
    base = ledger.base_currency(conn)
    behind = sum(1 for g in goals if g["state"] in ("behind", "overdue"))
    return [(t("goal.open_goals"), str(len(goals))),
            (t("goal.saved"), money.fmt(sum(g["saved"] for g in goals), base)),
            (t("goal.behind"), str(behind))]
