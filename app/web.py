"""Gemeinsame Helfer der Seiten: Vorlagen, Sprache, Sitzung, Rechte."""
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.templating import Jinja2Templates

from . import RELEASE, config, db, depots, i18n, ledger, modules, money, tenants
from .security import csrf_token

BASE_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=BASE_DIR / "templates")


def local_dt(value, with_time=True):
    """SQLite speichert UTC – angezeigt wird in der Zeitzone des Servers."""
    if not value:
        return ""
    try:
        dt = datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).astimezone()
        return dt.strftime("%d.%m.%Y %H:%M" if with_time else "%d.%m.%Y")
    except ValueError:
        return value


def day(value):
    """JJJJ-MM-TT -> TT.MM.JJJJ"""
    parts = str(value or "").split("-")
    return ".".join(reversed(parts)) if len(parts) == 3 else (value or "")


def filesize(count):
    """Bytes -> «12.3 MB»"""
    if count is None:
        return "–"
    size, units = float(count), ["B", "kB", "MB", "GB", "TB"]
    while size >= 1000 and len(units) > 1:
        size, units = size / 1000, units[1:]
    return ("{:.0f} {}" if units[0] == "B" else "{:.1f} {}").format(size, units[0])


def sign_class(amount):
    return "pos" if amount and amount > 0 else "neg" if amount and amount < 0 else ""


templates.env.filters.update(dt=local_dt, day=day, filesize=filesize, whole=money.whole, money=money.fmt, plain=money.plain, signclass=sign_class,
                             qty=depots.qty_text, price=depots.price_text, pct=depots.pct_text)
templates.env.globals.update(site_name=config.SITE_NAME, release=RELEASE, LANGS=i18n.LANGS,
                             LANG_NAMES=i18n.LANG_NAMES, password_min=config.PASSWORD_MIN,
                             READ=modules.READ, WRITE=modules.WRITE)


class Redirect(Exception):
    def __init__(self, url):
        self.url = url


# --------------------------------------------------------------------------- #
# Sitzung
# --------------------------------------------------------------------------- #

def current_user(request: Request):
    """Angemeldeter Benutzer oder None – samt dem Mandanten, in dem er arbeitet (``user["tenant"]``), seinen Mandanten
    (``user["tenants"]``) und seinen Rechten dort (``user["rights"]``).

    Setzt den Mandanten für alle Abfragen dieser Anfrage (``db.tenant()``). Er hängt an der Anmeldung: Gewählt wird
    er oben in der Kopfzeile; ohne Wahl gilt der zuletzt benutzte, sonst der älteste des Benutzers.
    """
    if "_user" in request.scope:
        user = request.scope["_user"]
        _enter(user)       # auch die Fehlerseite läuft in ihrem eigenen Zusammenhang und braucht den Mandanten
        return user
    user = None
    uid = request.session.get("uid")
    if uid:
        with db.get() as conn:
            user = db.one(conn, "SELECT id, username, display_name, role, lang, session_epoch, totp_on, tenant_id AS last_tenant "
                                "FROM users WHERE id=? AND active=1", (uid,))
            if user and user["session_epoch"] != request.session.get("epoch"):
                user = None
            if user:
                user["tenants"] = tenants.of_user(conn, user)
                user["tenant"] = tenants.pick(user["tenants"], request.session.get("tenant"), user.pop("last_tenant"))
                user["rights"] = modules.rights_of(conn, user, user["tenant"]["id"] if user["tenant"] else None)
                # verwaltet den Mandanten, in dem er arbeitet: als Administrator des Systems oder als Mandant-Admin
                user["manages"] = bool(user["tenant"]) and user["tenant"]["role"] == "admin"
        if not user:
            request.session.pop("uid", None)
            request.session.pop("epoch", None)
    request.scope["_user"] = user
    _enter(user)
    return user


def _enter(user):
    db.set_tenant(user["tenant"]["id"] if user and user["tenant"] else db.NO_TENANT)


def sign_in(request, user):
    request.session.clear()
    request.session["uid"] = user["id"]
    request.session["epoch"] = user["session_epoch"]
    request.scope.pop("_user", None)


def require_user(request: Request):
    user = current_user(request)
    if not user:
        raise Redirect("/login?next=" + request.url.path)
    return user


def require_admin(request: Request):
    user = require_user(request)
    if user["role"] != "admin":
        raise HTTPException(403, "error.admin_only")
    return user


def require_tenant_admin(request: Request):
    """Wer den Mandanten verwaltet, in dem er gerade arbeitet: ein Mandant-Admin oder ein Administrator des Systems."""
    user = require_user(request)
    if not user.get("manages"):
        raise HTTPException(403, "error.tenant_admin_only")
    return user


def require_module(request: Request, key, write=False):
    """Benutzer mit Recht am Modul; ``write=True`` verlangt das Recht «schreiben»."""
    user = require_user(request)
    level = user["rights"].get(key, modules.NONE)
    if level < (modules.WRITE if write else modules.READ):
        raise HTTPException(403, "error.no_write" if write and level else "error.no_access")
    return user


def client_ip(request):
    return request.client.host if request.client else "?"


# --------------------------------------------------------------------------- #
# Sprache
# --------------------------------------------------------------------------- #

def lang_of(request: Request):
    """Sprache des Benutzers, sonst die im Browser gewählte, sonst die vom Browser gewünschte."""
    if "_lang" in request.scope:
        return request.scope["_lang"]
    user = current_user(request)
    lang = user["lang"] if user else ""
    if lang not in i18n.LANGS:
        lang = request.cookies.get("lang", "")
    if lang not in i18n.LANGS:
        lang = i18n.from_header(request.headers.get("accept-language")) or config.DEFAULT_LANG
    if lang not in i18n.LANGS:
        lang = i18n.FALLBACK
    request.scope["_lang"] = lang
    return lang


def tr(request, key, **kw):
    return i18n.translate(lang_of(request), key, **kw)


def flash(request, key, kind="ok", **kw):
    request.session["flash"] = {"msg": tr(request, key, **kw), "kind": kind}


def render(request, name, ctx=None, status=200):
    ctx = dict(ctx or {})
    user = current_user(request)
    lang = lang_of(request)
    ctx.setdefault("user", user)
    ctx["lang"] = lang
    ctx["t"] = lambda key, **kw: i18n.translate(lang, key, **kw)
    ctx["kind_label"] = lambda key, name="": ledger.kind_label(key, name, ctx["t"])      # Name einer Kontoart
    ctx["nav_modules"] = modules.nav(user["rights"]) if user else []
    ctx["csrf"] = csrf_token(request)
    ctx["flash"] = request.session.pop("flash", None)
    return templates.TemplateResponse(request, name, ctx, status_code=status)
