"""Erfundene Bankdateien für die Tests. Namen, Nummern und Beträge sind ausgedacht."""
from decimal import Decimal

IBAN = "CH5604835012345678009"
IBAN_EUR = "DE89500502011234567890"


def _amt(value):
    return "{:.2f}".format(abs(Decimal(str(value)))).replace(".", ",")


def mt940(rows, iban=IBAN, currency="CHF", opening="1000.00", day="261130", number="1"):
    """rows: [(JJMMTT, Betrag, Text)] oder [(JJMMTT, Betrag, Text, Referenz)]"""
    total = Decimal(opening)
    lines = [":20:STARTUMS", ":25:" + iban, ":28C:{}/1".format(number), ":60F:C{}{}{}".format(day, currency, _amt(opening))]
    last = day
    for row in rows:
        when, amount, text = row[:3]
        ref = row[3] if len(row) > 3 else "NONREF"
        amount = Decimal(str(amount))
        total += amount
        lines.append(":61:{}{}{}{}NMSC{}".format(when, when[2:], "C" if amount > 0 else "D", _amt(amount), ref))
        lines.append(":86:" + text)
        last = max(last, when)
    lines.append(":62F:{}{}{}{}".format("C" if total >= 0 else "D", last, currency, _amt(total)))
    return ("\r\n".join(lines) + "\r\n-\r\n").encode("latin-1")


def mt942(rows, iban=IBAN, currency="CHF", day="261207", wrong_sum=False):
    """Im Stil der Raiffeisen: Feld :NS: mit nummerierten Zeilen. rows: [(Betrag, Buchungstext, Einzelheit)]"""
    lines = ["", ":20:STARTUMS", ":25:" + iban, ":28C:1", ":34F:{}0".format(currency), ":13D:{}182434+0100".format(day)]
    debit = credit = Decimal(0)
    n_debit = n_credit = 0
    for amount, booking, detail in rows:
        amount = Decimal(str(amount))
        if amount < 0:
            debit, n_debit = debit - amount, n_debit + 1
        else:
            credit, n_credit = credit + amount, n_credit + 1
        lines.append(":61:{}{}{}{}FMSCNONREF".format(day, day[2:], "C" if amount > 0 else "D", _amt(amount).zfill(15)))
        lines.append(":NS:01" + detail)
        lines += ["{:02d}".format(n) for n in range(2, 17)]
        lines.append("17" + booking)
    if wrong_sum:
        debit += 1
    lines.append(":90D:{}{}{}".format(n_debit, currency, _amt(debit).zfill(15)))
    lines.append(":90C:{}{}{}".format(n_credit, currency, _amt(credit).zfill(15)))
    return ("\r\n".join(lines) + "\r\n").encode("latin-1")


