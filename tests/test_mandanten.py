"""Mandanten: abgeschlossene Haushaltsbücher in einer Installation.

Der wichtigste Teil dieser Tests ist die Trennung: Kein Benutzer sieht oder ändert etwas aus einem Mandanten, in dem
er nicht arbeitet – und in dem, in dem er gerade arbeitet, nichts aus einem anderen.
"""
import ast
import re
import sqlite3
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import budget, classify, config, db, depots, goals, importing, ledger, llm, loans, modules, taxes, tenants
from app.main import app

from . import musterdateien as m
from .conftest import GERMAN, login, user_id
from .test_eingang import drop, run
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account
from .test_import import NOVEMBER

APP = Path(__file__).resolve().parent.parent / "app"
YEAR = date.today().year
TODAY = date.today().isoformat()
ALL = {key: 2 for key in modules.KEYS}

# Tabellen, deren Zeilen einem Mandanten gehören (db.TENANT_TABLES und die umgebauten)
OWNED = ("accounts", "categories", "rules", "goals", "loans", "portfolios", "imports", "budget_years", "budget_lines",
         "budget_notes", "tax_years", "tax_payments", "tenant_settings", "user_rights")
TOUCH = re.compile(r"\b(FROM|JOIN|INTO|UPDATE)\s+({})\b(?:\s+(?:AS\s+)?(\w+)\s+ON\s+(\w+)\.id\s*=)?".format("|".join(OWNED)))
SCAN = re.compile(r"\bFROM\s+transactions\b")
# Woran eine Abfrage zeigt, dass sie beim Mandanten bleibt: die Funktion tenant() oder eine ausdrückliche Nummer –
# oder, für genau eine Tabelle, die Bedingung, die tenant() enthält: ledger.VISIBLE und ledger.OWN_TX für die Konten,
# depots.VISIBLE für die Depots, importing.VISIBLE für die Importe.
BOUND = ("tenant()", "tenant_id", "VISIBLE", "OWN_TX")
HOME = {"ledger.py": "accounts", "depots.py": "portfolios", "importing.py": "imports"}      # wem ein blosses «VISIBLE» gilt


def uncovered(filename, text):
    """Die Tabellen einer Anweisung, die Mandanten gehören und für die sie den Mandanten nicht nennt.

    Eine Tabelle, die nur über ihre Nummer an eine andere Zeile gehängt wird (JOIN x ON x.id=…), zählt nicht: Sie
    bringt keine Zeilen dazu, nur die eine, auf die schon verwiesen ist."""
    touched = {m.group(2) for m in TOUCH.finditer(text) if not (m.group(1) == "JOIN" and m.group(3) and m.group(3) == m.group(4))}
    if "tenant()" in text or "tenant_id" in text:
        return set()
    covered = set()
    if "ledger.VISIBLE" in text or "OWN_TX" in text:
        covered.add("accounts")
    if "depots.VISIBLE" in text:
        covered.add("portfolios")
    if re.search(r"(?<![.\w])VISIBLE", text) and filename in HOME:
        covered.add(HOME[filename])
    return touched - covered
# Buchungen: Wer sie über ihr Konto, ihre Nummer, ihren Import oder ihre Kategorie holt, ist über diese gebunden
KEYED = BOUND + ("account_id=?", "account_id=a.id", "account_id IN", "t.id=?", " id=?", "id IN", "import_id=?", "category_id=c.id",
                 "transaction_id=t.id")
# Mit Absicht über alle Mandanten: (Datei, Funktion) – jede mit ihrem Grund
GLOBAL = {
    ("ledger.py", "sole_owner_count"): "vor dem Löschen eines Benutzers: seine privaten Konten in allen Mandanten",
    ("depots.py", "sole_owner_count"): "dasselbe für private Depots",
    ("importing.py", "_clean_inbox"): "dieselbe Datei kann in zwei Mandanten warten",
    ("depots.py", "process_open_orders"): "Hintergrunddienst: sammelt die Aufträge aller Mandanten, führt jeden in seinem aus",
    ("depot_import.py", "store_from_inbox"): "Eingangsordner ohne Absender: sucht das Depot über die Depotnummer",
    ("fx.py", "needed"): "Wechselkurse sind gemeinsam",
    ("seed.py", "default_categories"): "Datenbank-Schritt 3, vor den Mandanten",
    ("depots.py", "import_musterdepot"): "liest eine fremde Datenbank («src»); was es hier anlegt, trägt tenant()",
}


def _statements(path):
    """Jede SQL-Anweisung einer Datei: (Funktion, Zeile, Quelltext des Ausdrucks, der sie zusammensetzt)."""
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    parent = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    seen = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
            continue
        if not (TOUCH.search(node.value) or SCAN.search(node.value)):
            continue
        top = node
        while not isinstance(parent[top], ast.stmt):
            top = parent[top]
        func = parent[top]
        while func is not None and not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func = parent.get(func)
        if id(top) not in seen:
            seen.add(id(top))
            yield (func.name if func else ""), top.lineno, ast.get_source_segment(source, top), \
                (ast.get_source_segment(source, func) if func else "")


# Setzt eine Funktion die Bedingung vorher in «where» zusammen, zählt, was dort steht
WHERE = re.compile(r"\bwhere\b[^\n]*=[^\n]*(?:VISIBLE|OWN_TX|_where\()")


def test_jede_abfrage_bleibt_beim_mandanten():
    """Liest den Quelltext: Jede Anweisung auf eine Tabelle, die Mandanten gehört, nennt den Mandanten. So fällt
    eine neue Abfrage auf, die es vergisst – bevor sie Daten eines anderen Mandanten zeigt."""
    for condition in (ledger.VISIBLE, ledger.OWN_TX, depots.VISIBLE, importing.VISIBLE):
        assert "tenant_id=tenant()" in condition
    loose, checked = [], 0
    for path in sorted(APP.rglob("*.py")):
        if path.name == "db.py":            # die Schritte der Datenbank und ihre Helfer
            continue
        for func, line, text, body in _statements(path):
            checked += 1
            if (path.name, func) in GLOBAL or WHERE.search(body):
                continue
            scan = SCAN.search(text) and not TOUCH.search(text) and not any(mark in text for mark in KEYED)
            if uncovered(path.name, text) or scan:
                loose.append("{}:{} {}(): {}".format(path.name, line, func, " ".join(text.split())[:150]))
    assert checked > 150
    assert not loose, "\n".join(loose)


# --------------------------------------------------------------------------- #
# Zwei Mandanten mit Inhalt
# --------------------------------------------------------------------------- #

def tenant_id_of(name):
    with db.get() as conn:
        return conn.execute("SELECT id FROM tenants WHERE name=?", (" ".join(name.split()),)).fetchone()[0]


