"""Etappe E7: Sparziele – Rate, Stand aus den Buchungen, Urteil."""
import pytest

from app import db, goals

from .test_geld import clean  # noqa: F401
from .test_haushalt import add_account, add_tx

pytestmark = pytest.mark.usefixtures("clean")


def goal(**kw):
    base = {"name": "Ziel", "amount": "3000", "start_on": "2026-03-01", "due_on": "2026-04-30"}
    base.update(kw)
    with db.get() as conn:
        return goals.save(conn, base, 1)


def view(today, user=1):
    with db.get() as conn:
        return {g["name"]: g for g in goals.overview(conn, user, today)}


def test_rate_aus_den_wirklichen_sparmonaten():
    goal(name="Zwei Monate")                                        # März und April: 3'000 ÷ 2
    goal(name="Mit Polster", amount="5000", saved_start="1400", start_on="2026-01-15", due_on="2026-06-30")
    goal(name="Ein Monat", amount="2500", start_on="2026-01-01", due_on="2026-01-31")
    goal(name="Über den Jahreswechsel", amount="1200", start_on="2025-11-01", due_on="2026-02-28")
    g = view("2026-03-10")
    assert (g["Zwei Monate"]["months"], g["Zwei Monate"]["plan_rate"]) == (2, 150000)
    assert (g["Mit Polster"]["months"], g["Mit Polster"]["plan_rate"]) == (6, 60000)
    assert g["Ein Monat"]["plan_rate"] == 250000 and g["Über den Jahreswechsel"]["plan_rate"] == 30000
    with db.get() as conn:
        assert goals.monthly_plan(conn, 1, 2026) == [250000 + 60000 + 30000, 60000 + 30000, 150000 + 60000, 150000 + 60000,
                                                     60000, 60000] + [0] * 6
        assert goals.monthly_plan(conn, 1, 2025) == [0] * 10 + [30000, 30000]
    for bad, key in (({"amount": "0"}, "goal.err_amount"), ({"due_on": "2026-02-01"}, "goal.err_dates"), ({"name": ""}, "hh.name_required"),
                     ({"amount": "viel"}, "hh.amount_invalid"), ({"start_on": "irgendwann"}, "hh.date_invalid")):
        with pytest.raises(Exception) as info:
            goal(**bad)
        assert info.value.key == key


def test_stand_und_urteil(admin):
    spar = add_account(admin, "Sparkonto", kind="savings")
    with db.get() as conn:
        for name, saved in (("Ohne Konto", "1500"), ("Im Rückstand", "0")):
            goals.save(conn, {"name": name, "amount": "3000", "saved_start": saved, "start_on": "2026-01-01", "due_on": "2026-06-30"}, 1)
        goals.save(conn, {"name": "Ferien", "amount": "2400", "start_on": "2026-01-01", "due_on": "2026-06-30",
                          "account_id": str(spar), "pattern": "Ferien"}, 1)
    add_tx(admin, spar, "400", direction="in", type="transfer", counterparty="Lohnkonto", text="Sparen Ferien", booked_on="2026-01-28")
    add_tx(admin, spar, "400", direction="in", type="transfer", counterparty="Lohnkonto", text="Sparen FERIEN", booked_on="2026-02-28")
    add_tx(admin, spar, "999", direction="in", type="transfer", counterparty="Lohnkonto", text="Anderes", booked_on="2026-02-28")
    add_tx(admin, spar, "400", direction="in", type="transfer", counterparty="Lohnkonto", text="Sparen Ferien", booked_on="2025-12-28")  # vor dem Start
    g = view("2026-03-10")
    assert (g["Ferien"]["saved"], g["Ferien"]["open"], g["Ferien"]["percent"]) == (80000, 160000, 33)
    # Soll bis Ende März: 3 Raten zu 400; die laufende darf noch fehlen -> im Plan
    assert (g["Ferien"]["expected"], g["Ferien"]["state"]) == (120000, "ahead")
    assert (g["Ferien"]["months_left"], g["Ferien"]["rate_now"]) == (4, 40000)          # März bis Juni
    # ohne Konto bleibt der Stand, wie er eingetragen ist – bis man ihn nachführt, gilt das Ziel als im Rückstand
    assert (g["Ohne Konto"]["saved"], g["Ohne Konto"]["expected"], g["Ohne Konto"]["state"]) == (150000, 225000, "behind")
    assert (g["Im Rückstand"]["state"], g["Im Rückstand"]["rate_now"]) == ("behind", 75000)   # 3'000 auf 4 Monate statt 500
    late = view("2026-08-01")
    assert late["Ferien"]["state"] == "overdue" and late["Ferien"]["months_left"] == 0 and late["Ferien"]["rate_now"] == 160000
    add_tx(admin, spar, "1600", direction="in", type="transfer", counterparty="Lohnkonto", text="Rest Ferien", booked_on="2026-06-01")
    assert view("2026-06-10")["Ferien"]["state"] == "reached" and view("2026-06-10")["Ferien"]["percent"] == 100


