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


@pytest.mark.parametrize("pages", [m.SWISSCARD, m.CORNER, m.CORNER_POINTS, m.CORNER_LATER, m.YUH])
def test_aus_dem_pdf_kommt_dasselbe_wie_aus_dem_text(pages):
    """Der ganze Weg: PDF -> Text mit Spalten -> Herausgeber erkennen -> lesen."""
    def shape(statements):
        return [(s.format, s.iban, s.currency, s.opening, s.closing, s.notes,
                 [(r.booked_on, r.value_on, r.amount, r.counterparty, r.text, r.bank_ref) for r in s.rows]) for s in statements]
    assert shape(importers.parse(m.pdf(pages), "auszug.pdf")) == shape(pdf.parse_text(text_of(pages)))


def test_swisscard():
    st, = pdf.parse_text(text_of(m.SWISSCARD))
    assert (st.format, st.iban, st.currency) == ("pdf_swisscard", "10010000123", "CHF")
    assert (st.date_from, st.date_to, st.closing_date) == ("2025-08-05", "2025-09-04", "2025-09-04")
    assert (st.opening, st.closing, st.notes) == (D("-250.00"), D("-1209.10"), [])        # Schuld auf der Karte ist negativ
    assert rows(st) == [
        ("2025-08-27", D("250.00"), ""),                                                   # die Zahlung hebt das Kartenkonto
        ("2025-08-11", D("-1.00"), "DORFLADEN-10001 PARKING MUSTERWIL"),
        ("2025-08-20", D("-132.80"), "DORFLADEN-1000 MUSTERWIL"),
        ("2025-08-30", D("-95.20"), "FREIZEITPARK GMBH"),
        ("2025-08-07", D("-880.40"), "GÄRTNEREI GRÜN AG"),
        ("2025-08-10", D("-38.60"), "BÄCKEREI-KONDITOREI KR"),                              # zweite Seite, nach dem Übertrag
        ("2025-08-13", D("-79.90"), "SCHUHHAUS BEISPIEL / 100"),
        ("2025-08-14", D("79.90"), "SCHUHHAUS BEISPIEL / 100"),                             # Gutschrift (CR)
        ("2025-09-03", D("-61.10"), "LADEN MUSTERWIL")]
    assert st.rows[3].text == ("FREIZEITPARK GMBH, BEISPIELSTADT · EUR 100.00, Kurs: 0.928780, 30.08.2025 / "
                               "Betrag in CHF beinhaltet 2.5% Bearbeitungszuschlag")       # Kurs steht beim Kauf
    assert st.opening + sum(r.amount for r in st.rows) == st.closing
    # Zwischensummen, Kartenzeilen und der Übertrag sind keine Buchungen; eine fehlende Zeile fällt auf
    assert not [r for r in st.rows if "Total" in r.text or "Übertrag" in r.text or "Zwischentotal" in r.text]
    broken = [[line for line in page if "GÄRTNEREI" not in line] for page in m.SWISSCARD]
    assert pdf.parse_text(text_of(broken))[0].notes == ["imp.note_pdf_total"]


