"""Seiten des Gerüsts: Anmeldung, Dashboard, Module, eigenes Konto, Benutzerverwaltung."""
import re
import time
from urllib.parse import urlencode

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from . import backup, classify, config, db, fx, i18n, ledger, llm, modules, money, overview, tenants, totp, wealth
from .security import (DUMMY_HASH, code_limiter, hash_password, login_limiter, require_csrf, verify_password)
from .web import (client_ip, current_user, flash, lang_of, render, require_admin, require_module,
                  require_tenant_admin, require_user, sign_in, tr)

router = APIRouter()

USERNAME = re.compile(r"[A-Za-z0-9._@_\-]{2,40}")


def back(url):
    return RedirectResponse(url, status_code=303)


def _safe_next(url):
    return url if url and url.startswith("/") and not url.startswith("//") and "\\" not in url else "/"


# --------------------------------------------------------------------------- #
# Anmeldung und Sprache
# --------------------------------------------------------------------------- #

@router.get("/login")
def login_form(request: Request, next: str = "/"):
    if current_user(request):
        return back(_safe_next(next))
    return render(request, "login.html", {"next": _safe_next(next)})


@router.post("/login")
def login(request: Request, username: str = Form(""), password: str = Form(""), next: str = Form("/"),
          csrf: str = Form("")):
    require_csrf(request, csrf)
    next = _safe_next(next)
    if not login_limiter.allow(client_ip(request)):
        return render(request, "login.html", {"next": next, "error": "login.throttled"}, status=429)
    with db.get() as conn:
        user = db.one(conn, "SELECT * FROM users WHERE username=? AND active=1", (username.strip(),))
        if not verify_password(password, user["password_hash"] if user else DUMMY_HASH) or not user:
            return render(request, "login.html", {"next": next, "error": "login.error", "username": username},
                          status=401)
        if user["totp_on"]:      # das Passwort stimmt – angemeldet ist erst, wer auch den Code kennt
            request.session.clear()
            request.session["pending"] = {"uid": user["id"], "epoch": user["session_epoch"], "at": int(time.time()), "next": next}
            return back("/login/code")
        conn.execute("UPDATE users SET last_login=datetime('now') WHERE id=?", (user["id"],))
    sign_in(request, user)
    return back(next)


PENDING_SECONDS = 600


def _pending(request):
    """Wer das Passwort schon richtig eingegeben hat und noch den Code schuldet – höchstens zehn Minuten lang."""
    pending = request.session.get("pending")
    if not isinstance(pending, dict) or time.time() - pending.get("at", 0) > PENDING_SECONDS:
        request.session.pop("pending", None)
        return None
    return pending


@router.get("/login/code")
def login_code_form(request: Request):
    if current_user(request):
        return back("/")
    if not _pending(request):
        return back("/login")
    return render(request, "login_code.html")


@router.post("/login/code")
def login_code(request: Request, code: str = Form(""), csrf: str = Form("")):
    require_csrf(request, csrf)
    pending = _pending(request)
    if not pending:
        return back("/login")
    # Gedrosselt wird hier je Konto, nicht je Adresse: Wer so weit kommt, kennt das Passwort schon.
    if not code_limiter.allow(pending["uid"]):
        return render(request, "login_code.html", {"error": "login.throttled"}, status=429)
    with db.get() as conn:
        user = db.one(conn, "SELECT * FROM users WHERE id=? AND active=1 AND session_epoch=? AND totp_on=1",
                      (pending["uid"], pending["epoch"]))
        if not user:
            request.session.pop("pending", None)
            return back("/login")
        result = totp.check(conn, user, code)
        if not result:
            return render(request, "login_code.html", {"error": "login.code_wrong"}, status=401)
        conn.execute("UPDATE users SET last_login=datetime('now') WHERE id=?", (user["id"],))
    code_limiter.hits.pop(user["id"], None)
    sign_in(request, user)
    if result[0] == "recovery":
        flash(request, "login.recovery_used", "error" if result[1] < 3 else "ok", n=result[1])
    return back(_safe_next(pending.get("next")))


@router.post("/logout")
def logout(request: Request, csrf: str = Form("")):
    require_csrf(request, csrf)
    request.session.clear()
    return back("/login")


