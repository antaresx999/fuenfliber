"""Sprachmodell für die Einordnung: Einstellungen, Auftrag, Auswertung der Antwort.

Gefragt wird nur nach Gegenparteien, für die es noch keine Regel gibt, und jede nur einmal: Die Antwort wird als
Regel gespeichert. Hinaus gehen je Gegenpartei eine Beispiel-Buchung mit Gegenpartei, Buchungstext (lange
Ziffernfolgen unkenntlich), Richtung und gerundetem Betrag – dazu die Liste der Kategorien. Keine Kontonummern,
keine Salden, keine Namen von Konten oder Benutzern.

Der Anbieter ist wählbar: die Claude-API (app/llm_anthropic.py), ein eigener Dienst mit OpenAI-kompatibler
Schnittstelle wie Ollama (app/llm_local.py) – oder aus.
"""
import json
import logging
import os
import re
import threading
from datetime import datetime

from . import classify, config, db, ledger

log = logging.getLogger("fuenfliber.llm")

PROVIDERS = ("off", "anthropic", "local")
DEFAULT_MODEL = "claude-opus-5-5"
# review: Antworten warten als Vorschläge auf eine Bestätigung, statt gleich als Regel zu gelten
# no_think: Der eigene Dienst soll ohne «Nachdenken» antworten (reasoning_effort = none) – ohne das brauchen
#           kleine Modelle auf einem Rechner ohne Grafikkarte Minuten je Antwort
DEFAULTS = {"provider": "off", "model": "", "base_url": "", "api_key": "", "auto": True, "review": True, "no_think": True}
BATCH = 40             # so viele Gegenparteien gehen in eine Anfrage
PER_RUN = 200          # und so viele höchstens in einen Lauf

SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"},
                       "type": {"type": "string", "enum": list(ledger.TYPES)},
                       "category_id": {"type": "integer"}},
        "required": ["id", "type", "category_id"],
        "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}

SYSTEM = """You sort the bank transactions of a private household into a type and a category. The result feeds a \
household ledger; each answer is stored as a rule and applied to every later transaction with the same counterparty, \
so a wrong category repeats itself, while a missing one is simply asked about again by the user. When in doubt, \
leave the category out.

Types:
- expense: money spent on goods, services, fees, taxes, insurance
- salary: wages or salary from an employer (only for incoming money)
- income: any other incoming money, such as sales, interest, gifts, or money back from private persons
- transfer: movement between the household's own accounts, including paying the credit card bill
- loan: instalment or payout of a loan, mortgage amortisation, leasing
- investment: buying or selling securities, payments into or out of a brokerage or pension account

Categories, as "id: group › category" (a line without "›" is a group):
{categories}

Each transaction has an id, a direction ("out" = money left the account, "in" = money arrived), a rounded amount, \
the counterparty and the bank's booking text. The texts come from Swiss and German banks and are often abbreviated \
or cut off. For every transaction return its id, one type, and category_id: the most specific category that clearly \
fits, the id of a group if only the group fits, or 0 if nothing clearly fits. Transfers, loans and investments get \
category_id 0."""


class LLMError(RuntimeError):
    """Die Anfrage ans Sprachmodell ist gescheitert; ``key`` ist ein Schlüssel der Sprachdateien."""

    def __init__(self, key, **kw):
        super().__init__(key)
        self.key, self.kw = key, kw


# --------------------------------------------------------------------------- #
# Einstellungen (ausserhalb der Datenbank: Der Schlüssel der API geht so nicht in die Sicherung)
# --------------------------------------------------------------------------- #

def _path():
    return config.DATA_DIR / "sprachmodell.json"


def settings():
    try:
        stored = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    st = {key: stored.get(key, default) for key, default in DEFAULTS.items()}
    if st["provider"] not in PROVIDERS:
        st["provider"] = "off"
    return st