def camt053(entries, iban=IBAN, currency="CHF", opening="1000.00", version="08", kind="053", day="2026-11-30", owner=""):
    """entries: [dict(day, amount, name, text, ref, status, details=[(Betrag, Name, Text)], reversal, creditor_ref)]

    ``creditor_ref`` ist die Referenz des Zahlungsempfängers (QR-Referenz, RF-Referenz) im gegliederten Teil.
    """
    new = version >= "08"
    root, stmt = {"053": ("BkToCstmrStmt", "Stmt"), "052": ("BkToCstmrAcctRpt", "Rpt"),
                  "054": ("BkToCstmrDbtCdtNtfctn", "Ntfctn")}[kind]
    total = Decimal(opening)
    out = []
    for e in entries:
        amount = Decimal(str(e["amount"]))
        booked = e.get("status", "BOOK") == "BOOK"
        if booked:
            total += amount
        incoming = (amount > 0) != bool(e.get("reversal"))
        role = "Dbtr" if incoming else "Cdtr"

        def party(name):
            if not name:
                return ""
            inner = "<Pty><Nm>{}</Nm></Pty>".format(name) if new else "<Nm>{}</Nm>".format(name)
            return "<RltdPties><{0}>{1}</{0}></RltdPties>".format(role, inner)

        details = ""
        strd = "<Strd><CdtrRefInf><Ref>{}</Ref></CdtrRefInf></Strd>".format(e["creditor_ref"]) if e.get("creditor_ref") else ""
        for part, name, text in e.get("details") or [(None, e.get("name", ""), e.get("text", ""))]:
            amt = "<Amt Ccy=\"{}\">{:.2f}</Amt>".format(currency, abs(Decimal(str(part)))) if part is not None else ""
            details += "<TxDtls>{}{}<RmtInf><Ustrd>{}</Ustrd>{}</RmtInf></TxDtls>".format(amt, party(name), text, strd)
        status = "<Sts><Cd>{}</Cd></Sts>" if new else "<Sts>{}</Sts>"
        out.append("<Ntry><Amt Ccy=\"{ccy}\">{amt:.2f}</Amt><CdtDbtInd>{ind}</CdtDbtInd>{rev}{sts}"
                   "<BookgDt><Dt>{day}</Dt></BookgDt><ValDt><Dt>{day}</Dt></ValDt>{ref}"
                   "<NtryDtls>{details}</NtryDtls>{info}</Ntry>".format(
                       ccy=currency, amt=abs(amount), ind="CRDT" if amount > 0 else "DBIT",
                       rev="<RvslInd>true</RvslInd>" if e.get("reversal") else "",
                       sts=status.format(e.get("status", "BOOK")), day=e["day"],
                       ref="<AcctSvcrRef>{}</AcctSvcrRef>".format(e["ref"]) if e.get("ref") else "",
                       details=details, info="<AddtlNtryInf>{}</AddtlNtryInf>".format(e["info"]) if e.get("info") else ""))

    def bal(code, amount, when):
        return ("<Bal><Tp><CdOrPrtry><Cd>{}</Cd></CdOrPrtry></Tp><Amt Ccy=\"{}\">{:.2f}</Amt><CdtDbtInd>{}</CdtDbtInd>"
                "<Dt><Dt>{}</Dt></Dt></Bal>").format(code, currency, abs(amount), "CRDT" if amount >= 0 else "DBIT", when)

    balances = bal("OPBD", Decimal(opening), day[:8] + "01") + bal("CLBD", total, day) if kind == "053" else ""
    xml = ("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<Document xmlns=\"urn:iso:std:iso:20022:tech:xsd:camt.{k}.001.{v}\">"
           "<{root}><GrpHdr><MsgId>M1</MsgId></GrpHdr><{stmt}><Id>S1</Id><Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>{ccy}</Ccy>{owner}</Acct>"
           "{balances}{entries}</{stmt}></{root}></Document>").format(
               k=kind, v=version, root=root, stmt=stmt, iban=iban, ccy=currency, balances=balances, entries="".join(out),
               owner="<Ownr><Nm>{}</Nm></Ownr>".format(owner) if owner else "")
    return xml.encode("utf-8")


# --------------------------------------------------------------------------- PDF

def pdf(pages):
    """Ein schlichtes PDF aus Textzeilen in fester Schriftbreite. pages: [[Zeile, …], …]"""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", None,
               "<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>"]
    kids = []
    for lines in pages:
        parts, y = ["BT /F1 6 Tf 7 TL 20 800 Td"], 800
        for line in lines:
            text = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            parts.append("({}) Tj T*".format(text))
        parts.append("ET")
        stream = "\n".join(parts).encode("cp1252")
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
        objects.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 1200 842] /Resources << /Font << /F1 3 0 R >> >> "
                       "/Contents {} 0 R >>".format(len(objects)))
        kids.append("{} 0 R".format(len(objects)))
    objects[1] = "<< /Type /Pages /Kids [{}] /Count {} >>".format(" ".join(kids), len(kids))
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += str(number).encode() + b" 0 obj\n" + (body if isinstance(body, bytes) else body.encode("cp1252")) + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 " + str(len(objects) + 1).encode() + b"\n0000000000 65535 f \n"
    out += b"".join("{:010d} 00000 n \n".format(o).encode() for o in offsets)
    out += b"trailer\n<< /Size " + str(len(objects) + 1).encode() + b" /Root 1 0 R >>\nstartxref\n" + str(xref).encode() + b"\n%%EOF\n"
    return bytes(out)


def _row(day, text, amount, width=150, gap="          "):
    return "{}{}{}".format(day, gap, text).ljust(width - len(amount)) + amount