@router.post("/sprache")
def set_language(request: Request, lang: str = Form(""), next: str = Form("/"), csrf: str = Form("")):
    require_csrf(request, csrf)
    resp = back(_safe_next(next))
    if lang in i18n.LANGS:
        user = current_user(request)
        if user:
            with db.get() as conn:
                conn.execute("UPDATE users SET lang=? WHERE id=?", (lang, user["id"]))
        resp.set_cookie("lang", lang, max_age=365 * 86400, samesite="lax", secure=config.COOKIE_SECURE,
                        httponly=True)
    return resp


MANAGE = "/mandant/verwaltung"


@router.post("/mandant")
def switch_tenant(request: Request, mandant: int = Form(0), next: str = Form("/"), csrf: str = Form("")):
    """Wechselt den Mandanten, in dem der Benutzer arbeitet. Er bleibt auf der Seite, auf der er war, sofern er sie
    dort sehen darf: im selben Modul (dessen Startseite – eine einzelne Buchung gibt es im anderen Mandanten nicht),
    sonst auf der Übersicht."""
    require_csrf(request, csrf)
    user = require_user(request)
    chosen = tenants.pick([row for row in user["tenants"] if row["id"] == mandant])      # nur einer der eigenen
    if not chosen:
        raise HTTPException(404, "error.404")
    with db.get() as conn:
        tenants.remember(conn, user["id"], chosen["id"])
        rights = modules.rights_of(conn, user, chosen["id"])
    request.session["tenant"] = chosen["id"]
    request.scope.pop("_user", None)
    path = _safe_next(next).split("?")[0]
    for module in modules.MODULES:
        if path == module["path"] or path.startswith(module["path"] + "/"):
            return back(module["path"] if rights.get(module["key"], modules.NONE) >= modules.READ else "/")
    if path.startswith(MANAGE):         # die Verwaltung des Mandanten: nur, wer auch den neuen verwaltet
        return back(MANAGE if chosen["role"] == "admin" else "/")
    return back(path if path.startswith(("/admin/", "/konto")) else "/")


# --------------------------------------------------------------------------- #
# Dashboard und Module
# --------------------------------------------------------------------------- #

@router.get("/")
def dashboard(request: Request):
    user = require_user(request)
    with db.get() as conn:
        tiles = [{"module": m, "level": user["rights"][m["key"]],
                  "figures": modules.summary(conn, user, m["key"], lambda key, **kw: tr(request, key, **kw))}
                 for m in modules.tiles(user["rights"])]
        backup_state = backup.status(conn) if user["role"] == "admin" else None
        total = wealth.parts(conn, user)
        holders = wealth.by_holder(conn, user)
        across = wealth.across(conn, user)
    return render(request, "dashboard.html", {"tiles": tiles, "backup_state": backup_state, "wealth": total,
                                              "holders": holders, "across": across})


@router.get("/controlling")
def controlling(request: Request, zeitraum: str = "", art: str = "", kategorie: str = ""):
    """Buchungen nach Eigentümer, Monat für Monat – mit Übernahme ins Budget."""
    user = require_module(request, "controlling")
    t = lambda key, **kw: tr(request, key, **kw)      # noqa: E731
    with db.get() as conn:
        category_id = ledger._int(kategorie)
        span, flows = overview.build(conn, user, t, zeitraum, art, category_id)
        ov = {"period": span, "groups": flows, "type": art if art in ledger.TYPES else "", "category_id": category_id,
              "years": overview.years(conn, user["id"]) if flows else [], "TYPES": overview.ORDER, "ROLLING": overview.ROLLING,
              "categories": ledger.categories(conn, user["id"]) if flows else [], "base": ledger.base_currency(conn),
              "can_budget": user["rights"].get("budget", modules.NONE) >= modules.WRITE}
    # «Neues Konto» im leeren Zustand nur für den, der im Haushaltsbuch schreiben darf
    return render(request, "controlling.html", {"ov": ov, "can_write": user["rights"].get("haushalt", modules.NONE) >= modules.WRITE})


