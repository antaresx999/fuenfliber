"""Auszüge als PDF. Es gibt keine Norm: Jeder Herausgeber hat seinen eigenen Aufbau und darum seinen eigenen Leser.

Gelesen werden Kreditkarten-Rechnungen von Swisscard und Cornèrcard (BonusCard) und Kontoauszüge von Yuh.
Der Text kommt aus dem PDF selbst; eingescannte Auszüge brauchen eine Texterkennung, bevor sie hierher kommen.
Wo der Auszug Kontrollsummen nennt, prüft der Leser sie und meldet eine Abweichung als Hinweis.
"""
import io
import logging
import re
from decimal import Decimal

from . import ParseError, Row, Statement, clean

AMT = r"-?\d{1,3}(?:['’ ]\d{3})*\.\d{2}"
MAX_PAGES = 300
_MONTHS = {"januar": 1, "februar": 2, "märz": 3, "maerz": 3, "april": 4, "mai": 5, "juni": 6, "juli": 7, "august": 8,
           "september": 9, "oktober": 10, "november": 11, "dezember": 12}

logging.getLogger("pypdf").setLevel(logging.ERROR)      # pypdf meldet jede fehlende Schrift-Angabe als Warnung


def _dec(text):
    return Decimal(re.sub("['’ ]", "", text))


def _day(text):
    """TT.MM.JJJJ oder TT.MM.JJ -> JJJJ-MM-TT"""
    day, month, year = text.split(".")
    return "{}-{}-{}".format(year if len(year) == 4 else "20" + year, month, day)


def pages(data):
    """Der Text jeder Seite, mit den Abständen der Spalten (so stehen Beträge dort, wo sie auf dem Blatt stehen)."""
    from pypdf import PdfReader
    from pypdf.errors import DependencyError, PyPdfError
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ParseError("imp.err_pdf_locked")
        if len(reader.pages) > MAX_PAGES:
            raise ParseError("imp.err_pdf_unknown")
        return [page.extract_text(extraction_mode="layout") or "" for page in reader.pages]
    except ParseError:
        raise
    except DependencyError:
        # Banken sperren ihre Auszüge oft gegen Ändern – verschlüsselt mit AES, zu öffnen ohne Passwort. Dafür braucht
        # pypdf das Paket «cryptography» (steht in requirements.txt). Fehlt es, soll das hier stehen und kein Rätsel.
        raise ParseError("imp.err_pdf_crypto")
    except (PyPdfError, ValueError, KeyError, TypeError, IndexError, RecursionError, OSError):
        raise ParseError("imp.err_pdf_broken")


def parse(data):
    return parse_text(pages(data))


def parse_text(texts):
    """Erkennt den Herausgeber am Text und ruft dessen Leser."""
    full = "\n".join(texts)
    if not full.strip():
        raise ParseError("imp.err_pdf_no_text")
    if "Swisscard" in full and "Rechnungsperiode" in full:
        statements = swisscard(texts)
    elif re.search(r"Corn[èe]r\s*Bank|BonusCard|Corn[èe]rcard", full) and "Rechnungseinheit" in full:
        statements = corner(texts)
    elif "Yuh" in full and re.search(r"Kontoauszug in [A-Z]{3}", full):
        statements = yuh(texts)
    else:
        raise ParseError("imp.err_pdf_unknown")
    return statements


def _total_note(st, mine, theirs):
    if theirs is not None and mine != theirs and "imp.note_pdf_total" not in st.notes:
        st.notes.append("imp.note_pdf_total")


# --------------------------------------------------------------------------- #
# Swisscard (Kreditkarten-Rechnung)
# --------------------------------------------------------------------------- #

_SC_ROW = re.compile(r"^\s*(\d{2}\.\d{2}\.\d{4})\s{2,}(.+?)\s{2,}(" + AMT + r")(-| ?CR)?\s*$")
_SC_SKIP = re.compile(r"^\s*(Total |Zwischentotal|Übertrag|Bitte wenden|Seite \d|\d{4} [\dX ]{6,})")


