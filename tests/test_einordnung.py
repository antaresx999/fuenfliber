"""Etappe E4: Regeln, Lernen aus Korrekturen, Überträge erkennen, Sprachmodell."""
import json
import stat
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import classify, config, db, ledger, llm, llm_anthropic, llm_local

from . import musterdateien as m
from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, balance, category, kpis
from .test_import import confirm, import_id, upload

URL = "/haushalt/einordnung"
IBAN_B = "CH9300762011623852957"


@pytest.fixture
def fresh(clean):      # noqa: F811
    """Ohne Regeln, Sprachmodell aus."""
    def wipe():
        with db.get() as conn:
            conn.execute("DELETE FROM rules")
        (config.DATA_DIR / "sprachmodell.json").unlink(missing_ok=True)
        llm.state.update(running=False, last="", error="", asked=0, classified=0, proposed=0)
    wipe()
    yield
    wipe()


pytestmark = pytest.mark.usefixtures("fresh")


def load(c, rows, name="a.sta", **kw):
    imp = import_id(upload(c, (name, m.mt942(rows, **kw))))
    confirm(c, imp)
    return imp


def txs(where="1=1"):
    with db.get() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT t.*, c.name AS category FROM transactions t LEFT JOIN categories c ON c.id=t.category_id "
            "WHERE " + where + " ORDER BY t.id")]


def edit(c, tx, **change):
    data = {"csrf": c.csrf, "account_id": str(tx["account_id"]), "amount": str(abs(tx["amount"]) / 100),
            "direction": "in" if tx["amount"] > 0 else "out", "booked_on": tx["booked_on"], "type": tx["type"],
            "counterparty": tx["counterparty"], "text": tx["text"], "category_id": str(tx["category_id"] or ""), "note": tx["note"]}
    data.update({k: str(v) for k, v in change.items()})
    return c.post("/haushalt/buchungen/{}".format(tx["id"]), data=data)


def rule(c, **data):
    return c.post(URL, data=dict(data, csrf=c.csrf, action="rule"))


def test_schluessel_der_gegenpartei():
    assert classify.key_of("Coop-3333 Schönenwerd") == classify.key_of("COOP 4711, Schönenwerd!") == "coop schönenwerd"
    assert classify.key_of("", "Einkauf 03.12.2026 Bäckerei_Müller") == "einkauf bäckerei müller"       # ohne Gegenpartei: der Text
    assert classify.key_of("  ", "") == "" and classify.key_of("12345") == ""


def test_lernen_aus_einer_korrektur(admin):
    acc = add_account(admin, iban=m.IBAN)
    load(admin, [("-9.95", "Einkauf Dorfladen-3333 Musterwil", "03.12.2026, 18:35"), ("-20.00", "Einkauf Dorfladen-3333 Musterwil", "04.12."),
                 ("-31.10", "Einkauf Dorfladen-4444 Musterwil", "05.12."), ("-5.70", "Einkauf Kantine Beispiel", "")])
    assert {t["classified_by"] for t in txs()} == {""} and "Ohne Einordnung" in admin.get(URL).text

    first = txs()[0]
    r = edit(admin, first, category_id=category("Lebensmittel"))
    assert "«dorfladen musterwil» wird künftig so eingeordnet – 2 weitere Buchungen gleich mit" in r.text
    rows = txs()
    assert [t["category"] for t in rows] == ["Lebensmittel", "Lebensmittel", "Lebensmittel", None]
    assert [t["classified_by"] for t in rows] == ["user", "rule", "rule", ""]
    html = admin.get(URL).text
    assert "dorfladen musterwil" in html and "gelernt" in html and "Lebensmittel" in html
    assert "Von einer Regel eingeordnet" in admin.get("/haushalt/buchungen/{}".format(rows[1]["id"])).text

    # der nächste Import ordnet die bekannte Gegenpartei von selbst ein
    load(admin, [("-12.00", "Einkauf Dorfladen-3333 Musterwil", "08.12."), ("-3.00", "Einkauf Kiosk Bahnhof", "")], "b.sta", day="261208")
    assert [(t["category"], t["classified_by"]) for t in txs("booked_on='2026-12-08'")] == [("Lebensmittel", "rule"), (None, "")]

    # nur Betrag oder Notiz geändert: nichts Neues gelernt; ohne Kategorie: auch nichts
    assert "Die Buchung ist gespeichert" in edit(admin, rows[1], note="Wocheneinkauf").text
    assert "Die Buchung ist gespeichert" in edit(admin, rows[3], note="Kaffee").text
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 1

    # andere Meinung bei einer Buchung: Die Regel ändert sich, aber was der Benutzer bestätigt hat, bleibt
    r = edit(admin, rows[2], category_id=category("Drogerie"))
    assert "wird künftig so eingeordnet – 1 weitere Buchungen gleich mit" in r.text       # die vom 08.12.
    assert [t["category"] for t in txs()][:5] == ["Lebensmittel", "Lebensmittel", "Drogerie", None, "Drogerie"]
    assert balance(acc) == -995 - 2000 - 3110 - 570 - 1200 - 300


