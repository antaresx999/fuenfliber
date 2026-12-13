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
            assert [(a["name"], a["private"], a["balance"]) for a in ledger.accounts(conn, user)] == [("Lohnkonto", 0, 3750)]
            assert len(ledger.transactions(conn, {}, user)[0]) == 1
        # von Hand erfasste Buchungen gelten als vom Benutzer eingeordnet: Die Automatik lässt sie in Ruhe
        assert conn.execute("SELECT classified_by FROM transactions").fetchone()[0] == "user"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
        assert [r[0] for r in conn.execute("SELECT username FROM users ORDER BY id")] == ["admin", "lea"]
        assert conn.execute("SELECT level FROM user_rights WHERE user_id=2").fetchone()[0] == 2
        assert conn.execute("SELECT value FROM settings WHERE key='base_currency'").fetchone()[0] == "CHF"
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
                           "created_at": created, "private": 0, "holder": "", "parent_id": None}
        assert (rows[1]["id"], rows[1]["name"], rows[1]["kind"], rows[1]["closed"], rows[1]["private"]) == (7, "Geheim", "savings", 1, 1)
        # alles, was auf die Konten zeigt, zeigt weiter auf dieselben
        assert [tuple(r) for r in conn.execute("SELECT account_id, amount FROM transactions ORDER BY id")] == [(3, -1250), (7, 900)]
        assert conn.execute("SELECT account_id FROM account_users").fetchone()[0] == 7
        assert [conn.execute("SELECT account_id FROM " + t).fetchone()[0] for t in ("imports", "rules", "loans")] == [3, 3, 3]
        assert conn.execute("SELECT holder FROM imports").fetchone()[0] == ""
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='accounts_new' OR sql LIKE '%accounts_new%'").fetchone()
        # Sichtbarkeit wie zuvor: Lea sieht ihr privates Konto, der Administrator nicht
        assert [a["name"] for a in ledger.accounts(conn, 1)] == ["Lohnkonto"]
        assert [a["name"] for a in ledger.accounts(conn, 2)] == ["Lohnkonto", "Geheim"]
        # Schritt 15: die mitgelieferten Kontoarten, in ihrer Reihenfolge und mit dem Namen aus den Sprachdateien
        assert [(k["key"], k["name"]) for k in ledger.kinds(conn)] == [(k, "") for k in ledger.KINDS]
        # die neue Kontoart geht, neue Nummern folgen auf die höchste
        new = conn.execute("INSERT INTO accounts (name, kind, currency, holder) VALUES ('3a', 'pillar3a', 'CHF', 'Lea')").lastrowid
        assert new == 8
    # Die Fremdschlüssel greifen wieder: Ein Konto mit Buchungen lässt sich nicht löschen …
    conn = db.connect()
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    try:
        conn.execute("DELETE FROM accounts WHERE id=3")
        raise AssertionError("hätte scheitern müssen")
    except sqlite3.IntegrityError:
        pass
    # … und mit einem leeren Konto gehen seine Personen, die Regel verschwindet, der Kredit verliert nur das Konto
    conn.execute("DELETE FROM transactions")
    conn.execute("DELETE FROM accounts WHERE id IN (3, 7)")
    assert conn.execute("SELECT COUNT(*) FROM account_users").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 0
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