@router.post("/auswertung/konten")
async def overview_accounts(request: Request):
    """Welche Konten eines Eigentümers in der Auswertung «Buchungen nach Eigentümer» zählen – nur für den Benutzer."""
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, "controlling")
    with db.get() as conn:
        overview.set_shown(conn, user["id"], str(form.get("eigentuemer", "")), {ledger._int(v) for v in form.getlist("konto")})
    # zurück zur selben Ansicht; in die Adresse kommen nur geprüfte Werte
    query = {"zeitraum": overview.period(str(form.get("zeitraum", "")))["key"]}
    if form.get("art") in ledger.TYPES:
        query["art"] = form.get("art")
    if ledger._int(form.get("kategorie")):
        query["kategorie"] = ledger._int(form.get("kategorie"))
    return back("/controlling?{}".format(urlencode(query)))


@router.get("/api/vermoegen/verlauf")
def api_wealth_history(request: Request, range: str = "1y", teile: str = ""):
    user = current_user(request)
    if not user:
        return JSONResponse({"error": "401"}, status_code=401)
    with db.get() as conn:
        return {"points": wealth.history(conn, user, wealth.RANGES.get(range, 366), include=wealth.chosen(teile))}


def _module_page(key):
    def page(request: Request):
        user = require_module(request, key)
        return render(request, "module.html", {"module": modules.BY_KEY[key], "level": user["rights"][key]})
    return page


# Solange ein Modul nicht gebaut ist, zeigt seine Adresse, was kommt.
for _m in modules.MODULES:
    if _m.get("built"):
        continue
    router.add_api_route(_m["path"], _module_page(_m["key"]), methods=["GET"], name="modul_" + _m["key"])


# --------------------------------------------------------------------------- #
# Eigenes Konto
# --------------------------------------------------------------------------- #

def _totp_row(conn, user):
    return db.one(conn, "SELECT id, username, password_hash, totp_secret, totp_on, totp_step FROM users WHERE id=?", (user["id"],))


@router.get("/konto")
def account(request: Request):
    user = require_user(request)
    with db.get() as conn:
        row = _totp_row(conn, user)
        left = conn.execute("SELECT COUNT(*) FROM recovery_codes WHERE user_id=? AND used_at IS NULL", (user["id"],)).fetchone()[0]
    return render(request, "account.html", {"totp_pending": bool(row["totp_secret"]) and not row["totp_on"], "codes_left": left})


@router.get("/konto/zweiter-faktor")
def totp_setup_form(request: Request, error: str = None, status: int = 200):
    """Einrichten, zweiter Schritt: QR-Code scannen und mit einem Code bestätigen."""
    user = require_user(request)
    with db.get() as conn:
        row = _totp_row(conn, user)
    if row["totp_on"] or not row["totp_secret"]:
        return back("/konto")
    address = totp.uri(row["totp_secret"], row["username"], config.SITE_NAME)
    return render(request, "konto_faktor.html", {"qr": totp.qr_data_uri(address), "secret": totp.grouped(row["totp_secret"]),
                                                 "error": error}, status=status)


@router.post("/konto/zweiter-faktor")
def totp_setup(request: Request, code: str = Form(""), csrf: str = Form("")):
    require_csrf(request, csrf)
    user = require_user(request)
    with db.get() as conn:
        row = _totp_row(conn, user)
        if row["totp_on"] or not row["totp_secret"]:
            return back("/konto")
        step = totp.verify(row["totp_secret"], code)
        if step:
            conn.execute("UPDATE users SET totp_on=1, totp_step=? WHERE id=?", (step, user["id"]))
            codes = totp.store_recovery_codes(conn, user["id"])
    if not step:
        return totp_setup_form(request, error="account.totp_wrong", status=400)
    request.scope.pop("_user", None)      # die Seite soll den neuen Stand zeigen
    return render(request, "konto_codes.html", {"codes": codes, "fresh": True})


