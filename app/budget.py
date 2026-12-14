"""Budget: je Jahr Zeilen in sechs Blöcken mit einem Betrag je Monat – und daneben, was wirklich gebucht wurde.

Der Aufbau folgt einer verbreiteten Art, ein Haushaltsbudget zu führen: Einnahmen, Steuern, feste Ausgaben
(monatlich), feste Ausgaben (unregelmässig: vierteljährlich bis jährlich), variable Ausgaben, Rückstellungen und
Sparen.
Für die unregelmässigen Ausgaben wird monatlich zurückgelegt; die Seite zeigt, ob dieser Topf übers Jahr reicht.
Der Saldo ist, was nach Steuern, Sparen und den monatlichen Ausgaben vom Einkommen bleibt.
"""
from datetime import date

from . import classify, db, fx, goals, ledger, loans, money, taxes

BLOCKS = ["income", "tax", "fixed", "irregular", "variable", "saving"]
# Die Blöcke des Rasters in der Reihenfolge der Vorgabe. «irregular» fehlt: Er steht beim Rückstellungstopf.
MAIN = ["income", "tax", "saving", "fixed", "variable"]
RHYTHMS = ["M", "Q", "H", "Y", "X"]          # monatlich, vierteljährlich, halbjährlich, jährlich, einzeln
STEP = {"M": 1, "Q": 3, "H": 6, "Y": 12}
METHODS = ["", "DA", "UE", "LSV", "KK"]      # Dauerauftrag, Überweisung, Lastschrift, Karte
MODES = ["twelfth", "safe", "manual"]


def years(conn):
    return [r[0] for r in conn.execute("SELECT year FROM budget_years WHERE tenant_id=tenant() ORDER BY year DESC")]


def ensure_year(conn, year):
    conn.execute("INSERT OR IGNORE INTO budget_years (tenant_id, year) VALUES (tenant(), ?)", (year,))


def line_count(conn, year):
    return conn.execute("SELECT COUNT(*) FROM budget_lines WHERE tenant_id=tenant() AND year=?", (year,)).fetchone()[0]


def delete_year(conn, year):
    """Löscht das Budget eines Jahres: seine Zeilen mit ihren Beträgen und die Einstellungen des Rückstellungstopfs.
    Buchungen, Kredite, Sparziele und Steuern bleiben. Gibt die Zahl der gelöschten Zeilen zurück."""
    count = line_count(conn, year)
    conn.execute("DELETE FROM budget_notes WHERE tenant_id=tenant() AND year=?", (year,))
    conn.execute("DELETE FROM budget_amounts WHERE line_id IN (SELECT id FROM budget_lines WHERE tenant_id=tenant() AND year=?)", (year,))
    conn.execute("DELETE FROM budget_lines WHERE tenant_id=tenant() AND year=?", (year,))
    if not conn.execute("DELETE FROM budget_years WHERE tenant_id=tenant() AND year=?", (year,)).rowcount:
        raise ledger.Invalid("bud.none")
    return count


def block_order(conn):
    """Die Blöcke des Rasters in der gespeicherten Reihenfolge – sie gilt im Mandanten für alle Jahre und Benutzer."""
    saved = list(dict.fromkeys(key for key in db.setting(conn, "budget_blocks", "").split(",") if key in MAIN))
    return saved + [key for key in MAIN if key not in saved]


def save_block_order(conn, text):
    """Speichert eine neue Reihenfolge; sie muss jeden Block des Rasters genau einmal nennen."""
    keys = str(text or "").split(",")
    if sorted(keys) != sorted(MAIN):
        return False
    db.set_setting(conn, "budget_blocks", ",".join(keys))
    return True


