"""Import von Bankdateien: Auszüge festhalten, Dubletten erkennen, Buchungen anlegen, Dokumente ablegen."""
import hashlib
import re
import shutil
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from difflib import SequenceMatcher

from . import classify as sorting
from . import config, db, importers, ledger, money

INBOX = "_eingang"
NEAR_DAYS = 3          # so weit dürfen die Daten einer möglichen Dublette auseinanderliegen
SIMILAR = 0.6          # ab dieser Ähnlichkeit der Texte gilt eine Buchung als mögliche Dublette
PREVIEW = 500          # so viele Zeilen zeigt die Seite eines Imports
# Formate derselben Bank: Dieselbe Buchung kommt aus beiden, mit anderem Text und oft anderem Datum. Und wo die Datei
# keine Kontonummer nennt, findet der Name der Bank das Konto (HINTS: was dafür im Namen oder Institut stehen kann).
BANK = {"pdf_yuh": "yuh", "csv_yuh": "yuh", "pdf_corner": "corner", "xls_corner": "corner"}
HINTS = {"yuh": ("yuh",), "corner": ("cornèr", "corner", "bonuscard")}


def hints(fmt):
    return HINTS.get(BANK.get(fmt), ())
SAVINGS = "savings"
ROW_KINDS = {"transfer": "transfer", "investment": "rule"}     # Art aus der Datei -> wer eingeordnet hat

# Wer einen Import sieht: nur, wer in seinem Mandanten arbeitet. Dort, solange kein Konto zugeordnet ist, wer ihn
# hochgeladen hat – und alle, wenn er aus dem Eingangsordner kam (dort gibt es keinen Absender); danach, wer das
# Konto sieht.
VISIBLE = ("(i.tenant_id=tenant() AND ((i.account_id IS NULL AND (i.user_id=? OR i.user_id IS NULL)) OR EXISTS "
           "(SELECT 1 FROM accounts a WHERE a.id=i.account_id AND " + ledger.VISIBLE + ")))")


class Invalid(ValueError):
    def __init__(self, key, **kw):
        super().__init__(key)
        self.key, self.kw = key, kw


# --------------------------------------------------------------------------- #
# Kleine Helfer
# --------------------------------------------------------------------------- #

def to_minor(amount, currency):
    """Dezimalzahl -> kleinste Einheit der Währung; None, wenn sie mehr Nachkommastellen hat als die Währung."""
    scaled = Decimal(amount).scaleb(money.exponent(currency))
    return int(scaled) if scaled == scaled.to_integral_value() and abs(scaled) < money.LIMIT else None


def _norm(text):
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def fingerprint(booked_on, minor, counterparty, text, bank_ref=""):
    """Merkmal einer Buchung der Bank: gleich bei jedem Einlesen derselben Buchung, auch aus einer anderen Datei."""
    raw = "v1|{}|{}|{}|{}|{}".format(booked_on, minor, _norm(counterparty), _norm(text), bank_ref.strip())
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _safe_name(name):
    name = re.sub(r"[^\w.\-() ]", "_", (name or "").replace("\\", "/").rsplit("/", 1)[-1]).strip(" .")
    return name[-120:] or "datei"


SYSTEM = 0             # «Benutzer» des Eingangsordners: sieht nur gemeinsame Konten


def tenant_for(conn, statements):
    """Der Mandant für eine Datei aus dem Eingangsordner – dort gibt es keinen Absender: der erste, in dem ein
    gemeinsames Konto zu einem ihrer Auszüge passt; sonst der älteste. Dort wartet die Datei dann «zu prüfen»."""
    ids = [r[0] for r in conn.execute("SELECT id FROM tenants ORDER BY id")]
    for tenant_id in ids:
        with db.use_tenant(tenant_id):
            if any(match_account(conn, st.iban, SYSTEM, st.currency, st.part, hints(st.format)) for st in statements):
                return tenant_id
    return ids[0]


