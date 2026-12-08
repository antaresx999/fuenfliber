"""Unterkonten, der Export von Yuh als CSV und der Saldoabgleich."""
import re
from decimal import Decimal as D

import pytest

from app import db, importers, wealth
from app.importers import yuhcsv

from . import musterdateien as m
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, balance, raw_account
from .test_import import confirm, counts, import_id, upload
from .test_vermoegen import user_of

pytestmark = pytest.mark.usefixtures("clean")


def edit(c, account_id, expect=303, **data):
    acc = raw_account(account_id)
    form = {"csrf": c.csrf, "name": acc["name"], "kind": acc["kind"], "currency": acc["currency"], "iban": acc["iban"],
            "institution": acc["institution"], "holder": acc["holder"], "sharing": "private" if acc["private"] else "shared",
            "parent_id": str(acc["parent_id"] or "")}
    form.update(data)
    r = c.post("/haushalt/konten/{}/bearbeiten".format(account_id), data=form, follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def viewers(account_id):
    with db.get() as conn:
        return {r[0] for r in conn.execute("SELECT u.username FROM account_users au JOIN users u ON u.id=au.user_id "
                                           "WHERE au.account_id=?", (account_id,))}


# --------------------------------------------------------------------------- #
# Unterkonten
# --------------------------------------------------------------------------- #

def test_unterkonto_uebernimmt_vom_hauptkonto(admin, make_user):
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9)])
    other = add_account(admin, "Zweitkonto")
    head = add_account(admin, "Yuh", iban=m.IBAN, institution="Yuh", holder="Anna Muster", opening_balance="1000")
    # die eigenen Angaben eines Unterkontos zählen nicht: Institut, IBAN, Eigentümer kommen vom Hauptkonto
    sub = add_account(admin, "Yuh EUR", currency="EUR", parent_id=str(head), iban="XX00", holder="Jemand", opening_balance="100")
    row = raw_account(sub)
    assert (row["parent_id"], row["iban"], row["institution"], row["holder"], row["private"]) == (head, m.IBAN, "Yuh", "Anna Muster", 0)
    # nur eine Ebene: kein Unterkonto unter einem Unterkonto, und wer Unterkonten hat, wird selbst keines
    r = admin.post("/haushalt/konten/neu", data={"csrf": admin.csrf, "name": "Tiefer", "kind": "bank", "currency": "CHF",
                                                 "parent_id": str(sub)})
    assert r.status_code == 400 and "kann kein Hauptkonto sein" in r.text
    assert "kann kein Hauptkonto sein" in edit(admin, head, expect=400, parent_id=str(other)).text
    assert "kann kein Hauptkonto sein" in edit(admin, sub, expect=400, parent_id=str(sub)).text
    assert 'name="parent_id"' not in admin.get("/haushalt/konten/{}/bearbeiten".format(head)).text
    form = admin.get("/haushalt/konten/neu?unter={}".format(head)).text
    assert '<option value="{}" selected>Yuh (CHF)</option>'.format(head) in form and "Unterkonto von" in form
    assert '<option value="{}"'.format(sub) not in form

    # Liste: das Unterkonto gleich unter dem Hauptkonto, dort die Summe in der Leitwährung (100 EUR = 90 CHF)
    html = admin.get("/haushalt").text
    assert html.index(">Yuh</a>") < html.index(">Yuh EUR</a>") < html.index(">Zweitkonto</a>")
    assert re.search(r'<tr class=" sub-row">\s*<td><a class="row-link" href="/haushalt/konten/{}">'.format(sub), html)
    assert "mit Unterkonten 1’090.00" in html
    page = admin.get("/haushalt/konten/{}".format(head)).text
    assert "Unterkonten:" in page and 'href="/haushalt/konten/{}">Yuh EUR</a>'.format(sub) in page and "EUR 100.00" in page
    assert '<a href="/haushalt/konten/{}">Yuh</a> ›'.format(head) in admin.get("/haushalt/konten/{}".format(sub)).text
    # auf der Übersicht steht das Hauptkonto für seine Unterkonten
    me = user_of("admin")
    with db.get() as conn:
        rows = wealth.by_holder(conn, me)
    assert (rows[0]["holder"], rows[0]["accounts"], rows[0]["total"]) == ("Anna Muster", ["Yuh"], 109000)

    # was am Hauptkonto ändert, geht an die Unterkonten weiter – auch «privat»
    anna = make_user("annaunter", {"haushalt": 2})
    edit(admin, head, holder="Ben Muster", iban="CH00 1111", sharing="private", owners=[str(user_of("annaunter")["id"])])
    row = raw_account(sub)
    assert (row["holder"], row["iban"], row["private"]) == ("Ben Muster", "CH00 1111", 1)
    assert viewers(sub) == viewers(head) == {"admin", "annaunter"}
    ben = make_user("benunter", {"haushalt": 2})
    assert "Yuh" not in ben.get("/haushalt").text and ben.get("/haushalt/konten/{}".format(sub)).status_code == 404
    assert "Yuh EUR" in anna.get("/haushalt").text
    # wer das Hauptkonto nicht sieht, hängt nichts darunter
    r = ben.post("/haushalt/konten/neu", data={"csrf": ben.csrf, "name": "Fremd", "kind": "bank", "currency": "CHF",
                                               "parent_id": str(head)})
    assert r.status_code == 400
    # das Unterkonto lösen: Es wird eigenständig und behält, was es hatte; danach gelten seine eigenen Angaben
    edit(admin, sub, parent_id="", holder="Carla", sharing="shared")
    row = raw_account(sub)
    assert (row["parent_id"], row["holder"], row["private"]) == (None, "Carla", 0) and viewers(sub) == set()
    # wieder anhängen, dann das Hauptkonto löschen: Das Unterkonto bleibt als eigenständiges Konto
    edit(admin, sub, parent_id=str(head))
    assert raw_account(sub)["parent_id"] == head and raw_account(sub)["private"] == 1
    admin.post("/haushalt/konten/{}/bearbeiten".format(head), data={"csrf": admin.csrf, "action": "delete"})
    assert raw_account(sub)["parent_id"] is None


