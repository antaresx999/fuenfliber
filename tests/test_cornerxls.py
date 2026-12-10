"""Cornèrcard / BonusCard: der Export der Transaktionen als Excel-Datei."""
from datetime import date
from decimal import Decimal as D

import pytest

from app import db, importers
from app.importers import ParseError, cornerxls

from . import musterdateien as m
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, balance
from .test_import import confirm, counts, upload
from .test_unterkonten import imports_of, tx_of

pytestmark = pytest.mark.usefixtures("clean")


def key_of(data):
    with pytest.raises(ParseError) as info:
        importers.parse(data, "transactions.xls")
    return info.value.key


def test_excel_lesen():
    st, = importers.parse(m.corner_xls(m.CORNER_XLS), "transactions.xls")
    assert (st.format, st.currency, st.iban, st.opening, st.closing, st.notes) == ("xls_corner", "CHF", "", None, None, ["imp.note_xls_corner"])
    assert (st.date_from, st.date_to) == ("2026-02-02", "2026-02-28")
    # aufsteigend nach Datum; das Vorzeichen ist gedreht: Käufe mindern das Kartenkonto, die Zahlung hebt es
    assert [(r.booked_on, r.amount, r.counterparty, r.text) for r in st.rows] == [
        ("2026-02-02", D("-60.00"), "Jahresbeitrag", ""),
        ("2026-02-03", D("-64.10"), "BUCHHANDLUNG LESEZEICHEN", "**0000"),
        ("2026-02-09", D("7.20"), "Storno Gebühr für QR", "**0000"),
        ("2026-02-12", D("-4.50"), "CAFE BEISPIEL", "**0000"),
        ("2026-02-12", D("-4.50"), "CAFE BEISPIEL", "**0000"),
        ("2026-02-14", D("-607.20"), "QR - VELOLADEN BEISPIEL", "**0000"),
        ("2026-02-20", D("350.00"), "Ihre Zahlung", ""),
        ("2026-02-28", D("0.04"), "Rundung", "")]
    # zwei gleiche Zeilen am selben Tag bleiben zwei: gleiches Merkmal, fortlaufend gezählt
    first, second = st.rows[3].bank_ref, st.rows[4].bank_ref
    assert first[:-1] == second[:-1] and {first[-2:], second[-2:]} == {"-1", "-2"}
    refs = [r.bank_ref for r in st.rows]
    assert len(set(refs)) == len(refs) and all(ref.startswith("cx") and len(ref) <= 35 for ref in refs)

    # was noch nicht verarbeitet ist, fällt weg – mit Hinweis; ein Datum als Excel-Datum und eine zweite Währung gehen auch
    more = [("05/03/2026", "TANKSTELLE MUSTER", "**0000", 80.00, "Reservierte Transaktion"),
            (date(2026, 3, 4), "HOTEL BEISPIEL", "**0000", 120.50, m.DONE, "EUR"),
            ("03/03/2026", "KIOSK", "**0000", 0.1 + 0.2)] + m.CORNER_XLS
    chf, eur = importers.parse(m.corner_xls(more), "transactions.xls")
    assert (chf.currency, len(chf.rows), chf.notes) == ("CHF", 9, ["imp.note_xls_corner", "imp.note_xls_pending"])
    assert chf.rows[-1].amount == D("-0.30") and not any("TANKSTELLE" in r.counterparty for r in chf.rows)
    assert [(r.booked_on, r.amount, r.counterparty) for r in eur.rows] == [("2026-03-04", D("-120.50"), "HOTEL BEISPIEL")]
    # die Spalten heissen in jeder Sprache der Bank anders; ohne Status zählt jede Zeile
    english = m.corner_xls([("01/03/2026", "BOOKSHOP EXAMPLE", "**0000", 11.85)], head=["Date", "Description", "Card", "Currency", "Amount", "x"])
    assert [(r.booked_on, r.amount) for r in importers.parse(english, "t.xls")[0].rows] == [("2026-03-01", D("-11.85"))]


