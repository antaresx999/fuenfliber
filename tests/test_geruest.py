"""Etappe E0: Anmeldung, Rechte je Modul, Benutzerverwaltung, Sitzungen."""
from fastapi.testclient import TestClient

from app import db, modules
from app.main import app

from .conftest import ADMIN, GERMAN, csrf_of, login, user_id


def test_healthz(anon):
    assert anon.get("/healthz").json()["status"] == "ok"


def test_ohne_anmeldung_geht_es_zur_anmeldung(anon):
    for path in ["/", "/konto", "/admin/benutzer"] + [m["path"] for m in modules.MODULES]:
        r = anon.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login?next=" + path, path


def test_anmeldung_falsch_und_richtig(anon):
    assert login(anon, "admin", "falsch").status_code == 401
    assert login(anon, "gibtesnicht", "falsch").status_code == 401
    assert login(anon, *ADMIN).status_code == 303
    assert "Hallo Administrator" in anon.get("/").text


def test_anmeldung_wird_gedrosselt(anon):
    for _ in range(10):
        assert login(anon, "admin", "falsch").status_code == 401
    assert login(anon, *ADMIN).status_code == 429


def test_formulare_brauchen_das_token(admin):
    r = admin.post("/admin/benutzer/neu", data={"username": "ohne", "password": "x" * 12})
    assert r.status_code == 400 and "abgelaufen" in r.text
    r = admin.post("/logout", data={"csrf": "falsch"})
    assert r.status_code == 400


