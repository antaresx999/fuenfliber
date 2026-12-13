"""Schritte der Datenbank – geprüft wie beim Start des Programms, mit vorhandenen Zeilen."""
import sqlite3

from app import config, db, i18n, ledger, seed


def test_schritte_auf_bestehender_datenbank(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    # Stand von Fassung 0.1.0: nur Schritt 1, mit Benutzern und Rechten
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:1])
    db.init()
    with db.get() as conn:
        conn.execute("INSERT INTO users (username, password_hash, role, lang) VALUES ('admin', 'x', 'admin', 'fr')")
        conn.execute("INSERT INTO users (username, password_hash) VALUES ('lea', 'y')")
        conn.execute("INSERT INTO user_rights VALUES (2, 'haushalt', 2)")
    monkeypatch.undo()

    # Stand von Fassung 0.2.0: Schritte 1 bis 3, mit einem Konto und einer Buchung
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:3])
    db.init()
    with db.get() as conn:
        conn.execute("INSERT INTO accounts (name, kind, currency, opening_balance) VALUES ('Lohnkonto', 'bank', 'CHF', 5000)")
        conn.execute("INSERT INTO transactions (account_id, booked_on, amount, type, created_by) "
                     "VALUES (1, '2026-12-01', -1250, 'expense', 2)")
    monkeypatch.undo()

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    db.init()
    db.init()       # ein zweiter Start ändert nichts
    with db.get() as conn:
        # das bestehende Konto ist gemeinsam: Beide Benutzer sehen es samt Buchung
        for user in (1, 2):
            assert [(a["name"], a["balance"]) for a in ledger.accounts(conn, user)] == [("Lohnkonto", 3750)]
            assert len(ledger.transactions(conn, {}, user)[0]) == 1
        # von Hand erfasste Buchungen gelten als vom Benutzer eingeordnet: Die Automatik lässt sie in Ruhe
        assert conn.execute("SELECT classified_by FROM transactions").fetchone()[0] == "user"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
        assert [r[0] for r in conn.execute("SELECT username FROM users ORDER BY id")] == ["admin", "lea"]
        assert conn.execute("SELECT level FROM user_rights WHERE user_id=2").fetchone()[0] == 2
        # Schritt 25: Alles gehört dem ersten Mandanten – auch die Leitwährung, die vorher für alle galt
        assert db.setting(conn, "base_currency") == "CHF"
        assert not conn.execute("SELECT 1 FROM settings WHERE key='base_currency'").fetchone()
        groups = [r[0] for r in conn.execute("SELECT name FROM categories WHERE parent_id IS NULL ORDER BY sort")]
        assert groups == [g for g, _ in seed.CATEGORIES["de"]]
        n = conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]
        assert n == sum(1 + len(children) for _, children in seed.CATEGORIES["de"])
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_fehler_in_einem_schritt_laesst_nichts_halbes_zurueck(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "kaputt.db")
    monkeypatch.setattr(db, "MIGRATIONS", [db.V1, "CREATE TABLE a (x);\nCREATE TABLE users (y);\n"])
    try:
        db.init()
        raise AssertionError("hätte scheitern müssen")
    except sqlite3.OperationalError:
        pass
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='a'").fetchone()
    conn.close()


def test_vorgabe_kategorien_in_jeder_sprache():
    shape = [len(children) for _, children in seed.CATEGORIES["de"]]
    for lang in i18n.LANGS:
        assert [len(children) for _, children in seed.CATEGORIES[lang]] == shape, lang
        names = [g for g, _ in seed.CATEGORIES[lang]]
        assert len(set(names)) == len(names), lang