def move_line(conn, year, form):
    """Setzt eine Zeile an einen anderen Platz: in einen Block, eine Gruppe («» = ohne) und an eine Stelle in der
    Reihenfolge der Zeilen dort. Die Beträge bleiben. Gibt False zurück, wenn Zeile oder Block nicht stimmen."""
    line_id, block = ledger._int(form.get("line")), form.get("block")
    if block not in BLOCKS or not conn.execute("SELECT 1 FROM budget_lines WHERE id=? AND tenant_id=tenant() AND year=?",
                                               (line_id, year)).fetchone():
        return False
    grp = (form.get("grp") or "").strip()[:60]
    conn.execute("UPDATE budget_lines SET block=?, grp=? WHERE id=? AND tenant_id=tenant()", (block, grp, line_id))
    there = [r[0] for r in conn.execute("SELECT id FROM budget_lines WHERE tenant_id=tenant() AND year=? AND block=? AND grp=? "
                                        "ORDER BY sort, id", (year, block, grp))]
    wanted = list(dict.fromkeys(i for i in (ledger._int(x) for x in str(form.get("order") or "").split(",")) if i in there))
    if line_id not in wanted:
        wanted.append(line_id)
    order = wanted + [i for i in there if i not in wanted]
    conn.executemany("UPDATE budget_lines SET sort=? WHERE id=? AND tenant_id=tenant()", [(pos, i) for pos, i in enumerate(order)])
    return True


def year_row(conn, year):
    row = conn.execute("SELECT * FROM budget_years WHERE tenant_id=tenant() AND year=?", (year,)).fetchone()
    return dict(row) if row else None


def distribute(amount, rhythm, first):
    """Verteilt einen Betrag nach Rhythmus auf die Monate, beginnend im Monat ``first`` (1–12). [12 Beträge]"""
    months = [0] * 12
    step = STEP.get(rhythm)
    if step:
        for month in range(min(max(first, 1), 12) - 1, 12, step):
            months[month] = amount
    return months


def lines(conn, year):
    """Die Zeilen eines Jahres mit ihren zwölf Beträgen, in der Reihenfolge der Seite."""
    rows = [dict(r, months=[0] * 12) for r in conn.execute(
        "SELECT l.*, c.name AS category_name FROM budget_lines l LEFT JOIN categories c ON c.id=l.category_id "
        "WHERE l.tenant_id=tenant() AND l.year=? ORDER BY l.grp COLLATE NOCASE, l.sort, l.id", (year,))]
    by_id = {r["id"]: r for r in rows}
    for row in conn.execute("SELECT a.line_id, a.month, a.amount FROM budget_amounts a JOIN budget_lines l ON l.id=a.line_id "
                            "WHERE l.tenant_id=tenant() AND l.year=?", (year,)):
        by_id[row[0]]["months"][row[1] - 1] = row[2]
    return rows


def line(conn, line_id):
    row = conn.execute("SELECT * FROM budget_lines WHERE id=? AND tenant_id=tenant()", (line_id,)).fetchone()
    if not row:
        return None
    item = dict(row, months=[0] * 12)
    for month, amount in conn.execute("SELECT month, amount FROM budget_amounts WHERE line_id=?", (line_id,)):
        item["months"][month - 1] = amount
    return item


def group_of(form):
    """Die Gruppe einer Zeile aus dem Formular: eine neu eingetippte geht der Auswahl vor."""
    return ((form.get("grp_new") or "").strip() or (form.get("grp") or "").strip())[:60]


def adopt_group(conn, form):
    """Legt die Gruppe der Zeile auch im Haushaltsbuch an – als Kategorie der obersten Ebene –, wenn das Formular es
    wünscht und es sie dort noch nicht gibt. Gibt ihren Namen zurück, wenn dabei eine entstanden ist."""
    name = group_of(form)
    if form.get("grp_category") != "1" or not name or ledger._category_taken(conn, name, None):
        return None
    ledger.add_category(conn, name)
    return name


def group_choices(conn, user_id, year, current=""):
    """Was das Formular einer Zeile als Gruppe anbietet: die Gruppen des Haushaltsbuchs (oberste Ebene der
    Kategorien) und daneben, was es bisher nur im Budget dieses Jahres gibt – samt der Gruppe der Zeile selbst."""
    top = [g["name"] for g in ledger.categories(conn, user_id)]
    known = {name.lower() for name in top}
    extra = sorted({r["grp"] for r in lines(conn, year) if r["grp"]} | ({current} if current else set()), key=str.lower)
    return top, [name for name in extra if name.lower() not in known]


