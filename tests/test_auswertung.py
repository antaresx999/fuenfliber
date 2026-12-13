"""Dashboard: Buchungen je Eigentümer nach Monat, Art, Kategorie und Gegenpartei – und die Übernahme ins Budget."""
import re
from datetime import date, timedelta

import pytest

from app import budget, db, overview

from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx, category
from .test_vermoegen import user_of

pytestmark = pytest.mark.usefixtures("clean")
TODAY = date(2026, 7, 15)


def t(key, **kw):
    return key


def build(user, period="", type_="", category_id=None):
    with db.get() as conn:
        return overview.build(conn, user, t, period, type_, category_id, TODAY)


def rows(group):
    """{Schlüssel-Ende oder Beschriftung: Zeile} – die Beschriftung reicht, wo sie eindeutig ist."""
    return {r["label"]: r for r in group["rows"]}


def fill(admin):
    lohn = add_account(admin, "Lohnkonto", holder="Anna Muster")
    karte = add_account(admin, "Karte", kind="card", holder="anna muster")
    ben = add_account(admin, "Bens Konto", holder="Ben Muster")
    food, insurance = category("Lebensmittel"), category("Versicherungen")
    add_tx(admin, lohn, "10", booked_on="2026-02-01")                                           # ohne alles
    add_tx(admin, lohn, "100", counterparty="Migros", category_id=food, booked_on="2026-03-10")
    add_tx(admin, karte, "50", counterparty="MIGROS", category_id=food, booked_on="2026-04-12")
    add_tx(admin, karte, "30", counterparty="Coop", category_id=food, booked_on="2026-04-20")
    add_tx(admin, lohn, "20", direction="in", type="expense", counterparty="Migros", category_id=food,
           booked_on="2026-05-05")                                                              # Rückerstattung
    add_tx(admin, lohn, "80", counterparty="Mobiliar", category_id=insurance, booked_on="2026-06-01")
    add_tx(admin, lohn, "5000", direction="in", type="salary", counterparty="Arbeitgeber AG", category_id=category("Lohn"),
           booked_on="2026-06-25")
    add_tx(admin, lohn, "40", counterparty="Migros", category_id=food, booked_on="2026-07-03")   # laufender Monat
    add_tx(admin, lohn, "999", counterparty="Vorjahr", booked_on="2025-12-31")                  # ausserhalb 2026
    add_tx(admin, ben, "70", counterparty="Kiosk", booked_on="2026-06-10")
    return lohn, karte, ben


def test_zeitraum():
    year = overview.period("2025", TODAY)
    assert (year["key"], year["rolling"], year["months"][0], year["months"][-1]) == ("2025", False, 2025 * 12, 2025 * 12 + 11)
    rolling = overview.period("", TODAY)
    # die zwölf abgeschlossenen Monate vor dem laufenden: Juli 2025 bis Juni 2026
    assert (rolling["key"], rolling["rolling"]) == ("12m", True)
    assert (rolling["months"][0], rolling["months"][-1]) == (2025 * 12 + 6, 2026 * 12 + 5)
    # Unsinn und die Zukunft fallen auf die Vorgabe zurück
    assert overview.period("2027", TODAY)["key"] == "12m" and overview.period("x", TODAY)["key"] == "12m"