def swisscard(texts):
    full = "\n".join(texts)
    st = Statement(format="pdf_swisscard", currency="CHF")
    match = re.search(r"Kontonummer\s+([\d ]{6,24}\d)", full)
    st.iban = match.group(1).replace(" ", "") if match else ""
    match = re.search(r"Rechnungsperiode\s+(\d{2}\.\d{2}\.\d{2,4})\s*[–-]\s*(\d{2}\.\d{2}\.\d{2,4})", full)
    if match:
        st.date_from, st.date_to = _day(match.group(1)), _day(match.group(2))
    match = re.search(r"Rechnungsdatum\s+(\d{2}\.\d{2}\.\d{4})", full)
    st.opening_date, st.closing_date = st.date_from, (_day(match.group(1)) if match else st.date_to)
    total_new = None
    for line in full.split("\n"):          # die Zeile mit den fünf Beträgen: alter Saldo, Zahlungen, neue Transaktionen, neuer Saldo …
        amounts = re.findall(r"CHF\s+(" + AMT + ")", line)
        if len(amounts) >= 4:
            st.opening, total_new, st.closing = -_dec(amounts[0]), _dec(amounts[2]), -_dec(amounts[3])
            break
    section, last, summed = None, None, Decimal(0)
    for line in full.split("\n"):
        stripped = line.strip()
        if stripped in ("Ihre Zahlungen", "Neue Transaktionen"):
            section, last = ("pay" if stripped == "Ihre Zahlungen" else "new"), None
            continue
        if stripped.startswith("Total neue Transaktionen"):
            section = None
        if not section:
            continue
        match = _SC_ROW.match(line)
        if match:
            day, text, amount, credit = match.groups()
            amount = _dec(amount)
            if section == "new":
                summed += -amount if credit else amount
                amount = amount if credit else -amount      # ein Kauf mindert das Konto, eine Gutschrift (CR) hebt es
            text = clean(text)
            last = Row(booked_on=_day(day), amount=amount, text=text,
                       counterparty=clean(text.rsplit(", ", 1)[0], 200) if section == "new" else "")
            st.rows.append(last)
        elif not stripped or _SC_SKIP.match(line):
            last = None
        elif last is not None:              # Zeile unter einer Buchung: Kurs und Zuschlag bei Fremdwährungen
            last.text = clean(last.text + " · " + stripped)
    _total_note(st, summed, total_new)
    return [st]


# --------------------------------------------------------------------------- #
# Cornèrcard / BonusCard (Kreditkarten-Monatsauszug)
# --------------------------------------------------------------------------- #

_CO_ROW = re.compile(r"^\s*(\d{2})\.(\d{2})\.?\s+(?:\d{2}\.\d{2}\.?\s+)?(.+?)\s{2,}(" + AMT + r")\s*$")
# Ältere Auszüge führen eine dritte Spalte «Bonuspunkte»: Hinter dem Betrag steht dann oft noch eine Zahl
_CO_ROW3 = re.compile(r"^\s*(\d{2})\.(\d{2})\.?\s+(?:\d{2}\.\d{2}\.?\s+)?(.+?)\s{2,}(" + AMT + r")(?:\s{2,}(" + AMT + r"))?\s*$")
_CO_SEARCH = 18        # bis zu so vielen Zeilen ohne klare Spalte probiert der Leser alle Verteilungen durch
# Manche Buchungen stehen auf zwei Zeilen: oben Datum und Text, darunter weiterer Text und erst dort der Betrag
# (eine QR-Rechnung, mit der Karte bezahlt; ein Zuschlag im Ausland). Die obere Zeile beginnt wie jede Buchung am Rand; eine
# eingerückte Zeile «12.10 Euro» ist dagegen der Betrag eines Kaufs in fremder Währung.
_CO_HEAD = re.compile(r"^\s{0,6}(\d{2})\.(\d{2})\.?\s+(\S.*?)\s*$")
_CO_TAIL = re.compile(r"^\s+(\S.*?)\s{2,}(" + AMT + r")\s*$")
_CO_TAIL3 = re.compile(r"^\s+(\S.*?)\s{2,}(" + AMT + r")(?:\s{2,}(" + AMT + r"))?\s*$")
_CO_DEBIT = re.compile(r"^fixer teilbetrag", re.I)       # eine Rate ist immer eine Belastung
# Stehen am Zeilenende zwei Zahlen, ist die zweite meist die Punktzahl. Sie ist aber der Betrag, wenn sie grösser
# ist als die erste und links von den Punkten endet: Dann gehört die erste zum Text («Gebühr (1,20%)  2.40   202.30»).
# Punkte sind kleiner als ihr Betrag; die Lage allein taugt nicht, denn ein kurzer Text rückt Betrag und Punkte
# gemeinsam nach links. Die Punkte enden frühestens so viele Zeichen nach dem Anfang der Überschrift «Belastungen».
_CO_POINTS_FROM = 24
_CO_SKIP = re.compile(r"^\s*(Total|VISA|MASTERCARD|Buy Now Pay Later|Laufender Monatsauszug|Neuer Saldo|Zu zahlender|"
                      r"Entscheiden Sie|Der Mindestbetrag|selbst bestimmen|Seite \d|Datum\s+Bezeichnung)", re.I)
