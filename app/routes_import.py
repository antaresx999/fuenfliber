"""Modul Import: Bankdateien hochladen, prüfen, einlesen."""
import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from . import config, db, importers, importing, inbox, ledger, llm, modules, money
from .security import require_csrf
from .web import flash, render, require_module, tr

KEY = "import"
router = APIRouter(prefix="/import")
modules.SUMMARIES[KEY] = importing.summary


def back(url):
    return RedirectResponse(url, status_code=303)


def _ctx(user, **kw):
    return dict(kw, can_write=user["rights"][KEY] >= modules.WRITE)


def _ask_model():
    """Nach dem Einlesen: Was die Regeln nicht kennen, geht ans Sprachmodell – wenn eines eingerichtet ist."""
    if llm.settings()["auto"]:
        llm.start_in_background()


def _load(conn, import_id, user):
    imp = importing.get(conn, import_id, user["id"])
    if not imp:
        raise HTTPException(404, "error.404")
    return imp


@router.get("")
def overview(request: Request):
    user = require_module(request, KEY)
    with db.get() as conn:
        for imp in importing.listing(conn, user["id"], "pending"):      # Stand der offenen Importe auffrischen
            importing.classify(conn, imp["id"])
        ctx = _ctx(user, pending=importing.listing(conn, user["id"], "pending"),
                   done=importing.listing(conn, user["id"], "done", 100),
                   has_accounts=bool(ledger.accounts(conn, user["id"])))
    return render(request, "import.html", dict(ctx, max_mb=config.UPLOAD_MAX_MB, max_files=config.UPLOAD_MAX_FILES,
                                               inbox_waiting=len(inbox.waiting()), inbox_failed=inbox.failures()))


@router.post("/hochladen")
async def upload(request: Request):
    form = await request.form(max_files=config.UPLOAD_MAX_FILES)
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    files = [f for f in form.getlist("files") if getattr(f, "filename", "")]
    if not files:
        flash(request, "imp.err_no_file", "error")
        return back("/import")
    limit = config.UPLOAD_MAX_MB * 1024 * 1024
    created, errors = [], []
    for upload_file in files:
        data = await upload_file.read(limit + 1)
        name = upload_file.filename
        if len(data) > limit:
            errors.append("{}: {}".format(name, tr(request, "imp.err_too_big", mb=config.UPLOAD_MAX_MB)))
            continue
        try:
            with db.get() as conn:
                created += importing.store_upload(conn, user["id"], name, data)
        except importers.ParseError as exc:
            errors.append("{}: {}".format(name, tr(request, exc.key, **exc.kw)))
    if errors:
        request.session["flash"] = {"msg": "\n".join(errors), "kind": "error"}
    elif created:
        flash(request, "imp.uploaded", n=len(created))
    return back("/import/{}".format(created[0]) if len(created) == 1 and not errors else "/import")


@router.post("/alle")
async def confirm_all(request: Request):
    """Liest alle offenen Importe ein, bei denen nichts zu entscheiden ist."""
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    done = count = 0
    with db.get() as conn:
        for item in importing.listing(conn, user["id"], "pending"):
            imp = importing.get(conn, item["id"], user["id"])
            if importing.clear(imp):
                count += importing.confirm(conn, imp, user["id"], take_opening=True)
                done += 1
    flash(request, "imp.all_done", files=done, n=count)
    _ask_model()
    return back("/import")


@router.get("/{import_id}")
def detail(request: Request, import_id: int):
    user = require_module(request, KEY)
    with db.get() as conn:
        imp = _load(conn, import_id, user)
        ctx = _ctx(user, imp=imp, rows=importing.rows(conn, imp, user["id"]),
                   accounts=[a for a in ledger.accounts(conn, user["id"]) if not a["closed"]],
                   heads=ledger.heads(conn, user["id"]), head_id=importing.suggest_head(conn, imp, user["id"]),
                   check=importing.balance_check(conn, imp) if imp["status"] == "done" else None,
                   take_opening=importing.can_take_opening(conn, imp) if imp["status"] == "pending" else False,
                   seen_before=importing.seen_before(conn, imp, user["id"]),
                   n_left=len(importing.left(conn, imp, user["id"])) if imp["status"] == "done" else 0,
                   has_document=bool(importing.document(imp)), preview=importing.PREVIEW)
    ctx["mismatch"] = bool(imp["account_id"] and imp["currency"] and imp["currency"] != imp["account_currency"])
    return render(request, "import_detail.html", ctx)


@router.post("/{import_id}")
async def change(request: Request, import_id: int):
    form = await request.form(max_fields=importing.PREVIEW + 20)
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    action = form.get("action")
    confirmed = False
    try:
        with db.get() as conn:
            imp = _load(conn, import_id, user)
            if action == "account":
                importing.set_account(conn, imp, ledger._int(form.get("account_id")), user["id"])
                return back("/import/{}".format(import_id))
            if action == "subaccount":
                head_id = ledger._int(form.get("head_id"))
                head = ledger.account(conn, head_id, user["id"]) if head_id else None
                label = tr(request, "imp.sub_savings") if imp["part"] == importing.SAVINGS else imp["currency"]
                # «Yuh CHF» -> «Yuh EUR»: Die Währung im Namen des Hauptkontos gehört nicht in den des Unterkontos
                base = re.sub(r"\s*\b{}$".format(head["currency"]), "", head["name"]).strip() or head["name"] if head else ""
                importing.create_sub_account(conn, imp, head_id, user["id"], "{} {}".format(base, label))
                return back("/import/{}".format(import_id))
            if action == "discard":
                importing.discard(conn, imp)
                flash(request, "imp.discarded", name=imp["filename"])
                return back("/import")
            if action == "undo":
                if form.get("sure") != "1":         # ohne das Häkchen wird nichts gelöscht
                    raise importing.Invalid("imp.err_sure")
                count, empty = importing.undo(conn, imp, user["id"])
                if empty:
                    flash(request, "imp.undone_empty", name=imp["filename"], n=count, account=empty["name"],
                          amount=money.fmt(empty["opening_balance"], empty["currency"]))
                else:
                    flash(request, "imp.undone", name=imp["filename"], n=count)
                return back("/import")
            if action == "confirm":
                include = {ledger._int(v) for v in form.getlist("row")}
                count = importing.confirm(conn, imp, user["id"], include, form.get("take_opening") == "1")
                confirmed = True
                flash(request, "imp.done", n=count)
    except importing.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
        return back("/import/{}".format(import_id))
    if confirmed:
        _ask_model()
        return back("/import/{}".format(import_id))
    raise HTTPException(400, "error.400")


@router.get("/{import_id}/datei")
def download(request: Request, import_id: int):
    user = require_module(request, KEY)
    with db.get() as conn:
        imp = _load(conn, import_id, user)
    path = importing.document(imp)
    if not path:
        raise HTTPException(404, "error.404")
    return FileResponse(path, filename=imp["filename"], media_type="application/octet-stream")