def _family(accounts, head_id):
    return [acc for acc in accounts if acc["id"] == head_id or acc["parent_id"] == head_id]


def _candidates(conn, iban, user_id, hint=()):
    """Konten, die zu einer Datei passen könnten: die mit ihrer Kontonummer – oder, nennt die Datei keine, das eine
    Hauptkonto samt Unterkonten, das die Bank im Namen oder als Institut trägt."""
    accounts = ledger.accounts(conn, user_id)
    wanted = re.sub(r"\s", "", iban or "").upper()
    if len(wanted) >= 6:
        hits = []
        for acc in accounts:
            own = re.sub(r"\s", "", acc["iban"]).upper()
            if not own:
                continue
            german = re.fullmatch(r"(\d{8})/(\d{1,10})", wanted)        # deutsche Schreibweise Bankleitzahl/Kontonummer
            if own == wanted or (german and own[4:] == german.group(1) + german.group(2).zfill(10)):
                hits.append(acc)
        return hits, True
    if hint:
        heads = [acc for acc in accounts if acc["parent_id"] is None and not acc["closed"]
                 and any(word in (acc["name"] + " " + acc["institution"]).casefold() for word in hint)]
        if len(heads) == 1:
            return _family(accounts, heads[0]["id"]), False
    return [], False


def match_account(conn, iban, user_id, currency="", part="", hint=()):
    """Das Konto des Benutzers für einen Auszug – nur wenn genau eines passt.

    Teilen sich mehrere Konten eine Nummer (ein Konto je Währung bei derselben IBAN), entscheidet die Währung, danach
    der Teil des Kontos: Das Sparguthaben gehört aufs Konto der Art «Sparkonto», alles andere nicht dorthin.
    Ohne Kontonummer (``hint``) muss die Währung stimmen.
    """
    hits, by_number = _candidates(conn, iban, user_id, hint)
    if currency and (len(hits) > 1 or not by_number):
        hits = [acc for acc in hits if acc["currency"] == currency]
    if part == SAVINGS:
        hits = [acc for acc in hits if acc["kind"] == SAVINGS and (not currency or acc["currency"] == currency)]
    elif len(hits) > 1:
        hits = [acc for acc in hits if acc["kind"] != SAVINGS] or hits
    return hits[0]["id"] if len(hits) == 1 else None


def suggest_head(conn, imp, user_id):
    """Das Hauptkonto, unter das ein Unterkonto für diesen Auszug gehört – wenn es eindeutig ist; sonst None."""
    hits, _ = _candidates(conn, imp["iban"], user_id, hints(imp["format"]))
    heads = {acc["parent_id"] or acc["id"] for acc in hits}
    return heads.pop() if len(heads) == 1 else None


def create_sub_account(conn, imp, head_id, user_id, name):
    """Legt für einen offenen Auszug ohne Konto ein Unterkonto in seiner Währung an und ordnet ihn zu."""
    if imp["status"] != "pending":
        raise Invalid("imp.err_done")
    head = next((h for h in ledger.heads(conn, user_id) if h["id"] == head_id), None)
    if head is None:
        raise Invalid("hh.parent_invalid")
    if imp["currency"] not in money.CURRENCIES:
        raise Invalid("hh.currency_invalid")
    kind = SAVINGS if imp["part"] == SAVINGS and any(k["key"] == SAVINGS for k in ledger.kinds(conn)) else head["kind"]
    try:
        account_id = ledger.add_sub_account(conn, head, user_id, name, imp["currency"], kind)
    except ledger.Invalid as exc:
        raise Invalid(exc.key, **exc.kw)
    set_account(conn, imp, account_id, user_id)
    return account_id


# --------------------------------------------------------------------------- #
# Hochladen
# --------------------------------------------------------------------------- #

