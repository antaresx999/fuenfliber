"""Etappe E5: Auszüge als PDF – an erfundenen Auszügen im Aufbau von Swisscard, Cornèrcard und Yuh."""
from decimal import Decimal as D

import pytest

from app import importers
from app.importers import ParseError, pdf

from . import musterdateien as m


def text_of(pages):
    return ["\n".join(lines) for lines in pages]


def rows(st):
    return [(r.booked_on, r.amount, r.counterparty) for r in st.rows]


@pytest.mark.parametrize("pages", [m.SWISSCARD, m.CORNER, m.YUH])
def test_aus_dem_pdf_kommt_dasselbe_wie_aus_dem_text(pages):
    """Der ganze Weg: PDF -> Text mit Spalten -> Herausgeber erkennen -> lesen."""
    def shape(statements):
        return [(s.format, s.iban, s.currency, s.opening, s.closing, s.notes,
                 [(r.booked_on, r.value_on, r.amount, r.counterparty, r.text, r.bank_ref) for r in s.rows]) for s in statements]
    assert shape(importers.parse(m.pdf(pages), "auszug.pdf")) == shape(pdf.parse_text(text_of(pages)))


def test_swisscard():
    st, = pdf.parse_text(text_of(m.SWISSCARD))
    assert (st.format, st.iban, st.currency) == ("pdf_swisscard", "10010000123", "CHF")
    assert (st.date_from, st.date_to, st.closing_date) == ("2025-09-04", "2025-10-03", "2025-10-03")
    assert (st.opening, st.closing, st.notes) == (D("-300.00"), D("-1413.90"), [])        # Schuld auf der Karte ist negativ
    assert rows(st) == [
        ("2025-09-26", D("300.00"), ""),                                                   # die Zahlung hebt das Kartenkonto
        ("2025-09-10", D("-0.50"), "DORFLADEN-13537 PARKING MUSTERWIL"),
        ("2025-09-19", D("-147.25"), "DORFLADEN-2442 MUSTERWIL"),
        ("2025-09-29", D("-142.40"), "FREIZEITPARK GMBH"),
        ("2025-09-06", D("-1024.55"), "GÄRTNEREI GRÜN AG"),
        ("2025-09-09", D("-45.90"), "BÄCKEREI-KONDITOREI KR"),                              # zweite Seite, nach dem Übertrag
        ("2025-09-12", D("-100.15"), "SCHUHHAUS BEISPIEL / 367"),
        ("2025-09-13", D("100.15"), "SCHUHHAUS BEISPIEL / 367"),                            # Gutschrift (CR)
        ("2025-10-02", D("-53.30"), "LADEN MUSTERWIL")]
    assert st.rows[3].text == ("FREIZEITPARK GMBH, BEISPIELSTADT · EUR 146.00, Kurs: 0.951625, 29.09.2025 / "
                               "Betrag in CHF beinhaltet 2.5% Bearbeitungszuschlag")       # Kurs steht beim Kauf
    assert st.opening + sum(r.amount for r in st.rows) == st.closing
    # Zwischensummen, Kartenzeilen und der Übertrag sind keine Buchungen; eine fehlende Zeile fällt auf
    assert not [r for r in st.rows if "Total" in r.text or "Übertrag" in r.text or "Zwischentotal" in r.text]
    broken = [[line for line in page if "GÄRTNEREI" not in line] for page in m.SWISSCARD]
    assert pdf.parse_text(text_of(broken))[0].notes == ["imp.note_pdf_total"]


