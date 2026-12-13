"""Etappe E3: Sicherung und Wiederherstellung mit Borg – gegen ein nachgestelltes Borg und, wo vorhanden, das echte."""
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import backup, config, db
from app.main import app

from . import musterdateien as m
from .conftest import ADMIN, GERMAN, login
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, balance
from .test_import import confirm, import_id, upload

FAKE = str(Path(__file__).parent / "fake_borg.py")
URL = "/admin/sicherung"


@pytest.fixture
def borg(clean, tmp_path, monkeypatch):      # noqa: F811
    """Frischer Ordner «sicherung», leerer Verlauf, nachgestelltes Borg, Repository in einem Wegwerf-Ordner."""
    def wipe():
        shutil.rmtree(config.BACKUP_DIR, ignore_errors=True)
        with db.get() as conn:
            conn.execute("DELETE FROM backup_runs")
    wipe()
    env_file = tmp_path / "fuenfliber.env"
    env_file.write_text("FUENFLIBER_PORT=8080\n")
    monkeypatch.setattr(config, "BORG_BIN", FAKE)
    monkeypatch.setattr(config, "ENV_FILE", env_file)
    yield tmp_path / "repo"
    wipe()


def post(c, action, **data):
    return c.post(URL, data=dict(data, csrf=c.csrf, action=action))


def setup(admin, repo, **more):
    r = post(admin, "save", repo=str(repo), enabled="1", hour="3", keep_daily="14", keep_weekly="8", keep_monthly="24", **more)
    assert "Einstellungen der Sicherung sind gespeichert" in r.text
    assert "Das Repository ist angelegt" in post(admin, "init").text


def archive_dir(repo):
    return sorted((repo / "archives").iterdir())[-1]


def test_einrichten_und_sichern(admin, borg):
    html = admin.get(URL).text
    assert "noch nicht eingerichtet" in html and "borg 1.4.0 (nachgestellt)" in html and "Jetzt sichern" not in html
    assert 'command="borg serve --restrict-to-repository' in html and "ssh-ed25519 AAAA" in html
    assert "Die Adresse des Repositorys ist ungültig" in post(admin, "save", repo="http://falsch").text
    assert "Repository /" in post(admin, "check").text or "kein Repository" in post(admin, "check").text     # noch nichts eingetragen

    setup(admin, borg)
    st = backup.settings()
    assert len(st["passphrase"]) >= 40 and st["enabled"] and st["repo"] == str(borg)       # Passphrase selbst erzeugt
    mode = stat.S_IMODE((config.BACKUP_DIR / "einstellungen.json").stat().st_mode)
    assert mode == 0o600 and stat.S_IMODE((config.BACKUP_DIR / "ssh" / "id_ed25519").stat().st_mode) == 0o600
    assert "Die Verbindung steht" in post(admin, "check").text
    assert "A repository already exists" in post(admin, "init").text                        # Borg nennt den Grund
    html = admin.get(URL).text
    assert "Seit über zwei Tagen ist keine Sicherung gelungen" in html and "Jetzt sichern" in html     # noch nie gesichert
    assert "liegt auf diesem Rechner" in html

    acc = add_account(admin, iban=m.IBAN)
    confirm(admin, import_id(upload(admin, ("november.sta", m.mt940([("261103", "-84.35", "Einkauf Muster")])))))
    ok, name = backup.backup_now("manual")
    assert ok and name.startswith("fuenfliber-20")
    stored = archive_dir(borg)
    assert stored.name == name
    assert sorted(str(p.relative_to(stored)) for p in stored.rglob("*") if p.is_file()) == [
        "dokumente/konto-{}/2026/november.sta".format(acc), "sicherung/stand/fuenfliber.db", "sicherung/stand/fuenfliber.env",
        "sicherung/stand/info.json"]
    info = json.loads((stored / "sicherung/stand/info.json").read_text())
    assert info["schema"] == len(db.MIGRATIONS) and info["release"]
    copy = sqlite3.connect(stored / "sicherung/stand/fuenfliber.db")
    assert copy.execute("SELECT amount FROM transactions").fetchall() == [(-8435,)]
    assert copy.execute("SELECT COUNT(*) FROM users WHERE username='admin'").fetchone()[0] == 1       # Benutzer sind dabei
    copy.close()
    # Passphrase und SSH-Schlüssel gehen nie ins Archiv; der Zwischenstand ist wieder weg
    for path in stored.rglob("*"):
        if path.is_file():
            assert st["passphrase"].encode() not in path.read_bytes()
    assert not (config.DATA_DIR / backup.STAGE).exists()

    html = admin.get(URL + "?archive=1").text
    assert name in html and "gelungen" in html and "Sicherung, von Hand" in html and "Wiederherstellen" in html
    assert "Seit über zwei Tagen" not in html and "täglich ab 3 Uhr" in html
    assert balance(acc) == -8435