SWISSCARD = [[
    "Swisscard AECS GmbH                 Telefon      +41 00 000 00 00",
    "Kontonummer                          1001 0000 123                                FRAU",
    "Ausgabenlimite                       CHF 10'000.00                                PETRA MUSTER",
    "Rechnungsperiode                     05.08.25 – 04.09.25",
    "Rechnungsdatum                       04.09.2025",
    "",
    " Saldo letzte                                                    Neuer Saldo zu                Mindestzahlung",
    " Rechnung                  Ihre Zahlungen                 Total neueTransaktionen               unseren Gunsten",
    " CHF 250.00              CHF 250.00                     CHF 1'209.10                            CHF 1'209.10                  CHF 1'209.10",
    "",
    "Datum                          Transaktion                                                                 Betrag in CHF",
    "",
    "Ihre Zahlungen",
    "",
    _row("27.08.2025", "IHRE ZAHLUNG – BESTEN DANK", "250.00"),
    "",
    "Neue Transaktionen",
    "",
    "                             3700 00XXXX X0000 PETRA MUSTER Cashback American Express",
    "",
    _row("11.08.2025", "DORFLADEN-10001 PARKING MUSTERWIL, MUSTERWIL AG", "1.00"),
    _row("20.08.2025", "DORFLADEN-1000 MUSTERWIL, MUSTERWIL", "132.80"),
    _row("30.08.2025", "FREIZEITPARK GMBH, BEISPIELSTADT", "95.20"),
    "                             EUR 100.00, Kurs: 0.928780, 30.08.2025 / Betrag in CHF beinhaltet 2.5% Bearbeitungszuschlag",
    "                             Total der Transaktionen PETRA MUSTER                                             229.00",
    "",
    "                             5100 00XX XXXX 0000 PETRA MUSTER Cashback World Mastercard",
    "",
    _row("07.08.2025", "GÄRTNEREI GRÜN AG, BEISPIELDORF", "880.40"),
    "                             Zwischentotal                                                                    880.40",
    "",
    "                                                                                      Bitte wenden – Seite 1/2",
], [
    "                                                                                      Übertrag              880.40",
    "",
    _row("10.08.2025", "BÄCKEREI-KONDITOREI KR, MUSTERWIL", "38.60"),
    _row("13.08.2025", "SCHUHHAUS BEISPIEL / 100, MUSTERSTADT", "79.90"),
    _row("14.08.2025", "SCHUHHAUS BEISPIEL / 100, MUSTERSTADT", "79.90CR"),
    _row("03.09.2025", "LADEN MUSTERWIL, MUSTERWIL AG", "61.10"),
    "                                  Total der Transaktionen PETRA MUSTER                                      980.10",
    "",
    "                                  Total neue Transaktionen                                               1'209.10",
    "",
    " Stand Ihres Cashbacks per Rechnungsdatum 04.09.2025                                           CHF     9.50",
    "Bankverbindung: Beispielbank AG, IBAN: CH00 0000 0000 0000 0000 0",
]]

CORNER = [[
    "P.P. CH-6901 Lugano                                                                       Monatsauszug",
    "                                                                                           Name: MAX MUSTER",
    "HERRN                                                                                      Rechnungseinheit: 0900000001                    CHF",
    "MAX MUSTER                                                                                 Globallimite: CHF 5'000",
    "                                                                                           Saldovortrag zu unseren Gunsten:            1'420.00",
    "                                                                                           Total Belastungen:                                       453.15",
    "                                                                                           Total Gutschriften:                                     1'445.00",
    "                                                                                           Neuer Saldo zu unseren Gunsten:               428.15",
    "",
    "Zürich, 11. September 2026",
    "",
    "Datum    Bezeichnung                                                                                               Belastungen CHF Gutschriften CHF",
    "",
    "12.08     Saldovortrag                                                                                                  1'420.00",
    "29.08     Ihre Zahlung                                                                                                                               1'420.00",
    "24.08     Jahresbeitrag                                                                                                      60.00",
    "",
    "            Buy Now Pay Later",
    "",
    "            VISA 4000-00XX-XXXX-0000",
    "07.06     Fixer Teilbetrag  3/6 (Elektro Beispiel AG)                                                                      82.40",
    "            Im fixen monatlichen Teilbetrag enthaltener Zinsanteil (CHF 3.10)",
    "            Noch zu begleichender Betrag (inklusive Zinsen): CHF 247.20",
    "            Total 4000-00XX-XXXX-0000: CHF 82.40",
    "",
    "            Laufender Monatsauszug",
    "",
    "            MASTERCARD 5200-00XX-XXXX-0000",
    "02.09     BUCHHANDLUNG LESEZEICHEN  MUSTERSTADT  CH                                                                       310.75",
    "03.09     Erstattung Buchhandlung                                                                                                                       25.00",
    "            Total  5200-00XX-XXXX-0000: CHF 285.75",
    "",
    "                                                       Neuer Saldo zu unseren Gunsten                  428.15",
    "                                                               Zu zahlender Mindestbetrag                 428.15",
    "Cornèr Bank AG, BonusCard, Postfach, 8021 Zürich",
]]