def test_cornercard():
    st, = pdf.parse_text(text_of(m.CORNER))
    assert (st.format, st.iban, st.currency) == ("pdf_corner", "0900000001", "CHF")
    assert (st.date_from, st.date_to, st.opening, st.closing, st.notes) == ("2026-08-12", "2026-09-11", D("-1420.00"), D("-428.15"), [])
    assert rows(st) == [
        ("2026-08-29", D("1420.00"), "Ihre Zahlung"),                                       # Spalte «Gutschriften»
        ("2026-08-24", D("-60.00"), "Jahresbeitrag"),
        ("2026-09-11", D("-82.40"), "Elektro Beispiel AG"),      # Rate eines Kaufs vom 07.06.: zählt zum Auszug, in dem sie belastet wird
        ("2026-09-02", D("-310.75"), "BUCHHANDLUNG LESEZEICHEN MUSTERSTADT CH"),
        ("2026-09-03", D("25.00"), "Erstattung Buchhandlung")]
    assert "Fixer Teilbetrag 3/6 (Elektro Beispiel AG)" in st.rows[2].text and "(vom 07.06.)" in st.rows[2].text
    assert "Zinsanteil (CHF 3.10)" in st.rows[2].text
    assert st.opening + sum(r.amount for r in st.rows) == st.closing

    # Nach einer Texterkennung können die Spalten verrutschen: Dann entscheidet das Wort, solange die Summen aufgehen
    shifted = [[line.replace(" " * 30 + "1'420.00", "   1'420.00") if "Ihre Zahlung" in line else
                line.replace(" " * 20 + "25.00", "   25.00") if "Erstattung" in line else line for line in m.CORNER[0]]]
    again, = pdf.parse_text(text_of(shifted))
    assert again.notes == [] and rows(again) == rows(st)
    # … und wenn auch das nicht aufgeht, gibt es einen Hinweis statt stiller Fehler
    wrong = [[line.replace("453.15", "999.99") for line in m.CORNER[0]]]
    assert pdf.parse_text(text_of(wrong))[0].notes == ["imp.note_pdf_total"]
    # Jahreswechsel: Ein Auszug vom Januar mit einer Buchung im Dezember
    january = [[line.replace("11. September 2026", "9. Januar 2027").replace("29.08 ", "29.12 ").replace("12.08 ", "12.12 ")
                for line in m.CORNER[0]]]
    assert pdf.parse_text(text_of(january))[0].rows[0].booked_on == "2026-12-29"


def test_cornercard_mit_bonuspunkten():
    """Auszüge bis 2025 führen eine dritte Spalte «Bonuspunkte»: Sie ist kein Betrag, sagt aber, auf welcher Seite er steht."""
    st, = pdf.parse_text(text_of(m.CORNER_POINTS))
    assert (st.format, st.iban, st.currency, st.notes) == ("pdf_corner", "0900000001", "CHF", [])
    assert (st.date_from, st.date_to, st.opening, st.closing) == ("2024-12-09", "2025-01-08", D("-2000.00"), D("-2233.20"))
    assert rows(st) == [
        ("2024-12-29", D("600.00"), "Ihre Zahlung"),                                        # Spalte «Gutschriften», ohne Punkte
        ("2025-01-08", D("-19.45"), "Sollzinsen auf dem offenen Saldo"),                    # weit links: Belastung
        ("2025-01-08", D("0.05"), "Rundung"),
        ("2024-12-12", D("-37.00"), "CAFE BEISPIEL , MUSTERWIL"),                           # 37.00, nicht die 7.40 Punkte
        ("2024-12-16", D("-96.50"), "DORFLADEN-1000 MUSTERWIL , MUSTERWIL AG"),
        ("2024-12-19", D("-72.00"), "SPIELBANK MUSTER , MUSTERSTADT"),                      # Kauf ohne Punkte
        ("2024-12-27", D("-900.00"), "REISEBUERO FERNWEH (SCHWEIZ) , MUSTERSTADT"),
        ("2025-01-06", D("400.00"), "REISEBUERO FERNWEH (SCHWEIZ) , MUSTERSTADT"),          # negative Punkte: Rückerstattung
        ("2025-01-05", D("-108.30"), "ONLINESHOP.COM , ONLINESHOP.COM , GROSSBRITANNIEN")]  # nach rechts geschoben, aber mit Punkten
    assert st.rows[-1].text.endswith("120.00 US Dollar · Umrechnungskurs: 06.01 zu 0.8850 + 2,00 % · Fremdwährungs-Bearbeitungsspesen")
    assert -sum(r.amount for r in st.rows if r.amount < 0) == D("1233.25") and st.opening + sum(r.amount for r in st.rows) == st.closing

    # ein Kauf ohne Punkte, dessen Betrag nach rechts gerutscht ist: Die Spalte sagt «Gutschrift», das Wort hilft nicht –
    # die Summen des Auszugs lassen nur eine Verteilung zu
    def moved(line):
        return m._at("19.12    SPIELBANK MUSTER , MUSTERSTADT", ("72.00", 124)) if "SPIELBANK" in line else line
    again, = pdf.parse_text(text_of([[moved(line) for line in page] for page in m.CORNER_POINTS]))
    assert again.notes == [] and rows(again) == rows(st)
    # stimmen die Summen des Auszugs nicht, gibt es den Hinweis
    wrong = [[line.replace("1'233.25", "1'999.99") for line in page] for page in m.CORNER_POINTS]
    assert pdf.parse_text(text_of(wrong))[0].notes == ["imp.note_pdf_total"]
    # ohne die dritte Spalte bleibt eine zweite Zahl am Zeilenende Teil des Texts
    plain, = pdf.parse_text(text_of([[line.replace("  25.00", "  12.50   25.00") if "Erstattung" in line else line
                                      for line in m.CORNER[0]]]))
    assert plain.rows[-1].amount == D("25.00") and plain.notes == []