@router.post("/konto")
def account_save(request: Request, action: str = Form(""), display_name: str = Form(""), lang: str = Form(""),
                 current: str = Form(""), password: str = Form(""), repeat: str = Form(""), code: str = Form(""),
                 csrf: str = Form("")):
    require_csrf(request, csrf)
    user = require_user(request)
    if action in ("totp_start", "totp_off", "totp_codes"):      # alles am zweiten Faktor verlangt das Passwort
        with db.get() as conn:
            row = _totp_row(conn, user)
            if not verify_password(current, row["password_hash"]):
                flash(request, "account.wrong_password", "error")
                return back("/konto")
            if action == "totp_start" and not row["totp_on"]:
                conn.execute("UPDATE users SET totp_secret=?, totp_step=0 WHERE id=?", (totp.new_secret(), user["id"]))
                return back("/konto/zweiter-faktor")
            if action == "totp_off" and row["totp_on"]:
                if not code_limiter.allow(user["id"]):
                    flash(request, "login.throttled", "error")
                elif not totp.check(conn, row, code):
                    flash(request, "login.code_wrong", "error")
                else:
                    totp.switch_off(conn, user["id"])
                    flash(request, "account.totp_off_done")
            elif action == "totp_codes" and row["totp_on"]:
                return render(request, "konto_codes.html", {"codes": totp.store_recovery_codes(conn, user["id"]), "fresh": False})
        return back("/konto")
    with db.get() as conn:
        if action == "profile":
            lang = lang if lang in i18n.LANGS else ""
            conn.execute("UPDATE users SET display_name=?, lang=? WHERE id=?",
                         (display_name.strip()[:80], lang, user["id"]))
            # Die Meldung soll schon in der neu gewählten Sprache erscheinen
            request.scope["_lang"] = lang or lang_of(request)
            flash(request, "account.saved")
        elif action == "password":
            row = db.one(conn, "SELECT password_hash, session_epoch FROM users WHERE id=?", (user["id"],))
            if not verify_password(current, row["password_hash"]):
                flash(request, "account.wrong_password", "error")
            elif len(password) < config.PASSWORD_MIN:
                flash(request, "error.password_short", "error", n=config.PASSWORD_MIN)
            elif password != repeat:
                flash(request, "account.mismatch", "error")
            else:
                epoch = row["session_epoch"] + 1
                conn.execute("UPDATE users SET password_hash=?, session_epoch=? WHERE id=?",
                             (hash_password(password), epoch, user["id"]))
                request.session["epoch"] = epoch  # diese Sitzung bleibt, alle anderen enden
                flash(request, "account.password_changed")
    return back("/konto")


# --------------------------------------------------------------------------- #
# Benutzerverwaltung (nur Administratoren)
# --------------------------------------------------------------------------- #

def _rights_from_form(form, tenant_id):
    rights = {}
    for key in modules.KEYS:
        try:
            rights[key] = int(form.get("right_{}_{}".format(tenant_id, key), 0))
        except (TypeError, ValueError):
            rights[key] = modules.NONE
    return rights


def _save_memberships(conn, user_id, form):
    """Zuteilung zu den Mandanten, Rolle und Rechte dort, wie sie das Formular nennt: je Mandant ein Haken, die Rolle
    und die Rechte je Modul."""
    for tenant in tenants.all_(conn):
        tenants.set_membership(conn, user_id, tenant["id"], form.get("member_{}".format(tenant["id"])) == "1",
                               _rights_from_form(form, tenant["id"]), form.get("role_{}".format(tenant["id"])))


def _other_admins(conn, user_id):
    return conn.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1 AND id<>?",
                        (user_id,)).fetchone()[0]


@router.get("/admin/benutzer")
def users_list(request: Request):
    require_admin(request)
    with db.get() as conn:
        users = db.all_(conn, "SELECT u.*, (SELECT GROUP_CONCAT(name, ', ') FROM (SELECT m.name FROM tenant_users tu "
                              "JOIN tenants m ON m.id=tu.tenant_id WHERE tu.user_id=u.id ORDER BY m.name COLLATE NOCASE)) "
                              "AS tenant_names FROM users u ORDER BY u.username COLLATE NOCASE")
    return render(request, "admin_users.html", {"users": users})


@router.get("/admin/benutzer/neu")
def user_new_form(request: Request):
    admin = require_admin(request)
    with db.get() as conn:
        every = tenants.all_(conn)
    # ein neuer Benutzer ist vorgeschlagen für den Mandanten, in dem der Administrator gerade arbeitet
    here = {admin["tenant"]["id"]: {"role": "member", "rights": {}}} if admin["tenant"] else {}
    return render(request, "admin_user.html", {"edit": None, "memberships": here, "tenants": every, "modules": modules.MODULES})