def _at(text, *cells):
    """Eine Zeile: Text, dann Zellen (Inhalt, Spalte ihres Endes) rechtsbündig an ihren Spalten."""
    line = text
    for content, end in cells:
        line = line.ljust(end - len(content)) + content
    return line


# Wie im echten Auszug enden die Beträge vor ihrer Überschrift, und ein langer Text schiebt den Betrag nach rechts
_D, _C, _P = 101, 127, 147          # Ende von Belastung, Gutschrift, Bonuspunkten
CORNER_POINTS = [[
    "P.P. CH-6901 Lugano                                                                       Monatsauszug",
    "                                                                                           Name: MAX MUSTER",
    "HERRN                                                                                      Rechnungseinheit: 0900000001                    CHF",
    "MAX MUSTER                                                                                 Globallimite: CHF 5'000",
    "                                                                                           Saldovortrag zu unseren Gunsten:            2'000.00",
    "                                                                                           Total Belastungen:                                    1'233.25",
    "                                                                                           Total Gutschriften:                                     1'000.05",
    "                                                                                           Neuer Saldo zu unseren Gunsten:            2'233.20",
    "",
    "Zürich, 8. Januar 2025",
    "",
    _at("Datum   Bezeichnung", ("Belastungen", 117), ("Gutschriften", 136), ("Bonuspunkte", 154)),
    _at("", ("CHF", 118), ("CHF", 138)),
    _at("09.12    Saldovortrag", ("2'000.00", _D)),
    _at("29.12    Ihre Zahlung", ("600.00", _C)),
    _at("08.01    Sollzinsen auf dem offenen Saldo", ("19.45", 83)),                       # weit links, ohne Punkte
    _at("08.01    Rundung", ("0.05", 131)),
    "            VISA 4000-00XX-XXXX-0000",
    _at("12.12    CAFE BEISPIEL , MUSTERWIL", ("37.00", _D), ("7.40", _P)),
    _at("16.12    DORFLADEN-1000 MUSTERWIL , MUSTERWIL AG", ("96.50", _D), ("19.30", _P)),
    _at("19.12    SPIELBANK MUSTER , MUSTERSTADT", ("72.00", _D)),                          # Kauf ohne Punkte
    _at("27.12    REISEBUERO FERNWEH (SCHWEIZ) , MUSTERSTADT", ("900.00", _D), ("180.00", _P)),
    _at("06.01    REISEBUERO FERNWEH (SCHWEIZ) , MUSTERSTADT", ("400.00", 123), ("-80.00", _P)),     # Rückerstattung
    _at("05.01    ONLINESHOP.COM , ONLINESHOP.COM , GROSSBRITANNIEN", ("108.30", 123), ("21.66", 153)),   # nach rechts geschoben
    "            120.00 US Dollar",
    "            Umrechnungskurs: 06.01 zu 0.8850 + 2,00 %",
    "            Fremdwährungs-Bearbeitungsspesen",
    "            Total  4000-00XX-XXXX-0000: CHF 813.80",
    _at("", ("Seite 1/2", 160)),
], [
    "Datum   Bezeichnung                                                                                       BelastungenGutschriften  Bonuspunkte",
    "                                                                                                         CHF                CHF",
    "           MASTERCARD 5200-00XX-XXXX-0000",
    "           Total  5200-00XX-XXXX-0000: CHF 0.00",
    "           Total : CHF 813.80",
    "                                           Neuer Saldo zu unseren Gunsten         2'233.20",
    "                                                   Zu zahlender Mindestbetrag             50.00",
    _at("", ("Seite 2/2", 150)),
    "Cornèr Bank AG, BonusCard, Postfach, 8021 Zürich",
]]

