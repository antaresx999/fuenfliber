"""SWIFT MT940 (Kontoauszug) und MT942 (Umsätze des Tages, ohne Saldo).

Gelesen wird die Norm samt zweier verbreiteter Eigenheiten: das gegliederte Feld :86: deutscher Banken
(?20 … ?29 Verwendungszweck, ?32/?33 Name) und das Feld :NS: der Raiffeisen (nummerierte Zeilen, 17 = Buchungstext).
"""
import re
from decimal import Decimal

from . import ParseError, Row, Statement, clean

_FIELD = re.compile(r"^:(\d{2}[A-Z]?|NS):(.*)$")
_LINE61 = re.compile(r"^(\d{6})(\d{4})?(RC|RD|C|D)([A-Z])?(\d+,\d*)([NFS][A-Z0-9]{3})?(.*)$")
_BALANCE = re.compile(r"^([CD])(\d{6})([A-Z]{3})(\d+,\d*)$")
_IBAN = re.compile(r"^([A-Z]{2}\d{2}[A-Z0-9]{10,30}?)(?:[A-Z]{3})?$")
_SEPA = re.compile(r"(EREF|KREF|MREF|CRED|DEBT|COAM|OAMT|SVWZ|ABWA|ABWE)\+")
# Buchungstexte der Raiffeisen: Was nach diesen Wörtern steht, ist die Gegenpartei
_PREFIXES = ("Einkauf TWINT", "Zahlung TWINT", "Gutschrift TWINT", "Einkauf", "Zahlung", "Gutschrift", "Dauerauftrag",
             "Lastschrift", "Vergütung")


def looks_like(data):
    head = data[:20000]
    return bool(re.search(rb"(^|\n)\s*:20:", head) and re.search(rb"(^|\n):(25|61|60F|34F):", head))


def _amount(text):
    return Decimal(text.replace(",", ".") + ("0" if text.endswith(",") else ""))


def _date(yymmdd):
    return "20{}-{}-{}".format(yymmdd[:2], yymmdd[2:4], yymmdd[4:6])


def _entry_date(value_yymmdd, mmdd):
    """Buchungsdatum MMTT bekommt das Jahr der Valuta – um den Jahreswechsel das davor oder danach."""
    year, value_month, month = 2000 + int(value_yymmdd[:2]), int(value_yymmdd[2:4]), int(mmdd[:2])
    if month - value_month > 6:
        year -= 1
    elif value_month - month > 6:
        year += 1
    return "{}-{}-{}".format(year, mmdd[:2], mmdd[2:])


def _fields(text):
    """Zerlegt den Text in Auszüge und diese in Felder: [[(Kennung, Inhalt, Zeilennummer)]]"""
    statements, current = [], None
    for number, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"), start=1):
        if line.startswith("{"):                       # SWIFT-Umschlag {1:…}{2:…}{4:
            line = line.rsplit("{4:", 1)[1] if "{4:" in line else ""
        if line.strip() in ("-", "-}"):                # Ende eines Auszugs
            continue
        match = _FIELD.match(line)
        if match:
            if match.group(1) == "20":
                current = []
                statements.append(current)
            if current is None:
                raise ParseError("imp.err_mt", n=number)
            current.append([match.group(1), match.group(2), number])
        elif current and line.strip():
            current[-1][1] += "\n" + line            # Fortsetzung des Feldes davor
    return statements


def _field86(content):
    """Feld :86: -> (Gegenpartei, Text)"""
    flat = content.replace("\n", "")
    if re.match(r"^\d{3}\?", flat):                     # gegliedert: 166?00Buchungstext?20Zweck…?32Name
        sub = {}
        for code, value in re.findall(r"\?(\d{2})([^?]*)", flat):
            sub[code] = sub.get(code, "") + value
        purpose = "".join(sub.get(str(n), "") for n in list(range(20, 30)) + list(range(60, 64)))
        tags = list(_SEPA.finditer(purpose))
        if tags:                                         # SEPA: der Zweck steht hinter SVWZ+
            parts = {m.group(1): purpose[m.end():(tags[i + 1].start() if i + 1 < len(tags) else len(purpose))]
                     for i, m in enumerate(tags)}
            purpose = parts.get("SVWZ", purpose[:tags[0].start()])
        return clean(sub.get("32", "") + sub.get("33", ""), 200), _join([sub.get("00", ""), purpose])
    return "", clean(content.replace("\n", " "))