def test_weiterleitung_nach_der_anmeldung_bleibt_im_programm(anon):
    tok = csrf_of(anon)
    r = anon.post("/login", data={"username": ADMIN[0], "password": ADMIN[1], "csrf": tok,
                                  "next": "//boese.example"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"


def test_administrator_sieht_alle_module(admin):
    html = admin.get("/").text
    for m in modules.MODULES:
        assert 'href="{}"'.format(m["path"]) in html
        assert admin.get(m["path"]).status_code == 200
    assert admin.get("/admin/benutzer").status_code == 200


def test_rechte_je_modul(admin, make_user):
    c = make_user("lea", {"haushalt": 1, "budget": 2})
    html = c.get("/").text
    assert 'href="/haushalt"' in html and 'href="/budget"' in html
    for m in modules.MODULES:
        expected = 200 if m["key"] in ("haushalt", "budget") else 403
        assert c.get(m["path"]).status_code == expected, m["key"]
        if expected == 403:
            assert 'href="{}"'.format(m["path"]) not in html
    assert "Neues Konto" not in c.get("/haushalt").text       # nur lesen: keine Knöpfe zum Ändern
    assert "Zeilen übernehmen aus" in c.get("/budget").text      # schreiben: darf ein Budget anlegen
    assert c.get("/admin/benutzer").status_code == 403
    assert c.post("/admin/benutzer/neu", data={"csrf": c.csrf, "username": "x1", "password": "x" * 12}).status_code == 403

    # In der Datenbank stehen genau diese zwei Rechte
    with db.get() as conn:
        user = db.one(conn, "SELECT * FROM users WHERE username='lea'")
        rights = modules.rights_of(conn, user, 1)
        assert modules.rights_of(conn, user, 2) == dict.fromkeys(rights, 0) == modules.rights_of(conn, user, None)
    assert rights == {"haushalt": 1, "budget": 2, "controlling": 0, "depot": 0, "kredit": 0, "planung": 0, "steuer": 0, "import": 0}


def test_recht_schreiben_wird_verlangt(admin, make_user):
    """Der Wächter für Schreibwege, den die Module ab E1 benutzen."""
    from fastapi import HTTPException
    from starlette.requests import Request

    from app import web

    def as_user(rights):
        request = Request({"type": "http", "method": "POST", "path": "/x", "headers": [], "session": {}})
        request.scope["_user"] = {"id": 1, "role": "user", "rights": rights, "tenant": {"id": 1, "name": "Familie"}}
        return request

    assert web.require_module(as_user({"haushalt": 2}), "haushalt", write=True)
    for rights, key in [({"haushalt": 1}, "error.no_write"), ({}, "error.no_access")]:
        try:
            web.require_module(as_user(rights), "haushalt", write=True)
            raise AssertionError("hätte abweisen müssen")
        except HTTPException as exc:
            assert exc.status_code == 403 and exc.detail == key


def test_ohne_rechte_gibt_es_einen_hinweis(admin, make_user):
    c = make_user("niemand")
    assert "Noch kein Modul freigegeben" in c.get("/").text


def test_rechte_aendern_wirkt_sofort(admin, make_user):
    c = make_user("tim", {"depot": 1})
    page = c.get("/depots").text
    assert "Noch kein Depot" in page and "Neues Depot" not in page and c.get("/steuern").status_code == 403
    uid = user_id(admin, "tim")
    r = admin.post("/admin/benutzer/{}".format(uid), data={
        "csrf": admin.csrf, "action": "save", "display_name": "Tim", "role": "user", "active": "1",
        "member_1": "1", "right_1_depot": "0", "right_1_steuer": "2"}, follow_redirects=False)
    assert r.status_code == 303
    assert c.get("/depots").status_code == 403 and c.get("/steuern").status_code == 200
    edit = admin.get("/admin/benutzer/{}".format(uid)).text
    assert 'name="right_1_steuer" value="2" aria-label="Familie – Steuern: Schreiben" checked' in edit
    assert 'name="right_1_depot" value="0" aria-label="Familie – Depots: Kein Zugriff" checked' in edit


def test_benutzer_anlegen_prueft_eingaben(admin):
    def create(**kw):
        data = {"csrf": admin.csrf, "username": "neu1", "password": "lang-genug-123", "role": "user"}
        data.update(kw)
        return admin.post("/admin/benutzer/neu", data=data).text

    assert "mindestens 10 Zeichen" in create(password="kurz")
    assert "2 bis 40 Zeichen" in create(username="mit leerzeichen")
    assert "gibt es schon" in create(username="ADMIN")
    assert "ist angelegt" in create(username="neu_1")


def test_sperren_beendet_die_sitzung(admin, make_user):
    c = make_user("gesperrt", {"haushalt": 2})
    uid = user_id(admin, "gesperrt")
    admin.post("/admin/benutzer/{}".format(uid), data={"csrf": admin.csrf, "action": "save", "role": "user",
                                                       "member_1": "1", "right_1_haushalt": "2"})   # ohne active = gesperrt
    assert c.get("/", follow_redirects=False).status_code == 303
    assert login(TestClient(app, headers=GERMAN), "gesperrt", "benutzer-passwort").status_code == 401
    assert "gesperrt</div>" in admin.get("/admin/benutzer").text


def test_passwortwechsel_meldet_andere_geraete_ab(admin, make_user):
    c1 = make_user("zwei", {"haushalt": 1})
    c2 = TestClient(app, headers=GERMAN)
    assert login(c2, "zwei", "benutzer-passwort").status_code == 303

    def change(**kw):
        data = {"csrf": c1.csrf, "action": "password", "current": "benutzer-passwort",
                "password": "ganz-neues-passwort", "repeat": "ganz-neues-passwort"}
        data.update(kw)
        return c1.post("/konto", data=data).text

    assert "stimmt nicht" in change(current="falsch")
    assert "stimmen nicht überein" in change(repeat="anders-anders")
    assert "mindestens 10 Zeichen" in change(password="kurz", repeat="kurz")
    assert c2.get("/", follow_redirects=False).status_code == 200      # bis hier hat sich nichts geändert
    assert "ist geändert" in change()
    assert c1.get("/", follow_redirects=False).status_code == 200      # dieses Gerät bleibt angemeldet
    assert c2.get("/", follow_redirects=False).status_code == 303      # das andere nicht
    assert login(c2, "zwei", "benutzer-passwort").status_code == 401
    assert login(c2, "zwei", "ganz-neues-passwort").status_code == 303


def test_administrator_setzt_passwort(admin, make_user):
    c = make_user("vergessen")
    uid = user_id(admin, "vergessen")
    r = admin.post("/admin/benutzer/{}".format(uid), data={"csrf": admin.csrf, "action": "password",
                                                           "password": "vom-admin-gesetzt"})
    assert "ist gesetzt" in r.text
    assert c.get("/", follow_redirects=False).status_code == 303
    assert login(c, "vergessen", "vom-admin-gesetzt").status_code == 303


def test_der_letzte_administrator_bleibt(admin, make_user):
    me = user_id(admin, "admin")
    url = "/admin/benutzer/{}".format(me)
    # sich selbst herabstufen, sperren oder löschen geht nie
    assert "eigene Konto" in admin.post(url, data={"csrf": admin.csrf, "action": "save", "role": "user", "active": "1"}).text
    assert "eigene Konto" in admin.post(url, data={"csrf": admin.csrf, "action": "save", "role": "admin"}).text
    assert "eigene Konto" in admin.post(url, data={"csrf": admin.csrf, "action": "delete"}).text
    assert admin.get("/admin/benutzer").status_code == 200

    # ein zweiter Administrator darf den ersten herabstufen – danach ist er selbst der letzte
    second = make_user("chefin", role="admin")
    assert "ist gespeichert" in second.post(url, data={"csrf": second.csrf, "action": "save", "role": "user",
                                                       "active": "1"}).text
    assert admin.get("/admin/benutzer").status_code == 403
    # zurückstellen, damit die übrigen Tests ihren Administrator behalten
    second.post(url, data={"csrf": second.csrf, "action": "save", "role": "admin", "active": "1"})
    assert admin.get("/admin/benutzer").status_code == 200


def test_benutzer_loeschen(admin, make_user):
    c = make_user("weg", {"haushalt": 1})
    uid = user_id(admin, "weg")
    r = admin.post("/admin/benutzer/{}".format(uid), data={"csrf": admin.csrf, "action": "delete"})
    assert "ist gelöscht" in r.text
    assert c.get("/", follow_redirects=False).status_code == 303
    with db.get() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_rights WHERE user_id=?", (uid,)).fetchone()[0] == 0
    assert admin.get("/admin/benutzer/{}".format(uid)).status_code == 404


def test_unbekannte_adressen(admin):
    assert admin.get("/gibtesnicht").status_code == 404
    r = admin.get("/admin/benutzer/abc")
    assert r.status_code == 404 and "Diese Seite gibt es nicht" in r.text


def test_schutz_kopfzeilen(anon):
    r = anon.get("/login")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
