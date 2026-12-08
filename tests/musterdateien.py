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
    "Rechnungsperiode                     04.09.25 – 03.10.25",
    "Rechnungsdatum                       03.10.2025",
    "",
    " Saldo letzte                                                    Neuer Saldo zu                Mindestzahlung",
    " Rechnung                  Ihre Zahlungen                 Total neueTransaktionen               unseren Gunsten",
    " CHF 300.00              CHF 300.00                     CHF 1'413.90                            CHF 1'413.90                  CHF 1'413.90",
    "",
    "Datum                          Transaktion                                                                 Betrag in CHF",
    "",
    "Ihre Zahlungen",
    "",
    _row("26.09.2025", "IHRE ZAHLUNG – BESTEN DANK", "300.00"),
    "",
    "Neue Transaktionen",
    "",
    "                             3776 60XXXX X0000 PETRA MUSTER Cashback American Express",
    "",
    _row("10.09.2025", "DORFLADEN-13537 PARKING MUSTERWIL, MUSTERWIL AG", "0.50"),
    _row("19.09.2025", "DORFLADEN-2442 MUSTERWIL, MUSTERWIL", "147.25"),
    _row("29.09.2025", "FREIZEITPARK GMBH, BEISPIELSTADT", "142.40"),
    "                             EUR 146.00, Kurs: 0.951625, 29.09.2025 / Betrag in CHF beinhaltet 2.5% Bearbeitungszuschlag",
    "                             Total der Transaktionen PETRA MUSTER                                             290.15",
    "",
    "                             5100 21XX XXXX 0000 PETRA MUSTER Cashback World Mastercard",
    "",
    _row("06.09.2025", "GÄRTNEREI GRÜN AG, BEISPIELDORF", "1'024.55"),
    "                             Zwischentotal                                                                  1'024.55",
    "",
    "                                                                                      Bitte wenden – Seite 1/2",
], [
    "                                                                                      Übertrag            1'024.55",
    "",
    _row("09.09.2025", "BÄCKEREI-KONDITOREI KR, MUSTERWIL", "45.90"),
    _row("12.09.2025", "SCHUHHAUS BEISPIEL / 367, MUSTERSTADT", "100.15"),
    _row("13.09.2025", "SCHUHHAUS BEISPIEL / 367, MUSTERSTADT", "100.15CR"),
    _row("02.10.2025", "LADEN MUSTERWIL, MUSTERWIL AG", "53.30"),
    "                                  Total der Transaktionen PETRA MUSTER                                    1'124.05",
    "",
    "                                  Total neue Transaktionen                                               1'413.90",
    "",
    " Stand Ihres Cashbacks per Rechnungsdatum 03.10.2025                                           CHF    12.26",
    "Bankverbindung: Beispielbank AG, IBAN: CH00 0000 0000 0000 0000 0",
]]

CORNER = [[
    "P.P. CH-6901 Lugano                                                                       Monatsauszug",
    "                                                                                           Name: MAX MUSTER",
    "HERRN                                                                                      Rechnungseinheit: 0900000001                    CHF",
    "MAX MUSTER                                                                                 Globallimite: CHF 5'000",
    "                                                                                           Saldovortrag zu unseren Gunsten:            1'731.50",
    "                                                                                           Total Belastungen:                                       612.10",
    "                                                                                           Total Gutschriften:                                     1'751.50",
    "                                                                                           Neuer Saldo zu unseren Gunsten:               592.10",
    "",
    "Zürich, 9. September 2026",
    "",
    "Datum    Bezeichnung                                                                                               Belastungen CHF Gutschriften CHF",
    "",
    "10.08     Saldovortrag                                                                                                  1'731.50",
    "31.08     Ihre Zahlung                                                                                                                               1'731.50",
    "25.08     Jahresbeitrag                                                                                                      48.00",
    "",
    "            Buy Now Pay Later",
    "",
    "            VISA 4314-31XX-XXXX-0000",
    "08.06     Fixer Teilbetrag  3/6 (Elektro Beispiel AG)                                                                      68.95",
    "            Im fixen monatlichen Teilbetrag enthaltener Zinsanteil (CHF 2.20)",
    "            Noch zu begleichender Betrag (inklusive Zinsen): CHF 207.00",
    "            Total 4314-31XX-XXXX-0000: CHF 68.95",
    "",
    "            Laufender Monatsauszug",
    "",
    "            MASTERCARD 5235-14XX-XXXX-0000",
    "02.09     BUCHHANDLUNG LESEZEICHEN  MUSTERSTADT  CH                                                                       495.15",
    "03.09     Erstattung Buchhandlung                                                                                                                       20.00",
    "            Total  5235-14XX-XXXX-0000: CHF 475.15",
    "",
    "                                                       Neuer Saldo zu unseren Gunsten                  592.10",
    "                                                               Zu zahlender Mindestbetrag                 592.10",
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
