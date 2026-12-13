"""Mandanten: abgeschlossene Haushaltsbücher in einer Installation – eine Familie, eine Person, ein Verein.

Jeder Mandant hat eigene Konten, Kategorien, Regeln, Budgets, Sparziele, Kredite, Depots, Steuern, Importe und
Einstellungen. Benutzer werden Mandanten zugeteilt und haben ihre Rechte je Mandant; wer in mehreren ist, wechselt
oben in der Kopfzeile. Administratoren des Systems verwalten alle Mandanten und sind in jedem zu Hause.

In welchem Mandanten gerade gearbeitet wird, steht in ``db.tenant()``. Hier stehen die Abfragen, die über Mandanten
hinweg gehen – sie nennen den Mandanten deshalb ausdrücklich als Wert, nicht über ``tenant()``.
"""
from . import classify, db, modules, money, seed
from .ledger import Invalid

NAME_MAX = 60
# Rolle eines Mitglieds: member, oder admin = Mandant-Admin. Er darf in allen Modulen seines Mandanten schreiben und
# verwaltet dessen Mitglieder, ihre Rechte und seine Einstellungen. Benutzerkonten (anlegen, Passwort, sperren,
# löschen) und die Mandanten selbst bleiben Sache der Administratoren des Systems.
ROLES = ("member", "admin")
# Was einem Mandanten gehört und ihn am Löschen hindert: Tabelle -> Schlüssel der Sprachdateien
CONTENT = {"accounts": "tenant.has_accounts", "portfolios": "tenant.has_portfolios", "loans": "tenant.has_loans",
           "goals": "tenant.has_goals", "imports": "tenant.has_imports", "budget_years": "tenant.has_budgets",
           "tax_years": "tenant.has_taxes"}


def all_(conn):
    """Alle Mandanten mit der Zahl ihrer Mitglieder und Konten: [{id, name, n_users, n_accounts, created_at}]."""
    return db.all_(conn, "SELECT m.*, (SELECT COUNT(*) FROM tenant_users u WHERE u.tenant_id=m.id) AS n_users, "
                         "(SELECT COUNT(*) FROM accounts a WHERE a.tenant_id=m.id) AS n_accounts "
                         "FROM tenants m ORDER BY m.name COLLATE NOCASE, m.id")


def get(conn, tenant_id):
    return db.one(conn, "SELECT * FROM tenants WHERE id=?", (tenant_id,))


def of_user(conn, user):
    """Die Mandanten, in denen der Benutzer arbeiten kann: [{id, name, role}] – ein Administrator des Systems in
    allen, und in allen mit der Rolle «admin»."""
    if user["role"] == "admin":
        return db.all_(conn, "SELECT id, name, 'admin' AS role FROM tenants ORDER BY name COLLATE NOCASE, id")
    return db.all_(conn, "SELECT m.id, m.name, u.role FROM tenants m JOIN tenant_users u ON u.tenant_id=m.id WHERE u.user_id=? "
                         "ORDER BY m.name COLLATE NOCASE, m.id", (user["id"],))


def pick(mine, *wanted):
    """Der Mandant, in dem der Benutzer landet: der erste gewünschte, den er hat – sonst sein ältester."""
    for tenant_id in wanted:
        for row in mine:
            if tenant_id and row["id"] == tenant_id:
                return row
    return min(mine, key=lambda row: row["id"]) if mine else None


def remember(conn, user_id, tenant_id):
    """Merkt sich, wo der Benutzer zuletzt gearbeitet hat: Dort beginnt er nach der nächsten Anmeldung."""
    conn.execute("UPDATE users SET tenant_id=? WHERE id=?", (tenant_id, user_id))


def _name(conn, name, tenant_id=0):
    name = " ".join(str(name or "").split())[:NAME_MAX].strip()
    if not name:
        raise Invalid("tenant.err_name")
    if conn.execute("SELECT 1 FROM tenants WHERE name=? AND id<>?", (name, tenant_id)).fetchone():
        raise Invalid("tenant.err_exists", name=name)
    return name