def test_regeln_von_hand_und_ihr_vorrang(admin):
    add_account(admin, iban=m.IBAN)
    load(admin, [("-1.50", "Einkauf Parkuhr Bahnhof", ""), ("-2.50", "Einkauf Parkhaus Zentrum AG", ""),
                 ("-80.00", "Zahlung Garage Zentrum AG", ""), ("6450.00", "Gutschrift Beispiel Arbeitgeber", "Lohn"),
                 ("-10.00", "Zahlung Beispiel Arbeitgeber", "Kantinenkarte")])
    assert "braucht eine Art oder eine Kategorie" in rule(admin, pattern="park", mode="contains").text
    assert "mit Buchstaben" in rule(admin, pattern="123 -", mode="contains", type="expense").text
    assert "Damit eingeordnete Buchungen: 2" in rule(admin, pattern="Zentrum AG", mode="contains", category_id=category("Auto")).text
    # «genau» schlägt «enthält»
    assert "Buchungen: 0" in rule(admin, pattern="Garage Zentrum AG", mode="exact", category_id=category("Mobilität")).text
    with db.get() as conn:
        conn.execute("UPDATE transactions SET classified_by='', category_id=NULL")
        assert classify.apply_rules(conn) == 2
    assert {t["counterparty"]: t["category"] for t in txs()}["Garage Zentrum AG"] == "Mobilität"
    assert {t["counterparty"]: t["category"] for t in txs()}["Parkhaus Zentrum AG"] == "Auto"
    # Wortgrenzen: «park» trifft «Parkuhr» nicht
    assert "Buchungen: 0" in rule(admin, pattern="park", mode="contains", category_id=category("Auto")).text
    # Gehalt gilt nur für Eingänge
    assert "Buchungen: 2" in rule(admin, pattern="beispiel arbeitgeber", mode="exact", type="salary", category_id=category("Lohn")).text
    by_amount = {t["amount"]: t for t in txs()}
    assert (by_amount[645000]["type"], by_amount[-1000]["type"], by_amount[-1000]["category"]) == ("salary", "expense", "Lohn")
    # ein Muster ersetzt das gleiche Muster
    rule(admin, pattern="PARK!", mode="contains", category_id=category("Freizeit"))
    html = admin.get(URL).text
    assert html.count(">park<") == 1 and "von Hand" in html
    # löschen
    with db.get() as conn:
        rid = conn.execute("SELECT id FROM rules WHERE pattern='park'").fetchone()[0]
    assert "Die Regel ist gelöscht" in admin.post(URL, data={"csrf": admin.csrf, "action": "delete", "id": str(rid)}).text
    assert admin.post(URL, data={"csrf": admin.csrf, "action": "delete", "id": str(rid)}).status_code == 404
    assert admin.post(URL, data={"csrf": admin.csrf, "action": "quatsch"}).status_code == 400


def test_vorrang_nach_herkunft():
    a, b, c = category("Auto"), category("Freizeit"), category("Drogerie")
    with db.get() as conn:
        conn.execute("INSERT INTO accounts (tenant_id, name, kind, currency) VALUES (1, 'K', 'bank', 'CHF')")
        acc = conn.execute("SELECT MAX(id) FROM accounts").fetchone()[0]
        classify.save_rule(conn, "laden", "contains", "", a, "llm")
        classify.save_rule(conn, "dorf laden", "contains", "", b, "learned")
        classify.save_rule(conn, "dorf", "contains", "", c, "manual")
        rules = classify._rules_for(conn, acc)
        assert [r["source"] for r in rules] == ["manual", "learned", "llm"]
        assert classify._match(rules, "Dorf-Laden Musterwil", "")["category_id"] == c
        assert classify._match(rules, "Hofladen", "") is None and classify._match(rules, "Laden", "")["category_id"] == a


