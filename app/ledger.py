"""Haushaltsbuch: Konten, Kategorien, Buchungen und die Zahlen daraus."""
import secrets
from datetime import date

from . import db, fx, money

# Die mitgelieferten Kontoarten. Welche Arten es gibt, steht in der Datenbank (account_kinds) und lässt sich in
# den Einstellungen ändern; für diese hier liefern die Sprachdateien den Namen, solange niemand sie umbenennt.
KINDS = ["bank", "savings", "pillar3a", "card", "cash", "other"]
KIND_NAME_MAX = 40
# Art einer Buchung. In die Summen der Einnahmen und Ausgaben zählen Gehalt, sonstige Einnahme, Ausgabe und
# Kredit (Raten als Ausgabe, eine Auszahlung als Einnahme). Überträge und Geldanlagen verschieben Geld nur.
TYPES = ["expense", "salary", "income", "transfer", "loan", "investment"]
INCOME = ("salary", "income")
PAGE = 100


class Invalid(ValueError):
    """Eingabe abgewiesen; ``key`` ist ein Schlüssel der Sprachdateien."""

    def __init__(self, key, **kw):
        super().__init__(key)
        self.key, self.kw = key, kw


def valid_day(value, required=True):
    value = (value or "").strip()
    if not value and not required:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise Invalid("hh.date_invalid")


def base_currency(conn):
    """Die Leitwährung des Mandanten, in dem gearbeitet wird."""
    return db.setting(conn, "base_currency", "CHF")


# --------------------------------------------------------------------------- #
# Konten
# --------------------------------------------------------------------------- #

# Wer ein Konto sieht: nur, wer im Mandanten des Kontos arbeitet – dort die gemeinsamen Konten alle mit Recht am
# Modul, private nur die eingetragenen Personen. Die Rolle Administrator ändert daran nichts. Jede Abfrage über
# Konten oder Buchungen trägt diese Bedingung (der Platzhalter ist die Nummer des Benutzers; die Konten-Tabelle
# heisst in der Abfrage «a»).
VISIBLE = ("(a.tenant_id=tenant() AND (a.private=0 OR EXISTS (SELECT 1 FROM account_users au WHERE au.account_id=a.id "
           "AND au.user_id=?)))")
# Für Abläufe ohne Benutzer (Regeln anwenden, Überträge erkennen): die Buchungen des Mandanten; die Tabelle der
# Buchungen heisst in der Abfrage «t».
OWN_TX = "t.account_id IN (SELECT o.id FROM accounts o WHERE o.tenant_id=tenant())"

_ACCOUNTS = """
SELECT a.*,
       a.opening_balance + COALESCE((SELECT SUM(t.amount) FROM transactions t WHERE t.account_id=a.id), 0) AS balance,
       (SELECT COUNT(*) FROM transactions t WHERE t.account_id=a.id) AS n_tx,
       COALESCE(k.name, '') AS kind_name
FROM accounts a LEFT JOIN account_kinds k ON k.key=a.kind
WHERE """ + VISIBLE


def accounts(conn, user_id):
    """Die Konten, die der Benutzer sieht – Unterkonten gleich unter ihrem Hauptkonto.

    Jedes Konto trägt ``sub`` (hängt unter einem sichtbaren Hauptkonto), ``parent_name`` und ``n_subs``.
    """
    # nach der Reihenfolge der Kontoarten; Konten, deren Art gelöscht ist, am Schluss
    order = " ORDER BY a.closed, k.sort IS NULL, k.sort, k.rowid, a.name COLLATE NOCASE"
    rows = [dict(r, sub=False, parent_name="", n_subs=0) for r in conn.execute(_ACCOUNTS + order, (user_id,))]
    by_id = {r["id"]: r for r in rows}
    children = {}
    for row in rows:
        head = by_id.get(row["parent_id"])
        if head is not None and head["parent_id"] is None:
            row.update(sub=True, parent_name=head["name"])
            children.setdefault(head["id"], []).append(row)
    result = []
    for row in rows:
        if not row["sub"]:
            row["n_subs"] = len(children.get(row["id"], ()))
            result.append(row)
            result += children.get(row["id"], [])
    return result


def heads(conn, user_id, account_id=None):
    """Konten, unter die sich ein Unterkonto hängen lässt: sichtbar, offen, selbst kein Unterkonto.

    Leer für ein Konto, das selbst Unterkonten hat – es gibt nur eine Ebene.
    """
    rows = accounts(conn, user_id)
    if account_id and any(r["parent_id"] == account_id for r in rows):
        return []
    return [r for r in rows if r["parent_id"] is None and not r["closed"] and r["id"] != account_id]


