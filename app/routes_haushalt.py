"""Modul Haushaltsbuch: Übersicht, Konten, Buchungen, Kategorien."""
from datetime import date
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import budget, classify, db, fx, ledger, llm, modules, money, tenants
from .security import require_csrf
from .web import flash, render, require_module, tr

KEY = "haushalt"
router = APIRouter(prefix="/haushalt")
modules.SUMMARIES[KEY] = ledger.summary


def back(url):
    return RedirectResponse(url, status_code=303)


def _next(form, default):
    url = str(form.get("next") or "")
    return url if url.startswith("/haushalt") and "\\" not in url and "//" not in url else default


def _ctx(request, user, **kw):
    return dict(kw, can_write=user["rights"][KEY] >= modules.WRITE, TYPES=ledger.TYPES)


async def _post(request):
    """Formular eines Schreibwegs: Token und Recht «schreiben» geprüft."""
    form = await request.form()
    require_csrf(request, str(form.get("csrf", "")))
    return form, require_module(request, KEY, write=True)


def _or_404(row):
    if not row:
        raise HTTPException(404, "error.404")
    return row


# --------------------------------------------------------------------------- #
# Übersicht
# --------------------------------------------------------------------------- #

@router.get("")
def overview(request: Request):
    user = require_module(request, KEY)
    today = date.today()
    with db.get() as conn:
        accounts = ledger.accounts(conn, user["id"])
        total, base, missing = ledger.wealth(conn, user["id"], accounts)
        convert = fx.Converter(conn, base)
        heads = {acc["id"]: acc for acc in accounts if acc["n_subs"]}
        for acc in accounts:
            acc["in_base"] = convert(acc["balance"], acc["currency"]) if acc["currency"] != base else None
            # Hauptkonto: dazu die Summe mit allen offenen Unterkonten, in der Leitwährung
            head = heads.get(acc["id"] if acc["n_subs"] else acc["parent_id"] if acc["sub"] else None)
            if head is not None and not acc["closed"]:
                head["family"] = head.get("family", 0) + (convert(acc["balance"], acc["currency"]) or 0)
        flow = ledger.month_flow(conn, user["id"], today.year, today.month)
        recent, _ = ledger.transactions(conn, {}, user["id"])
    return render(request, "haushalt.html", _ctx(
        request, user, accounts=accounts, total=total, base=base,
        missing=sorted(set(missing) | set(flow["missing"])), flow=flow, recent=recent[:10]))


# --------------------------------------------------------------------------- #
# Konten
# --------------------------------------------------------------------------- #

def _move_targets(user):
    """Mandanten, in die der Benutzer ein Konto des aktiven verschieben darf: die anderen, die er auch verwaltet."""
    if not user.get("manages"):
        return []
    return [m for m in user["tenants"] if m["id"] != user["tenant"]["id"] and m["role"] == "admin"]


def _account_form(request, user, acc, values=None, error=None, status=200):
    targets, moving = (_move_targets(user) if acc else []), None
    with db.get() as conn:
        if targets and not acc["parent_id"]:
            moving = tenants.move_preview(conn, acc["id"], user["tenant"]["id"])
        holders, kinds = ledger.holders(conn, user["id"]), ledger.kinds(conn)
        heads = ledger.heads(conn, user["id"], acc["id"] if acc else None)
        if acc and acc["parent_id"] and acc["parent_id"] not in {h["id"] for h in heads}:
            heads += [h for h in [ledger.account(conn, acc["parent_id"], user["id"])] if h]     # geschlossenes Hauptkonto
    return render(request, "konto_form.html", _ctx(
        request, user, account=acc, form=values if values is not None else (acc or {}), error=error,
        currencies=money.CURRENCIES, holders=holders, kinds=kinds, heads=heads, move_targets=targets, moving=moving),
        status=status)