def test_uebertraege_erkennen(admin):
    lohn = add_account(admin, iban=m.IBAN)
    spar = add_account(admin, "Sparkonto", kind="savings", iban=IBAN_B)
    karte = add_account(admin, "Kreditkarte", kind="card")
    euro = add_account(admin, "Euro", currency="EUR")
    load(admin, [("-500.00", "Zahlung Sparkonto", "Dauerauftrag"), ("-1234.50", "Zahlung Kartenherausgeber AG", "Rechnung November"),
                 ("-75.00", "Zahlung Buchhandlung", ""), ("-40.00", "Zahlung Ausland", "")], day="261201")
    assert not [t for t in txs() if t["type"] == "transfer"]
    # zwei Tage später kommt der Auszug des Sparkontos: Eingang über denselben Betrag
    load(admin, [("500.00", "Gutschrift Lohnkonto", "")], "spar.sta", iban=IBAN_B, day="261203")
    a, b = txs("ABS(amount)=50000")
    assert a["peer_id"] == b["id"] and b["peer_id"] == a["id"]
    assert {a["type"], b["type"]} == {"transfer"} and {a["classified_by"], b["classified_by"]} == {"transfer"}
    assert "Als Übertrag zwischen eigenen Konten erkannt" in admin.get("/haushalt/buchungen/{}".format(a["id"])).text
    assert "Gegenbuchung auf «Sparkonto»" in admin.get("/haushalt/buchungen/{}".format(a["id"])).text
    assert kpis(admin)[1:3] == ["CHF 0.00", "CHF 1’349.50"]          # der Übertrag ist weder Einnahme noch Ausgabe

    # Zahlung der Kreditkartenrechnung: von Hand auf der Karte erfasst, «Jetzt einordnen» findet das Paar
    add_tx(admin, karte, "1234.50", direction="in", type="transfer", counterparty="Zahlung erhalten", booked_on="2026-12-02")
    # nicht verbunden werden: anderer Betrag, andere Währung, zu weit weg, vom Benutzer anders eingeordnet
    add_tx(admin, euro, "40", direction="in", counterparty="Eingang", booked_on="2026-12-01")
    add_tx(admin, spar, "75", direction="in", type="income", counterparty="Geschenk", booked_on="2026-12-01")
    with db.get() as conn:
        conn.execute("INSERT INTO transactions (account_id, booked_on, amount, counterparty, type) VALUES (?, '2026-12-06', 7500, 'zu spät', 'income')", (spar,))
    r = admin.post(URL, data={"csrf": admin.csrf, "action": "run"})
    assert "Überträge erkannt: 1" in r.text
    pair = txs("ABS(amount)=123450")
    assert pair[0]["peer_id"] == pair[1]["id"] and pair[0]["type"] == "transfer"
    assert pair[1]["classified_by"] == "user" and pair[0]["classified_by"] == "transfer"
    assert all(t["peer_id"] is None for t in txs("ABS(amount) IN (7500, 4000)"))

    # Irrtum: Der Benutzer macht aus einer Seite wieder eine Ausgabe – die Verbindung löst sich auf beiden Seiten
    edit(admin, a, type="expense", category_id=category("Sonstiges"))
    a, b = txs("ABS(amount)=50000")
    assert a["peer_id"] is None and b["peer_id"] is None and a["type"] == "expense" and b["type"] == "transfer"
    assert "Überträge erkannt: 0" in admin.post(URL, data={"csrf": admin.csrf, "action": "run"}).text     # und bleibt gelöst
    assert balance(lohn) == -50000 - 123450 - 7500 - 4000


def test_private_konten_haben_eigene_regeln(admin, make_user):
    anna = make_user("annaregel", {"haushalt": 2, "import": 2})
    secret = add_account(anna, "Annas Konto", iban=m.IBAN, sharing="private")
    shared = add_account(admin, "Gemeinsam", iban=IBAN_B)
    load(anna, [("-77.00", "Einkauf Juwelier Glanz", "")])
    load(admin, [("-12.00", "Einkauf Juwelier Glanz", "")], "b.sta", iban=IBAN_B)
    edit(anna, txs("account_id={}".format(secret))[0], category_id=category("Geschenke"))
    with db.get() as conn:
        assert [tuple(r) for r in conn.execute("SELECT pattern, account_id, source FROM rules")] == [("juwelier glanz", secret, "learned")]
    # die Regel gilt nur für Annas Konto und ist nur für sie sichtbar
    assert txs("account_id={}".format(shared))[0]["category"] is None
    html = anna.get(URL).text
    assert "juwelier glanz" in html and "nur für «Annas Konto»" in html
    assert "juwelier" not in admin.get(URL).text and "Annas Konto" not in admin.get(URL).text
    with db.get() as conn:
        rid = conn.execute("SELECT id FROM rules").fetchone()[0]
    assert admin.post(URL, data={"csrf": admin.csrf, "action": "delete", "id": str(rid)}).status_code == 404
    # der Zähler «ohne Einordnung» zählt je Benutzer nur, was er sieht
    with db.get() as conn:
        assert classify.unclassified(conn, 0) == 1


def test_rechte(admin, make_user):
    reader, nobody = make_user("nurlesenregel", {"haushalt": 1}), make_user("ohneregel", {"import": 2})
    html = reader.get(URL).text
    assert "Einordnung" in html and "Regel speichern" not in html and "Regeln anwenden" not in html
    for action in ("run", "rule", "delete", "llm"):
        assert reader.post(URL, data={"csrf": reader.csrf, "action": action}).status_code == 403
    assert nobody.get(URL).status_code == 403
    assert reader.post("/admin/einstellungen", data={"csrf": reader.csrf, "action": "llm", "provider": "anthropic"}).status_code == 403
    assert admin.post(URL, data={"action": "run"}).status_code == 400