@router.post("/admin/benutzer/neu")
async def user_new(request: Request):
    form = await request.form()
    require_csrf(request, form.get("csrf", ""))
    require_admin(request)
    username = str(form.get("username", "")).strip()
    password = str(form.get("password", ""))
    role = "admin" if form.get("role") == "admin" else "user"
    lang = form.get("lang") if form.get("lang") in i18n.LANGS else ""
    error = None
    if not USERNAME.fullmatch(username):
        error = ("users.invalid_name", {})
    elif len(password) < config.PASSWORD_MIN:
        error = ("error.password_short", {"n": config.PASSWORD_MIN})
    else:
        with db.get() as conn:
            if db.one(conn, "SELECT id FROM users WHERE username=?", (username,)):
                error = ("users.exists", {"name": username})
            else:
                cur = conn.execute(
                    "INSERT INTO users (username, display_name, password_hash, role, lang) VALUES (?,?,?,?,?)",
                    (username, str(form.get("display_name", "")).strip()[:80], hash_password(password), role, lang))
                _save_memberships(conn, cur.lastrowid, form)
    if error:
        flash(request, error[0], "error", **error[1])
        return back("/admin/benutzer/neu")
    flash(request, "users.created", name=username)
    return back("/admin/benutzer")


def _load_user(conn, user_id):
    row = db.one(conn, "SELECT * FROM users WHERE id=?", (user_id,))
    if not row:
        raise HTTPException(404, "error.404")
    return row


@router.get("/admin/benutzer/{user_id}")
def user_edit_form(request: Request, user_id: int):
    require_admin(request)
    with db.get() as conn:
        row = _load_user(conn, user_id)
        ctx = {"edit": row, "memberships": tenants.memberships(conn, user_id), "tenants": tenants.all_(conn),
               "modules": modules.MODULES}
    return render(request, "admin_user.html", ctx)


@router.post("/admin/benutzer/{user_id}")
async def user_edit(request: Request, user_id: int):
    form = await request.form()
    require_csrf(request, form.get("csrf", ""))
    admin = require_admin(request)
    action = form.get("action", "")
    here = "/admin/benutzer/{}".format(user_id)
    with db.get() as conn:
        row = _load_user(conn, user_id)
        is_self = row["id"] == admin["id"]
        if action == "save":
            role = "admin" if form.get("role") == "admin" else "user"
            active = 1 if form.get("active") == "1" else 0
            loses_admin = row["role"] == "admin" and row["active"] and (role != "admin" or not active)
            if loses_admin and is_self:
                flash(request, "users.not_self", "error")
                return back(here)
            if loses_admin and not _other_admins(conn, user_id):
                flash(request, "users.last_admin", "error")
                return back(here)
            lang = form.get("lang") if form.get("lang") in i18n.LANGS else ""
            # Sperren beendet auch laufende Sitzungen
            epoch = row["session_epoch"] + (1 if row["active"] and not active else 0)
            conn.execute("UPDATE users SET display_name=?, role=?, lang=?, active=?, session_epoch=? WHERE id=?",
                         (str(form.get("display_name", "")).strip()[:80], role, lang, active, epoch, user_id))
            _save_memberships(conn, user_id, form)
            flash(request, "users.saved", name=row["username"])
            return back("/admin/benutzer")
        if action == "password":
            password = str(form.get("password", ""))
            if len(password) < config.PASSWORD_MIN:
                flash(request, "error.password_short", "error", n=config.PASSWORD_MIN)
                return back(here)
            epoch = row["session_epoch"] + 1
            conn.execute("UPDATE users SET password_hash=?, session_epoch=? WHERE id=?",
                         (hash_password(password), epoch, user_id))
            if is_self:
                request.session["epoch"] = epoch
            flash(request, "users.password_set", name=row["username"])
            return back(here)
        if action == "totp_reset":      # das Gerät ist weg: Die Person meldet sich wieder nur mit dem Passwort an
            totp.switch_off(conn, user_id)
            flash(request, "users.totp_reset_done", name=row["username"])
            return back(here)
        if action == "delete":
            if is_self:
                flash(request, "users.not_self", "error")
                return back(here)
            if row["role"] == "admin" and row["active"] and not _other_admins(conn, user_id):
                flash(request, "users.last_admin", "error")
                return back(here)
            conn.execute("DELETE FROM users WHERE id=?", (user_id,))
            flash(request, "users.deleted", name=row["username"])
            return back("/admin/benutzer")
    raise HTTPException(400, "error.400")


