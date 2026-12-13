"""Wechselkurse: Referenzkurse der Europäischen Zentralbank, Umrechnen zwischen Währungen.

Gespeichert wird nur, was gebraucht wird: die Leitwährung und die Währungen der Konten, Depots und Titel.
"""
import csv
import io
import logging
import ssl
import threading
import urllib.request
import zipfile
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from xml.etree import ElementTree

from . import config, db, money

log = logging.getLogger("fuenfliber.fx")

DAILY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
HISTORY_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"
MAX_BYTES = 20 * 1024 * 1024


# --------------------------------------------------------------------------- #
# Umrechnen
# --------------------------------------------------------------------------- #

def rate(conn, currency, day=None):
    """Einheiten der Währung je Euro am Tag (sonst der letzte Kurs davor, sonst der erste danach). None = unbekannt."""
    if currency == "EUR":
        return 1.0
    day = day or date.today().isoformat()
    row = conn.execute("SELECT rate FROM fx_rates WHERE currency=? AND day<=? ORDER BY day DESC LIMIT 1",
                       (currency, day)).fetchone()
    if not row:
        row = conn.execute("SELECT rate FROM fx_rates WHERE currency=? ORDER BY day LIMIT 1", (currency,)).fetchone()
    return row[0] if row else None


class Converter:
    """Rechnet Beträge in eine Zielwährung um und merkt sich, für welche Währungen der Kurs fehlt."""

    def __init__(self, conn, target):
        self.conn, self.target = conn, target
        self.missing = set()
        self._rates = {}

    def _rate(self, currency, day):
        key = (currency, day)
        if key not in self._rates:
            self._rates[key] = rate(self.conn, currency, day)
        return self._rates[key]

    def __call__(self, amount, currency, day=None):
        """Betrag (kleinste Einheit) in der Zielwährung; None, wenn ein Kurs fehlt."""
        if currency == self.target:
            return amount
        src, dst = self._rate(currency, day), self._rate(self.target, day)
        if not src or not dst:
            self.missing.add(currency if not src else self.target)
            return None
        value = (Decimal(amount).scaleb(-money.exponent(currency)) / Decimal(repr(src)) * Decimal(repr(dst)))
        return int(value.scaleb(money.exponent(self.target)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def factor(conn, src, dst, day=None):
    """1 Einheit ``src`` = so viele Einheiten ``dst`` (am Tag, sonst zum letzten Kurs). None, wenn ein Kurs fehlt."""
    if src == dst:
        return 1.0
    a, b = rate(conn, src, day), rate(conn, dst, day)
    return b / a if a and b else None


def latest_day(conn):
    return conn.execute("SELECT MAX(day) FROM fx_rates").fetchone()[0]


# --------------------------------------------------------------------------- #
# Abrufen
# --------------------------------------------------------------------------- #

def needed(conn):
    """Währungen, für die Kurse gebraucht werden (ohne Euro, die Bezugsgrösse der Kurse) – für alle Mandanten: Die
    Kurse sind gemeinsam."""
    wanted = {r[0] for r in conn.execute("SELECT currency FROM accounts UNION SELECT currency FROM portfolios "
                                         "UNION SELECT currency FROM instruments "
                                         "UNION SELECT value FROM tenant_settings WHERE key='base_currency'")}
    return {c for c in wanted if c != "EUR" and c in money.CURRENCIES}


def parse_daily(data):
    """Tageskurse (XML) -> Liste von (Währung, Tag, Kurs)."""
    rows = []
    for cube in ElementTree.fromstring(data).iter("{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}Cube"):
        day = cube.get("time")
        if day:
            for item in cube:
                rows.append((item.get("currency"), day, float(item.get("rate"))))
    return rows


def parse_history(data):
    """Verlauf seit 1999 (ZIP mit einer CSV-Datei) -> Liste von (Währung, Tag, Kurs)."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.infolist()[0]
        if info.file_size > MAX_BYTES:
            raise ValueError("Kursdatei ist unerwartet gross")
        text = archive.read(info).decode("utf-8")
    rows = []
    for line in csv.DictReader(io.StringIO(text)):
        day = (line.get("Date") or "").strip()
        for currency, value in line.items():
            if currency and currency != "Date" and value and value.strip() not in ("", "N/A"):
                try:
                    rows.append((currency.strip(), day, float(value)))
                except ValueError:
                    pass
    return rows


def store(conn, rows, currencies):
    keep = [r for r in rows if r[0] in currencies and r[2] > 0]
    conn.executemany("INSERT OR REPLACE INTO fx_rates (currency, day, rate) VALUES (?,?,?)", keep)
    return len(keep)


def _tls():
    """Geprüfte Verbindung: Zertifikate des Systems, dazu die von certifi, falls das Paket da ist.

    Debian bringt die Zertifikate mit (Paket ca-certificates). Python von python.org auf dem Mac kennt keine –
    dort hilft certifi, das mit den Test-Paketen kommt.
    """
    context = ssl.create_default_context()
    try:
        import certifi
        context.load_verify_locations(certifi.where())
    except ImportError:
        pass
    return context


def _download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "fuenfliber"})
    with urllib.request.urlopen(request, timeout=config.HTTP_TIMEOUT, context=_tls()) as resp:
        data = resp.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Antwort ist unerwartet gross")
    return data


def refresh(download=_download):
    """Holt, was fehlt: den ganzen Verlauf für neue Währungen oder nach einer Lücke, sonst die Kurse des Tages."""
    with db.get() as conn:
        wanted = needed(conn)
        have = {r[0]: r[1] for r in conn.execute("SELECT currency, MAX(day) FROM fx_rates GROUP BY currency")}
    if not wanted:
        return 0
    today = date.today()
    stale = (today - timedelta(days=5)).isoformat()
    if any(have.get(c, "") < stale for c in wanted):
        rows = parse_history(download(HISTORY_URL))
    elif all(have[c] >= _last_weekday(today).isoformat() for c in wanted):
        return 0
    else:
        rows = parse_daily(download(DAILY_URL))
    with db.get() as conn:
        return store(conn, rows, wanted)


def _last_weekday(day):
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


# --------------------------------------------------------------------------- #
# Hintergrunddienst
# --------------------------------------------------------------------------- #

_wake = threading.Event()
_stop = threading.Event()
_thread = None
INTERVAL = 6 * 3600


def wake():
    """Sofort nachsehen – etwa wenn ein Konto in einer neuen Währung angelegt wurde."""
    _wake.set()


def _loop():
    while not _stop.is_set():
        try:
            count = refresh()
            if count:
                log.info("%d Wechselkurse gespeichert", count)
        except Exception as exc:   # kein Netz, Quelle nicht erreichbar: später wieder versuchen
            log.warning("Wechselkurse nicht geholt: %s", exc)
        _wake.wait(INTERVAL)
        _wake.clear()


def start():
    global _thread
    if config.OFFLINE or _thread:
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="fx", daemon=True)
    _thread.start()


def stop():
    global _thread
    _stop.set()
    _wake.set()
    _thread = None