def test_schritt_14_baut_die_konten_um_und_behaelt_alles(tmp_path, monkeypatch):
    """Die Tabelle der Konten wird neu angelegt – mit Konten, an denen schon alles hängt, was auf sie zeigt."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "vor14.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:13])
    db.init()
    with db.get() as conn:
        conn.execute("INSERT INTO users (username, password_hash, role) VALUES ('admin', 'x', 'admin')")
        conn.execute("INSERT INTO users (username, password_hash) VALUES ('lea', 'y')")
        conn.execute("INSERT INTO accounts (id, name, kind, currency, institution, iban, opening_balance, opening_date, note, "
                     "closed, private) VALUES (3, 'Lohnkonto', 'bank', 'CHF', 'Musterbank', 'CH56', 5000, '2026-01-01', 'n', 0, 0)")
        conn.execute("INSERT INTO accounts (id, name, kind, currency, closed, private) VALUES (7, 'Geheim', 'savings', 'EUR', 1, 1)")
        conn.execute("INSERT INTO account_users VALUES (7, 2)")
        conn.execute("INSERT INTO imports (id, account_id, filename, format, sha256, size) VALUES (1, 3, 'a.xml', 'camt053', 'h', 1)")
        conn.execute("INSERT INTO transactions (account_id, booked_on, amount, type, import_id) VALUES (3, '2026-12-01', -1250, 'expense', 1)")
        conn.execute("INSERT INTO transactions (account_id, booked_on, amount, type) VALUES (7, '2026-12-02', 900, 'income')")
        conn.execute("INSERT INTO rules (pattern, type, source, account_id) VALUES ('kiosk', 'expense', 'manual', 3)")
        conn.execute("INSERT INTO loans (name, amount, start_on, account_id) VALUES ('Auto', 100000, '2026-01-01', 3)")
        created = conn.execute("SELECT created_at FROM accounts WHERE id=3").fetchone()[0]
    monkeypatch.undo()

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "vor14.db")
    db.init()
    db.init()
    with db.get() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS) >= 14
        rows = [dict(r) for r in conn.execute("SELECT * FROM accounts ORDER BY id")]
        assert rows[0] == {"id": 3, "name": "Lohnkonto", "kind": "bank", "currency": "CHF", "institution": "Musterbank",
                           "iban": "CH56", "opening_balance": 5000, "opening_date": "2026-01-01", "note": "n", "closed": 0,
                           "created_at": created, "holder": "", "parent_id": None, "tenant_id": 1}
        # Schritt 26: Das private Konto gehört jetzt einem eigenen Mandanten (siehe den Test dazu weiter unten)
        assert (rows[1]["id"], rows[1]["name"], rows[1]["kind"], rows[1]["closed"], rows[1]["tenant_id"]) == (7, "Geheim", "savings", 1, 2)
        # alles, was auf die Konten zeigt, zeigt weiter auf dieselben
        assert [tuple(r) for r in conn.execute("SELECT account_id, amount FROM transactions ORDER BY id")] == [(3, -1250), (7, 900)]
        assert [conn.execute("SELECT account_id FROM " + t).fetchone()[0] for t in ("imports", "rules", "loans")] == [3, 3, 3]
        assert conn.execute("SELECT holder FROM imports").fetchone()[0] == ""
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='accounts_new' OR sql LIKE '%accounts_new%'").fetchone()
        # im ersten Mandanten bleibt das gemeinsame Konto; das private liegt in Leas eigenem
        assert [a["name"] for a in ledger.accounts(conn, 1)] == [a["name"] for a in ledger.accounts(conn, 2)] == ["Lohnkonto"]
        with db.use_tenant(2):
            assert [a["name"] for a in ledger.accounts(conn, 2)] == ["Geheim"]
        # Schritt 15: die mitgelieferten Kontoarten, in ihrer Reihenfolge und mit dem Namen aus den Sprachdateien
        assert [(k["key"], k["name"]) for k in ledger.kinds(conn)] == [(k, "") for k in ledger.KINDS]
        # die neue Kontoart geht, neue Nummern folgen auf die höchste
        new = conn.execute("INSERT INTO accounts (tenant_id, name, kind, currency, holder) VALUES (1, '3a', 'pillar3a', 'CHF', 'Lea')").lastrowid
        assert new == 8
    # Die Fremdschlüssel greifen wieder: Ein Konto mit Buchungen lässt sich nicht löschen …
    conn = db.connect()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    try:
        conn.execute("DELETE FROM accounts WHERE id=3")
        raise AssertionError("hätte scheitern müssen")
    except sqlite3.IntegrityError:
        pass
    # … und mit einem leeren Konto verschwindet die Regel, die nur für es galt; der Kredit verliert nur das Konto
    conn.execute("DELETE FROM transactions")
    conn.execute("DELETE FROM accounts WHERE id IN (3, 7)")
    assert conn.execute("SELECT COUNT(*) FROM rules WHERE account_id IS NOT NULL").fetchone()[0] == 0
    assert conn.execute("SELECT account_id FROM loans").fetchone()[0] is None
    conn.close()


def test_umbau_der_verweise_ins_leere_hinterlaesst_wird_zurueckgenommen(tmp_path, monkeypatch):
    def broken(conn):
        conn.execute("DELETE FROM accounts")          # ohne Prüfung der Fremdschlüssel: Die Buchung bleibt verwaist

    broken.rebuilds = True
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "umbau.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:2])
    db.init()
    with db.get() as conn:
        conn.execute("INSERT INTO accounts (name, kind, currency) VALUES ('Lohnkonto', 'bank', 'CHF')")
        conn.execute("INSERT INTO transactions (account_id, booked_on, amount, type) VALUES (1, '2026-12-01', -1, 'expense')")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:2] + [broken])
    try:
        db.init()
        raise AssertionError("hätte scheitern müssen")
    except RuntimeError as exc:
        assert "ins Leere" in str(exc)
    conn = db.connect()
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 1
    conn.close()


def test_schritt_20_behaelt_die_bisherige_reihenfolge_der_kredite(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "vor20.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:19])
    db.init()
    with db.get() as conn:
        for name, start in (("Spät", "2026-05-01"), ("Früh", "2024-01-01"), ("Mitte", "2025-03-01"), ("Auch Mitte", "2025-03-01")):
            conn.execute("INSERT INTO loans (name, amount, start_on) VALUES (?, 1000, ?)", (name, start))
    monkeypatch.undo()
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "vor20.db")
    db.init()
    with db.get() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS) >= 22
        assert [tuple(r) for r in conn.execute("SELECT name, sort FROM loans ORDER BY sort")] == [
            ("Früh", 0), ("Mitte", 1), ("Auch Mitte", 2), ("Spät", 3)]
        # Schritt 21: Bestehende Kredite bleiben, was sie waren – Rate mit Zins und Tilgung, monatlich
        assert [tuple(r) for r in conn.execute("SELECT DISTINCT mode, rhythm, first_month, saving, saving_rhythm, saving_first FROM loans")] == [
            ("combined", "M", 1, 0, "M", 1)]
        assert conn.execute("SELECT COUNT(*) FROM loan_savings").fetchone()[0] == 0
        # Schritt 22: Teilhypotheken gibt es noch keine; Höhe und Zinssatz der bestehenden Kredite bleiben
        assert conn.execute("SELECT COUNT(*) FROM loan_parts").fetchone()[0] == 0
        assert [tuple(r) for r in conn.execute("SELECT DISTINCT amount, rate FROM loans")] == [(1000, 0)]


def test_schritt_23_laesst_das_budget_wie_es_ist(tmp_path, monkeypatch):
    """Die Tabelle der Anmerkungen kommt zu einem Budget hinzu, das es schon gibt – wie beim Start des Programms."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:22])
    db.init()
    with db.get() as conn:
        conn.execute("INSERT INTO users (username, display_name, password_hash, role) VALUES ('admin', 'Anna', 'x', 'admin')")
        conn.execute("INSERT INTO budget_years (year) VALUES (2026)")
        conn.execute("INSERT INTO budget_lines (year, block, grp, name) VALUES (2026, 'fixed', 'Wohnen', 'Miete')")
        conn.execute("INSERT INTO budget_amounts (line_id, month, amount) VALUES (1, 1, 185000)")
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='budget_notes'").fetchone()
    monkeypatch.undo()

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    db.init()
    db.init()
    from app import budget
    with db.get() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS) >= 23
        assert [(r["name"], r["grp"], r["months"][0]) for r in budget.lines(conn, 2026)] == [("Miete", "Wohnen", 185000)]
        assert budget.notes(conn, 2026) == {}
        assert budget.save_note(conn, 2026, {"id": 1, "display_name": "Anna"}, {"row": "l1", "month": "1", "text": "seit 2024"}) == "saved"
        assert budget.notes(conn, 2026)["l1"][1]["author"] == "Anna"
        # der Benutzer geht, die Anmerkung bleibt mit seinem Namen; mit dem Jahr geht sie
        conn.execute("DELETE FROM users WHERE id=1")
        assert budget.notes(conn, 2026)["l1"][1]["author"] == "Anna"
        assert conn.execute("SELECT user_id FROM budget_notes").fetchone()[0] is None
        budget.delete_year(conn, 2026)
        assert conn.execute("SELECT COUNT(*) FROM budget_notes").fetchone()[0] == 0
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_schritt_24_gibt_controlling_wer_das_haushaltsbuch_sah(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:23])
    db.init()
    with db.get() as conn:
        for name in ("admin", "lea", "tom", "eva"):
            conn.execute("INSERT INTO users (username, password_hash) VALUES (?, 'x')", (name,))
        conn.executemany("INSERT INTO user_rights VALUES (?,?,?)", [(2, "haushalt", 2), (2, "budget", 1), (3, "haushalt", 1),
                                                                   (4, "budget", 2)])
        conn.execute("INSERT INTO goals (name, amount, start_on, due_on) VALUES ('Ferien', 300000, '2026-01-01', '2026-06-30')")
    monkeypatch.undo()

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    db.init()
    db.init()
    from app import goals
    with db.get() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS) >= 24
        rights = {(r[0], r[1]): r[2] for r in conn.execute("SELECT user_id, module, level FROM user_rights")}
        assert rights == {(2, "haushalt"): 2, (2, "budget"): 1, (2, "controlling"): 2, (3, "haushalt"): 1, (3, "controlling"): 1,
                          (4, "budget"): 2}
        # bestehende Sparziele stehen weiter im Budget
        assert conn.execute("SELECT in_budget FROM goals").fetchone()[0] == 1
        assert goals.monthly_plan(conn, 1, 2026)[:6] == [50000] * 6