def family(conn, acc, user_id):
    """Zu einem Konto: (Hauptkonto oder None, Unterkonten). Nur was der Benutzer sieht."""
    rows = accounts(conn, user_id)
    head = next((r for r in rows if r["id"] == acc["parent_id"]), None) if acc["parent_id"] else None
    return head, [r for r in rows if r["parent_id"] == acc["id"]]


def _inherit(conn, account_id, head):
    """Ein Unterkonto übernimmt vom Hauptkonto, was für alle gilt: Institut, IBAN, Eigentümer und wer es sieht."""
    conn.execute("UPDATE accounts SET institution=?, iban=?, holder=?, private=? WHERE id=? AND tenant_id=tenant()",
                 (head["institution"], head["iban"], head["holder"], head["private"], account_id))
    conn.execute("DELETE FROM account_users WHERE account_id=?", (account_id,))
    conn.execute("INSERT INTO account_users (account_id, user_id) SELECT ?, user_id FROM account_users WHERE account_id=?",
                 (account_id, head["id"]))


def add_sub_account(conn, head, user_id, name, currency, kind=None):
    """Legt unter einem Hauptkonto ein Unterkonto an und gibt seine Nummer zurück."""
    if head["parent_id"] is not None or head["closed"]:
        raise Invalid("hh.parent_invalid")
    if currency not in money.CURRENCIES:
        raise Invalid("hh.currency_invalid")
    account_id = conn.execute("INSERT INTO accounts (tenant_id, name, kind, currency, parent_id) VALUES (tenant(),?,?,?,?)",
                              (name.strip()[:80], kind or head["kind"], currency, head["id"])).lastrowid
    _inherit(conn, account_id, head)
    return account_id


# --------------------------------------------------------------------------- #
# Kontoarten
# --------------------------------------------------------------------------- #

def kinds(conn):
    """Die Kontoarten in ihrer Reihenfolge: [{key, name, sort, builtin}]. ``name`` leer heisst: Name aus den Sprachdateien."""
    return [dict(r, builtin=r["key"] in KINDS) for r in conn.execute("SELECT key, name, sort FROM account_kinds ORDER BY sort, rowid")]


def kind_label(key, name, t):
    """Name einer Kontoart zur Anzeige. Eine gelöschte Art hat keinen: Das Konto steht dann ohne Art da."""
    if name:
        return name
    return t("kind." + key) if key in KINDS else "–"


def _kind_name(conn, name, key=None):
    name = " ".join(str(name or "").split())[:KIND_NAME_MAX].strip()
    if name and conn.execute("SELECT 1 FROM account_kinds WHERE name=? COLLATE NOCASE AND key IS NOT ?", (name, key)).fetchone():
        raise Invalid("settings.kind_err_exists", name=name)
    return name


def add_kind(conn, name):
    name = _kind_name(conn, name)
    if not name:
        raise Invalid("settings.kind_err_name")
    # Der Schlüssel ist zufällig, nie eine wiederverwendete Nummer: Konten einer gelöschten Art sollen nicht
    # unbemerkt zu einer später angelegten gehören.
    key = "k" + secrets.token_hex(4)
    last = conn.execute("SELECT COALESCE(MAX(sort), 0) FROM account_kinds").fetchone()[0]
    conn.execute("INSERT INTO account_kinds (key, name, sort) VALUES (?,?,?)", (key, name, last + 1))
    return key


def rename_kind(conn, key, name, default=""):
    """Benennt eine Art um. Bei einer mitgelieferten stellt ein leerer Name – oder ``default``, ihr Name in der
    Sprache des Benutzers – den Namen aus den Sprachdateien wieder her."""
    name = _kind_name(conn, name, key)
    if key in KINDS and name == default:
        name = ""
    if not name and key not in KINDS:
        raise Invalid("settings.kind_err_name")
    conn.execute("UPDATE account_kinds SET name=? WHERE key=?", (name, key))


def delete_kind(conn, key):
    """Löscht eine Art. Konten dieser Art bleiben und stehen danach ohne Art da (auch private Konten anderer –
    darum wird weder gezählt noch abgewiesen: Die Zahl verriete, dass es sie gibt)."""
    if conn.execute("SELECT COUNT(*) FROM account_kinds").fetchone()[0] <= 1:
        raise Invalid("settings.kind_err_last")
    conn.execute("DELETE FROM account_kinds WHERE key=?", (key,))