def test_baum_je_eigentuemer(admin, make_user):
    fill(admin)
    me = user_of("admin")
    span, groups = build(me, "2026")
    assert span["key"] == "2026" and [g["holder"] for g in groups] == ["Anna Muster", "Ben Muster"]
    anna = groups[0]
    assert anna["accounts"] == ["Lohnkonto", "Karte"] and anna["n"] == 8 and not anna["single"]
    by = rows(anna)
    # Reihenfolge: Gehalt vor Ausgaben; Kategorien nach ihrer Ordnung, «ohne Kategorie» am Schluss
    assert [r["label"] for r in anna["rows"] if r["depth"] == 0] == ["type.salary", "type.expense"]
    expense = by["type.expense"]
    assert expense["months"] == [0, 1000, 10000, 8000, -2000, 8000, 4000, 0, 0, 0, 0, 0] and expense["total"] == 29000
    # Durchschnitt: Januar bis Juni (die erste Buchung liegt im Vorjahr) – der laufende Juli zählt nicht
    assert anna["counted"] == 6 and expense["avg"] == 4167
    assert by["Haushalt"]["total"] == 20000 and by["Haushalt"]["avg"] == 2667 and by["Haushalt"]["depth"] == 1
    assert by["Lebensmittel"]["parent"] == by["Haushalt"]["key"] and by["Lebensmittel"]["depth"] == 2
    # Gross- und Kleinschreibung trennt Gegenparteien nicht; die grösste zuerst
    parties = [r for r in anna["rows"] if r["parent"] == by["Lebensmittel"]["key"]]
    assert [(p["label"], p["total"], p["depth"]) for p in parties] == [("Migros", 17000, 3), ("Coop", 3000, 3)]
    # Kategorie ohne Unterkategorien und Buchungen ohne Kategorie: Gegenparteien gleich darunter
    assert by["Mobiliar"]["parent"] == by["Versicherungen"]["key"] and by["Mobiliar"]["depth"] == 2
    assert by["ov.no_party"]["parent"] == by["ov.no_category"]["key"] and "ov.no_sub" not in by
    assert by["type.salary"]["total"] == 500000 and by["type.salary"]["avg"] == 83333
    assert anna["total"] == 500000 - 29000 and anna["several"]
    # nur die oberste Ebene ist zu sehen
    assert all(r["shown"] == (r["depth"] == 0) for r in anna["rows"]) and not any(r["open"] for r in anna["rows"])
    assert rows(groups[1])["Kiosk"]["total"] == 7000 and groups[1]["counted"] == 1

    # rollierend: Juli 2025 bis Juni 2026 – der Juli fehlt; gezählt wird ab der ersten Buchung im Dezember 2025
    _, groups = build(me)
    anna = groups[0]
    assert rows(anna)["type.expense"]["total"] == 29000 - 4000 + 99900 and anna["counted"] == 7
    assert rows(anna)["Vorjahr"]["months"][5] == 99900

    # Filter nach Art und nach Kategorie (eine Gruppe nimmt ihre Unterkategorien mit)
    _, groups = build(me, "2026", "salary")
    only = groups[0]["rows"]
    assert [r["label"] for r in only if r["depth"] == 0] == ["type.salary"] and only[0]["open"] and only[1]["shown"]
    assert not groups[0]["several"] and groups[1]["rows"] == []
    _, groups = build(me, "2026", "", category("Haushalt"))
    assert rows(groups[0])["type.expense"]["total"] == 20000 and "Versicherungen" not in rows(groups[0])
    _, groups = build(me, "2026", "quatsch", 999999)
    assert rows(groups[0])["type.expense"]["total"] == 29000

    # ohne Recht am Haushalt nichts
    assert build(user_of(make_user("ohnehaushalt2", {"budget": 2}) and "ohnehaushalt2"))[1] == []


def test_private_konten_und_ohne_eigentuemer(admin, make_user):
    anna = make_user("annaausw", {"haushalt": 2, "controlling": 1})
    acc = add_account(admin, "Gemeinsam")
    add_tx(admin, acc, "25", counterparty="Bäcker", booked_on="2026-06-02")
    me, her = user_of("admin"), user_of("annaausw")
    # niemand hat Eigentümer erfasst: eine Auswertung über alle Konten
    _, groups = build(me, "2026")
    assert len(groups) == 1 and groups[0]["single"] and groups[0]["holder"] == "" and groups[0]["n"] == 1
    secret = add_account(anna, "Annas Geheimkonto", sharing="private", holder="Carla Geheim")
    add_tx(anna, secret, "400", counterparty="Juwelier", booked_on="2026-06-03")
    _, groups = build(me, "2026")
    assert len(groups) == 1 and groups[0]["single"] and "Juwelier" not in rows(groups[0])
    _, groups = build(her, "2026")
    assert [g["holder"] for g in groups] == ["Carla Geheim", ""] and not groups[0]["single"]
    assert rows(groups[0])["Juwelier"]["total"] == 40000 and groups[1]["accounts"] == ["Gemeinsam"]
    html = admin.get("/controlling?zeitraum=2026").text
    assert "Alle Konten" in html and "Juwelier" not in html and "Carla" not in html and "Geheimkonto" not in html