# --------------------------------------------------------------------------- #
# Yuh als CSV
# --------------------------------------------------------------------------- #

def test_yuh_csv_lesen():
    data = m.yuh_csv(m.YUH_MARCH + [m.yuh_row("25/03/2026", "ETWAS_NEUES", "Neue Art", debit="-1.00 CHF"),
                                    m.yuh_row("26/03/2026", "OHNE_BETRAG", "Nur ein Hinweis")])
    sts = importers.parse(data, "export.CSV")
    assert [(s.format, s.currency, s.part, len(s.rows)) for s in sts] == [
        ("csv_yuh", "CHF", "", 9), ("csv_yuh", "EUR", "", 4), ("csv_yuh", "GBP", "", 2), ("csv_yuh", "JPY", "", 2),
        ("csv_yuh", "CHF", "savings", 2)]
    chf, eur, gbp, jpy, savings = sts
    assert [sum(r.amount for r in s.rows) for s in sts] == [D("777.50"), D("183.00"), D("60.00"), D("1"), D("250.00")]
    assert chf.iban == "" and chf.opening is None and (chf.date_from, chf.date_to) == ("2026-03-02", "2026-03-25")
    assert all(s.notes == ["imp.note_yuh_csv", "imp.note_yuh_unknown"] for s in sts)
    by = {r.text.split(" · ")[0]: r for r in chf.rows}
    # Überweisung: Absender als Gegenpartei; Sparprojekt: Vorzeichen gedreht, Gegenseite auf dem Sparguthaben
    assert (by["Überweisung von Max Muster"].counterparty, by["Überweisung von Max Muster"].kind) == ("Max Muster", "")
    deposit = by["Einzahlung für «Ferien»"]
    assert (deposit.amount, deposit.counterparty, deposit.kind) == (D("-400.00"), "Ferien", "transfer")
    assert [(r.amount, r.counterparty, r.kind) for r in savings.rows] == [(D("400.00"), "Ferien", "transfer"), (D("-150.00"), "Ferien", "transfer")]
    assert by["Abhebung vom «Ferien»"].amount == D("150.00")
    # Wechsel: zwei Seiten; die Gebühr steckt im Kurs. Ein Minus bei der Gutschrift heisst: Diese Seite geht ab.
    assert (by["Umtausch von Schweizer Franken"].amount, by["Umtausch von Schweizer Franken"].text) == (
        D("-300"), "Umtausch von Schweizer Franken · → 318.00 EUR · 1.06")
    assert [(r.amount, r.kind) for r in eur.rows if "Umtausch" in r.text] == [(D("318.00"), "transfer"), (D("-110.00"), "transfer")]
    assert [(r.amount, r.text) for r in gbp.rows][0] == (D("100"), "Umtausch von Euro · ← 110.00 EUR · 1.1")
    # Yen kennt keine Bruchteile: 4000.60 wird 4001
    assert [(r.amount, r.kind) for r in jpy.rows] == [(D("4001"), "transfer"), (D("-4000"), "")]
    assert (by["Automatischer Wechsel Schweizer Franken"].amount, by["Automatischer Wechsel Schweizer Franken"].kind) == (D("-21.30"), "transfer")
    # Kauf: Geldanlage mit Titel, Stückzahl und Kurs im Text; Dividende: gewöhnliche Gutschrift
    buy = by["1,5x Musterfonds"]
    assert (buy.amount, buy.kind, buy.text) == (D("-151.00"), "investment", "1,5x Musterfonds · BUY 1.5 MUSTER SW Equity @ 100")
    assert (by["Musterfonds Dividende"].amount, by["Musterfonds Dividende"].kind) == (D("0.80"), "")
    # Karte: Händler als Gegenpartei, Ort und Karte im Text; zwei gleiche Zeilen am selben Tag bleiben zwei
    cards = [r for r in eur.rows if r.counterparty == "Café Beispiel"]
    assert [r.text for r in cards] == ["Café Beispiel · WIEN, AT · **** 0000"] * 2
    assert cards[0].bank_ref[:-1] == cards[1].bank_ref[:-1] and [r.bank_ref[-2:] for r in cards] == ["-1", "-2"]
    refs = [r.bank_ref for s in sts for r in s.rows]
    assert len(set(refs)) == len(refs) and all(len(ref) <= 35 for ref in refs)
    # unbekannte Art: nach Belastung gebucht; Bonuspunkte und Zeilen ohne Betrag fallen weg
    assert by["Neue Art"].amount == D("-1.00") and not any("Kartenbonus" in r.text or "Hinweis" in r.text for s in sts for r in s.rows)
    # die gewöhnliche CSV-Datei einer Bank bleibt beim allgemeinen Leser
    assert not yuhcsv.looks_like("Datum;Betrag;Text\n01.03.2026;-5;Kiosk\n")
    with pytest.raises(importers.ParseError):
        importers.parse(m.yuh_csv([m.yuh_row("31/02/2026", "PAYMENT_TRANSACTION_IN", "x", credit="1.00 CHF")]), "x.csv")
    with pytest.raises(importers.ParseError):
        importers.parse(m.yuh_csv([m.yuh_row("01/03/2026", "REWARD_RECEIVED", "Kartenbonus", quantity="1", asset="SWQ")]), "x.csv")