def test_cornercard():
    st, = pdf.parse_text(text_of(m.CORNER))
    assert (st.format, st.iban, st.currency) == ("pdf_corner", "0900000001", "CHF")
    assert (st.date_from, st.date_to, st.opening, st.closing, st.notes) == ("2026-08-10", "2026-09-09", D("-1731.50"), D("-592.10"), [])
    assert rows(st) == [
        ("2026-08-31", D("1731.50"), "Ihre Zahlung"),                                       # Spalte «Gutschriften»
        ("2026-08-25", D("-48.00"), "Jahresbeitrag"),
        ("2026-09-09", D("-68.95"), "Elektro Beispiel AG"),      # Rate eines Kaufs vom 08.06.: zählt zum Auszug, in dem sie belastet wird
        ("2026-09-02", D("-495.15"), "BUCHHANDLUNG LESEZEICHEN MUSTERSTADT CH"),
        ("2026-09-03", D("20.00"), "Erstattung Buchhandlung")]
    assert "Fixer Teilbetrag 3/6 (Elektro Beispiel AG)" in st.rows[2].text and "(vom 08.06.)" in st.rows[2].text
    assert "Zinsanteil (CHF 2.20)" in st.rows[2].text
    assert st.opening + sum(r.amount for r in st.rows) == st.closing

    # Nach einer Texterkennung können die Spalten verrutschen: Dann entscheidet das Wort, solange die Summen aufgehen
    shifted = [[line.replace(" " * 30 + "1'731.50", "   1'731.50") if "Ihre Zahlung" in line else
                line.replace(" " * 20 + "20.00", "   20.00") if "Erstattung" in line else line for line in m.CORNER[0]]]
    again, = pdf.parse_text(text_of(shifted))
    assert again.notes == [] and rows(again) == rows(st)
    # … und wenn auch das nicht aufgeht, gibt es einen Hinweis statt stiller Fehler
    wrong = [[line.replace("612.10", "999.99") for line in m.CORNER[0]]]
    assert pdf.parse_text(text_of(wrong))[0].notes == ["imp.note_pdf_total"]
    # Jahreswechsel: Ein Auszug vom Januar mit einer Buchung im Dezember
    january = [[line.replace("9. September 2026", "9. Januar 2027").replace("31.08 ", "31.12 ").replace("10.08 ", "10.12 ")
                for line in m.CORNER[0]]]
    assert pdf.parse_text(text_of(january))[0].rows[0].booked_on == "2026-12-31"


def test_yuh_je_waehrung_ein_auszug():
    chf, eur = pdf.parse_text(text_of(m.YUH))                 # der Abschnitt in USD hat keine Buchungen und fällt weg
    assert (chf.format, chf.iban, chf.currency, eur.currency) == ("pdf_yuh", m.IBAN, "CHF", "EUR")
    assert (chf.date_from, chf.date_to) == ("2026-11-01", "2026-11-30")
    assert [(r.booked_on, r.value_on, r.amount, r.counterparty, r.bank_ref) for r in chf.rows] == [
        ("2026-11-05", "2026-11-05", D("2061.00"), "Elektro Beispiel AG", "1208040699"),     # Gutschrift: Der Saldo steigt
        ("2026-11-09", "2026-11-07", D("300.00"), "", "1209530060"),
        ("2026-11-09", "2026-11-09", D("-4099.00"), "Elektro Beispiel AG", "1210051982")]   # Belastung: Der Saldo fällt
    assert chf.rows[0].text == "Zahlung von · Elektro Beispiel AG · Musterstrasse, 60 · 8000 Musterstadt · CH0000000000000000001"
    # Der Endsaldo des Auszugs (1'711.10) schliesst das Sparguthaben ein; verglichen wird das Zahlungskonto
    assert (chf.opening, chf.closing, chf.notes) == (D("1949.10"), D("211.10"), ["imp.note_yuh_savings"])
    assert (eur.opening, eur.closing, eur.notes) == (D("43.94"), D("420.94"), [])
    assert rows(eur) == [("2026-11-30", D("377.00"), "Max und Petra Muster")]
    assert "Geschäftsbedingungen" not in " ".join(r.text for r in chf.rows + eur.rows)     # Fusszeilen gehören zu keiner Buchung


def test_pdf_die_nicht_gehen():
    def key(data):
        with pytest.raises(ParseError) as info:
            importers.parse(data, "x.pdf")
        return info.value.key

    assert key(m.pdf([["Kontoauszug der Beispielbank", "01.11.2026  Einkauf  12.00"]])) == "imp.err_pdf_unknown"
    assert key(m.pdf([[]])) == "imp.err_pdf_no_text"               # ein Scan ohne Texterkennung
    assert key(b"%PDF-1.4 kaputt") == "imp.err_pdf_broken"
    assert key(m.pdf([["Cornèr Bank AG, BonusCard", "Rechnungseinheit: 0900000001  CHF"]])) == "imp.err_pdf_unknown"   # ohne Datum
