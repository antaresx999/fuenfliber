"""Automatische Einordnung der Buchungen: Regeln, Lernen aus Korrekturen, Überträge zwischen eigenen Konten.

Reihenfolge bei neuen Buchungen: zuerst Überträge erkennen, dann Regeln anwenden. Was danach noch ohne Einordnung
ist, kann an ein Sprachmodell gehen (app/llm.py) – dessen Antworten werden wieder zu Regeln, damit jede Gegenpartei
nur einmal gefragt wird. Was ein Benutzer selbst eingeordnet hat, fasst die Automatik nie mehr an.
"""
import re
from datetime import date, timedelta

from . import db, ledger

NEAR_DAYS = 3          # so weit dürfen die beiden Seiten eines Übertrags auseinanderliegen
SOURCES = ("manual", "learned", "llm")          # Vorrang der Regeln: von Hand vor gelernt vor Sprachmodell
MODES = ("exact", "contains")
AUTO = ("", "rule", "llm")                      # diese Einordnungen darf die Automatik überschreiben


def key_of(counterparty, text=""):
    """Schlüssel einer Gegenpartei: klein, ohne Ziffern und Satzzeichen. «Coop-3333 Schönenwerd» -> «coop schönenwerd».

    Ohne Gegenpartei dient der Buchungstext. Ziffern fallen weg, weil Filialnummern, Daten und Kartennummern
    wechseln, die Gegenpartei aber dieselbe bleibt.
    """
    base = counterparty if (counterparty or "").strip() else text
    return re.sub(r"[\W\d_]+", " ", (base or "").lower()).strip()[:120]


def _haystack(counterparty, text):
    return " " + key_of((counterparty or "") + " " + (text or "")) + " "


# Stichwörter von Krediten, Budgetzeilen und Sparzielen. Anders als der Schlüssel einer Gegenpartei behalten sie
# ihre Ziffern: Verträge erkennt man an ihrer Referenz- oder Vertragsnummer.

def _plain(text):
    """Klein und ohne Satzzeichen – die Ziffern bleiben."""
    return re.sub(r"[\W_]+", " ", (text or "").lower()).strip()


def keyword(text):
    """Ein Stichwort, wie es gespeichert wird: «Leasing Nr. 4711-08» -> «leasing nr 4711 08»."""
    return _plain(text)[:120].strip()


def keyword_matches(pattern, counterparty, text):
    """Trägt die Buchung das Stichwort in Gegenpartei oder Text?

    Wörter zählen als ganze Wörter. Enthält das Stichwort Ziffern (Referenz- oder Vertragsnummer), spielen
    Leerzeichen und Satzzeichen keine Rolle: «21 00000 00003 13947» passt auf «210000000003139471430009017», und
    die Nummer darf ein Stück einer längeren sein. Ein Stichwort ohne Ziffern übersieht die Ziffern der Buchung,
    wie bei der Einordnung: «leasing» passt auch auf «Leasing2026».
    """
    words = _plain((counterparty or "") + " " + (text or ""))
    if " " + pattern + " " in " " + words + " ":
        return True
    if any(ch.isdigit() for ch in pattern):
        return pattern.replace(" ", "") in words.replace(" ", "")
    return " " + pattern + " " in _haystack(counterparty, text)


def _pick(conn, tx_ids):
    """Legt eine Auswahl von Buchungen in einer Hilfstabelle ab und gibt die Bedingung dazu zurück.

    Eine Liste von Platzhaltern ginge bei grossen Importen nicht: SQLite begrenzt ihre Zahl.
    """
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS picked (id INTEGER PRIMARY KEY)")
    conn.execute("DELETE FROM temp.picked")
    conn.executemany("INSERT OR IGNORE INTO temp.picked (id) VALUES (?)", [(i,) for i in tx_ids])
    return " AND t.id IN (SELECT id FROM temp.picked)"


# --------------------------------------------------------------------------- #
# Regeln
# --------------------------------------------------------------------------- #