# --------------------------------------------------------------------------- Sprachmodell

def test_einstellungen_zum_sprachmodell(admin):
    html = admin.get("/admin/einstellungen").text
    assert "Sprachmodell" in html and "claude-opus-5-5" in html and "Hinaus gehen je unbekannter Gegenpartei" in html
    assert not llm.enabled()
    # Vorgaben: Antworten erst als Vorschlag, eigener Dienst ohne «Nachdenken»
    assert 'name="review" value="1" checked' in html and 'name="no_think" value="1" checked' in html
    assert llm.settings()["review"] is True and llm.settings()["no_think"] is True
    r = admin.post("/admin/einstellungen", data={"csrf": admin.csrf, "action": "llm", "provider": "local", "model": "x"})
    assert "braucht es dessen Adresse" in r.text and not llm.enabled()
    r = admin.post("/admin/einstellungen", data={"csrf": admin.csrf, "action": "llm", "provider": "anthropic",
                                                 "api_key": "geheimer-schluessel", "auto": "1"})
    assert "Einstellungen sind gespeichert" in r.text and "geheimer-schluessel" not in r.text and "ist gesetzt" in r.text
    st = llm.settings()
    assert (st["provider"], st["api_key"], st["auto"], llm.model_of(st)) == ("anthropic", "geheimer-schluessel", True, "claude-opus-5-5")
    assert (st["review"], st["no_think"]) == (False, False)          # die Haken waren nicht gesetzt
    admin.post("/admin/einstellungen", data={"csrf": admin.csrf, "action": "llm", "provider": "anthropic", "auto": "1",
                                             "review": "1", "no_think": "1"})
    assert (llm.settings()["review"], llm.settings()["no_think"], llm.settings()["api_key"]) == (True, True, "geheimer-schluessel")
    assert stat.S_IMODE((config.DATA_DIR / "sprachmodell.json").stat().st_mode) == 0o600
    # leer lassen behält den Schlüssel; ausdrücklich löschen geht auch
    admin.post("/admin/einstellungen", data={"csrf": admin.csrf, "action": "llm", "provider": "anthropic", "model": "claude-haiku-5-5"})
    assert llm.settings()["api_key"] == "geheimer-schluessel" and llm.settings()["auto"] is False
    admin.post("/admin/einstellungen", data={"csrf": admin.csrf, "action": "llm", "provider": "anthropic", "clear_key": "1"})
    assert llm.settings()["api_key"] == ""
    html = admin.get(URL).text
    assert "Claude-API (Anthropic)" in html and "Sprachmodell fragen" in html