def imports_of(name):
    with db.get() as conn:
        return [dict(r) for r in conn.execute("SELECT id, account_id, currency, part, status FROM imports WHERE filename=? ORDER BY id", (name,))]


def tx_of(account_id):
    with db.get() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM transactions WHERE account_id=? ORDER BY booked_on, id", (account_id,))]


def account_named(name):
    with db.get() as conn:
        return dict(conn.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone())


def test_yuh_csv_auf_unterkonten_einlesen(admin):
    head = add_account(admin, "Yuh", iban=m.IBAN, holder="Anna Muster")
    eur = add_account(admin, "Yuh EUR", currency="EUR", parent_id=str(head))
    add_account(admin, "Sparkonto Bank", kind="savings")                       # ein fremdes Sparkonto bleibt aus dem Spiel
    upload(admin, ("yuh.csv", m.yuh_csv(m.YUH_MARCH)))
    found = imports_of("yuh.csv")
    # die Datei nennt keine Kontonummer: Das Konto «Yuh» und sein Unterkonto in Euro finden sich über Namen und Währung
    assert [(i["currency"], i["part"], i["account_id"]) for i in found] == [
        ("CHF", "", head), ("EUR", "", eur), ("GBP", "", None), ("JPY", "", None), ("CHF", "savings", None)]
    gbp, jpy, savings = found[2]["id"], found[3]["id"], found[4]["id"]
    html = admin.get("/import/{}".format(gbp)).text
    assert "CSV · Yuh" in html and "Unterkonto «GBP» anlegen" in html and '<option value="{}" selected>Yuh (CHF)</option>'.format(head) in html
    assert "nennt keinen Saldo" in html
    assert "Unterkonto «Sparen» anlegen" in admin.get("/import/{}".format(savings)).text
    # ein Klick legt das Unterkonto an und ordnet zu; eingelesen ist noch nichts
    for imp in (gbp, jpy, savings):
        r = admin.post("/import/{}".format(imp), data={"csrf": admin.csrf, "action": "subaccount", "head_id": str(head)},
                       follow_redirects=False)
        assert r.status_code == 303
    sub_gbp, sub_jpy, sub_savings = account_named("Yuh GBP"), account_named("Yuh JPY"), account_named("Yuh Sparen")
    assert (sub_gbp["parent_id"], sub_gbp["currency"], sub_gbp["kind"], sub_gbp["iban"], sub_gbp["holder"]) == (head, "GBP", "bank", m.IBAN, "Anna Muster")
    assert (sub_savings["parent_id"], sub_savings["currency"], sub_savings["kind"]) == (head, "CHF", "savings")
    assert [i["account_id"] for i in imports_of("yuh.csv")] == [head, eur, sub_gbp["id"], sub_jpy["id"], sub_savings["id"]]
    assert balance(head) == 0
    # unter ein Unterkonto oder ein fremdes Konto geht es nicht
    r = admin.post("/import/{}".format(gbp), data={"csrf": admin.csrf, "action": "subaccount", "head_id": str(eur)}, follow_redirects=True)
    assert "kann kein Hauptkonto sein" in r.text

    admin.post("/import/alle", data={"csrf": admin.csrf})
    assert [i["status"] for i in imports_of("yuh.csv")] == ["done"] * 5
    assert [balance(a) for a in (head, eur, sub_gbp["id"], sub_jpy["id"], sub_savings["id"])] == [77850, 18300, 6000, 1, 25000]
    rows = {r["text"].split(" · ")[0]: r for r in tx_of(head)}
    assert {name: r["type"] for name, r in rows.items()} == {
        "Überweisung von Max Muster": "income", "Einzahlung für «Ferien»": "transfer", "Umtausch von Schweizer Franken": "transfer",
        "Automatischer Wechsel Schweizer Franken": "transfer", "1,5x Musterfonds": "investment", "Musterfonds Dividende": "income",
        "Abhebung vom «Ferien»": "transfer", "Überweisung an Elektro Beispiel AG": "expense"}
    # das Sparprojekt ist mit seiner Gegenbuchung verbunden; der Wechsel in eine andere Währung hat keine
    saved = tx_of(sub_savings["id"])
    assert rows["Einzahlung für «Ferien»"]["peer_id"] == saved[0]["id"] and saved[0]["peer_id"] == rows["Einzahlung für «Ferien»"]["id"]
    assert rows["Umtausch von Schweizer Franken"]["peer_id"] is None
    # eingeordnet: Überträge und Geldanlage gelten nicht als offen, der Rest wartet auf Regeln
    assert {r["classified_by"] for r in rows.values()} == {"", "transfer", "rule"} and rows["1,5x Musterfonds"]["classified_by"] == "rule"
    assert [r["type"] for r in tx_of(eur)] == ["transfer", "expense", "expense", "transfer"]

    # der nächste Export enthält alles wieder und drei neue Zeilen: Nur die sind neu, alles geht von selbst aufs richtige Konto
    more = m.YUH_MARCH + [
        m.yuh_row("06/03/2026", "CARD_TRANSACTION_OUT", "Café Beispiel", debit="-12.50 EUR", card="**** 0000", locality="WIEN, AT",
                  recipient="Café Beispiel", fees="0.0"),
        m.yuh_row("02/04/2026", "GOAL_AUTO_DEPOSIT", "Wiederkehrende Einzahlung für «Ferien»", credit="50.00 CHF", recipient="Ferien"),
        m.yuh_row("03/04/2026", "CARD_TRANSACTION_OUT", "Bookshop Example", debit="-5.00 GBP", recipient="Bookshop Example")]
    upload(admin, ("yuh-april.csv", m.yuh_csv(more)))
    second = imports_of("yuh-april.csv")
    assert [i["account_id"] for i in second] == [head, eur, sub_gbp["id"], sub_jpy["id"], sub_savings["id"]]
    assert [counts(i["id"]) for i in second] == [{"duplicate": 8, "new": 1}, {"duplicate": 4, "new": 1}, {"duplicate": 2, "new": 1},
                                                 {"duplicate": 2}, {"duplicate": 2, "new": 1}]
    admin.post("/import/alle", data={"csrf": admin.csrf})
    assert [balance(a) for a in (head, eur, sub_gbp["id"], sub_jpy["id"], sub_savings["id"])] == [72850, 17050, 5500, 1, 30000]