# Ein neuerer Auszug mit «Buy Now Pay Later»: Raten, eine QR-Rechnung, die mit der Karte bezahlt wurde, und ein
# Zuschlag im Ausland. Zwei Buchungen stehen auf zwei Zeilen – der Betrag erst in der unteren, hinter einer Zahl, die
# zum Text gehört.
CORNER_LATER = [[
    "P.P. CH-6901 Lugano                                                                       Monatsauszug",
    "                                                                                           Name: MAX MUSTER",
    "HERRN                                                                                      Rechnungseinheit: 0900000001                    CHF",
    "MAX MUSTER                                                                                 Globallimite: CHF 5'000",
    "                                                                                           Saldovortrag zu unseren Gunsten:            1'500.00",
    "                                                                                           Total Belastungen:                                    1'028.90",
    "                                                                                           Total Gutschriften:                                     1'507.23",
    "                                                                                           Neuer Saldo zu unseren Gunsten:            1'021.67",
    "",
    "Zürich, 8. Juli 2026",
    "",
    _at("Datum   Bezeichnung", ("Belastungen", 117), ("Gutschriften", 138), ("Bonuspunkte", 156)),
    _at("", ("CHF", 118), ("CHF", 138)),
    _at("08.06    Saldovortrag", ("1'500.00", _D)),
    _at("25.06    Ihre Zahlung", ("1'500.00", _C)),
    _at("08.07    Rundung", ("0.03", 131)),
    "             Buy Now Pay Later",
    "             VISA 4000-00XX-XXXX-0000",
    _at("10.05    Fixer Teilbetrag  1/6 (ELEKTRO BEISPIEL AG)", ("205.50", 125)),            # der lange Text schiebt die Rate nach rechts
    "             Im fixen monatlichen Teilbetrag enthaltener Zinsanteil (CHF 5.50)",
    "             Noch zu begleichender Betrag (inklusive Zinsen): CHF 1'027.50",
    _at("", ("Seite 1/3", 160)),
], [
    _at("Datum   Bezeichnung", ("BelastungenGutschriften", 129), ("Bonuspunkte", 141)),      # so zusammengerückt kommt die Überschrift
    _at("", ("CHF", 108), ("CHF", 126)),
    _at("10.05    Fixer Teilbetrag  1/6 (MOEBELHAUS MUSTER)", ("70.00", _D)),
    "          Im fixen monatlichen Teilbetrag enthaltener Zinsanteil (CHF 1.90)",
    "          Noch zu begleichender Betrag (inklusive Zinsen): CHF 350.00",
    "          Total 4000-00XX-XXXX-0000: CHF 275.50",
    "          Total der fixen monatlichen Teilbeträge: CHF 275.50",
    "          Laufender Monatsauszug",
    "          VISA 4000-00XX-XXXX-0000",
    _at("12.06    BUCHHANDLUNG LESEZEICHEN , MUSTERSTADT", ("64.00", _D), ("12.80", 140)),
    "15.06    QR - VELOLADEN BEISPIEL",                                                       # QR-Rechnung mit der Karte: Betrag darunter
    _at("          Betrag QR 600,00 CHF, Gebühr (1,20%)", ("7.20", 52), ("607.20", 113)),
    "20.06    APP*ONLINEDIENST , MUSTERSTADT , GROSSBRITANNIEN",
    _at("          Gebühr für CHF-Transaktionen im Ausland 30,00 CHF, 2,00%", ("0.60", 74), ("30.60", 112), ("6.12", 153)),
    _at("25.06    ONLINESHOP.COM , ONLINESHOP.COM , USA", ("45.10", 123), ("9.02", 150)),
    "              12.10 US Dollar",                                                          # eingerückt: kein Datum, sondern der Betrag
    "          Umrechnungskurs: 26.06 zu 0.8850 + 2,00 %",
    "          Fremdwährungs-Bearbeitungsspesen",
    _at("28.06    KIOSK , MUSTERWIL", ("6.50", 83), ("1.30", 123)),                          # kurzer Text: Betrag und Punkte weit links
    _at("30.06    Storno Gebühr QR", ("7.20", _C)),
    "          Total  4000-00XX-XXXX-0000: CHF 1'021.70",
    "          MASTERCARD 5200-00XX-XXXX-0000",
    "          Total  5200-00XX-XXXX-0000: CHF 0.00",
    "                                           Neuer Saldo zu unseren Gunsten            1'021.67",
    "                                              Zu zahlender Mindestbetrag                  325.50",
    "                                              (inkl. Raten Buy Now Pay Later)",
    _at("", ("Seite 2/3", 150)),
    "Cornèr Bank AG, BonusCard, Postfach, 8021 Zürich",
]]