_CO_CREDIT = re.compile(r"ihre zahlung|gutschrift|erstattung|rückvergütung|storno", re.I)


def corner(texts):
    full = "\n".join(texts)
    st = Statement(format="pdf_corner")
    match = re.search(r"Rechnungseinheit:\s*(\d{6,})\s+([A-Z]{3})", full)
    st.iban, st.currency = (match.group(1), match.group(2)) if match else ("", "CHF")
    # Datum des Auszugs: «Zürich, 9. September 2026» oder in der Fusszeile «| 9.9.2026 |»
    stamp = None
    match = re.search(r"(\d{1,2})\.\s*([A-Za-zäÄ]+)\s+(\d{4})", full)
    if match and match.group(2).lower() in _MONTHS:
        stamp = (int(match.group(3)), _MONTHS[match.group(2).lower()], int(match.group(1)))
    else:
        match = re.search(r"\|\s*(\d{1,2})\.(\d{1,2})\.(\d{4})\s*\|", full)
        if match:
            stamp = (int(match.group(3)), int(match.group(2)), int(match.group(1)))
    if not stamp:
        raise ParseError("imp.err_pdf_unknown")
    st.closing_date = st.date_to = "{:04d}-{:02d}-{:02d}".format(*stamp)

    def figure(label):
        found = re.search(label + r"\s+(" + AMT + ")", full)
        return _dec(found.group(1)) if found else None

    def owed(label):        # «zu unseren Gunsten» ist eine Schuld, «zu Ihren Gunsten» ein Guthaben
        found = re.search(label + r" zu (unseren|Ihren) Gunsten:?\s+(" + AMT + ")", full)
        return None if not found else (-_dec(found.group(2)) if found.group(1) == "unseren" else _dec(found.group(2)))

    st.opening, st.closing = owed("Saldovortrag"), owed("Neuer Saldo")
    total_debit, total_credit = figure("Total Belastungen:"), figure("Total Gutschriften:")

    def full_day(day, month):       # im Auszug steht TT.MM ohne Jahr: ein späterer Monat als der des Auszugs war im Vorjahr
        year = stamp[0] - 1 if int(month) > stamp[1] else stamp[0]
        return "{:04d}-{}-{}".format(year, month, day)

    # rows: [Row, Spalte des Betrags-Endes, feste Seite oder None]. Fest ist die Seite, wo Bonuspunkte stehen:
    # Ein Kauf bringt Punkte, eine Rückerstattung nimmt sie wieder (negative Punkte).
    rows, last, split, points_column, head, points_from = [], None, None, False, None, 0

    def cells(match, first):
        """(Text, Betrag, Spalte seines Endes, Punkte) aus einer Zeile mit einer oder zwei Zahlen am Ende."""
        text, amount, end = match.group(first - 1), match.group(first), match.end(first)
        second = match.group(first + 1) if points_column else None
        if second and abs(_dec(second)) > abs(_dec(amount)) and match.end(first + 1) < points_from:
            return "{} {}".format(text, amount), second, match.end(first + 1), None
        return text, amount, end, _dec(second) if second else None

    def add(day, month, text, amount, end, points):
        inside = re.search(r"\(([^()]{3,})\)\s*$", text.split(" · ")[0])        # «Fixer Teilbetrag 3/6 (Händler)»
        row = Row(booked_on=full_day(day, month), amount=_dec(amount), text=text,
                  counterparty=clean(inside.group(1) if inside else text.split(" · ")[0], 200))
        fixed = (points < 0) if points else False if _CO_DEBIT.match(text) else None
        rows.append([row, end, fixed])
        return row

    for line in full.split("\n"):
        if "Belastungen" in line and "Gutschriften" in line:
            # Belastungen und Gutschriften stehen in zwei Spalten; die Grenze liegt zwischen den beiden Überschriften.
            points_column = "Bonuspunkte" in line
            if points_column:       # die Beträge enden hier vor ihrer Überschrift: Mitte zwischen den Anfängen
                split = (line.index("Belastungen") + line.index("Gutschriften")) / 2
                points_from = line.index("Belastungen") + _CO_POINTS_FROM
            else:
                split = (line.index("Belastungen") + len("Belastungen CHF") + line.index("Gutschriften") + len("Gutschriften CHF")) / 2
            last = head = None
            continue
        if split is None:
            continue
        match = (_CO_ROW3 if points_column else _CO_ROW).match(line)
        if match:
            day, month = match.group(1, 2)
            text, amount, end, points = cells(match, 4)
            text, head = clean(text), None
            if text.lower().startswith("saldovortrag"):
                st.opening_date = st.date_from = full_day(day, month)
                last = None
                continue
            last = add(day, month, text, amount, end, points)
        elif not line.strip() or _CO_SKIP.match(line):
            last = head = None
        else:
            start = _CO_HEAD.match(line)
            if start and 1 <= int(start.group(1)) <= 31 and 1 <= int(start.group(2)) <= 12:
                head, last = [start.group(1), start.group(2), clean(start.group(3))], None      # der Betrag folgt darunter
            elif head is not None:
                tail = (_CO_TAIL3 if points_column else _CO_TAIL).match(line)
                if tail:
                    text, amount, end, points = cells(tail, 2)
                    last = add(head[0], head[1], clean(head[2] + " · " + text), amount, end, points)
                    head = None
                else:
                    head[2] = clean(head[2] + " · " + line.strip())
            elif last is not None:
                last.text = clean(last.text + " · " + line.strip())

    def signed(is_credit):
        return [(r, (r.amount if (fixed if fixed is not None else is_credit(r, end)) else -r.amount)) for r, end, fixed in rows]

    def fits(pairs):
        debit = -sum(a for _, a in pairs if a < 0)
        credit = sum(a for _, a in pairs if a > 0)
        return (total_debit is None or debit == total_debit) and (total_credit is None or credit == total_credit)

    def by_totals(guess):
        """Die Verteilung der unklaren Zeilen, die zu den Summen des Auszugs passt – die nächste an der Spalte."""
        free = [i for i, (_, _, fixed) in enumerate(rows) if fixed is None]
        if total_credit is None or not 0 < len(free) <= _CO_SEARCH:
            return None
        target = total_credit - sum(r.amount for r, _, fixed in rows if fixed)
        best = None
        for mask in range(1 << len(free)):
            if sum(rows[i][0].amount for n, i in enumerate(free) if mask >> n & 1) != target:
                continue
            credits = {i for n, i in enumerate(free) if mask >> n & 1}
            pairs = signed(lambda r, end, credits=credits: any(rows[i][0] is r for i in credits))
            if fits(pairs):
                distance = sum(1 for (_, a), (_, b) in zip(pairs, guess) if (a > 0) != (b > 0))
                if best is None or distance < best[0]:
                    best = (distance, pairs)
        return best[1] if best else None

    # Die Spalte entscheidet (und wo Bonuspunkte stehen, deren Vorzeichen). Passt das nicht zu den Summen des Auszugs
    # – langer Text schiebt den Betrag nach rechts, eine Texterkennung verrutscht die Spalten –, entscheidet das Wort;
    # geht auch das nicht auf, die Verteilung, die zu den Summen passt. Sonst bleibt es bei der Spalte, mit Hinweis.
    pairs = signed(lambda r, end: end > split)
    if not fits(pairs):
        by_word = signed(lambda r, end: bool(_CO_CREDIT.search(r.text)))
        solved = by_word if fits(by_word) else by_totals(pairs)
        if solved:
            pairs = solved
        else:
            st.notes.append("imp.note_pdf_total")
    for row, amount in pairs:
        row.amount = amount
        # Was vor der Abrechnungsperiode gekauft, aber erst jetzt belastet wurde (Raten), zählt zum Auszug
        if st.date_from and row.booked_on < st.date_from:
            row.text = clean("{} (vom {}.{}.)".format(row.text, row.booked_on[8:10], row.booked_on[5:7]))
            row.booked_on = st.closing_date
        st.rows.append(row)
    return [st]