# --------------------------------------------------------------------------- #
# Mandanten (nur Administratoren)
# --------------------------------------------------------------------------- #

@router.get("/admin/mandanten")
def tenants_list(request: Request):
    require_admin(request)
    with db.get() as conn:
        rows = tenants.all_(conn)
        for row in rows:
            row["members"] = tenants.members(conn, row["id"])
            row["content"] = tenants.content(conn, row["id"])
    return render(request, "admin_tenants.html", {"tenants": rows, "currencies": money.CURRENCIES, "CONTENT": tenants.CONTENT})


@router.post("/admin/mandanten")
async def tenants_save(request: Request):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    require_admin(request)
    action, tenant_id = form.get("action"), ledger._int(form.get("id"))
    try:
        with db.get() as conn:
            if action == "create":
                source = str(form.get("categories", "default"))
                tenants.create(conn, form.get("name"), ledger._int(source) or ("none" if source == "none" else "default"),
                               lang_of(request), str(form.get("base_currency", "")))
                flash(request, "tenant.created", name=" ".join(str(form.get("name", "")).split()))
                return back("/admin/mandanten")
            row = tenants.get(conn, tenant_id or 0)
            if not row:
                raise HTTPException(404, "error.404")
            if action == "rename":
                tenants.rename(conn, tenant_id, form.get("name"))
                flash(request, "tenant.saved")
            elif action == "delete":
                tenants.delete(conn, tenant_id)
                flash(request, "tenant.deleted", name=row["name"])
            else:
                raise HTTPException(400, "error.400")
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
    return back("/admin/mandanten")


# --------------------------------------------------------------------------- #
# Den Mandanten verwalten, in dem man arbeitet (Mandant-Admin und Administratoren)
# --------------------------------------------------------------------------- #

def _linkable(user, linked):
    """Mit welchen Mandanten sich der aktive verbinden lässt: die anderen, die der Benutzer auch verwaltet – dazu,
    zum Lösen, die schon verbundenen: [{id, name, mine}]"""
    here = user["tenant"]["id"]
    mine = {m["id"]: m["name"] for m in user["tenants"] if m["id"] != here and m["role"] == "admin"}
    rows = [{"id": i, "name": name, "mine": True} for i, name in mine.items()]
    rows += [{"id": row["id"], "name": row["name"], "mine": False} for row in linked if row["id"] not in mine]
    return sorted(rows, key=lambda row: row["name"].lower())


@router.get(MANAGE)
def tenant_manage(request: Request):
    user = require_tenant_admin(request)
    with db.get() as conn:
        linked = tenants.links(conn, user["tenant"]["id"])
        ctx = {"tenant": user["tenant"], "members": tenants.members(conn, user["tenant"]["id"]),
               "base": ledger.base_currency(conn), "currencies": money.CURRENCIES, "n_modules": len(modules.MODULES),
               "linked": {row["id"] for row in linked}, "linkable": _linkable(user, linked)}
    return render(request, "tenant_manage.html", ctx)


@router.post(MANAGE)
async def tenant_manage_save(request: Request):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_tenant_admin(request)
    tenant_id, action = user["tenant"]["id"], form.get("action")
    try:
        with db.get() as conn:
            if action == "rename":
                tenants.rename(conn, tenant_id, form.get("name"))
                flash(request, "tenant.saved")
            elif action == "currency":
                if form.get("base_currency") not in money.CURRENCIES:
                    raise HTTPException(400, "error.400")
                db.set_setting(conn, "base_currency", form.get("base_currency"))
                flash(request, "settings.saved")
            elif action == "links":
                wanted = {ledger._int(v) for v in form.getlist("link")}
                manageable = {m["id"] for m in user["tenants"] if m["role"] == "admin"}
                after = tenants.set_links(conn, tenant_id, wanted, manageable)
                # was schon gebucht ist und zusammengehört, findet sich gleich
                flash(request, "tenant.links_saved", n=len(after), pairs=classify.detect_transfers(conn) if after else 0)
            elif action == "add":
                row = tenants.add_member(conn, tenant_id, form.get("username"))
                flash(request, "tenant.member_added", name=row["username"])
                return back("{}/{}".format(MANAGE, row["id"]))
            else:
                raise HTTPException(400, "error.400")
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
    if action == "currency":
        fx.wake()      # für eine neue Leitwährung fehlen vielleicht noch Kurse
    return back(MANAGE)