YUH = [[
    "Dein Kontoauszug                                                                                    Herrn Max Muster",
    "Kontoauszug vom 01.11.2026 bis 30.11.2026",
    "Anfangssaldo                                         2'100.00 CHF                                   Yuh account",
    "Endsaldo                                                1'650.00 CHF                                  IBAN                        CH56 0483 5012 3456 7800 9",
    "Saldo Sparkonto                                      1'000.00 CHF",
], [
    "                 Herrn Max Muster                                                             Dokument erstellt am 01.12.2026",
    "                 IBAN : CH56 0483 5012 3456 7800 9                                            Vom 01.11.2026 bis 30.11.2026",
    "",
    "Kontoauszug in CHF",
    "",
    "Saldo per 01.11.2026                                   1'800.00 CHF",
    "",
    "Total Belastung                                       2'900.00 CHF",
    "Total Gutschrift                                      1'450.00 CHF",
    "Saldo per 30.11.2026                                     1'350.00 CHF",
    "",
    "DATUM         INFORMATION                                                 REFERENZ      BELASTUNG            GUTSCHRIFT           VALUTA-DATUM                 SALDO (CHF)",
    "",
    "01.11.2026       Anfangsbestand                                                                                                                                     1'800.00",
    "",
    "05.11.2026       Zahlung von                                             1000000001                                      1'250.00                      05.11.2026                            3'050.00",
    "                 Elektro Beispiel AG",
    "                 Musterstrasse, 60",
    "                 8000 Musterstadt",
    "                 CH0000000000000000001",
    "09.11.2026       Entnahme von Ersparnissen                               1000000002                                       200.00                           07.11.2026                              3'250.00",
    "                 10000001",
    "",
    "09.11.2026       Zahlung an                                               1000000003           2'900.00                                                09.11.2026                               350.00",
    "                 Elektro Beispiel AG",
    "                 CH0000000000000000002",
    "30.11.2026       Schlussbilanz                                                                                                                                   1'350.00",
    "",
    "                    Die vorliegende Benachrichtigung sowie die Transaktionen unterliegen unseren Allgemeinen Geschäftsbedingungen für Yuh-Konten",
    " © 2022 Yuh Ltd                                                                                                              Seite 2 / 4",
], [
    "                 IBAN : CH56 0483 5012 3456 7800 9                                            Vom 01.11.2026 bis 30.11.2026",
    "Kontoauszug in USD",
    "Saldo per 01.11.2026                                      250.00 USD",
    "Total Belastung                                              0.00 USD",
    "Total Gutschrift                                             0.00 USD",
    "Saldo per 30.11.2026                                      250.00 USD",
    "DATUM         INFORMATION                                                 REFERENZ      BELASTUNG            GUTSCHRIFT           VALUTA-DATUM                 SALDO (USD)",
    "01.11.2026        Anfangsbestand                                                                                                                                      250.00",
    "30.11.2026        Schlussbilanz                                                                                                                                       250.00",
], [
    "                 IBAN : CH56 0483 5012 3456 7800 9                                            Vom 01.11.2026 bis 30.11.2026",
    "Kontoauszug in EUR",
    "Saldo per 01.11.2026                                      50.00 EUR",
    "Total Belastung                                             0.00 EUR",
    "Total Gutschrift                                         120.00 EUR",
    "Saldo per 30.11.2026                                    170.00 EUR",
    "DATUM         INFORMATION                                                 REFERENZ      BELASTUNG            GUTSCHRIFT           VALUTA-DATUM                  SALDO (EUR)",
    "01.11.2026       Anfangsbestand                                                                                                                                       50.00",
    "30.11.2026       Zahlung von                                             1000000004                                     120.00                         30.11.2026                             170.00",
    "                 Max und Petra Muster",
    "                 CH0000000000000000003",
    "30.11.2026       Schlussbilanz                                                                                                                                    170.00",
]]