def _field_ns(content):
    """Feld :NS: der Raiffeisen -> (Gegenpartei, Text). Zeile 17 ist der Buchungstext, 01 bis 16 sind Einzelheiten."""
    lines = {}
    for line in content.split("\n"):
        if re.match(r"^\d{2}", line):
            lines[line[:2]] = clean(line[2:])
    booking = lines.pop("17", "")
    details = [v for k, v in sorted(lines.items()) if v and k < "17"]
    party = ""
    for prefix in _PREFIXES:
        if booking.startswith(prefix + " "):
            party = booking[len(prefix) + 1:].split(";")[0].strip()
            break
    return clean(party, 200), _join([booking] + details)


def _join(parts):
    return clean(" · ".join(clean(p) for p in parts if clean(p)))


def parse(text):
    result = []
    for fields in _fields(text):
        st = Statement(format="mt940")
        tags = {f[0] for f in fields}
        if not tags & {"60F", "60M", "62F", "62M"} and tags & {"34F", "13D", "90C", "90D"}:
            st.format = "mt942"
        sums = {}
        previous = ""
        for tag, content, number in fields:
            before, previous = previous, tag
            first = content.split("\n")[0].strip()
            if tag == "25":
                account = first.replace(" ", "")
                match = _IBAN.match(account)
                st.iban = match.group(1) if match else account
            elif tag in ("60F", "60M", "62F", "62M"):
                match = _BALANCE.match(first)
                if not match:
                    raise ParseError("imp.err_mt", n=number)
                amount = _amount(match.group(4)) * (-1 if match.group(1) == "D" else 1)
                st.currency = st.currency or match.group(3)
                if tag.startswith("60") and st.opening is None:
                    st.opening, st.opening_date = amount, _date(match.group(2))
                elif tag.startswith("62"):
                    st.closing, st.closing_date = amount, _date(match.group(2))
            elif tag == "34F" and not st.currency:
                st.currency = first[:3]
            elif tag in ("90C", "90D"):
                match = re.match(r"^(\d+)([A-Z]{3})(\d+,\d*)$", first)
                if match:
                    sums[tag] = (int(match.group(1)), _amount(match.group(3)))
                    st.currency = st.currency or match.group(2)
            elif tag == "61":
                match = _LINE61.match(first)
                if not match:
                    raise ParseError("imp.err_mt", n=number)
                value, entry, mark, _, amount, _, rest = match.groups()
                amount = _amount(amount) * (1 if mark in ("C", "RD") else -1)      # RD: Storno einer Belastung
                reference = rest.split("//")[0].strip()
                extra = content.split("\n", 1)[1] if "\n" in content else ""
                st.rows.append(Row(booked_on=_entry_date(value, entry) if entry else _date(value), value_on=_date(value),
                                   amount=amount, text=clean(extra),
                                   bank_ref="" if reference in ("", "NONREF") else reference[:35]))
            elif tag in ("86", "NS") and st.rows and before in ("61", "86", "NS"):
                party, text = _field_ns(content) if tag == "NS" else _field86(content)
                row = st.rows[-1]
                row.counterparty = row.counterparty or party
                row.text = _join([text, row.text])
        # MT942 nennt Anzahl und Summe der Belastungen und Gutschriften: stimmen sie nicht, fehlt etwas
        for tag, sign in (("90D", -1), ("90C", 1)):
            if tag in sums:
                mine = [r.amount for r in st.rows if (r.amount < 0) == (sign < 0) and r.amount != 0]
                if (len(mine), abs(sum(mine))) != sums[tag] and "imp.note_sums" not in st.notes:
                    st.notes.append("imp.note_sums")
        result.append(st)
    return result