def test_fremdwaehrung(admin):
    with db.get() as conn:
        conn.executemany("INSERT INTO fx_rates VALUES (?,?,?)", [("CHF", "2020-01-01", 0.9)])
    eur = add_account(admin, "Euro", currency="EUR", holder="Anna Muster")
    usd = add_account(admin, "Dollar", currency="USD", holder="Anna Muster")
    add_tx(admin, eur, "50", counterparty="Bäcker", booked_on="2026-06-02")           # 50 EUR = 45 CHF
    add_tx(admin, usd, "10", counterparty="Shop", booked_on="2026-06-02")             # ohne Kurs
    _, groups = build(user_of("admin"), "2026")
    assert rows(groups[0])["type.expense"]["total"] == 4500 and groups[0]["incomplete"] and groups[0]["n"] == 1


def last_months():
    """Zwei Tage in den beiden abgeschlossenen Monaten vor heute."""
    first = date.today().replace(day=1)
    one = first - timedelta(days=1)
    two = one.replace(day=1) - timedelta(days=1)
    return two.replace(day=5).isoformat(), one.replace(day=5).isoformat()


def take(c, expect=200, **data):
    form = {"csrf": c.csrf, "eigentuemer": "anna muster", "zeitraum": "12m", "art": "", "kategorie": ""}
    form.update(data)
    r = c.post("/budget/zeile/vorlage", data=form, follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def field(html, name):
    return re.search(r'name="{}" value="([^"]*)"'.format(name), html).group(1)


def chosen(html, name):
    """Der gewählte Eintrag einer Auswahl."""
    select = re.search(r'<select name="{}"[^>]*>(.*?)</select>'.format(name), html, re.S).group(1)
    return re.search(r'<option value="([^"]*)" selected>', select).group(1)


def test_dashboard_und_uebernahme_ins_budget(admin, make_user):
    acc = add_account(admin, "Lohnkonto", holder="Anna Muster")
    food = category("Lebensmittel")
    before, last = last_months()
    add_tx(admin, acc, "300.40", counterparty="Migros", category_id=food, booked_on=before)
    add_tx(admin, acc, "100", counterparty="Migros", category_id=food, booked_on=last)
    add_tx(admin, acc, "60", counterparty="Coop Pronto 4711", category_id=food, booked_on=last)
    add_tx(admin, acc, "500", type="transfer", counterparty="Sparen", booked_on=last)
    html = admin.get("/controlling").text
    assert "Buchungen nach Eigentümer" in html and '<details class="card ov" data-ov="1" open>' in html
    assert "Durchschnitt über 2 Monate" in html and "Letzte 12 Monate" in html and "<b>Anna Muster</b>" in html
    haushalt = "expense/g{}".format(category("Haushalt"))
    sub = "{}/s{}".format(haushalt, food)
    assert 'name="take_avg" value="{}"'.format(sub) in html and 'name="take_total" value="{}"'.format(haushalt) in html
    # Arten und Überträge lassen sich nicht übernehmen
    assert 'value="expense"' not in re.sub(r"<option[^>]*>", "", html) and 'value="transfer/' not in html
    # die Unterebenen sind da, aber zugeklappt
    assert re.search(r'<tr class="d2" data-key="{}" data-parent="{}" hidden>'.format(re.escape(sub), re.escape(haushalt)), html)
    # Filter
    assert "Migros" not in admin.get("/controlling?art=salary").text and "Migros" in admin.get("/controlling?art=expense&kategorie={}".format(food)).text
    year = str(date.today().year)
    assert '<option value="{}" selected>'.format(year) in admin.get("/controlling?zeitraum=" + year).text

    # Durchschnitt einer Unterkategorie: (300.40 + 160) / 2 = 230.20, auf ganze gerundet – monatlich, variabel
    form = take(admin, take_avg=sub).text
    assert "Aus der Auswertung vorbelegt" in form and field(form, "name") == "Lebensmittel" and chosen(form, "grp") == "Haushalt"
    assert field(form, "fill") == "230.00" and field(form, "pattern") == "" and field(form, "year") == year
    assert '<option value="variable" selected>' in form and '<option value="M" selected>' in form
    assert '<option value="{}" selected>'.format(food) in form
    with db.get() as conn:
        assert budget.years(conn) == []                    # gespeichert ist noch nichts
    # Summe einer Gegenpartei: jährlich, unregelmässig, mit Stichwort
    form = take(admin, take_total=sub + "/p:coop pronto 4711").text
    assert field(form, "name") == "Coop Pronto 4711" and field(form, "fill") == "60.00" and field(form, "pattern") == "coop pronto 4711"
    assert '<option value="irregular" selected>' in form and '<option value="Y" selected>' in form
    # speichern – im Jahr, das im Formular steht
    r = admin.post("/budget/zeile/neu", data={"csrf": admin.csrf, "year": "2031", "name": "Lebensmittel", "block": "variable",
                                              "rhythm": "M", "fill": "230", "first": "1", "category_id": str(food)},
                   follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/budget?jahr=2031"
    with db.get() as conn:
        assert budget.years(conn) == [2031] and sum(budget.lines(conn, 2031)[0]["months"]) == 12 * 23000
    # ein Budget in der Zukunft gibt das Jahr vor
    assert field(take(admin, take_avg=sub).text, "year") == "2031"

    # was es nicht gibt oder nichts hergibt
    for bad in ({"take_avg": "expense"}, {"take_avg": "expense/g0"}, {"take_total": "transfer/g0"},
                {"take_avg": sub, "eigentuemer": "niemand"}, {"take_avg": sub, "art": "salary"}):
        r = take(admin, expect=303, **bad)
        assert r.headers["location"] == "/controlling"
    assert "nicht mehr" in admin.get("/controlling").text

    # ohne Schreibrecht am Budget keine Knöpfe und keine Vorlage; ohne Token auch nicht
    reader = make_user("auswleser", {"haushalt": 1, "controlling": 1, "budget": 1})
    html = reader.get("/controlling").text
    assert "Buchungen nach Eigentümer" in html and "take_avg" not in html and "Budgetzeile" not in html
    take(reader, expect=403, take_avg=sub)
    take(make_user("auswohne", {"budget": 2}), expect=303, take_avg=sub)       # sieht keinen Haushalt: nichts zu holen
    assert admin.post("/budget/zeile/vorlage", data={"take_avg": sub}, follow_redirects=False).status_code == 400
    # die Auswertung hat ihren eigenen Platz im Hauptmenü und steht nicht mehr auf der Übersicht
    start = admin.get("/").text
    assert '<a href="/controlling" class="">Controlling</a>' in start and "Buchungen nach Eigentümer" not in start
    assert start.index('href="/budget"') < start.index('href="/controlling"') < start.index('href="/depots"')
    assert '<a href="/controlling" class="active">Controlling</a>' in admin.get("/controlling").text
    # ohne Recht am Haushaltsbuch gibt es weder den Menüpunkt noch die Seite
    none = make_user("auswnix", {"budget": 2})
    assert "Controlling" not in none.get("/").text and none.get("/controlling").status_code == 403


def choose(c, holder, *shown, expect=303, **extra):
    data = {"csrf": c.csrf, "eigentuemer": holder, "konto": [str(i) for i in shown]}
    data.update(extra)
    r = c.post("/auswertung/konten", data=data, follow_redirects=False)
    assert r.status_code == expect, r.text
    return r


def hidden_of(name):
    with db.get() as conn:
        return {r[0] for r in conn.execute("SELECT h.account_id FROM overview_hidden h JOIN users u ON u.id=h.user_id "
                                           "WHERE u.username=?", (name,))}


def test_konten_je_eigentuemer_ausschliessen(admin, make_user):
    lohn, karte, ben = fill(admin)
    ben2 = add_account(admin, "Bens Sparkonto", kind="savings", holder="Ben Muster")
    anna = make_user("annawahl", {"haushalt": 1, "controlling": 1})
    secret = add_account(make_user("carlawahl", {"haushalt": 2}), "Carlas Konto", sharing="private", holder="Carla")
    me = user_of("admin")
    # bei Anna fällt die Karte weg: ihre Buchungen fehlen, ihr Name auch – bei Ben ändert sich nichts
    r = choose(admin, "anna muster", lohn, zeitraum="2026", art="expense", kategorie=str(category("Haushalt")))
    assert r.headers["location"] == "/controlling?zeitraum=2026&art=expense&kategorie={}".format(category("Haushalt"))
    assert hidden_of("admin") == {karte}
    _, groups = build(me, "2026")
    assert groups[0]["accounts"] == ["Lohnkonto"] and groups[0]["n"] == 6 and "Coop" not in rows(groups[0])
    assert rows(groups[0])["Migros"]["total"] == 12000 and groups[0]["n_hidden"] == 1
    assert [a["name"] for a in groups[0]["choices"]] == ["Lohnkonto", "Karte"]
    assert groups[1]["accounts"] == ["Bens Konto", "Bens Sparkonto"] and groups[1]["n_hidden"] == 0
    html = admin.get("/controlling?zeitraum=2026").text
    # je Eigentümer eine eigene Auswahl mit nur seinen Konten
    forms = re.findall(r'<form class="card" method="post" action="/auswertung/konten">(.*?)</form>', html, re.S)
    assert len(forms) == 2 and 'name="eigentuemer" value="anna muster"' in forms[0]
    assert re.findall(r'name="konto" value="(\d+)"( checked)?', forms[0]) == [(str(lohn), " checked"), (str(karte), "")]
    assert re.findall(r'name="konto" value="(\d+)"( checked)?', forms[1]) == [(str(ben), " checked"), (str(ben2), " checked")]
    assert html.count("Konten: 1 ausgeschlossen") == 1 and html.count("Konten: alle") == 1
    # die Übernahme ins Budget rechnet gleich
    sub = "expense/g{}/s{}".format(category("Haushalt"), category("Lebensmittel"))
    with db.get() as conn:
        _, values = overview.template(conn, me, t, {"take_total": sub, "zeitraum": "2026", "eigentuemer": "anna muster"}, TODAY)
    assert values["fill"] == "120.00"
    # die Auswahl gehört dem Benutzer allein
    assert build(user_of("annawahl"), "2026")[1][0]["n"] == 8 and "ausgeschlossen" not in anna.get("/controlling").text
    # Bens Auswahl berührt Annas nicht – und umgekehrt
    choose(admin, "ben muster", ben)
    assert hidden_of("admin") == {karte, ben2}
    choose(admin, "anna muster", karte)
    assert hidden_of("admin") == {lohn, ben2}
    # der erste Monat richtet sich nach dem, was bleibt; die Schreibweise des Namens wechselt nicht mit
    _, groups = build(me, "2026")
    assert [g["holder"] for g in groups] == ["Anna Muster", "Ben Muster"] and groups[0]["counted"] == 3
    # alle Konten eines Eigentümers weg: Sein Kasten bleibt, damit die Auswahl erreichbar ist
    choose(admin, "anna muster")
    _, groups = build(me, "2026")
    assert groups[0]["holder"] == "Anna Muster" and groups[0]["accounts"] == [] and groups[0]["rows"] == []
    assert groups[0]["n_hidden"] == 2 and groups[1]["n"] == 1
    html = admin.get("/controlling").text
    assert "Hier sind alle Konten ausgeschlossen" in html and "Konten: 2 ausgeschlossen" in html and "Carlas Konto" not in html
    with db.get() as conn:
        with pytest.raises(Exception):
            overview.template(conn, me, t, {"take_total": sub, "zeitraum": "2026", "eigentuemer": "anna muster"}, TODAY)
    # Konten anderer Eigentümer, fremde private Konten und Unsinn bleiben draussen; ungültige Filter kommen nicht in die Adresse
    r = choose(admin, "anna muster", lohn, karte, ben2, secret, 999999, zeitraum="2999", art="quatsch", kategorie="x")
    assert r.headers["location"] == "/controlling?zeitraum=12m" and hidden_of("admin") == {ben2}
    choose(admin, "carla", secret)
    choose(admin, "niemand")
    assert hidden_of("admin") == {ben2}
    # ein Eigentümer mit einem einzigen Konto hat keine Auswahl – ausser es ist ausgeschlossen
    solo = add_account(admin, "Einzelkonto", holder="Dora Solo")
    def has_choice(html):
        forms = re.findall(r'action="/auswertung/konten">(.*?)</form>', html, re.S)
        return any('name="eigentuemer" value="dora solo"' in form for form in forms)
    html = admin.get("/controlling").text
    assert "<b>Dora Solo</b>" in html and not has_choice(html)
    choose(admin, "dora solo")
    assert has_choice(admin.get("/controlling").text)
    choose(admin, "dora solo", solo)
    # auch wer nur liest, darf wählen; ohne Haushalt oder ohne Token nicht
    choose(anna, "anna muster", lohn)
    assert hidden_of("annawahl") == {karte}
    choose(make_user("wahlohne", {"budget": 2}), "anna muster", lohn, expect=403)
    assert admin.post("/auswertung/konten", data={"konto": str(lohn)}, follow_redirects=False).status_code == 400
    # mit dem Konto verschwindet die Auswahl
    with db.get() as conn:
        conn.execute("DELETE FROM transactions WHERE account_id=?", (karte,))
        conn.execute("DELETE FROM accounts WHERE id=?", (karte,))
    assert hidden_of("annawahl") == set() and hidden_of("admin") == {ben2}


def test_controlling_ohne_konten(admin):
    html = admin.get("/controlling").text
    assert "<h1>Controlling</h1>" in html and "Buchungen nach Eigentümer" not in html and "Neues Konto" in html


def test_controlling_hat_ein_eigenes_recht(admin, make_user):
    """Controlling steht in der Rechteverwaltung: Wer es sehen soll, braucht das Recht – das Haushaltsbuch allein
    reicht nicht mehr, und umgekehrt geht es auch ohne."""
    form = admin.get("/admin/benutzer/neu").text
    assert 'name="right_1_controlling" value="1"' in form and ">Controlling</th>" in form
    only_ledger = make_user("nurhaushalt", {"haushalt": 2})
    assert only_ledger.get("/controlling").status_code == 403 and 'href="/controlling"' not in only_ledger.get("/").text
    only_view = make_user("nurcontrolling", {"controlling": 1})
    assert only_view.get("/controlling").status_code == 200 and only_view.get("/haushalt").status_code == 403
    start = only_view.get("/").text
    assert '<a href="/controlling" class="">Controlling</a>' in start
    # keine Kachel auf der Übersicht: Controlling ist eine Auswertung, kein Bereich mit eigenen Kennzahlen
    assert start.count('href="/controlling"') == 1