def move_kind(conn, key, step):
    """Schiebt eine Art in der Reihenfolge um einen Platz nach oben (-1) oder unten (+1)."""
    keys = [k["key"] for k in kinds(conn)]
    if key not in keys:
        return
    at = keys.index(key)
    to = at + (1 if step > 0 else -1)
    if 0 <= to < len(keys):
        keys[at], keys[to] = keys[to], keys[at]
    conn.executemany("UPDATE account_kinds SET sort=? WHERE key=?", [(n, k) for n, k in enumerate(keys, start=1)])


def clean_holder(text):
    """Eigentümer eines Kontos, wie er gespeichert wird: ohne doppelte Leerzeichen, höchstens 80 Zeichen."""
    return " ".join(str(text or "").split())[:80].strip()


def holders(conn, user_id):
    """Die Eigentümer, die auf den sichtbaren Konten schon vorkommen – als Vorschläge im Formular."""
    return [r[0] for r in conn.execute("SELECT DISTINCT a.holder FROM accounts a WHERE a.holder<>'' AND " + VISIBLE
                                       + " ORDER BY a.holder COLLATE NOCASE", (user_id,))]


def account(conn, account_id, user_id):
    """Das Konto, wenn es das gibt und der Benutzer es sieht; sonst None."""
    row = conn.execute(_ACCOUNTS + " AND a.id=?", (user_id, account_id)).fetchone()
    return dict(row) if row else None


def owner_candidates(conn):
    """Wer ein privates Konto sehen kann: aktive Benutzer mit Recht am Haushaltsbuch dieses Mandanten."""
    return [dict(r) for r in conn.execute(
        "SELECT u.id, u.username, u.display_name FROM users u WHERE u.active=1 AND (u.role='admin' OR EXISTS "
        "(SELECT 1 FROM tenant_users m WHERE m.user_id=u.id AND m.tenant_id=tenant() AND m.role='admin') OR EXISTS "
        "(SELECT 1 FROM user_rights r WHERE r.user_id=u.id AND r.tenant_id=tenant() AND r.module='haushalt')) "
        "ORDER BY COALESCE(NULLIF(u.display_name, ''), u.username) COLLATE NOCASE")]


def owners(conn, account_id):
    """Die Personen eines privaten Kontos: [{id, username, display_name}]"""
    return [dict(r) for r in conn.execute(
        "SELECT u.id, u.username, u.display_name FROM account_users au JOIN users u ON u.id=au.user_id "
        "WHERE au.account_id=? ORDER BY COALESCE(NULLIF(u.display_name, ''), u.username) COLLATE NOCASE",
        (account_id,))]


def sole_owner_count(conn, user_id):
    """Zahl der privaten Konten, die nur dieser Benutzer sieht – in allen Mandanten. Mit seinem Konto wären sie für
    alle verloren."""
    return conn.execute(
        "SELECT COUNT(*) FROM accounts a WHERE a.private=1 "
        "AND EXISTS (SELECT 1 FROM account_users au WHERE au.account_id=a.id AND au.user_id=?) "
        "AND NOT EXISTS (SELECT 1 FROM account_users au WHERE au.account_id=a.id AND au.user_id<>?)",
        (user_id, user_id)).fetchone()[0]


def _set_owners(conn, account_id, private, user_id, wanted):
    """Trägt die Personen eines privaten Kontos ein. Wer das Konto ändert, gehört immer dazu."""
    allowed = {c["id"] for c in owner_candidates(conn)} | {o["id"] for o in owners(conn, account_id)}
    conn.execute("DELETE FROM account_users WHERE account_id=?", (account_id,))
    if private:
        for uid in ({u for u in wanted if u in allowed} | {user_id}):
            conn.execute("INSERT INTO account_users (account_id, user_id) VALUES (?,?)", (account_id, uid))