def mt571(positions, account="1234.5678-9", day="261207", total=None, page="1/1"):
    """Depotauszug SWIFT MT571, erfunden. positions: [(Menge wie «SHS100,», Feld 35B, Kurs wie «CHF88,1» oder None, Wert wie «CHF8810,»)]"""
    lines = ["{1:F01MUSTCHZZAXXX0000000000}{2:O5711200" + day + "MUSTCHZZAXXX00000000002612071200N}{4:",
             ":20:DEPOT-" + day, ":28:" + page, ":83C:/" + account, ":67A:" + day]
    for quantity, title, price, value in positions:
        lines += [":35H:" + quantity, ":35B:" + title]
        if price:
            lines.append(":33B:" + price)
        if value:
            lines.append(":32H:" + value)
    if total:
        lines.append(":34E:" + total)
    return ("\r\n".join(lines + ["-}"]) + "\r\n").encode("latin-1")


DEPOT = [("SHS100,", "ISIN CH0000000019\r\nMUSTERFOOD N", "CHF88,1", "CHF8810,"),
         ("UNT12,5", "ISIN IE0000000021 MUSTER WELT ETF", "USD101,4", "CHF1014,25"),
         ("FMT10000,", "ISIN CH0000000035\r\n2 MUSTERBUND 14-34", "PCT98,5", "CHF9850,"),
         ("SHS5,", "/CH/7654321\r\nGENOSSENSCHAFT MUSTER ANTEIL", None, "CHF1000,")]


# --------------------------------------------------------------------------- #
# Yuh: Export «alle Aktivitäten» als CSV (erfunden, im Aufbau der Bank)
# --------------------------------------------------------------------------- #

YUH_COLUMNS = ["DATE", "ACTIVITY TYPE", "ACTIVITY NAME", "DEBIT", "DEBIT CURRENCY", "CREDIT", "CREDIT CURRENCY", "CARD NUMBER",
               "LOCALITY", "RECIPIENT", "SENDER", "FEES/COMMISSION", "BUY/SELL", "QUANTITY", "ASSET", "PRICE PER UNIT"]
_YUH_QUOTED = ("ACTIVITY NAME", "LOCALITY", "RECIPIENT", "SENDER")


def yuh_row(day, kind, name, **cells):
    """Eine Zeile; ``cells`` mit den Spalten in Kleinbuchstaben und Unterstrich: debit="-12.50 EUR", recipient=…"""
    row = {"DATE": day, "ACTIVITY TYPE": kind, "ACTIVITY NAME": name}
    for key, value in cells.items():
        column = {"fees": "FEES/COMMISSION", "side": "BUY/SELL", "price": "PRICE PER UNIT", "card": "CARD NUMBER"}.get(
            key, key.upper().replace("_", " "))
        if column in ("DEBIT", "CREDIT"):                       # «-12.50 EUR» füllt Betrag und Währung
            row[column], row[column + " CURRENCY"] = value.split(" ")
        else:
            row[column] = value
    return row


def yuh_csv(rows):
    lines = [";".join(YUH_COLUMNS)]
    for row in rows:
        lines.append(";".join('"""{}"""'.format(row[c]) if c in _YUH_QUOTED and row.get(c) else row.get(c, "") for c in YUH_COLUMNS))
    return ("﻿" + "\n".join(lines) + "\n").encode("utf-8")