def copy_categories(conn, source, target):
    """Übernimmt die Kategorien eines Mandanten in einen anderen, dazu die allgemeinen Regeln (ohne die Vorschläge
    und ohne die Regeln einzelner Konten). Gibt {alte Nummer: neue Nummer} der Kategorien zurück."""
    new = {}
    for row in conn.execute("SELECT id, parent_id, name, sort FROM categories WHERE tenant_id=? ORDER BY parent_id IS NOT NULL, id",
                            (source,)).fetchall():
        new[row["id"]] = conn.execute("INSERT INTO categories (tenant_id, parent_id, name, sort) VALUES (?,?,?,?)",
                                      (target, new.get(row["parent_id"]), row["name"], row["sort"])).lastrowid
    for rule in conn.execute("SELECT pattern, mode, type, category_id, source FROM rules WHERE tenant_id=? AND account_id IS NULL "
                             "AND state='active' ORDER BY id", (source,)).fetchall():
        if rule["category_id"] is None or rule["category_id"] in new:
            conn.execute("INSERT INTO rules (tenant_id, pattern, mode, type, category_id, source) VALUES (?,?,?,?,?,?)",
                         (target, rule["pattern"], rule["mode"], rule["type"], new.get(rule["category_id"]), rule["source"]))
    return new


def create(conn, name, categories="default", lang=None, base_currency=None):
    """Legt einen Mandanten an und gibt seine Nummer zurück.

    ``categories``: «default» (die Vorgabe in der Sprache ``lang``), die Nummer eines Mandanten (seine Kategorien und
    allgemeinen Regeln übernehmen) oder «none». Die Leitwährung kommt aus ``base_currency`` – sonst vom Mandanten,
    dessen Kategorien übernommen werden, sonst von dem, in dem gerade gearbeitet wird.
    """
    name = _name(conn, name)
    source = get(conn, categories) if isinstance(categories, int) else None
    if isinstance(categories, int) and not source:
        raise Invalid("tenant.err_source")
    tenant_id = conn.execute("INSERT INTO tenants (name) VALUES (?)", (name,)).lastrowid
    like = source["id"] if source else db._tenant.get()
    inherited = conn.execute("SELECT key, value FROM tenant_settings WHERE tenant_id=?", (like or 0,)).fetchall()
    values = {row["key"]: row["value"] for row in inherited}
    if base_currency not in money.CURRENCIES:
        base_currency = values.get("base_currency", "CHF")
    tax = ""
    if source:
        new = copy_categories(conn, source["id"], tenant_id)
        old_tax = values.get("tax_category", "")
        tax = new.get(int(old_tax)) if old_tax.isdigit() else ""
    elif categories == "default":
        tax = seed.tenant_categories(conn, tenant_id, lang)
    conn.executemany("INSERT INTO tenant_settings (tenant_id, key, value) VALUES (?,?,?)",
                     [(tenant_id, "base_currency", base_currency), (tenant_id, "tax_category", str(tax or ""))])
    return tenant_id


def rename(conn, tenant_id, name):
    conn.execute("UPDATE tenants SET name=? WHERE id=?", (_name(conn, name, tenant_id), tenant_id))


def content(conn, tenant_id):
    """Was dem Mandanten gehört und mit ihm verloren ginge: {Tabelle: Anzahl}, nur was es gibt."""
    found = {}
    for table in CONTENT:
        count = conn.execute("SELECT COUNT(*) FROM {} WHERE tenant_id=?".format(table), (tenant_id,)).fetchone()[0]
        if count:
            found[table] = count
    return found


def delete(conn, tenant_id):
    """Löscht einen leeren Mandanten: Kategorien, Regeln, Einstellungen und Zuteilungen gehen mit. Solange ihm Konten,
    Depots, Kredite, Sparziele, Importe, Budgets oder Steuerjahre gehören, wird er nicht gelöscht – das räumt der
    Benutzer zuerst selbst weg. Den letzten Mandanten gibt es immer."""
    if conn.execute("SELECT COUNT(*) FROM tenants").fetchone()[0] <= 1:
        raise Invalid("tenant.err_last")
    found = content(conn, tenant_id)
    if found:
        raise Invalid("tenant.err_not_empty")
    conn.execute("DELETE FROM rules WHERE tenant_id=?", (tenant_id,))
    conn.execute("DELETE FROM categories WHERE tenant_id=?", (tenant_id,))
    conn.execute("UPDATE users SET tenant_id=NULL WHERE tenant_id=?", (tenant_id,))
    conn.execute("DELETE FROM tenants WHERE id=?", (tenant_id,))      # Zuteilungen, Rechte, Einstellungen: ON DELETE CASCADE


# --------------------------------------------------------------------------- #
# Verbundene Mandanten: Zwischen ihnen erkennt Fünfliber Überträge
# --------------------------------------------------------------------------- #

