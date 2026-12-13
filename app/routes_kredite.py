"""Modul Kredite: Kredite erfassen, Stand der Abzahlung aus den Buchungen."""
from datetime import date

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import db, ledger, loans, modules, money
from .security import require_csrf
from .web import flash, render, require_module, tr

KEY = "kredit"
EMPTY_PARTS = 2             # leere Zeilen für weitere Teilhypotheken im Formular
router = APIRouter(prefix="/kredite")
modules.SUMMARIES[KEY] = loans.summary


def back(url="/kredite"):
    return RedirectResponse(url, status_code=303)


@router.get("")
def page(request: Request):
    user = require_module(request, KEY)
    with db.get() as conn:
        items = loans.overview(conn, user["id"])
        base = ledger.base_currency(conn)
    open_loans = [loan for loan in items if loan["state"] == "open"]
    return render(request, "kredite.html", {
        "loans": items, "base": base, "can_write": user["rights"][KEY] >= modules.WRITE,
        "sections": [("open", open_loans), ("done", [loan for loan in items if loan["state"] == "done"])],
        "total": sum(loan["remaining"] for loan in open_loans), "total_amount": sum(loan["amount"] for loan in open_loans)})


def _page(request, user, loan, values, error=None, status=200):
    with db.get() as conn:
        accounts = [a for a in ledger.accounts(conn, user["id"]) if not a["closed"] or (loan and a["id"] == loan["account_id"])]
        base = ledger.base_currency(conn)
    if hasattr(values, "getlist"):          # abgewiesenes Formular: Auswahl und Teilhypotheken behalten
        chosen = set(_saving_accounts(values))
        parts = [p for p in _parts(values) if any(p.values())]
    else:
        chosen = {a["id"] for a in loan["saving_accounts"]} if loan else set()
        parts = [{"name": p["name"], "amount": money.plain(p["amount"], base), "rate": "%g" % p["rate"],
                  "start_on": p["start_on"] or "", "end_on": p["end_on"] or ""}
                 for p in (loan["parts"] if loan else [])]
    return render(request, "kredit.html", {
        "loan": loan, "form": values, "error": error, "accounts": accounts, "base": base, "KINDS": loans.KINDS,
        "MODES": loans.MODES, "RHYTHMS": loans.RHYTHMS, "chosen": chosen, "has_parts": bool(parts),
        "parts": parts + [{"name": "", "amount": "", "rate": "", "start_on": "", "end_on": ""}] * EMPTY_PARTS,
        "can_write": user["rights"][KEY] >= modules.WRITE}, status=status)


def _saving_accounts(form):
    return [i for i in (ledger._int(v) for v in form.getlist("saving_accounts")) if i]


def _parts(form):
    """Die Zeilen der Teilhypotheken aus dem Formular, so wie sie eingegeben sind."""
    fields = ("name", "amount", "rate", "start_on", "end_on")
    return [dict(zip(fields, (str(value).strip() for value in row))) for row in zip(*(form.getlist("part_" + f) for f in fields))]


def _values(loan, base):
    values = dict(loan)
    for field in ("amount", "paid_start", "instalment", "saving"):
        values[field] = money.plain(loan[field], base) if loan[field] else ""
    values["rate"] = ("%g" % loan["rate"]) if loan["rate"] else ""
    return values


@router.get("/neu")
def loan_new(request: Request):
    user = require_module(request, KEY, write=True)
    return _page(request, user, None, {"kind": "loan", "start_on": date.today().replace(day=1).isoformat(), "mode": "combined",
                                       "rhythm": "M", "first_month": 1, "saving_rhythm": "M", "saving_first": 1})


@router.post("/neu")
async def loan_create(request: Request):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    try:
        with db.get() as conn:
            loan_id = loans.save(conn, form, user["id"], saving_accounts=_saving_accounts(form), parts=_parts(form))
    except ledger.Invalid as exc:
        return _page(request, user, None, form, tr(request, exc.key, **exc.kw), 400)
    flash(request, "loan.msg_saved", name=str(form.get("name", "")).strip())
    return back("/kredite/{}".format(loan_id))


@router.post("/reihenfolge")
async def loan_order(request: Request):
    """Kacheln verschieben: ein Platz nach vorne oder hinten (``move``) oder die ganze Reihenfolge eines Bereichs (``order``)."""
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        if form.get("order"):
            loans.reorder(conn, user["id"], [ledger._int(v) for v in str(form.get("order")).split(",")])
        else:
            loan_id, _, step = str(form.get("move", "")).partition(":")
            loans.move(conn, user["id"], ledger._int(loan_id), -1 if step == "-1" else 1)
    return back()


@router.get("/{loan_id}")
def loan_page(request: Request, loan_id: int):
    user = require_module(request, KEY)
    with db.get() as conn:
        loan = loans.get(conn, loan_id, user["id"])
        base = ledger.base_currency(conn)
        if loan:                                # Buchungen mit dem Stichwort vor dem Beginn: Hinweis auf der Seite
            before = loans.payments(conn, loan, user["id"], early=True)
            loan["early"], loan["early_from"] = len(before), before[0][0] if before else None
    if not loan:
        raise HTTPException(404, "error.404")
    return _page(request, user, loan, _values(loan, base))


@router.post("/{loan_id}")
async def loan_update(request: Request, loan_id: int):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        loan = loans.get(conn, loan_id, user["id"])
    if not loan:
        raise HTTPException(404, "error.404")
    try:
        with db.get() as conn:
            if form.get("action") == "delete":
                conn.execute("DELETE FROM loans WHERE id=? AND tenant_id=tenant()", (loan_id,))
                flash(request, "loan.msg_deleted", name=loan["name"])
                return back()
            loans.save(conn, form, user["id"], loan_id, _saving_accounts(form), _parts(form))
    except ledger.Invalid as exc:
        return _page(request, user, loan, form, tr(request, exc.key, **exc.kw), 400)
    flash(request, "loan.msg_saved", name=str(form.get("name", "")).strip())
    return back("/kredite/{}".format(loan_id))