def save_account(conn, form, user_id, account_id=None, owner_ids=()):
    """Legt ein Konto an oder ändert es. ``form`` sind die Felder des Formulars als Text."""
    name = (form.get("name") or "").strip()[:80]
    if not name:
        raise Invalid("hh.name_required")
    currency = form.get("currency")
    existing = account(conn, account_id, user_id) if account_id else None
    known = [k["key"] for k in kinds(conn)]
    kind = form.get("kind")
    if kind not in known and not (existing and kind == existing["kind"]):     # eine gelöschte Art darf bleiben
        kind = existing["kind"] if existing else known[0]
    private = 1 if form.get("sharing") == "private" else 0
    # Unterkonto: Das Hauptkonto muss sichtbar und selbst kein Unterkonto sein, und wer Unterkonten hat, bleibt Hauptkonto
    parent_id = _int(form.get("parent_id"))
    head = None
    if parent_id:
        head = next((h for h in heads(conn, user_id, account_id) if h["id"] == parent_id), None)
        if head is None and not (existing and existing["parent_id"] == parent_id):
            raise Invalid("hh.parent_invalid")
        head = head or account(conn, parent_id, user_id)      # ein geschlossenes Hauptkonto bleibt es
    if existing and existing["n_tx"]:
        currency = existing["currency"]     # mit Buchungen bleibt die Währung, wie sie ist
    if currency not in money.CURRENCIES:
        raise Invalid("hh.currency_invalid")
    try:
        opening = money.parse(form.get("opening_balance") or "0", currency)
    except ValueError:
        raise Invalid("hh.amount_invalid", value=form.get("opening_balance"))
    values = (name, kind, currency, (form.get("institution") or "").strip()[:80],
              (form.get("iban") or "").strip()[:40], opening, valid_day(form.get("opening_date"), required=False),
              (form.get("note") or "").strip()[:500], 1 if form.get("closed") == "1" else 0, private,
              clean_holder(form.get("holder")))
    if existing:
        conn.execute("UPDATE accounts SET name=?, kind=?, currency=?, institution=?, iban=?, opening_balance=?, "
                     "opening_date=?, note=?, closed=?, private=?, holder=? WHERE id=? AND tenant_id=tenant()",
                     values + (account_id,))
    else:
        account_id = conn.execute("INSERT INTO accounts (tenant_id, name, kind, currency, institution, iban, opening_balance, "
                                  "opening_date, note, closed, private, holder) VALUES (tenant(),?,?,?,?,?,?,?,?,?,?,?)",
                                  values).lastrowid
    conn.execute("UPDATE accounts SET parent_id=? WHERE id=? AND tenant_id=tenant()", (head["id"] if head else None, account_id))
    if head:
        _inherit(conn, account_id, head)
    else:
        _set_owners(conn, account_id, private, user_id, set(owner_ids))
        # was am Hauptkonto für alle gilt, geht an seine Unterkonten weiter (auch an solche, die der Benutzer nicht sieht)
        mine = dict(conn.execute("SELECT * FROM accounts WHERE id=? AND tenant_id=tenant()", (account_id,)).fetchone())
        for (child,) in conn.execute("SELECT id FROM accounts WHERE parent_id=? AND tenant_id=tenant()", (account_id,)).fetchall():
            _inherit(conn, child, mine)
    return account_id


def balance_on(conn, account_id, day):
    """Saldo eines Kontos am Ende eines Tages, in der kleinsten Einheit."""
    return conn.execute("SELECT a.opening_balance + COALESCE((SELECT SUM(t.amount) FROM transactions t WHERE "
                        "t.account_id=a.id AND t.booked_on<=?), 0) FROM accounts a WHERE a.id=? AND a.tenant_id=tenant()",
                        (day, account_id)).fetchone()[0]


def reconcile(conn, acc, user_id, day, real, text):
    """Saldo abgleichen: bucht die Differenz zwischen dem echten Stand am Tag und dem gerechneten.

    ``real`` ist der echte Saldo als Text. Gibt die gebuchte Differenz zurück (0: es stimmt schon, nichts gebucht).
    """
    day = valid_day(day)
    try:
        wanted = money.parse(real, acc["currency"])
    except ValueError:
        raise Invalid("hh.amount_invalid", value=real)
    diff = wanted - balance_on(conn, acc["id"], day)
    if diff:
        save_transaction(conn, {"account_id": str(acc["id"]), "amount": money.plain(diff, acc["currency"]),
                                "direction": "in" if diff > 0 else "out", "booked_on": day, "type": "", "text": text},
                         user_id)
    return diff


def delete_account(conn, account_id):
    if conn.execute("SELECT 1 FROM transactions WHERE account_id=? LIMIT 1", (account_id,)).fetchone():
        raise Invalid("hh.account_has_tx")
    conn.execute("DELETE FROM accounts WHERE id=? AND tenant_id=tenant()", (account_id,))


# --------------------------------------------------------------------------- #
# Kategorien
# --------------------------------------------------------------------------- #