def new_tenant(admin, name, categories="default", **kw):
    data = {"csrf": admin.csrf, "action": "create", "name": name, "categories": str(categories)}
    data.update(kw)
    r = admin.post("/admin/mandanten", data=data, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/mandanten", r.text
    return tenant_id_of(name)


def wipe_tenants():
    """Entfernt alle Mandanten ausser dem ersten samt Inhalt – die anderen Tests kennen nur den ersten."""
    with db.get() as conn:
        conn.execute("DELETE FROM transactions WHERE account_id IN (SELECT id FROM accounts WHERE tenant_id>1)")
        for table in ("imports", "goals", "loans", "portfolios", "tax_years", "budget_years", "rules", "accounts", "categories"):
            conn.execute("DELETE FROM {} WHERE tenant_id>1".format(table))
        conn.execute("UPDATE users SET tenant_id=NULL")
        conn.execute("DELETE FROM tenants WHERE id>1")
        # und was «fill» im ersten hinterlässt, das die Aufräum-Hilfe der anderen Tests nicht kennt
        conn.execute("DELETE FROM rules")        # auch was frühere Tests liegen liessen: Hier zählt, welche Regeln es gibt
        conn.execute("DELETE FROM categories WHERE name LIKE 'Qeins%' OR name='Untergeschoben'")


@pytest.fixture
def second(admin, clean):       # noqa: F811
    """Ein zweiter Mandant «Zweitbuch» neben dem ersten («Familie»). Danach ist er samt Inhalt wieder weg."""
    wipe_tenants()
    yield new_tenant(admin, "Zweitbuch")
    wipe_tenants()


def fill(tenant_id, mark, iban=""):
    """Legt in einem Mandanten von allem etwas an, jedes mit dem Kennwort ``mark`` im Namen. Gibt die Nummern zurück."""
    author = {"id": 1, "display_name": mark + " Verfasser"}
    days = {"start_on": "{}-01-01".format(YEAR), "due_on": "{}-12-31".format(YEAR)}
    with db.use_tenant(tenant_id), db.get() as conn:
        acc = ledger.save_account(conn, {"name": mark + " Konto", "kind": "bank", "currency": "CHF", "iban": iban,
                                         "holder": mark + " Inhaber", "institution": mark + " Bank", "opening_balance": "1000"}, 1)
        group = ledger.add_category(conn, mark + " Gruppe")
        cat = ledger.add_category(conn, mark + " Kategorie", group)
        tx = ledger.save_transaction(conn, {"account_id": str(acc), "amount": "12.35", "direction": "out", "booked_on": TODAY,
                                            "type": "expense", "counterparty": mark + " Laden", "text": mark + " Buchungstext",
                                            "note": mark + " Vermerk", "category_id": str(cat)}, 1)
        rule = classify.save_rule(conn, mark + " Regelwort", "contains", "expense", cat, "manual")
        line = budget.save_line(conn, YEAR, {"name": mark + " Zeile", "block": "fixed", "grp": mark + " Budgetgruppe",
                                             "rhythm": "M", "fill": "100", "first": "1"})
        assert budget.save_note(conn, YEAR, author, {"row": "page-budget", "month": "0", "text": mark + " Notiz"}) == "saved"
        goal = goals.save(conn, dict(days, name=mark + " Ziel", amount="1200"), 1)
        loan = loans.save(conn, {"name": mark + " Kredit", "lender": mark + " Geber", "amount": "5000", "instalment": "100",
                                 "start_on": days["start_on"]}, 1)
        pf = depots.save_portfolio(conn, {"name": mark + " Depot", "kind": "real", "currency": "CHF", "institution": mark + " Broker"}, 1)
        taxes.ensure_year(conn, YEAR)
        pay = taxes.add_payment(conn, {"year": str(YEAR), "level": "federal", "amount": "50", "paid_on": TODAY,
                                       "detail": mark + " Steuerzahlung"})
        # ein Auszug ohne passendes Konto: Er wartet «zu prüfen»
        imp, = importing.store_upload(conn, importing.SYSTEM, mark + "-auszug.sta",       # wie aus dem Eingangsordner: für alle
                                      m.mt940(NOVEMBER, iban="CH93007620116238529{:02d}".format(tenant_id)))
    return {"acc": acc, "group": group, "cat": cat, "tx": tx, "rule": rule, "line": line, "goal": goal, "loan": loan, "pf": pf,
            "pay": pay, "imp": imp}


def snapshot(tenant_id):
    """Alles, was einem Mandanten gehört – um zu zeigen, dass ein Versuch von aussen nichts geändert hat."""
    found = {}
    with db.get() as conn:
        for table in MODULE_TABLES:
            found[table] = [tuple(r) for r in conn.execute("SELECT * FROM {} WHERE tenant_id=? ORDER BY 1, 2, 3".format(table), (tenant_id,))]
        found["transactions"] = [tuple(r) for r in conn.execute(
            "SELECT t.* FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE a.tenant_id=? ORDER BY t.id", (tenant_id,))]
        found["budget_amounts"] = [tuple(r) for r in conn.execute(
            "SELECT b.* FROM budget_amounts b JOIN budget_lines l ON l.id=b.line_id WHERE l.tenant_id=? ORDER BY 1, 2", (tenant_id,))]
    return found


MODULE_TABLES = tuple(t for t in OWNED if t != "user_rights")
# Seiten ohne Nummer in der Adresse: Jede zeigt nur, was dem Mandanten gehört, in dem der Benutzer arbeitet
PAGES = ["/", "/haushalt", "/haushalt/buchungen", "/haushalt/buchungen/neu", "/haushalt/kategorien", "/haushalt/einordnung",
         "/haushalt/konten/neu", "/budget", "/budget?jahr={}".format(YEAR), "/budget/zeile/neu?jahr={}".format(YEAR), "/controlling",
         "/controlling?zeitraum={}".format(YEAR), "/depots", "/depots/neu", "/depots/titel", "/kredite", "/kredite/neu", "/planung",
         "/planung/neu", "/steuern", "/steuern/{}".format(YEAR), "/import", "/api/vermoegen/verlauf?range=max", "/konto"]
# Seiten mit einer Nummer: Mit der Nummer aus einem anderen Mandanten gibt es sie nicht
BY_ID = [("/haushalt/konten/{acc}", 404), ("/haushalt/konten/{acc}/bearbeiten", 404), ("/haushalt/buchungen/{tx}", 404),
         ("/budget/zeile/{line}", 404), ("/depots/{pf}", 404), ("/depots/{pf}/buchungen", 404), ("/depots/{pf}/einstellungen", 404),
         ("/depots/{pf}/konto", 404), ("/depots/api/{pf}/verlauf", 404), ("/import/{imp}", 404), ("/import/{imp}/datei", 404),
         ("/kredite/{loan}", 404), ("/planung/{goal}", 404),
         # Filter mit fremden Nummern: die Seite gibt es, sie zeigt aber nichts Fremdes
         ("/haushalt/buchungen?konto={acc}", 200), ("/haushalt/buchungen?kategorie={cat}", 200), ("/haushalt/buchungen/neu?konto={acc}", 200),
         ("/controlling?kategorie={cat}", 200), ("/haushalt/buchungen/loeschen?konto={acc}", None)]
SHOWN = ("Konto", "Inhaber", "Gruppe", "Kategorie", "Laden", "regelwort", "Zeile", "Budgetgruppe", "Notiz", "Ziel", "Kredit", "Depot",
         "Steuerzahlung")
FILES = ("-auszug.sta",)


def test_jeder_sieht_nur_seinen_mandanten(admin, make_user, second):
    one, two = fill(1, "Qeins"), fill(second, "Qzwei")
    anna, beat = make_user("m_anna", ALL), make_user("m_beat", ALL, tenant=second)
    for client, mine, theirs, foreign in ((anna, "qeins", "qzwei", two), (beat, "qzwei", "qeins", one)):
        seen = ""
        for url in PAGES:
            r = client.get(url)
            assert r.status_code == 200, url
            assert theirs not in r.text.lower(), url
            seen += r.text.lower()
        # die Probe prüft wirklich etwas: Das Eigene steht auf diesen Seiten
        for word in SHOWN:
            assert "{} {}".format(mine, word.lower()) in seen, word
        assert mine + FILES[0] in seen
        for url, status in BY_ID:
            r = client.get(url.format(**foreign), follow_redirects=False)
            assert status is None or r.status_code == status, url
            assert theirs not in r.text.lower(), url
        assert 'action="/mandant"' not in client.get("/").text         # ein einziger Mandant: keine Auswahl
    # der Wert des Vermögens gehört je zu einem Mandanten
    assert anna.get("/api/vermoegen/verlauf").json() == beat.get("/api/vermoegen/verlauf").json() != {"points": []}
    with db.use_tenant(1), db.get() as conn:
        ledger.save_transaction(conn, {"account_id": str(one["acc"]), "amount": "400", "direction": "in", "booked_on": TODAY}, 1)
    assert anna.get("/api/vermoegen/verlauf").json() != beat.get("/api/vermoegen/verlauf").json()
    # die Verwaltung der Mandanten ist Sache der Administratoren
    assert anna.get("/admin/mandanten").status_code == 403
    assert anna.post("/admin/mandanten", data={"csrf": anna.csrf, "action": "create", "name": "Heimlich"}).status_code == 403


def test_niemand_aendert_etwas_im_fremden_mandanten(admin, make_user, second):
    one, two = fill(1, "Qeins"), fill(second, "Qzwei")
    anna = make_user("m_carl", ALL)
    before, mine = snapshot(second), snapshot(1)

    def post(url, expect, **data):
        r = anna.post(url.format(**two), data=dict(data, csrf=anna.csrf), follow_redirects=False)
        assert r.status_code in (expect if isinstance(expect, tuple) else (expect,)), (url, data, r.status_code)
        return r

    post("/haushalt/konten/{acc}/bearbeiten", 404, name="Gekapert", kind="bank", currency="CHF")
    post("/haushalt/konten/{acc}/bearbeiten", 404, action="delete")
    post("/haushalt/konten/{acc}/abgleich", 404, day=TODAY, balance="1")
    post("/haushalt/buchungen/{tx}", 404, action="delete")
    post("/haushalt/buchungen/{tx}", 404, account_id=str(one["acc"]), amount="1", booked_on=TODAY, type="expense")
    post("/haushalt/buchungen/neu", (200, 400), account_id=str(two["acc"]), amount="5", direction="out", booked_on=TODAY, type="")
    post("/haushalt/buchungen/loeschen", (200, 303), tx=str(two["tx"]), confirm="1", expected="1")
    post("/haushalt/kategorien", 303, action="rename", id=str(two["cat"]), name="Gekapert")
    post("/haushalt/kategorien", 400, action="move", id=str(two["cat"]), parent=str(one["group"]), order="")
    post("/haushalt/kategorien", 303, action="delete", id=str(two["group"]))
    post("/haushalt/kategorien", 303, action="add", name="Untergeschoben", parent_id=str(two["group"]))
    post("/haushalt/einordnung", 404, action="delete", id=str(two["rule"]))
    post("/budget/zeile/{line}", 404, action="delete")
    post("/budget/zeile/{line}", 404, name="Gekapert", block="fixed")
    post("/budget", 400, action="move", year=str(YEAR), line=str(two["line"]), block="variable", grp="", order="")
    post("/planung/{goal}", 404, action="delete")
    post("/kredite/{loan}", 404, action="delete")
    post("/kredite/reihenfolge", 303, order=str(two["loan"]))
    post("/depots/{pf}/einstellungen", 404, name="Gekapert")
    post("/depots/{pf}/geld", 404, kind="deposit", amount="100", day=TODAY)
    post("/import/{imp}", 404, action="discard")
    post("/import/{imp}", 404, action="account", account_id=str(one["acc"]))
    post("/steuern", 404, action="payment_delete", id=str(two["pay"]))
    post("/steuern", 404, action="category", category_id=str(two["cat"]))
    assert snapshot(second) == before
    assert snapshot(1) == mine                 # und beim Versuch ist auch im eigenen nichts Falsches entstanden

    # Im eigenen Mandanten mit fremden Nummern arbeiten: Sie zählen nicht
    r = post("/haushalt/buchungen/neu", 303, account_id=str(one["acc"]), amount="7", direction="out", booked_on=TODAY, type="expense",
             category_id=str(two["cat"]), counterparty="Kiosk am Eck")
    post("/planung/neu", 303, name="Eigenes Ziel", amount="100", start_on=TODAY, due_on=TODAY, account_id=str(two["acc"]))
    post("/kredite/neu", 303, name="Eigener Kredit", amount="900", start_on=TODAY, account_id=str(two["acc"]))
    post("/budget/zeile/neu", 303, year=str(YEAR), name="Eigene Zeile", block="variable", fill="10", category_id=str(two["cat"]))
    with db.get() as conn:
        assert conn.execute("SELECT category_id FROM transactions WHERE counterparty='Kiosk am Eck'").fetchone()[0] is None
        assert conn.execute("SELECT account_id FROM goals WHERE name='Eigenes Ziel'").fetchone()[0] is None
        assert conn.execute("SELECT account_id FROM loans WHERE name='Eigener Kredit'").fetchone()[0] is None
        assert conn.execute("SELECT category_id, tenant_id FROM budget_lines WHERE name='Eigene Zeile'").fetchone()[:] == (None, 1)
    assert snapshot(second) == before


def test_gleiche_jahre_und_einstellungen_je_mandant(admin, second):
    """Budget- und Steuerjahre, Leitwährung, Reihenfolge der Blöcke und Steuer-Kategorie gehören je einem Mandanten."""
    fill(1, "Qeins"), fill(second, "Qzwei")
    with db.use_tenant(second), db.get() as conn:
        db.set_setting(conn, "base_currency", "EUR")
        assert budget.save_block_order(conn, "variable,fixed,saving,tax,income")
        assert budget.years(conn) == [YEAR] and len(budget.lines(conn, YEAR)) == 1
        assert [n["text"] for n in budget.notes(conn, YEAR)["page-budget"].values()] == ["Qzwei Notiz"]
        assert [p["detail"] for p in taxes.payments(conn, YEAR)] == ["Qzwei Steuerzahlung"]
        assert budget.delete_year(conn, YEAR) == 1
        conn.execute("DELETE FROM tax_years WHERE tenant_id=tenant() AND year=?", (YEAR,))
    with db.use_tenant(1), db.get() as conn:
        assert ledger.base_currency(conn) == "CHF" and budget.block_order(conn) == budget.MAIN
        assert [r["name"] for r in budget.lines(conn, YEAR)] == ["Qeins Zeile"]         # das Jahr des anderen ist gelöscht, dieses bleibt
        assert [n["text"] for n in budget.notes(conn, YEAR)["page-budget"].values()] == ["Qeins Notiz"]
        assert [p["detail"] for p in taxes.payments(conn, YEAR)] == ["Qeins Steuerzahlung"]
        # jeder Mandant hat seine Steuer-Kategorie: «Steuern» aus den eigenen Vorgabe-Kategorien
        mine = taxes.tax_category(conn)
        assert ledger.category(conn, mine)["name"] == "Steuern"
    with db.use_tenant(second), db.get() as conn:
        assert ledger.base_currency(conn) == "EUR" and budget.block_order(conn)[0] == "variable"
        assert taxes.tax_category(conn) != mine and ledger.category(conn, taxes.tax_category(conn))["name"] == "Steuern"
        assert ledger.category(conn, mine) is None


def test_automatik_bleibt_im_mandanten(admin, second):
    """Regeln, Lernen aus Korrekturen und das Erkennen von Überträgen greifen nie über die Grenze."""
    one, two = fill(1, "Qeins"), fill(second, "Qzwei")

    def book(tenant_id, account_id, amount, direction, party):
        with db.use_tenant(tenant_id), db.get() as conn:
            tx_id = ledger.save_transaction(conn, {"account_id": str(account_id), "amount": amount, "direction": direction,
                                                   "booked_on": TODAY, "type": "", "counterparty": party}, 1)
            conn.execute("UPDATE transactions SET classified_by='', category_id=NULL WHERE id=?", (tx_id,))      # wie aus einer Datei
            return tx_id

    def state(tx_id):
        with db.get() as conn:
            return tuple(conn.execute("SELECT type, category_id, peer_id, classified_by FROM transactions WHERE id=?", (tx_id,)).fetchone())

    # derselbe Betrag am selben Tag, hier hinaus und dort herein: kein Übertrag – es sind zwei Haushaltsbücher
    out, into = book(1, one["acc"], "500", "out", "Qeins Laden"), book(second, two["acc"], "500", "in", "Qeins Laden")
    for tenant_id in (1, second):
        with db.use_tenant(tenant_id), db.get() as conn:
            assert classify.detect_transfers(conn) == 0
    assert state(out)[2] is None and state(into)[2] is None
    # eine Regel des einen ordnet beim anderen nichts ein, und Lernen dort ändert hier nichts
    with db.use_tenant(1), db.get() as conn:
        classify.save_rule(conn, "Qeins Laden", "exact", "expense", one["cat"], "manual")
        assert classify.apply_rules(conn) == 1
        assert classify.unclassified(conn, 1) == 0
    assert state(out)[:2] == ("expense", one["cat"]) and state(into)[1] is None and state(into)[3] == ""
    with db.use_tenant(second), db.get() as conn:
        assert classify.apply_rules(conn) == 0 and classify.unclassified(conn, 1) == 1
        assert [u["counterparty"] for u in classify.unknown(conn)] == ["Qeins Laden"]
        conn.execute("UPDATE transactions SET type='income', category_id=?, classified_by='user' WHERE id=?", (two["cat"], into))
        assert classify.learn(conn, into) == ("qeins laden", 0)
        assert {r["pattern"] for r in classify.rules(conn, 1)} == {"qzwei regelwort", "qeins laden"}
    assert state(out)[:2] == ("expense", one["cat"])
    with db.use_tenant(1), db.get() as conn:
        assert {r["pattern"]: r["category_id"] for r in classify.rules(conn, 1)} == {"qeins regelwort": one["cat"], "qeins laden": one["cat"]}
        assert classify.learn(conn, into) is None           # eine Buchung des anderen Mandanten gibt es hier nicht
    # der Stand des Sprachmodells: Seine Zahlen sieht nur der Mandant, dem der Lauf galt
    llm.state.update(running=False, last="2026-01-01 10:00:00", asked=5, classified=3, proposed=2, error="", tenants=(second,))
    assert llm.state_for(second)["asked"] == 5 and llm.state_for(1)["asked"] == 0 and llm.state_for(1)["last"] == ""
    llm.state.update(last="", asked=0, classified=0, proposed=0, tenants=())


def test_eingangsordner_findet_den_mandanten(admin, second, monkeypatch):
    """Eine Datei aus dem Eingangsordner geht an den Mandanten, dessen Konto ihre Kontonummer trägt."""
    monkeypatch.setattr(llm, "start_in_background", lambda tenant_ids: asked.append(tenant_ids))
    asked = []
    two = fill(second, "Qzwei", iban=m.IBAN)
    drop("november.sta", m.mt940(NOVEMBER))
    assert run() == 1
    with db.get() as conn:
        rows = [tuple(r) for r in conn.execute("SELECT tenant_id, account_id, status FROM imports WHERE filename='november.sta'")]
        assert rows == [(second, two["acc"], "done")]
        assert conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id=? AND source='import'", (two["acc"],)).fetchone()[0] == 4
    assert asked == [[second]]
    # passt kein Konto, wartet die Datei beim ältesten Mandanten
    drop("fremd.sta", m.mt940(NOVEMBER, iban=m.IBAN_EUR, currency="EUR"))
    assert run() == 1
    with db.get() as conn:
        assert tuple(conn.execute("SELECT tenant_id, account_id, status FROM imports WHERE filename='fremd.sta'").fetchone()) == (1, None, "pending")
    assert "fremd.sta" in admin.get("/import").text


# --------------------------------------------------------------------------- #
# Wechseln, Rechte je Mandant, Verwaltung
# --------------------------------------------------------------------------- #

def switch(client, tenant_id, target="/"):
    return client.post("/mandant", data={"csrf": client.csrf, "mandant": str(tenant_id), "next": target}, follow_redirects=False)


def test_wechsel_und_rechte_je_mandant(admin, second):
    one, two = fill(1, "Qeins"), fill(second, "Qzwei")
    third = new_tenant(admin, "Drittbuch", categories="none")
    # Cora arbeitet in zwei Mandanten: im ersten schreibt sie im Haushaltsbuch und plant das Budget, im zweiten liest sie nur
    data = {"csrf": admin.csrf, "username": "m_cora", "display_name": "Cora", "password": "benutzer-passwort", "role": "user",
            "member_1": "1", "right_1_haushalt": "2", "right_1_budget": "2",
            "member_{}".format(second): "1", "right_{}_haushalt".format(second): "1",
            # Rechte ohne den Haken «arbeitet in …» zählen nicht
            "right_{}_haushalt".format(third): "2"}
    assert admin.post("/admin/benutzer/neu", data=data, follow_redirects=False).status_code == 303
    form = admin.get("/admin/benutzer/{}".format(user_id(admin, "m_cora"))).text
    assert 'name="member_1" value="1" data-member checked' in form and 'name="member_{}" value="1" data-member checked'.format(second) in form
    assert 'name="member_{}" value="1" data-member>'.format(third) in form
    assert 'name="right_{}_haushalt" value="1" aria-label="Zweitbuch – Haushaltsbuch: Lesen" checked'.format(second) in form
    assert "Familie, Zweitbuch" in admin.get("/admin/benutzer").text

    cora = TestClient(app, headers=GERMAN)
    assert login(cora, "m_cora", "benutzer-passwort").status_code == 303
    start = cora.get("/haushalt").text
    # sie beginnt im ältesten ihrer Mandanten; die Auswahl oben nennt ihre beiden – den dritten nicht
    assert "Qeins Konto" in start and "Qzwei" not in start and "Neues Konto" in start
    assert '<option value="1" selected>Familie</option>' in start and '<option value="{}">Zweitbuch</option>'.format(second) in start
    assert "Drittbuch" not in start and cora.get("/budget").status_code == 200

    # Wechsel aus einer Seite mit Nummer: Sie landet auf der Startseite desselben Moduls
    r = switch(cora, second, "/haushalt/konten/{}".format(one["acc"]))
    assert r.status_code == 303 and r.headers["location"] == "/haushalt"
    page = cora.get("/haushalt").text
    assert "Qzwei Konto" in page and "Qeins" not in page and "Neues Konto" not in page          # hier liest sie nur
    assert '<option value="{}" selected>Zweitbuch</option>'.format(second) in page
    assert cora.get("/haushalt/konten/{}".format(one["acc"])).status_code == 404                # das Konto von vorhin gibt es hier nicht
    assert cora.get("/haushalt/konten/{}".format(two["acc"])).status_code == 200
    assert cora.post("/haushalt/konten/neu", data={"csrf": cora.csrf, "name": "X", "kind": "bank", "currency": "CHF"}).status_code == 403
    assert cora.get("/budget").status_code == 403 and 'href="/budget"' not in page               # das Budget des zweiten darf sie nicht sehen
    # zurück aus dem Haushaltsbuch aufs Budget: Dort hat sie das Recht nur im ersten
    assert switch(cora, 1, "/budget").headers["location"] == "/budget"
    assert switch(cora, second, "/budget?jahr=2026").headers["location"] == "/"                  # ohne Recht dort: zur Übersicht
    assert switch(cora, second, "/konto").headers["location"] == "/konto"
    assert switch(cora, second, "https://example.org/").headers["location"] == "/"
    # in einen Mandanten, in dem sie nicht arbeitet, wechselt sie nicht – auch nicht mit dessen Nummer
    assert switch(cora, third).status_code == 404 and switch(cora, 9999).status_code == 404
    assert "Qzwei Konto" in cora.get("/haushalt").text
    assert cora.post("/mandant", data={"mandant": "1"}).status_code in (400, 403)                # ohne Formular-Token

    # die Wahl überdauert die Abmeldung: Sie beginnt wieder dort, wo sie zuletzt war
    again = TestClient(app, headers=GERMAN)
    assert login(again, "m_cora", "benutzer-passwort").status_code == 303
    assert "Qzwei Konto" in again.get("/haushalt").text
    # zwei Anmeldungen wechseln unabhängig voneinander
    assert switch(again, 1, "/haushalt").status_code == 303
    assert "Qeins Konto" in again.get("/haushalt").text and "Qzwei Konto" in cora.get("/haushalt").text

    # der Administrator arbeitet in allen Mandanten und schreibt überall
    assert all(name in admin.get("/").text for name in ("Familie", "Zweitbuch", "Drittbuch"))
    assert switch(admin, second, "/haushalt").headers["location"] == "/haushalt"
    assert "Qzwei Konto" in admin.get("/haushalt").text and "Neues Konto" in admin.get("/haushalt").text
    # die Leitwährung in den Einstellungen gilt dem Mandanten, in dem er gerade arbeitet
    assert admin.post("/admin/einstellungen", data={"csrf": admin.csrf, "base_currency": "EUR"}, follow_redirects=False).status_code == 303
    assert "Sie gilt für den Mandanten «Zweitbuch»" in admin.get("/admin/einstellungen").text
    with db.get() as conn:
        assert dict(conn.execute("SELECT tenant_id, value FROM tenant_settings WHERE key='base_currency'").fetchall()) == \
            {1: "CHF", second: "EUR", third: "CHF"}        # der dritte entstand, als der Administrator im ersten arbeitete
    assert switch(admin, 1).status_code == 303

    # Rechte entziehen: Wer aus dem Mandanten genommen wird, in dem er gerade arbeitet, steht im anderen
    uid = user_id(admin, "m_cora")
    assert admin.post("/admin/benutzer/{}".format(uid), data={"csrf": admin.csrf, "action": "save", "role": "user", "active": "1",
                                                              "member_1": "1", "right_1_haushalt": "1"}).status_code == 200
    assert "Qeins Konto" in cora.get("/haushalt").text and 'action="/mandant"' not in cora.get("/").text
    with db.get() as conn:
        assert [tuple(r) for r in conn.execute("SELECT tenant_id, module, level FROM user_rights WHERE user_id=?", (uid,))] == [(1, "haushalt", 1)]
        assert [r[0] for r in conn.execute("SELECT tenant_id FROM tenant_users WHERE user_id=?", (uid,))] == [1]
    # ohne jeden Mandanten: Die Übersicht sagt es, die Module bleiben zu
    assert admin.post("/admin/benutzer/{}".format(uid), data={"csrf": admin.csrf, "action": "save", "role": "user",
                                                              "active": "1"}).status_code == 200
    assert "noch keinem Mandanten zugeteilt" in cora.get("/").text and cora.get("/haushalt").status_code == 403
    assert cora.get("/api/vermoegen/verlauf").json() == {"points": []}


def test_mandanten_verwalten(admin, second):
    one = fill(1, "Qeins")
    with db.use_tenant(1), db.get() as conn:
        classify.save_rule(conn, "nur fuers konto", "exact", "expense", one["cat"], "learned", account_id=one["acc"])
        classify.save_rule(conn, "nur vorschlag", "exact", "expense", one["cat"], "llm", state="proposed")
        source = {c["name"]: [k["name"] for k in c["children"]] for c in ledger.categories(conn, 1)}
        tax_name = ledger.category(conn, taxes.tax_category(conn))["name"]
    page = admin.get("/admin/mandanten").text
    assert "<h1>Mandanten</h1>" in page and 'value="Familie"' in page and 'value="Zweitbuch"' in page
    assert "noch leer" in page and "Konten: 1" in page and "hier arbeitest du gerade" in page

    # Kategorien und allgemeine Regeln eines anderen Mandanten übernehmen
    copy = new_tenant(admin, "  Abbild   der Familie ", categories=1)
    assert copy == tenant_id_of("Abbild der Familie")
    with db.use_tenant(copy), db.get() as conn:
        assert {c["name"]: [k["name"] for k in c["children"]] for c in ledger.categories(conn, 1)} == source
        assert {r["pattern"]: r["category_name"] for r in classify.rules(conn, 1)} == {"qeins regelwort": "Qeins Kategorie"}
        assert not conn.execute("SELECT 1 FROM rules WHERE tenant_id=tenant() AND state<>'active'").fetchone()
        assert ledger.category(conn, one["cat"]) is None                    # eigene Kategorien, nicht dieselben
        assert ledger.category(conn, taxes.tax_category(conn))["name"] == tax_name
        assert ledger.base_currency(conn) == "CHF" and ledger.accounts(conn, 1) == []
    empty = new_tenant(admin, "Leerbuch", categories="none", base_currency="USD")
    with db.use_tenant(empty), db.get() as conn:
        assert ledger.categories(conn, 1) == [] and ledger.base_currency(conn) == "USD" and taxes.tax_category(conn) is None

    def change(**data):
        return admin.post("/admin/mandanten", data=dict(data, csrf=admin.csrf)).text

    assert "gibt es schon" in change(action="create", name="zweitbuch")
    assert "braucht einen Namen" in change(action="create", name="   ")
    assert "gibt es schon" in change(action="rename", id=str(empty), name="Familie")
    assert "Der Name ist gespeichert" in change(action="rename", id=str(empty), name="Verein")
    assert admin.post("/admin/mandanten", data={"csrf": admin.csrf, "action": "rename", "id": "9999", "name": "X"}).status_code == 404
    # löschen geht nur leer – was dem Mandanten gehört, räumt zuerst jemand in ihm weg
    assert "nicht leer" in change(action="delete", id="1")
    assert "Der Mandant «Verein» ist gelöscht" in change(action="delete", id=str(empty))
    assert "Der Mandant «Abbild der Familie» ist gelöscht" in change(action="delete", id=str(copy))
    with db.get() as conn:
        assert [r[0] for r in conn.execute("SELECT name FROM tenants ORDER BY id")] == ["Familie", "Zweitbuch"]
        for table in ("categories", "rules", "tenant_settings", "user_rights", "tenant_users"):
            assert not conn.execute("SELECT 1 FROM {} WHERE tenant_id IN (?,?)".format(table), (copy, empty)).fetchone(), table
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        # den letzten Mandanten gibt es immer
        tenants.delete(conn, second)
        with pytest.raises(ledger.Invalid) as info:
            tenants.delete(conn, 1)
        assert info.value.key == "tenant.err_last"


def test_ohne_mandant_scheitert_die_abfrage():
    """Ein Ablauf, der vergisst, in welchem Mandanten er arbeitet, bekommt einen Fehler – keine fremden Daten."""
    with db.use_tenant(None), db.get() as conn:
        with pytest.raises(sqlite3.OperationalError):
            ledger.accounts(conn, 1)
        with pytest.raises(RuntimeError):
            db.tenant()
    # und wer beim Anlegen den Mandanten vergisst, scheitert am Fremdschlüssel
    with pytest.raises(sqlite3.IntegrityError):
        with db.get() as conn:
            conn.execute("INSERT INTO accounts (name, kind, currency) VALUES ('Herrenlos', 'bank', 'CHF')")
    with db.use_tenant(db.NO_TENANT), db.get() as conn:
        assert ledger.accounts(conn, 1) == [] and ledger.categories(conn, 1) == []


# --------------------------------------------------------------------------- #
# Mandant-Admin
# --------------------------------------------------------------------------- #

MANAGE = "/mandant/verwaltung"


def test_mandant_admin_verwaltet_seinen_mandanten(admin, make_user, second):
    """Ein Mandant-Admin schreibt in allen Modulen seines Mandanten und verwaltet dessen Mitglieder, Rechte, Namen und
    Leitwährung – und nichts darüber hinaus: keine Benutzerkonten, keine anderen Mandanten."""
    fill(1, "Qeins"), fill(second, "Qzwei")
    # Dora: Mandant-Admin im zweiten, im ersten ein Mitglied, das im Haushaltsbuch nur liest
    data = {"csrf": admin.csrf, "username": "m_dora", "display_name": "Dora", "password": "benutzer-passwort", "role": "user",
            "member_1": "1", "right_1_haushalt": "1", "member_{}".format(second): "1", "role_{}".format(second): "admin"}
    assert admin.post("/admin/benutzer/neu", data=data, follow_redirects=False).status_code == 303
    erik = make_user("m_erik", {"haushalt": 2}, tenant=second)
    fritz, gabi = make_user("m_fritz", {"haushalt": 2}), make_user("m_gabi", {"haushalt": 1})
    ids = {name: user_id(admin, "m_" + name) for name in ("dora", "erik", "fritz", "gabi")}
    form = admin.get("/admin/benutzer/{}".format(ids["dora"])).text
    assert '<select name="role_{}">'.format(second) in form and form.count('<option value="admin" selected>Mandant-Admin</option>') == 1

    dora = TestClient(app, headers=GERMAN)
    assert login(dora, "m_dora", "benutzer-passwort").status_code == 303

    def manage(client, target="", **data):
        return client.post(MANAGE + target, data=dict(data, csrf=client.csrf))

    def rights(name, tenant_id):
        with db.get() as conn:
            user = db.one(conn, "SELECT * FROM users WHERE username=?", ("m_" + name,))
            return {key: level for key, level in modules.rights_of(conn, user, tenant_id).items() if level}

    # im ersten Mandanten ist sie ein Mitglied wie andere: keine Verwaltung
    assert 'href="{}"'.format(MANAGE) not in dora.get("/").text and dora.get(MANAGE).status_code == 403
    assert manage(dora, action="add", username="m_erik").status_code == 403 and manage(dora, action="rename", name="Meins").status_code == 403
    assert manage(dora, "/{}".format(ids["gabi"]), action="remove").status_code == 403
    assert dora.get("{}/{}".format(MANAGE, ids["gabi"])).status_code == 403 and "Neues Konto" not in dora.get("/haushalt").text
    assert switch(dora, second, MANAGE).headers["location"] == MANAGE

    # im zweiten verwaltet sie – und schreibt in allen Modulen, ohne dass dafür ein Recht eingetragen wäre
    start = dora.get("/").text
    assert 'href="{}"'.format(MANAGE) in start and all('href="{}"'.format(m["path"]) in start for m in modules.MODULES)
    assert rights("dora", second) == ALL and rights("dora", 1) == {"haushalt": 1}
    assert "Neues Konto" in dora.get("/haushalt").text and dora.get("/budget").status_code == 200
    # Benutzerkonten, Mandanten und die Einstellungen des Systems bleiben Sache der Administratoren
    for url in ("/admin/benutzer", "/admin/benutzer/{}".format(ids["erik"]), "/admin/mandanten", "/admin/einstellungen", "/admin/sicherung"):
        assert dora.get(url).status_code == 403, url
    assert dora.post("/admin/mandanten", data={"csrf": dora.csrf, "action": "create", "name": "Eigenes"}).status_code == 403

    page = dora.get(MANAGE).text
    assert "<h1>Mandant «Zweitbuch»</h1>" in page and "@m_erik" in page and "@m_dora" in page and "das bist du" in page
    assert "1 von 8 Modulen" in page and "alle Module" in page
    assert "m_fritz" not in page and "m_gabi" not in page and "admin" not in re.findall(r"@(\w+)", page)     # nur die eigenen Mitglieder

    # Mitglied aufnehmen: über den genauen Benutzernamen, zuerst ohne Rechte
    assert "Einen aktiven Benutzer «gibtesnicht» gibt es nicht" in manage(dora, action="add", username="gibtesnicht").text
    assert "arbeitet schon in diesem Mandanten" in manage(dora, action="add", username="M_Erik").text
    r = dora.post(MANAGE, data={"csrf": dora.csrf, "action": "add", "username": " m_fritz "}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "{}/{}".format(MANAGE, ids["fritz"])
    assert "noch ohne Rechte" in dora.get(r.headers["location"]).text and rights("fritz", second) == {}
    assert fritz.get("/haushalt").status_code == 200 and 'action="/mandant"' in fritz.get("/").text     # er hat jetzt zwei Mandanten
    # Rechte je Modul festlegen
    key = "right_{}_".format(second)
    assert "«m_fritz» ist gespeichert" in manage(dora, "/{}".format(ids["fritz"]), action="save", role="member",
                                                **{key + "budget": "2", key + "steuer": "1", "right_1_haushalt": "0"}).text
    assert rights("fritz", second) == {"budget": 2, "steuer": 1} and rights("fritz", 1) == {"haushalt": 2}    # der erste bleibt unberührt
    assert switch(fritz, second, "/budget").headers["location"] == "/budget"
    assert fritz.get("/budget").status_code == 200 and fritz.get("/haushalt").status_code == 403 and fritz.get(MANAGE).status_code == 403
    edit = dora.get("{}/{}".format(MANAGE, ids["fritz"])).text
    assert 'name="{}budget" value="2" aria-label="Budget: Schreiben" checked'.format(key) in edit

    # Rolle vergeben und wieder nehmen: Die Rechte je Modul überdauern die Zeit als Mandant-Admin
    manage(dora, "/{}".format(ids["erik"]), action="save", role="admin", **{key + "haushalt": "2"})
    assert rights("erik", second) == ALL and erik.get(MANAGE).status_code == 200
    manage(dora, "/{}".format(ids["erik"]), action="save", role="quatsch", **{key + "haushalt": "2"})
    assert rights("erik", second) == {"haushalt": 2} and erik.get(MANAGE).status_code == 403

    # die eigene Zuteilung ändert sie nicht – weder herabstufen noch sich herausnehmen
    assert "Die eigene Zuteilung ändert jemand anderes" in manage(dora, "/{}".format(ids["dora"]), action="save", role="member").text
    assert "Die eigene Zuteilung ändert jemand anderes" in manage(dora, "/{}".format(ids["dora"]), action="remove").text
    assert rights("dora", second) == ALL and "Die eigene Zuteilung ändert jemand anderes" in dora.get("{}/{}".format(MANAGE, ids["dora"])).text
    # wer nicht in ihrem Mandanten arbeitet, den gibt es für sie nicht – auch nicht mit seiner Nummer
    assert dora.get("{}/{}".format(MANAGE, ids["gabi"])).status_code == 404
    assert manage(dora, "/{}".format(ids["gabi"]), action="save", role="admin", **{key + "haushalt": "2"}).status_code == 404
    assert manage(dora, "/{}".format(ids["gabi"]), action="remove").status_code == 404
    assert rights("gabi", second) == {} and rights("gabi", 1) == {"haushalt": 1}
    assert manage(dora, "/{}".format(ids["fritz"]), action="unbekannt").status_code == 400

    # aus dem Mandanten nehmen: Das Benutzerkonto und der andere Mandant bleiben
    assert "«m_fritz» arbeitet nicht mehr in diesem Mandanten" in manage(dora, "/{}".format(ids["fritz"]), action="remove").text
    assert rights("fritz", second) == {} and rights("fritz", 1) == {"haushalt": 2}
    assert "Qeins Konto" in fritz.get("/haushalt").text and 'action="/mandant"' not in fritz.get("/").text
    assert login(TestClient(app, headers=GERMAN), "m_fritz", "benutzer-passwort").status_code == 303

    # Name und Leitwährung des eigenen Mandanten
    assert "gibt es schon" in manage(dora, action="rename", name="familie").text
    assert "<h1>Mandant «Elternhaus»</h1>" in manage(dora, action="rename", name="Elternhaus").text
    assert manage(dora, action="currency", base_currency="XXX").status_code == 400
    assert "Die Einstellungen sind gespeichert." in manage(dora, action="currency", base_currency="EUR").text
    with db.get() as conn:
        assert dict(conn.execute("SELECT tenant_id, value FROM tenant_settings WHERE key='base_currency'").fetchall()) == {1: "CHF", second: "EUR"}
        assert [r[0] for r in conn.execute("SELECT name FROM tenants ORDER BY id")] == ["Familie", "Elternhaus"]
    assert manage(dora, action="unbekannt").status_code == 400
    assert dora.post(MANAGE, data={"action": "rename", "name": "Ohne Token"}).status_code in (400, 403)

    # zurück im ersten: Die Verwaltung bleibt dort zu, der Wechsel führt auf die Übersicht
    assert switch(dora, 1, MANAGE).headers["location"] == "/" and dora.get(MANAGE).status_code == 403

    # der Administrator des Systems verwaltet jeden Mandanten, in dem er gerade arbeitet – und nimmt die Rolle wieder
    assert switch(admin, second, MANAGE).headers["location"] == MANAGE and "@m_dora" in admin.get(MANAGE).text
    assert "«m_dora» ist gespeichert" in manage(admin, "/{}".format(ids["dora"]), action="save", role="member", **{key + "import": "1"}).text
    assert rights("dora", second) == {"import": 1} and dora.get(MANAGE).status_code == 403
    assert switch(admin, 1).status_code == 303


# --------------------------------------------------------------------------- #
# Gesamtsicht und Überträge zwischen Mandanten
# --------------------------------------------------------------------------- #

def raw_tx(tenant_id, account_id, amount, direction, party="Bank"):
    """Eine Buchung, wie sie aus einer Datei käme: ohne Einordnung."""
    with db.use_tenant(tenant_id), db.get() as conn:
        tx_id = ledger.save_transaction(conn, {"account_id": str(account_id), "amount": amount, "direction": direction,
                                               "booked_on": TODAY, "type": "", "counterparty": party}, 1)
        conn.execute("UPDATE transactions SET classified_by='', category_id=NULL WHERE id=?", (tx_id,))
    return tx_id


def tx_row(tx_id):
    with db.get() as conn:
        return dict(conn.execute("SELECT account_id, amount, type, peer_id, counterparty, classified_by FROM transactions WHERE id=?",
                                 (tx_id,)).fetchone())


def test_alle_meine_mandanten(admin, make_user, second):
    """Die Übersicht zeigt, wer in mehreren Mandanten arbeitet, das Vermögen je Mandant und die Summe – je Mandant
    mit den Rechten dort und in dessen Leitwährung."""
    from app import wealth
    fill(1, "Qeins"), fill(second, "Qzwei")
    data = {"csrf": admin.csrf, "username": "m_hans", "display_name": "Hans", "password": "benutzer-passwort", "role": "user",
            "member_1": "1", "right_1_haushalt": "2", "right_1_kredit": "1", "member_{}".format(second): "1",
            "right_{}_haushalt".format(second): "1"}
    assert admin.post("/admin/benutzer/neu", data=data, follow_redirects=False).status_code == 303
    hans, anna = TestClient(app, headers=GERMAN), make_user("m_ilse", ALL)
    assert login(hans, "m_hans", "benutzer-passwort").status_code == 303
    assert "Alle meine Mandanten" not in anna.get("/").text                  # ein einziger Mandant: keine Gesamtsicht

    def across(name, active=1):
        with db.use_tenant(active), db.get() as conn:
            user = db.one(conn, "SELECT * FROM users WHERE username=?", (name,))
            mine = tenants.of_user(conn, user)
            user.update(tenants=mine, tenant=tenants.pick(mine, active), rights=modules.rights_of(conn, user, active))
            return wealth.across(conn, user)

    # Hans: im ersten Konten (987.65) und Schulden (−5'000), im zweiten nur die Konten – dort hat er kein Recht an den Krediten
    mine = across("m_hans")
    assert [(r["name"], r["accounts"], r["loans"], r["net"], r["active"]) for r in mine["rows"]] == [
        ("Familie", 98765, -500000, -401235, True), ("Zweitbuch", 98765, None, 98765, False)]
    assert (mine["total"], mine["base"], mine["mixed"], mine["incomplete"]) == (-302470, "CHF", False, False)
    page = hans.get("/").text
    assert "Alle meine Mandanten" in page and "CHF -3’024.70" in page and "Summe" in page
    assert '<button class="link-btn" title="Mandant wechseln">Zweitbuch</button>' in page and "<b>Familie</b>" in page
    # der Administrator sieht in beiden alles: zweimal 987.65 − 5'000
    assert across("admin")["total"] == 2 * (98765 - 500000)

    # rechnet der zweite in Euro, steht er in Euro da – und in der Summe umgerechnet zum Kurs von heute (1 EUR = 0.90 CHF)
    with db.use_tenant(second), db.get() as conn:
        db.set_setting(conn, "base_currency", "EUR")
        conn.execute("INSERT INTO fx_rates VALUES ('CHF', '2020-01-01', 0.9)")
    mine = across("m_hans")
    euro = mine["rows"][1]
    assert (euro["base"], euro["net"], mine["mixed"]) == ("EUR", 109739, True) and abs(euro["value"] - 98765) <= 1
    assert abs(mine["total"] - (-302470)) <= 1 and "in CHF" in hans.get("/").text and "EUR 1’097.39" in hans.get("/").text
    # aus dem zweiten gesehen: dieselben Mandanten, die Summe in Euro
    there = across("m_hans", second)
    assert (there["base"], [r["active"] for r in there["rows"]]) == ("EUR", [False, True]) and abs(there["total"] - (109739 - 445817)) <= 2
    # ohne Kurs bleibt die Summe unvollständig und sagt es
    with db.get() as conn:
        conn.execute("DELETE FROM fx_rates")
    mine = across("m_hans")
    assert mine["incomplete"] and mine["rows"][1]["value"] is None and "unvollständig" in hans.get("/").text


def test_uebertrag_in_einen_anderen_mandanten(admin, make_user, second):
    """Ein Übertrag kann über die Grenze gehen: Die Gegenbuchung entsteht im anderen Mandanten. Den Namen des Kontos
    dort sieht nur, wer in beiden arbeitet."""
    one, two = fill(1, "Qeins"), fill(second, "Qzwei")
    anna, beat = make_user("m_jana", ALL), make_user("m_karl", ALL, tenant=second)
    # nur wer im anderen Mandanten schreiben darf, bekommt dessen Konten als Gegenkonto angeboten
    data = {"csrf": admin.csrf, "username": "m_lena", "display_name": "Lena", "password": "benutzer-passwort", "role": "user",
            "member_1": "1", "right_1_haushalt": "2", "member_{}".format(second): "1", "right_{}_haushalt".format(second): "1"}
    assert admin.post("/admin/benutzer/neu", data=data, follow_redirects=False).status_code == 303
    lena = TestClient(app, headers=GERMAN)
    assert login(lena, "m_lena", "benutzer-passwort").status_code == 303
    option = '<option value="{}" data-currency="CHF">Qzwei Konto (CHF)</option>'.format(two["acc"])
    form = admin.get("/haushalt/buchungen/neu").text
    assert '<optgroup label="Mandant «Zweitbuch»">' in form and option in form and "entsteht die Gegenbuchung dort" in form
    for client in (lena, anna):
        assert "Qzwei" not in client.get("/haushalt/buchungen/neu").text and "<optgroup" not in client.get("/haushalt/buchungen/neu").text
        r = client.post("/haushalt/buchungen/neu", data={"csrf": client.csrf, "account_id": str(one["acc"]), "amount": "5", "direction": "out",
                                                         "booked_on": TODAY, "type": "transfer", "peer_account_id": str(two["acc"])})
        assert r.status_code == 400 and "müssen verschieden" in r.text
    before = snapshot(second)

    r = admin.post("/haushalt/buchungen/neu", data={"csrf": admin.csrf, "account_id": str(one["acc"]), "amount": "200", "direction": "out",
                                                    "booked_on": TODAY, "type": "transfer", "peer_account_id": str(two["acc"]),
                                                    "text": "Beitrag an den Haushalt"}, follow_redirects=False)
    assert r.status_code == 303
    with db.get() as conn:
        here = dict(conn.execute("SELECT * FROM transactions WHERE account_id=? AND type='transfer'", (one["acc"],)).fetchone())
        there = dict(conn.execute("SELECT * FROM transactions WHERE account_id=? AND type='transfer'", (two["acc"],)).fetchone())
    assert (here["amount"], there["amount"], here["peer_id"], there["peer_id"]) == (-20000, 20000, there["id"], here["id"])
    assert here["counterparty"] == there["counterparty"] == "" and there["text"] == "Beitrag an den Haushalt"      # kein Name über die Grenze
    assert snapshot(second)["transactions"] != before["transactions"] and snapshot(second)["accounts"] == before["accounts"]
    # wer in beiden arbeitet, liest, wohin es ging; die anderen erfahren nur, dass es ein anderer Mandant ist
    assert "Gegenbuchung auf «Qzwei Konto» im Mandanten «Zweitbuch»" in admin.get("/haushalt/buchungen/{}".format(here["id"])).text
    page = anna.get("/haushalt/buchungen/{}".format(here["id"])).text
    assert "in einem anderen Mandanten" in page and "Qzwei" not in page and "Zweitbuch" not in page
    page = lena.get("/haushalt/buchungen/{}".format(here["id"])).text
    assert "Gegenbuchung auf «Qzwei Konto» im Mandanten «Zweitbuch»" in page                     # Lena liest im zweiten
    page = beat.get("/haushalt/buchungen/{}".format(there["id"])).text
    assert "in einem anderen Mandanten" in page and "Qeins" not in page and "Familie" not in page
    # ein Übertrag zählt in keinem der beiden als Ausgabe oder Einnahme
    for tenant_id, account_id in ((1, one["acc"]), (second, two["acc"])):
        with db.use_tenant(tenant_id), db.get() as conn:
            flow = ledger.month_flow(conn, 1, int(TODAY[:4]), int(TODAY[5:7]))
            assert (flow["income"], flow["expense"]) == (0, 1235) and ledger.balance_on(conn, account_id, TODAY) in (78765, 118765)
    # eine Seite löschen: Die andere bleibt stehen, die Verbindung löst sich
    admin.post("/haushalt/buchungen/{}".format(here["id"]), data={"csrf": admin.csrf, "action": "delete"})
    assert tx_row(there["id"])["peer_id"] is None


def test_verbundene_mandanten_erkennen_uebertraege(admin, make_user, second):
    """Zwischen verbundenen Mandanten erkennt Fünfliber Überträge. Verbinden kann, wer beide verwaltet; lösen jede Seite."""
    one, two = fill(1, "Qeins"), fill(second, "Qzwei")
    third = new_tenant(admin, "Drittbuch", categories="none")
    out, into = raw_tx(1, one["acc"], "300", "out"), raw_tx(second, two["acc"], "300", "in")
    for tenant_id in (1, second):
        with db.use_tenant(tenant_id), db.get() as conn:
            assert classify.linked_tenants(conn) == [] and classify.detect_transfers(conn) == 0
    page = admin.get(MANAGE).text
    assert "Überträge zu anderen Mandanten" in page and 'name="link" value="{}">'.format(second) in page and 'name="link" value="{}">'.format(third) in page

    def links():
        with db.get() as conn:
            return {t: [m["id"] for m in tenants.links(conn, t)] for t in (1, second, third)}

    # verbinden: gilt in beide Richtungen, und was schon gebucht ist, findet sich gleich
    r = admin.post(MANAGE, data={"csrf": admin.csrf, "action": "links", "link": [str(second), "9999", "1"]})
    assert "Verbundene Mandanten: 1. Dabei erkannte Überträge: 1." in r.text and 'name="link" value="{}" checked'.format(second) in r.text
    assert links() == {1: [second], second: [1], third: []}
    assert (tx_row(out)["type"], tx_row(out)["peer_id"], tx_row(out)["classified_by"]) == ("transfer", into, "transfer")
    assert (tx_row(into)["type"], tx_row(into)["peer_id"]) == ("transfer", out)
    # ein Gegenstück im eigenen Mandanten geht vor
    spar = None
    with db.use_tenant(1), db.get() as conn:
        spar = ledger.save_account(conn, {"name": "Qeins Sparkonto", "kind": "savings", "currency": "CHF"}, 1)
    away, home, abroad = raw_tx(1, one["acc"], "400", "out"), raw_tx(1, spar, "400", "in"), raw_tx(second, two["acc"], "400", "in")
    with db.use_tenant(1), db.get() as conn:
        assert classify.detect_transfers(conn) == 1
    assert tx_row(away)["peer_id"] == home and tx_row(abroad)["peer_id"] is None and tx_row(abroad)["type"] == "income"
    # mit dem dritten ist nichts verbunden: Dort findet sich nichts
    lonely = None
    with db.use_tenant(third), db.get() as conn:
        acc3 = ledger.save_account(conn, {"name": "Drittkonto", "kind": "bank", "currency": "CHF"}, 1)
    lonely = raw_tx(third, acc3, "400", "out")
    with db.use_tenant(third), db.get() as conn:
        assert classify.detect_transfers(conn) == 0
    assert tx_row(lonely)["peer_id"] is None and tx_row(abroad)["peer_id"] is None

    # Nora verwaltet nur den zweiten: Sie sieht die Verbindung, kann sie lösen – aber keine neue knüpfen
    data = {"csrf": admin.csrf, "username": "m_nora", "display_name": "Nora", "password": "benutzer-passwort", "role": "user",
            "member_{}".format(second): "1", "role_{}".format(second): "admin", "member_{}".format(third): "1"}
    assert admin.post("/admin/benutzer/neu", data=data, follow_redirects=False).status_code == 303
    nora = TestClient(app, headers=GERMAN)
    assert login(nora, "m_nora", "benutzer-passwort").status_code == 303 and switch(nora, second).status_code == 303
    page = nora.get(MANAGE).text
    assert 'name="link" value="1" checked> Familie <span class="sub">(verbunden von jemand anderem' in page
    assert 'name="link" value="{}"'.format(third) not in page                                    # den dritten verwaltet sie nicht
    nora.post(MANAGE, data={"csrf": nora.csrf, "action": "links", "link": ["1", str(third)]})
    assert links() == {1: [second], second: [1], third: []}
    r = nora.post(MANAGE, data={"csrf": nora.csrf, "action": "links"})
    assert "Verbundene Mandanten: 0. Dabei erkannte Überträge: 0." in r.text and links() == {1: [], second: [], third: []}
    assert "Überträge zu anderen Mandanten" not in nora.get(MANAGE).text                          # nichts mehr zu wählen
    nora.post(MANAGE, data={"csrf": nora.csrf, "action": "links", "link": ["1"]})
    assert links() == {1: [], second: [], third: []}
    # was verbunden ist, bleibt es; Neues wird nicht mehr erkannt
    assert tx_row(out)["peer_id"] == into
    late_out, late_in = raw_tx(1, one["acc"], "77", "out"), raw_tx(second, two["acc"], "77", "in")
    with db.use_tenant(1), db.get() as conn:
        assert classify.detect_transfers(conn) == 0
    assert tx_row(late_out)["peer_id"] is None and tx_row(late_in)["peer_id"] is None
    # mit dem Mandanten verschwindet auch seine Verbindung
    admin.post(MANAGE, data={"csrf": admin.csrf, "action": "links", "link": [str(third)]})
    assert links()[1] == [third]
    with db.get() as conn:
        conn.execute("DELETE FROM transactions WHERE account_id=?", (acc3,))
        conn.execute("DELETE FROM accounts WHERE tenant_id=?", (third,))
        tenants.delete(conn, third)
        assert [m["id"] for m in tenants.links(conn, 1)] == []
    with db.use_tenant(1), db.get() as conn:
        assert classify.detect_transfers(conn) == 0


def test_konto_in_einen_anderen_mandanten_verschieben(admin, make_user, second):
    """Ein Hauptkonto wandert mit Unterkonten, Buchungen, Importen und eigenen Regeln in einen anderen Mandanten. Die
    Kategorien finden sich dort über den Namen oder entstehen neu. Was im alten Mandanten mehr ist als das Konto,
    bleibt dort und verliert die Verbindung. Verschieben darf nur, wer beide Mandanten verwaltet."""
    one, two = fill(1, "Qeins"), fill(second, "Qzwei")
    acc = one["acc"]
    with db.use_tenant(1), db.get() as conn:
        sub = ledger.save_account(conn, {"name": "Qeins Unterkonto", "kind": "bank", "currency": "CHF", "parent_id": str(acc)}, 1)
        stays = ledger.save_account(conn, {"name": "Qeins Bleibt", "kind": "bank", "currency": "CHF"}, 1)
        extra = ledger.add_category(conn, "Qeins Extra")                # eine Gruppe, direkt an einer Buchung
        sub_tx = ledger.save_transaction(conn, {"account_id": str(sub), "amount": "7", "direction": "out", "booked_on": TODAY,
                                                "type": "expense", "category_id": str(extra)}, 1)
        out = ledger.save_transaction(conn, {"account_id": str(stays), "amount": "40", "direction": "out", "booked_on": TODAY,
                                             "type": "transfer", "peer_account_id": str(acc)}, 1)
        peer = conn.execute("SELECT peer_id FROM transactions WHERE id=?", (out,)).fetchone()[0]
        own_rule = conn.execute("INSERT INTO rules (tenant_id, account_id, pattern, mode, type, category_id, source) VALUES "
                                "(1,?,'qeins nur hier','contains','expense',?,'manual')", (acc, one["cat"])).lastrowid
        conn.execute("UPDATE imports SET account_id=? WHERE id=? AND tenant_id=1", (sub, one["imp"]))
        conn.execute("UPDATE transactions SET import_id=? WHERE id=?", (one["imp"], sub_tx))
        conn.execute("UPDATE goals SET account_id=? WHERE id=? AND tenant_id=1", (acc, one["goal"]))
        conn.execute("UPDATE loans SET account_id=? WHERE id=? AND tenant_id=1", (acc, one["loan"]))
        conn.execute("INSERT INTO loan_savings (loan_id, account_id) VALUES (?,?)", (one["loan"], sub))
        conn.execute("UPDATE portfolios SET account_id=? WHERE id=? AND tenant_id=1", (acc, one["pf"]))
        conn.execute("INSERT INTO cash_trades (transaction_id, skipped) VALUES (?,1)", (one["tx"],))
        conn.execute("UPDATE tax_payments SET transaction_id=? WHERE id=? AND tenant_id=1", (one["tx"], one["pay"]))
    with db.use_tenant(second), db.get() as conn:
        group_there = ledger.add_category(conn, "QEINS GRUPPE")         # dieselbe Gruppe, anders geschrieben – ohne die Kategorie
    edit, move = "/haushalt/konten/{}/bearbeiten".format(acc), "/haushalt/konten/{}/verschieben".format(acc)

    # wer nicht beide Mandanten verwaltet, sieht die Karte nicht und kommt nicht durch
    anna = make_user("m_ines", ALL)
    for name, roles in (("m_olga", {1: "admin", second: "member"}), ("m_paul", {1: "admin", second: "admin"}),
                        ("m_rosa", {1: "member", second: "admin"})):
        data = {"csrf": admin.csrf, "username": name, "display_name": name.title(), "password": "benutzer-passwort", "role": "user"}
        for tenant_id, role in roles.items():
            data.update({"member_{}".format(tenant_id): "1", "role_{}".format(tenant_id): role, "right_{}_haushalt".format(tenant_id): "2"})
        assert admin.post("/admin/benutzer/neu", data=data, follow_redirects=False).status_code == 303
    olga, paul, rosa = TestClient(app, headers=GERMAN), TestClient(app, headers=GERMAN), TestClient(app, headers=GERMAN)
    for client, name in ((olga, "m_olga"), (paul, "m_paul"), (rosa, "m_rosa")):
        assert login(client, name, "benutzer-passwort").status_code == 303 and switch(client, 1).status_code == 303
    before = snapshot(1), snapshot(second)
    for client in (anna, olga, rosa):         # Rosa verwaltet nur das Ziel: Hier ist sie Mitglied und holt nichts heraus
        assert "verschieben" not in client.get(edit).text
        assert client.post(move, data={"csrf": client.csrf, "tenant": str(second)}).status_code == 403
    assert (snapshot(1), snapshot(second)) == before

    # die Karte: was mitgeht und was gelöst wird; ein Unterkonto geht nur mit seinem Hauptkonto
    page = paul.get(edit).text
    assert "In einen anderen Mandanten verschieben" in page and '<option value="{}">Zweitbuch</option>'.format(second) in page
    assert "Konten: 2, Buchungen: 3, Importe: 1, Regeln nur für das Konto: 1." in page
    assert "Sparziele: 1, Kredite: 1, Kredite mit Ansparen auf dem Konto: 1, Depots mit diesem Verrechnungskonto: 1, Steuerzahlungen aus Buchungen: 1." in page
    page = paul.get("/haushalt/konten/{}/bearbeiten".format(sub)).text
    assert "Verschiebe das Hauptkonto" in page and 'name="tenant"' not in page
    r = paul.post("/haushalt/konten/{}/verschieben".format(sub), data={"csrf": paul.csrf, "tenant": str(second)})
    assert r.status_code == 400 and "Verschiebe das Hauptkonto" in r.text
    for target in ("1", "9999", ""):
        r = paul.post(move, data={"csrf": paul.csrf, "tenant": target})
        assert r.status_code == 400 and "Wähle als Ziel" in r.text
    assert paul.post("/haushalt/konten/{}/verschieben".format(two["acc"]), data={"csrf": paul.csrf, "tenant": str(second)}).status_code == 404
    for source, target in ((1, 1), (1, 9999), (second, 1)):         # auch der Kern selbst weist ab, was nicht geht
        with pytest.raises(ledger.Invalid), db.get() as conn:
            tenants.move_account(conn, acc, source, target)
    assert (snapshot(1), snapshot(second)) == before

    r = paul.post(move, data={"csrf": paul.csrf, "tenant": str(second)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/haushalt"
    page = paul.get("/haushalt").text
    assert "gehört jetzt dem Mandanten «Zweitbuch». Buchungen verschoben: 3. Dort neu angelegte Kategorien: 2." in page
    page = paul.get("/haushalt").text               # ohne die Einblendung
    assert "Qeins Bleibt" in page and "Qeins Konto" not in page and "Qeins Unterkonto" not in page
    page = anna.get("/haushalt/buchungen/{}".format(out)).text
    assert "in einem anderen Mandanten" in page and "Qeins Konto" not in page and "Zweitbuch" not in page
    assert switch(paul, second).status_code == 303
    page = paul.get("/haushalt").text
    assert "Qeins Konto" in page and "Qeins Unterkonto" in page and "Qeins Bleibt" not in page
    assert "Gegenbuchung auf «Qeins Bleibt» im Mandanten «Familie»" in paul.get("/haushalt/buchungen/{}".format(peer)).text
    assert paul.get("/haushalt/konten/{}".format(acc)).status_code == 200 and anna.get("/haushalt/konten/{}".format(acc)).status_code == 404

    with db.get() as conn:
        def one_row(sql, *args):
            return tuple(conn.execute(sql, args).fetchone())
        assert [tuple(r) for r in conn.execute("SELECT id, tenant_id, parent_id FROM accounts WHERE id IN (?,?,?) ORDER BY id", (acc, sub, stays))] \
            == sorted([(acc, second, None), (sub, second, acc), (stays, 1, None)])
        # Kategorien: die Gruppe gefunden (anders geschrieben), die Kategorie darunter und die zweite Gruppe neu angelegt
        cat = one_row("SELECT c.tenant_id, c.name, c.parent_id FROM transactions t JOIN categories c ON c.id=t.category_id WHERE t.id=?", one["tx"])
        assert cat == (second, "Qeins Kategorie", group_there)
        assert one_row("SELECT c.tenant_id, c.name, c.parent_id FROM transactions t JOIN categories c ON c.id=t.category_id WHERE t.id=?",
                       sub_tx) == (second, "Qeins Extra", None)
        assert conn.execute("SELECT COUNT(*) FROM categories WHERE tenant_id=? AND name LIKE 'Qeins%'", (second,)).fetchone()[0] == 3
        # was dem Konto gehört, ist mitgegangen – die allgemeine Regel nicht
        assert one_row("SELECT r.tenant_id, c.tenant_id, c.name FROM rules r JOIN categories c ON c.id=r.category_id WHERE r.id=?", own_rule) \
            == (second, second, "Qeins Kategorie")
        assert one_row("SELECT tenant_id, category_id FROM rules WHERE id=?", one["rule"]) == (1, one["cat"])
        assert one_row("SELECT tenant_id, account_id FROM imports WHERE id=?", one["imp"]) == (second, sub)
        # was im alten Mandanten bleibt, hat seine Verbindung zum Konto verloren
        assert one_row("SELECT tenant_id, account_id FROM goals WHERE id=?", one["goal"]) == (1, None)
        assert one_row("SELECT tenant_id, account_id FROM loans WHERE id=?", one["loan"]) == (1, None)
        assert one_row("SELECT tenant_id, account_id FROM portfolios WHERE id=?", one["pf"]) == (1, None)
        assert one_row("SELECT tenant_id, transaction_id FROM tax_payments WHERE id=?", one["pay"]) == (1, None)
        assert conn.execute("SELECT COUNT(*) FROM loan_savings").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM cash_trades").fetchone()[0] == 0
        # der Übertrag bleibt einer, über die Grenze – ohne den Namen des Kontos auf der anderen Seite
        assert one_row("SELECT type, peer_id, counterparty FROM transactions WHERE id=?", out) == ("transfer", peer, "")
        assert one_row("SELECT type, peer_id, account_id, counterparty FROM transactions WHERE id=?", peer) == ("transfer", out, acc, "")
        assert one_row("SELECT counterparty FROM transactions WHERE id=?", one["tx"]) == ("Qeins Laden",)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    after = snapshot(1), snapshot(second)
    for table in ("categories", "budget_lines", "budget_years", "budget_notes", "tax_years"):       # im alten Mandanten unberührt
        assert after[0][table] == before[0][table], table
    assert [r[0] for r in after[0]["accounts"]] == [stays] and len(after[0]["transactions"]) == 1
    assert {r[0] for r in after[1]["accounts"]} == {two["acc"], acc, sub} and len(after[1]["transactions"]) == 4
    assert after[1]["goals"] == before[1]["goals"] and after[1]["loans"] == before[1]["loans"] and after[1]["portfolios"] == before[1]["portfolios"]
    with db.use_tenant(second), db.get() as conn:
        assert ledger.balance_on(conn, acc, TODAY) == 100000 - 1235 + 4000

    # zurück: Die Kategorien finden sich über den Namen wieder, nichts entsteht doppelt; gelöste Verbindungen bleiben gelöst
    r = paul.post(move, data={"csrf": paul.csrf, "tenant": "1"}, follow_redirects=False)
    assert r.status_code == 303
    assert "gehört jetzt dem Mandanten «Familie». Buchungen verschoben: 3. Dort neu angelegte Kategorien: 0." in paul.get("/haushalt").text
    back = snapshot(1), snapshot(second)
    assert back[0]["categories"] == before[0]["categories"] and back[0]["accounts"] == before[0]["accounts"]
    assert back[0]["rules"] == before[0]["rules"] and back[1]["accounts"] == before[1]["accounts"]
    assert back[1]["transactions"] == before[1]["transactions"]
    names = {"Qeins Konto", "Qeins Bleibt"}       # bis auf die Gegenpartei der beiden Seiten des Übertrags ist alles wie zuvor
    assert [tuple("" if v in names else v for v in row) for row in before[0]["transactions"]] == back[0]["transactions"]
    with db.get() as conn:
        assert tuple(conn.execute("SELECT account_id FROM goals WHERE id=?", (one["goal"],)).fetchone()) == (None,)