def test_sprachmodell_ordnet_unbekanntes_ein(admin, make_user, monkeypatch):
    anna = make_user("annallm", {"haushalt": 2, "import": 2})
    add_account(admin, iban=m.IBAN)
    secret = add_account(anna, "Annas Konto", iban=IBAN_B, sharing="private")
    load(admin, [("-9.95", "Einkauf Dorfladen-3333 Musterwil", "03.12.2026, 18:35, Karte 427300001234"),
                 ("-20.00", "Einkauf Dorfladen-3333 Musterwil", ""), ("-249.49", "Zahlung TWINT Muster, Petra;+41000000000", ""),
                 ("6450.00", "Gutschrift Beispiel Arbeitgeber", "Lohn"), ("-5.70", "Einkauf Kantine Beispiel", "")])
    load(anna, [("-77.00", "Einkauf Juwelier Glanz", "")], "b.sta", iban=IBAN_B)
    restaurant = category("Restaurant")
    with db.get() as conn:
        classify.save_rule(conn, "kantine beispiel", "exact", "", restaurant, "manual")
    llm.update({"provider": "anthropic", "api_key": "k", "auto": "1"})
    calls = []

    def fake_ask(st, system, items):
        calls.append((system, items))
        answer = []
        for item in items:
            if "Dorfladen" in item["counterparty"]:
                answer.append({"id": item["id"], "type": "expense", "category_id": category("Lebensmittel")})
            elif "Arbeitgeber" in item["counterparty"]:
                answer.append({"id": item["id"], "type": "salary", "category_id": category("Lohn")})
            elif "Juwelier" in item["counterparty"]:
                answer.append({"id": item["id"], "type": "expense", "category_id": 987654})        # erfundene Kategorie
            else:
                answer.append({"id": item["id"], "type": "expense", "category_id": 0})
        answer.append({"id": 99, "type": "expense", "category_id": 0})                              # nie gefragt
        return json.dumps({"items": answer})

    monkeypatch.setattr(llm, "ask", fake_ask)
    asked, classified, proposed = llm.run()         # ohne «erst bestätigen»: Die Antworten gelten sofort
    assert (asked, classified, proposed) == (4, 6, 0)            # vier Gegenparteien gefragt (die Kantine kennt eine Regel), sechs Buchungen eingeordnet
    system, items = calls[0]
    # was hinausgeht: Gegenpartei, Text ohne lange Ziffernfolgen, Richtung, gerundeter Betrag – sonst nichts
    assert sorted(items[0]) == ["amount", "counterparty", "currency", "direction", "id", "text"]
    sent = json.dumps(items, ensure_ascii=False)
    assert "427300001234" not in sent and "+41000000000" not in sent and m.IBAN not in sent and "Annas Konto" not in sent
    assert "Lohnkonto" not in sent and "annallm" not in sent
    by_party = {i["counterparty"]: i for i in items}
    assert by_party["Beispiel Arbeitgeber"]["direction"] == "in" and by_party["Beispiel Arbeitgeber"]["amount"] == 6450
    assert by_party["Muster, Petra"]["amount"] == 249 and len(items) == 4
    assert "{}: Haushalt › Lebensmittel".format(category("Lebensmittel")) in system and "salary" in system

    rows = {t["counterparty"]: t for t in txs()}
    assert (rows["Dorfladen-3333 Musterwil"]["category"], rows["Dorfladen-3333 Musterwil"]["classified_by"]) == ("Lebensmittel", "llm")
    assert (rows["Beispiel Arbeitgeber"]["type"], rows["Beispiel Arbeitgeber"]["category"]) == ("salary", "Lohn")
    assert (rows["Muster, Petra"]["category"], rows["Muster, Petra"]["classified_by"]) == (None, "llm")       # gefragt, ohne Kategorie
    assert (rows["Juwelier Glanz"]["category"], rows["Juwelier Glanz"]["classified_by"]) == (None, "llm")
    assert (rows["Kantine Beispiel"]["category"], rows["Kantine Beispiel"]["classified_by"]) == ("Restaurant", "rule")   # nicht gefragt: die Regel
    with db.get() as conn:
        scoped = dict(conn.execute("SELECT pattern, account_id FROM rules WHERE source='llm'").fetchall())
    assert scoped["juwelier glanz"] == secret and scoped["dorfladen musterwil"] is None      # privat bleibt beim Konto
    assert "Vom Sprachmodell eingeordnet" in admin.get("/haushalt/buchungen/{}".format(rows["Dorfladen-3333 Musterwil"]["id"])).text

    # jede Gegenpartei nur einmal: Ein zweiter Lauf fragt nichts mehr
    calls.clear()
    assert llm.run() == (0, 0, 0) and calls == []
    # eine Korrektur des Benutzers ersetzt die Regel des Modells
    edit(admin, rows["Dorfladen-3333 Musterwil"], category_id=category("Drogerie"))
    with db.get() as conn:
        assert [r[0] for r in conn.execute("SELECT source FROM rules WHERE pattern='dorfladen musterwil'")] == ["learned"]
    assert [t["category"] for t in txs("counterparty LIKE 'Dorfladen%'")] == ["Drogerie", "Drogerie"]


def test_antworten_die_nicht_passen(admin, monkeypatch):
    add_account(admin, iban=m.IBAN)
    load(admin, [("-9.95", "Einkauf Dorfladen Musterwil", "")])
    assert llm.parse_answer('Hier: {"items": [{"id": 0, "type": "expense", "category_id": 5}]} Gern!', 1, {5}) == {0: ("expense", 5)}
    assert llm.parse_answer('{"items": [{"id": 0, "type": "quatsch", "category_id": 5}, {"id": true}, 7]}', 1, {5}) == {}
    for bad in ("kein JSON", "[1, 2]", '{"andere": 1}', ""):
        with pytest.raises(llm.LLMError):
            llm.parse_answer(bad, 1, set())
    with pytest.raises(llm.LLMError) as info:
        llm.run()
    assert info.value.key == "cls.err_off"

    llm.update({"provider": "anthropic", "api_key": "k"})
    monkeypatch.setattr(llm, "ask", lambda st, system, items: "kein JSON")
    llm.run_and_record()
    assert not llm.state["running"] and "cls.err_answer" in llm.state["error"]
    assert "Die Antwort des Modells liess sich nicht auswerten" in admin.get(URL).text
    assert txs()[0]["classified_by"] == ""                     # nichts eingeordnet, nichts als Regel gespeichert
    monkeypatch.setattr(llm, "ask", lambda st, system, items: 1 / 0)
    llm.run_and_record()
    assert "cls.err_other" in llm.state["error"] and not llm.state["running"]


def test_nach_dem_import_wird_gefragt(admin, monkeypatch):
    add_account(admin, iban=m.IBAN)
    started = []
    monkeypatch.setattr(llm, "start_in_background", lambda: started.append(1) or True)
    load(admin, [("-9.95", "Einkauf Dorfladen Musterwil", "")])
    assert started == [1]                                      # «auto» ist die Vorgabe; ohne Anbieter tut der Aufruf nichts
    llm.update({"provider": "anthropic", "api_key": "k"})      # ohne Haken bei «auto»
    load(admin, [("-9.95", "Einkauf Kiosk", "")], "b.sta", day="261208")
    assert started == [1]


