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


def camt053(entries, iban=IBAN, currency="CHF", opening="1000.00", version="08", kind="053", day="2026-11-30"):
    """entries: [dict(day, amount, name, text, ref, status, details=[(Betrag, Name, Text)], reversal)]"""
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
        for part, name, text in e.get("details") or [(None, e.get("name", ""), e.get("text", ""))]:
            amt = "<Amt Ccy=\"{}\">{:.2f}</Amt>".format(currency, abs(Decimal(str(part)))) if part is not None else ""
            details += "<TxDtls>{}{}<RmtInf><Ustrd>{}</Ustrd></RmtInf></TxDtls>".format(amt, party(name), text)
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
           "<{root}><GrpHdr><MsgId>M1</MsgId></GrpHdr><{stmt}><Id>S1</Id><Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>{ccy}</Ccy></Acct>"
           "{balances}{entries}</{stmt}></{root}></Document>").format(
               k=kind, v=version, root=root, stmt=stmt, iban=iban, ccy=currency, balances=balances, entries="".join(out))
    return xml.encode("utf-8")
