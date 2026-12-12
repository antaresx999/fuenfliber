"""Modul Budget: Jahresraster mit Soll und Ist, Zeilen pflegen, Rückstellungstopf."""
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import budget, db, ledger, modules, overview
from .security import require_csrf
from .web import flash, render, require_module, tr

KEY = "budget"
router = APIRouter(prefix="/budget")
modules.SUMMARIES[KEY] = budget.summary


def back(url):
    return RedirectResponse(url, status_code=303)


def _year(value):
    year = ledger._int(value)
    return year if year and 2000 <= year <= 2100 else date.today().year


async def _post(request):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    return form, require_module(request, KEY, write=True)


@router.get("")
def page(request: Request, jahr: str = ""):
    user = require_module(request, KEY)
    with db.get() as conn:
        all_years = budget.years(conn)
        year = _year(jahr) if jahr else (date.today().year if date.today().year in all_years or not all_years else all_years[0])
        ctx = {"years": all_years, "year": year, "exists": year in all_years, "base": ledger.base_currency(conn),
               "line_count": budget.line_count(conn, year), "notes": budget.notes(conn, year),
               "grid": budget.grid(conn, user["id"], year, loan_group=tr(request, "mod.kredit.name"))
               if year in all_years else None}
    return render(request, "budget.html", dict(ctx, can_write=user["rights"][KEY] >= modules.WRITE, MODES=budget.MODES,
                                               can_loans=user["rights"].get("kredit", modules.NONE) >= modules.READ))


@router.post("")
async def change(request: Request):
    form, user = await _post(request)
    year = _year(form.get("year"))
    action = form.get("action")
    try:
        with db.get() as conn:
            if action == "create":
                source = ledger._int(form.get("copy_from"))
                if source:
                    count = budget.copy_year(conn, source, year)
                    flash(request, "bud.copied", n=count, source=source, year=year)
                else:
                    budget.ensure_year(conn, year)
                    flash(request, "bud.created", year=year)
            elif action == "provision":
                budget.save_provision(conn, year, form)
                flash(request, "bud.provision_saved")
            elif action == "move":                     # eine Zeile mit der Maus an einen anderen Platz gezogen
                if not budget.move_line(conn, year, form):
                    raise HTTPException(400, "error.400")
            elif action == "blocks":                   # die Blöcke des Rasters in einer neuen Reihenfolge
                if not budget.save_block_order(conn, form.get("order")):
                    raise HTTPException(400, "error.400")
            elif action == "note":                     # Anmerkung zu einer Zeile, einem Monatsfeld oder als Notiz
                done = budget.save_note(conn, year, user, form)
                if not done:
                    raise HTTPException(400, "error.400")
                flash(request, "bud.note_saved" if done == "saved" else "bud.note_deleted")
            elif action == "delete_year":
                flash(request, "bud.year_deleted", year=year, n=budget.delete_year(conn, year))
                return back("/budget")
            elif action == "suggest":
                flash(request, "bud.suggested", n=budget.suggest_variable(conn, user["id"], year))
            else:
                raise HTTPException(400, "error.400")
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
    return back("/budget?jahr={}".format(year))


def _may_ledger(user):
    return user["rights"].get("haushalt", modules.NONE) >= modules.WRITE


def _saved(request, conn, user, form):
    """Nach dem Speichern einer Zeile: ihre neue Gruppe auf Wunsch auch im Haushaltsbuch anlegen – nur für den, der
    dort schreiben darf – und melden, was geschehen ist."""
    name = str(form.get("name", "")).strip()
    group = budget.adopt_group(conn, form) if _may_ledger(user) else None
    if group:
        flash(request, "bud.group_added", name=name, group=group)
    else:
        flash(request, "bud.line_saved", name=name)


def _line_form(request, user, year, item, values, error=None, status=200, note=None):
    with db.get() as conn:
        categories = ledger.categories(conn, user["id"])
        ledger_groups, budget_groups = budget.group_choices(conn, user["id"], year, str(values.get("grp") or "").strip())
        base = ledger.base_currency(conn)
    return render(request, "budget_zeile.html", {
        "year": year, "line": item, "form": values, "error": error, "note": note, "categories": categories,
        "ledger_groups": ledger_groups, "budget_groups": budget_groups, "can_ledger": _may_ledger(user), "base": base,
        "BLOCKS": budget.BLOCKS, "RHYTHMS": budget.RHYTHMS, "METHODS": budget.METHODS}, status=status)


@router.get("/zeile/neu")
def line_new(request: Request, jahr: str = "", block: str = "fixed"):
    user = require_module(request, KEY, write=True)
    return _line_form(request, user, _year(jahr), None, {"block": block if block in budget.BLOCKS else "fixed", "rhythm": "M",
                                                         "first": "1"})


@router.post("/zeile/neu")
async def line_create(request: Request):
    form, user = await _post(request)
    year = _year(form.get("year"))
    try:
        with db.get() as conn:
            budget.save_line(conn, year, form)
            _saved(request, conn, user, form)
    except ledger.Invalid as exc:
        return _line_form(request, user, year, None, form, tr(request, exc.key, **exc.kw), 400)
    if form.get("again") == "1":
        return back("/budget/zeile/neu?jahr={}&block={}".format(year, form.get("block", "fixed")))
    return back("/budget?jahr={}".format(year))


@router.post("/zeile/vorlage")
async def line_template(request: Request):
    """Aus der Auswertung auf dem Dashboard: das Formular einer neuen Zeile, vorbelegt – gespeichert ist noch nichts."""
    form, user = await _post(request)
    try:
        with db.get() as conn:
            year, values = overview.template(conn, user, lambda key, **kw: tr(request, key, **kw), form)
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
        return back("/controlling")
    return _line_form(request, user, year, None, values, note=tr(request, "ov.prefilled"))


@router.get("/zeile/{line_id}")
def line_edit(request: Request, line_id: int):
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        item = budget.line(conn, line_id)
    if not item:
        raise HTTPException(404, "error.404")
    return _line_form(request, user, item["year"], item, item)


@router.post("/zeile/{line_id}")
async def line_update(request: Request, line_id: int):
    form, user = await _post(request)
    with db.get() as conn:
        item = budget.line(conn, line_id)
    if not item:
        raise HTTPException(404, "error.404")
    try:
        with db.get() as conn:
            if form.get("action") == "delete":
                budget.delete_line(conn, line_id)
                flash(request, "bud.line_deleted", name=item["name"])
            else:
                budget.save_line(conn, item["year"], form, line_id)
                _saved(request, conn, user, form)
    except ledger.Invalid as exc:
        return _line_form(request, user, item["year"], item, form, tr(request, exc.key, **exc.kw), 400)
    return back("/budget?jahr={}".format(item["year"]))