def test_yuh_je_waehrung_ein_auszug():
    chf, eur = pdf.parse_text(text_of(m.YUH))                 # der Abschnitt in USD hat keine Buchungen und fällt weg
    assert (chf.format, chf.iban, chf.currency, eur.currency) == ("pdf_yuh", m.IBAN, "CHF", "EUR")
    assert (chf.date_from, chf.date_to) == ("2026-11-01", "2026-11-30")
    assert [(r.booked_on, r.value_on, r.amount, r.counterparty, r.bank_ref) for r in chf.rows] == [
        ("2026-11-05", "2026-11-05", D("1250.00"), "Elektro Beispiel AG", "1000000001"),     # Gutschrift: Der Saldo steigt
        ("2026-11-09", "2026-11-07", D("200.00"), "", "1000000002"),
        ("2026-11-09", "2026-11-09", D("-2900.00"), "Elektro Beispiel AG", "1000000003")]   # Belastung: Der Saldo fällt
    assert chf.rows[0].text == "Zahlung von · Elektro Beispiel AG · Musterstrasse, 60 · 8000 Musterstadt · CH0000000000000000001"
    # Der Endsaldo des Auszugs (1'350.00) schliesst das Sparguthaben ein; verglichen wird das Zahlungskonto
    assert (chf.opening, chf.closing, chf.notes) == (D("1800.00"), D("350.00"), ["imp.note_yuh_savings"])
    assert (eur.opening, eur.closing, eur.notes) == (D("50.00"), D("170.00"), [])
    assert rows(eur) == [("2026-11-30", D("120.00"), "Max und Petra Muster")]
    assert "Geschäftsbedingungen" not in " ".join(r.text for r in chf.rows + eur.rows)     # Fusszeilen gehören zu keiner Buchung


def test_cornercard_mit_raten_und_zweizeiligen_buchungen():
    """Neuere Auszüge mit «Buy Now Pay Later»: Raten, eine mit der Karte bezahlte QR-Rechnung, ein Zuschlag im Ausland."""
    st, = pdf.parse_text(text_of(m.CORNER_LATER))
    assert (st.date_from, st.date_to, st.opening, st.closing, st.notes) == ("2026-06-08", "2026-07-08", D("-1500.00"), D("-1021.67"), [])
    assert rows(st) == [
        ("2026-06-25", D("1500.00"), "Ihre Zahlung"),
        ("2026-07-08", D("0.03"), "Rundung"),
        ("2026-07-08", D("-205.50"), "ELEKTRO BEISPIEL AG"),          # Rate: Belastung, auch wenn der Betrag nach rechts rutscht
        ("2026-07-08", D("-70.00"), "MOEBELHAUS MUSTER"),
        ("2026-06-12", D("-64.00"), "BUCHHANDLUNG LESEZEICHEN , MUSTERSTADT"),
        ("2026-06-15", D("-607.20"), "QR - VELOLADEN BEISPIEL"),      # zwei Zeilen: der Betrag steht unten, hinter der Gebühr im Text
        ("2026-06-20", D("-30.60"), "APP*ONLINEDIENST , MUSTERSTADT , GROSSBRITANNIEN"),      # unten: Gebühr, Betrag, Punkte
        ("2026-06-25", D("-45.10"), "ONLINESHOP.COM , ONLINESHOP.COM , USA"),
        ("2026-06-28", D("-6.50"), "KIOSK , MUSTERWIL"),              # 6.50, nicht die 1.30 Punkte – auch wenn beide weit links stehen
        ("2026-06-30", D("7.20"), "Storno Gebühr QR")]
    by = {r.counterparty: r.text for r in st.rows}
    assert by["QR - VELOLADEN BEISPIEL"] == "QR - VELOLADEN BEISPIEL · Betrag QR 600,00 CHF, Gebühr (1,20%) 7.20"
    assert by["APP*ONLINEDIENST , MUSTERSTADT , GROSSBRITANNIEN"].endswith("Gebühr für CHF-Transaktionen im Ausland 30,00 CHF, 2,00% 0.60")
    # «12.10 US Dollar» unter dem Kauf ist eingerückt: kein Datum einer neuen Buchung, sondern Teil des Texts
    assert by["ONLINESHOP.COM , ONLINESHOP.COM , USA"].endswith("12.10 US Dollar · Umrechnungskurs: 26.06 zu 0.8850 + 2,00 % · Fremdwährungs-Bearbeitungsspesen")
    assert "Fixer Teilbetrag 1/6 (ELEKTRO BEISPIEL AG)" in st.rows[2].text and "(vom 10.05.)" in st.rows[2].text
    assert st.opening + sum(r.amount for r in st.rows) == st.closing
    # fehlt die untere Zeile einer zweizeiligen Buchung, fällt das an den Summen auf
    broken = [[line for line in page if "Betrag QR 600,00" not in line] for page in m.CORNER_LATER]
    assert pdf.parse_text(text_of(broken))[0].notes == ["imp.note_pdf_total"]


