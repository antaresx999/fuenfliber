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