def _rules_for(conn, account_id):
    """Die Regeln, die für ein Konto gelten – in der Reihenfolge, in der sie greifen."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM rules WHERE tenant_id=tenant() AND state='active' "
                                          "AND (account_id IS NULL OR account_id=?)", (account_id,))]
    rows.sort(key=lambda r: (r["account_id"] is None, SOURCES.index(r["source"]), r["mode"] != "exact",
                             -len(r["pattern"]), r["id"]))
    return rows


def _match(rules, counterparty, text):
    key, hay = key_of(counterparty, text), _haystack(counterparty, text)
    for rule in rules:
        if (rule["mode"] == "exact" and rule["pattern"] == key) or \
                (rule["mode"] == "contains" and " " + rule["pattern"] + " " in hay):
            return rule
    return None


def _type_for(rule, amount, current):
    """Die Art aus der Regel – ausser sie widerspricht der Richtung (ein Gehalt ist nie ein Ausgang)."""
    kind = rule["type"]
    if kind not in ledger.TYPES or (kind in ledger.INCOME and amount < 0):
        return current
    return kind


def apply_rules(conn, tx_ids=None, only_unclassified=True):
    """Ordnet Buchungen des Mandanten nach seinen Regeln ein. Gibt die Zahl der eingeordneten Buchungen zurück."""
    where = ledger.OWN_TX + (" AND t.classified_by=''" if only_unclassified else " AND t.classified_by IN ('', 'rule', 'llm')")
    if tx_ids is not None:
        if not tx_ids:
            return 0
        where += _pick(conn, tx_ids)
    count, cache = 0, {}
    for tx in conn.execute("SELECT t.id, t.account_id, t.amount, t.counterparty, t.text, t.type FROM transactions t "
                           "WHERE " + where + " ORDER BY t.id").fetchall():
        if tx["account_id"] not in cache:
            cache[tx["account_id"]] = _rules_for(conn, tx["account_id"])
        rule = _match(cache[tx["account_id"]], tx["counterparty"], tx["text"])
        if rule:
            conn.execute("UPDATE transactions SET type=?, category_id=?, classified_by=? WHERE id=?",
                         (_type_for(rule, tx["amount"], tx["type"]), rule["category_id"],
                          "llm" if rule["source"] == "llm" else "rule", tx["id"]))
            conn.execute("UPDATE rules SET hits=hits+1 WHERE id=? AND tenant_id=tenant()", (rule["id"],))
            count += 1
    return count


def save_rule(conn, pattern, mode, kind, category_id, source, account_id=None, rule_id=None, state="active"):
    """Legt eine Regel an oder ersetzt die mit demselben Muster (im selben Geltungsbereich). Gibt ihre Nummer zurück.

    Mit ``state='proposed'`` ist es ein Vorschlag des Sprachmodells: Er gilt erst, wenn ihn jemand bestätigt. Wer
    eine Regel von Hand oder durch eine Korrektur speichert, ersetzt damit auch einen Vorschlag oder einen
    verworfenen Vorschlag zum selben Muster."""
    pattern = key_of(pattern)
    if not pattern:
        raise ledger.Invalid("cls.err_pattern")
    mode = mode if mode in MODES else "exact"
    kind = kind if kind in ledger.TYPES else ""
    if category_id and not ledger.category(conn, category_id):
        category_id = None
    if not kind and not category_id:
        raise ledger.Invalid("cls.err_empty")
    same = conn.execute("SELECT id FROM rules WHERE tenant_id=tenant() AND pattern=? AND mode=? AND account_id IS ? AND id<>?",
                        (pattern, mode, account_id, rule_id or 0)).fetchone()
    if same and rule_id:
        conn.execute("DELETE FROM rules WHERE id=? AND tenant_id=tenant()", (same[0],))
    target = rule_id or (same[0] if same else None)
    if target:
        conn.execute("UPDATE rules SET pattern=?, mode=?, type=?, category_id=?, source=?, state=?, "
                     "updated_at=datetime('now') WHERE id=? AND tenant_id=tenant()",
                     (pattern, mode, kind, category_id or None, source, state, target))
        return target
    return conn.execute("INSERT INTO rules (tenant_id, account_id, pattern, mode, type, category_id, source, state) "
                        "VALUES (tenant(),?,?,?,?,?,?,?)",
                        (account_id, pattern, mode, kind, category_id or None, source, state)).lastrowid


def rules(conn, user_id):
    """Die Regeln des Mandanten: die allgemeinen und die, die nur für ein Konto gelten."""
    return [dict(r) for r in conn.execute(
        "SELECT r.*, c.name AS category_name, g.name AS group_name, a.name AS account_name FROM rules r "
        "LEFT JOIN categories c ON c.id=r.category_id LEFT JOIN categories g ON g.id=c.parent_id "
        "LEFT JOIN accounts a ON a.id=r.account_id "
        "WHERE r.tenant_id=tenant() AND r.state='active' AND (r.account_id IS NULL OR " + ledger.VISIBLE + ") "
        "ORDER BY r.pattern, r.id", (user_id,))]


# --------------------------------------------------------------------------- #
# Vorschläge des Sprachmodells
# --------------------------------------------------------------------------- #

PROPOSALS_SHOWN = 100        # so viele Vorschläge zeigt die Seite auf einmal


def proposals(conn, user_id, limit=PROPOSALS_SHOWN):
    """Die offenen Vorschläge, die der Benutzer sieht, mit einem Beispiel: (Liste, Zahl aller offenen).

    Je Vorschlag: die Regel, dazu ``example`` (Gegenpartei und Text einer Buchung, die sie träfe) und ``n``
    (so viele Buchungen ohne Einordnung träfe sie). Gezählt wird nur auf Konten, die der Benutzer sieht.
    Am meisten Buchungen zuerst: Dort lohnt sich die Durchsicht am ehesten.
    """
    rows = [dict(r, example=None, n=0) for r in conn.execute(
        "SELECT r.*, a.name AS account_name FROM rules r LEFT JOIN accounts a ON a.id=r.account_id "
        "WHERE r.tenant_id=tenant() AND r.state='proposed' AND (r.account_id IS NULL OR " + ledger.VISIBLE + ") ORDER BY r.id",
        (user_id,))]
    if not rows:
        return [], 0
    by_key = {(r["pattern"], r["account_id"]): r for r in rows}
    for tx in conn.execute("SELECT t.account_id, t.counterparty, t.text, t.amount, a.currency FROM transactions t "
                           "JOIN accounts a ON a.id=t.account_id WHERE t.classified_by='' AND " + ledger.VISIBLE +
                           " ORDER BY t.id DESC", (user_id,)):
        key = key_of(tx["counterparty"], tx["text"])
        row = by_key.get((key, tx["account_id"])) or by_key.get((key, None))        # zuerst der Vorschlag nur für dieses Konto
        if row:
            row["n"] += 1
            row["example"] = row["example"] or {"counterparty": tx["counterparty"], "text": tx["text"],
                                                "amount": tx["amount"], "currency": tx["currency"]}
    rows.sort(key=lambda r: (-r["n"], r["pattern"]))
    return rows[:limit], len(rows)


def decide(conn, user_id, rule_ids, accept, changes=None):
    """Übernimmt oder verwirft Vorschläge. ``changes``: {Nummer: (Art, Kategorie)} – was der Benutzer vor dem
    Übernehmen anders gewählt hat. Gibt (Zahl der entschiedenen Vorschläge, damit eingeordnete Buchungen) zurück.

    Entschieden wird nur, was der Benutzer sieht. Ein geänderter Vorschlag gilt als Regel von Hand.
    """
    changes, done = changes or {}, 0
    for rule_id in rule_ids:
        row = rule(conn, rule_id, user_id)
        if not row or row["state"] != "proposed":
            continue
        if not accept:
            conn.execute("UPDATE rules SET state='rejected', updated_at=datetime('now') WHERE id=? AND tenant_id=tenant()",
                         (rule_id,))
            done += 1
            continue
        kind, category_id = changes.get(rule_id, (row["type"], row["category_id"]))
        kind = kind if kind in ledger.TYPES else ""
        if category_id and not ledger.category(conn, category_id):
            category_id = None
        if not kind and not category_id:        # ohne Aussage gibt es nichts zu übernehmen
            continue
        source = "llm" if (kind, category_id or None) == (row["type"], row["category_id"]) else "manual"
        conn.execute("UPDATE rules SET type=?, category_id=?, source=?, state='active', updated_at=datetime('now') "
                     "WHERE id=? AND tenant_id=tenant()", (kind, category_id or None, source, rule_id))
        done += 1
    return done, (apply_rules(conn) if accept and done else 0)


def rejected(conn, user_id):
    """Zahl der verworfenen Vorschläge, die der Benutzer sieht."""
    return conn.execute("SELECT COUNT(*) FROM rules r LEFT JOIN accounts a ON a.id=r.account_id WHERE r.tenant_id=tenant() "
                        "AND r.state='rejected' AND (r.account_id IS NULL OR " + ledger.VISIBLE + ")", (user_id,)).fetchone()[0]


def forget_rejected(conn, user_id):
    """Vergisst die verworfenen Vorschläge: Nach diesen Gegenparteien fragt das Modell beim nächsten Lauf wieder."""
    ids = [r[0] for r in conn.execute("SELECT r.id FROM rules r LEFT JOIN accounts a ON a.id=r.account_id WHERE "
                                      "r.tenant_id=tenant() AND r.state='rejected' AND (r.account_id IS NULL OR "
                                      + ledger.VISIBLE + ")", (user_id,))]
    conn.executemany("DELETE FROM rules WHERE id=? AND tenant_id=tenant()", [(i,) for i in ids])
    return len(ids)


def rule(conn, rule_id, user_id):
    row = conn.execute("SELECT r.* FROM rules r LEFT JOIN accounts a ON a.id=r.account_id WHERE r.id=? AND "
                       "r.tenant_id=tenant() AND (r.account_id IS NULL OR " + ledger.VISIBLE + ")", (rule_id, user_id)).fetchone()
    return dict(row) if row else None


# --------------------------------------------------------------------------- #
# Lernen aus Korrekturen
# --------------------------------------------------------------------------- #

def learn(conn, tx_id):
    """Merkt sich, wie ein Benutzer eine Buchung eingeordnet hat, und ordnet gleichartige ebenso ein.

    Gibt (Schlüssel, Zahl der weiteren Buchungen) zurück – oder None, wenn es nichts zu lernen gibt. Die Regel gilt
    für alle Konten des Mandanten.
    """
    tx = conn.execute("SELECT t.* FROM transactions t WHERE t.id=? AND " + ledger.OWN_TX, (tx_id,)).fetchone()
    key = key_of(tx["counterparty"], tx["text"]) if tx else ""
    if not key or tx["type"] == "transfer" or not (tx["category_id"] or tx["type"] not in ("expense", "income")):
        return None                 # ohne Gegenpartei, bei Überträgen und ohne Aussage (keine Kategorie, Art wie Vorgabe)
    save_rule(conn, key, "exact", tx["type"], tx["category_id"], "learned")
    others = [r[0] for r in conn.execute(
        "SELECT t.id, t.counterparty, t.text FROM transactions t WHERE t.id<>? AND t.classified_by IN ('', 'rule', 'llm') "
        "AND t.type<>'transfer' AND " + ledger.OWN_TX, (tx_id,))
        if key_of(r[1], r[2]) == key]
    for other in others:        # zuerst freigeben, dann nach den Regeln neu einordnen (die neue greift zuerst)
        conn.execute("UPDATE transactions SET classified_by='' WHERE id=?", (other,))
    return key, apply_rules(conn, others)


# --------------------------------------------------------------------------- #
# Überträge zwischen eigenen Konten
# --------------------------------------------------------------------------- #

_OPEN = "t.peer_id IS NULL AND (t.classified_by<>'user' OR t.type='transfer')"
LINKS = "transfer_tenants"        # Einstellung des Mandanten: die Nummern der verbundenen Mandanten, durch Komma getrennt


def linked_tenants(conn):
    """Die Mandanten, mit denen der Mandant, in dem gearbeitet wird, verbunden ist: Zwischen ihnen erkennt Fünfliber
    Überträge. Eine Verbindung gilt in beide Richtungen und wird unter «Mandant verwalten» gesetzt (tenants.set_links)."""
    return sorted({int(part) for part in db.setting(conn, LINKS, "").split(",") if part.isdigit()} - {db.tenant()})


def detect_transfers(conn, tx_ids=None):
    """Sucht zu Buchungen die Gegenbuchung auf einem anderen eigenen Konto und verbindet beide als Übertrag.

    Zusammen gehören zwei Buchungen mit demselben Betrag in entgegengesetzter Richtung, in derselben Währung,
    höchstens NEAR_DAYS Tage auseinander – etwa der Übertrag aufs Sparkonto oder die Zahlung der
    Kreditkartenrechnung. Beide Konten gehören demselben Mandanten – oder einem, mit dem dieser verbunden ist
    (``linked_tenants``): Dann liegt die Gegenbuchung dort; ein Konto im eigenen Mandanten geht vor. Was ein Benutzer
    ausdrücklich anders eingeordnet hat, bleibt unberührt.
    Gibt die Zahl der verbundenen Paare zurück.
    """
    where = _OPEN
    if tx_ids is not None:
        if not tx_ids:
            return 0
        where += _pick(conn, tx_ids)
    pairs = 0
    reach = ",".join(str(i) for i in linked_tenants(conn))
    there = "a.tenant_id IN (tenant(), {})".format(reach) if reach else "a.tenant_id=tenant()"
    for tx in conn.execute("SELECT t.id, t.account_id, t.amount, t.booked_on, a.currency FROM transactions t "
                           "JOIN accounts a ON a.id=t.account_id WHERE a.tenant_id=tenant() AND t.amount<>0 AND " + where +
                           " ORDER BY t.booked_on, t.id").fetchall():
        if conn.execute("SELECT peer_id FROM transactions WHERE id=?", (tx["id"],)).fetchone()[0]:
            continue                # inzwischen als Gegenstück eines früheren Treffers verbunden
        day = date.fromisoformat(tx["booked_on"])
        other = conn.execute(
            "SELECT t.id FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE " + there + " "
            "AND t.account_id<>? AND t.amount=? AND a.currency=? AND t.booked_on BETWEEN ? AND ? AND " + _OPEN +
            " ORDER BY a.tenant_id<>tenant(), ABS(julianday(t.booked_on) - julianday(?)), t.id LIMIT 1",
            (tx["account_id"], -tx["amount"], tx["currency"], (day - timedelta(days=NEAR_DAYS)).isoformat(),
             (day + timedelta(days=NEAR_DAYS)).isoformat(), tx["booked_on"])).fetchone()
        if other:
            for mine, theirs in ((tx["id"], other[0]), (other[0], tx["id"])):
                conn.execute("UPDATE transactions SET peer_id=?, type='transfer', category_id=NULL, "
                             "classified_by=CASE WHEN classified_by='user' THEN 'user' ELSE 'transfer' END WHERE id=?",
                             (theirs, mine))
            pairs += 1
    return pairs


def classify_new(conn, tx_ids):
    """Für frisch eingelesene Buchungen: Überträge erkennen, dann Regeln anwenden. Gibt (Paare, Eingeordnete) zurück."""
    pairs = detect_transfers(conn, list(tx_ids))
    return pairs, apply_rules(conn, list(tx_ids))


def classify_all(conn):
    """Für alles, was noch keine Einordnung hat."""
    return detect_transfers(conn), apply_rules(conn)


def unclassified(conn, user_id):
    """Zahl der Buchungen ohne Einordnung auf Konten, die der Benutzer sieht."""
    return conn.execute("SELECT COUNT(*) FROM transactions t JOIN accounts a ON a.id=t.account_id "
                        "WHERE t.classified_by='' AND " + ledger.VISIBLE, (user_id,)).fetchone()[0]


def unknown(conn, limit=200):
    """Gegenparteien ohne Regel, je mit einer Beispiel-Buchung – das, was ans Sprachmodell gehen kann.

    [{key, account_id (immer leer: Die Antwort gilt für alle Konten), counterparty, text, amount, currency}]
    """
    found, cache = {}, {}
    # Was als Vorschlag wartet oder verworfen wurde, ist schon gefragt
    asked = {(r[0], r[1]) for r in conn.execute("SELECT pattern, account_id FROM rules WHERE tenant_id=tenant() "
                                                "AND state<>'active' AND mode='exact'")}
    for tx in conn.execute("SELECT t.account_id, t.amount, t.counterparty, t.text, a.currency FROM transactions t "
                           "JOIN accounts a ON a.id=t.account_id WHERE a.tenant_id=tenant() AND t.classified_by='' "
                           "ORDER BY t.id DESC").fetchall():
        key = key_of(tx["counterparty"], tx["text"])
        scope = None
        if not key or (key, scope) in found or (key, scope) in asked or (key, tx["account_id"]) in asked:
            continue
        if tx["account_id"] not in cache:
            cache[tx["account_id"]] = _rules_for(conn, tx["account_id"])
        if not _match(cache[tx["account_id"]], tx["counterparty"], tx["text"]):
            found[(key, scope)] = {"key": key, "account_id": scope, "counterparty": tx["counterparty"], "text": tx["text"],
                                   "amount": tx["amount"], "currency": tx["currency"]}
            if len(found) >= limit:
                break
    return list(found.values())