def store_upload(conn, user_id, filename, data, statements=None):
    """Liest eine Datei, legt je Auszug einen Import an und stellt die Datei in den Eingang. Wirft ParseError.
    ``statements``: die Auszüge der Datei, wenn sie schon gelesen ist."""
    statements = importers.parse(data, filename) if statements is None else statements
    digest = hashlib.sha256(data).hexdigest()
    name = _safe_name(filename)
    stored = "{}/{}-{}".format(INBOX, digest[:16], name)
    path = config.DOCS_DIR / stored
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    ids = []
    for st in statements:
        account_id = match_account(conn, st.iban, user_id, st.currency, st.part, hints(st.format))
        cur = conn.execute(
            "INSERT INTO imports (tenant_id, account_id, user_id, filename, format, sha256, size, stored_path, iban, currency, "
            "date_from, date_to, opening, opening_date, closing, closing_date, notes, holder, part) "
            "VALUES (tenant(),?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (account_id, user_id or None, name, st.format, digest, len(data), stored, st.iban[:40], st.currency[:3],
             st.date_from, st.date_to, None if st.opening is None else str(st.opening), st.opening_date,
             None if st.closing is None else str(st.closing), st.closing_date, ",".join(st.notes),
             ledger.clean_holder(st.owner), st.part if st.part == SAVINGS else ""))
        conn.executemany(
            "INSERT INTO import_rows (import_id, pos, booked_on, value_on, amount, counterparty, text, bank_ref, kind) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            [(cur.lastrowid, pos, r.booked_on, r.value_on, str(r.amount), r.counterparty[:200], r.text[:500],
              r.bank_ref[:35], r.kind if r.kind in ROW_KINDS else "") for pos, r in enumerate(st.rows)])
        ids.append(cur.lastrowid)
        if account_id:
            classify(conn, cur.lastrowid)
    return ids


def seen_before(conn, imp, user_id):
    """Wurde dieselbe Datei schon einmal eingelesen (in einen Import, den der Benutzer sieht)?"""
    return bool(conn.execute("SELECT 1 FROM imports i WHERE i.sha256=? AND i.status='done' AND i.id<>? AND " + VISIBLE,
                             (imp["sha256"], imp["id"], user_id, user_id)).fetchone())


# --------------------------------------------------------------------------- #
# Dubletten erkennen
# --------------------------------------------------------------------------- #