class FakeAnthropic:
    """Steht für anthropic.Anthropic: merkt sich die Anfrage und antwortet wie die API."""
    calls = []
    stop_reason = "end_turn"
    error = None

    def __init__(self, **kw):
        self.init = kw
        self.messages = self
        self.beta = type("Beta", (), {"messages": type("M", (), {"create": lambda _, **kw: self._create("beta", kw)})()})()

    def create(self, **kw):
        return self._create("stable", kw)

    def _create(self, surface, kw):
        FakeAnthropic.calls.append((surface, self.init, kw))
        if FakeAnthropic.error:
            raise FakeAnthropic.error
        block = type("Block", (), {"type": "text", "text": '{"items": []}'})()
        thinking = type("Block", (), {"type": "thinking", "thinking": ""})()
        return type("Message", (), {"stop_reason": FakeAnthropic.stop_reason, "content": [thinking, block]})()


def test_anfrage_an_die_claude_api(monkeypatch):
    import anthropic
    import httpx2
    monkeypatch.setattr(anthropic, "Anthropic", FakeAnthropic)
    FakeAnthropic.calls, FakeAnthropic.stop_reason, FakeAnthropic.error = [], "end_turn", None
    st = dict(llm.DEFAULTS, provider="anthropic", api_key="sk-test")
    assert llm_anthropic.ask(st, "SYSTEM", "USER", llm.SCHEMA) == '{"items": []}'
    surface, init, kw = FakeAnthropic.calls[0]
    assert surface == "beta" and init["api_key"] == "sk-test"
    assert kw["model"] == "claude-opus-5-5" and kw["system"] == "SYSTEM" and kw["messages"] == [{"role": "user", "content": "USER"}]
    assert kw["output_config"] == {"effort": "low", "format": {"type": "json_schema", "schema": llm.SCHEMA}}
    assert kw["fallbacks"] == "default" and kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["max_tokens"] == 16000
    assert "thinking" not in kw and "temperature" not in kw and "tool_choice" not in kw

    # ein Modell ohne Ausweich-Weg; ohne eingetragenen Schlüssel nimmt das Paket den der Umgebung
    llm_anthropic.ask(dict(st, model="claude-haiku-5-5", api_key=""), "S", "U", llm.SCHEMA)
    surface, init, kw = FakeAnthropic.calls[1]
    assert surface == "stable" and "api_key" not in init and kw["model"] == "claude-haiku-5-5" and "fallbacks" not in kw

    for reason, key in (("refusal", "cls.err_refused"), ("max_tokens", "cls.err_answer")):
        FakeAnthropic.stop_reason = reason
        with pytest.raises(llm.LLMError) as info:
            llm_anthropic.ask(st, "S", "U", llm.SCHEMA)
        assert info.value.key == key
    FakeAnthropic.stop_reason = "end_turn"
    FakeAnthropic.error = anthropic.APIConnectionError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
    with pytest.raises(llm.LLMError) as info:
        llm_anthropic.ask(st, "S", "U", llm.SCHEMA)
    assert info.value.key == "cls.err_network"
    FakeAnthropic.error = None


def test_schema_fuer_die_antwort():
    """Strukturierte Antworten verlangen: alle Felder Pflicht, keine weiteren erlaubt."""
    item = llm.SCHEMA["properties"]["items"]["items"]
    assert llm.SCHEMA["additionalProperties"] is False and item["additionalProperties"] is False
    assert sorted(item["required"]) == sorted(item["properties"]) and item["properties"]["type"]["enum"] == list(ledger.TYPES)


