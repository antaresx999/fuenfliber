"""Modul Steuern: Steuerjahre, Zahlungen ans Steueramt, Rückstellung."""
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import db, ledger, modules, money, taxes
from .security import require_csrf
from .web import flash, render, require_module, tr

KEY = "steuer"
router = APIRouter(prefix="/steuern")
modules.SUMMARIES[KEY] = taxes.summary


def back(url="/steuern"):
    return RedirectResponse(url, status_code=303)


@router.get("")
def page(request: Request):
    user = require_module(request, KEY)
    with db.get() as conn:
        taxes.ensure_year(conn, date.today().year)
        ctx = {"years": taxes.overview(conn, user["id"]), "suggestions": taxes.suggestions(conn, user["id"]),
               "base": ledger.base_currency(conn), "tax_category": taxes.tax_category(conn),
               "categories": ledger.categories(conn, user["id"]), "today": date.today().isoformat()}
    return render(request, "steuern.html", dict(ctx, can_write=user["rights"][KEY] >= modules.WRITE, LEVELS=taxes.LEVELS,
                                                KINDS=taxes.KINDS))


@router.post("")
async def change(request: Request):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    action = form.get("action")
    target = "/steuern"
    try:
        with db.get() as conn:
            if action == "year":
                year = ledger._int(form.get("year"))
                if not year or not 1990 <= year <= 2100:
                    raise ledger.Invalid("tax.err_year")
                taxes.ensure_year(conn, year)
                target = "/steuern/{}".format(year)
            elif action == "category":
                category = ledger._int(form.get("category_id"))
                if category and not ledger.category(conn, category):
                    raise HTTPException(404, "error.404")
                db.set_setting(conn, "tax_category", category or "")
                flash(request, "settings.saved")
            elif action == "take":
                taxes.take(conn, ledger._int(form.get("id")) or 0, user["id"], form)
                flash(request, "tax.taken")
            elif action == "payment":
                taxes.add_payment(conn, form)
                flash(request, "tax.payment_saved")
                target = "/steuern/{}".format(ledger._int(form.get("year")))
            elif action == "payment_delete":
                row = conn.execute("SELECT year FROM tax_payments WHERE id=? AND tenant_id=tenant()",
                                   (ledger._int(form.get("id")),)).fetchone()
                if not row:
                    raise HTTPException(404, "error.404")
                conn.execute("DELETE FROM tax_payments WHERE id=? AND tenant_id=tenant()", (ledger._int(form.get("id")),))
                flash(request, "tax.payment_deleted")
                target = "/steuern/{}".format(row[0])
            else:
                raise HTTPException(400, "error.400")
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
    return back(target)


def _year_page(request, user, year, values=None, error=None, status=200):
    with db.get() as conn:
        item = next((y for y in taxes.overview(conn, user["id"]) if y["year"] == year), None)
        if not item:
            raise HTTPException(404, "error.404")
        base = ledger.base_currency(conn)
        ctx = {"y": item, "payments": taxes.payments(conn, year), "base": base, "error": error, "today": date.today().isoformat()}
    if values is None:
        values = {k: (money.plain(item[k], base) if item[k] is not None else "") for k in
                  ("own_federal", "own_cantonal", "final_federal", "final_cantonal", "income")}
        values.update(due_federal=item["due_federal"] or "", due_cantonal=item["due_cantonal"] or "", note=item["note"])
    return render(request, "steuerjahr.html", dict(ctx, form=values, can_write=user["rights"][KEY] >= modules.WRITE,
                                                   LEVELS=taxes.LEVELS, KINDS=taxes.KINDS), status=status)


@router.get("/{year}")
def year_page(request: Request, year: int):
    return _year_page(request, require_module(request, KEY), year)


@router.post("/{year}")
async def year_save(request: Request, year: int):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    try:
        with db.get() as conn:
            if not conn.execute("SELECT 1 FROM tax_years WHERE tenant_id=tenant() AND year=?", (year,)).fetchone():
                raise HTTPException(404, "error.404")
            if form.get("action") == "delete":
                conn.execute("DELETE FROM tax_years WHERE tenant_id=tenant() AND year=?", (year,))
                flash(request, "tax.year_deleted", year=year)
                return back()
            taxes.save_year(conn, year, form)
    except ledger.Invalid as exc:
        return _year_page(request, user, year, form, tr(request, exc.key, **exc.kw), 400)
    flash(request, "tax.year_saved", year=year)
    return back("/steuern/{}".format(year))
