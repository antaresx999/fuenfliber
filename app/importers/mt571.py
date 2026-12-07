"""SWIFT MT571 (Depotauszug): der Bestand eines Depots an einem Stichtag – Titel, Stückzahl, Kurs, Wert.

Das Format stammt aus der alten Norm ISO 7775; Schweizer Banken bieten es im E-Banking weiterhin als Datei an.
Ein Auszug nennt keine Käufe und Verkäufe, nur was am Stichtag im Depot liegt. Gelesen wird nachsichtig:

    :83C: / :83D: / :25:   Depotnummer
    :67A: / :30:           Stichtag (JJMMTT, bei einem Zeitraum sein letzter Tag)
    :35H:                  Stückzahl oder Nennwert mit Art davor: SHS100,  UNT12,5  FMT10000,   (N davor = minus)
    :35B:                  Titel: «ISIN CH0012345678», dahinter oder darunter der Name; ohne ISIN auch «/CH/1234567» (Valor)
    :33B:                  Kurs: CHF88,1   – bei Obligationen in Prozent: PCT98,5
    :32H:                  Kurswert der Position: CHF8810,
    :34E: / :34H:          Gesamtwert des Depots, falls genannt

Eine Position beginnt mit :35H: oder :35B:. Mehrere Seiten desselben Auszugs (Feld :28:) werden zusammengelegt.
Mit der Datenbank hat der Leser nichts zu tun – der Abgleich mit dem Depot steht in ``app/depot_import.py``.
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional

from . import ParseError, clean, decode

_FIELD = re.compile(r"^:(\d{2}[A-Z]?):(.*)$")
_QUANTITY = re.compile(r"^(N)?([A-Z]{3,4})?/?(\d[\d.]*,?\d*)$")
_MONEY = re.compile(r"^(N)?([A-Z]{3})(\d[\d.]*,?\d*)$")
_ISIN = re.compile(r"\b([A-Z]{2}[A-Z0-9]{9}\d)\b")
_VALOR = re.compile(r"/CH/(\d{3,12})\b|\bVALOR\s*:?\s*(\d{3,12})\b", re.I)
MAX_POSITIONS = 2000


@dataclass
class Position:
    isin: str = ""                      # ISIN, sonst «CH-Valor 1234567», sonst leer
    name: str = ""
    quantity: Optional[float] = None    # Stück oder Nennwert
    unit: str = ""                      # Art laut Auszug: SHS, UNT, FMT, BON …
    price: Optional[float] = None       # Kurs je Stück (bei Prozentkursen: Prozent ÷ 100, also je Einheit Nennwert)
    price_currency: str = ""
    percent: bool = False               # der Auszug nennt den Kurs in Prozent
    value: Optional[float] = None       # Kurswert der Position
    value_currency: str = ""


@dataclass
class DepotStatement:
    account: str = ""                   # Depotnummer, wie sie in der Datei steht
    day: Optional[str] = None           # Stichtag JJJJ-MM-TT
    positions: List[Position] = field(default_factory=list)
    total: Optional[float] = None
    total_currency: str = ""
    notes: List[str] = field(default_factory=list)      # Hinweise als Schlüssel der Sprachdateien


def looks_like(data):
    """Depotauszug? Er trägt Positionen (:35B:) und keine Kontobewegungen (:61:)."""
    head = data[:20000]
    return bool(re.search(rb"(^|\n)\s*:35B:", head) and re.search(rb"(^|\n)\s*:(35H|83[A-D]|67A):", head)
                and not re.search(rb"(^|\n):61:", head))


def _number(text):
    text = text.strip()
    if "," in text:                     # Dezimalkomma nach SWIFT; Punkte wären Tausender
        text = text.replace(".", "").replace(",", ".")
    return float(text.rstrip(".") or 0)


def _date(text):
    """JJMMTT oder JJJJMMTT -> JJJJ-MM-TT; None, wenn es kein Datum ist."""
    digits = re.sub(r"\D", "", text)
    if len(digits) == 6:
        digits = "20" + digits
    if len(digits) != 8 or not ("01" <= digits[4:6] <= "12" and "01" <= digits[6:8] <= "31"):
        return None
    return "{}-{}-{}".format(digits[:4], digits[4:6], digits[6:8])


def _messages(text):
    """Zerlegt den Text in Meldungen und diese in Felder: [[[Kennung, Inhalt]]]"""
    messages, current = [], None
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if line.startswith("{"):                       # SWIFT-Umschlag {1:…}{2:…}{4:
            line = line.rsplit("{4:", 1)[1] if "{4:" in line else ""
        if line.strip() in ("-", "-}"):
            continue
        match = _FIELD.match(line)
        if match:
            if match.group(1) == "20" or current is None:
                current = []
                messages.append(current)
            current.append([match.group(1), match.group(2)])
        elif current and line.strip():
            current[-1][1] += "\n" + line              # Fortsetzung des Feldes davor
    return messages


def _identify(content, position):
    """Feld :35B: -> ISIN (oder Valor) und Name."""
    lines = [line.strip() for line in content.split("\n") if line.strip()]
    isin = _ISIN.search(" ".join(lines[:2]).upper().replace("ISIN", " "))
    valor = _VALOR.search(content)
    rest = []
    for index, line in enumerate(lines):
        if index == 0:
            line = re.sub(r"^\s*ISIN\s*", "", line, flags=re.I)
            if isin:
                line = line.replace(isin.group(1), "")
            line = _VALOR.sub("", line)
        line = line.strip(" /")
        if line:
            rest.append(line)
    position.isin = isin.group(1) if isin else "CH-Valor {}".format(valor.group(1) or valor.group(2)) if valor else ""
    position.name = clean(" ".join(rest), 120)


def _finish(position, statement):
    """Kurs je Einheit ableiten, wo der Auszug ihn in Prozent oder gar nicht nennt."""
    if position.percent and position.price is not None:
        position.price = position.price / 100
        position.price_currency = position.value_currency
    if position.price is None and position.value is not None and position.quantity:
        position.price, position.price_currency = abs(position.value / position.quantity), position.value_currency
    if position.quantity is None:
        statement.notes.append("dep.stmt_note_quantity")
    elif position.price is None or not position.price_currency:
        statement.notes.append("dep.stmt_note_price")
    return position


def parse(data):
    """Liest die Datei. Gibt die Depotauszüge zurück (je Depotnummer und Stichtag einen) oder wirft ParseError."""
    text = decode(data) if isinstance(data, bytes) else data
    merged = {}
    for fields in _messages(text):
        statement, position = DepotStatement(), None

        def close():
            if position is not None and (position.isin or position.name or position.quantity is not None):
                statement.positions.append(_finish(position, statement))

        for tag, content in fields:
            first = content.split("\n")[0].strip()
            if tag in ("83C", "83D", "83A", "25") and position is None and not statement.account:
                statement.account = re.sub(r"\s", "", first.lstrip("/"))[:40]
            elif tag in ("67A", "30") and position is None:
                day = _date(first.split("/")[-1])
                statement.day = day or statement.day
            elif tag in ("35H", "35B"):
                taken = position is not None and ((tag == "35H" and position.quantity is not None)
                                                  or (tag == "35B" and (position.isin or position.name)))
                if position is None or taken:
                    close()
                    position = Position()
                if tag == "35B":
                    _identify(content, position)
                else:
                    match = _QUANTITY.match(first.replace(" ", ""))
                    if match:
                        position.quantity = _number(match.group(3)) * (-1 if match.group(1) else 1)
                        position.unit = match.group(2) or ""
            elif tag in ("33B", "33A") and position is not None:
                match = _MONEY.match(first.replace(" ", ""))
                if match:
                    position.percent = match.group(2) == "PCT"
                    position.price = _number(match.group(3))
                    position.price_currency = "" if position.percent else match.group(2)
            elif tag == "32H" and position is not None:
                match = _MONEY.match(first.replace(" ", ""))
                if match:
                    position.value = _number(match.group(3)) * (-1 if match.group(1) else 1)
                    position.value_currency = match.group(2)
            elif tag in ("34E", "34H", "34F"):
                match = _MONEY.match(first.replace(" ", ""))
                if match:
                    close()
                    position = None
                    statement.total = _number(match.group(3)) * (-1 if match.group(1) else 1)
                    statement.total_currency = match.group(2)
        close()
        if not statement.positions and not statement.account:
            continue
        known = merged.setdefault((statement.account, statement.day), statement)
        if known is not statement:                     # weitere Seite desselben Auszugs
            known.positions += statement.positions
            known.notes += statement.notes
            known.total = statement.total if statement.total is not None else known.total
            known.total_currency = statement.total_currency or known.total_currency
    statements = [s for s in merged.values() if s.positions]
    if not statements:
        raise ParseError("dep.stmt_err_empty")
    for statement in statements:
        if len(statement.positions) > MAX_POSITIONS:
            raise ParseError("imp.err_too_many", n=MAX_POSITIONS)
        statement.notes = sorted(set(statement.notes))
    return statements