def links(conn, tenant_id):
    """Die Mandanten, mit denen dieser verbunden ist: [{id, name}] – nur solche, die es gibt."""
    row = conn.execute("SELECT value FROM tenant_settings WHERE tenant_id=? AND key=?", (tenant_id, classify.LINKS)).fetchone()
    ids = sorted({int(part) for part in (row[0] if row else "").split(",") if part.isdigit()} - {tenant_id})
    if not ids:
        return []
    return db.all_(conn, "SELECT id, name FROM tenants WHERE id IN ({}) ORDER BY name COLLATE NOCASE, id".format(
        ",".join("?" * len(ids))), ids)


def _store_links(conn, tenant_id, ids):
    conn.execute("INSERT OR REPLACE INTO tenant_settings (tenant_id, key, value) VALUES (?,?,?)",
                 (tenant_id, classify.LINKS, ",".join(str(i) for i in sorted(ids))))


def set_links(conn, tenant_id, wanted, manageable):
    """Setzt, mit welchen Mandanten dieser verbunden ist. Eine Verbindung gilt in beide Richtungen.

    Neu verbinden kann man nur mit Mandanten, die man selbst verwaltet (``manageable``); eine bestehende Verbindung
    lösen kann jede der beiden Seiten. Gibt die Nummern zurück, mit denen der Mandant danach verbunden ist."""
    current = {row["id"] for row in links(conn, tenant_id)}
    after = {i for i in set(wanted) if i != tenant_id and (i in current or i in set(manageable)) and get(conn, i)}
    for other in current | after:
        theirs = {row["id"] for row in links(conn, other)}
        _store_links(conn, other, theirs | {tenant_id} if other in after else theirs - {tenant_id})
    _store_links(conn, tenant_id, after)
    return after


# --------------------------------------------------------------------------- #
# Zuteilung der Benutzer
# --------------------------------------------------------------------------- #

def members(conn, tenant_id):
    """Die Mitglieder eines Mandanten: [{id, username, display_name, role, active, n_rights}]"""
    return db.all_(conn,
                   "SELECT u.id, u.username, u.display_name, u.active, m.role, (SELECT COUNT(*) FROM user_rights r "
                   "WHERE r.tenant_id=m.tenant_id AND r.user_id=u.id) AS n_rights FROM tenant_users m JOIN users u ON u.id=m.user_id "
                   "WHERE m.tenant_id=? ORDER BY COALESCE(NULLIF(u.display_name, ''), u.username) COLLATE NOCASE", (tenant_id,))


def member(conn, tenant_id, user_id):
    """Ein Mitglied des Mandanten mit seinen Rechten je Modul – oder None, wenn die Person dort nicht arbeitet."""
    row = db.one(conn, "SELECT u.id, u.username, u.display_name, u.active, m.role FROM tenant_users m JOIN users u ON u.id=m.user_id "
                       "WHERE m.tenant_id=? AND m.user_id=?", (tenant_id, user_id))
    if row:
        row["rights"] = {r["module"]: r["level"] for r in conn.execute(
            "SELECT module, level FROM user_rights WHERE tenant_id=? AND user_id=?", (tenant_id, user_id))}
    return row


def add_member(conn, tenant_id, username):
    """Nimmt eine Person, die schon ein Benutzerkonto hat, in den Mandanten auf – vorerst ohne Rechte. Gefunden wird
    sie über ihren genauen Benutzernamen: Ein Mandant-Admin sieht keine Liste aller Benutzer der Installation."""
    username = str(username or "").strip()
    row = db.one(conn, "SELECT id, username, role FROM users WHERE username=? AND active=1", (username,)) if username else None
    if not row:
        raise Invalid("tenant.err_no_user", name=username or "–")
    if conn.execute("SELECT 1 FROM tenant_users WHERE tenant_id=? AND user_id=?", (tenant_id, row["id"])).fetchone():
        raise Invalid("tenant.err_already", name=row["username"])
    conn.execute("INSERT INTO tenant_users (tenant_id, user_id) VALUES (?,?)", (tenant_id, row["id"]))
    return row


def memberships(conn, user_id):
    """Wo ein Benutzer Mitglied ist und was er dort darf: {Mandant: {role, rights: {Modul: Recht}}}"""
    found = {row["tenant_id"]: {"role": row["role"], "rights": {}}
             for row in conn.execute("SELECT tenant_id, role FROM tenant_users WHERE user_id=?", (user_id,))}
    for row in conn.execute("SELECT tenant_id, module, level FROM user_rights WHERE user_id=?", (user_id,)):
        if row["tenant_id"] in found:
            found[row["tenant_id"]]["rights"][row["module"]] = row["level"]
    return found