def categories(conn, user_id):
    """Gruppen mit ihren Kategorien: [{id, name, n_tx, children: [{id, name, n_tx}]}].

    Kategorien gehören allen im Mandanten; gezählt werden nur Buchungen auf Konten, die der Benutzer sieht.
    """
    rows = [dict(r) for r in conn.execute(
        "SELECT c.id, c.parent_id, c.name, (SELECT COUNT(*) FROM transactions t JOIN accounts a ON a.id=t.account_id "
        "WHERE t.category_id=c.id AND " + VISIBLE + ") AS n_tx FROM categories c WHERE c.tenant_id=tenant() "
        "ORDER BY c.sort, c.name", (user_id,))]
    groups = [dict(r, children=[]) for r in rows if r["parent_id"] is None]
    by_id = {g["id"]: g for g in groups}
    for r in rows:
        if r["parent_id"] in by_id:
            by_id[r["parent_id"]]["children"].append(r)
    return groups


def category_ids(conn, category_id):
    """Die Kategorie selbst und, bei einer Gruppe, alles darunter."""
    return [category_id] + [r[0] for r in conn.execute("SELECT id FROM categories WHERE parent_id=? AND tenant_id=tenant()",
                                                      (category_id,))]


def _category_taken(conn, name, parent_id, except_id=0):
    return conn.execute("SELECT 1 FROM categories WHERE tenant_id=tenant() AND name=? AND parent_id IS ? AND id<>?",
                        (name, parent_id, except_id)).fetchone()


def add_category(conn, name, parent_id=None):
    name = (name or "").strip()[:60]
    if not name:
        raise Invalid("hh.name_required")
    if parent_id is not None:
        parent = conn.execute("SELECT parent_id FROM categories WHERE id=? AND tenant_id=tenant()", (parent_id,)).fetchone()
        if not parent or parent[0] is not None:      # nur zwei Ebenen
            raise Invalid("hh.cat_parent_invalid")
    if _category_taken(conn, name, parent_id):
        raise Invalid("hh.cat_exists")
    position = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM categories WHERE tenant_id=tenant() AND parent_id IS ?",
                            (parent_id,)).fetchone()[0]
    return conn.execute("INSERT INTO categories (tenant_id, parent_id, name, sort) VALUES (tenant(),?,?,?)",
                        (parent_id, name, position)).lastrowid


def category(conn, category_id):
    """Eine Kategorie mit dem Namen ihrer Gruppe (leer bei einer Gruppe selbst) – oder None."""
    row = conn.execute("SELECT c.id, c.name, c.parent_id, COALESCE(p.name, '') AS parent_name FROM categories c "
                       "LEFT JOIN categories p ON p.id=c.parent_id WHERE c.id=? AND c.tenant_id=tenant()",
                       (category_id,)).fetchone()
    return dict(row) if row else None


def place_category(conn, category_id, parent_id, order=()):
    """Setzt eine Kategorie an einen anderen Platz: eine Gruppe in die Reihenfolge der Gruppen, eine Kategorie in
    eine Gruppe – auch in eine andere – und dort an ihre Stelle. «order» nennt die Geschwister in der neuen
    Reihenfolge. Gruppen bleiben Gruppen. Gibt False zurück, wenn es Kategorie oder Gruppe nicht gibt."""
    row = category(conn, category_id)
    if not row:
        return False
    if row["parent_id"] is None:
        if parent_id is not None:
            raise Invalid("hh.cat_parent_invalid")
    else:
        parent = category(conn, parent_id) if parent_id else None
        if not parent or parent["parent_id"] is not None:
            return False
        if parent_id != row["parent_id"]:
            if _category_taken(conn, row["name"], parent_id, category_id):
                raise Invalid("hh.cat_exists")
            conn.execute("UPDATE categories SET parent_id=? WHERE id=? AND tenant_id=tenant()", (parent_id, category_id))
    there = [r[0] for r in conn.execute("SELECT id FROM categories WHERE tenant_id=tenant() AND parent_id IS ? "
                                        "ORDER BY sort, name, id", (parent_id,))]
    wanted = list(dict.fromkeys(i for i in order if i in there))
    rest = [i for i in there if i not in wanted and i != category_id]
    final = wanted + rest if category_id in wanted else wanted + rest + [category_id]      # ohne Platz: ans Ende
    conn.executemany("UPDATE categories SET sort=? WHERE id=? AND tenant_id=tenant()", [(pos, i) for pos, i in enumerate(final)])
    return True


def rename_category(conn, category_id, name):
    name = (name or "").strip()[:60]
    row = conn.execute("SELECT parent_id FROM categories WHERE id=? AND tenant_id=tenant()", (category_id,)).fetchone()
    if not row or not name:
        raise Invalid("hh.name_required")
    if _category_taken(conn, name, row[0], category_id):
        raise Invalid("hh.cat_exists")
    conn.execute("UPDATE categories SET name=? WHERE id=? AND tenant_id=tenant()", (name, category_id))


