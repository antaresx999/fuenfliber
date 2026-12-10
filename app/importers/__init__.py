"""Bankdateien lesen: camt (ISO 20022), SWIFT MT940/MT942, CSV, Auszüge als PDF und der Excel-Export von Cornèrcard.

Jeder Leser macht aus dem Inhalt einer Datei eine Liste von Auszügen (``Statement``) mit ihren Zeilen (``Row``).
Mit der Datenbank haben die Leser nichts zu tun – das Einlesen selbst steht in ``app/importing.py``.
"""
from dataclasses import dataclass, field
from decimal import Decimal
from typing import List, Optional

FORMATS = {"camt053": "camt.053", "camt052": "camt.052", "camt054": "camt.054", "mt940": "MT940", "mt942": "MT942",
           "csv": "CSV", "csv_yuh": "CSV · Yuh", "pdf_swisscard": "PDF · Swisscard", "pdf_corner": "PDF · Cornèrcard", "xls_corner": "Excel · Cornèrcard", "pdf_yuh": "PDF · Yuh"}
MAX_ROWS = 200_000


class ParseError(ValueError):
    """Die Datei lässt sich nicht lesen; ``key`` ist ein Schlüssel der Sprachdateien."""

    def __init__(self, key, **kw):
        super().__init__(key)
        self.key, self.kw = key, kw


@dataclass
class Row:
    booked_on: str                  # JJJJ-MM-TT
    amount: Decimal                 # Eingang positiv, Ausgang negativ
    value_on: Optional[str] = None
    counterparty: str = ""
    text: str = ""
    bank_ref: str = ""              # Nummer der Bank für diese Buchung, falls die Datei eine nennt
    kind: str = ""                  # Art, wo die Datei sie eindeutig nennt: transfer oder investment


@dataclass
class Statement:
    format: str
    iban: str = ""                  # Kontonummer, wie sie in der Datei steht (ohne Leerzeichen)
    currency: str = ""              # leer, wenn die Datei keine nennt (CSV)
    owner: str = ""                 # Kontoinhaber, wo die Datei ihn nennt (camt)
    part: str = ""                  # Teil des Kontos: leer fürs Zahlungskonto, «savings» fürs Sparguthaben
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    opening: Optional[Decimal] = None
    opening_date: Optional[str] = None
    closing: Optional[Decimal] = None
    closing_date: Optional[str] = None
    rows: List[Row] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)   # Hinweise als Schlüssel der Sprachdateien

    def finish(self):
        """Zeitraum aus den Zeilen ergänzen, wo die Datei keinen nennt."""
        days = sorted(r.booked_on for r in self.rows)
        if days:
            self.date_from = self.date_from or days[0]
            self.date_to = self.date_to or days[-1]
        return self


def decode(data):
    """Bytes -> Text. Banken liefern UTF-8 oder, bei älteren Formaten, Latin-1/Windows-1252."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def clean(text, limit=500):
    """Mehrfache Leerzeichen und Zeilenumbrüche zu einem Leerzeichen."""
    return " ".join(str(text or "").split())[:limit]


def parse(data, filename=""):
    """Erkennt das Format und liest die Datei. Gibt die Auszüge zurück oder wirft ParseError."""
    from . import camt, cornerxls, csvfile, mt571, mt940, pdf, yuhcsv
    head = data[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"PK\x03\x04"):
        raise ParseError("imp.err_zip")
    if not data.strip():
        raise ParseError("imp.err_empty")
    if head.startswith(b"%PDF"):
        statements = pdf.parse(data)
    elif cornerxls.looks_like(data):             # altes Excel-Format (.xls)
        statements = cornerxls.parse(data)
    elif head.startswith(b"<"):
        statements = camt.parse(data)
    elif mt571.looks_like(data):                 # ein Depotauszug gehört zu einem Depot, nicht zu einem Konto
        raise ParseError("imp.err_depot_statement")
    elif mt940.looks_like(data):
        statements = mt940.parse(decode(data))
    elif yuhcsv.looks_like(decode(data[:4096])):
        statements = yuhcsv.parse(decode(data))
    else:
        statements = csvfile.parse(decode(data))
    statements = [s.finish() for s in statements]
    if not statements:
        raise ParseError("imp.err_no_statement")
    if sum(len(s.rows) for s in statements) > MAX_ROWS:
        raise ParseError("imp.err_too_many", n=MAX_ROWS)
    return statements