def test_yuh_pdf_und_csv_derselben_buchung(admin):
    """Auszug als PDF und Export als CSV schreiben dieselbe Buchung verschieden: Es gibt eine Rückfrage, keine Dublette."""
    head = add_account(admin, "Yuh", iban=m.IBAN)
    eur = add_account(admin, "Yuh EUR", currency="EUR", parent_id=str(head))
    savings = add_account(admin, "Yuh Sparen", kind="savings", parent_id=str(head))
    # der Abschnitt in Franken gehört aufs Zahlungskonto, nicht aufs Sparguthaben mit derselben IBAN und Währung
    upload(admin, ("auszug.pdf", m.pdf(m.YUH)))
    assert [(i["currency"], i["account_id"]) for i in imports_of("auszug.pdf")] == [("CHF", head), ("EUR", eur)]
    admin.post("/import/alle", data={"csrf": admin.csrf})
    assert len(tx_of(head)) == 3 and tx_of(savings) == []
    export = [m.yuh_row("05/11/2026", "PAYMENT_TRANSACTION_IN", "Überweisung von Elektro Beispiel AG", credit="1250.00 CHF",
                        sender="Elektro Beispiel AG", fees="0"),
              m.yuh_row("07/11/2026", "GOAL_WITHDRAWAL", "Abhebung vom «Ferien»", debit="-200.00 CHF", recipient="Ferien"),
              m.yuh_row("20/11/2026", "PAYMENT_TRANSACTION_OUT", "Überweisung an Max Muster", debit="-10.00 CHF", recipient="Max Muster")]
    upload(admin, ("export.csv", m.yuh_csv(export)))
    first, second = imports_of("export.csv")
    assert (first["account_id"], second["account_id"], second["part"]) == (head, savings, "savings")
    assert counts(first["id"]) == {"possible": 2, "new": 1} and counts(second["id"]) == {"new": 1}
    assert "Mögliche Dublette" in admin.get("/import/{}".format(first["id"])).text
    confirm(admin, first["id"])
    assert len(tx_of(head)) == 4 and counts(first["id"]) == {"skipped": 2, "imported": 1}