def test_eigener_dienst(monkeypatch):
    seen = {}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            seen.update(path=self.path, auth=self.headers.get("authorization"), body=body)
            if body["model"] == "gibtesnicht":
                self.send_response(404); self.end_headers(); return
            if body["model"] == "gesperrt":
                self.send_response(401); self.end_headers(); return
            content = "Unsinn" if body["model"] == "kaputt" else '{"items": [{"id": 0, "type": "expense", "category_id": 3}]}'
            data = b"kein json" if body["model"] == "garnichts" else json.dumps({"choices": [{"message": {"content": content}}]}).encode()
            self.send_response(200); self.send_header("content-type", "application/json"); self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        st = dict(llm.DEFAULTS, provider="local", model="llama", base_url="http://127.0.0.1:{}/v1/".format(server.server_port), api_key="k")
        text = llm_local.ask(st, "SYSTEM", "USER")
        assert llm.parse_answer(text, 1, {3}) == {0: ("expense", 3)}
        assert seen["path"] == "/v1/chat/completions" and seen["auth"] == "Bearer k"
        assert seen["body"]["messages"][0]["role"] == "system" and seen["body"]["messages"][1] == {"role": "user", "content": "USER"}
        # ohne «Nachdenken» ist die Vorgabe; abgeschaltet geht das Feld nicht mit
        assert seen["body"]["reasoning_effort"] == "none"
        llm_local.ask(dict(st, no_think=False), "S", "U")
        assert "reasoning_effort" not in seen["body"]
        assert llm.enabled(st) and not llm.enabled(dict(st, model=""))
        for model, key in (("gibtesnicht", "cls.err_model"), ("gesperrt", "cls.err_auth"), ("garnichts", "cls.err_answer")):
            with pytest.raises(llm.LLMError) as info:
                llm_local.ask(dict(st, model=model), "S", "U")
            assert info.value.key == key
        with pytest.raises(llm.LLMError):
            llm.parse_answer(llm_local.ask(dict(st, model="kaputt"), "S", "U"), 1, set())
    finally:
        server.shutdown()
    with pytest.raises(llm.LLMError) as info:
        llm_local.ask(dict(st, base_url="http://127.0.0.1:9/v1"), "S", "U")
    assert info.value.key == "cls.err_network"


def decide(c, decision, picks, **fields):
    data = {"csrf": c.csrf, "action": "proposals", "decision": decision, "pick": [str(p) for p in picks]}
    data.update(fields)
    return c.post(URL, data=data)


def proposed():
    with db.get() as conn:
        return {r["pattern"]: dict(r) for r in conn.execute("SELECT * FROM rules WHERE state<>'active'")}