def classify(conn, import_id):
    """Ordnet die Zeilen eines offenen Imports ein: neu, schon vorhanden, mögliche Dublette.

    Schon vorhanden ist eine Zeile, wenn auf dem Konto eine Buchung mit demselben Merkmal steht – bei mehreren
    gleichen Zeilen (zweimal derselbe Betrag am selben Tag im selben Laden) zählt, wie viele es schon gibt.
    Eine mögliche Dublette hat denselben Betrag an einem nahen Tag und ist entweder von Hand erfasst oder stammt
    aus einer Datei anderen Formats und hat einen ähnlichen Text; über sie entscheidet der Benutzer.
    """
    imp = conn.execute("SELECT i.*, a.currency AS account_currency FROM imports i JOIN accounts a ON a.id=i.account_id "
                       "WHERE i.id=? AND i.tenant_id=tenant() AND i.status='pending'", (import_id,)).fetchone()
    if not imp:
        return
    account_id, currency = imp["account_id"], imp["account_currency"]
    rows = conn.execute("SELECT * FROM import_rows WHERE import_id=? ORDER BY pos", (import_id,)).fetchall()
    known = Counter(dict(conn.execute("SELECT fingerprint, COUNT(*) FROM transactions WHERE account_id=? "
                                      "AND fingerprint IS NOT NULL GROUP BY fingerprint", (account_id,)).fetchall()))
    seen, taken, updates = Counter(), set(), []
    for row in rows:
        minor = to_minor(row["amount"], currency)
        if minor is None:
            updates.append(("error", None, "", None, row["id"]))
            continue
        mark = fingerprint(row["booked_on"], minor, row["counterparty"], row["text"], row["bank_ref"])
        seen[mark] += 1
        status, match = "new", None
        if known[mark] >= seen[mark]:
            status = "duplicate"
        elif row["bank_ref"] and conn.execute("SELECT 1 FROM transactions WHERE account_id=? AND bank_ref=? AND amount=?",
                                              (account_id, row["bank_ref"], minor)).fetchone():
            status = "duplicate"
        else:
            day = date.fromisoformat(row["booked_on"])
            for other in conn.execute(
                    "SELECT t.id, t.counterparty, t.text, t.source, t.fingerprint, o.format FROM transactions t "
                    "LEFT JOIN imports o ON o.id=t.import_id AND o.tenant_id=tenant() WHERE t.account_id=? AND t.amount=? "
                    "AND t.booked_on BETWEEN ? AND ? ORDER BY ABS(julianday(t.booked_on) - julianday(?)), t.id",
                    (account_id, minor, (day - timedelta(days=NEAR_DAYS)).isoformat(),
                     (day + timedelta(days=NEAR_DAYS)).isoformat(), row["booked_on"])):
                if other["id"] in taken or other["fingerprint"] == mark:
                    continue
                mine = _norm(row["counterparty"] + " " + row["text"])
                theirs = _norm(other["counterparty"] + " " + other["text"])
                # Im selben Format entscheidet das Merkmal: Der tägliche Kaffee zum selben Preis ist keine Dublette.
                # Ähnliche Texte zählen nur zwischen verschiedenen Formaten (erst MT942, später der Monatsauszug).
                # Zwei Formate derselben Bank (Auszug als PDF, Export als CSV) schreiben dieselbe Buchung so
                # verschieden, dass der Text nichts sagt: Dort reichen Betrag und naher Tag für die Rückfrage.
                same_bank = other["format"] != imp["format"] and BANK.get(imp["format"]) \
                    and BANK.get(other["format"]) == BANK.get(imp["format"])
                if other["source"] == "manual" or same_bank or (
                        other["format"] != imp["format"] and SequenceMatcher(None, mine, theirs).ratio() >= SIMILAR):
                    status, match = "possible", other["id"]
                    taken.add(other["id"])
                    break
        updates.append((status, minor, mark, match, row["id"]))
    conn.executemany("UPDATE import_rows SET status=?, minor=?, fingerprint=?, match_id=? WHERE id=?", updates)


# --------------------------------------------------------------------------- #
# Ansehen
# --------------------------------------------------------------------------- #

_IMPORTS = """
SELECT i.*, a.name AS account_name, a.currency AS account_currency, u.username, u.display_name,
       (SELECT COUNT(*) FROM import_rows r WHERE r.import_id=i.id) AS n_rows,
       (SELECT COUNT(*) FROM import_rows r WHERE r.import_id=i.id AND r.status='new') AS n_new,
       (SELECT COUNT(*) FROM import_rows r WHERE r.import_id=i.id AND r.status='duplicate') AS n_duplicate,
       (SELECT COUNT(*) FROM import_rows r WHERE r.import_id=i.id AND r.status='possible') AS n_possible,
       (SELECT COUNT(*) FROM import_rows r WHERE r.import_id=i.id AND r.status='error') AS n_error,
       (SELECT COUNT(*) FROM import_rows r WHERE r.import_id=i.id AND r.status='imported') AS n_imported,
       (SELECT COUNT(*) FROM import_rows r WHERE r.import_id=i.id AND r.status='skipped') AS n_skipped
FROM imports i LEFT JOIN accounts a ON a.id=i.account_id LEFT JOIN users u ON u.id=i.user_id
WHERE """ + VISIBLE


def _decorate(imp):
    imp = dict(imp)
    imp["format_label"] = importers.FORMATS.get(imp["format"], imp["format"])
    imp["notes"] = [n for n in imp["notes"].split(",") if n]
    imp["user_label"] = imp["display_name"] or imp["username"] or ""
    currency = imp["account_currency"] or imp["currency"]
    for key in ("opening", "closing"):          # Salden der Bank zur Anzeige: «CHF 7’362.65»
        minor = to_minor(imp[key], currency) if imp[key] is not None and currency in money.CURRENCIES else None
        imp[key + "_shown"] = money.fmt(minor, currency) if minor is not None else \
            "{} {}".format(currency, imp[key] or "").strip()
    return imp