def test_zwei_konten_derselben_bank_bleiben_unzugeordnet(admin):
    chf = add_account(admin, "Yuh CHF")
    eur = add_account(admin, "Yuh EUR", currency="EUR")
    upload(admin, ("yuh.csv", m.yuh_csv(m.YUH_MARCH[:1])))
    assert [i["account_id"] for i in imports_of("yuh.csv")] == [None]
    # sobald eines das Hauptkonto ist, findet sich alles – und ein neues Unterkonto heisst nicht «Yuh CHF GBP»
    edit(admin, eur, parent_id=str(chf))
    upload(admin, ("yuh2.csv", m.yuh_csv(m.YUH_MARCH[:8])))
    found = imports_of("yuh2.csv")
    assert [(i["currency"], i["part"], i["account_id"]) for i in found] == [("CHF", "", chf), ("EUR", "", eur), ("GBP", "", None), ("CHF", "savings", None)]
    for imp in found[2:]:
        admin.post("/import/{}".format(imp["id"]), data={"csrf": admin.csrf, "action": "subaccount", "head_id": str(chf)})
    assert account_named("Yuh GBP")["parent_id"] == chf and account_named("Yuh Sparen")["kind"] == "savings"


# --------------------------------------------------------------------------- #
# Saldo abgleichen
# --------------------------------------------------------------------------- #

