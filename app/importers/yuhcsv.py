"""Yuh: der Export «alle Aktivitäten» als CSV.

Yuh führt unter einer IBAN mehrere Währungen, das Sparguthaben und das Depot. Die Datei nennt alles in einer Liste;
der Leser macht daraus je Währung einen Auszug und fürs Sparguthaben einen eigenen (``part='savings'``):

- Kartenzahlungen, Überweisungen, Dividenden: eine Zeile in der Währung der Buchung.
- Währungswechsel (von Hand und automatisch): zwei Zeilen, Abgang in der einen und Eingang in der anderen Währung,
  beide als Übertrag. Die Gebühr steckt schon im Kurs.
- Sparprojekte: Die Datei notiert sie aus Sicht des Projekts (Einzahlung als Gutschrift). Fürs Zahlungskonto dreht
  der Leser das Vorzeichen und bucht die Gegenseite aufs Sparguthaben – beide als Übertrag.
- Käufe und Verkäufe von Wertschriften und Kryptowährungen: die Geldseite als Geldanlage.
- Bonuspunkte (Swissqoins) sind kein Geld und fallen weg.

Die Datei nennt weder Saldo noch Kontonummer noch eine Nummer je Buchung. Als Ersatz für die Nummer dient ein
Merkmal aus dem Inhalt der Zeile; stehen zwei gleiche Zeilen am selben Tag, zählt die Reihenfolge. Jeder neue Export
enthält die alten Zeilen wieder – am Merkmal erkennt der Import, was schon eingelesen ist.
"""
import csv
import hashlib
import io
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from .. import money
from . import ParseError, Row, Statement, clean

HEADER = ("DATE", "ACTIVITY TYPE", "ACTIVITY NAME", "DEBIT", "DEBIT CURRENCY", "CREDIT", "CREDIT CURRENCY")
SKIPPED = ("REWARD_RECEIVED",)
GOAL_IN = ("GOAL_DEPOSIT", "GOAL_AUTO_DEPOSIT")
GOAL_OUT = ("GOAL_WITHDRAWAL",)
SAVINGS = "savings"


def looks_like(text):
    first = text.lstrip("﻿ \t\r\n").split("\n", 1)[0]
    return [c.strip().upper() for c in first.split(";")[:len(HEADER)]] == list(HEADER)


def _dec(text):
    text = (text or "").strip()
    return Decimal(text) if text else None


def _round(amount, currency):
    """Yuh rechnet auch in Währungen ohne Rappen mit Bruchteilen (9727.03 Yen) – ein Konto kennt sie nicht."""
    return amount.quantize(Decimal(1).scaleb(-money.exponent(currency)), rounding=ROUND_HALF_UP)


def _plain(amount, currency):
    return format(abs(_round(amount, currency)), "f")