def test_excel_das_nicht_geht():
    assert key_of(cornerxls.MAGIC + b"kaputt" * 50) == "imp.err_xls_broken"
    assert key_of(m.corner_xls([("01/03/2026", "x", "", 1.0)], head=["A", "B", "C", "D", "E", "F"])) == "imp.err_xls_unknown"
    assert key_of(m.corner_xls([])) == "imp.err_xls_unknown"
    assert key_of(m.corner_xls([("05/03/2026", "TANKSTELLE", "**0000", 80.00, "Reservierte Transaktion")])) == "imp.err_xls_pending"
    assert key_of(m.corner_xls([("05/03/2026", "x", "", "viel")])) == "imp.err_csv_row"
    assert key_of(m.corner_xls([("05/03/2026", "x", "", 1.0, m.DONE, "XXX")])) == "imp.err_csv_row"
    assert key_of(b"PK\x03\x04 neues Excel-Format") == "imp.err_zip"


def test_excel_einlesen_und_spaeter_noch_einmal(admin):
    karte = add_account(admin, "BonusCard Visa", kind="card")
    add_account(admin, "Lohnkonto")
    upload(admin, ("transactions.xls", m.corner_xls(m.CORNER_XLS)))
    imp, = imports_of("transactions.xls")
    # die Datei nennt kein Konto: Es findet sich über den Namen der Bank im Namen des Kontos
    assert (imp["account_id"], imp["currency"]) == (karte, "CHF") and counts(imp["id"]) == {"new": 8}
    html = admin.get("/import/{}".format(imp["id"])).text
    assert "Excel · Cornèrcard" in html and "nennt keinen Saldo" in html
    confirm(admin, imp["id"])
    assert balance(karte) == -(6000 + 6410 - 720 + 450 + 450 + 60720 - 35000 - 4) and len(tx_of(karte)) == 8
    # der nächste Export enthält alles wieder, dazu einen dritten Kaffee am selben Tag und einen neuen Kauf
    later = [("02/03/2026", "DORFLADEN MUSTERWIL", "**0000", 21.45), ("12/02/2026", "CAFE BEISPIEL", "**0000", 4.50)] + m.CORNER_XLS
    upload(admin, ("transactions(1).xls", m.corner_xls(later)))
    again, = imports_of("transactions(1).xls")
    assert again["account_id"] == karte and counts(again["id"]) == {"duplicate": 8, "new": 2}
    admin.post("/import/alle", data={"csrf": admin.csrf})
    assert len(tx_of(karte)) == 10 and sum(1 for r in tx_of(karte) if r["counterparty"] == "CAFE BEISPIEL") == 3


def test_excel_ohne_eindeutiges_konto(admin):
    add_account(admin, "Cornèrcard Anna", kind="card")
    add_account(admin, "Cornèrcard Ben", kind="card")
    upload(admin, ("transactions.xls", m.corner_xls(m.CORNER_XLS[:2])))
    assert [i["account_id"] for i in imports_of("transactions.xls")] == [None]
    # das Institut zählt wie der Name; ein Konto in anderer Währung passt nicht
    with db.get() as conn:
        conn.execute("DELETE FROM accounts")
    euro = add_account(admin, "Kreditkarte Euro", kind="card", currency="EUR", institution="Cornèr Bank")
    franken = add_account(admin, "Kreditkarte", kind="card", parent_id=str(euro))
    upload(admin, ("transactions(2).xls", m.corner_xls(m.CORNER_XLS[:2])))
    assert [i["account_id"] for i in imports_of("transactions(2).xls")] == [franken]


def test_excel_und_pdf_derselben_buchung(admin):
    """Auszug als PDF und Export als Excel nennen dieselbe Buchung: Es gibt eine Rückfrage, keine Dublette."""
    karte = add_account(admin, "BonusCard", kind="card", iban="0900000001")
    upload(admin, ("auszug.pdf", m.pdf(m.CORNER)))
    confirm(admin, imports_of("auszug.pdf")[0]["id"])
    assert len(tx_of(karte)) == 5
    export = [("05/09/2026", "DORFLADEN MUSTERWIL", "**0000", 17.65),
              ("02/09/2026", "BUCHHANDLUNG LESEZEICHEN", "**0000", 310.75),
              ("29/08/2026", "Ihre Zahlung", "", -1420.00)]
    upload(admin, ("transactions.xls", m.corner_xls(export)))
    imp, = imports_of("transactions.xls")
    assert imp["account_id"] == karte and counts(imp["id"]) == {"possible": 2, "new": 1}
    confirm(admin, imp["id"])
    assert len(tx_of(karte)) == 6 and counts(imp["id"]) == {"skipped": 2, "imported": 1}
