"""Modul Depots: echte Depots und Musterdepots, Titel, Kurse, Aufträge."""
import csv
import io
import os
import re
import tempfile
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from . import config, db, depot_import, depots, fx, importers, ledger, modules, money, quotes, settlement
from .security import require_csrf
from .web import current_user, flash, render, require_admin, require_module, tr

KEY = "depot"
router = APIRouter(prefix="/depots")
modules.SUMMARIES[KEY] = depots.summary


def back(url="/depots"):
    return RedirectResponse(url, status_code=303)


async def _post(request, write=True):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    return form, require_module(request, KEY, write=write)


def _depot(conn, portfolio_id, user):
    pf = depots.portfolio(conn, portfolio_id, user["id"])
    if not pf:
        raise HTTPException(404, "error.404")
    return pf


def _instrument(conn, instrument_id):
    inst = quotes.instrument(conn, instrument_id)
    if not inst:
        raise HTTPException(404, "error.404")
    return inst


def _fail(request, exc):
    flash(request, exc.key, "error", **exc.kw)


def _cell(text):
    """Text für eine CSV-Zelle: Was eine Tabellenkalkulation als Formel läse, bekommt ein Hochkomma davor."""
    text = str(text or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _ctx(user, **kw):
    kw.update(can_write=user["rights"][KEY] >= modules.WRITE, KINDS=depots.KINDS, TITLE_KINDS=quotes.KINDS,
              PROVIDERS=quotes.PROVIDERS)
    return kw


# --------------------------------------------------------------------------- #
# Übersicht
# --------------------------------------------------------------------------- #

@router.get("")
def overview(request: Request):
    user = require_module(request, KEY)
    with db.get() as conn:
        pfs = depots.portfolios(conn, user["id"])
        for pf in pfs:
            pf["v"] = depots.valuation(conn, pf)
            pf["waiting"] = len(depot_import.waiting(conn, pf["id"]))
        parts, base = depots.totals(conn, user["id"])
        watch = depots.watchlist(conn, user["id"])
    return render(request, "depots.html", _ctx(user, pfs=pfs, parts=parts, base=base, watch=watch))


# --------------------------------------------------------------------------- #
# Depot anlegen und ändern
# --------------------------------------------------------------------------- #

def _owner_ids(form):
    return [uid for uid in (ledger._int(v) for v in form.getlist("owners")) if uid]


def _form(request, user, pf, values=None, error=None, status=200):
    with db.get() as conn:
        people = depots.owner_candidates(conn)
        if pf:      # wer schon dazugehört, bleibt wählbar – auch ohne Recht am Modul oder gesperrt
            people += [o for o in depots.owners(conn, pf["id"]) if o["id"] not in {p["id"] for p in people}]
        if values is not None and hasattr(values, "getlist"):      # abgewiesenes Formular: Auswahl behalten
            private, chosen = values.get("sharing") == "private", set(_owner_ids(values))
        else:
            private = bool(pf and pf["private"])
            chosen = {o["id"] for o in depots.owners(conn, pf["id"])} if pf else set()
        entries = conn.execute("SELECT COUNT(*) FROM trades WHERE portfolio_id=?", (pf["id"],)).fetchone()[0] if pf else 0
        cash_accounts = settlement.heads(conn, user)
    if values is None:
        values = dict(pf)
        for field in ("fee_fixed", "fee_min"):
            values[field] = money.plain(pf[field], pf["currency"]) if pf[field] else ""
        values["fee_pct"] = ("%g" % pf["fee_pct"]) if pf["fee_pct"] else ""
    return render(request, "depot_form.html", _ctx(
        user, pf=pf, form=values, error=error, currencies=money.CURRENCIES, people=people, private=private,
        chosen=chosen | {user["id"]}, entries=entries, cash_accounts=cash_accounts), status=status)


@router.get("/neu")
def depot_new(request: Request, art: str = "real"):
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        base = ledger.base_currency(conn)
    return _form(request, user, None, {"kind": art if art in depots.KINDS else "real", "currency": base,
                                       "start_cash": "100000"})


@router.post("/neu")
async def depot_create(request: Request):
    form, user = await _post(request)
    try:
        with db.get() as conn:
            portfolio_id = depots.save_portfolio(conn, form, user["id"], owner_ids=_owner_ids(form),
                                                 cash_accounts={a["id"] for a in settlement.heads(conn, user)})
    except ledger.Invalid as exc:
        return _form(request, user, None, form, tr(request, exc.key, **exc.kw), 400)
    fx.wake()      # ein Depot in neuer Währung braucht deren Kurse
    flash(request, "dep.msg_saved", name=str(form.get("name", "")).strip())
    return back("/depots/{}".format(portfolio_id))


# --------------------------------------------------------------------------- #
# Übernahme aus dem Programm «Musterdepot» (nur Administratoren)
# --------------------------------------------------------------------------- #

@router.get("/uebernehmen")
def takeover_page(request: Request):
    user = require_admin(request)
    return render(request, "depot_uebernahme.html", _ctx(user, max_mb=config.UPLOAD_MAX_MB))


@router.post("/uebernehmen")
async def takeover(request: Request):
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    user = require_admin(request)
    upload, limit = form.get("file"), config.UPLOAD_MAX_MB * 1024 * 1024
    data = await upload.read(limit + 1) if hasattr(upload, "read") else b""
    if len(data) > limit:
        flash(request, "imp.err_too_big", "error", mb=config.UPLOAD_MAX_MB)
        return back("/depots/uebernehmen")
    handle, path = tempfile.mkstemp(prefix="musterdepot-", suffix=".db", dir=str(config.DATA_DIR))
    try:
        with os.fdopen(handle, "wb") as fh:
            fh.write(data)
        if not data.startswith(b"SQLite format 3\x00"):
            raise ledger.Invalid("dep.err_import")
        with db.get() as conn:
            count, entries = depots.import_musterdepot(conn, path, user["id"])
    except ledger.Invalid as exc:
        _fail(request, exc)
        return back("/depots/uebernehmen")
    finally:
        os.unlink(path)
    fx.wake()
    flash(request, "dep.msg_imported", depots=count, entries=entries)
    return back()


# --------------------------------------------------------------------------- #
# Titel: suchen, aufnehmen, Kurs von Hand
# --------------------------------------------------------------------------- #

@router.get("/titel")
def instruments_page(request: Request, q: str = "", depot: int = 0):
    user = require_module(request, KEY)
    q = q.strip()[:80]
    with db.get() as conn:
        pf = depots.portfolio(conn, depot, user["id"]) if depot else None
        known = depots.known_instruments(conn, user["id"], q or None)
    results, errors = quotes.search(q) if q else ([], [])
    seen = {(k["provider"], k["symbol"]) for k in known}
    results = [r for r in results if (r["provider"], r["symbol"]) not in seen]
    return render(request, "titel.html", _ctx(user, q=q, pf=pf, known=known, results=results, errors=errors,
                                              currencies=money.CURRENCIES, offline=config.OFFLINE))


def _after_pick(pf, instrument_id):
    """Wohin es geht, wenn ein Titel für ein Depot gewählt ist: zum Auftrag (Musterdepot) oder zum Eintrag."""
    if not pf:
        return "/depots/titel/{}".format(instrument_id)
    return "/depots/{}/{}/{}".format(pf["id"], "handel" if pf["kind"] == "paper" else "eintrag", instrument_id)


@router.post("/titel/aufnehmen")
async def instrument_add(request: Request):
    form, user = await _post(request)
    depot = ledger._int(form.get("depot")) or 0
    with db.get() as conn:
        pf = depots.portfolio(conn, depot, user["id"]) if depot else None
    try:
        inst = quotes.get_or_create(str(form.get("provider", "")), str(form.get("symbol", "")), str(form.get("ticker", "")),
                                    str(form.get("name", "")), str(form.get("kind", "")), str(form.get("exchange", "")))
    except ledger.Invalid as exc:
        _fail(request, exc)
        return back("/depots/titel" + ("?depot={}".format(depot) if pf else ""))
    return back(_after_pick(pf, inst["id"]))


@router.post("/titel/neu")
async def instrument_manual(request: Request):
    form, user = await _post(request)
    depot = ledger._int(form.get("depot")) or 0
    try:
        with db.get() as conn:
            pf = depots.portfolio(conn, depot, user["id"]) if depot else None
            instrument_id = quotes.create_manual(conn, form)
    except ledger.Invalid as exc:
        _fail(request, exc)
        return back("/depots/titel" + ("?depot={}".format(depot) if depot else ""))
    fx.wake()
    flash(request, "dep.msg_title_saved", name=str(form.get("name", "")).strip())
    return back(_after_pick(pf, instrument_id))


@router.get("/titel/{instrument_id}")
def instrument_page(request: Request, instrument_id: int):
    user = require_module(request, KEY)
    with db.get() as conn:
        _instrument(conn, instrument_id)
    quotes.refresh_one(instrument_id, max_age=max(config.QUOTE_SECONDS, config.QUOTE_MAX_AGE))
    with db.get() as conn:
        inst = _instrument(conn, instrument_id)
        pfs = depots.portfolios(conn, user["id"])
        for pf in pfs:
            pf["hold"] = depots.holding(conn, pf["id"], instrument_id)
        watched = conn.execute("SELECT 1 FROM watchlist WHERE user_id=? AND instrument_id=?",
                               (user["id"], instrument_id)).fetchone() is not None
        used = depots.instrument_used(conn, instrument_id)
    return render(request, "titel_detail.html", _ctx(user, inst=inst, pfs=pfs, watched=watched, used=used))


@router.post("/titel/{instrument_id}")
async def instrument_action(request: Request, instrument_id: int):
    form = await request.form()
    action = form.get("action")
    form, user = await _post(request, write=action != "watch")      # die Beobachtungsliste gehört jedem selbst
    here = "/depots/titel/{}".format(instrument_id)
    with db.get() as conn:
        inst = _instrument(conn, instrument_id)
        if action == "watch":
            flash(request, "dep.msg_watch_on" if depots.toggle_watch(conn, user["id"], instrument_id) else "dep.msg_watch_off",
                  name=inst["name"])
            return back(here)
        if action == "delete":
            if depots.instrument_used(conn, instrument_id):
                flash(request, "dep.err_title_used", "error")
                return back(here)
            conn.execute("DELETE FROM instruments WHERE id=?", (instrument_id,))
            flash(request, "dep.msg_title_deleted", name=inst["name"])
            return back("/depots/titel")
        if action == "price":
            if inst["provider"] != "manual":
                raise HTTPException(400, "error.400")
            try:
                quotes.set_price(conn, inst, quotes.number(form.get("price")))
            except ledger.Invalid as exc:
                _fail(request, exc)
                return back(here)
    if action == "price":
        depots.process_open_orders()
        flash(request, "dep.msg_price_set", name=inst["name"])
    elif action == "refresh":
        key = quotes.refresh([inst], max_age=0).get(instrument_id) or quotes.load_history(instrument_id, force=True)
        flash(request, key or "dep.msg_refreshed", "error" if key else "ok")
    else:
        raise HTTPException(400, "error.400")
    return back(here)


def _json_user(request):
    user = current_user(request)
    if not user or user["rights"].get(KEY, 0) < modules.READ:
        return None
    return user


@router.get("/api/titel/{instrument_id}/verlauf")
def api_instrument_history(request: Request, instrument_id: int, range: str = "1y"):
    if not _json_user(request):
        return JSONResponse({"error": "401"}, status_code=401)
    error = quotes.load_history(instrument_id)
    since = (date.today() - timedelta(days=depots.RANGES.get(range, 366))).isoformat()
    with db.get() as conn:
        rows = conn.execute("SELECT day, close FROM price_history WHERE instrument_id=? AND day>=? ORDER BY day",
                            (instrument_id, since)).fetchall()
    return {"points": [[r[0], r[1]] for r in rows], "error": tr(request, error) if error else None}


@router.get("/api/titel/{instrument_id}/kurs")
def api_price_on(request: Request, instrument_id: int, tag: str = "", depot: int = 0):
    """Vorschlag für Kurs und Wechselkurs an einem Tag – für Einträge mit Datum."""
    user = _json_user(request)
    if not user:
        return JSONResponse({"error": "401"}, status_code=401)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", tag) or tag > date.today().isoformat():
        return JSONResponse({"error": "400"}, status_code=400)
    with db.get() as conn:
        pf = _depot(conn, depot, user)
        inst = _instrument(conn, instrument_id)
    price, price_day = quotes.price_on(instrument_id, tag)
    with db.get() as conn:
        rate = fx.factor(conn, inst["currency"], pf["currency"], tag)
    return {"price": price, "price_day": price_day, "fx": rate}


@router.get("/api/{portfolio_id}/verlauf")
def api_portfolio_history(request: Request, portfolio_id: int, range: str = "max"):
    user = _json_user(request)
    if not user:
        return JSONResponse({"error": "401"}, status_code=401)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        fresh = [r[0] for r in conn.execute(
            "SELECT DISTINCT i.id FROM trades t JOIN instruments i ON i.id=t.instrument_id WHERE t.portfolio_id=? "
            "AND i.provider<>'manual' AND i.history_at IS NULL", (portfolio_id,))]
    for instrument_id in fresh:      # ein eben aufgenommener Titel: den Kursverlauf gleich holen, nicht erst der Hintergrunddienst
        quotes.load_history(instrument_id)
    with db.get() as conn:
        points, invested = depots.history(conn, pf, depots.RANGES.get(range, 100000))
    return {"points": points, "invested": invested}


# --------------------------------------------------------------------------- #
# Ein Depot
# --------------------------------------------------------------------------- #

@router.get("/{portfolio_id}")
def depot_page(request: Request, portfolio_id: int):
    user = require_module(request, KEY)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        v = depots.valuation(conn, pf)
        cash_known, cash_loose = settlement.pending(conn, pf, user)
        cash_account = next((a for a in settlement.family(conn, pf, user) if a["id"] == pf["account_id"]), None)
        return render(request, "depot.html", _ctx(
            user, pf=pf, v=v, allocation=depots.allocation(v), orders=depots.orders(conn, portfolio_id, recent_only=True),
            cash_waiting=len(cash_known) + len(cash_loose), cash_account=cash_account,
            statements=depot_import.waiting(conn, portfolio_id), max_mb=config.UPLOAD_MAX_MB,
            txs=depots.trades(conn, portfolio_id, limit=10),
            owner_names=", ".join(o["display_name"] or o["username"] for o in depots.owners(conn, portfolio_id))))


@router.get("/{portfolio_id}/einstellungen")
def depot_edit(request: Request, portfolio_id: int):
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
    return _form(request, user, pf)


@router.post("/{portfolio_id}/einstellungen")
async def depot_update(request: Request, portfolio_id: int):
    form, user = await _post(request)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
    if form.get("action") == "delete":
        with db.get() as conn:
            depots.delete_portfolio(conn, portfolio_id)
        flash(request, "dep.msg_deleted", name=pf["name"])
        return back()
    try:
        with db.get() as conn:
            depots.save_portfolio(conn, form, user["id"], portfolio_id, _owner_ids(form),
                                  {a["id"] for a in settlement.heads(conn, user)})
    except ledger.Invalid as exc:
        return _form(request, user, pf, form, tr(request, exc.key, **exc.kw), 400)
    flash(request, "dep.msg_saved", name=str(form.get("name", "")).strip())
    return back("/depots/{}".format(portfolio_id))


@router.post("/{portfolio_id}/aktualisieren")
async def depot_refresh(request: Request, portfolio_id: int):
    form, user = await _post(request, write=False)
    with db.get() as conn:
        _depot(conn, portfolio_id, user)
        insts = db.all_(conn, "SELECT * FROM instruments WHERE id IN (SELECT instrument_id FROM holdings WHERE "
                              "portfolio_id=? UNION SELECT instrument_id FROM orders WHERE portfolio_id=? AND status='open')",
                        (portfolio_id, portfolio_id))
    errors = quotes.refresh(insts, max_age=15)
    filled = depots.process_open_orders()
    if errors:
        flash(request, sorted(set(errors.values()))[0], "error")
    else:
        flash(request, "dep.msg_quotes_filled" if filled else "dep.msg_quotes", n=filled)
    return back("/depots/{}".format(portfolio_id))


@router.post("/{portfolio_id}/geld")
async def depot_cash(request: Request, portfolio_id: int):
    form, user = await _post(request)
    kind = str(form.get("kind", ""))
    try:
        with db.get() as conn:
            pf = _depot(conn, portfolio_id, user)
            try:
                amount = money.parse(form.get("amount") or "", pf["currency"])
            except ValueError:
                raise ledger.Invalid("hh.amount_invalid", value=form.get("amount"))
            depots.cash_booking(conn, pf, kind, amount, str(form.get("note", "")).strip())
        flash(request, "dep.msg_cash_" + kind, amount=money.fmt(amount, pf["currency"]))
    except ledger.Invalid as exc:
        _fail(request, exc)
    return back("/depots/{}".format(portfolio_id))


@router.get("/{portfolio_id}/buchungen")
def depot_entries(request: Request, portfolio_id: int, format: str = ""):
    user = require_module(request, KEY)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        txs = depots.trades(conn, portfolio_id)
        orders = depots.orders(conn, portfolio_id)
    if format == "csv":
        t = lambda key: tr(request, key)      # noqa: E731
        buf = io.StringIO()
        out = csv.writer(buf, delimiter=";")
        out.writerow([t("hh.date"), t("hh.type"), t("dep.title"), t("dep.ticker"), t("dep.quantity"), t("dep.price"),
                      t("hh.currency"), t("dep.fx"), t("dep.fee"), t("dep.tax"), "{} {}".format(t("hh.amount"), pf["currency"]),
                      t("dep.realized"), t("hh.note")])
        for row in reversed(txs):
            out.writerow([row["traded_on"], t("dep.tx_" + row["kind"]), _cell(row["name"]), _cell(row["ticker"]),
                          row["quantity"] if row["quantity"] is not None else "", row["price"] or "",
                          row["inst_currency"] or "", row["fx"] or "", money.plain(row["fee"], pf["currency"]),
                          money.plain(row["tax"], pf["currency"]),
                          ("-" if row["amount"] < 0 else "") + money.plain(row["amount"], pf["currency"]),
                          "" if row["realized"] is None else ("-" if row["realized"] < 0 else "") + money.plain(row["realized"], pf["currency"]),
                          _cell(row["note"])])
        name = re.sub(r"[^A-Za-z0-9_-]+", "_", pf["name"]).strip("_") or "depot"
        return Response("﻿" + buf.getvalue(), media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": 'attachment; filename="{}-{}.csv"'.format(name, date.today().isoformat())})
    return render(request, "depot_buchungen.html", _ctx(user, pf=pf, txs=txs, orders=orders, deletable=True))


@router.post("/{portfolio_id}/buchungen/{trade_id}/loeschen")
async def entry_delete(request: Request, portfolio_id: int, trade_id: int):
    form, user = await _post(request)
    try:
        with db.get() as conn:
            pf = _depot(conn, portfolio_id, user)
            if not depots.delete_trade(conn, pf, trade_id):
                raise HTTPException(404, "error.404")
        flash(request, "dep.msg_entry_deleted")
    except ledger.Invalid as exc:
        _fail(request, exc)
    return back("/depots/{}/buchungen".format(portfolio_id))


# --------------------------------------------------------------------------- #
# Depotauszug der Bank (MT571) einlesen und abgleichen
# --------------------------------------------------------------------------- #

@router.post("/{portfolio_id}/auszug")
async def statement_upload(request: Request, portfolio_id: int):
    form, user = await _post(request)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
    upload, limit = form.get("file"), config.UPLOAD_MAX_MB * 1024 * 1024
    data = await upload.read(limit + 1) if hasattr(upload, "read") else b""
    try:
        if len(data) > limit:
            raise importers.ParseError("imp.err_too_big", mb=config.UPLOAD_MAX_MB)
        if not data.strip():
            raise importers.ParseError("imp.err_empty")
        if not importers.mt571.looks_like(data):
            raise importers.ParseError("dep.stmt_err_format")
        statement_id = depot_import.store(pf, data, getattr(upload, "filename", "") or "", user["id"])
    except importers.ParseError as exc:
        _fail(request, exc)
        return back("/depots/{}".format(portfolio_id))
    return back("/depots/{}/auszug/{}".format(portfolio_id, statement_id))


@router.get("/{portfolio_id}/auszug/{statement_id}")
def statement_page(request: Request, portfolio_id: int, statement_id: int):
    user = require_module(request, KEY)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        statement = depot_import.get(conn, pf, statement_id)
        if not statement:
            raise HTTPException(404, "error.404")
        rows, missing, loose = depot_import.plan(conn, pf, statement)
    return render(request, "depot_auszug.html", _ctx(
        user, pf=pf, st=statement, rows=rows, missing=missing, loose=loose,
        todo=sum(1 for row in rows if row["action"] != "ok") + len(missing),
        account_differs="dep.stmt_note_account" in statement["notes"]))


@router.post("/{portfolio_id}/auszug/{statement_id}")
async def statement_action(request: Request, portfolio_id: int, statement_id: int):
    form, user = await _post(request)
    here = "/depots/{}/auszug/{}".format(portfolio_id, statement_id)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        statement = depot_import.get(conn, pf, statement_id)
        if not statement:
            raise HTTPException(404, "error.404")
        if form.get("action") == "drop":
            try:
                depot_import.drop(conn, pf, statement_id)
                flash(request, "dep.stmt_msg_dropped")
            except ledger.Invalid as exc:
                _fail(request, exc)
            return back("/depots/{}".format(portfolio_id))
    try:
        count = depot_import.book(pf, statement_id, [str(v) for v in form.getlist("pick")],
                                  tr(request, "dep.stmt_entry_note", day=".".join(reversed(statement["day"].split("-")))))
    except ledger.Invalid as exc:
        _fail(request, exc)
        return back(here)
    flash(request, "dep.stmt_msg_booked", n=count)
    return back("/depots/{}".format(portfolio_id))


# --------------------------------------------------------------------------- #
# Käufe und Verkäufe vom Verrechnungskonto
# --------------------------------------------------------------------------- #

@router.get("/{portfolio_id}/konto")
def cash_page(request: Request, portfolio_id: int):
    user = require_module(request, KEY)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        accounts = settlement.family(conn, pf, user)
        if not accounts:                    # kein Verrechnungskonto – oder eines, das dieser Benutzer nicht sieht
            raise HTTPException(404, "error.404")
        known, loose = settlement.pending(conn, pf, user)
        return render(request, "depot_konto.html", _ctx(
            user, pf=pf, account=accounts[0], rows=known, loose=loose, assets=settlement.assets(conn, known, user["id"]),
            offline=config.OFFLINE, NEW_MANUAL=settlement.NEW_MANUAL))


@router.post("/{portfolio_id}/konto")
async def cash_action(request: Request, portfolio_id: int):
    form, user = await _post(request)
    here = "/depots/{}/konto".format(portfolio_id)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        if not settlement.family(conn, pf, user):
            raise HTTPException(404, "error.404")
        if form.get("skip"):
            try:
                settlement.skip(conn, pf, user, ledger._int(form.get("skip")))
                flash(request, "dep.stl_msg_skipped")
            except ledger.Invalid as exc:
                _fail(request, exc)
            return back(here)
    try:
        count = settlement.book(pf, user, {ledger._int(v) for v in form.getlist("pick")},
                                {key[6:]: str(value) for key, value in form.items() if key.startswith("title:")})
    except ledger.Invalid as exc:
        _fail(request, exc)
        return back(here)
    flash(request, "dep.stl_msg_booked", n=count)
    return back("/depots/{}".format(portfolio_id))


# --------------------------------------------------------------------------- #
# Handeln im Musterdepot
# --------------------------------------------------------------------------- #

@router.get("/{portfolio_id}/handel/{instrument_id}")
def trade_form(request: Request, portfolio_id: int, instrument_id: int, side: str = "buy"):
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        _instrument(conn, instrument_id)
    if pf["kind"] != "paper":
        return back("/depots/{}/eintrag/{}".format(portfolio_id, instrument_id))
    inst = quotes.refresh_one(instrument_id)
    with db.get() as conn:
        rate = fx.factor(conn, inst["currency"], pf["currency"])
        hold = depots.holding(conn, portfolio_id, instrument_id)
        free = depots.free_quantity(conn, portfolio_id, instrument_id)
    return render(request, "depot_handel.html", _ctx(
        user, pf=pf, inst=inst, fx=rate, hold=hold, free_qty=free, side=side if side in depots.SIDES else "buy",
        cash_major=depots.major(pf["cash"], pf["currency"]), fee_fixed=depots.major(pf["fee_fixed"], pf["currency"]),
        fee_min=depots.major(pf["fee_min"], pf["currency"])))


@router.post("/{portfolio_id}/handel/{instrument_id}")
async def trade_submit(request: Request, portfolio_id: int, instrument_id: int):
    form, user = await _post(request)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        inst = _instrument(conn, instrument_id)
    side = str(form.get("side", "buy"))
    try:
        order = depots.place_order(pf, instrument_id, side, str(form.get("order_type", "market")),
                                   quotes.number(form.get("quantity")), quotes.number(form.get("limit_price")),
                                   quotes.number(form.get("stop_price")), str(form.get("valid_until", "")).strip() or None)
    except ledger.Invalid as exc:
        _fail(request, exc)
        return back("/depots/{}/handel/{}?side={}".format(portfolio_id, instrument_id, side if side in depots.SIDES else "buy"))
    flash(request, "dep.msg_order_{}_{}".format("filled" if order["status"] == "filled" else "open", side),
          qty=depots.qty_text(order["quantity"]), name=inst["name"])
    return back("/depots/{}".format(portfolio_id))


@router.post("/{portfolio_id}/auftrag/{order_id}/loeschen")
async def order_cancel(request: Request, portfolio_id: int, order_id: int):
    form, user = await _post(request)
    try:
        with db.get() as conn:
            _depot(conn, portfolio_id, user)
            depots.cancel_order(conn, portfolio_id, order_id)
        flash(request, "dep.msg_order_cancelled")
    except ledger.Invalid as exc:
        _fail(request, exc)
    return back("/depots/{}".format(portfolio_id))


# --------------------------------------------------------------------------- #
# Eintrag mit Datum: Kauf, Verkauf, Dividende
# --------------------------------------------------------------------------- #

def _entry_form(request, user, pf, inst, values, error=None, status=200):
    with db.get() as conn:
        hold = depots.holding(conn, pf["id"], inst["id"])
    kind = values.get("kind") if values.get("kind") in depots.ENTRY_KINDS else "buy"
    return render(request, "depot_eintrag.html", _ctx(
        user, pf=pf, inst=inst, form=values, kind=kind, hold=hold, error=error, today=date.today().isoformat(),
        cash_major=depots.major(pf["cash"], pf["currency"]), fee_fixed=depots.major(pf["fee_fixed"], pf["currency"]),
        fee_min=depots.major(pf["fee_min"], pf["currency"])), status=status)


@router.get("/{portfolio_id}/eintrag/{instrument_id}")
def entry_form(request: Request, portfolio_id: int, instrument_id: int, art: str = "buy"):
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        inst = _instrument(conn, instrument_id)
    return _entry_form(request, user, pf, inst, {"kind": art, "day": date.today().isoformat(), "funding": "deposit"})


@router.post("/{portfolio_id}/eintrag/{instrument_id}")
async def entry_submit(request: Request, portfolio_id: int, instrument_id: int):
    form, user = await _post(request)
    with db.get() as conn:
        pf = _depot(conn, portfolio_id, user)
        inst = _instrument(conn, instrument_id)
    try:
        with db.get() as conn:
            depots.book_entry(conn, pf, inst, form)
    except ledger.Invalid as exc:
        return _entry_form(request, user, pf, inst, form, tr(request, exc.key, **exc.kw), 400)
    kind = form.get("kind") if form.get("kind") in depots.ENTRY_KINDS else "buy"
    flash(request, "dep.msg_entry_" + kind, name=inst["name"])
    return back("/depots/{}".format(portfolio_id))