def save_line(conn, year, form, line_id=None):
    """Legt eine Zeile an oder ändert sie.

    Ist «Betrag» ausgefüllt, wird er nach Rhythmus und erstem Monat verteilt; sonst gelten die zwölf Monatsfelder.
    """
    name = (form.get("name") or "").strip()[:80]
    if not name:
        raise ledger.Invalid("hh.name_required")
    block = form.get("block") if form.get("block") in BLOCKS else "fixed"
    rhythm = form.get("rhythm") if form.get("rhythm") in RHYTHMS else "M"
    method = form.get("method") if form.get("method") in METHODS else ""
    currency = ledger.base_currency(conn)

    def amount(field):
        text = (form.get(field) or "").strip()
        if not text:
            return 0
        try:
            return abs(money.parse(text, currency))
        except ValueError:
            raise ledger.Invalid("hh.amount_invalid", value=text)

    if (form.get("fill") or "").strip() and rhythm != "X":
        months = distribute(amount("fill"), rhythm, ledger._int(form.get("first")) or 1)
    else:
        months = [amount("m{}".format(m)) for m in range(1, 13)]
    category_id = ledger._int(form.get("category_id"))
    if category_id and not ledger.category(conn, category_id):
        category_id = None
    ensure_year(conn, year)
    values = (block, group_of(form), name, rhythm, method, category_id,
              classify.keyword(form.get("pattern")))
    if line_id:
        if not conn.execute("UPDATE budget_lines SET block=?, grp=?, name=?, rhythm=?, method=?, category_id=?, pattern=? "
                            "WHERE id=? AND tenant_id=tenant() AND year=?", values + (line_id, year)).rowcount:
            raise ledger.Invalid("bud.none")
    else:
        line_id = conn.execute("INSERT INTO budget_lines (tenant_id, year, block, grp, name, rhythm, method, category_id, pattern) "
                               "VALUES (tenant(),?,?,?,?,?,?,?,?)", (year,) + values).lastrowid
    conn.execute("DELETE FROM budget_amounts WHERE line_id=?", (line_id,))
    conn.executemany("INSERT INTO budget_amounts (line_id, month, amount) VALUES (?,?,?)",
                     [(line_id, m + 1, value) for m, value in enumerate(months) if value])
    return line_id


def delete_line(conn, line_id):
    conn.execute("DELETE FROM budget_notes WHERE tenant_id=tenant() AND row=?", ("l{}".format(line_id),))
    conn.execute("DELETE FROM budget_lines WHERE id=? AND tenant_id=tenant()", (line_id,))


def category_changed(conn, old, new):
    """Zieht eine Änderung an den Kategorien im Budget nach, in allen Jahren. «old» und «new» sind die Kategorie vor
    und nach der Änderung (ledger.category). Eine Gruppe mit neuem Namen heisst auch als Gruppe der Zeilen so; eine
    Kategorie mit neuem Namen benennt die Zeilen um, die an ihr hängen und wie sie hiessen; wechselt sie die Gruppe,
    wechseln diese Zeilen mit, soweit sie in der alten standen."""
    if old["parent_id"] is None:
        if old["name"] != new["name"]:
            conn.execute("UPDATE budget_lines SET grp=? WHERE tenant_id=tenant() AND grp=? COLLATE NOCASE", (new["name"], old["name"]))
            for block in BLOCKS:                    # die Anmerkung zur Gruppenzeile hängt an ihrem Namen
                conn.execute("UPDATE OR IGNORE budget_notes SET row=? WHERE tenant_id=tenant() AND row=?",
                             ("g-{}-{}".format(block, new["name"]), "g-{}-{}".format(block, old["name"])))
        return
    if old["name"] != new["name"]:
        conn.execute("UPDATE budget_lines SET name=? WHERE tenant_id=tenant() AND category_id=? AND name=? COLLATE NOCASE",
                     (new["name"], old["id"], old["name"]))
    if old["parent_id"] != new["parent_id"]:
        conn.execute("UPDATE budget_lines SET grp=? WHERE tenant_id=tenant() AND category_id=? AND grp=? COLLATE NOCASE",
                     (new["parent_name"], old["id"], old["parent_name"]))


# --------------------------------------------------------------------------- #
# Anmerkungen: zu einer Zeile, zu einem Monatsfeld, als Notiz unter einer Tabelle
# --------------------------------------------------------------------------- #

PAGE_NOTES = ("page-budget", "page-pot")


def notes(conn, year):
    """Alle Anmerkungen eines Jahres: {Zeile: {Monat: {text, author, changed_at}}}; Monat 0 ist die ganze Zeile."""
    found = {}
    for row in conn.execute("SELECT row, month, text, author, changed_at FROM budget_notes WHERE tenant_id=tenant() AND year=?",
                            (year,)):
        found.setdefault(row["row"], {})[row["month"]] = dict(row)
    return found