@router.get("/konten/neu")
def account_new(request: Request, unter: str = ""):
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        base = ledger.base_currency(conn)
    return _account_form(request, user, None, {"currency": base, "kind": "bank", "parent_id": ledger._int(unter)})


@router.post("/konten/neu")
async def account_create(request: Request):
    form, user = await _post(request)
    try:
        with db.get() as conn:
            account_id = ledger.save_account(conn, form, user["id"])
    except ledger.Invalid as exc:
        return _account_form(request, user, None, form, tr(request, exc.key, **exc.kw), 400)
    fx.wake()      # ein Konto in neuer Währung braucht deren Kurse
    flash(request, "hh.account_saved", name=str(form.get("name", "")).strip())
    return back("/haushalt/konten/{}".format(account_id))


@router.get("/konten/{account_id}/bearbeiten")
def account_edit(request: Request, account_id: int):
    user = require_module(request, KEY, write=True)
    with db.get() as conn:
        acc = _or_404(ledger.account(conn, account_id, user["id"]))
    return _account_form(request, user, acc)


@router.post("/konten/{account_id}/bearbeiten")
async def account_update(request: Request, account_id: int):
    form, user = await _post(request)
    with db.get() as conn:
        acc = _or_404(ledger.account(conn, account_id, user["id"]))
    try:
        with db.get() as conn:
            if form.get("action") == "delete":
                ledger.delete_account(conn, account_id)
            else:
                ledger.save_account(conn, form, user["id"], account_id)
    except ledger.Invalid as exc:
        return _account_form(request, user, acc, form, tr(request, exc.key, **exc.kw), 400)
    if form.get("action") == "delete":
        flash(request, "hh.account_deleted", name=acc["name"])
        return back("/haushalt")
    fx.wake()
    flash(request, "hh.account_saved", name=str(form.get("name", "")).strip())
    return back("/haushalt/konten/{}".format(account_id))


@router.post("/konten/{account_id}/verschieben")
async def account_move(request: Request, account_id: int):
    """Verschiebt ein Konto in einen anderen Mandanten – für alle, die beide Mandanten verwalten."""
    form, user = await _post(request)
    targets = {m["id"]: m for m in _move_targets(user)}
    if not targets:
        raise HTTPException(403, "error.tenant_admin_only")
    with db.get() as conn:
        acc = _or_404(ledger.account(conn, account_id, user["id"]))
    target = targets.get(ledger._int(form.get("tenant")))
    try:
        if not target:
            raise ledger.Invalid("tenant.move_target")
        with db.get() as conn:
            done = tenants.move_account(conn, account_id, user["tenant"]["id"], target["id"])
    except ledger.Invalid as exc:
        return _account_form(request, user, acc, None, tr(request, exc.key, **exc.kw), 400)
    fx.wake()      # im Ziel kann eine andere Leitwährung gelten
    flash(request, "tenant.moved", name=acc["name"], tenant=target["name"], n=done["transactions"], categories=done["categories"])
    return back("/haushalt")


# --------------------------------------------------------------------------- #
# Buchungen
# --------------------------------------------------------------------------- #

def _filters(source, account_id=None):
    """Die Filter der Liste – aus der Adresse einer Seite oder aus den Feldern eines Formulars."""
    q = getattr(source, "query_params", source)
    f = {"account": account_id or ledger._int(q.get("konto")), "type": q.get("art") or "",
         "start": "", "end": "", "q": (q.get("q") or "").strip()[:100]}
    category = q.get("kategorie") or ""
    f["category"] = "none" if category == "none" else ledger._int(category)
    for key, name in (("start", "von"), ("end", "bis")):
        try:
            f[key] = ledger.valid_day(q.get(name), required=False) or ""
        except ledger.Invalid:
            pass
    return f