def set_membership(conn, user_id, tenant_id, member, rights=None, role=None):
    """Teilt einen Benutzer einem Mandanten zu (mit seinen Rechten je Modul und seiner Rolle) oder nimmt ihn heraus.
    Ohne ``role`` bleibt die Rolle, wie sie ist. Die Rechte je Modul bleiben auch bei einem Mandant-Admin
    gespeichert: Sie gelten wieder, sobald er die Rolle abgibt."""
    if not get(conn, tenant_id):
        return
    if not member:
        conn.execute("DELETE FROM user_rights WHERE user_id=? AND tenant_id=?", (user_id, tenant_id))
        conn.execute("DELETE FROM tenant_users WHERE user_id=? AND tenant_id=?", (user_id, tenant_id))
        return
    conn.execute("INSERT OR IGNORE INTO tenant_users (tenant_id, user_id) VALUES (?,?)", (tenant_id, user_id))
    if role in ROLES:
        conn.execute("UPDATE tenant_users SET role=? WHERE tenant_id=? AND user_id=?", (role, tenant_id, user_id))
    modules.set_rights(conn, user_id, tenant_id, rights or {})


# --------------------------------------------------------------------------- #
# Ein Konto in einen anderen Mandanten verschieben
# --------------------------------------------------------------------------- #

def _family(conn, account_id, source):
    """Das Hauptkonto ``account_id`` des Mandanten ``source`` mit seinen Unterkonten: [Zeilen], das Hauptkonto zuerst."""
    head = conn.execute("SELECT id, name, parent_id FROM accounts WHERE id=? AND tenant_id=?", (account_id, source)).fetchone()
    if not head:
        raise Invalid("tenant.move_gone")
    if head["parent_id"]:
        raise Invalid("tenant.move_sub")
    return [head] + conn.execute("SELECT id, name, parent_id FROM accounts WHERE parent_id=? AND tenant_id=? ORDER BY id",
                                 (account_id, source)).fetchall()


def move_preview(conn, account_id, source):
    """Was mit einem Konto wandert und was dabei gelöst wird – für die Rückfrage vor dem Verschieben.

    {accounts, transactions, imports, rules: wandern mit; goals, loans, savings, portfolios, taxes: bleiben im
    alten Mandanten und verlieren ihre Verbindung zum Konto}
    """
    ids = [row["id"] for row in _family(conn, account_id, source)]
    marks = ",".join("?" * len(ids))
    own = "(SELECT t.id FROM transactions t WHERE t.account_id IN ({}))".format(marks)

    def count(sql, *before):
        return conn.execute(sql, list(before) + ids).fetchone()[0]
    return {
        "accounts": len(ids),
        "transactions": count("SELECT COUNT(*) FROM transactions WHERE account_id IN ({})".format(marks)),
        "imports": count("SELECT COUNT(*) FROM imports WHERE tenant_id=? AND account_id IN ({})".format(marks), source),
        "rules": count("SELECT COUNT(*) FROM rules WHERE tenant_id=? AND account_id IN ({})".format(marks), source),
        "goals": count("SELECT COUNT(*) FROM goals WHERE tenant_id=? AND account_id IN ({})".format(marks), source),
        "loans": count("SELECT COUNT(*) FROM loans WHERE tenant_id=? AND account_id IN ({})".format(marks), source),
        "savings": count("SELECT COUNT(DISTINCT s.loan_id) FROM loan_savings s JOIN loans l ON l.id=s.loan_id AND l.tenant_id=? "
                         "WHERE s.account_id IN ({})".format(marks), source),
        "portfolios": count("SELECT COUNT(*) FROM portfolios WHERE tenant_id=? AND account_id IN ({})".format(marks), source),
        "taxes": count("SELECT COUNT(*) FROM tax_payments WHERE tenant_id=? AND transaction_id IN {}".format(own), source),
    }


