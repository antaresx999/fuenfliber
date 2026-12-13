"""Beträge und Wechselkurse (ohne Internet)."""
import io
import shutil
import zipfile
from datetime import date, timedelta

import pytest

from app import config, db, fx, money

DAILY = b"""<?xml version="1.0" encoding="UTF-8"?>
<gesmes:Envelope xmlns:gesmes="http://www.gesmes.org/xml/2002-08-01" xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref">
<gesmes:subject>Reference rates</gesmes:subject>
<Cube><Cube time='2026-12-07'><Cube currency='USD' rate='1.0865'/><Cube currency='CHF' rate='0.9259'/></Cube></Cube>
</gesmes:Envelope>"""
HISTORY_CSV = """Date,USD,JPY,CHF,HRK,
2026-12-07,1.0865,174.31,0.9259,N/A,
2026-12-04,1.0801,173.95,0.9223,N/A,
2020-01-02,1.1193,121.75,1.0865,7.4438,
"""


def history_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("eurofxref-hist.csv", HISTORY_CSV)
    return buf.getvalue()


@pytest.fixture
def clean():
    def wipe():
        with db.get() as conn:
            for table in ("budget_years", "goals", "tax_years", "loans", "portfolios", "watchlist", "instruments"):
                conn.execute("DELETE FROM " + table)
            conn.execute("DELETE FROM transactions")
            conn.execute("DELETE FROM imports")
            conn.execute("DELETE FROM accounts")
            conn.execute("DELETE FROM fx_rates")
            conn.execute("UPDATE tenant_settings SET value='CHF' WHERE key='base_currency'")
            conn.execute("DELETE FROM tenant_settings WHERE key='budget_blocks'")
        for folder in (config.DOCS_DIR, config.INBOX_DIR):
            shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir()
    wipe()
    yield
    wipe()


@pytest.mark.parametrize("text, currency, expected", [
    ("1’234.50", "CHF", 123450), ("1'234.50", "CHF", 123450), ("1234,5", "CHF", 123450), ("1.234,50", "EUR", 123450),
    ("1,234.50", "USD", 123450), ("1,234", "USD", 123400), ("1 234.5", "CHF", 123450), ("-12", "CHF", -1200),
    ("+7", "CHF", 700), (".5", "CHF", 50), ("0", "CHF", 0), ("1'000", "JPY", 1000), ("12.", "CHF", 1200),
])
def test_betrag_lesen(text, currency, expected):
    assert money.parse(text, currency) == expected


@pytest.mark.parametrize("text, currency", [
    ("", "CHF"), ("abc", "CHF"), ("1.234", "CHF"), ("0,125", "CHF"), ("1,2,3", "CHF"), ("12.5.1", "CHF"),
    ("5.5", "JPY"), ("1e3", "CHF"), ("--5", "CHF"), ("99999999999999", "CHF"), (None, "CHF"),
])
def test_betrag_abweisen(text, currency):
    with pytest.raises(ValueError):
        money.parse(text, currency)


def test_betrag_anzeigen():
    assert money.fmt(123450, "CHF") == "CHF 1’234.50"
    assert money.fmt(-5, "EUR") == "EUR -0.05"
    assert money.fmt(1234567, "JPY") == "JPY 1’234’567"
    assert money.fmt(100, "CHF", plus=True) == "CHF +1.00"
    assert money.fmt(0, "CHF", plus=True) == "CHF 0.00"
    assert money.fmt(-99900, "CHF", code=False) == "-999.00"
    assert money.fmt(None, "CHF") == "–"
    assert money.plain(-123450, "CHF") == "1234.50" and money.plain(1000, "JPY") == "1000"
    # hin und zurück
    for amount in (0, 1, 99, 100, 123456789):
        assert money.parse(money.plain(amount, "CHF"), "CHF") == amount


def test_kursdateien_lesen():
    assert fx.parse_daily(DAILY) == [("USD", "2026-12-07", 1.0865), ("CHF", "2026-12-07", 0.9259)]
    rows = fx.parse_history(history_zip())
    assert ("CHF", "2020-01-02", 1.0865) in rows and ("HRK", "2020-01-02", 7.4438) in rows
    assert not [r for r in rows if r[0] == "HRK" and r[1] == "2026-12-07"]      # «N/A» ist kein Kurs
    assert len(rows) == 10


def test_umrechnen(clean):
    with db.get() as conn:
        fx.store(conn, fx.parse_history(history_zip()), {"CHF", "USD", "JPY"})
        chf = fx.Converter(conn, "CHF")
        assert chf(10000, "CHF") == 10000
        assert chf(10000, "EUR", "2026-12-07") == 9259                 # 100 EUR = 92.59 CHF
        assert chf(10000, "USD", "2026-12-07") == 8522                 # 100 / 1.0865 * 0.9259 = 85.218…
        assert chf(10000, "USD", "2026-12-05") == 8539                 # Samstag: Kurs vom Freitag
        assert chf(10000, "EUR", "2019-06-01") == 10865                # vor dem ersten Kurs: der erste
        assert chf(10000, "JPY", "2026-12-07") == 5312                 # Yen hat keine Nachkommastellen
        assert fx.Converter(conn, "JPY")(10000, "CHF", "2026-12-07") == 18826
        assert fx.Converter(conn, "EUR")(9259, "CHF", "2026-12-07") == 10000
        assert not chf.missing
        assert chf(500, "GBP") is None and chf.missing == {"GBP"}
        assert fx.latest_day(conn) == "2026-12-07"


def test_abruf_holt_nur_was_fehlt(clean):
    calls = []

    def download(url):
        calls.append(url)
        return history_zip() if url == fx.HISTORY_URL else DAILY

    assert fx.refresh(download) == 3 and calls == [fx.HISTORY_URL]       # leer: ganzer Verlauf, nur für CHF
    with db.get() as conn:
        assert {r[0] for r in conn.execute("SELECT DISTINCT currency FROM fx_rates")} == {"CHF"}
        conn.execute("INSERT INTO accounts (tenant_id, name, kind, currency) VALUES (1, 'Dollar', 'bank', 'USD')")
    calls.clear()
    assert fx.refresh(download) == 6 and calls == [fx.HISTORY_URL]       # neue Währung: Verlauf für beide

    # Kurse von gestern vorhanden: nur die Tageskurse
    recent = (fx._last_weekday(date.today()) - timedelta(days=1)).isoformat()
    with db.get() as conn:
        conn.execute("DELETE FROM fx_rates")      # die Musterkurse oben tragen ein festes Datum
        conn.executemany("INSERT OR REPLACE INTO fx_rates VALUES (?,?,1.0)", [("CHF", recent), ("USD", recent)])
    calls.clear()
    assert fx.refresh(download) == 2 and calls == [fx.DAILY_URL]
    # Kurse vom letzten Werktag vorhanden: nichts zu holen
    current = fx._last_weekday(date.today()).isoformat()
    with db.get() as conn:
        conn.executemany("INSERT OR REPLACE INTO fx_rates VALUES (?,?,1.0)", [("CHF", current), ("USD", current)])
    calls.clear()
    assert fx.refresh(download) == 0 and calls == []


def test_abruf_ohne_fremde_waehrung(clean):
    with db.get() as conn:
        conn.execute("UPDATE tenant_settings SET value='EUR' WHERE key='base_currency'")
    assert fx.refresh(lambda url: 1 / 0) == 0      # nur Euro: nichts zu holen
