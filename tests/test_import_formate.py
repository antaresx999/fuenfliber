"""Etappe E2: die Leser für camt, MT940/MT942 und CSV – an erfundenen Dateien."""
from decimal import Decimal as D

import pytest

from app import importers
from app.importers import ParseError

from . import musterdateien as m


def one(data, name=""):
    statements = importers.parse(data, name)
    assert len(statements) == 1
    return statements[0]


def key_of(data):
    with pytest.raises(ParseError) as info:
        importers.parse(data)
    return info.value.key


# --------------------------------------------------------------------------- camt

ENTRIES = [
    {"day": "2026-11-03", "amount": "-84.35", "name": "Lebensmittel Muster AG", "text": "Einkauf 03.11.", "ref": "R-1"},
    {"day": "2026-11-25", "amount": "6450.00", "name": "Beispiel Arbeitgeber GmbH", "text": "Lohn November", "ref": "R-2"},
    {"day": "2026-11-26", "amount": "-300.00", "ref": "R-3", "info": "Sammelauftrag",
     "details": [("120.00", "Gärtnerei Grün", "Rechnung 77"), ("180.00", "Zahnarzt Dr. Weiss", "Rechnung 12")]},
    {"day": "2026-11-27", "amount": "20.00", "name": "Kiosk", "text": "Rückbuchung", "ref": "R-4", "reversal": True},
    {"day": "2026-11-30", "amount": "-9.90", "name": "Noch offen", "text": "vorgemerkt", "status": "PDNG"},
]


@pytest.mark.parametrize("version", ["08", "04", "02", "13"])
def test_camt053(version):
    st = one(m.camt053(ENTRIES, version=version))
    assert (st.format, st.iban, st.currency) == ("camt053", m.IBAN, "CHF")
    assert (st.opening, st.opening_date) == (D("1000.00"), "2026-11-01")
    assert (st.closing, st.closing_date) == (D("7085.65"), "2026-11-30")      # 1000 − 84.35 + 6450 − 300 + 20, ohne Vorgemerktes
    assert (st.date_from, st.date_to) == ("2026-11-03", "2026-11-27")
    assert st.notes == ["imp.note_pending"]
    rows = [(r.booked_on, r.amount, r.counterparty, r.text, r.bank_ref) for r in st.rows]
    assert rows == [
        ("2026-11-03", D("-84.35"), "Lebensmittel Muster AG", "Einkauf 03.11.", "R-1"),
        ("2026-11-25", D("6450.00"), "Beispiel Arbeitgeber GmbH", "Lohn November", "R-2"),
        ("2026-11-26", D("-120.00"), "Gärtnerei Grün", "Sammelauftrag · Rechnung 77", "R-3/1"),     # Sammelbuchung zerlegt
        ("2026-11-26", D("-180.00"), "Zahnarzt Dr. Weiss", "Sammelauftrag · Rechnung 12", "R-3/2"),
        ("2026-11-27", D("20.00"), "Kiosk", "Rückbuchung", "R-4"),          # Storno einer Belastung: Eingang, Partei ist der Empfänger von damals
    ]
    assert sum(r.amount for r in st.rows) == st.closing - st.opening


def test_camt_sammelbuchung_die_nicht_aufgeht_bleibt_eine_zeile():
    entry = {"day": "2026-11-26", "amount": "-300.00", "ref": "R-3", "info": "Sammelauftrag",
             "details": [("120.00", "A", "x"), ("100.00", "B", "y")]}
    st = one(m.camt053([entry]))
    assert [(r.amount, r.bank_ref) for r in st.rows] == [(D("-300.00"), "R-3")]


def test_camt052_und_camt054():
    assert one(m.camt053(ENTRIES[:2], kind="052")).format == "camt052"
    st = one(m.camt053(ENTRIES[:2], kind="054"))
    assert st.format == "camt054" and st.closing is None and len(st.rows) == 2


def test_camt_fehler():
    assert key_of(b"<?xml version='1.0'?><Document><CstmrCdtTrfInitn/></Document>") == "imp.err_xml_kind"
    assert key_of(b"<Document><BkToCstmrStmt><Stmt>") == "imp.err_xml"
    bomb = b'<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaa">]><Document>&a;</Document>'
    assert key_of(bomb) == "imp.err_xml"                                   # Dateien mit DTD werden gar nicht erst gelesen
    assert key_of(m.camt053(ENTRIES).replace(b"<Dt>2026-11-03</Dt>", b"<Dt>gestern</Dt>")) == "imp.err_entry"


# --------------------------------------------------------------------------- MT940 / MT942