def save_note(conn, year, user, form):
    """Schreibt, ändert oder löscht eine Anmerkung – ein leerer Text löscht sie. Gibt «saved» oder «deleted» zurück,
    None, wenn Jahr, Zeile oder Monat nicht stimmen."""
    row, month = str(form.get("row") or "").strip(), ledger._int(form.get("month"))
    if not row or len(row) > 120 or month is None or not 0 <= month <= 12 or not year_row(conn, year):
        return None
    if row in PAGE_NOTES and month:
        return None
    text = str(form.get("text") or "").replace("\r\n", "\n").strip()[:2000]
    if form.get("delete") == "1" or not text:
        conn.execute("DELETE FROM budget_notes WHERE tenant_id=tenant() AND year=? AND row=? AND month=?", (year, row, month))
        return "deleted"
    conn.execute("INSERT OR REPLACE INTO budget_notes (tenant_id, year, row, month, text, user_id, author, changed_at) "
                 "VALUES (tenant(),?,?,?,?,?,?,datetime('now'))",
                 (year, row, month, text, user["id"], user.get("display_name") or user.get("username") or ""))
    return "saved"


def copy_year(conn, source, target):
    """Übernimmt die Zeilen eines Jahres in ein anderes, das noch keine hat. Gibt die Zahl der Zeilen zurück."""
    if conn.execute("SELECT 1 FROM budget_lines WHERE tenant_id=tenant() AND year=?", (target,)).fetchone():
        raise ledger.Invalid("bud.err_not_empty", year=target)
    ensure_year(conn, target)
    old = year_row(conn, source)
    if old:
        conn.execute("UPDATE budget_years SET provision_mode=?, provision_amount=? WHERE tenant_id=tenant() AND year=?",
                     (old["provision_mode"], old["provision_amount"], target))
    count = 0
    for row in lines(conn, source):
        new_id = conn.execute(
            "INSERT INTO budget_lines (tenant_id, year, block, grp, name, rhythm, method, category_id, pattern, sort) "
            "VALUES (tenant(),?,?,?,?,?,?,?,?,?)", (target, row["block"], row["grp"], row["name"], row["rhythm"], row["method"],
                                           row["category_id"], row["pattern"], row["sort"])).lastrowid
        conn.executemany("INSERT INTO budget_amounts (line_id, month, amount) VALUES (?,?,?)",
                         [(new_id, m + 1, value) for m, value in enumerate(row["months"]) if value])
        # die Anmerkung zur Zeile gehört zu ihr und wandert mit; die zu einzelnen Monaten gelten dem alten Jahr
        conn.execute("INSERT INTO budget_notes (tenant_id, year, row, month, text, user_id, author, changed_at) "
                     "SELECT tenant_id, ?, ?, 0, text, user_id, author, changed_at FROM budget_notes "
                     "WHERE tenant_id=tenant() AND year=? AND row=? AND month=0",
                     (target, "l{}".format(new_id), source, "l{}".format(row["id"])))
        count += 1
    return count


def save_provision(conn, year, form):
    currency = ledger.base_currency(conn)
    mode = form.get("provision_mode") if form.get("provision_mode") in MODES else "twelfth"
    try:
        start = money.parse(form.get("provision_start") or "0", currency)
        amount = abs(money.parse(form.get("provision_amount") or "0", currency))
    except ValueError:
        raise ledger.Invalid("hh.amount_invalid", value=form.get("provision_start") or form.get("provision_amount") or "")
    ensure_year(conn, year)
    conn.execute("UPDATE budget_years SET provision_start=?, provision_mode=?, provision_amount=? WHERE tenant_id=tenant() AND year=?",
                 (start, mode, amount, year))


# --------------------------------------------------------------------------- #
# Ist: was wirklich gebucht wurde
# --------------------------------------------------------------------------- #