# --------------------------------------------------------------------------- #
# Yuh (Kontoauszug, je Währung ein Abschnitt)
# --------------------------------------------------------------------------- #

_YU_ROW = re.compile(r"^\s*(\d{2}\.\d{2}\.\d{4})\s+(.+?)\s{2,}(?:(\d{6,})\s+)?(" + AMT + r")\s+(\d{2}\.\d{2}\.\d{4})\s+(" + AMT + r")\s*$")
_YU_MARK = re.compile(r"^\s*(\d{2}\.\d{2}\.\d{4})\s+(Anfangsbestand|Schlussbilanz)\s+(" + AMT + r")\s*$")
_YU_END = re.compile(r"^\s*(Die vorliegende|Bescheid ohne|Swissquote|Die Bankdienstleistungen|die von der|©|Seite \d|DATUM\s+INFORMATION)")
_YU_PARTY = ("Zahlung von", "Zahlung an", "Kartenzahlung", "Lastschrift", "Dauerauftrag")


def yuh(texts):
    full = "\n".join(texts)
    match = re.search(r"IBAN\s*:?\s*([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?)", full)
    iban = match.group(1).replace(" ", "") if match else ""
    match = re.search(r"[Vv]om (\d{2}\.\d{2}\.\d{4}) bis (\d{2}\.\d{2}\.\d{4})", full)
    start, end = (_day(match.group(1)), _day(match.group(2))) if match else (None, None)
    statements, st, last, balance, stated = [], None, None, None, {}
    for text in texts:
        head = re.search(r"Kontoauszug in ([A-Z]{3})", text)
        if head and (st is None or st.currency != head.group(1)):
            st = Statement(format="pdf_yuh", iban=iban, currency=head.group(1), date_from=start, date_to=end,
                           opening_date=start, closing_date=end)
            statements.append(st)
            saldi = re.findall(r"Saldo per \d{2}\.\d{2}\.\d{4}\s+(" + AMT + ")", text)
            if saldi:
                st.opening, balance = _dec(saldi[0]), _dec(saldi[0])
                stated[id(st)] = _dec(saldi[-1]) if len(saldi) > 1 else None
            last = None
        if st is None:
            continue
        for line in text.split("\n"):
            mark = _YU_MARK.match(line)
            match = _YU_ROW.match(line)
            if mark:
                if mark.group(2) == "Anfangsbestand":
                    balance = _dec(mark.group(3))
                    st.opening = st.opening if st.opening is not None else balance
                last = None
            elif match:
                day, info, ref, amount, value, after = match.groups()
                amount, after = _dec(amount), _dec(after)
                # Belastung oder Gutschrift? Der Saldo danach sagt es eindeutig.
                signed = amount if balance is None or after >= balance else -amount
                if balance is not None and balance + signed != after and "imp.note_pdf_total" not in st.notes:
                    st.notes.append("imp.note_pdf_total")
                balance = after
                last = Row(booked_on=_day(day), value_on=_day(value), amount=signed, text=clean(info), bank_ref=ref or "")
                st.rows.append(last)
            elif not line.strip() or _YU_END.match(line):
                last = None
            elif last is not None:          # Zeilen unter der Buchung: Name, Adresse, Konto der Gegenpartei
                detail = line.strip()
                if not last.counterparty and last.text.startswith(_YU_PARTY) and " · " not in last.text:
                    last.counterparty = clean(detail, 200)
                last.text = clean(last.text + " · " + detail)
    for st in statements:
        if st.opening is not None:
            # Der «Saldo per Ende» des Auszugs schliesst das Sparguthaben ein; für das Zahlungskonto zählt die Rechnung
            st.closing = st.opening + sum(r.amount for r in st.rows)
            if stated.get(id(st)) is not None and stated[id(st)] != st.closing:
                st.notes.append("imp.note_yuh_savings")
    with_rows = [s for s in statements if s.rows]
    return with_rows or statements[:1]