def test_mt940():
    st = one(m.mt940([("261103", "-84.35", "Einkauf Lebensmittel Muster"), ("261125", "6450", "Lohn November", "LOHN-11")]))
    assert (st.format, st.iban, st.currency) == ("mt940", m.IBAN, "CHF")
    assert (st.opening, st.opening_date, st.closing, st.closing_date) == (D("1000.00"), "2026-11-30", D("7365.65"), "2026-11-30")
    assert [(r.booked_on, r.value_on, r.amount, r.text, r.bank_ref) for r in st.rows] == [
        ("2026-11-03", "2026-11-03", D("-84.35"), "Einkauf Lebensmittel Muster", ""),
        ("2026-11-25", "2026-11-25", D("6450.00"), "Lohn November", "LOHN-11")]


def test_mt940_deutsche_bank_mit_gegliedertem_feld_86():
    text = "\r\n".join([
        "{1:F01BANKDEFFXXXX0000000000}{2:I940BANKDEFFXXXXN}{4:",
        ":20:STARTUMSE", ":25:50050201/1234567890", ":28C:00012/001", ":60F:C261130EUR1500,00",
        ":61:2612011201DR59,99N005NONREF", ":86:105?00Lastschrift?109310?20EREF+E2E-4711?21MREF+M-99?22SVWZ+Kopfhoerer Bestel",
        "?23lung 123?30BANKDEFF?31DE00123?32Elektro Beispiel Gm?33bH",
        ":61:2612021202CR1200,00N051NONREF//B-778", ":86:166?00Gutschrift?20Miete Dezember?32Erika Mustermieterin",
        ":61:2601021231RCR10,00NSTONONREF", ":86:Storno einer Gutschrift",
        ":62F:C261202EUR2630,01", "-}",
        ":20:STARTUMSE", ":25:DE89500502011234567890EUR", ":28C:00013/001", ":60F:D261203EUR5,00",
        ":61:261203C5,NMSCNONREF", ":86:Ausgleich", ":62M:C261203EUR0,00", "-", ""]).encode("latin-1")
    first, second = importers.parse(text)
    assert (first.iban, first.currency, first.opening, first.closing) == ("50050201/1234567890", "EUR", D("1500.00"), D("2630.01"))
    assert [(r.booked_on, r.value_on, r.amount, r.counterparty, r.text) for r in first.rows] == [
        ("2026-12-01", "2026-12-01", D("-59.99"), "Elektro Beispiel GmbH", "Lastschrift · Kopfhoerer Bestellung 123"),
        ("2026-12-02", "2026-12-02", D("1200.00"), "Erika Mustermieterin", "Gutschrift · Miete Dezember"),
        ("2025-12-31", "2026-01-02", D("-10.00"), "", "Storno einer Gutschrift")]          # Jahreswechsel, RC = Belastung
    assert (second.iban, second.opening, second.closing) == (m.IBAN_EUR, D("-5.00"), D("0.00"))
    assert second.rows[0].amount == D("5")


def test_mt942_im_stil_der_raiffeisen():
    data = m.mt942([("-9.95", "Einkauf Dorfladen Musterwil", "03.12.2026, 18:35, Debitkarte Nr. 1234xxxx5678"),
                    ("-249.00", "Zahlung TWINT Muster, Petra;+41000000000", ""),
                    ("-221.91", "Zahlung Gartenbau Beispiel", "Musterweg 1, 9999 Musterwil"),
                    ("75.00", "Gutschrift Max Beispiel", "")])
    st = one(data)
    assert (st.format, st.iban, st.currency, st.opening, st.closing, st.notes) == ("mt942", m.IBAN, "CHF", None, None, [])
    assert [(r.booked_on, r.amount, r.counterparty, r.text) for r in st.rows] == [
        ("2026-12-07", D("-9.95"), "Dorfladen Musterwil", "Einkauf Dorfladen Musterwil · 03.12.2026, 18:35, Debitkarte Nr. 1234xxxx5678"),
        ("2026-12-07", D("-249.00"), "Muster, Petra", "Zahlung TWINT Muster, Petra;+41000000000"),
        ("2026-12-07", D("-221.91"), "Gartenbau Beispiel", "Zahlung Gartenbau Beispiel · Musterweg 1, 9999 Musterwil"),
        ("2026-12-07", D("75.00"), "Max Beispiel", "Gutschrift Max Beispiel")]
    assert one(m.mt942([("-5", "Einkauf A", "")], wrong_sum=True)).notes == ["imp.note_sums"]
    assert "Ä" in one(m.mt942([("-5", "Einkauf Äpfel & Öl", "")])).rows[0].counterparty      # Latin-1 der Bank


def test_mt_fehler():
    assert key_of(b":20:X\r\n:25:CH00\r\n:61:kaputt\r\n") == "imp.err_mt"
    assert key_of(b":20:X\r\n:25:CH00\r\n:60F:Cgestern\r\n") == "imp.err_mt"