def test_mehrere_ziele_auf_einem_konto(admin):
    spar = add_account(admin, "Sparkonto", kind="savings")
    with db.get() as conn:
        for name, amount, due in (("Später", "2000", "2026-12-31"), ("Früher", "1000", "2026-06-30")):
            goals.save(conn, {"name": name, "amount": amount, "start_on": "2026-01-01", "due_on": due, "account_id": str(spar)}, 1)
    add_tx(admin, spar, "1500", direction="in", type="transfer", counterparty="Lohnkonto", booked_on="2026-02-01")
    g = view("2026-03-01")
    assert (g["Früher"]["saved"], g["Später"]["saved"]) == (100000, 50000)     # das früher fällige wird zuerst gefüllt
    add_tx(admin, spar, "300", counterparty="Reisebüro", booked_on="2026-02-15")           # eine Entnahme mindert den Stand
    g = view("2026-03-01")
    assert (g["Früher"]["saved"], g["Später"]["saved"]) == (100000, 20000)


def test_seiten_und_rechte(admin, make_user):
    spar = add_account(admin, "Sparkonto", kind="savings")
    assert "Noch kein Sparziel" in admin.get("/planung").text
    r = admin.post("/planung/neu", data={"csrf": admin.csrf, "name": "Japan", "topic": "Ferien", "amount": "30'000", "saved_start": "22000",
                                         "start_on": "2026-01-01", "due_on": "2026-09-30", "account_id": str(spar)})
    assert "Sparziel «Japan» ist gespeichert" in r.text and "CHF 22’000.00 / 30’000.00" in r.text and "Sparkonto" in r.text
    with db.get() as conn:
        gid = conn.execute("SELECT id FROM goals").fetchone()[0]
    html = admin.get("/planung/{}".format(gid)).text
    assert 'name="amount" value="30000.00"' in html and 'name="saved_start" value="22000.00"' in html
    r = admin.post("/planung/neu", data={"csrf": admin.csrf, "name": "Falsch", "amount": "100", "start_on": "2026-05-01", "due_on": "2026-01-01"})
    assert r.status_code == 400 and "Die Fälligkeit liegt vor dem Start" in r.text and 'value="Falsch"' in r.text
    r = admin.post("/planung/{}".format(gid), data={"csrf": admin.csrf, "name": "Japan", "amount": "30000", "saved_start": "22000",
                                                    "start_on": "2026-01-01", "due_on": "2026-09-30", "done": "1"})
    assert ">bezahlt<" in r.text
    with db.get() as conn:
        assert goals.monthly_plan(conn, 1, 2026) == [0] * 12                      # bezahlte Ziele brauchen keine Rate mehr

    reader, nobody = make_user("zielleser", {"planung": 1}), make_user("ohneplanung", {"haushalt": 2})
    assert "Japan" in reader.get("/planung").text and "Neues Sparziel" not in reader.get("/planung").text
    assert reader.get("/planung/neu").status_code == 403 and reader.get("/planung/{}".format(gid)).status_code == 403
    assert reader.post("/planung/{}".format(gid), data={"csrf": reader.csrf, "action": "delete"}).status_code == 403
    assert nobody.get("/planung").status_code == 403
    assert "ist gelöscht" in admin.post("/planung/{}".format(gid), data={"csrf": admin.csrf, "action": "delete"}).text
    assert admin.get("/planung/{}".format(gid)).status_code == 404