def _list(request, user, account_id=None):
    filters = _filters(request, account_id)
    page = max(ledger._int(request.query_params.get("seite")) or 1, 1)
    with db.get() as conn:
        acc = _or_404(ledger.account(conn, account_id, user["id"])) if account_id else None
        rows, more = ledger.transactions(conn, filters, user["id"], page)
        if page > 1 and not rows:       # die Seite gibt es nicht mehr, etwa nach dem Löschen
            page, (rows, more) = 1, ledger.transactions(conn, filters, user["id"], 1)
        ctx = _ctx(request, user, account=acc, rows=rows, more=more, page=page, filters=filters,
                   totals=ledger.totals(conn, filters, user["id"]), accounts=ledger.accounts(conn, user["id"]),
                   categories=ledger.categories(conn, user["id"]),
                   family=ledger.family(conn, acc, user["id"]) if acc else (None, []), today=date.today().isoformat())
    # Adresse der Liste ohne Seitenzahl: für Blättern und für «zurück nach dem Speichern»
    params = {k: v for k, v in request.query_params.items() if k != "seite" and v}
    ctx["query"] = urlencode(params)
    ctx["here"] = request.url.path + ("?" + urlencode(dict(params, seite=page)) if params or page > 1 else "")
    ctx["filtered"] = any(filters[k] for k in ("type", "category", "start", "end", "q")) or \
        (not account_id and filters["account"])
    # «Alle Buchungen dieser Liste löschen» gibt es nur für ein einzelnes Konto
    ctx["n_listed"] = sum(s["n"] for s in ctx["totals"])
    ctx["bulk_query"] = urlencode(dict(params, konto=filters["account"], next=request.url.path +
                                       ("?" + urlencode(params) if params else ""))) if filters["account"] else ""
    return render(request, "buchungen.html", ctx)


@router.post("/konten/{account_id}/abgleich")
async def account_reconcile(request: Request, account_id: int):
    """Saldo abgleichen: Der Benutzer nennt den echten Stand an einem Tag, die Differenz wird gebucht."""
    form, user = await _post(request)
    try:
        with db.get() as conn:
            acc = _or_404(ledger.account(conn, account_id, user["id"]))
            diff = ledger.reconcile(conn, acc, user["id"], form.get("day"), str(form.get("balance", "")),
                                    tr(request, "hh.reconcile_text"))
        if diff:
            flash(request, "hh.reconciled", amount=money.fmt(diff, acc["currency"], plus=True))
        else:
            flash(request, "hh.reconcile_same")
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
    return back("/haushalt/konten/{}".format(account_id))


@router.get("/konten/{account_id}")
def account_page(request: Request, account_id: int):
    return _list(request, require_module(request, KEY), account_id)


@router.get("/buchungen")
def transactions_page(request: Request):
    return _list(request, require_module(request, KEY))


def _foreign_accounts(conn, user):
    """Konten in den anderen Mandanten des Benutzers, auf die er buchen darf – als Gegenkonto eines Übertrags über
    die Grenze: [(Mandant, [Konten])]"""
    groups = []
    for tenant in user["tenants"]:
        if tenant["id"] == user["tenant"]["id"] or modules.rights_of(conn, user, tenant["id"])[KEY] < modules.WRITE:
            continue
        with db.use_tenant(tenant["id"]):
            rows = [a for a in ledger.accounts(conn, user["id"]) if not a["closed"]]
        if rows:
            groups.append((tenant, rows))
    return groups


def _tx_form(request, user, tx, values, error=None, status=200):
    with db.get() as conn:
        accounts = [a for a in ledger.accounts(conn, user["id"])
                    if not a["closed"] or (tx and a["id"] == tx["account_id"])]
        categories = ledger.categories(conn, user["id"])
        foreign = [] if tx else _foreign_accounts(conn, user)
    return render(request, "buchung_form.html", _ctx(
        request, user, tx=tx, form=values, error=error, accounts=accounts, categories=categories, foreign=foreign,
        next=_next(values, "")), status=status)