def delete_category(conn, category_id):
    conn.execute("DELETE FROM categories WHERE id=? AND tenant_id=tenant()", (category_id,))


# --------------------------------------------------------------------------- #
# Buchungen
# --------------------------------------------------------------------------- #

def transaction(conn, tx_id, user_id):
    """Die Buchung, wenn der Benutzer ihr Konto sieht; sonst None.

    ``peer_account_name`` ist nur gesetzt, wenn er auch das Konto der Gegenbuchung sieht.
    """
    row = conn.execute(
        "SELECT t.*, a.name AS account_name, a.currency FROM transactions t JOIN accounts a ON a.id=t.account_id "
        "WHERE t.id=? AND " + VISIBLE, (tx_id, user_id)).fetchone()
    if not row:
        return None
    tx = dict(row, peer_account_name=None)
    if tx["peer_id"]:
        peer = conn.execute("SELECT a.name FROM transactions t JOIN accounts a ON a.id=t.account_id "
                            "WHERE t.id=? AND " + VISIBLE, (tx["peer_id"], user_id)).fetchone()
        tx["peer_account_name"] = peer[0] if peer else None
    return tx


def _signed(form, currency, field="amount"):
    """Betrag aus dem Formular mit Vorzeichen: Die Richtung (Ausgang/Eingang) bestimmt es."""
    try:
        amount = money.parse(form.get(field), currency)
    except ValueError:
        raise Invalid("hh.amount_invalid", value=form.get(field) or "")
    if amount < 0:           # ein eingetipptes Minus heisst: Ausgang
        return amount
    return -amount if form.get("direction") != "in" else amount


def save_transaction(conn, form, user_id, tx_id=None):
    """Legt eine Buchung an oder ändert sie; bei einem neuen Übertrag mit Gegenkonto auch die Gegenbuchung."""
    acc = account(conn, _int(form.get("account_id")), user_id)
    if not acc:
        raise Invalid("hh.account_required")
    amount = _signed(form, acc["currency"])
    booked_on = valid_day(form.get("booked_on"))
    value_on = valid_day(form.get("value_on"), required=False)
    kind = form.get("type")
    if kind not in TYPES:
        kind = "income" if amount > 0 else "expense"
    category_id = _int(form.get("category_id"))
    if category_id and not category(conn, category_id):
        category_id = None
    texts = ((form.get("counterparty") or "").strip()[:200], (form.get("text") or "").strip()[:500],
             (form.get("note") or "").strip()[:500])

    if tx_id:
        # Wer speichert, hat die Einordnung bestätigt: Die Automatik fasst die Buchung danach nicht mehr an.
        conn.execute("UPDATE transactions SET account_id=?, booked_on=?, value_on=?, amount=?, counterparty=?, "
                     "text=?, note=?, type=?, category_id=?, classified_by='user', updated_at=datetime('now') WHERE id=?",
                     (acc["id"], booked_on, value_on, amount) + texts + (kind, category_id or None, tx_id))
        if kind != "transfer":      # kein Übertrag mehr: die Verbindung zur Gegenbuchung lösen
            conn.execute("UPDATE transactions SET peer_id=NULL WHERE peer_id=?", (tx_id,))
            conn.execute("UPDATE transactions SET peer_id=NULL WHERE id=?", (tx_id,))
        return tx_id

    insert = ("INSERT INTO transactions (account_id, booked_on, value_on, amount, counterparty, text, note, type, "
              "category_id, created_by, classified_by) VALUES (?,?,?,?,?,?,?,?,?,?,'user')")
    tx_id = conn.execute(insert, (acc["id"], booked_on, value_on, amount) + texts
                         + (kind, category_id or None, user_id)).lastrowid
    peer_account = _int(form.get("peer_account_id")) if kind == "transfer" else None
    if peer_account:
        peer = account(conn, peer_account, user_id)
        if not peer or peer["id"] == acc["id"]:
            raise Invalid("hh.peer_same")
        if peer["currency"] == acc["currency"]:
            peer_amount = -amount
        else:       # andere Währung: Der Betrag auf dem Gegenkonto muss genannt sein
            try:
                peer_amount = abs(money.parse(form.get("peer_amount"), peer["currency"]))
            except ValueError:
                raise Invalid("hh.peer_amount_required", currency=peer["currency"])
            peer_amount = peer_amount if amount < 0 else -peer_amount
        # Als Gegenpartei steht der Name des anderen Kontos – ausser es ist privat: Der Name eines privaten
        # Kontos soll nicht auf einem Konto stehen, das andere sehen.
        peer_id = conn.execute(insert, (peer["id"], booked_on, value_on, peer_amount,
                                        "" if acc["private"] else acc["name"], texts[1], texts[2], "transfer",
                                        None, user_id)).lastrowid
        conn.execute("UPDATE transactions SET peer_id=?, counterparty=CASE WHEN counterparty='' THEN ? ELSE "
                     "counterparty END WHERE id=?", (peer_id, "" if peer["private"] else peer["name"], tx_id))
        conn.execute("UPDATE transactions SET peer_id=? WHERE id=?", (tx_id, peer_id))
    return tx_id