def actuals(conn, user_id, year, rows, claimed=()):
    """Ordnet die Buchungen des Jahres den Zeilen zu: ({Zeile: [12]}, nicht budgetierte Einnahmen [12], Ausgaben [12],
    beanspruchte Buchungen, die eine Zeile mit Stichwort bekam).

    Eine Buchung zählt für höchstens eine Zeile: zuerst für eine mit passendem Stichwort (und, falls gesetzt,
    passender Kategorie), sonst für die erste Zeile mit ihrer Kategorie. Gerechnet wird in der Leitwährung zum Kurs
    des Buchungstags, mit den Konten, die der Benutzer sieht. ``claimed`` sind Buchungen, die schon woanders stehen
    (die Raten der Kredite): Sie zählen weder für eine Zeile nach Kategorie noch zu den nicht budgetierten.
    """
    convert = fx.Converter(conn, ledger.base_currency(conn))
    category_sets = {r["id"]: set(ledger.category_ids(conn, r["category_id"])) for r in rows if r["category_id"]}
    keyed = [r for r in rows if r["pattern"]]
    plain = [r for r in rows if r["category_id"] and not r["pattern"]]
    result = {r["id"]: [0] * 12 for r in rows}
    loose_in, loose_out, taken = [0] * 12, [0] * 12, set()
    for tx in conn.execute(
            "SELECT t.id, t.booked_on, t.amount, t.type, t.category_id, t.counterparty, t.text, a.currency FROM transactions t "
            "JOIN accounts a ON a.id=t.account_id WHERE t.booked_on BETWEEN ? AND ? AND " + ledger.VISIBLE,
            ("{}-01-01".format(year), "{}-12-31".format(year), user_id)):
        value = convert(tx["amount"], tx["currency"], tx["booked_on"])
        if value is None:
            continue
        month = int(tx["booked_on"][5:7]) - 1
        target = next((r for r in keyed if classify.keyword_matches(r["pattern"], tx["counterparty"], tx["text"])
                       and (not r["category_id"] or tx["category_id"] in category_sets[r["id"]])), None)
        if tx["id"] in claimed:
            if target is None:
                continue                        # die Rate steht in der Zeile ihres Kredits
            taken.add(tx["id"])                 # eine eigene Zeile mit Stichwort geht vor
        if target is None and tx["category_id"]:
            target = next((r for r in plain if tx["category_id"] in category_sets[r["id"]]), None)
        if target is not None:
            result[target["id"]][month] += value if target["block"] == "income" else -value
        elif tx["type"] in ledger.INCOME:
            loose_in[month] += value
        elif tx["type"] in ("expense", "loan"):
            loose_out[month] -= value
    return result, loose_in, loose_out, taken


def loan_plans(conn, user_id, year, today, rows):
    """Was die aktiven Kredite ins Budget bringen: [{loan, key, block, months [12], payments [(Monat, Betrag, Buchung)], tracked}].

    ``key='loan'``: Rate oder Zins, in jedem Monat ihres Rhythmus, in dem der Kredit läuft – ab seinem Beginn bis zum
    vereinbarten Ende oder, ohne eines, bis er mit dieser Rate abbezahlt wäre. Monatlich ist das eine feste Ausgabe;
    viertel-, halbjährlich oder jährlich eine unregelmässige, für die der Rückstellungstopf vorsorgt. Ein Kredit,
    dessen Stichwort schon eine Budgetzeile des Jahres trägt, fehlt hier: Dann führt ihn diese Zeile.

    ``key='loan_saving'``: bei getrennter Rückzahlung der Sparbetrag für die spätere Rückzahlung, im Block «Sparen»;
    Ist sind die Eingänge auf den Konten, auf denen angespart wird.
    """
    own = {r["pattern"] for r in rows if r["pattern"]}
    plans = []
    for loan in loans.overview(conn, user_id, today):
        if loan["state"] != "open":
            continue
        first = goals.month_no(loan["start_on"])
        last = goals.month_no(loan["end_on"]) if loan["end_on"] else goals.month_no(loan["payoff"] + "-01") if loan["payoff"] else None

        def running(amounts):
            return [amount if first <= year * 12 + m and (last is None or year * 12 + m <= last) else 0
                    for m, amount in enumerate(amounts)]

        if not (loan["pattern"] and loan["pattern"] in own):
            # mit Teilhypotheken ist der Zins nicht in jeder Periode gleich: Teile beginnen und enden
            months = running([loans.due_amount(loan, loan["remaining"], year, m) if due else 0
                              for m, due in enumerate(distribute(1, loan["rhythm"], loan["first_month"]))])
            paid = [(int(r["day"][5:7]) - 1, r["amount"], r["transaction_id"]) for r in loan["rows"] if r["day"][:4] == str(year)]
            if any(months) or (loan["due"] and paid):
                plans.append({"loan": loan, "key": "loan", "block": "fixed" if loan["rhythm"] == "M" else "irregular",
                              "months": months, "payments": paid, "tracked": bool(loan["pattern"])})
        if loan["mode"] == "separate" and loan["saving"]:
            months = running(distribute(loan["saving"], loan["saving_rhythm"], loan["saving_first"]))
            paid = [(int(day[5:7]) - 1, amount, tx_id) for day, amount, tx_id in loan["deposits"] if day[:4] == str(year)]
            if any(months) or paid:
                plans.append({"loan": loan, "key": "loan_saving", "block": "saving", "months": months, "payments": paid,
                              "tracked": bool(loan["saving_accounts"])})
    return plans


