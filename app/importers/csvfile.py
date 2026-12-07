"""CSV-Dateien von Banken. Es gibt keine Norm: Der Leser sucht die Kopfzeile und erkennt die Spalten an ihren Namen."""
import csv
import io
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from . import ParseError, Row, Statement, clean

# Spaltenname (klein, ohne Sonderzeichen) -> Bedeutung. Deutsch, Englisch, Französisch, Italienisch.
_COLUMNS = {
    "booked": ("buchungsdatum", "buchungstag", "datum", "date", "bookingdate", "datecomptable", "datadiregistrazione",
               "data", "abschlussdatum", "transaktionsdatum", "datedetransaction", "bookedat"),
    "value": ("valuta", "valutadatum", "wertstellung", "valuedate", "datevaleur", "datedevaleur", "datavaluta",
              "valutadate"),
    "amount": ("betrag", "amount", "montant", "importo", "umsatz", "betragchf", "betrageur", "creditdebitamount"),
    "iban": ("iban", "konto", "kontonummer", "account"),
    "balance": ("saldo", "balance", "solde", "kontostand"),
    "debit": ("belastung", "lastschrift", "soll", "debit", "ausgang", "addebito", "belastungchf"),
    "credit": ("gutschrift", "haben", "credit", "eingang", "accredito", "gutschriftchf"),
    "text": ("buchungstext", "text", "beschreibung", "verwendungszweck", "description", "details", "libelle",
             "descrizione", "avisierungstext", "mitteilung", "zahlungszweck", "bezeichnung", "transaktion"),
    "party": ("empfanger", "auftraggeber", "name", "beguenstigter", "begunstigter", "zahlungsempfanger",
              "beguenstigterzahlungspflichtiger", "begunstigterzahlungspflichtiger", "auftraggeberempfanger",
              "counterparty", "payee", "beneficiaire", "beneficiario", "gegenpartei", "handler"),
    "currency": ("wahrung", "waehrung", "currency", "devise", "valutacode", "whg"),
    "ref": ("referenz", "referenznummer", "reference", "transaktionsnr", "transaktionsnummer", "id"),
}
_BY_NAME = {name: kind for kind, names in _COLUMNS.items() for name in names}
_DATES = ("%d.%m.%Y", "%Y-%m-%d", "%d.%m.%y", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d/%m/%y", "%Y%m%d")


def _key(name):
    name = name.strip().lower()
    for src, dst in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("é", "e"), ("è", "e"), ("à", "a")):
        name = name.replace(src, dst)
    return re.sub(r"[^a-z]", "", name)


def _day(text):
    text = text.strip().split(" ")[0].split("T")[0]
    for pattern in _DATES:
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            pass
    return None


def _number(text):
    """«1'234.50», «-1.234,50», «1,234.50 CHF» -> Decimal; leer -> None; Unsinn -> InvalidOperation"""
    s = re.sub("[\\s'’\u00a0\u202f]|[A-Za-z]{3}$", "", text.strip())
    s = re.sub(r"^[A-Za-z]{3}", "", s)
    if not s:
        return None
    negative = s.startswith("-") or s.endswith("-") or (s.startswith("(") and s.endswith(")"))
    s = s.strip("+-()")
    if "," in s and "." in s:
        cut = max(s.rfind(","), s.rfind("."))
        s = re.sub("[.,]", "", s[:cut]) + "." + s[cut + 1:]
    elif "," in s:
        s = s.replace(",", "") if re.fullmatch(r"[1-9]\d{0,2}(,\d{3})+", s) else s.replace(",", ".")
    if not re.fullmatch(r"\d+(\.\d*)?|\.\d+", s):
        raise InvalidOperation(text)
    return -Decimal(s) if negative else Decimal(s)


def _dialect(text):
    sample = "\n".join(text.splitlines()[:40])
    counts = {d: sample.count(d) for d in (";", ",", "\t", "|")}
    return max(counts, key=counts.get)


def parse(text):
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=_dialect(text)) if any(c.strip() for c in r)]
    # Kopfzeile: die erste Zeile, in der Datum und Betrag (oder Belastung/Gutschrift) als Spalten erkannt sind.
    # Banken stellen oft ein paar Zeilen mit Kontoangaben davor.
    header = columns = None
    for index, row in enumerate(rows[:40]):
        found = {}
        for position, cell in enumerate(row):
            kind = _BY_NAME.get(_key(cell))
            if kind and kind not in found:
                found[kind] = position
        if "booked" in found and ("amount" in found or "debit" in found or "credit" in found):
            header, columns = index, found
            break
    if header is None:
        raise ParseError("imp.err_csv")
    st = Statement(format="csv")
    iban = re.search(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?)\b", "\n".join(";".join(r) for r in rows[:header]))
    if iban:
        st.iban = iban.group(1).replace(" ", "")

    def cell(row, kind):
        position = columns.get(kind)
        return row[position].strip() if position is not None and position < len(row) else ""

    balances = []       # (Datum, Betrag, Saldo danach) je Zeile, wenn die Datei eine Saldo-Spalte führt
    for number, row in enumerate(rows[header + 1:], start=header + 2):
        booked = _day(cell(row, "booked"))
        if not booked:
            continue                                    # Zwischen- und Summenzeilen ohne Datum
        try:
            amount = _number(cell(row, "amount"))
            if amount is None:
                debit, credit = _number(cell(row, "debit")), _number(cell(row, "credit"))
                if debit is None and credit is None:
                    continue
                amount = (credit or Decimal(0)) - abs(debit or Decimal(0))
        except InvalidOperation:
            raise ParseError("imp.err_csv_row", n=number)
        st.currency = st.currency or cell(row, "currency").upper()[:3]
        if not st.iban and re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9 ]{10,32}", cell(row, "iban").upper()):
            st.iban = cell(row, "iban").upper().replace(" ", "")          # Kontonummer als Spalte (Raiffeisen)
        try:
            balance = _number(cell(row, "balance"))
        except InvalidOperation:
            balance = None
        if balance is not None:
            balances.append((booked, amount, balance))
        st.rows.append(Row(booked_on=booked, value_on=_day(cell(row, "value")), amount=amount,
                           counterparty=clean(cell(row, "party"), 200), text=clean(cell(row, "text")),
                           bank_ref=cell(row, "ref")[:35]))
    if not st.rows:
        raise ParseError("imp.err_csv")
    # Mit einer Saldo-Spalte lassen sich Anfang und Ende bestimmen – wenn die Zeilen der Reihe nach aufgehen
    # (aufsteigend oder absteigend nach Datum).
    if len(balances) == len(st.rows):
        if all(balances[i][2] == balances[i - 1][2] + balances[i][1] for i in range(1, len(balances))):
            first, last = balances[0], balances[-1]
        elif all(balances[i][2] == balances[i + 1][2] + balances[i][1] for i in range(len(balances) - 1)):
            first, last = balances[-1], balances[0]
        else:
            first = last = None
        if first:
            st.opening, st.opening_date = first[2] - first[1], first[0]
            st.closing, st.closing_date = last[2], last[0]
    return [st]