def _saved(request, learned):
    """Meldung nach dem Speichern – mit dem, was Fünfliber daraus gelernt hat."""
    if learned and learned[1]:
        flash(request, "cls.learned_more", name=learned[0], n=learned[1])
    elif learned:
        flash(request, "cls.learned", name=learned[0])
    else:
        flash(request, "hh.tx_saved")


@router.get("/buchungen/neu")
def tx_new(request: Request):
    user = require_module(request, KEY, write=True)
    values = {"account_id": request.query_params.get("konto", ""), "booked_on": date.today().isoformat(),
              "direction": "out", "type": "expense", "next": request.query_params.get("next", "")}
    return _tx_form(request, user, None, values)


@router.post("/buchungen/neu")
async def tx_create(request: Request):
    form, user = await _post(request)
    try:
        with db.get() as conn:
            foreign = {a["id"]: a for _, rows in _foreign_accounts(conn, user) for a in rows}
            tx_id = ledger.save_transaction(conn, form, user["id"], foreign=foreign)
            account_id = ledger.transaction(conn, tx_id, user["id"])["account_id"]
            learned = classify.learn(conn, tx_id)
    except ledger.Invalid as exc:
        return _tx_form(request, user, None, form, tr(request, exc.key, **exc.kw), 400)
    _saved(request, learned)
    if form.get("again") == "1":      # «Speichern und weitere erfassen»
        return back("/haushalt/buchungen/neu?" + urlencode({"konto": account_id, "next": _next(form, "")}))
    return back(_next(form, "/haushalt/konten/{}".format(account_id)))


# Mehrere Buchungen löschen: erst eine Seite, die zeigt, was es trifft; gelöscht wird nach der Bestätigung dort.

def _bulk_page(request, user, sel, target, ids=None, filters=None):
    return render(request, "buchungen_loeschen.html", _ctx(
        request, user, sel=sel, next=target, ids=ids, filters=filters,
        currencies=sorted({g["currency"] for g in sel["groups"]})))


def _nothing(request, target):
    flash(request, "hh.bulk_none", "error")
    return back(target)


@router.get("/buchungen/loeschen")
def bulk_all(request: Request):
    """Bestätigungsseite für alle Buchungen, die zu den Filtern eines Kontos passen."""
    user = require_module(request, KEY, write=True)
    filters = _filters(request)
    target = _next(request.query_params, "/haushalt/buchungen")
    if not filters["account"]:
        raise HTTPException(400, "error.400")
    with db.get() as conn:
        sel = ledger.selection(conn, user["id"], filters=filters)
    return _bulk_page(request, user, sel, target, filters=filters) if sel["n"] else _nothing(request, target)


@router.post("/buchungen/loeschen")
async def bulk_delete(request: Request):
    """Mit angekreuzten Buchungen aus der Liste: die Bestätigungsseite. Von dort, mit ``confirm``: löschen."""
    form, user = await _post(request)
    target = _next(form, "/haushalt/buchungen")
    filters = _filters(form) if form.get("scope") == "filter" else None
    if filters is not None and not filters["account"]:
        raise HTTPException(400, "error.400")
    ids = None if filters is not None else [ledger._int(v) for v in form.getlist("tx")]
    with db.get() as conn:
        sel = ledger.selection(conn, user["id"], ids=ids, filters=filters)
        confirmed = bool(sel["n"]) and form.get("confirm") == "1"
        # Gelöscht wird nur, was die Bestätigungsseite gezeigt hat: Hat sich die Auswahl seither geändert, nichts.
        changed = confirmed and ledger._int(form.get("expected")) != sel["n"]
        empty = None
        if confirmed and not changed:
            ledger.delete_transactions(conn, sel["ids"])
            empty = ledger.emptied(conn, [g["account_id"] for g in sel["groups"]])
    if not sel["n"]:
        return _nothing(request, target)
    if not confirmed:
        return _bulk_page(request, user, sel, target, ids=sel["ids"], filters=filters)
    if changed:
        flash(request, "hh.bulk_changed", "error")
    elif empty:
        flash(request, "hh.bulk_deleted_empty", n=sel["n"], account=empty["name"],
              amount=money.fmt(empty["opening_balance"], empty["currency"]))
    else:
        flash(request, "hh.bulk_deleted", n=sel["n"])
    return back(target)