def move_account(conn, account_id, source, target):
    """Verschiebt ein Hauptkonto samt Unterkonten aus dem Mandanten ``source`` in den Mandanten ``target``.

    Es wandern mit: die Buchungen, die Importe und die Regeln, die nur für diese Konten gelten. Die Kategorien der
    Buchungen und Regeln werden im Ziel über ihren Namen gesucht (Gruppe und Kategorie); was dort fehlt, wird
    angelegt. Ein Übertrag bleibt ein Übertrag – seine Gegenbuchung liegt danach im anderen Mandanten, und wo als
    Gegenpartei nur der Name des anderen Kontos stand, bleibt sie leer.

    Im alten Mandanten bleibt, was mehr ist als das Konto, und verliert seine Verbindung dazu: Sparziele und Kredite
    am Konto, Kredite, für die darauf angespart wird, Depots mit dem Konto als Verrechnungskonto (samt dem Vermerk,
    welche Käufe schon übernommen sind) und Steuerzahlungen, die aus einer Buchung des Kontos stammen.

    Gibt zurück, was geschehen ist: die Zahlen aus ``move_preview`` und dazu ``categories``, die Zahl der im Ziel neu
    angelegten Kategorien.
    """
    if target == source or not get(conn, target):
        raise Invalid("tenant.move_target")
    done = move_preview(conn, account_id, source)
    ids = [row["id"] for row in _family(conn, account_id, source)]
    marks = ",".join("?" * len(ids))
    run = conn.execute

    # Kategorien: die gebrauchten im Ziel suchen oder anlegen
    mine = {row["id"]: row for row in run("SELECT id, parent_id, name FROM categories WHERE tenant_id=?", (source,))}
    theirs = {(row["parent_id"], row["name"].casefold()): row["id"]
              for row in run("SELECT id, parent_id, name FROM categories WHERE tenant_id=? ORDER BY id DESC", (target,))}
    new, created = {}, []

    def mapped(category_id):
        if category_id not in new:
            row = mine.get(category_id)
            if row is None:
                return None
            parent = mapped(row["parent_id"]) if row["parent_id"] else None
            key = (parent, row["name"].casefold())
            if key not in theirs:
                last = run("SELECT COALESCE(MAX(sort), 0) FROM categories WHERE tenant_id=? AND parent_id IS ?", (target, parent)).fetchone()[0]
                theirs[key] = run("INSERT INTO categories (tenant_id, parent_id, name, sort) VALUES (?,?,?,?)",
                                  (target, parent, row["name"], last + 1)).lastrowid
                created.append(theirs[key])
            new[category_id] = theirs[key]
        return new[category_id]

    used = [row[0] for row in run(
        "SELECT category_id FROM transactions WHERE category_id IS NOT NULL AND account_id IN ({0}) UNION "
        "SELECT category_id FROM rules WHERE category_id IS NOT NULL AND tenant_id=? AND account_id IN ({0})".format(marks),
        ids + [source] + ids)]
    for category_id in sorted(used):
        there = mapped(category_id)
        run("UPDATE transactions SET category_id=? WHERE category_id=? AND account_id IN ({})".format(marks), [there, category_id] + ids)
        run("UPDATE rules SET category_id=? WHERE category_id=? AND tenant_id=? AND account_id IN ({})".format(marks),
            [there, category_id, source] + ids)

    # was im alten Mandanten bleibt, verliert seine Verbindung zum Konto
    own = "(SELECT t.id FROM transactions t WHERE t.account_id IN ({}))".format(marks)
    for table in ("goals", "loans", "portfolios"):
        run("UPDATE {} SET account_id=NULL WHERE tenant_id=? AND account_id IN ({})".format(table, marks), [source] + ids)
    run("DELETE FROM loan_savings WHERE account_id IN ({}) AND loan_id IN (SELECT l.id FROM loans l WHERE l.tenant_id=?)".format(marks),
        ids + [source])
    run("DELETE FROM cash_trades WHERE transaction_id IN {}".format(own), ids)
    run("UPDATE tax_payments SET transaction_id=NULL WHERE tenant_id=? AND transaction_id IN {}".format(own), [source] + ids)

    # Überträge über die neue Grenze: Wo als Gegenpartei nur der Name des anderen Kontos steht (so füllt ihn das
    # Formular), fällt er weg – der Name eines Kontos geht nicht über die Grenze zweier Mandanten
    run("UPDATE transactions SET counterparty='' WHERE peer_id IS NOT NULL AND counterparty<>'' AND counterparty="
        "(SELECT a.name FROM transactions p JOIN accounts a ON a.id=p.account_id WHERE p.id=transactions.peer_id) AND "
        "((account_id IN ({0}) AND {1} NOT IN ({0})) OR (account_id NOT IN ({0}) AND {1} IN ({0})))".format(
            marks, "(SELECT p.account_id FROM transactions p WHERE p.id=transactions.peer_id)"), ids * 4)

    # das Konto selbst und was nur ihm gehört
    for table, key in (("rules", "account_id"), ("imports", "account_id"), ("accounts", "id")):
        run("UPDATE {} SET tenant_id=? WHERE tenant_id=? AND {} IN ({})".format(table, key, marks), [target, source] + ids)
    return dict(done, categories=len(created))