# --------------------------------------------------------------------------- #
# Rückstellung für die unregelmässigen Ausgaben
# --------------------------------------------------------------------------- #

def _round_up(amount, currency, to=100):
    step = to * 10 ** money.exponent(currency)
    return -(-amount // step) * step if amount > 0 else 0


def provision(conn, year, irregular):
    """Der Rückstellungstopf übers Jahr.

    twelfth: ein Zwölftel der unregelmässigen Jahresausgaben, auf 100 aufgerundet.
    safe: der kleinste gleichbleibende Betrag, mit dem der Topf in keinem Monat ins Minus fällt.
    Gibt {mode, start, monthly [12], pot [12], lowest, twelfth, safe} zurück.
    """
    row = year_row(conn, year) or {"provision_start": 0, "provision_mode": "twelfth", "provision_amount": 0}
    currency = ledger.base_currency(conn)
    start = row["provision_start"]
    twelfth = _round_up(-(-sum(irregular) // 12), currency)
    need, running = 0, 0
    for month, out in enumerate(irregular, start=1):
        running += out
        need = max(need, -(-(running - start) // month))
    safe = max(_round_up(need, currency), twelfth if sum(irregular) else 0)
    amount = {"twelfth": twelfth, "safe": safe, "manual": row["provision_amount"]}[row["provision_mode"]]
    pot, level = [], start
    for out in irregular:
        level += amount - out
        pot.append(level)
    return {"mode": row["provision_mode"], "start": start, "monthly": [amount] * 12 if sum(irregular) or amount else [0] * 12,
            "pot": pot, "lowest": min(pot) if pot else start, "twelfth": twelfth, "safe": safe, "manual": row["provision_amount"]}


# --------------------------------------------------------------------------- #
# Das ganze Raster
# --------------------------------------------------------------------------- #

def formula(main):
    """Wie der Saldo nach Plan entsteht, als Treppe für die Grafik: die Einnahmen, dann je Block ein Abzug, am Ende
    was bleibt. Je Stufe der Betrag im Jahr und die Lage ihres Balkens in Prozent der Breite."""
    level = sum(sum(b["plan"]) for b in main if b["key"] == "income")
    steps = [{"key": "income", "sign": "", "amount": level, "low": 0, "high": level}]
    for b in main:
        if b["key"] != "income":
            amount = sum(b["plan"])
            steps.append({"key": b["key"], "sign": "−", "amount": amount, "low": level - amount, "high": level})
            level -= amount
    steps.append({"key": "saldo", "sign": "=", "amount": level, "low": min(level, 0), "high": max(level, 0)})
    low, high = min(s["low"] for s in steps), max(s["high"] for s in steps)
    span = (high - low) or 1
    for step in steps:
        step["x"] = round((step["low"] - low) * 100 / span, 2)
        step["w"] = max(round((step["high"] - step["low"]) * 100 / span, 2), 0.4 if step["amount"] else 0)
    return steps


def mark(block, plan, got, tracked, over):
    """Geplant gegen gebucht in einem Monat – was die Seite unter der geplanten Zahl zeigt:

    «ok»: gebucht und im Plan. «over»: mehr hinausgegangen als geplant. «short»: weniger eingenommen als geplant.
    «missing»: geplant, der Monat ist vorbei (``over``) und nichts gebucht – nur bei Zeilen, denen sich Buchungen
    überhaupt zuordnen lassen (``tracked``). Sonst leer. Die Regel für «over» und «short» ist dieselbe, nach der die
    Seite den gebuchten Betrag rot schreibt.
    """
    if not plan:
        return ""
    if got > 0:
        if block == "income":
            return "short" if got < plan else "ok"
        return "over" if got > plan else "ok"
    return "missing" if tracked and over else ""


def grid(conn, user_id, year, today=None, loan_group=""):
    """Alles, was die Budget-Seite zeigt: Blöcke mit Gruppen und Zeilen (Soll und Ist), Rückstellung, Summen, Saldo.
    Die Zeilen der Kredite stehen in der Gruppe «loan_group» ihres Blocks."""
    today = today or date.today().isoformat()
    past = 12 if year < int(today[:4]) else int(today[5:7]) - 1 if year == int(today[:4]) else 0     # abgeschlossene Monate
    rows = lines(conn, year)
    plans = loan_plans(conn, user_id, year, today, rows)
    real, loose_in, loose_out, taken = actuals(conn, user_id, year, rows,
                                               {tx_id for plan in plans for _, _, tx_id in plan["payments"]})
    for row in rows:
        row["actual"] = real[row["id"]]
        row["virtual"] = False
        # «Fehlt» gibt es nur bei Zeilen, denen Buchungen überhaupt zugeordnet werden können (Kategorie oder Stichwort)
        tracked = bool(row["category_id"] or row["pattern"])
        row["marks"] = [mark(row["block"], plan, got, tracked, month < past)
                        for month, (plan, got) in enumerate(zip(row["months"], row["actual"]))]
    # Kredite: Zeilen, die niemand von Hand nachführen muss. Ist ist, was der Kredit sich aus den Buchungen holt. Sie
    # stehen vor der Rechnung des Rückstellungstopfs: Ein Zins, der nur alle drei Monate fällig ist, gehört hinein.
    for plan in plans:
        got = [0] * 12
        for month, amount, tx_id in plan["payments"]:
            if tx_id not in taken:
                got[month] += amount
        rows.append({"id": None, "virtual": True, "key": plan["key"], "block": plan["block"], "grp": loan_group,
                     "name": plan["loan"]["name"], "loan_id": plan["loan"]["id"], "loan_mode": plan["loan"]["mode"],
                     "rhythm": plan["loan"]["rhythm"], "method": "", "pattern": "", "category_id": None,
                     "months": plan["months"], "actual": got,
                     "marks": [mark(plan["block"], due, paid, plan["tracked"], month < past)
                               for month, (due, paid) in enumerate(zip(plan["months"], got))]})
    irregular = [sum(r["months"][m] for r in rows if r["block"] == "irregular") for m in range(12)]
    pot = provision(conn, year, irregular)

    def virtual(key, months):
        return {"id": None, "virtual": True, "key": key, "block": "saving", "grp": "", "name": "", "rhythm": "M", "method": "",
                "pattern": "", "category_id": None, "months": months, "actual": [0] * 12, "marks": [""] * 12}

    extra = [virtual("provision", pot["monthly"]), virtual("goals", goals.monthly_plan(conn, user_id, year)),
             virtual("tax", taxes.monthly_provision(conn, user_id, year, today))]
    rows += [v for v in extra if any(v["months"])]

    blocks = []
    for key in BLOCKS:
        mine = [r for r in rows if r["block"] == key]
        groups, order = {}, []
        for row in mine:
            if row["grp"] not in groups:
                groups[row["grp"]] = []
                order.append(row["grp"])
            groups[row["grp"]].append(row)
        order.sort(key=bool)                         # was keine Gruppe hat, steht immer zuerst
        blocks.append({"key": key, "groups": [{"name": name, "lines": groups[name],
                                               "plan": [sum(r["months"][m] for r in groups[name]) for m in range(12)]}
                                              for name in order],
                       "plan": [sum(r["months"][m] for r in mine) for m in range(12)],
                       "actual": [sum(r["actual"][m] for r in mine) for m in range(12)], "count": len(mine)})
    by_key = {b["key"]: b for b in blocks}
    by_key["income"]["loose"], by_key["variable"]["loose"] = loose_in, loose_out

    def saldo(field, loose=False):
        return [by_key["income"][field][m] + (loose_in[m] if loose else 0) - by_key["tax"][field][m]
                - by_key["saving"][field][m] - by_key["fixed"][field][m] - by_key["variable"][field][m]
                - (loose_out[m] if loose else 0) for m in range(12)]

    # Im Ist gehören auch die Buchungen ohne Budgetzeile zum Bild – und die unregelmässigen Ausgaben, die im Soll
    # aus dem Topf bezahlt werden, hier aber wirklich vom Konto abgehen.
    actual_saldo = [value - by_key["irregular"]["actual"][m] for m, value in enumerate(saldo("actual", loose=True))]
    main = [by_key[key] for key in block_order(conn)]
    return {"year": year, "blocks": blocks, "main": main, "irregular": by_key["irregular"], "formula": formula(main),
            "pot": pot, "plan_saldo": saldo("plan"), "actual_saldo": actual_saldo,
            "past": past, "has_actual": any(any(b["actual"]) for b in blocks) or any(loose_in) or any(loose_out),
            "empty": not any(not r["virtual"] for r in rows)}


def suggest_variable(conn, user_id, year, today=None, months=6):
    """Schlägt Zeilen für variable Ausgaben vor: je Kategorie der Durchschnitt der letzten vollen Monate.

    Berücksichtigt werden Ausgaben, die keine bestehende Zeile des Jahres schon abdeckt. Gibt die Zahl neuer Zeilen zurück.
    """
    today = today or date.today().isoformat()
    end = goals.month_no(today)                     # der laufende Monat zählt nicht mit
    first = end - months
    start_day = "{:04d}-{:02d}-01".format(first // 12, first % 12 + 1)
    end_day = "{:04d}-{:02d}-01".format(end // 12, end % 12 + 1)
    covered = set()
    for row in lines(conn, year):
        if row["category_id"]:
            covered |= set(ledger.category_ids(conn, row["category_id"]))
    convert = fx.Converter(conn, ledger.base_currency(conn))
    totals = {}
    for tx in conn.execute(
            "SELECT t.booked_on, t.amount, t.category_id, a.currency FROM transactions t JOIN accounts a ON a.id=t.account_id "
            "WHERE t.type='expense' AND t.category_id IS NOT NULL AND t.booked_on>=? AND t.booked_on<? AND " + ledger.VISIBLE,
            (start_day, end_day, user_id)):
        if tx["category_id"] not in covered:
            totals[tx["category_id"]] = totals.get(tx["category_id"], 0) - (convert(tx["amount"], tx["currency"], tx["booked_on"]) or 0)
    currency = ledger.base_currency(conn)
    count = 0
    for category_id, total in sorted(totals.items()):
        average = _round_up(total // months, currency, to=10)
        if average <= 0:
            continue
        names = conn.execute("SELECT c.name, g.name FROM categories c LEFT JOIN categories g ON g.id=c.parent_id "
                             "WHERE c.id=? AND c.tenant_id=tenant()", (category_id,)).fetchone()
        save_line(conn, year, {"block": "variable", "grp": names[1] or names[0], "name": names[0], "rhythm": "M",
                               "fill": money.plain(average, currency), "first": "1", "category_id": str(category_id)})
        count += 1
    return count


def summary(conn, user, t):
    """Kennzahlen fürs Dashboard: Soll und Ist des laufenden Monats. Gibt es fürs laufende Jahr kein Budget, steht das
    nächste da, das es gibt (sonst das letzte) – mit dem Saldo des ganzen Jahres."""
    today = date.today()
    base = ledger.base_currency(conn)
    if year_row(conn, today.year):
        data = grid(conn, user["id"], today.year)
        if data["empty"]:
            return []
        month = today.month - 1
        return [(t("bud.dash_plan"), money.fmt(data["plan_saldo"][month], base, plus=True)),
                (t("bud.dash_actual"), money.fmt(data["actual_saldo"][month], base, plus=True)),
                (t("bud.dash_pot"), money.fmt(data["pot"]["pot"][month], base))]
    other = sorted(years(conn))
    if not other:
        return []
    year = next((y for y in other if y > today.year), other[-1])
    data = grid(conn, user["id"], year)
    if data["empty"]:
        return []
    total = sum(data["plan_saldo"])
    return [(t("bud.dash_year_plan", year=year), money.fmt(total, base, plus=True)),
            (t("bud.dash_year_avg"), money.fmt(round(total / 12), base, plus=True)),
            (t("bud.dash_year_pot", year=year), money.fmt(data["pot"]["pot"][-1], base))]
