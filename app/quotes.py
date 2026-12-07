"""Kurse der Titel: Yahoo Finance (Aktien, ETFs, Fonds), CoinGecko (Kryptowährungen), dazu Kurse von Hand.

Übernommen aus dem Programm «Musterdepot». Beide Quellen sind frei zugängliche Schnittstellen ohne Zusage –
fällt eine aus, bleibt der letzte Kurs stehen und der Titel trägt einen Hinweis. Wechselkurse kommen nicht von
hier, sondern wie überall in Fünfliber von der Europäischen Zentralbank (fx.py).

Netzzugriffe geschehen nie innerhalb einer Datenbank-Transaktion.
"""
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from . import config, db, fx, ledger, money

log = logging.getLogger("fuenfliber.quotes")

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) Fuenfliber/1.0"
YAHOO = "https://query1.finance.yahoo.com"
YAHOO_SEARCH = "https://query2.finance.yahoo.com/v1/finance/search"
COINGECKO = "https://api.coingecko.com/api/v3"
MAX_BYTES = 5 * 1024 * 1024

KINDS = ["stock", "etf", "fund", "crypto", "other"]
PROVIDERS = {"yahoo": "Yahoo Finance", "coingecko": "CoinGecko"}
YAHOO_KINDS = {"EQUITY": "stock", "ETF": "etf", "MUTUALFUND": "fund", "CRYPTOCURRENCY": "crypto"}
# Yahoo liefert manche Börsen in Hundertsteln (Pence, Cent, Agorot)
MINOR_UNITS = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ILA": "ILS"}


class QuoteError(ledger.Invalid):
    """Kurs nicht zu bekommen; ``key`` ist ein Schlüssel der Sprachdateien (ohne Platzhalter)."""


