"""Einstellungen über Umgebungsvariablen (siehe deploy/fuenfliber.env)."""
import os
import secrets
import time
from pathlib import Path


def _env(name, default=""):
    return os.environ.get("FUENFLIBER_" + name, default)


DATA_DIR = Path(_env("DATA", "/var/lib/fuenfliber")).resolve()
DB_PATH = DATA_DIR / "fuenfliber.db"
# Ablage der eingelesenen Dokumente, nach Konto und Jahr
DOCS_DIR = DATA_DIR / "dokumente"

SITE_NAME = _env("SITE_NAME", "Fünfliber")
# Sprache für Besucher, deren Browser keine der vier Sprachen wünscht
DEFAULT_LANG = _env("LANGUAGE", "de")
COOKIE_SECURE = _env("COOKIE_SECURE", "0") == "1"
ADMIN_USER = _env("ADMIN_USER", "admin")
ADMIN_PASSWORD = _env("ADMIN_PASSWORD", "")
SESSION_DAYS = int(_env("SESSION_DAYS", "14"))
PASSWORD_MIN = 10

# 1 = nichts aus dem Internet holen (Wechselkurse bleiben, wie sie sind)
OFFLINE = _env("OFFLINE", "0") == "1"
HTTP_TIMEOUT = float(_env("HTTP_TIMEOUT", "20"))
# Depots: wie oft (Sekunden) Kurse geholt und offene Aufträge geprüft werden; 0 = nie von selbst
QUOTE_SECONDS = int(_env("QUOTE_SECONDS", "300"))
# Kurse, die jünger sind (Sekunden), werden beim Handeln nicht neu abgefragt
QUOTE_MAX_AGE = 60
# freiwilliger Demo-Schlüssel von CoinGecko (höhere Grenzen)
COINGECKO_KEY = _env("COINGECKO_KEY", "")
# Sicherung: das Programm «borg» (leer = im Suchpfad) und die Einstellungsdatei, die mitgesichert wird
BORG_BIN = _env("BORG_BIN", "")
ENV_FILE = Path(_env("ENV_FILE", "/etc/fuenfliber.env"))
BACKUP_DIR = DATA_DIR / "sicherung"
# Eingangsordner: Was hier abgelegt wird (etwa über die SMB-Freigabe), liest Fünfliber von selbst ein
INBOX_DIR = Path(_env("INBOX", str(DATA_DIR / "eingang"))).resolve()
INBOX_SECONDS = int(_env("INBOX_SECONDS", "20"))
# Grösste Datei, die sich hochladen lässt (MB), und wie viele Dateien auf einmal
UPLOAD_MAX_MB = int(_env("UPLOAD_MAX_MB", "20"))
UPLOAD_MAX_FILES = 50


def ensure_dirs():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DOCS_DIR.mkdir(mode=0o750, exist_ok=True)
    INBOX_DIR.mkdir(mode=0o770, parents=True, exist_ok=True)


def secret_key():
    """Schlüssel für die Sitzungs-Cookies: aus der Umgebung oder einmalig erzeugt im Datenordner."""
    env = _env("SECRET_KEY")
    if env:
        return env
    path = DATA_DIR / "secret.key"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(secrets.token_urlsafe(48))
    except FileExistsError:
        pass
    for _ in range(50):
        key = path.read_text().strip()
        if key:
            return key
        time.sleep(0.05)
    raise RuntimeError("secret.key ist leer")
