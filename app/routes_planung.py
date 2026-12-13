"""Modul Planung: Sparziele für künftige Ausgaben."""
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import db, goals, ledger, modules, money
from .security import require_csrf
from .web import flash, render, require_module, tr

KEY = "planung"
router = APIRouter(prefix="/planung")
modules.SUMMARIES[KEY] = goals.summary


def back(url="/planung"):
    return RedirectResponse(url, status_code=303)


@router.get("")
def page(request: Request):
    user = require_module(request, KEY)
    with db.get() as conn:
        items = goals.overview(conn, user["id"])
        base = ledger.base_currency(conn)
    return render(request, "planung.html", {"goals": items, "base": base, "can_write": user["rights"][KEY] >= modules.WRITE,
                                            "total_rate": sum(g["rate_now"] for g in items if g["state"] in ("ahead", "behind"))})


def _form(request, user, goal, values, error=None, status=200):
    with db.get() as conn:
        accounts = [a for a in ledger.accounts(conn, user["id"]) if not a["closed"] or (goal and a["id"] == goal["account_id"])]
        base = ledger.base_currency(conn)
    return render(request, "ziel_form.html", {"goal": goal, "form": values, "error": error, "accounts": accounts, "base": base},
                  status=status)


@router.get("/neu")
def goal_new(request: Request):
    user = require_module(request, KEY, write=True)
    today = date.today()
    return _form(request, user, None, {"start_on": today.replace(day=1).isoformat()})


@router.post("/neu")
async def goal_create(request: Request):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    try:
        with db.get() as conn:
            goals.save(conn, form, user["id"])
    except ledger.Invalid as exc:
        return _form(request, user, None, form, tr(request, exc.key, **exc.kw), 400)
    flash(request, "goal.msg_saved", name=str(form.get("name", "")).strip())
    return back()


@router.get("/{goal_id}")
def goal_edit(request: Request, goal_id: int):
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        goal = goals.get(conn, goal_id, user["id"])
        base = ledger.base_currency(conn)
    if not goal:
        raise HTTPException(404, "error.404")
    values = dict(goal, amount=money.plain(goal["amount"], base), saved_start=money.plain(goal["saved_start"], base))
    return _form(request, user, goal, values)


@router.post("/{goal_id}")
async def goal_update(request: Request, goal_id: int):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        goal = goals.get(conn, goal_id, user["id"])
    if not goal:
        raise HTTPException(404, "error.404")
    try:
        with db.get() as conn:
            if form.get("action") == "delete":
                conn.execute("DELETE FROM goals WHERE id=? AND tenant_id=tenant()", (goal_id,))
                flash(request, "goal.msg_deleted", name=goal["name"])
            else:
                goals.save(conn, form, user["id"], goal_id)
                flash(request, "goal.msg_saved", name=str(form.get("name", "")).strip())
    except ledger.Invalid as exc:
        return _form(request, user, goal, form, tr(request, exc.key, **exc.kw), 400)
    return back()