@router.get("/buchungen/{tx_id}")
def tx_edit(request: Request, tx_id: int):
    user = require_module(request, KEY)
    with db.get() as conn:
        tx = _or_404(ledger.transaction(conn, tx_id, user["id"], user["tenants"]))
    values = dict(tx, direction="in" if tx["amount"] > 0 else "out", amount=money.plain(tx["amount"], tx["currency"]),
                  next=request.query_params.get("next", ""))
    return _tx_form(request, user, tx, values)


@router.post("/buchungen/{tx_id}")
async def tx_update(request: Request, tx_id: int):
    form, user = await _post(request)
    with db.get() as conn:
        tx = _or_404(ledger.transaction(conn, tx_id, user["id"]))
    target = _next(form, "/haushalt/konten/{}".format(tx["account_id"]))
    if form.get("action") == "delete":
        with db.get() as conn:
            ledger.delete_transaction(conn, tx_id)
        flash(request, "hh.tx_deleted")
        return back(target)
    try:
        with db.get() as conn:
            ledger.save_transaction(conn, form, user["id"], tx_id)
            after = ledger.transaction(conn, tx_id, user["id"])
            # Gelernt wird aus einer Korrektur – nicht, wenn nur Betrag oder Notiz ändern
            changed = (after["type"], after["category_id"]) != (tx["type"], tx["category_id"])
            learned = classify.learn(conn, tx_id) if changed else None
    except ledger.Invalid as exc:
        return _tx_form(request, user, tx, form, tr(request, exc.key, **exc.kw), 400)
    _saved(request, learned)
    return back(target)


# --------------------------------------------------------------------------- #
# Kategorien
# --------------------------------------------------------------------------- #

@router.get("/kategorien")
def categories_page(request: Request):
    user = require_module(request, KEY)
    with db.get() as conn:
        groups = ledger.categories(conn, user["id"])
    return render(request, "kategorien.html", _ctx(request, user, groups=groups))


@router.post("/kategorien")
async def categories_change(request: Request):
    form, user = await _post(request)
    action, category_id = form.get("action"), ledger._int(form.get("id"))
    try:
        with db.get() as conn:
            if action == "add":
                ledger.add_category(conn, form.get("name"), ledger._int(form.get("parent_id")))
                flash(request, "hh.cat_saved")
            elif action == "rename" and category_id:           # Name – und bei einer Kategorie auf Wunsch die Gruppe
                old = ledger.category(conn, category_id)
                ledger.rename_category(conn, category_id, form.get("name"))
                parent_id = ledger._int(form.get("parent_id"))
                if old and old["parent_id"] is not None and parent_id and parent_id != old["parent_id"]:
                    if not ledger.place_category(conn, category_id, parent_id):
                        raise HTTPException(400, "error.400")
                budget.category_changed(conn, old, ledger.category(conn, category_id))
                flash(request, "hh.cat_saved")
            elif action == "move" and category_id:             # mit der Maus an einen anderen Platz gezogen
                old = ledger.category(conn, category_id)
                order = [ledger._int(x) for x in str(form.get("order") or "").split(",")]
                if not ledger.place_category(conn, category_id, ledger._int(form.get("parent")), order):
                    raise HTTPException(400, "error.400")
                budget.category_changed(conn, old, ledger.category(conn, category_id))
            elif action == "delete" and category_id:
                ledger.delete_category(conn, category_id)
                flash(request, "hh.cat_deleted")
            else:
                raise HTTPException(400, "error.400")
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
    return back("/haushalt/kategorien")