def test_vorschlaege_erst_bestaetigen(admin, make_user, monkeypatch):
    anna, reader = make_user("annavor", {"haushalt": 2, "import": 2}), make_user("leservor", {"haushalt": 1})
    add_account(admin, iban=m.IBAN)
    secret = add_account(anna, "Annas Konto", iban=IBAN_B, sharing="private")
    load(admin, [("-9.95", "Einkauf Dorfladen-3333 Musterwil", ""), ("-20.00", "Einkauf Dorfladen-3333 Musterwil", ""),
                 ("-249.49", "Zahlung TWINT Muster, Petra", ""), ("6450.00", "Gutschrift Beispiel Arbeitgeber", "Lohn"),
                 ("-31.00", "Einkauf Buchhandlung Seite", "")])
    load(anna, [("-77.00", "Einkauf Juwelier Glanz", "")], "b.sta", iban=IBAN_B)
    food, wage, drug = category("Lebensmittel"), category("Lohn"), category("Drogerie")
    llm.update({"provider": "local", "base_url": "http://127.0.0.1:9/v1", "model": "klein", "review": "1"})
    calls = []

    def fake_ask(st, system, items):
        calls.append(items)
        wanted = {"Dorfladen": ("expense", food), "Arbeitgeber": ("salary", wage), "Juwelier": ("expense", drug)}
        return json.dumps({"items": [dict(zip(("type", "category_id"), next((v for k, v in wanted.items() if k in i["counterparty"]),
                                                                            ("expense", 0))), id=i["id"]) for i in items]})

    monkeypatch.setattr(llm, "ask", fake_ask)
    assert llm.run() == (5, 0, 5)                      # fünf Gegenparteien gefragt, nichts eingeordnet, fünf Vorschläge
    assert {t["classified_by"] for t in txs()} == {""} and {t["category"] for t in txs()} == {None}
    assert {r["state"] for r in proposed().values()} == {"proposed"} and len(proposed()) == 5
    assert proposed()["juwelier glanz"]["account_id"] == secret
    calls.clear()
    assert llm.run() == (0, 0, 0) and calls == []      # was als Vorschlag wartet, wird nicht noch einmal gefragt

    # Die Seite: der Administrator sieht die vier allgemeinen, Anna auch den ihres privaten Kontos
    html = admin.get(URL).text
    assert "Vorschläge des Sprachmodells: 4" in html and html.count('name="pick"') == 4 and "Juwelier" not in html
    assert html.index("Dorfladen-3333 Musterwil") < html.index("Beispiel Arbeitgeber")        # zwei Buchungen: zuerst
    assert '<option value="{}" selected>&nbsp;&nbsp;&nbsp;Lebensmittel</option>'.format(food) in html
    assert "Regeln</span><b>0</b>" in html.replace("\n", "")                                   # noch gilt keine
    html = anna.get(URL).text
    assert "Vorschläge des Sprachmodells: 5" in html and "Juwelier Glanz" in html and "nur für «Annas Konto»" in html
    assert 'name="pick"' not in reader.get(URL).text and "Vorschläge des Sprachmodells" not in reader.get(URL).text

    ids = {pattern: r["id"] for pattern, r in proposed().items()}
    # Nichts angekreuzt, fremder privater Vorschlag, nur lesen: nichts geschieht
    assert "Es ist kein Vorschlag ausgewählt." in decide(admin, "accept", []).text
    assert "Es ist kein Vorschlag ausgewählt." in decide(admin, "accept", [ids["juwelier glanz"]]).text
    assert decide(reader, "accept", [ids["dorfladen musterwil"]]).status_code == 403
    assert len(proposed()) == 5 and {t["classified_by"] for t in txs()} == {""}

    # Übernehmen: den Dorfladen mit geänderter Kategorie (gilt als von Hand), den Arbeitgeber wie vorgeschlagen
    fields = {"type_{}".format(ids["dorfladen musterwil"]): "expense", "cat_{}".format(ids["dorfladen musterwil"]): str(drug),
              "type_{}".format(ids["beispiel arbeitgeber"]): "salary", "cat_{}".format(ids["beispiel arbeitgeber"]): str(wage)}
    r = decide(admin, "accept", [ids["dorfladen musterwil"], ids["beispiel arbeitgeber"]], **fields)
    assert "Übernommene Vorschläge: 2. Damit eingeordnete Buchungen: 3." in r.text
    rows = {t["counterparty"]: t for t in txs()}
    assert (rows["Dorfladen-3333 Musterwil"]["category"], rows["Dorfladen-3333 Musterwil"]["classified_by"]) == ("Drogerie", "rule")
    assert (rows["Beispiel Arbeitgeber"]["type"], rows["Beispiel Arbeitgeber"]["category"], rows["Beispiel Arbeitgeber"]["classified_by"]) == ("salary", "Lohn", "llm")
    with db.get() as conn:
        assert dict(conn.execute("SELECT pattern, source FROM rules WHERE state='active'").fetchall()) == {
            "dorfladen musterwil": "manual", "beispiel arbeitgeber": "llm"}
    # ein Vorschlag ohne Kategorie und mit der Art «unverändert» sagt nichts aus: Er bleibt stehen
    petra = ids["muster petra"]
    r = decide(admin, "accept", [petra], **{"type_{}".format(petra): "", "cat_{}".format(petra): ""})
    assert "Es ist kein Vorschlag ausgewählt." in r.text and proposed()["muster petra"]["state"] == "proposed"

    # Verwerfen: bleibt ohne Einordnung, wird nicht mehr gefragt – bis man die verworfenen vergisst
    assert "Verworfene Vorschläge: 1." in decide(admin, "reject", [petra]).text
    assert proposed()["muster petra"]["state"] == "rejected" and rows["Muster, Petra"]["classified_by"] == ""
    assert llm.run() == (0, 0, 0) and calls == []
    html = admin.get(URL).text
    assert "Vorschläge des Sprachmodells: 1" in html and "Verworfene Vorschläge: 1." in html
    assert "Verworfene Vorschläge" not in reader.get(URL).text
    assert "Vergessene verworfene Vorschläge: 1." in admin.post(URL, data={"csrf": admin.csrf, "action": "forget"}).text
    assert llm.run() == (1, 0, 1) and [i["counterparty"] for i in calls[0]] == ["Muster, Petra"]

    # Eine Korrektur an der Buchung ersetzt den Vorschlag: Die gelernte Regel gilt sofort
    edit(admin, rows["Buchhandlung Seite"], category_id=category("Geschenke"))
    assert "buchhandlung seite" not in proposed()
    with db.get() as conn:
        assert conn.execute("SELECT source, state FROM rules WHERE pattern='buchhandlung seite'").fetchone()[:] == ("learned", "active")
    # Anna entscheidet über ihren privaten Vorschlag; die Regel bleibt bei ihrem Konto
    assert "Übernommene Vorschläge: 1. Damit eingeordnete Buchungen: 1." in decide(anna, "accept", [ids["juwelier glanz"]]).text
    with db.get() as conn:
        assert conn.execute("SELECT account_id, state FROM rules WHERE pattern='juwelier glanz'").fetchone()[:] == (secret, "active")
    assert [t["category"] for t in txs("counterparty LIKE 'Juwelier%'")] == ["Drogerie"]


def test_lauf_meldet_die_vorschlaege(admin, monkeypatch):
    add_account(admin, iban=m.IBAN)
    load(admin, [("-9.95", "Einkauf Dorfladen Musterwil", "")])
    llm.update({"provider": "anthropic", "api_key": "k", "review": "1"})
    monkeypatch.setattr(llm, "ask", lambda st, system, items: json.dumps(
        {"items": [{"id": 0, "type": "expense", "category_id": category("Lebensmittel")}]}))
    llm.run_and_record()
    assert (llm.state["asked"], llm.state["classified"], llm.state["proposed"], llm.state["error"]) == (1, 0, 1, "")
    html = admin.get(URL).text
    assert "1 Gegenparteien, 1 Vorschläge warten auf deine Bestätigung." in html and "Vorschläge des Sprachmodells: 1" in html