@router.get(MANAGE + "/{user_id}")
def tenant_member_form(request: Request, user_id: int):
    user = require_tenant_admin(request)
    with db.get() as conn:
        row = tenants.member(conn, user["tenant"]["id"], user_id)
    if not row:         # auch: Die Person gibt es, sie arbeitet aber in einem anderen Mandanten
        raise HTTPException(404, "error.404")
    return render(request, "tenant_member.html", {"member": row, "tenant": user["tenant"], "modules": modules.MODULES,
                                                  "is_self": row["id"] == user["id"]})


@router.post(MANAGE + "/{user_id}")
async def tenant_member_save(request: Request, user_id: int):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_tenant_admin(request)
    tenant_id, action = user["tenant"]["id"], form.get("action")
    with db.get() as conn:
        row = tenants.member(conn, tenant_id, user_id)
        if not row:
            raise HTTPException(404, "error.404")
        if row["id"] == user["id"]:     # niemand stuft sich selbst herab oder nimmt sich selbst heraus
            flash(request, "tenant.err_self", "error")
        elif action == "save":
            role = form.get("role") if form.get("role") in tenants.ROLES else "member"
            tenants.set_membership(conn, user_id, tenant_id, True, _rights_from_form(form, tenant_id), role)
            flash(request, "tenant.member_saved", name=row["username"])
        elif action == "remove":
            tenants.set_membership(conn, user_id, tenant_id, False)
            flash(request, "tenant.member_removed", name=row["username"])
        else:
            raise HTTPException(400, "error.400")
    return back(MANAGE)


# --------------------------------------------------------------------------- #
# Einstellungen (nur Administratoren)
# --------------------------------------------------------------------------- #

@router.get("/admin/einstellungen")
def settings_form(request: Request):
    require_admin(request)
    with db.get() as conn:
        ctx = {"base": ledger.base_currency(conn), "rates_day": fx.latest_day(conn), "currencies": money.CURRENCIES,
               "offline": config.OFFLINE, "kinds": ledger.kinds(conn)}
    st = llm.settings()
    ctx.update(llm=st, llm_has_key=bool(st["api_key"]), llm_default=llm.DEFAULT_MODEL)
    return render(request, "admin_settings.html", ctx)


def _kinds_save(request, form):
    """Kontoarten: hinzufügen, umbenennen, löschen, in der Reihenfolge verschieben."""
    action, key, name = form.get("action"), str(form.get("key", "")), str(form.get("name", ""))
    try:
        with db.get() as conn:
            if action == "kind_add":
                ledger.add_kind(conn, name)
                message = "settings.kind_added"
            elif not conn.execute("SELECT 1 FROM account_kinds WHERE key=?", (key,)).fetchone():
                raise HTTPException(404, "error.404")
            elif action == "kind_rename":
                ledger.rename_kind(conn, key, name, tr(request, "kind." + key) if key in ledger.KINDS else "")
                message = "settings.kind_saved"
            elif action == "kind_delete":
                ledger.delete_kind(conn, key)
                message = "settings.kind_deleted"
            elif action in ("kind_up", "kind_down"):
                ledger.move_kind(conn, key, -1 if action == "kind_up" else 1)
                message = None
            else:
                raise HTTPException(400, "error.400")
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
    else:
        if message:
            flash(request, message)
    return back("/admin/einstellungen#kontoarten")


@router.post("/admin/einstellungen")
async def settings_save(request: Request):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    require_admin(request)
    if form.get("action") == "llm":
        try:
            llm.update(form)
            flash(request, "settings.saved")
        except llm.LLMError as exc:
            flash(request, exc.key, "error", **exc.kw)
        return back("/admin/einstellungen")
    if str(form.get("action", "")).startswith("kind_"):
        return _kinds_save(request, form)
    base_currency = str(form.get("base_currency", ""))
    if base_currency not in money.CURRENCIES:
        raise HTTPException(400, "error.400")
    with db.get() as conn:
        db.set_setting(conn, "base_currency", base_currency)      # gilt für den Mandanten, in dem gearbeitet wird
    fx.wake()      # für eine neue Leitwährung fehlen vielleicht noch Kurse
    flash(request, "settings.saved")
    return back("/admin/einstellungen")