def test_wiederherstellen(admin, borg, make_user):
    setup(admin, borg)
    acc = add_account(admin, iban=m.IBAN, opening_balance="1000")
    confirm(admin, import_id(upload(admin, ("november.sta", m.mt940([("261103", "-84.35", "Einkauf Muster")], opening="0")))))
    make_user("vorher", {"haushalt": 1})
    ok, name = backup.backup_now()
    assert ok

    # danach geht einiges verloren und kommt Neues dazu
    add_tx(admin, acc, "500", counterparty="nach der Sicherung")
    extra = add_account(admin, "Später angelegt")
    make_user("nachher", {"haushalt": 2})
    with db.get() as conn:
        conn.execute("DELETE FROM transactions WHERE text='Einkauf Muster'")
    document = config.DOCS_DIR / "konto-{}".format(acc) / "2026" / "november.sta"
    original = document.read_bytes()
    document.unlink()
    (config.DOCS_DIR / "neu.txt").write_text("erst nach der Sicherung")

    form = admin.get(URL + "/wiederherstellen?archiv=" + name).text
    assert name in form and "Alles, was seit dieser Sicherung dazugekommen ist, geht verloren" in form
    data = {"csrf": admin.csrf, "archive": name}
    r = admin.post(URL + "/wiederherstellen", data=dict(data, password="falsch"))
    assert r.status_code == 400 and "bisherige Passwort stimmt nicht" in r.text and balance(acc) == 50000
    r = admin.post(URL + "/wiederherstellen", data=dict(data, archive="--help", password=ADMIN[1]))
    assert r.status_code == 400 and "Name des Archivs ist ungültig" in r.text
    r = admin.post(URL + "/wiederherstellen", data=dict(data, archive="gibtesnicht", password=ADMIN[1]))
    assert r.status_code == 400 and "does not exist" in r.text and balance(acc) == 50000

    r = admin.post(URL + "/wiederherstellen", data=dict(data, password=ADMIN[1]), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert "Wiederhergestellt aus «{}»".format(name) in admin.get("/login").text
    assert admin.get("/", follow_redirects=False).status_code == 303           # abgemeldet

    # der Stand von damals ist zurück: Buchung, Dokument, Benutzer – und das Spätere ist weg
    assert balance(acc) == 100000 - 8435
    assert document.read_bytes() == original and not (config.DOCS_DIR / "neu.txt").exists()
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM accounts WHERE id=?", (extra,)).fetchone()[0] == 0
        names = {r[0] for r in conn.execute("SELECT username FROM users")}
        assert "vorher" in names and "nachher" not in names
        last = dict(conn.execute("SELECT * FROM backup_runs ORDER BY id DESC LIMIT 1").fetchone())
        assert (last["kind"], last["ok"], last["archive"]) == ("restore", 1, name)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    # der Stand von vor der Wiederherstellung liegt als Kopie bereit
    before = sqlite3.connect(config.BACKUP_DIR / "vor-wiederherstellung.db")
    assert before.execute("SELECT counterparty FROM transactions").fetchall() == [("nach der Sicherung",)]
    before.close()
    assert (config.BACKUP_DIR / "dokumente-vor-wiederherstellung" / "neu.txt").exists()
    assert (config.BACKUP_DIR / "fuenfliber.env.aus-sicherung").read_text() == "FUENFLIBER_PORT=8080\n"
    assert not list(config.BACKUP_DIR.glob("zurueck-*"))
    # anmelden wie damals, und die Sicherung läuft weiter (ihre Einstellungen lagen nie in der Datenbank)
    fresh = TestClient(app, headers=GERMAN)
    assert login(fresh, *ADMIN).status_code == 303
    assert "Wiederherstellung" in fresh.get(URL).text and backup.backup_now()[0]


def downgrade(path, step, tmp_path, monkeypatch):
    """Bringt eine Datenbank auf den Stand nach Schritt ``step``: Was spätere Schritte anlegen, verschwindet.

    Verglichen wird mit zwei frisch angelegten Datenbanken – so kennt der Test auch künftige Schritte von selbst.
    """
    def fresh(migrations):
        target = tmp_path / "schema-{}.db".format(len(migrations))
        with monkeypatch.context() as patch:
            patch.setattr(config, "DB_PATH", target)
            patch.setattr(db, "MIGRATIONS", migrations)
            db.init()
        return sqlite3.connect(target)

    def names(conn, kind):
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type=? AND name NOT LIKE 'sqlite_%'", (kind,))}

    def columns(conn, table):
        return {r[1] for r in conn.execute("PRAGMA table_info({})".format(table))}

    old, new, conn = fresh(db.MIGRATIONS[:step]), fresh(db.MIGRATIONS), sqlite3.connect(path)
    if step < 25:       # was Schritt 25 dem ersten Mandanten gegeben hat, gilt vorher wieder für alle
        conn.execute("INSERT OR IGNORE INTO settings (key, value) SELECT key, value FROM tenant_settings WHERE tenant_id=1")
    for index in names(new, "index") - names(old, "index"):
        conn.execute("DROP INDEX IF EXISTS {}".format(index))
    for table in names(new, "table") - names(old, "table"):
        conn.execute("DROP TABLE IF EXISTS {}".format(table))

    def plan(table):
        return old.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()[0]

    for table in names(old, "table"):
        if table not in names(conn, "table"):       # ein späterer Schritt hat die Tabelle entfernt
            conn.execute(plan(table))
            continue
        try:
            if columns(old, table) - columns(conn, table):
                raise sqlite3.OperationalError("ein späterer Schritt hat eine Spalte entfernt")
            for column in columns(conn, table) - columns(old, table):
                conn.execute("ALTER TABLE {} DROP COLUMN {}".format(table, column))
        except sqlite3.OperationalError:
            # eine Spalte fehlt oder gehört zum Schlüssel (Mandant): die Tabelle nach dem alten Bauplan neu anlegen
            keep = ", ".join(sorted(columns(old, table) & columns(conn, table)))
            conn.execute(re.sub(r'^CREATE TABLE "?{}"?'.format(table), "CREATE TABLE {}_alt".format(table), plan(table)))
            conn.execute("INSERT INTO {0}_alt ({1}) SELECT {1} FROM {0}".format(table, keep))
            conn.execute("DROP TABLE {}".format(table))
            conn.execute("ALTER TABLE {0}_alt RENAME TO {0}".format(table))
    conn.execute("PRAGMA user_version = {}".format(step))
    conn.commit()
    for c in (old, new, conn):
        c.close()


def test_archive_die_nicht_passen(admin, borg, tmp_path, monkeypatch):
    setup(admin, borg)
    acc = add_account(admin, opening_balance="77")
    assert backup.backup_now()[0]
    stored = archive_dir(borg) / "sicherung/stand/fuenfliber.db"

    def edit(sql):
        conn = sqlite3.connect(stored)
        conn.executescript(sql)
        conn.close()

    # aus einer neueren Fassung: abgewiesen, nichts geändert
    edit("PRAGMA user_version = 99;")
    with pytest.raises(backup.Invalid) as info:
        backup.restore(archive_dir(borg).name)
    assert info.value.key == "bak.err_newer" and balance(acc) == 7700
    assert not (config.BACKUP_DIR / "vor-wiederherstellung.db").exists() and not backup.running["kind"]

    # aus einer älteren Fassung (Stand von Schritt 5): wird beim Wiederherstellen auf den heutigen Stand gehoben
    downgrade(stored, 5, tmp_path, monkeypatch)
    edit("UPDATE accounts SET opening_balance = 4200;")
    backup.restore(archive_dir(borg).name)
    assert balance(acc) == 4200
    with db.get() as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(db.MIGRATIONS)
        assert [r[0] for r in conn.execute("SELECT kind FROM backup_runs")] == ["restore"]

    # beschädigt: abgewiesen
    stored.write_bytes(b"das ist keine Datenbank" * 100)
    with pytest.raises(backup.Invalid) as info:
        backup.restore(archive_dir(borg).name)
    assert info.value.key == "bak.err_damaged" and balance(acc) == 4200
    stored.unlink()
    with pytest.raises(backup.Invalid) as info:
        backup.restore(archive_dir(borg).name)
    assert info.value.key == "bak.err_no_db"


def test_misslungene_laeufe(admin, borg, monkeypatch):
    setup(admin, borg)

    def last():
        with db.get() as conn:
            return dict(conn.execute("SELECT * FROM backup_runs ORDER BY id DESC LIMIT 1").fetchone())

    monkeypatch.setenv("FAKE_BORG_FAIL", "create")
    ok, message = backup.backup_now("auto")
    assert not ok and message == "Borg meldet Fehler 2. Connection closed by remote host. Is borg working on the server?"
    assert (last()["ok"], last()["kind"], last()["message"]) == (0, "auto", message) and not backup.running["kind"]
    assert "misslungen" in admin.get(URL).text and "Is borg working on the server?" in admin.get(URL).text

    monkeypatch.setenv("FAKE_BORG_FAIL", "")
    monkeypatch.setenv("FAKE_BORG_KILL", "create")           # von aussen beendet: gilt nicht als gelungen
    ok, message = backup.backup_now()
    assert not ok and "Borg wurde von aussen beendet (Signal 9)" in message and last()["ok"] == 0
    assert "Seit über zwei Tagen ist keine Sicherung gelungen" in admin.get("/").text

    monkeypatch.setenv("FAKE_BORG_KILL", "")
    monkeypatch.setenv("FAKE_BORG_FAIL", "prune")            # gesichert ist gesichert, auch wenn das Ausdünnen scheitert
    ok, _ = backup.backup_now()
    assert ok and last()["ok"] == 1 and "liessen sich nicht ausdünnen" in last()["message"]

    monkeypatch.setenv("FAKE_BORG_FAIL", "")
    backup.save_settings({"passphrase": "falsch"})
    assert "passphrase supplied in BORG_PASSPHRASE is incorrect" in post(admin, "check").text
    backup.save_settings({"repo": str(borg) + "-woanders"})
    assert "does not exist" in post(admin, "check").text
    backup.save_settings({"repo": "ssh://borg@unbestaetigt.example/./repo"})
    assert "Host key verification failed" in post(admin, "check").text
    monkeypatch.setattr(config, "BORG_BIN", "/gibt/es/nicht/borg")
    assert not backup.backup_now()[0] and "nicht installiert" in admin.get(URL).text


def test_zeitplan(admin, borg):
    assert not backup.due(datetime(2026, 12, 8, 4, 0))                 # nicht eingerichtet
    setup(admin, borg)
    today = datetime.now().replace(hour=4, minute=0)
    assert not backup.due(today.replace(hour=2))                       # vor der eingestellten Stunde
    assert backup.due(today) and backup.due(today.replace(hour=23))
    assert backup.backup_now("manual")[0] and backup.due(today)        # eine von Hand ersetzt die tägliche nicht
    assert backup.backup_now("auto")[0] and not backup.due(today)      # heute schon gelaufen
    backup.save_settings({"enabled": False})
    with db.get() as conn:
        conn.execute("DELETE FROM backup_runs")
    assert not backup.due(today)
    # ein misslungener Versuch zählt als Versuch: nicht jede Minute neu
    backup.save_settings({"enabled": True, "repo": str(borg) + "-weg"})
    assert not backup.backup_now("auto")[0] and not backup.due(today)


def test_nur_aufbewahren_was_eingestellt_ist(admin, borg):
    setup(admin, borg)
    post(admin, "save", repo=str(borg), keep_daily="2", keep_weekly="0", keep_monthly="0", hour="99")
    assert backup.settings()["hour"] == 23 and backup.settings()["passphrase"]         # Passphrase bleibt, Unsinn wird begrenzt
    for stamp in ("2026-12-01T030000", "2026-12-02T030000", "2026-12-03T030000"):
        shutil.copytree(archive_dir(borg), borg / "archives" / ("fuenfliber-" + stamp)) if list((borg / "archives").iterdir()) \
            else (borg / "archives" / ("fuenfliber-" + stamp)).mkdir()
    assert backup.backup_now()[0]
    assert len(list((borg / "archives").iterdir())) == 2
    assert len(backup.archives()) == 2 and backup.archives()[0]["name"] > backup.archives()[1]["name"]     # neueste zuerst


def test_uebersicht_und_rechte(admin, borg, make_user):
    html = admin.get("/").text
    assert "Die Sicherung ist noch nicht eingerichtet" in html and 'href="/admin/sicherung"' in html
    setup(admin, borg)
    assert backup.backup_now()[0]
    html = admin.get("/").text
    assert "nicht eingerichtet" not in html and "keine Sicherung gelungen" not in html
    user = make_user("ohneadmin", {"haushalt": 2, "import": 2})
    assert "Sicherung" not in user.get("/").text
    assert user.get(URL).status_code == 403 and user.get(URL + "/wiederherstellen").status_code == 403
    for action in ("save", "run", "init", "check", "secret", "scan", "trust"):
        assert post(user, action).status_code == 403
    assert user.post(URL + "/wiederherstellen", data={"csrf": user.csrf, "archive": "x", "password": "x"}).status_code == 403
    assert admin.post(URL, data={"action": "run"}).status_code == 400                   # ohne Token
    assert post(admin, "quatsch").status_code == 400


def test_angaben_fuer_den_notfall(admin, borg):
    setup(admin, borg)
    secret = backup.settings()["passphrase"]
    assert secret not in admin.get(URL).text
    assert "bisherige Passwort stimmt nicht" in post(admin, "secret", password="falsch").text
    r = post(admin, "secret", password=ADMIN[1])
    assert secret in r.text and "BORG_KEY nachgestellt" in r.text and r.headers["cache-control"] == "no-store"
    assert secret not in admin.get(URL).text                                             # nur in dieser einen Antwort


def test_ssh_schluessel_und_fingerabdruck(borg):
    public = backup.public_key()
    assert public.startswith("ssh-ed25519 ") and backup.public_key() == public          # entsteht einmal
    shown = subprocess.run(["ssh-keygen", "-lf", str(config.BACKUP_DIR / "ssh" / "id_ed25519.pub")],
                           capture_output=True, text=True).stdout.split()[1]
    scan = backup.parse_scan("# rechner:22 SSH-2.0-OpenSSH\nrechner {}\nrechner unsinn\n\n".format(" ".join(public.split()[:2])))
    assert [k["fingerprint"] for k in scan] == [shown] and scan[0]["type"] == "ssh-ed25519"
    assert backup.trust([k["line"] for k in scan] + ["boese -oProxyCommand=x"]) == 1
    assert backup.trusted() == scan
    assert backup.scan_host("/ein/ordner") == []
    env = backup._env(backup.settings())
    assert "StrictHostKeyChecking=yes" in env["BORG_RSH"] and "-F /dev/null" in env["BORG_RSH"]
    assert env["BORG_BASE_DIR"] == str(config.BACKUP_DIR / "borg")


@pytest.mark.skipif(not shutil.which("borg"), reason="Das echte Borg ist auf diesem Rechner nicht installiert")
def test_mit_echtem_borg(admin, borg, monkeypatch):
    monkeypatch.setattr(config, "BORG_BIN", "")
    setup(admin, borg)
    assert "repokey" in json.dumps(backup.check())
    acc = add_account(admin, iban=m.IBAN, opening_balance="1000")
    confirm(admin, import_id(upload(admin, ("november.sta", m.mt940([("261103", "-84.35", "Einkauf Muster")], opening="0")))))
    ok, name = backup.backup_now()
    assert ok, name
    assert [a["name"] for a in backup.archives()] == [name] and "BORG_KEY" in backup.key_export()
    add_tx(admin, acc, "500")
    document = config.DOCS_DIR / "konto-{}".format(acc) / "2026" / "november.sta"
    document.unlink()
    backup.restore(name)
    assert balance(acc) == 100000 - 8435 and document.is_file()
    assert backup.backup_now()[0] and len(backup.archives()) == 2
    backup.save_settings({"passphrase": "falsch"})
    with pytest.raises(backup.BorgError):
        backup.check()