def locked(data, user_password="", algorithm="AES-256"):
    """Dasselbe PDF, verschlüsselt: gegen Ändern gesperrt (ohne Passwort zu öffnen) oder mit Passwort."""
    import io

    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(data)))
    writer.encrypt(user_password=user_password, owner_password="nur-die-bank", algorithm=algorithm)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize("algorithm", ["AES-256", "AES-128", "RC4-128"])
def test_gesperrtes_pdf_ohne_passwort(algorithm):
    """Banken sperren Auszüge gegen Ändern: verschlüsselt, aber ohne Passwort zu öffnen. Gelesen wird wie sonst."""
    plain = importers.parse(m.pdf(m.CORNER_POINTS), "auszug.pdf")[0]
    st, = importers.parse(locked(m.pdf(m.CORNER_POINTS), algorithm=algorithm), "auszug.pdf")
    assert (st.format, st.notes, rows(st)) == (plain.format, [], rows(plain)) and len(st.rows) == 9


def test_pdf_mit_passwort_oder_ohne_das_paket(monkeypatch):
    with pytest.raises(ParseError) as info:
        importers.parse(locked(m.pdf(m.CORNER), user_password="geheim"), "auszug.pdf")
    assert info.value.key == "imp.err_pdf_locked"
    # fehlt das Paket fürs Entschlüsseln, steht das da – und nicht die Meldung der Bibliothek
    import pypdf
    from pypdf.errors import DependencyError

    def no_crypto(self, password):
        raise DependencyError("cryptography>=3.1 is required for AES algorithm")
    monkeypatch.setattr(pypdf.PdfReader, "decrypt", no_crypto)
    with pytest.raises(ParseError) as info:
        importers.parse(locked(m.pdf(m.CORNER)), "auszug.pdf")
    assert info.value.key == "imp.err_pdf_crypto"


def test_pdf_die_nicht_gehen():
    def key(data):
        with pytest.raises(ParseError) as info:
            importers.parse(data, "x.pdf")
        return info.value.key

    assert key(m.pdf([["Kontoauszug der Beispielbank", "01.11.2026  Einkauf  12.00"]])) == "imp.err_pdf_unknown"
    assert key(m.pdf([[]])) == "imp.err_pdf_no_text"               # ein Scan ohne Texterkennung
    assert key(b"%PDF-1.4 kaputt") == "imp.err_pdf_broken"
    assert key(m.pdf([["Cornèr Bank AG, BonusCard", "Rechnungseinheit: 0900000001  CHF"]])) == "imp.err_pdf_unknown"   # ohne Datum