def parse(text):
    rows = list(csv.DictReader(io.StringIO(text.lstrip("﻿")), delimiter=";"))
    statements, seen, unknown = {}, {}, False

    def statement(currency, part=""):
        key = (currency, part)
        if key not in statements:
            statements[key] = Statement(format="csv_yuh", currency=currency, part=part, notes=["imp.note_yuh_csv"])
        return statements[key]

    for number, raw in enumerate(rows, start=2):
        cell = {k.strip().upper(): (v or "").strip().strip('"').strip() for k, v in raw.items() if k}
        kind = cell.get("ACTIVITY TYPE", "").upper()
        if not kind or kind in SKIPPED:
            continue
        try:
            day = datetime.strptime(cell.get("DATE", ""), "%d/%m/%Y").date().isoformat()
            debit, credit, quantity = _dec(cell.get("DEBIT")), _dec(cell.get("CREDIT")), _dec(cell.get("QUANTITY"))
        except (ValueError, InvalidOperation):
            raise ParseError("imp.err_csv_row", n=number)
        debit_cur, credit_cur = cell.get("DEBIT CURRENCY", "").upper(), cell.get("CREDIT CURRENCY", "").upper()
        asset, name, price = cell.get("ASSET", ""), clean(cell.get("ACTIVITY NAME", "")), cell.get("PRICE PER UNIT", "")
        # Merkmal der Zeile: gleich bei jedem Export; bei gleichen Zeilen am selben Tag zählt die Reihenfolge
        mark = hashlib.sha256("|".join([day, kind, name, cell.get("DEBIT", ""), debit_cur, cell.get("CREDIT", ""),
                                        credit_cur, cell.get("QUANTITY", ""), asset]).encode("utf-8")).hexdigest()[:20]
        seen[mark] = seen.get(mark, 0) + 1
        ref = "yuh{}-{}".format(mark, seen[mark])

        def add(currency, amount, leg="", part="", counterparty="", detail="", hint=""):
            if currency not in money.CURRENCIES or not amount:
                raise ParseError("imp.err_csv_row", n=number)
            statement(currency, part).rows.append(Row(
                booked_on=day, amount=_round(amount, currency), counterparty=clean(counterparty, 200),
                text=clean(" · ".join(p for p in (name, detail) if p)), bank_ref=ref + leg, kind=hint))

        def swap(out_cur, out_amount, in_cur, in_amount):
            rate = " · {}".format(price) if price else ""
            add(out_cur, -abs(out_amount), "a", detail="→ {} {}{}".format(_plain(in_amount, in_cur), in_cur, rate), hint="transfer")
            add(in_cur, abs(in_amount), "b", detail="← {} {}{}".format(_plain(out_amount, out_cur), out_cur, rate), hint="transfer")

        if kind in GOAL_IN or kind in GOAL_OUT:
            amount, currency = (credit, credit_cur) if credit is not None else (debit, debit_cur)
            if amount is None:
                raise ParseError("imp.err_csv_row", n=number)
            into_savings = abs(amount) if kind in GOAL_IN else -abs(amount)
            project = cell.get("RECIPIENT", "")
            add(currency, -into_savings, "a", counterparty=project, hint="transfer")
            add(currency, into_savings, "b", part=SAVINGS, counterparty=project, hint="transfer")
        elif debit is not None and credit is not None:              # Wechsel mit beiden Seiten in der Zeile
            swap(debit_cur, debit, credit_cur, credit)
        elif kind.startswith("BANK_") and credit is not None and quantity is not None and asset.upper() in money.CURRENCIES:
            # Wechsel von Hand: eine Seite steht als Gutschrift, die andere als Menge. Ein Minus bei der Gutschrift
            # heisst: Das ist die Seite, die abgeht.
            if credit < 0:
                swap(credit_cur, credit, asset.upper(), quantity)
            else:
                swap(asset.upper(), quantity, credit_cur, credit)
        elif debit is not None or credit is not None:
            amount, currency = (-abs(debit), debit_cur) if debit is not None else (credit, credit_cur)
            party = cell.get("RECIPIENT", "") if debit is not None else cell.get("SENDER", "")
            detail, hint = "", ""
            if kind.startswith("INVEST_"):
                hint = "investment"
                detail = " ".join(p for p in (cell.get("BUY/SELL", ""), cell.get("QUANTITY", ""), asset, "@ " + price if price else "") if p)
            elif kind.startswith("CARD_"):
                detail = " · ".join(p for p in (cell.get("LOCALITY", ""), cell.get("CARD NUMBER", "")) if p)
            elif not (kind.startswith("PAYMENT_") or kind.startswith("CASH_")):
                unknown = True
            add(currency, amount, counterparty=party, detail=detail, hint=hint)
        else:
            unknown = True                                         # eine Art ohne Betrag, die der Leser nicht kennt
    if not statements:
        raise ParseError("imp.err_csv")
    order = sorted(statements, key=lambda key: (key[1] != "", key[0] != "CHF", key[0]))
    result = [statements[key] for key in order]
    if unknown:
        for st in result:
            st.notes.append("imp.note_yuh_unknown")
    return result