def listing(conn, user_id, status, limit=200):
    order = " AND i.status=? ORDER BY " + ("i.id" if status == "pending" else "i.finished_at DESC, i.id DESC") + " LIMIT ?"
    return [_decorate(r) for r in conn.execute(_IMPORTS + order, (user_id, user_id, status, limit))]


def get(conn, import_id, user_id):
    """Der Import, wenn der Benutzer ihn sieht. Bei einem offenen Import sind die Zeilen frisch eingeordnet."""
    if conn.execute("SELECT 1 FROM imports WHERE id=? AND tenant_id=tenant() AND status='pending' AND account_id IS NOT NULL",
                    (import_id,)).fetchone():
        classify(conn, import_id)
    row = conn.execute(_IMPORTS + " AND i.id=?", (user_id, user_id, import_id)).fetchone()
    return _decorate(row) if row else None


def rows(conn, imp, user_id):
    """Die Zeilen eines Imports für die Anzeige (höchstens PREVIEW; was zu entscheiden ist, zuerst)."""
    order = "CASE r.status WHEN 'possible' THEN 0 WHEN 'error' THEN 1 ELSE 2 END, r.pos"
    result = [dict(r) for r in conn.execute(
        "SELECT r.*, m.booked_on AS match_day, m.counterparty AS match_party, m.text AS match_text, "
        "m.source AS match_source FROM import_rows r LEFT JOIN transactions m ON m.id=r.match_id "
        "WHERE r.import_id=? ORDER BY " + order + " LIMIT ?", (imp["id"], PREVIEW))]
    currency = imp["account_currency"] or imp["currency"]
    for r in result:
        r["shown"] = money.fmt(r["minor"], currency, plus=True) if r["minor"] is not None else \
            "{} {}".format(currency, r["amount"]).strip()
        r["positive"] = Decimal(r["amount"]) > 0
    return result


def balance_check(conn, imp):
    """Stimmt der Saldo des Kontos am Ende des Auszugs mit dem der Bank überein? (Betrag der Bank, Abweichung) oder None"""
    if imp["closing"] is None or not imp["account_id"] or not imp["closing_date"]:
        return None
    currency = imp["account_currency"]
    bank = to_minor(imp["closing"], currency)
    if bank is None:
        return None
    mine = conn.execute("SELECT a.opening_balance + COALESCE((SELECT SUM(t.amount) FROM transactions t WHERE "
                        "t.account_id=a.id AND t.booked_on<=?), 0) FROM accounts a WHERE a.id=? AND a.tenant_id=tenant()",
                        (imp["closing_date"], imp["account_id"])).fetchone()[0]
    return {"bank": bank, "diff": mine - bank, "currency": currency, "day": imp["closing_date"]}


def can_take_opening(conn, imp):
    """Der Anfangssaldo des Auszugs lässt sich übernehmen, solange das Konto leer ist und keinen eigenen hat."""
    if imp["opening"] is None or not imp["account_id"]:
        return False
    acc = conn.execute("SELECT opening_balance, (SELECT COUNT(*) FROM transactions t WHERE t.account_id=a.id) AS n "
                       "FROM accounts a WHERE a.id=? AND a.tenant_id=tenant()", (imp["account_id"],)).fetchone()
    return acc["opening_balance"] == 0 and acc["n"] == 0 and to_minor(imp["opening"], imp["account_currency"]) is not None


# --------------------------------------------------------------------------- #
# Zuordnen, einlesen, verwerfen
# --------------------------------------------------------------------------- #