# --------------------------------------------------------------------------- CSV

def test_csv_deutsch_mit_vorspann_und_zwei_betragsspalten():
    text = """Kontoauszug;;;
Konto:;CH56 0483 5012 3456 7800 9;;
;;;
Buchungsdatum;Valuta;Buchungstext;Belastung;Gutschrift;Saldo
03.11.2026;03.11.2026;"Einkauf; Lebensmittel Muster";84.35;;915.65
25.11.2026;25.11.2026;Lohn November;;6'450.00;7'365.65
;;Total;84.35;6'450.00;
"""
    st = one(text.encode("utf-8"))
    assert (st.format, st.iban, st.currency) == ("csv", m.IBAN, "")
    assert (st.opening, st.closing) == (D("1000.00"), D("7365.65"))        # aus der Saldo-Spalte
    assert [(r.booked_on, r.value_on, r.amount, r.text) for r in st.rows] == [
        ("2026-11-03", "2026-11-03", D("-84.35"), "Einkauf; Lebensmittel Muster"),
        ("2026-11-25", "2026-11-25", D("6450.00"), "Lohn November")]


def test_csv_englisch_und_andere_schreibweisen():
    st = one(b"Date,Description,Payee,Amount,Currency,Reference\n2026-11-03,Groceries,Sample Store,-84.35,EUR,A1\n"
             b"2026-11-04,Refund,Sample Store,\"1,084.35\",EUR,A2\n")
    assert st.currency == "EUR"
    assert [(r.booked_on, r.amount, r.counterparty, r.text, r.bank_ref) for r in st.rows] == [
        ("2026-11-03", D("-84.35"), "Sample Store", "Groceries", "A1"), ("2026-11-04", D("1084.35"), "Sample Store", "Refund", "A2")]
    st = one("Datum\tBetrag\tEmpfänger\n03/11/2026\t-1.234,50\tMuster\n04.11.26\t12,5-\tMuster\n".encode("cp1252"))
    assert [(r.booked_on, r.amount, r.counterparty) for r in st.rows] == [
        ("2026-11-03", D("-1234.50"), "Muster"), ("2026-11-04", D("-12.5"), "Muster")]


def test_csv_export_mit_iban_und_saldo_je_zeile():
    """Aufbau des CSV-Exports der Raiffeisen: Kontonummer und Saldo stehen in jeder Zeile."""
    text = ("IBAN;Booked At;Text;Credit/Debit Amount;Balance;Valuta Date\n"
            "CH5604835012345678009;2026-11-03 00:00:00.0;Übertrag von Sparkonto;1500;2500;2026-11-03 00:00:00.0\n"
            "CH5604835012345678009;2026-11-03 00:00:00.0;Einkauf TWINT Dorfladen;-60.95;2439.05;2026-11-03 00:00:00.0\n"
            "CH5604835012345678009;2026-11-25 00:00:00.0;Gutschrift Beispiel Arbeitgeber;6450;8889.05;2026-11-25 00:00:00.0\n")
    st = one(text.encode("cp1252"))                                    # die Bank liefert Windows-Zeichen
    assert (st.format, st.iban) == ("csv", m.IBAN)
    assert [(r.booked_on, r.value_on, r.amount, r.text) for r in st.rows] == [
        ("2026-11-03", "2026-11-03", D("1500"), "Übertrag von Sparkonto"),
        ("2026-11-03", "2026-11-03", D("-60.95"), "Einkauf TWINT Dorfladen"),
        ("2026-11-25", "2026-11-25", D("6450"), "Gutschrift Beispiel Arbeitgeber")]
    assert (st.opening, st.opening_date, st.closing, st.closing_date) == (D("1000"), "2026-11-03", D("8889.05"), "2026-11-25")
    # neueste Buchung zuerst geht auch; gehen die Salden nicht auf, bleibt der Vergleich weg
    lines = text.strip().split("\n")
    reverse = one("\n".join([lines[0]] + lines[:0:-1]).encode("cp1252"))
    assert (reverse.opening, reverse.closing) == (D("1000"), D("8889.05"))
    assert one(text.replace("2439.05", "2000").encode("cp1252")).closing is None


def test_csv_fehler_und_unbekanntes():
    assert key_of(b"irgendein Text ohne Tabelle") == "imp.err_csv"
    assert key_of(b"Name;Ort\nMuster;Bern\n") == "imp.err_csv"
    assert key_of(b"Datum;Betrag\n03.11.2026;viel\n") == "imp.err_csv_row"
    assert key_of(b"%PDF-1.7 ...") == "imp.err_pdf_broken"
    assert key_of(b"PK\x03\x04....") == "imp.err_zip"
    assert key_of(b"  \r\n ") == "imp.err_empty"