def test_saldo_abgleichen(admin, make_user):
    acc = add_account(admin, "Konto ohne Saldo", opening_balance="100")
    add_tx(admin, acc, "30", booked_on="2026-03-10")
    add_tx(admin, acc, "5", booked_on="2026-03-20")

    def reconcile(c, day, amount, expect=303):
        r = c.post("/haushalt/konten/{}/abgleich".format(acc), data={"csrf": c.csrf, "day": day, "balance": amount},
                   follow_redirects=False)
        assert r.status_code == expect, r.text
        return c.get("/haushalt/konten/{}".format(acc)).text if expect == 303 else r.text

    assert "Saldo abgleichen" in admin.get("/haushalt/konten/{}".format(acc)).text
    # am 15. zeigt die Bank 50 – gerechnet sind 70: Es fehlen 20 Ausgang, gebucht an diesem Tag
    html = reconcile(admin, "2026-03-15", "50.00")
    assert "Korrekturbuchung über CHF -20.00 angelegt" in html and balance(acc) == 4500
    fix = [r for r in tx_of(acc) if r["text"] == "Saldoabgleich"]
    assert [(r["booked_on"], r["amount"], r["type"], r["source"]) for r in fix] == [("2026-03-15", -2000, "expense", "manual")]
    # noch einmal dasselbe: Es stimmt, nichts wird gebucht
    assert "stimmt schon" in reconcile(admin, "2026-03-15", "50") and len(tx_of(acc)) == 3
    # zu wenig gerechnet: Die Differenz kommt als Eingang; ein Minus-Saldo geht auch
    assert "CHF +55.00" in reconcile(admin, "2026-03-31", "100") and balance(acc) == 10000
    assert "CHF -110.00" in reconcile(admin, "2026-04-01", "-10") and balance(acc) == -1000
    # Unsinn wird abgewiesen
    assert "kein gültiger Betrag" in reconcile(admin, "2026-04-01", "viel") and "gültiges Datum" in reconcile(admin, "", "5")
    assert len(tx_of(acc)) == 5
    reconcile(make_user("abgleichleser", {"haushalt": 1}), "2026-04-01", "0", expect=403)
    assert "Saldo abgleichen" not in make_user("abgleichleser2", {"haushalt": 1}).get("/haushalt/konten/{}".format(acc)).text
