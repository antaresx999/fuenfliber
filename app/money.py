"""Geldbeträge: gespeichert als ganze Zahl in der kleinsten Einheit der Währung, nie als Kommazahl."""
import re
from decimal import Decimal, InvalidOperation

THIN = "’"  # Tausendertrennzeichen nach Schweizer Schreibweise: 1’234.50

# Währungen mit Referenzkurs der Europäischen Zentralbank; die gängigsten zuerst
CURRENCIES = ["CHF", "EUR", "USD", "GBP",
              "AUD", "BRL", "CAD", "CNY", "CZK", "DKK", "HKD", "HUF", "IDR", "ILS", "INR", "ISK", "JPY", "KRW",
              "MXN", "MYR", "NOK", "NZD", "PHP", "PLN", "RON", "SEK", "SGD", "THB", "TRY", "ZAR"]
_NO_DECIMALS = {"JPY", "KRW", "ISK"}
LIMIT = 10 ** 13


def exponent(currency):
    """Zahl der Nachkommastellen der Währung."""
    return 0 if currency in _NO_DECIMALS else 2


def parse(text, currency):
    """«1’234.50», «1234,5», «1.234,50» oder «-12» -> ganze Zahl in der kleinsten Einheit. Sonst ValueError."""
    s = re.sub("[\\s'’\u00a0\u202f]", "", str(text if text is not None else ""))
    negative = s.startswith("-")
    if s[:1] in ("+", "-"):
        s = s[1:]
    if "," in s and "." in s:      # das hintere Zeichen trennt die Nachkommastellen
        cut = max(s.rfind(","), s.rfind("."))
        s = re.sub("[.,]", "", s[:cut]) + "." + s[cut + 1:]
    elif "," in s:
        if re.fullmatch(r"[1-9]\d{0,2}(,\d{3})+", s):   # 1,234 oder 1,234,567: englische Tausender
            s = s.replace(",", "")
        elif s.count(",") == 1:
            s = s.replace(",", ".")
    if not re.fullmatch(r"\d+(\.\d*)?|\.\d+", s):
        raise ValueError(text)
    try:
        scaled = Decimal(s).scaleb(exponent(currency))
    except InvalidOperation:
        raise ValueError(text)
    if scaled != scaled.to_integral_value() or scaled >= LIMIT:   # zu viele Nachkommastellen oder zu gross
        raise ValueError(text)
    return -int(scaled) if negative else int(scaled)


def plain(amount, currency):
    """Betrag ohne Vorzeichen und Trennzeichen, zum Vorbelegen eines Eingabefelds: 1234.50"""
    exp = exponent(currency)
    whole, frac = divmod(abs(amount), 10 ** exp)
    return "{}.{}".format(whole, str(frac).zfill(exp)) if exp else str(whole)


def whole(amount, currency=None):
    """Auf ganze Einheiten gerundet, ohne Währung: «1’235». Für Raster, in denen Rappen nur stören."""
    if amount is None:
        return ""
    exp = exponent(currency) if currency else 2
    value = int((Decimal(amount) / (10 ** exp)).quantize(Decimal(1), rounding="ROUND_HALF_UP"))
    return ("-" if value < 0 else "") + "{:,}".format(abs(value)).replace(",", THIN)


def fmt(amount, currency=None, plus=False, code=True):
    """Betrag zur Anzeige: «CHF 1’234.50». Ohne Währung gelten zwei Nachkommastellen."""
    if amount is None:
        return "–"
    exp = exponent(currency) if currency else 2
    whole, frac = divmod(abs(amount), 10 ** exp)
    s = "{:,}".format(whole).replace(",", THIN)
    if exp:
        s += "." + str(frac).zfill(exp)
    sign = "-" if amount < 0 else "+" if plus and amount > 0 else ""
    return "{} {}{}".format(currency, sign, s) if currency and code else sign + s