def clear(imp):
    """Kann der Import ohne Rückfrage eingelesen werden? Konto bekannt, Währung passt, nichts zu entscheiden."""
    return bool(imp["account_id"]) and not imp["n_possible"] and not imp["n_error"] and \
        (not imp["currency"] or imp["currency"] == imp["account_currency"])


def set_account(conn, imp, account_id, user_id):
    acc = ledger.account(conn, account_id, user_id)
    if not acc or acc["closed"]:
        raise Invalid("hh.account_required")
    conn.execute("UPDATE imports SET account_id=? WHERE id=? AND tenant_id=tenant() AND status='pending'", (acc["id"], imp["id"]))
    conn.execute("UPDATE import_rows SET status='new', match_id=NULL WHERE import_id=?", (imp["id"],))
    classify(conn, imp["id"])


def confirm(conn, imp, user_id, include=(), take_opening=False):
    """Liest einen offenen Import ein: alle neuen Zeilen, dazu aus ``include`` die möglichen Dubletten und,
    wenn der Benutzer es ausdrücklich will, auch Zeilen, die als schon vorhanden gelten.

    Gibt die Zahl der angelegten Buchungen zurück.
    """
    if imp["status"] != "pending":
        raise Invalid("imp.err_done")
    acc = ledger.account(conn, imp["account_id"], user_id) if imp["account_id"] else None
    if not acc:
        raise Invalid("hh.account_required")
    if imp["currency"] and imp["currency"] != acc["currency"]:
        raise Invalid("imp.err_currency", file=imp["currency"], account=acc["currency"])
    opening = can_take_opening(conn, imp) and take_opening
    classify(conn, imp["id"])        # der Stand kann sich seit der Vorschau geändert haben
    include = set(include)
    count, created = 0, []
    for row in conn.execute("SELECT * FROM import_rows WHERE import_id=? ORDER BY pos", (imp["id"],)).fetchall():
        if row["status"] == "new" or (row["status"] in ("possible", "duplicate") and row["id"] in include):
            # Nennt die Datei die Art (Übertrag zwischen den eigenen Währungen, Kauf fürs Depot), gilt sie – die
            # Automatik darf sie später noch ändern, zählt die Buchung aber nicht mehr zu den offenen.
            kind = row["kind"] if row["kind"] in ROW_KINDS else ""
            tx_id = conn.execute(
                "INSERT INTO transactions (account_id, booked_on, value_on, amount, counterparty, text, type, source, "
                "created_by, import_id, fingerprint, bank_ref, classified_by) VALUES (?,?,?,?,?,?,?,'import',?,?,?,?,?)",
                (acc["id"], row["booked_on"], row["value_on"], row["minor"], row["counterparty"], row["text"],
                 kind or ("income" if row["minor"] > 0 else "expense"), user_id or None, imp["id"], row["fingerprint"],
                 row["bank_ref"] or None, ROW_KINDS.get(kind, ""))).lastrowid
            conn.execute("UPDATE import_rows SET status='imported', transaction_id=? WHERE id=?", (tx_id, row["id"]))
            created.append(tx_id)
            count += 1
        elif row["status"] in ("possible", "error"):
            conn.execute("UPDATE import_rows SET status='skipped' WHERE id=?", (row["id"],))
    if opening:
        conn.execute("UPDATE accounts SET opening_balance=?, opening_date=? WHERE id=? AND tenant_id=tenant()",
                     (to_minor(imp["opening"], acc["currency"]), imp["opening_date"], acc["id"]))
    if imp["holder"] and not acc["holder"]:    # der Kontoinhaber laut Bank, solange beim Konto keiner steht
        conn.execute("UPDATE accounts SET holder=? WHERE id=? AND tenant_id=tenant()", (imp["holder"], acc["id"]))
    sorting.classify_new(conn, created)       # Überträge erkennen, bekannte Gegenparteien einordnen
    stored = _file_document(imp, acc["id"])
    conn.execute("UPDATE imports SET status='done', finished_at=datetime('now'), stored_path=? WHERE id=? AND tenant_id=tenant()",
                 (stored, imp["id"]))
    _clean_inbox(conn, imp["stored_path"])
    return count


