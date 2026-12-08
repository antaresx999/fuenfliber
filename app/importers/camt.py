"""ISO 20022: camt.053 (Kontoauszug), camt.052 (Kontobericht), camt.054 (Belastungs-/Gutschriftsanzeige).

Gelesen werden die Fassungen .001.02 bis .001.08 und neuere – die Unterschiede (etwa wo der Name einer Partei steht)
fängt der Leser ab. Die Fassung von 2019 ist .001.08.
"""
import re
from decimal import Decimal, InvalidOperation
from xml.etree import ElementTree

from . import ParseError, Row, Statement, clean

_KINDS = {"BkToCstmrStmt": ("camt053", "Stmt"), "BkToCstmrAcctRpt": ("camt052", "Rpt"),
          "BkToCstmrDbtCdtNtfctn": ("camt054", "Ntfctn")}


def _text(node, path):
    found = node.find(path) if node is not None else None
    return (found.text or "").strip() if found is not None else ""


def _day(node, path):
    """Datum aus <…/Dt> oder <…/DtTm>."""
    value = _text(node, path + "/Dt") or _text(node, path + "/DtTm") or _text(node, path)
    return value[:10] if re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", value) else None


def _amount(node, path="Amt"):
    try:
        return Decimal(_text(node, path))
    except InvalidOperation:
        return None


def _party(details, incoming):
    """Name der Gegenpartei: bei einem Eingang der Zahler, bei einem Ausgang der Empfänger."""
    order = ("Dbtr", "UltmtDbtr") if incoming else ("Cdtr", "UltmtCdtr")
    for role in order:
        for path in ("RltdPties/{}/Nm", "RltdPties/{}/Pty/Nm"):       # bis .001.07 / ab .001.08
            name = _text(details, path.format(role))
            if name:
                return clean(name, 200)
    return ""


def _purpose(details):
    parts = [clean(u.text) for u in details.findall("RmtInf/Ustrd")]
    parts += [clean(r.text) for r in details.findall("RmtInf/Strd/CdtrRefInf/Ref")]
    parts.append(clean(_text(details, "AddtlTxInf")))
    return parts


def _join(parts):
    seen, out = set(), []
    for part in parts:
        if part and part.lower() not in seen:
            seen.add(part.lower())
            out.append(part)
    return clean(" · ".join(out))


def parse(data):
    if re.search(rb"<!DOCTYPE|<!ENTITY", data, re.I):      # Bankdateien tragen keine DTD; Entitäten sind ein Angriffsweg
        raise ParseError("imp.err_xml")
    try:
        root = ElementTree.fromstring(data)
    except ElementTree.ParseError:
        raise ParseError("imp.err_xml")
    for node in root.iter():                                # Namensraum weg: die Pfade sind in allen Fassungen gleich
        if isinstance(node.tag, str):
            node.tag = node.tag.rsplit("}", 1)[-1]
    for name, (fmt, element) in _KINDS.items():
        container = root if root.tag == name else root.find(name)
        if container is not None:
            return [_statement(node, fmt) for node in container.findall(element)]
    raise ParseError("imp.err_xml_kind")


def _statement(node, fmt):
    st = Statement(format=fmt, iban=(_text(node, "Acct/Id/IBAN") or _text(node, "Acct/Id/Othr/Id")).replace(" ", ""),
                   currency=_text(node, "Acct/Ccy"), owner=_text(node, "Acct/Ownr/Nm"),
                   date_from=_day(node, "FrToDt/FrDtTm"),
                   date_to=_day(node, "FrToDt/ToDtTm"))
    for bal in node.findall("Bal"):
        code, amount = _text(bal, "Tp/CdOrPrtry/Cd"), _amount(bal)
        if amount is None:
            continue
        if _text(bal, "CdtDbtInd") == "DBIT":
            amount = -amount
        if code == "OPBD" or (code == "PRCD" and st.opening is None):
            st.opening, st.opening_date = amount, _day(bal, "Dt")
        elif code == "CLBD":
            st.closing, st.closing_date = amount, _day(bal, "Dt")
        st.currency = st.currency or (bal.find("Amt").get("Ccy") or "")
    pending = 0
    for entry in node.findall("Ntry"):
        status = _text(entry, "Sts/Cd") or _text(entry, "Sts")       # ab .001.08 / davor
        if status and status != "BOOK":
            pending += 1
            continue
        amount = _amount(entry)
        booked = _day(entry, "BookgDt") or _day(entry, "ValDt")
        if amount is None or not booked:
            raise ParseError("imp.err_entry", n=len(st.rows) + 1)
        st.currency = st.currency or (entry.find("Amt").get("Ccy") or "")
        # CdtDbtInd nennt die Richtung der Buchung selbst – auch bei einem Storno (RvslInd). Die Parteien stehen
        # bei einem Storno aber noch so da wie bei der ursprünglichen Zahlung.
        incoming = _text(entry, "CdtDbtInd") != "DBIT"
        original_incoming = incoming != (_text(entry, "RvslInd").lower() == "true")
        value, ref, info = _day(entry, "ValDt"), _text(entry, "AcctSvcrRef"), clean(_text(entry, "AddtlNtryInf"))
        details = entry.findall("NtryDtls/TxDtls")
        parts = [_amount(d) if d.find("Amt") is not None else _amount(d, "AmtDtls/TxAmt/Amt") for d in details]
        if len(details) > 1 and all(p is not None for p in parts) and sum(parts) == amount:
            # Sammelbuchung: je Einzelzahlung eine Zeile – zusammen ergeben sie den gebuchten Betrag
            for index, (d, part) in enumerate(zip(details, parts), start=1):
                st.rows.append(Row(booked_on=booked, value_on=value, amount=part if incoming else -part,
                                   counterparty=_party(d, original_incoming), text=_join([info] + _purpose(d)),
                                   bank_ref=_text(d, "Refs/AcctSvcrRef") or ("{}/{}".format(ref, index) if ref else "")))
        else:
            d = details[0] if details else None
            st.rows.append(Row(booked_on=booked, value_on=value, amount=amount if incoming else -amount,
                               counterparty=_party(d, original_incoming) if d is not None else "",
                               text=_join([info] + (_purpose(d) if d is not None else [])),
                               bank_ref=ref or (_text(d, "Refs/AcctSvcrRef") if d is not None else "")))
    if pending:
        st.notes.append("imp.note_pending")
    return st