# --------------------------------------------------------------------------- #
# Einordnung: Regeln, Überträge, Sprachmodell
# --------------------------------------------------------------------------- #

@router.get("/einordnung")
def classify_page(request: Request):
    user = require_module(request, KEY)
    st = llm.settings()
    with db.get() as conn:
        proposals, n_proposals = classify.proposals(conn, user["id"])
        ctx = _ctx(request, user, rules=classify.rules(conn, user["id"]), open=classify.unclassified(conn, user["id"]),
                   categories=ledger.categories(conn, user["id"]), proposals=proposals, n_proposals=n_proposals,
                   n_rejected=classify.rejected(conn, user["id"]))
    error = None
    state = llm.state_for(user["tenant"]["id"])       # der Lauf eines anderen Mandanten zeigt hier nur, dass er läuft
    if state["error"]:
        import json
        data = json.loads(state["error"])
        error = tr(request, data["key"], **data["kw"])
    ctx.update(llm_on=llm.enabled(st), llm_provider=st["provider"], llm_model=llm.model_of(st), llm_state=state,
               llm_error=error, MODES=classify.MODES)
    return render(request, "einordnung.html", ctx)


def _decide(conn, form, user):
    """Übernimmt oder verwirft die angekreuzten Vorschläge; Art und Kategorie können im Formular geändert sein."""
    ids = [i for i in (ledger._int(v) for v in form.getlist("pick")) if i]
    # nur was das Formular wirklich mitbringt, gilt als Wahl des Benutzers; sonst bleibt es beim Vorschlag
    changes = {i: (str(form.get("type_{}".format(i)) or ""), ledger._int(form.get("cat_{}".format(i))))
               for i in ids if "type_{}".format(i) in form and "cat_{}".format(i) in form}
    return classify.decide(conn, user["id"], ids, form.get("decision") == "accept", changes)


@router.post("/einordnung")
async def classify_change(request: Request):
    # die Liste der Vorschläge bringt je Zeile drei Felder mit
    form = await request.form(max_fields=4 * classify.PROPOSALS_SHOWN + 50)
    require_csrf(request, str(form.get("csrf", "")))
    user = require_module(request, KEY, write=True)
    action = form.get("action")
    try:
        with db.get() as conn:
            if action == "run":
                pairs, count = classify.classify_all(conn)
                flash(request, "cls.ran", pairs=pairs, n=count)
            elif action == "rule":
                # Eine allgemeine Regel; die Regeln privater Konten entstehen aus Korrekturen dort
                classify.save_rule(conn, form.get("pattern"), form.get("mode"), form.get("type"),
                                   ledger._int(form.get("category_id")), "manual")
                count = classify.apply_rules(conn)
                flash(request, "cls.rule_saved", n=count)
            elif action == "delete":
                if not classify.rule(conn, ledger._int(form.get("id")) or 0, user["id"]):
                    raise HTTPException(404, "error.404")
                conn.execute("DELETE FROM rules WHERE id=? AND tenant_id=tenant()", (ledger._int(form.get("id")),))
                flash(request, "cls.rule_deleted")
            elif action == "proposals" and form.get("decision") in ("accept", "reject"):
                done, count = _decide(conn, form, user)
                if not done:
                    flash(request, "cls.prop_none", "error")
                elif form.get("decision") == "accept":
                    flash(request, "cls.prop_accepted", rules=done, n=count)
                else:
                    flash(request, "cls.prop_rejected", rules=done)
            elif action == "forget":
                flash(request, "cls.prop_forgotten", rules=classify.forget_rejected(conn, user["id"]))
            elif action == "llm":
                pass
            else:
                raise HTTPException(400, "error.400")
    except ledger.Invalid as exc:
        flash(request, exc.key, "error", **exc.kw)
    if action == "llm":
        started = llm.start_in_background()
        flash(request, "cls.llm_started" if started else "cls.llm_not_started", "ok" if started else "error")
    return back("/haushalt/einordnung")
