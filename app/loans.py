"""Kredite: Höhe, Zahlungen aus den Buchungen, Restschuld.

Der Stand der Abzahlung folgt den Buchungen: Jede Zahlung, die zum Kredit passt, wird in Zins und Tilgung
geteilt. Der Zins läuft nach Tagen auf der Restschuld auf; was die Zahlung darüber hinaus bringt, tilgt.
So stimmt die Rechnung für den Ratenkredit ebenso wie für eine Hypothek, bei der die Rate nur den Zins deckt,
und – mit Zinssatz null – für Leasing und zinslose Darlehen, bei denen jede Zahlung ganz tilgt.
"""
from datetime import date

from . import classify, fx, ledger, money

KINDS = ["loan", "mortgage", "leasing", "private", "other"]


# Das Stichwort eines Kredits behält seine Ziffern (Referenz- oder Vertragsnummer); die Regeln dazu teilt es mit
# Budgetzeilen und Sparzielen: classify.keyword und classify.keyword_matches.
keyword = classify.keyword
matches = classify.keyword_matches


def save(conn, form, user_id, loan_id=None):
    name = (form.get("name") or "").strip()[:80]
    if not name:
        raise ledger.Invalid("hh.name_required")
    currency = ledger.base_currency(conn)

    def amount(field, required=False):
        text = (form.get(field) or "").strip()
        if not text and not required:
            return 0
        try:
            return money.parse(text, currency)
        except ValueError:
            raise ledger.Invalid("hh.amount_invalid", value=text)

    total, paid_start, instalment = amount("amount", required=True), amount("paid_start"), amount("instalment")
    if total <= 0 or paid_start < 0 or instalment < 0 or paid_start > total:
        raise ledger.Invalid("loan.err_amount")
    try:
        rate = float(str(form.get("rate") or "0").replace(",", ".").replace("%", "").strip() or 0)
    except ValueError:
        raise ledger.Invalid("loan.err_rate")
    if not 0 <= rate <= 30:
        raise ledger.Invalid("loan.err_rate")
    start_on = ledger.valid_day(form.get("start_on"))
    end_on = ledger.valid_day(form.get("end_on"), required=False)
    if end_on and end_on < start_on:
        raise ledger.Invalid("loan.err_dates")
    account_id = ledger._int(form.get("account_id"))
    if account_id and not ledger.account(conn, account_id, user_id):
        account_id = None
    values = (name, form.get("kind") if form.get("kind") in KINDS else "loan", (form.get("lender") or "").strip()[:80], total,
              start_on, end_on, rate, instalment, paid_start, account_id, keyword(form.get("pattern")),
              (form.get("note") or "").strip()[:500], 1 if form.get("done") == "1" else 0)
    if loan_id:
        conn.execute("UPDATE loans SET name=?, kind=?, lender=?, amount=?, start_on=?, end_on=?, rate=?, instalment=?, "
                     "paid_start=?, account_id=?, pattern=?, note=?, done=? WHERE id=?", values + (loan_id,))
        return loan_id
    last = conn.execute("SELECT COALESCE(MAX(sort), -1) FROM loans").fetchone()[0]          # ein neuer Kredit steht am Schluss
    return conn.execute("INSERT INTO loans (name, kind, lender, amount, start_on, end_on, rate, instalment, paid_start, "
                        "account_id, pattern, note, done, sort) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values + (last + 1,)).lastrowid


def _visible(conn, user_id):
    """Kredite, die der Benutzer sieht: ohne Konto alle; mit Konto nur, wenn er das Konto sieht."""
    return [dict(r) for r in conn.execute(
        "SELECT l.*, a.name AS account_name FROM loans l LEFT JOIN accounts a ON a.id=l.account_id "
        "WHERE l.account_id IS NULL OR " + ledger.VISIBLE + " ORDER BY l.sort, l.start_on, l.id", (user_id,))]


def payments(conn, loan, user_id):
    """Die Zahlungen zum Kredit aus den Buchungen: [(Tag, Betrag in Leitwährung, Buchung, Gegenpartei)].

    Zum Kredit gehört ein Ausgang ab dem Start, der das Stichwort in Gegenpartei oder Text trägt (``matches``) – auf dem
    gewählten Konto oder, ohne Konto, auf allen Konten, die der Benutzer sieht. Ohne Stichwort gibt es keine
    Zuordnung; dann zählt nur, was beim Kredit als «schon getilgt» eingetragen ist.
    """
    if not loan["pattern"]:
        return []
    convert = fx.Converter(conn, ledger.base_currency(conn))
    where, args = "t.amount<0 AND t.booked_on>=? AND " + ledger.VISIBLE, [loan["start_on"], user_id]
    if loan["account_id"]:
        where += " AND t.account_id=?"
        args.append(loan["account_id"])
    result = []
    for tx in conn.execute("SELECT t.id, t.booked_on, t.amount, t.counterparty, t.text, a.currency FROM transactions t "
                           "JOIN accounts a ON a.id=t.account_id WHERE " + where + " ORDER BY t.booked_on, t.id", args):
        if matches(loan["pattern"], tx["counterparty"], tx["text"]):
            paid = convert(-tx["amount"], tx["currency"], tx["booked_on"])
            if paid:
                result.append((tx["booked_on"], paid, tx["id"], tx["counterparty"] or tx["text"]))
    return result


def days360(first, last):
    """Zinstage nach der Methode 30/360 (jeder Monat 30 Tage), wie sie Banken für Kredite und Hypotheken brauchen.

    Damit bringt eine Rate, die jeden Monat am gleichen Tag abgeht, genau einen Zwölftel des Jahreszinses –
    so rechnet auch der Tilgungsplan der Bank.
    """
    return max((last.year - first.year) * 360 + (last.month - first.month) * 30 + min(last.day, 30) - min(first.day, 30), 0)


def schedule(loan, paid):
    """Teilt die Zahlungen in Zins und Tilgung. Gibt (Zeilen, Restschuld, bezahlter Zins) zurück.

    Der Zins läuft nach Tagen auf der Restschuld auf (30/360). Deckt eine Zahlung den aufgelaufenen Zins
    nicht, bleibt der Rest stehen und wird von der nächsten zuerst beglichen; die Restschuld wächst nicht.
    """
    remaining = max(loan["amount"] - loan["paid_start"], 0)
    last, carry, interest_total, rows = date.fromisoformat(loan["start_on"]), 0, 0, []
    for day, amount, tx_id, label in paid:
        when = date.fromisoformat(day)
        accrued = int(round(remaining * loan["rate"] / 100 * days360(last, when) / 360)) + carry
        interest = min(amount, accrued)
        carry = accrued - interest
        principal = min(amount - interest, remaining)
        remaining -= principal
        interest_total += interest
        last = max(last, when)
        rows.append({"day": day, "amount": amount, "interest": interest, "principal": principal, "remaining": remaining,
                     "transaction_id": tx_id, "label": label})
    return rows, remaining, interest_total


def payoff(loan, remaining, today, paid_this_month=False):
    """Wann der Kredit mit der eingetragenen Rate abbezahlt wäre: «JJJJ-MM», '' (Rate deckt den Zins nicht) oder None.

    Die nächste Rate fällt in den laufenden Monat – oder in den folgenden, wenn dieser Monat schon bezahlt ist.
    """
    if not loan["instalment"] or remaining <= 0 or loan["done"]:
        return None
    month, left = int(today[:4]) * 12 + int(today[5:7]) - 1 + (1 if paid_this_month else 0), remaining
    for _ in range(1200):
        principal = loan["instalment"] - int(round(left * loan["rate"] / 1200))
        if principal <= 0:
            return ""
        left -= principal
        if left <= 0:
            return "{:04d}-{:02d}".format(month // 12, month % 12 + 1)
        month += 1
    return ""


def overview(conn, user_id, today=None):
    """Alle sichtbaren Kredite mit Stand: Restschuld, getilgt, bezahlter Zins, Zahlungen, voraussichtliches Ende."""
    today = today or date.today().isoformat()
    result = []
    for loan in _visible(conn, user_id):
        rows, remaining, interest = schedule(loan, payments(conn, loan, user_id))
        loan.update(rows=rows, remaining=remaining, interest=interest, repaid=loan["amount"] - remaining,
                    percent=min(100, int((loan["amount"] - remaining) * 100 / loan["amount"])) if loan["amount"] else 0,
                    paid_year=sum(r["amount"] for r in rows if r["day"][:4] == today[:4]),
                    payoff=payoff(loan, remaining, today, any(r["day"][:7] == today[:7] for r in rows)),
                    state="done" if loan["done"] or remaining == 0 else "open")
        result.append(loan)
    return result


def reorder(conn, user_id, ids):
    """Bringt Kredite in die gewünschte Reihenfolge. ``ids``: die Kredite eines Bereichs, wie sie stehen sollen.

    Getauscht werden nur die Plätze dieser Kredite untereinander: Was nicht genannt ist – der andere Bereich oder
    Kredite, die der Benutzer nicht sieht –, bleibt, wo es ist. Fremde und unbekannte Nummern fallen weg.
    """
    visible = {loan["id"]: loan["sort"] for loan in _visible(conn, user_id)}
    wanted = [i for i in dict.fromkeys(ids) if i in visible]
    places = sorted(visible[i] for i in wanted)
    if len(set(places)) < len(places):            # gleiche Plätze (alte Daten): neu durchzählen, dann stimmt es
        for place, (loan_id,) in enumerate(conn.execute("SELECT id FROM loans ORDER BY sort, start_on, id").fetchall()):
            conn.execute("UPDATE loans SET sort=? WHERE id=?", (place, loan_id))
        return reorder(conn, user_id, ids)
    conn.executemany("UPDATE loans SET sort=? WHERE id=?", list(zip(places, wanted)))
    return len(wanted)


def move(conn, user_id, loan_id, step, today=None):
    """Rückt einen Kredit in seinem Bereich (aktiv oder abgeschlossen) um einen Platz nach vorne (-1) oder hinten (1)."""
    items = overview(conn, user_id, today)
    mine = next((loan for loan in items if loan["id"] == loan_id), None)
    if not mine:
        return False
    ids = [loan["id"] for loan in items if loan["state"] == mine["state"]]
    at, to = ids.index(loan_id), ids.index(loan_id) + (1 if step > 0 else -1)
    if not 0 <= to < len(ids):
        return False
    ids[at], ids[to] = ids[to], ids[at]
    reorder(conn, user_id, ids)
    return True


def get(conn, loan_id, user_id, today=None):
    return next((loan for loan in overview(conn, user_id, today) if loan["id"] == loan_id), None)


def summary(conn, user, t):
    loans = [loan for loan in overview(conn, user["id"]) if loan["state"] == "open"]
    if not loans:
        return []
    base = ledger.base_currency(conn)
    return [(t("loan.open_loans"), str(len(loans))),
            (t("loan.remaining"), money.fmt(sum(loan["remaining"] for loan in loans), base)),
            (t("loan.paid_year"), money.fmt(sum(loan["paid_year"] for loan in loans), base))]