YUH_MARCH = [
    yuh_row("02/03/2026", "PAYMENT_TRANSACTION_IN", "Überweisung von Max Muster", credit="2000.00 CHF", sender="Max Muster", fees="0"),
    yuh_row("03/03/2026", "GOAL_DEPOSIT", "Einzahlung für «Ferien»", credit="400.00 CHF", recipient="Ferien"),
    yuh_row("05/03/2026", "BANK_ORDER_EXECUTED", "Umtausch von Schweizer Franken", credit="318.00 EUR", fees="3.05",
            quantity="300", asset="CHF", price="1.06"),
    yuh_row("06/03/2026", "CARD_TRANSACTION_OUT", "Café Beispiel", debit="-12.50 EUR", card="**** 0000", locality="WIEN, AT",
            recipient="Café Beispiel", fees="0.0"),
    yuh_row("06/03/2026", "CARD_TRANSACTION_OUT", "Café Beispiel", debit="-12.50 EUR", card="**** 0000", locality="WIEN, AT",
            recipient="Café Beispiel", fees="0.0"),
    yuh_row("06/03/2026", "REWARD_RECEIVED", "Kartenbonus", quantity="0.5", asset="SWQ"),
    yuh_row("08/03/2026", "BANK_ORDER_EXECUTED", "Umtausch von Euro", credit="-110.00 EUR", fees="1.04", quantity="100",
            asset="GBP", price="1.1"),
    yuh_row("09/03/2026", "CARD_TRANSACTION_OUT", "Bookshop Example", debit="-40.00 GBP", card="**** 0000", locality="LONDON, GB",
            recipient="Bookshop Example", fees="0.0"),
    yuh_row("10/03/2026", "BANK_AUTO_ORDER_EXECUTED", "Automatischer Wechsel Schweizer Franken", debit="-21.30 CHF",
            credit="4000.60 JPY", fees="0.20", price="0.00532"),
    yuh_row("10/03/2026", "CARD_TRANSACTION_OUT", "Ramen Rei", debit="-4000.00 JPY", card="**** 0000", locality="TOKYO, JP",
            recipient="Ramen Rei", fees="0.0"),
    yuh_row("12/03/2026", "INVEST_ORDER_EXECUTED", "1,5x Musterfonds", debit="-151.00 CHF", fees="1.00", side="BUY", quantity="1.5",
            asset="MUSTER SW Equity", price="100"),
    yuh_row("15/03/2026", "CASH_TRANSACTION_RELATED_OTHER", "Musterfonds Dividende", credit="0.80 CHF", fees="0.42"),
    yuh_row("20/03/2026", "GOAL_WITHDRAWAL", "Abhebung vom «Ferien»", debit="-150.00 CHF", recipient="Ferien"),
    yuh_row("22/03/2026", "PAYMENT_TRANSACTION_OUT", "Überweisung an Elektro Beispiel AG", debit="-500.00 CHF",
            recipient="Elektro Beispiel AG", fees="0"),
]


# --------------------------------------------------------------------------- #
# Cornèrcard / BonusCard: Export der Transaktionen als Excel-Datei (erfunden, im Aufbau der Bank)
# --------------------------------------------------------------------------- #

CORNER_XLS_HEAD = ["Datum", "Beschreibung", "Karte", "Währung", "Betrag", "Status"]
DONE = "Verarbeitete Transaktion"


def corner_xls(rows, head=CORNER_XLS_HEAD):
    """Eine .xls-Datei wie der Export der Bank. rows: (Datum TT/MM/JJJJ oder date, Beschreibung, Karte, Betrag[, Status[, Währung]])"""
    import io
    from datetime import date

    import xlwt
    book = xlwt.Workbook()
    sheet = book.add_sheet("sheet1")
    for column, name in enumerate(head):
        sheet.write(0, column, name)
    for number, row in enumerate(rows, start=1):
        day, text, card, amount = row[:4]
        status, currency = (list(row[4:]) + [DONE, "CHF"])[:2] if len(row) < 6 else row[4:6]
        if isinstance(day, date):
            sheet.write(number, 0, day, xlwt.easyxf(num_format_str="DD/MM/YYYY"))
        else:
            sheet.write(number, 0, day)
        for column, value in ((1, text), (2, card), (3, currency), (4, amount), (5, status)):
            if value != "":
                sheet.write(number, column, value)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# absteigend wie bei der Bank; Käufe mit Plus, Zahlungen mit Minus
CORNER_XLS = [
    ("28/02/2026", "Rundung", "", -0.04),
    ("20/02/2026", "Ihre Zahlung", "", -350.00),
    ("14/02/2026", "QR - VELOLADEN BEISPIEL", "**0000", 607.20),
    ("12/02/2026", "CAFE BEISPIEL", "**0000", 4.50),
    ("12/02/2026", "CAFE BEISPIEL", "**0000", 4.50),
    ("09/02/2026", "Storno Gebühr für QR", "**0000", -7.20),
    ("03/02/2026", "BUCHHANDLUNG LESEZEICHEN", "**0000", 64.10),
    ("02/02/2026", "Jahresbeitrag", "", 60.00),
]
