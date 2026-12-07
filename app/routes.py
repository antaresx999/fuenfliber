"""Seiten des Gerüsts: Anmeldung, Dashboard, Module, eigenes Konto, Benutzerverwaltung."""
import re

from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import backup, config, db, depots, fx, i18n, ledger, llm, modules, money
from .security import (DUMMY_HASH, hash_password, login_limiter, require_csrf, verify_password)
from .web import (client_ip, current_user, flash, lang_of, render, require_admin, require_module,
                  require_user, sign_in, tr)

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
        conn.execute("UPDATE users SET last_login=datetime('now') WHERE id=?", (user["id"],))
    sign_in(request, user)
    return back(next)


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


# --------------------------------------------------------------------------- #
# Dashboard und Module
# --------------------------------------------------------------------------- #

@router.get("/")
def dashboard(request: Request):
    user = require_user(request)
    with db.get() as conn:
        tiles = [{"module": m, "level": user["rights"][m["key"]],
                  "figures": modules.summary(conn, user, m["key"], lambda key, **kw: tr(request, key, **kw))}
                 for m in modules.visible(user["rights"])]
        backup_state = backup.status(conn) if user["role"] == "admin" else None
    return render(request, "dashboard.html", {"tiles": tiles, "backup_state": backup_state})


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

@router.get("/konto")
def account(request: Request):
    require_user(request)
    return render(request, "account.html")


@router.post("/konto")
def account_save(request: Request, action: str = Form(""), display_name: str = Form(""), lang: str = Form(""),
                 current: str = Form(""), password: str = Form(""), repeat: str = Form(""),
                 csrf: str = Form("")):
    require_csrf(request, csrf)
    user = require_user(request)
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

def _rights_from_form(form):
    rights = {}
    for key in modules.KEYS:
        try:
            rights[key] = int(form.get("right_" + key, 0))
        except (TypeError, ValueError):
            rights[key] = modules.NONE
    return rights


def _other_admins(conn, user_id):
    return conn.execute("SELECT COUNT(*) FROM users WHERE role='admin' AND active=1 AND id<>?",
                        (user_id,)).fetchone()[0]


@router.get("/admin/benutzer")
def users_list(request: Request):
    require_admin(request)
    with db.get() as conn:
        users = db.all_(conn, "SELECT u.*, (SELECT COUNT(*) FROM user_rights r WHERE r.user_id=u.id) AS n_rights "
                              "FROM users u ORDER BY u.username COLLATE NOCASE")
    return render(request, "admin_users.html", {"users": users, "n_modules": len(modules.MODULES)})


@router.get("/admin/benutzer/neu")
def user_new_form(request: Request):
    require_admin(request)
    return render(request, "admin_user.html", {"edit": None, "rights": {}, "modules": modules.MODULES})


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
                modules.set_rights(conn, cur.lastrowid, _rights_from_form(form))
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
        rights = {r["module"]: r["level"] for r in
                  db.all_(conn, "SELECT module, level FROM user_rights WHERE user_id=?", (user_id,))}
    return render(request, "admin_user.html", {"edit": row, "rights": rights, "modules": modules.MODULES})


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
            modules.set_rights(conn, user_id, _rights_from_form(form))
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
        if action == "delete":
            if is_self:
                flash(request, "users.not_self", "error")
                return back(here)
            if row["role"] == "admin" and row["active"] and not _other_admins(conn, user_id):
                flash(request, "users.last_admin", "error")
                return back(here)
            alone = ledger.sole_owner_count(conn, user_id)
            if alone:       # mit dem Benutzer wären diese Konten für alle unsichtbar
                flash(request, "users.has_private", "error", name=row["username"], n=alone)
                return back(here)
            alone = depots.sole_owner_count(conn, user_id)
            if alone:       # dasselbe gilt für private Depots
                flash(request, "users.has_private_depots", "error", name=row["username"], n=alone)
                return back(here)
            conn.execute("DELETE FROM users WHERE id=?", (user_id,))
            flash(request, "users.deleted", name=row["username"])
            return back("/admin/benutzer")
    raise HTTPException(400, "error.400")


# --------------------------------------------------------------------------- #
# Einstellungen (nur Administratoren)
# --------------------------------------------------------------------------- #

@router.get("/admin/einstellungen")
def settings_form(request: Request):
    require_admin(request)
    with db.get() as conn:
        ctx = {"base": ledger.base_currency(conn), "rates_day": fx.latest_day(conn), "currencies": money.CURRENCIES,
               "offline": config.OFFLINE}
    st = llm.settings()
    ctx.update(llm=st, llm_has_key=bool(st["api_key"]), llm_default=llm.DEFAULT_MODEL)
    return render(request, "admin_settings.html", ctx)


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
    base_currency = str(form.get("base_currency", ""))
    if base_currency not in money.CURRENCIES:
        raise HTTPException(400, "error.400")
    with db.get() as conn:
        conn.execute("UPDATE settings SET value=? WHERE key='base_currency'", (base_currency,))
    fx.wake()      # für eine neue Leitwährung fehlen vielleicht noch Kurse
    flash(request, "settings.saved")
    return back("/admin/einstellungen")