def delete_transaction(conn, tx_id):
    conn.execute("DELETE FROM transactions WHERE id=?", (tx_id,))


def selection(conn, user_id, ids=None, filters=None):
    """Was ein Massenlöschen träfe: Buchungen nach ihren Nummern oder nach den Filtern der Liste – immer nur auf
    Konten, die der Benutzer sieht.

    Gibt {ids, n, groups, transfers} zurück. ``groups`` fasst je Konto zusammen (Anzahl, Summe, erster und letzter
    Tag); ``transfers`` zählt Überträge, deren Gegenbuchung nicht mitgelöscht wird.
    """
    if filters is not None:
        where, args = _where(conn, filters, user_id)
    else:
        ids = sorted({i for i in (ids or []) if i})[:10 * PAGE]
        where = " WHERE " + VISIBLE + " AND t.id IN ({})".format(",".join("?" * len(ids)) or "NULL")
        args = [user_id] + ids
    rows = conn.execute(
        "SELECT t.id, t.account_id, t.amount, t.booked_on, t.peer_id, a.name, a.currency FROM transactions t "
        "JOIN accounts a ON a.id=t.account_id" + where + " ORDER BY a.name COLLATE NOCASE, a.id", args).fetchall()
    chosen, groups = {r["id"] for r in rows}, {}
    for r in rows:
        g = groups.setdefault(r["account_id"], {"account_id": r["account_id"], "name": r["name"], "n": 0, "total": 0,
                                                "currency": r["currency"], "first": r["booked_on"], "last": r["booked_on"]})
        g["n"] += 1
        g["total"] += r["amount"]
        g["first"], g["last"] = min(g["first"], r["booked_on"]), max(g["last"], r["booked_on"])
    return {"ids": sorted(chosen), "n": len(rows), "groups": list(groups.values()),
            "transfers": sum(1 for r in rows if r["peer_id"] and r["peer_id"] not in chosen)}


def delete_transactions(conn, ids):
    """Löscht Buchungen in einem Zug. Die Gegenbuchung eines Übertrags bleibt stehen; die Verbindung löst sich."""
    ids = list(ids)
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        conn.execute("DELETE FROM transactions WHERE id IN ({})".format(",".join("?" * len(part))), part)
    return len(ids)


def emptied(conn, account_ids):
    """Das erste dieser Konten, das keine Buchung mehr hat, dessen Anfangssaldo aber weiter gilt – oder None.

    Nach einem Massenlöschen steht der Saldo eines solchen Kontos auf dem Anfangssaldo; darauf weist die Meldung hin.
    """
    for account_id in account_ids:
        row = conn.execute("SELECT a.name, a.currency, a.opening_balance FROM accounts a WHERE a.id=? AND a.tenant_id=tenant() AND "
                           "a.opening_balance<>0 AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.account_id=a.id)",
                           (account_id,)).fetchone()
        if row:
            return dict(row)
    return None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _where(conn, f, user_id):
    """Bedingungen der Liste: sichtbare Konten, dazu die Filter account, type, category (Zahl oder «none»),
    start, end, q."""
    where, args = [VISIBLE], [user_id]
    if f.get("account"):
        where.append("t.account_id=?"); args.append(f["account"])
    if f.get("type") in TYPES:
        where.append("t.type=?"); args.append(f["type"])
    if f.get("category") == "none":
        where.append("t.category_id IS NULL")
    elif f.get("category"):
        ids = category_ids(conn, f["category"])
        where.append("t.category_id IN ({})".format(",".join("?" * len(ids)))); args += ids
    if f.get("start"):
        where.append("t.booked_on>=?"); args.append(f["start"])
    if f.get("end"):
        where.append("t.booked_on<=?"); args.append(f["end"])
    if f.get("q"):
        like = "%" + f["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(t.counterparty LIKE ? ESCAPE '\\' OR t.text LIKE ? ESCAPE '\\' OR t.note LIKE ? ESCAPE '\\')")
        args += [like, like, like]
    return " WHERE " + " AND ".join(where), args