def discard(conn, imp):
    if imp["status"] != "pending":
        raise Invalid("imp.err_done")
    conn.execute("DELETE FROM imports WHERE id=? AND tenant_id=tenant()", (imp["id"],))
    _clean_inbox(conn, imp["stored_path"])


def left(conn, imp, user_id):
    """Die Buchungen aus diesem Import, die es noch gibt – auf Konten, die der Benutzer sieht: [(Nummer, Konto)]"""
    return [tuple(r) for r in conn.execute(
        "SELECT t.id, t.account_id FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE t.import_id=? AND "
        + ledger.VISIBLE + " ORDER BY t.id", (imp["id"], user_id))]


def undo(conn, imp, user_id):
    """Nimmt einen eingelesenen Import zurück: löscht seine Buchungen (auch seither geänderte) und den Import.

    Das abgelegte Dokument bleibt liegen. Gibt (Zahl der gelöschten Buchungen, leer gewordenes Konto mit
    Anfangssaldo oder None) zurück.
    """
    if imp["status"] != "done":
        raise Invalid("imp.err_open")
    found = left(conn, imp, user_id)
    count = ledger.delete_transactions(conn, [tx_id for tx_id, _ in found])
    conn.execute("DELETE FROM imports WHERE id=? AND tenant_id=tenant()", (imp["id"],))
    return count, ledger.emptied(conn, sorted({account_id for _, account_id in found} | {imp["account_id"]} - {None}))


def _file_document(imp, account_id):
    """Legt das Dokument beim Konto ab: dokumente/konto-<Nr>/<Jahr>/<Datei>. Gibt den Pfad ab «dokumente» zurück."""
    source = config.DOCS_DIR / imp["stored_path"]
    if not imp["stored_path"] or not source.is_file():
        return ""
    year = (imp["date_to"] or date.today().isoformat())[:4]
    folder = config.DOCS_DIR / "konto-{}".format(account_id) / year
    folder.mkdir(parents=True, exist_ok=True)
    target, number = folder / imp["filename"], 1
    while target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() == imp["sha256"]:
            return str(target.relative_to(config.DOCS_DIR))          # dieselbe Datei liegt schon da
        number += 1
        stem, dot, ext = imp["filename"].rpartition(".")
        target = folder / ("{}-{}.{}".format(stem, number, ext) if dot else "{}-{}".format(imp["filename"], number))
    shutil.copyfile(source, target)
    return str(target.relative_to(config.DOCS_DIR))


def _clean_inbox(conn, stored):
    """Räumt die Datei aus dem Eingang, sobald kein offener Import mehr auf sie zeigt – in keinem Mandanten: Dieselbe
    Datei kann in zweien warten."""
    if stored.startswith(INBOX + "/") and not conn.execute(
            "SELECT 1 FROM imports WHERE stored_path=? AND status='pending'", (stored,)).fetchone():
        (config.DOCS_DIR / stored).unlink(missing_ok=True)


def document(imp):
    """Pfad des abgelegten Dokuments, wenn es im Ablage-Ordner liegt; sonst None."""
    if not imp["stored_path"]:
        return None
    root = config.DOCS_DIR.resolve()
    path = (root / imp["stored_path"]).resolve()
    return path if path.is_file() and root in path.parents else None


def summary(conn, user, t):
    """Kennzahlen fürs Dashboard."""
    row = conn.execute("SELECT SUM(i.status='pending'), MAX(CASE WHEN i.status='done' THEN i.finished_at END) "
                       "FROM imports i WHERE " + VISIBLE, (user["id"], user["id"])).fetchone()
    if not row or (not row[0] and not row[1]):
        return []
    figures = [(t("imp.pending"), str(row[0] or 0))]
    if row[1]:
        figures.append((t("imp.last"), ".".join(reversed(row[1][:10].split("-")))))
    return figures