# Nach «Too Many Requests» eine Weile Ruhe geben
_cooldown = {}
_cooldown_lock = threading.Lock()


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _ts(epoch):
    return datetime.fromtimestamp(int(epoch), timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _get_json(url, params=None, headers=None, service=""):
    if config.OFFLINE:
        raise QuoteError("dep.q_offline")
    with _cooldown_lock:
        until = _cooldown.get(service, 0)
    if until > time.monotonic():
        raise QuoteError("dep.q_busy")
    if params:
        url += "?" + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, headers=dict({"User-Agent": USER_AGENT, "Accept": "application/json"},
                                                       **(headers or {})))
    try:
        with urllib.request.urlopen(request, timeout=config.HTTP_TIMEOUT, context=fx._tls()) as resp:
            data = resp.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("Antwort ist unerwartet gross")
        return json.loads(data.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            with _cooldown_lock:
                _cooldown[service] = time.monotonic() + 300
            raise QuoteError("dep.q_busy")
        raise QuoteError("dep.q_notfound" if exc.code == 404 else "dep.q_http")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        log.info("%s nicht erreichbar: %s", service, exc)
        raise QuoteError("dep.q_unreachable")


def _cg_headers():
    return {"x-cg-demo-api-key": config.COINGECKO_KEY} if config.COINGECKO_KEY else {}


# --------------------------------------------------------------------------- #
# Suche
# --------------------------------------------------------------------------- #

def search(query):
    """Sucht bei Yahoo und CoinGecko. Gibt (Treffer, Schlüssel der Fehlermeldungen) zurück."""
    results, errors = [], []
    query = query.strip()
    if not query:
        return results, errors
    try:
        data = _get_json(YAHOO_SEARCH, {"q": query, "quotesCount": 15, "newsCount": 0, "listsCount": 0},
                         service="yahoo")
        for q in data.get("quotes", []):
            kind = YAHOO_KINDS.get(q.get("quoteType", ""))
            if not kind or not q.get("symbol"):
                continue
            results.append({"provider": "yahoo", "symbol": q["symbol"], "ticker": q["symbol"],
                            "name": q.get("longname") or q.get("shortname") or q["symbol"],
                            "kind": kind, "exchange": q.get("exchDisp") or q.get("exchange", "")})
    except QuoteError as exc:
        errors.append(exc.key)
    try:
        data = _get_json(COINGECKO + "/search", {"query": query}, _cg_headers(), service="coingecko")
        for c in data.get("coins", [])[:8]:
            results.append({"provider": "coingecko", "symbol": c["id"], "ticker": (c.get("symbol") or "").upper(),
                            "name": c.get("name") or c["id"], "kind": "crypto", "exchange": ""})
    except QuoteError as exc:
        errors.append(exc.key)
    return results, sorted(set(errors))


# --------------------------------------------------------------------------- #
# Yahoo
# --------------------------------------------------------------------------- #

def _yahoo_chart(symbol, rng=None, interval="1d", period=None):
    """Kursdaten für einen Zeitraum: rng wie '5d' oder '5y', oder period=(Beginn, Ende) in Sekunden."""
    params = {"interval": interval}
    if period:
        params.update(period1=int(period[0]), period2=int(period[1]))
    else:
        params["range"] = rng
    data = _get_json(YAHOO + "/v8/finance/chart/" + urllib.parse.quote(symbol), params, service="yahoo")
    chart = data.get("chart") or {}
    if chart.get("error") or not chart.get("result"):
        raise QuoteError("dep.q_nodata")
    return chart["result"][0]


def _yahoo_closes(result):
    """[(Tag, Schlusskurs)] aus einer Chart-Antwort."""
    stamps = result.get("timestamp") or []
    quote = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quote.get("close") or []
    offset = (result.get("meta") or {}).get("gmtoffset") or 0
    out = {}
    for stamp, close in zip(stamps, closes):
        if close is None:
            continue
        day = datetime.fromtimestamp(int(stamp) + offset, timezone.utc).strftime("%Y-%m-%d")
        out[day] = float(close)
    return sorted(out.items())


def parse_yahoo_quote(result):
    meta = result.get("meta") or {}
    price = meta.get("regularMarketPrice")
    if price is None:
        raise QuoteError("dep.q_nodata")
    currency = meta.get("currency") or "USD"
    factor = 1.0
    if currency in MINOR_UNITS:
        currency, factor = MINOR_UNITS[currency], 0.01
    closes = _yahoo_closes(result)
    market_time = meta.get("regularMarketTime")
    prev = None
    if market_time:
        offset = meta.get("gmtoffset") or 0
        today = datetime.fromtimestamp(int(market_time) + offset, timezone.utc).strftime("%Y-%m-%d")
        earlier = [c for d, c in closes if d < today]
        if earlier:
            prev = earlier[-1]
    if prev is None:
        prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    return {
        "price": float(price) * factor,
        "prev_close": float(prev) * factor if prev else None,
        "price_time": _ts(market_time) if market_time else now(),
        "currency": currency,
        "name": meta.get("longName") or meta.get("shortName") or "",
        "exchange": meta.get("fullExchangeName") or meta.get("exchangeName") or "",
        "kind": YAHOO_KINDS.get(meta.get("instrumentType", "")),
    }


def parse_yahoo_history(result):
    meta = result.get("meta") or {}
    factor = 0.01 if meta.get("currency") in MINOR_UNITS else 1.0
    return [(d, c * factor) for d, c in _yahoo_closes(result)]


# --------------------------------------------------------------------------- #
# CoinGecko (Preise immer in USD)
# --------------------------------------------------------------------------- #

def parse_coingecko_quotes(data):
    out = {}
    for cid, v in data.items():
        if "usd" not in v:
            continue
        price = float(v["usd"])
        change = v.get("usd_24h_change")
        out[cid] = {"price": price,
                    "prev_close": price / (1 + change / 100) if change not in (None, -100) else None,
                    "price_time": _ts(v["last_updated_at"]) if v.get("last_updated_at") else now(),
                    "currency": "USD"}
    return out


def _coingecko_quotes(ids):
    return parse_coingecko_quotes(_get_json(COINGECKO + "/simple/price", {
        "ids": ",".join(ids), "vs_currencies": "usd", "include_24hr_change": "true",
        "include_last_updated_at": "true"}, _cg_headers(), service="coingecko"))


def _coingecko_history(cid):
    data = _get_json(COINGECKO + "/coins/{}/market_chart".format(urllib.parse.quote(cid)),
                     {"vs_currency": "usd", "days": 365, "interval": "daily"}, _cg_headers(), service="coingecko")
    out = {}
    for ms, price in data.get("prices", []):
        out[datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d")] = float(price)
    return sorted(out.items())


# --------------------------------------------------------------------------- #
# Titel anlegen und Kurse nachführen
# --------------------------------------------------------------------------- #

def instrument(conn, instrument_id):
    return db.one(conn, "SELECT * FROM instruments WHERE id=?", (instrument_id,))


def get_or_create(provider, symbol, ticker="", name="", kind="stock", exchange=""):
    """Legt einen Titel an (mit erster Kursabfrage) oder gibt den vorhandenen zurück."""
    symbol = symbol.strip()[:60]
    if provider not in PROVIDERS or not symbol:
        raise QuoteError("dep.q_source")
    with db.get() as conn:
        row = db.one(conn, "SELECT * FROM instruments WHERE provider=? AND symbol=?", (provider, symbol))
    if row:
        return row
    if provider == "yahoo":
        q = parse_yahoo_quote(_yahoo_chart(symbol, "5d"))
        name, kind, exchange = q["name"] or name or symbol, q["kind"] or kind, q["exchange"] or exchange
    else:
        q = _coingecko_quotes([symbol]).get(symbol)
        if not q:
            raise QuoteError("dep.q_nodata")
        kind = "crypto"
    with db.get() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO instruments (provider, symbol, ticker, name, kind, currency, exchange, price, "
            "prev_close, price_time, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (provider, symbol, (ticker or symbol)[:30], (name or symbol)[:120], kind if kind in KINDS else "other",
             q["currency"], exchange[:60], q["price"], q["prev_close"], q["price_time"], now()))
        row = db.one(conn, "SELECT * FROM instruments WHERE provider=? AND symbol=?", (provider, symbol))
        conn.execute("INSERT OR REPLACE INTO price_history (instrument_id, day, close) VALUES (?,?,?)",
                     (row["id"], q["price_time"][:10], q["price"]))
    fx.wake()      # vielleicht eine Währung, für die noch kein Wechselkurs da ist
    return row


def create_manual(conn, form):
    """Titel mit Kurs von Hand – für alles, was die Kursquellen nicht kennen."""
    name, ticker = (form.get("name") or "").strip()[:120], (form.get("ticker") or "").strip().upper()[:30]
    currency = (form.get("currency") or "").strip().upper()
    price = number(form.get("price"))
    if not name or not ticker or not price or price <= 0:
        raise ledger.Invalid("dep.err_manual")
    if currency not in money.CURRENCIES:
        raise ledger.Invalid("hh.currency_invalid")
    if conn.execute("SELECT 1 FROM instruments WHERE provider='manual' AND symbol=?", (ticker,)).fetchone():
        raise ledger.Invalid("dep.err_ticker_taken", ticker=ticker)
    stamp = now()
    instrument_id = conn.execute(
        "INSERT INTO instruments (provider, symbol, ticker, name, kind, currency, price, prev_close, price_time, "
        "updated_at) VALUES ('manual',?,?,?,?,?,?,?,?,?)",
        (ticker, ticker, name, form.get("kind") if form.get("kind") in KINDS else "other", currency, price, price,
         stamp, stamp)).lastrowid
    conn.execute("INSERT OR REPLACE INTO price_history VALUES (?,?,?)", (instrument_id, stamp[:10], price))
    return instrument_id


def set_price(conn, inst, price):
    """Neuer Kurs von Hand. Der Vortageskurs rückt nur beim ersten Kurs eines neuen Tages nach."""
    if not price or price <= 0:
        raise ledger.Invalid("dep.err_price")
    stamp = now()
    prev = inst["price"] if (inst["price_time"] or "")[:10] != stamp[:10] else inst["prev_close"]
    conn.execute("UPDATE instruments SET price=?, prev_close=?, price_time=?, updated_at=?, last_error='' WHERE id=?",
                 (price, prev, stamp, stamp, inst["id"]))
    conn.execute("INSERT OR REPLACE INTO price_history VALUES (?,?,?)", (inst["id"], stamp[:10], price))


def number(text):
    """«1’234.50», «1'234,5» oder «0.00012» -> Kommazahl; leer -> None. Sonst Invalid."""
    s = "".join(ch for ch in str(text if text is not None else "") if ch not in " '’  ").replace(",", ".")
    if not s:
        return None
    try:
        value = float(s)
    except ValueError:
        raise ledger.Invalid("dep.err_number", value=str(text)[:40])
    if value != value or value in (float("inf"), float("-inf")) or abs(value) > 1e15:
        raise ledger.Invalid("dep.err_number", value=str(text)[:40])
    return value


def refresh(instruments, max_age=None):
    """Führt die Kurse der Titel nach (Liste von dicts). Gibt die Fehler je Titel zurück: {id: Schlüssel}."""
    max_age = config.QUOTE_MAX_AGE if max_age is None else max_age
    current = datetime.now(timezone.utc)

    def stale(inst):
        if not inst.get("updated_at"):
            return True
        stamp = datetime.strptime(inst["updated_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return (current - stamp).total_seconds() >= max_age

    todo = [i for i in instruments if i["provider"] != "manual" and stale(i)]
    results, errors = {}, {}
    for inst in [i for i in todo if i["provider"] == "yahoo"]:
        try:
            results[inst["id"]] = parse_yahoo_quote(_yahoo_chart(inst["symbol"], "5d"))
        except QuoteError as exc:
            errors[inst["id"]] = exc.key
    crypto = [i for i in todo if i["provider"] == "coingecko"]
    for start in range(0, len(crypto), 100):
        chunk = crypto[start:start + 100]
        try:
            got = _coingecko_quotes([i["symbol"] for i in chunk])
            for inst in chunk:
                if inst["symbol"] in got:
                    results[inst["id"]] = got[inst["symbol"]]
                else:
                    errors[inst["id"]] = "dep.q_nodata"
        except QuoteError as exc:
            for inst in chunk:
                errors[inst["id"]] = exc.key
    if results or errors:
        with db.get() as conn:
            for instrument_id, q in results.items():
                conn.execute("UPDATE instruments SET price=?, prev_close=?, price_time=?, updated_at=?, last_error='' "
                             "WHERE id=?", (q["price"], q["prev_close"], q["price_time"], now(), instrument_id))
                conn.execute("INSERT OR REPLACE INTO price_history (instrument_id, day, close) VALUES (?,?,?)",
                             (instrument_id, q["price_time"][:10], q["price"]))
            for instrument_id, key in errors.items():
                conn.execute("UPDATE instruments SET last_error=? WHERE id=?", (key, instrument_id))
    return errors


def refresh_one(instrument_id, max_age=None):
    """Der Titel mit möglichst frischem Kurs. Ein Fehler der Quelle steht danach in ``last_error``."""
    with db.get() as conn:
        inst = instrument(conn, instrument_id)
    if not inst:
        raise QuoteError("dep.q_source")
    refresh([inst], max_age)
    with db.get() as conn:
        return instrument(conn, instrument_id)


def load_history(instrument_id, force=False):
    """Holt den Kursverlauf, höchstens einmal am Tag. Gibt den Schlüssel einer Fehlermeldung zurück oder None."""
    with db.get() as conn:
        inst = instrument(conn, instrument_id)
    if not inst or inst["provider"] == "manual":
        return None
    if not force and (inst.get("history_at") or "")[:10] == now()[:10]:
        return None
    try:
        if inst["provider"] == "yahoo":
            rows = parse_yahoo_history(_yahoo_chart(inst["symbol"], "5y"))
        else:
            rows = _coingecko_history(inst["symbol"])
    except QuoteError as exc:
        return exc.key
    with db.get() as conn:
        conn.executemany("INSERT OR REPLACE INTO price_history (instrument_id, day, close) VALUES (?,?,?)",
                         [(instrument_id, d, c) for d, c in rows])
        conn.execute("UPDATE instruments SET history_at=? WHERE id=?", (now(), instrument_id))
    return None


def price_on(instrument_id, day):
    """Schlusskurs am Tag oder am letzten Handelstag davor: (Kurs, Tag) oder (None, None)."""
    with db.get() as conn:
        inst = instrument(conn, instrument_id)
    if not inst:
        return None, None
    if inst["provider"] == "yahoo":
        try:      # gezielt den Zeitraum abfragen – das reicht auch weiter zurück als der gespeicherte Verlauf
            start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
            rows = [r for r in parse_yahoo_history(_yahoo_chart(inst["symbol"], period=(start - 10 * 86400, start + 2 * 86400)))
                    if r[0] <= day]
            if rows:
                return rows[-1][1], rows[-1][0]
        except QuoteError:
            pass
    elif inst["provider"] == "coingecko":
        load_history(instrument_id)
    earliest = (date.fromisoformat(day) - timedelta(days=10)).isoformat()
    with db.get() as conn:
        row = conn.execute("SELECT close, day FROM price_history WHERE instrument_id=? AND day<=? AND day>=? "
                           "ORDER BY day DESC LIMIT 1", (instrument_id, day, earliest)).fetchone()
    return (row[0], row[1]) if row else (None, None)