def transactions(conn, filters, user_id, page=1):
    """Eine Seite der Buchungsliste, neueste zuerst. Mit Konto-Filter trägt jede Zeile den Saldo danach."""
    where, args = _where(conn, filters, user_id)
    if filters.get("account"):
        source = ("(SELECT x.*, SUM(x.amount) OVER (ORDER BY x.booked_on, x.id) AS running FROM transactions x "
                  "WHERE x.account_id=?)")
        args = [filters["account"]] + args
    else:
        source = "(SELECT x.*, NULL AS running FROM transactions x)"
    rows = conn.execute(
        "SELECT t.*, a.name AS account_name, a.currency, a.opening_balance, c.name AS category_name, "
        "g.name AS group_name FROM " + source + " t JOIN accounts a ON a.id=t.account_id "
        "LEFT JOIN categories c ON c.id=t.category_id LEFT JOIN categories g ON g.id=c.parent_id" + where +
        " ORDER BY t.booked_on DESC, t.id DESC LIMIT ? OFFSET ?", args + [PAGE + 1, (max(page, 1) - 1) * PAGE])
    rows = [dict(r) for r in rows]
    for r in rows:
        if r["running"] is not None:
            r["running"] += r["opening_balance"]
    return rows[:PAGE], len(rows) > PAGE


def totals(conn, filters, user_id):
    """Anzahl und Summe der gefilterten Buchungen je Währung: [{currency, n, total}]"""
    where, args = _where(conn, filters, user_id)
    return [dict(r) for r in conn.execute(
        "SELECT a.currency, COUNT(*) AS n, SUM(t.amount) AS total FROM transactions t "
        "JOIN accounts a ON a.id=t.account_id" + where + " GROUP BY a.currency ORDER BY a.currency", args)]


# --------------------------------------------------------------------------- #
# Kennzahlen
# --------------------------------------------------------------------------- #

def wealth(conn, user_id, rows=None):
    """Guthaben der offenen Konten, die der Benutzer sieht, in der Leitwährung: (Betrag, Währung, Währungen ohne Kurs)."""
    base = base_currency(conn)
    convert = fx.Converter(conn, base)
    total = 0
    for acc in (rows if rows is not None else accounts(conn, user_id)):
        if not acc["closed"]:
            total += convert(acc["balance"], acc["currency"]) or 0
    return total, base, sorted(convert.missing)


def month_flow(conn, user_id, year, month):
    """Einnahmen und Ausgaben eines Monats in der Leitwährung, umgerechnet zum Kurs des Buchungstags."""
    base = base_currency(conn)
    convert = fx.Converter(conn, base)
    start = "{:04d}-{:02d}-01".format(year, month)
    end = "{:04d}-{:02d}-31".format(year, month)
    income = expense = 0
    for currency, day, kind, incoming, total in conn.execute(
            "SELECT a.currency, t.booked_on, t.type, t.amount > 0, SUM(t.amount) FROM transactions t "
            "JOIN accounts a ON a.id=t.account_id WHERE " + VISIBLE + " AND t.booked_on BETWEEN ? AND ? "
            "AND t.type IN ('salary','income','expense','loan') GROUP BY 1, 2, 3, 4", (user_id, start, end)):
        value = convert(total, currency, day) or 0
        if kind in INCOME or (kind == "loan" and incoming):     # Auszahlung eines Kredits
            income += value
        else:       # Ausgaben und Kreditraten sind negativ gebucht; eine Rückerstattung mindert die Ausgaben
            expense -= value
    return {"income": income, "expense": expense, "currency": base, "missing": sorted(convert.missing)}


def summary(conn, user, t):
    """Kennzahlen fürs Dashboard – gerechnet mit den Konten, die der Benutzer sieht."""
    rows = accounts(conn, user["id"])
    if not rows:
        return []
    total, base, _ = wealth(conn, user["id"], rows)
    today = date.today()
    flow = month_flow(conn, user["id"], today.year, today.month)
    return [(t("hh.wealth"), money.fmt(total, base)),
            (t("hh.income_month"), money.fmt(flow["income"], base)),
            (t("hh.expense_month"), money.fmt(flow["expense"], base))]
