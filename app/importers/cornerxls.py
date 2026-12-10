"""Cornèrcard / BonusCard: der Export der Transaktionen als Excel-Datei (.xls).

Ein Blatt mit den Spalten Datum, Beschreibung, Karte, Währung, Betrag, Status. Käufe stehen mit Plus, Zahlungen mit
Minus – aus Sicht der Bank; fürs Kartenkonto dreht der Leser das Vorzeichen (die Schuld ist ein negativer Saldo).
Anders als der Auszug als PDF nennt die Datei keinen Saldo, keinen Ort und keine Angaben zur Fremdwährung, dafür
auch Buchungen, die noch auf keinem Auszug stehen. Was noch nicht verarbeitet ist (eine Reservation), fällt weg.

Statt einer Nummer der Bank dient ein Merkmal aus dem Inhalt der Zeile; stehen zwei gleiche Zeilen am selben Tag,
zählt die Reihenfolge. Ein späterer Export mit denselben Zeilen bucht darum nur die neuen.
"""
import hashlib
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .. import money
from . import ParseError, Row, Statement, clean

MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"          # Anfang jeder Datei im alten Excel-Format
# Spaltenname (klein) -> Bedeutung; die Bank bietet ihre Seiten in vier Sprachen an
_COLUMNS = {"date": ("datum", "date", "data"), "text": ("beschreibung", "description", "descrizione"),
            "card": ("karte", "carte", "card", "carta"), "currency": ("währung", "devise", "currency", "valuta"),
            "amount": ("betrag", "montant", "amount", "importo"), "status": ("status", "statut", "stato")}
_BY_NAME = {name: kind for kind, names in _COLUMNS.items() for name in names}
_DONE = ("verarbeit", "process", "trait", "elabor", "comptabilis", "contabilizz", "gebucht", "booked")
MAX_SHEET_ROWS = 100_000


def looks_like(data):
    return data[:8] == MAGIC


def _day(cell, datemode):
    import xlrd
    if cell.ctype == xlrd.XL_CELL_DATE:
        return xlrd.xldate_as_datetime(cell.value, datemode).date().isoformat()
    text = str(cell.value).strip()
    for pattern in ("%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            pass
    return None


def parse(data):
    import xlrd
    try:
        book = xlrd.open_workbook(file_contents=data)
        sheet = book.sheet_by_index(0)
    except Exception:          # xlrd wirft je nach Schaden der Datei Verschiedenes
        raise ParseError("imp.err_xls_broken")
    if sheet.nrows > MAX_SHEET_ROWS:
        raise ParseError("imp.err_too_many", n=MAX_SHEET_ROWS)
    header = columns = None
    for index in range(min(sheet.nrows, 10)):
        found = {}
        for position in range(sheet.ncols):
            kind = _BY_NAME.get(str(sheet.cell_value(index, position)).strip().lower())
            if kind and kind not in found:
                found[kind] = position
        if {"date", "text", "amount"} <= set(found):
            header, columns = index, found
            break
    if header is None:
        raise ParseError("imp.err_xls_unknown")

    def cell(row, kind):
        return sheet.cell(row, columns[kind]) if kind in columns else None

    statements, seen, pending = {}, {}, 0
    for index in range(header + 1, sheet.nrows):
        day = _day(cell(index, "date"), book.datemode)
        if not day:
            continue                                    # Leer- und Summenzeilen
        status = clean(cell(index, "status").value) if "status" in columns else ""
        if status and not any(word in status.lower() for word in _DONE):
            pending += 1                                # reserviert, noch nicht verarbeitet: Der Betrag kann sich ändern
            continue
        currency = (clean(cell(index, "currency").value).upper() if "currency" in columns else "") or "CHF"
        raw = cell(index, "amount").value
        try:
            amount = Decimal(repr(raw) if isinstance(raw, float) else str(raw).replace("'", "").replace("’", "").strip())
        except InvalidOperation:
            raise ParseError("imp.err_csv_row", n=index + 1)
        if currency not in money.CURRENCIES:
            raise ParseError("imp.err_csv_row", n=index + 1)
        amount = -amount.quantize(Decimal(1).scaleb(-money.exponent(currency)), rounding=ROUND_HALF_UP)
        text = clean(cell(index, "text").value, 200)
        card = clean(cell(index, "card").value) if "card" in columns else ""
        mark = hashlib.sha256("|".join([day, text, card, currency, str(amount)]).encode("utf-8")).hexdigest()[:20]
        seen[mark] = seen.get(mark, 0) + 1
        if currency not in statements:
            statements[currency] = Statement(format="xls_corner", currency=currency, notes=["imp.note_xls_corner"])
        statements[currency].rows.append(Row(booked_on=day, amount=amount, counterparty=text, text=card,
                                             bank_ref="cx{}-{}".format(mark, seen[mark])))
    if not statements:
        raise ParseError("imp.err_xls_unknown" if not pending else "imp.err_xls_pending")
    result = [statements[currency] for currency in sorted(statements, key=lambda c: (c != "CHF", c))]
    for st in result:
        st.rows.sort(key=lambda r: r.booked_on)          # die Datei ist absteigend sortiert, das Konto liest aufsteigend
        if pending:
            st.notes.append("imp.note_xls_pending")
    return result