def update(form):
    """Übernimmt das Formular der Einstellungen. Der Schlüssel ändert sich nur, wenn einer eingetragen ist."""
    st = settings()
    provider = form.get("provider") if form.get("provider") in PROVIDERS else "off"
    base_url = (form.get("base_url") or "").strip()
    if provider == "local" and not re.fullmatch(r"https?://[^\s]+", base_url):
        raise LLMError("cls.err_url")
    st.update(provider=provider, model=(form.get("model") or "").strip()[:100], base_url=base_url[:300],
              auto=form.get("auto") == "1", review=form.get("review") == "1", no_think=form.get("no_think") == "1")
    if form.get("api_key"):
        st["api_key"] = str(form.get("api_key")).strip()
    if form.get("clear_key") == "1":
        st["api_key"] = ""
    fd = os.open(_path(), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(st, fh, indent=1)
    return st


def model_of(st):
    return st["model"] or (DEFAULT_MODEL if st["provider"] == "anthropic" else "")


def enabled(st=None):
    st = st or settings()
    return st["provider"] == "anthropic" or (st["provider"] == "local" and bool(st["base_url"]) and bool(st["model"]))


# --------------------------------------------------------------------------- #
# Auftrag und Antwort
# --------------------------------------------------------------------------- #

def mask(text):
    """Lange Ziffernfolgen (Telefon-, Karten-, Referenznummern) unkenntlich machen."""
    return re.sub(r"\+?\d[\d ]{4,}\d", "…", text or "")


def category_lines(conn):
    lines = []
    for group in ledger.categories(conn, 0):
        lines.append("{}: {}".format(group["id"], group["name"]))
        lines += ["{}: {} › {}".format(c["id"], group["name"], c["name"]) for c in group["children"]]
    return "\n".join(lines)


def build_items(unknowns):
    from . import money
    return [{"id": index, "direction": "in" if u["amount"] > 0 else "out",
             "amount": round(abs(u["amount"]) / 10 ** money.exponent(u["currency"])), "currency": u["currency"],
             "counterparty": mask(u["counterparty"]), "text": mask(u["text"])[:300]}
            for index, u in enumerate(unknowns)]


def parse_answer(text, count, category_ids):
    """Antwort des Modells -> {id: (Art, Kategorie oder None)}. Was nicht zum Auftrag passt, fällt weg."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        match = re.search(r"\{.*\}", text or "", re.S)      # lokale Modelle setzen gern Text um das JSON
        try:
            data = json.loads(match.group(0)) if match else None
        except ValueError:
            data = None
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise LLMError("cls.err_answer")
    result = {}
    for item in data["items"]:
        if not isinstance(item, dict):
            continue
        index, kind, category = item.get("id"), item.get("type"), item.get("category_id")
        if isinstance(index, int) and 0 <= index < count and kind in ledger.TYPES:
            result[index] = (kind, category if category in category_ids else None)
    return result


def ask(st, system, items):
    """Schickt einen Stapel ans gewählte Modell und gibt dessen Antworttext zurück."""
    user = json.dumps({"transactions": items}, ensure_ascii=False)
    if st["provider"] == "anthropic":
        from . import llm_anthropic
        return llm_anthropic.ask(st, system, user, SCHEMA)
    if st["provider"] == "local":
        from . import llm_local
        return llm_local.ask(st, system, user)
    raise LLMError("cls.err_off")


# --------------------------------------------------------------------------- #
# Lauf
# --------------------------------------------------------------------------- #

_lock = threading.Lock()
# tenants: die Mandanten des letzten Laufs – nur dort zeigt die Seite der Einordnung sein Ergebnis
state = {"running": False, "last": "", "error": "", "asked": 0, "classified": 0, "proposed": 0, "tenants": ()}


def state_for(tenant_id):
    """Der Stand des letzten Laufs, wie ihn ein Mandant sehen darf: seine Zahlen nur, wenn der Lauf ihm galt."""
    if tenant_id in state["tenants"]:
        return dict(state)
    return dict(state, last="", error="", asked=0, classified=0, proposed=0)


def run():
    """Fragt das Modell nach allen Gegenparteien ohne Regel – im Mandanten, in dem gerade gearbeitet wird. Gibt
    (Gefragte, Eingeordnete, Vorschläge) zurück.

    Mit der Einstellung «erst bestätigen» werden die Antworten Vorschläge und ordnen noch nichts ein; sonst gelten
    sie sofort als Regel. Wirft LLMError. Die Anfrage selbst läuft ausserhalb der Datenbank, damit währenddessen
    niemand warten muss.
    """
    st = settings()
    if not enabled(st):
        raise LLMError("cls.err_off")
    with db.get() as conn:
        unknowns = classify.unknown(conn, PER_RUN)
        system = SYSTEM.format(categories=category_lines(conn))
        category_ids = {r[0] for r in conn.execute("SELECT id FROM categories WHERE tenant_id=tenant()")}
    answers = {}
    for start in range(0, len(unknowns), BATCH):
        batch = unknowns[start:start + BATCH]
        found = parse_answer(ask(st, system, build_items(batch)), len(batch), category_ids)
        answers.update({start + index: value for index, value in found.items()})
    proposed = 0
    with db.get() as conn:
        for index, (kind, category_id) in answers.items():
            u = unknowns[index]
            # Was inzwischen ein Benutzer geregelt hat, geht vor
            if conn.execute("SELECT 1 FROM rules WHERE tenant_id=tenant() AND pattern=? AND mode='exact' AND account_id IS ?",
                            (u["key"], u["account_id"])).fetchone():
                continue
            if category_id and not ledger.category(conn, category_id):
                category_id = None
            classify.save_rule(conn, u["key"], "exact", kind, category_id, "llm", u["account_id"],
                               state="proposed" if st["review"] else "active")
            proposed += 1 if st["review"] else 0
        classified = classify.apply_rules(conn)
    return len(unknowns), classified, proposed


def run_and_record(tenant_ids=None):
    """Ein Lauf für die genannten Mandanten, einer nach dem anderen – ohne Angabe für den, in dem gearbeitet wird."""
    tenant_ids = [db.tenant()] if tenant_ids is None else list(tenant_ids)
    if not _lock.acquire(blocking=False):
        return
    state.update(running=True, tenants=tuple(tenant_ids))
    try:
        asked = classified = proposed = 0
        for tenant_id in tenant_ids:
            with db.use_tenant(tenant_id):
                done = run()
            asked, classified, proposed = asked + done[0], classified + done[1], proposed + done[2]
        state.update(error="", asked=asked, classified=classified, proposed=proposed)
    except LLMError as exc:
        state.update(error=json.dumps({"key": exc.key, "kw": exc.kw}))
        log.warning("Sprachmodell: %s %s", exc.key, exc.kw)
    except Exception as exc:        # ein Fehler hier darf den Dienst nicht mitreissen
        state.update(error=json.dumps({"key": "cls.err_other", "kw": {"reason": str(exc)[:300]}}))
        log.exception("Sprachmodell")
    finally:
        state.update(running=False, last=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        _lock.release()


def start_in_background(tenant_ids=None):
    """Startet einen Lauf im Hintergrund, wenn ein Modell eingerichtet ist und keiner läuft – für den Mandanten, in
    dem gerade gearbeitet wird, oder für die genannten (der Eingangsordner)."""
    if not enabled() or state["running"]:
        return False
    tenant_ids = [db.tenant()] if tenant_ids is None else list(tenant_ids)
    threading.Thread(target=run_and_record, args=(tenant_ids,), name="llm", daemon=True).start()
    return True