def test_schritt_25_gibt_alles_dem_ersten_mandanten(tmp_path, monkeypatch):
    """Mandanten: Was es gab, gehört danach dem ersten – mit denselben Nummern, Rechten und Einstellungen. Budget und
    Steuern werden dafür neu angelegt (Mandant und Jahr als Schlüssel); geprüft mit Zeilen in allem, was daran hängt."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:24])
    db.init()
    with db.get() as conn:
        run = conn.execute
        for name, role in (("admin", "admin"), ("lea", "user"), ("tom", "user")):
            run("INSERT INTO users (username, password_hash, role) VALUES (?, 'x', ?)", (name, role))
        conn.executemany("INSERT INTO user_rights VALUES (?,?,?)", [(2, "haushalt", 2), (2, "budget", 1), (3, "depot", 1)])
        run("UPDATE settings SET value='EUR' WHERE key='base_currency'")
        run("INSERT INTO settings (key, value) VALUES ('budget_blocks', 'variable,fixed,saving,tax,income')")
        tax = run("SELECT value FROM settings WHERE key='tax_category'").fetchone()[0]
        run("INSERT INTO accounts (id, name, kind, currency, private) VALUES (4, 'Lohnkonto', 'bank', 'EUR', 0)")
        run("INSERT INTO accounts (id, name, kind, currency, private) VALUES (9, 'Geheim', 'savings', 'EUR', 1)")
        run("INSERT INTO account_users VALUES (9, 2)")
        run("INSERT INTO imports (id, account_id, filename, format, sha256, size) VALUES (3, 4, 'a.xml', 'camt053', 'h', 1)")
        run("INSERT INTO transactions (id, account_id, booked_on, amount, type, category_id, import_id) VALUES (11, 4, '2026-03-01', -4200, 'expense', ?, 3)",
            (int(tax),))
        run("INSERT INTO rules (pattern, type, source, category_id) VALUES ('kiosk', 'expense', 'manual', ?)", (int(tax),))
        run("INSERT INTO goals (name, amount, start_on, due_on, account_id) VALUES ('Ferien', 300000, '2026-01-01', '2026-06-30', 9)")
        run("INSERT INTO loans (id, name, amount, start_on) VALUES (6, 'Auto', 100000, '2026-01-01')")
        run("INSERT INTO loan_parts (loan_id, amount, rate) VALUES (6, 100000, 1.5)")
        run("INSERT INTO portfolios (id, name, currency, account_id) VALUES (2, 'Depot', 'EUR', 4)")
        run("INSERT INTO trades (portfolio_id, kind, traded_on, amount) VALUES (2, 'deposit', '2026-01-05', 5000)")
        for year in (2026, 2027):
            run("INSERT INTO budget_years (year, provision_start, provision_mode, provision_amount) VALUES (?, 1200, 'manual', 300)", (year,))
            run("INSERT INTO tax_years (year, own_federal, due_federal, note) VALUES (?, 90000, ?, 'geschätzt')", (year, "{}-03-31".format(year + 1)))
        run("INSERT INTO budget_lines (id, year, block, grp, name, category_id, pattern, sort) VALUES (7, 2026, 'fixed', 'Wohnen', 'Miete', ?, 'miete', 3)",
            (int(tax),))
        run("INSERT INTO budget_lines (id, year, block, name) VALUES (8, 2027, 'income', 'Lohn')")
        conn.executemany("INSERT INTO budget_amounts (line_id, month, amount) VALUES (?,?,?)", [(7, 1, 185000), (7, 2, 185000), (8, 1, 640000)])
        run("INSERT INTO budget_notes (year, row, month, text, user_id, author) VALUES (2026, 'l7', 2, 'steigt im März', 2, 'Lea')")
        run("INSERT INTO tax_payments (id, paid_on, year, level, amount, transaction_id) VALUES (5, '2026-03-01', 2026, 'federal', 4200, 11)")
        before = {t: [tuple(r) for r in run("SELECT * FROM {} ORDER BY 1, 2, 3".format(t))] for t in
                  ("budget_years", "budget_lines", "budget_amounts", "budget_notes", "tax_years", "tax_payments", "user_rights")}
        n_categories = run("SELECT COUNT(*) FROM categories").fetchone()[0]
    monkeypatch.undo()

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:25])       # nur bis hierher: Schritt 26 hat seinen eigenen Test
    db.init()
    db.init()           # ein zweiter Start ändert nichts
    from app import budget, depots, goals, loans, modules, taxes, tenants
    with db.use_tenant(1), db.get() as conn:
        run = conn.execute
        assert run("PRAGMA user_version").fetchone()[0] == 25
        assert [tuple(r)[:2] for r in run("SELECT id, name FROM tenants")] == [(1, "Familie")]
        # jede Tabelle, die einem Mandanten gehört: alle Zeilen beim ersten, keine verloren
        for table in db.TENANT_TABLES + ("budget_years", "budget_lines", "budget_notes", "tax_years", "tax_payments", "user_rights"):
            assert {r[0] for r in run("SELECT tenant_id FROM {}".format(table))} == {1}, table
        assert run("SELECT COUNT(*) FROM categories").fetchone()[0] == n_categories
        # was neu angelegt wurde, hat dieselben Zeilen wie vorher – nur mit dem Mandanten davor
        for table, rows in before.items():
            columns = [r[1] for r in run("PRAGMA table_info({})".format(table))]
            keep = ", ".join(c for c in columns if c != "tenant_id")
            order = {"user_rights": "user_id, module", "budget_lines": "id", "tax_payments": "id"}.get(table, "1, 2, 3")
            now = [tuple(r) for r in run("SELECT {} FROM {} ORDER BY {}".format(keep, table, order))]
            assert sorted(now, key=repr) == sorted(rows, key=repr), table
        assert run("PRAGMA foreign_key_check").fetchall() == []
        assert not run("SELECT 1 FROM sqlite_master WHERE name LIKE '%\\_new' ESCAPE '\\' OR sql LIKE '%\\_new%' ESCAPE '\\'").fetchone()
        # Benutzer: Wer kein Administrator ist, gehört zum ersten Mandanten und darf dort, was er durfte
        assert [tuple(r) for r in run("SELECT user_id, role FROM tenant_users ORDER BY 1")] == [(2, "member"), (3, "member")]
        lea = db.one(conn, "SELECT * FROM users WHERE username='lea'")
        assert modules.rights_of(conn, lea, 1)["haushalt"] == 2 and modules.rights_of(conn, lea, 1)["budget"] == 1
        assert [m["name"] for m in tenants.of_user(conn, lea)] == ["Familie"]
        # Einstellungen: beim Mandanten, nicht mehr für alle
        assert ledger.base_currency(conn) == "EUR" and budget.block_order(conn)[0] == "variable" and taxes.tax_category(conn) == int(tax)
        assert not run("SELECT 1 FROM settings WHERE key IN ('base_currency', 'tax_category', 'budget_blocks')").fetchone()
        # und das Programm arbeitet damit: Konten, Budget mit Beträgen und Anmerkung, Steuern, Kredite, Depot
        assert [a["name"] for a in ledger.accounts(conn, 1)] == ["Lohnkonto", "Geheim"]
        assert budget.years(conn) == [2027, 2026]
        line, = budget.lines(conn, 2026)
        assert (line["id"], line["name"], line["grp"], line["months"][:3], line["category_id"]) == (7, "Miete", "Wohnen", [185000, 185000, 0], int(tax))
        assert budget.notes(conn, 2026)["l7"][2]["text"] == "steigt im März" and budget.year_row(conn, 2027)["provision_amount"] == 300
        assert [(p["id"], p["amount"], p["transaction_id"]) for p in taxes.payments(conn, 2026)] == [(5, 4200, 11)]
        assert [y["year"] for y in taxes.overview(conn, 1)] == [2027, 2026]
        assert [g["name"] for g in goals.overview(conn, 2)] == ["Ferien"]
        assert [(l["id"], len(l["parts"])) for l in loans.overview(conn, 1)] == [(6, 1)]
        assert [p["name"] for p in depots.portfolios(conn, 1)] == ["Depot"]
        # die Fremdschlüssel greifen: Mit dem Budgetjahr gehen Zeilen, Beträge und Anmerkungen; das Jahr 2027 bleibt
        assert budget.delete_year(conn, 2026) == 1
        assert [tuple(r) for r in run("SELECT line_id FROM budget_amounts")] == [(8,)] and not run("SELECT 1 FROM budget_notes").fetchone()
        run("DELETE FROM tax_years WHERE tenant_id=1 AND year=2026")
        assert run("SELECT COUNT(*) FROM tax_payments").fetchone()[0] == 0
        # ein zweiter Mandant kann dieselben Jahre führen
        other = tenants.create(conn, "Zweitbuch", "none")
    with db.use_tenant(other), db.get() as conn:
        budget.ensure_year(conn, 2027)
        taxes.ensure_year(conn, 2027)
        budget.save_line(conn, 2027, {"name": "Lohn", "block": "income", "fill": "100"})
        assert [(r["name"], r["months"][0]) for r in budget.lines(conn, 2027)] == [("Lohn", 10000)] and ledger.base_currency(conn) == "EUR"
    with db.use_tenant(1), db.get() as conn:
        assert [(r["id"], r["months"][0]) for r in budget.lines(conn, 2027)] == [(8, 640000)]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_schritt_26_macht_aus_privatem_eigene_mandanten(tmp_path, monkeypatch):
    """Private Konten und Depots werden eigene Mandanten – je Gruppe von Personen einer –, mit allem, was an ihnen
    hängt. Was danach über die Grenze zweier Mandanten zeigte, wird gelöst; die Eigenschaft «privat» entfällt."""
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:25])
    db.init()
    with db.get() as conn:
        run = conn.execute
        for name, shown, role in (("admin", "", "admin"), ("lea", "Lea", "user"), ("tom", "Tom", "user"), ("eva", "Eva", "user")):
            run("INSERT INTO users (username, display_name, password_hash, role) VALUES (?, ?, 'x', ?)", (name, shown, role))
        run("INSERT INTO tenant_users (tenant_id, user_id) VALUES (1, 2), (1, 3), (1, 4)")
        conn.executemany("INSERT INTO user_rights VALUES (1, ?, ?, ?)", [(2, "haushalt", 2), (2, "depot", 1), (3, "haushalt", 1), (4, "haushalt", 2)])
        run("UPDATE tenant_settings SET value='EUR' WHERE key='base_currency'")
        tax = int(run("SELECT value FROM tenant_settings WHERE key='tax_category'").fetchone()[0])
        food = run("SELECT id FROM categories WHERE name='Lebensmittel'").fetchone()[0]
        # ein zweiter Mandant, in dem Lea auch etwas Privates hat
        run("INSERT INTO tenants (id, name) VALUES (2, 'Zweitbuch')")
        run("INSERT INTO tenant_settings VALUES (2, 'base_currency', 'USD')")
        run("INSERT INTO categories (id, tenant_id, name) VALUES (900, 2, 'Nur im Zweitbuch')")

        def account(number, name, private, tenant=1, parent=None):
            run("INSERT INTO accounts (id, tenant_id, name, kind, currency, private, parent_id) VALUES (?,?,?, 'bank', 'EUR', ?, ?)",
                (number, tenant, name, private, parent))

        account(4, "Lohnkonto", 0)
        account(9, "Leas Sparbuch", 1)
        account(10, "Leas Euro", 1, parent=9)
        account(12, "Zu zweit", 1)
        account(14, "Toms Karte", 1)
        account(15, "Toms offenes Unterkonto", 0, parent=14)
        account(16, "Verwaist", 1)
        account(20, "Leas Dollar", 1, tenant=2)
        conn.executemany("INSERT INTO account_users VALUES (?,?)", [(9, 2), (10, 2), (12, 2), (12, 3), (14, 3), (20, 2)])
        run("INSERT INTO imports (id, tenant_id, account_id, filename, format, sha256, size) VALUES (3, 1, 9, 'a.xml', 'camt053', 'h', 1), "
            "(5, 1, 4, 'b.xml', 'camt053', 'i', 1)")
        run("INSERT INTO transactions (id, account_id, booked_on, amount, type, category_id, import_id) VALUES "
            "(31, 9, '2026-03-01', -4200, 'expense', ?, 3), (32, 4, '2026-03-02', -500, 'transfer', NULL, NULL), "
            "(33, 9, '2026-03-02', 500, 'transfer', NULL, NULL), (34, 12, '2026-03-03', -900, 'expense', ?, NULL), "
            "(35, 4, '2026-03-04', -1100, 'expense', ?, 5), (36, 20, '2026-03-05', -700, 'expense', 900, NULL)", (tax, food, food))
        run("UPDATE transactions SET peer_id=33 WHERE id=32")
        run("UPDATE transactions SET peer_id=32 WHERE id=33")
        run("INSERT INTO rules (tenant_id, pattern, type, source, category_id, account_id, state) VALUES "
            "(1, 'kiosk', 'expense', 'manual', ?, NULL, 'active'), (1, 'geheimladen', 'expense', 'learned', ?, 9, 'active'), "
            "(1, 'vorschlag', 'expense', 'llm', ?, NULL, 'proposed')", (food, tax, food))
        run("INSERT INTO goals (id, tenant_id, name, amount, start_on, due_on, account_id) VALUES "
            "(1, 1, 'Leas Ferien', 300000, '2026-01-01', '2026-06-30', 9), (2, 1, 'Dach', 900000, '2026-01-01', '2027-06-30', NULL)")
        run("INSERT INTO loans (id, tenant_id, name, amount, start_on, account_id) VALUES (6, 1, 'Hypothek', 50000000, '2026-01-01', NULL), "
            "(7, 1, 'Darlehen zu zweit', 100000, '2026-01-01', 12)")
        run("INSERT INTO loan_savings VALUES (6, 9)")
        run("INSERT INTO portfolios (id, tenant_id, name, currency, private, account_id) VALUES (2, 1, 'Leas Depot', 'EUR', 1, 9), "
            "(3, 1, 'Familiendepot', 'EUR', 0, 9), (4, 1, 'Depot zu zweit', 'EUR', 1, 4)")
        conn.executemany("INSERT INTO portfolio_users VALUES (?,?)", [(2, 2), (4, 2), (4, 3)])
        run("INSERT INTO trades (portfolio_id, kind, traded_on, amount) VALUES (2, 'deposit', '2026-01-05', 5000)")
        totals = {t: run("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in ("accounts", "transactions", "imports", "goals", "loans", "portfolios", "trades")}
        names = [r[0] for r in run("SELECT name FROM categories WHERE tenant_id=1 ORDER BY parent_id IS NOT NULL, id")]
    monkeypatch.undo()

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "alt.db")
    db.init()
    db.init()           # ein zweiter Start ändert nichts
    from app import classify, depots, goals, loans, modules, taxes, tenants
    with db.get() as conn:
        run = conn.execute
        assert run("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS) >= 26

        def where(table):
            return dict(run("SELECT id, tenant_id FROM {}".format(table)).fetchall())

        # je bisherigem Mandanten und je Gruppe von Personen ein Mandant; ein vergebener Name bekommt eine Nummer
        assert [tuple(r) for r in run("SELECT id, name FROM tenants ORDER BY id")] == [
            (1, "Familie"), (2, "Zweitbuch"), (3, "Ohne Personen privat"), (4, "Lea privat"), (5, "Lea, Tom privat"), (6, "Tom privat"),
            (7, "Lea privat 2")]
        assert where("accounts") == {4: 1, 9: 4, 10: 4, 12: 5, 14: 6, 15: 1, 16: 3, 20: 7}
        assert where("imports") == {3: 4, 5: 1} and where("goals") == {1: 4, 2: 1} and where("loans") == {6: 1, 7: 5}
        assert where("portfolios") == {2: 4, 3: 1, 4: 5}
        for table, count in totals.items():      # nichts ging verloren
            assert run("SELECT COUNT(*) FROM " + table).fetchone()[0] == count, table
        # was über die Grenze zeigte, ist gelöst – was im selben Mandanten liegt, bleibt verbunden
        assert dict(run("SELECT id, parent_id FROM accounts WHERE id IN (10, 15)").fetchall()) == {10: 9, 15: None}
        assert dict(run("SELECT id, account_id FROM portfolios").fetchall()) == {2: 9, 3: None, 4: None}
        # ein Übertrag zwischen privat und gemeinsam bleibt ein Übertrag; die Gegenbuchung liegt im anderen Mandanten
        assert dict(run("SELECT id, peer_id FROM transactions WHERE id IN (32, 33)").fetchall()) == {32: 33, 33: 32}

        # die Kategorien: eine Kopie mit denselben Namen, und jede Buchung zeigt auf die Kopie mit ihrem Namen
        for tenant_id in (3, 4, 5, 6):
            assert [r[0] for r in run("SELECT name FROM categories WHERE tenant_id=? ORDER BY parent_id IS NOT NULL, id", (tenant_id,))] == names
        assert [r[0] for r in run("SELECT name FROM categories WHERE tenant_id=7")] == ["Nur im Zweitbuch"]
        for tx_id, tenant_id, name in ((31, 4, "Steuern"), (34, 5, "Lebensmittel"), (35, 1, "Lebensmittel"), (36, 7, "Nur im Zweitbuch")):
            assert tuple(run("SELECT c.tenant_id, c.name FROM transactions t JOIN categories c ON c.id=t.category_id WHERE t.id=?",
                             (tx_id,)).fetchone()) == (tenant_id, name)
        assert run("SELECT category_id FROM transactions WHERE id=35").fetchone()[0] == food        # im alten Mandanten ändert sich nichts
        assert run("SELECT COUNT(*) FROM categories WHERE tenant_id=1").fetchone()[0] == len(names)
        # Regeln: die allgemeinen als Kopie, die des privaten Kontos wandert mit, Vorschläge bleiben, wo sie waren
        rules = {(r[0], r[1], r[2], r[3]) for r in run(
            "SELECT r.tenant_id, r.pattern, r.account_id, c.name FROM rules r JOIN categories c ON c.id=r.category_id AND c.tenant_id=r.tenant_id")}
        assert rules == {(1, "kiosk", None, "Lebensmittel"), (1, "vorschlag", None, "Lebensmittel"), (4, "geheimladen", 9, "Steuern")} | {
            (tenant_id, "kiosk", None, "Lebensmittel") for tenant_id in (3, 4, 5, 6)}
        assert run("SELECT COUNT(*) FROM rules").fetchone()[0] == len(rules)
        # Einstellungen: wie im bisherigen Mandanten, die Steuer-Kategorie in der eigenen Kopie
        assert dict(run("SELECT tenant_id, value FROM tenant_settings WHERE key='base_currency'").fetchall()) == {
            1: "EUR", 2: "USD", 3: "EUR", 4: "EUR", 5: "EUR", 6: "EUR", 7: "USD"}
        assert tuple(run("SELECT c.tenant_id, c.name FROM tenant_settings s JOIN categories c ON c.id=CAST(s.value AS INTEGER) "
                         "WHERE s.tenant_id=4 AND s.key='tax_category'").fetchone()) == (4, "Steuern")

        # die Personen: Wer das Private allein sah, verwaltet den Mandanten; zwei behalten ihre Rechte von bisher
        assert [tuple(r) for r in run("SELECT tenant_id, user_id, role FROM tenant_users WHERE tenant_id>2 ORDER BY 1, 2")] == [
            (4, 2, "admin"), (5, 2, "member"), (5, 3, "member"), (6, 3, "admin"), (7, 2, "admin")]
        lea, tom, eva = (db.one(conn, "SELECT * FROM users WHERE username=?", (name,)) for name in ("lea", "tom", "eva"))
        some = lambda rights: {key: level for key, level in rights.items() if level}      # noqa: E731
        assert set(modules.rights_of(conn, lea, 4).values()) == {2}
        assert some(modules.rights_of(conn, lea, 5)) == {"haushalt": 2, "depot": 1} and some(modules.rights_of(conn, tom, 5)) == {"haushalt": 1}
        assert some(modules.rights_of(conn, eva, 4)) == some(modules.rights_of(conn, tom, 4)) == {} == some(modules.rights_of(conn, lea, 6))
        assert some(modules.rights_of(conn, lea, 1)) == {"haushalt": 2, "depot": 1}                  # im alten bleibt alles
        assert [m["name"] for m in tenants.of_user(conn, lea)] == ["Familie", "Lea privat", "Lea privat 2", "Lea, Tom privat"]
        assert [m["name"] for m in tenants.of_user(conn, eva)] == ["Familie"]

        # die Eigenschaft «privat» und die Listen der Personen gibt es nicht mehr
        tables = {r[0] for r in run("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not {"account_users", "portfolio_users"} & tables
        for table in ("accounts", "portfolios"):
            assert "private" not in {r[1] for r in run("PRAGMA table_info({})".format(table))}
        assert run("PRAGMA foreign_key_check").fetchall() == []

        # und das Programm arbeitet damit, jeder Mandant für sich
        with db.use_tenant(1):
            assert [a["name"] for a in ledger.accounts(conn, 4)] == ["Lohnkonto", "Toms offenes Unterkonto"]
            assert [g["name"] for g in goals.overview(conn, 4)] == ["Dach"] and [p["name"] for p in depots.portfolios(conn, 4)] == ["Familiendepot"]
            hypo, = loans.overview(conn, 2)
            assert hypo["name"] == "Hypothek" and hypo["saving_accounts"] == []        # das Ansparkonto liegt jetzt im Mandanten von Lea
        with db.use_tenant(4):
            assert [(a["name"], a["sub"], a["balance"]) for a in ledger.accounts(conn, 2)] == [("Leas Sparbuch", False, -3700), ("Leas Euro", True, 0)]
            assert [g["name"] for g in goals.overview(conn, 2)] == ["Leas Ferien"] and [p["name"] for p in depots.portfolios(conn, 2)] == ["Leas Depot"]
            assert {r["pattern"]: r["account_name"] for r in classify.rules(conn, 2)} == {"kiosk": None, "geheimladen": "Leas Sparbuch"}
            assert ledger.category(conn, taxes.tax_category(conn))["name"] == "Steuern" and ledger.category(conn, tax) is None
            assert ledger.transaction(conn, 33, 2)["peer_account_name"] is None           # das Gegenkonto gehört einem anderen Mandanten
        with db.use_tenant(5):
            assert [a["name"] for a in ledger.accounts(conn, 3)] == ["Zu zweit"] and [x["name"] for x in loans.overview(conn, 3)] == ["Darlehen zu zweit"]