def test_ziel_auf_privatem_konto_bleibt_privat(admin, make_user):
    anna = make_user("annaziel", {"haushalt": 2, "planung": 2})
    secret = add_account(anna, "Annas Sparkonto", sharing="private")
    anna.post("/planung/neu", data={"csrf": anna.csrf, "name": "Überraschung", "amount": "500", "start_on": "2026-01-01",
                                    "due_on": "2026-12-31", "account_id": str(secret)})
    assert "Überraschung" in anna.get("/planung").text
    assert "Überraschung" not in admin.get("/planung").text and "Annas Sparkonto" not in admin.get("/planung/neu").text
    with db.get() as conn:
        gid = conn.execute("SELECT id FROM goals").fetchone()[0]
        admin_id = conn.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
        assert goals.monthly_plan(conn, admin_id, 2026) == [0] * 12            # auch nicht in der Summe fürs Budget
    assert admin.get("/planung/{}".format(gid)).status_code == 404
    # ein fremdes privates Konto lässt sich einem Ziel nicht unterschieben
    admin.post("/planung/neu", data={"csrf": admin.csrf, "name": "Versuch", "amount": "500", "start_on": "2026-01-01",
                                     "due_on": "2026-12-31", "account_id": str(secret)})
    with db.get() as conn:
        assert conn.execute("SELECT account_id FROM goals WHERE name='Versuch'").fetchone()[0] is None


def test_sparziel_mit_referenz_als_stichwort(admin):
    spar = add_account(admin, "Sparkonto", kind="savings")
    with db.get() as conn:
        goals.save(conn, {"name": "Auto", "amount": "2400", "start_on": "2026-01-01", "due_on": "2026-06-30",
                          "account_id": str(spar), "pattern": "Ziel 4711-08"}, 1)
        assert conn.execute("SELECT pattern FROM goals WHERE name='Auto'").fetchone()[0] == "ziel 4711 08"
    add_tx(admin, spar, "400", direction="in", type="transfer", counterparty="Lohnkonto", text="Dauerauftrag Ziel 4711/08", booked_on="2026-01-28")
    add_tx(admin, spar, "300", direction="in", type="transfer", counterparty="Lohnkonto", text="Dauerauftrag Ziel 4712/08", booked_on="2026-01-28")
    assert view("2026-03-10")["Auto"]["saved"] == 40000


def test_sparziel_ohne_budget(admin):
    """Ein Sparziel kann aus dem Budget herausgenommen werden: Es bleibt bei den Sparzielen, seine Rate fehlt im Budget."""
    with db.get() as conn:
        ferien = goals.save(conn, {"name": "Ferien", "amount": "2400", "start_on": "2026-01-01", "due_on": "2026-12-31"}, 1)
        auto = goals.save(conn, {"name": "Auto", "amount": "6000", "start_on": "2026-01-01", "due_on": "2026-12-31",
                                 "in_budget": "0"}, 1)
        assert goals.monthly_plan(conn, 1, 2026) == [20000] * 12
        assert [g["name"] for g in goals.overview(conn, 1, "2026-03-15")] == ["Ferien", "Auto"]
    form = admin.get("/planung/{}".format(auto)).text
    assert '<select name="in_budget">' in form and '<option value="0" selected>' in form
    assert '<option value="0" selected>' not in admin.get("/planung/{}".format(ferien)).text
    page = admin.get("/planung").text
    assert page.count("nicht im Budget") == 1 and "<h1>Sparziele</h1>" in page
    assert '>Sparziele</a>' in page                                           # so heisst der Bereich jetzt auch im Menü
    # wieder hineinnehmen
    r = admin.post("/planung/{}".format(auto), data={"csrf": admin.csrf, "name": "Auto", "amount": "6000", "start_on": "2026-01-01",
                                                     "due_on": "2026-12-31", "in_budget": "1"})
    assert r.status_code == 200
    with db.get() as conn:
        assert goals.monthly_plan(conn, 1, 2026) == [70000] * 12
