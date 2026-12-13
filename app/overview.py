"""Auswertung auf dem Dashboard: die Buchungen je Eigentümer, Monat für Monat.

Je Eigentümer ein Baum aus Art, Kategorie, Unterkategorie und Gegenpartei mit zwölf Monatsspalten, der Summe und
dem Durchschnitt je Monat. Gerechnet wird in der Leitwährung zum Kurs des Buchungstags und nur mit den Konten, die
der Benutzer sieht – was anderen Mandanten gehört, fehlt ganz, auch in den Namen der Eigentümer.

Vorzeichen: Ausgaben, Kreditraten und Geldanlagen stehen als Kosten mit Plus da (eine Rückerstattung senkt sie),
Einnahmen ebenso mit Plus. Überträge und der Saldo zeigen, was unter dem Strich aufs Konto kam oder abging.

Der Durchschnitt zählt nur abgeschlossene Monate, und erst ab dem Monat der ersten Buchung des Eigentümers: Wer im
Juni anfängt, soll seine Kosten nicht durch zwölf teilen.

Jeder Benutzer kann Konten aus seiner Auswertung ausschliessen (``overview_hidden``), gewählt je Eigentümer in dessen
Kasten. Sie fehlen dann überall hier: in den Zeilen, in der Liste der Konten des Eigentümers, beim ersten Monat – und
bei der Übernahme ins Budget. Der Kasten selbst bleibt, auch wenn alle seine Konten ausgeschlossen sind: Sonst gäbe
es keinen Weg zurück.
"""
from collections import Counter
from datetime import date

from . import budget, classify, fx, ledger, modules, money

ROLLING = "12m"
ORDER = ["salary", "income", "expense", "loan", "investment", "transfer"]
COSTS = ("expense", "loan", "investment")            # stehen mit umgekehrtem Vorzeichen da
BLOCK = {"salary": "income", "income": "income", "expense": "variable", "loan": "fixed", "investment": "saving"}


def _may(user, key, level=modules.READ):
    return user["rights"].get(key, modules.NONE) >= level


def _day(month_no):
    return "{:04d}-{:02d}-01".format(month_no // 12, month_no % 12 + 1)


def years(conn, user_id, today=None):
    """Die Jahre, die zur Wahl stehen: vom Jahr der ersten sichtbaren Buchung bis heute, das neuste zuerst."""
    this = (today or date.today()).year
    first = conn.execute("SELECT MIN(t.booked_on) FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE "
                         + ledger.VISIBLE, (user_id,)).fetchone()[0]
    start = min(int(first[:4]), this) if first else this
    return list(range(this, max(start, this - 30) - 1, -1))


def period(value, today=None):
    """Zwölf Monate: ein Kalenderjahr oder – als Vorgabe – die letzten zwölf abgeschlossenen Monate.

    Gibt {key, months: [Monatsnummer = Jahr*12 + Monat-1], now, rolling} zurück.
    """
    today = today or date.today()
    now = today.year * 12 + today.month - 1
    year = ledger._int(value)
    if year and 1990 <= year <= today.year:
        return {"key": str(year), "months": [year * 12 + m for m in range(12)], "now": now, "rolling": False}
    return {"key": ROLLING, "months": [now - 12 + m for m in range(12)], "now": now, "rolling": True}


# die Konten-Tabelle heisst in der Abfrage «a»; der Platzhalter ist die Nummer des Benutzers
COUNTED = "a.id NOT IN (SELECT h.account_id FROM overview_hidden h WHERE h.user_id=?)"


def accounts(conn, user_id):
    """Die sichtbaren Konten für die Auswahl: [{id, name, holder, closed, hidden}]."""
    hidden = {r[0] for r in conn.execute("SELECT account_id FROM overview_hidden WHERE user_id=?", (user_id,))}
    return [{"id": a["id"], "name": a["name"], "holder": a["holder"], "closed": a["closed"], "hidden": a["id"] in hidden}
            for a in ledger.accounts(conn, user_id)]


def set_shown(conn, user_id, holder_key, shown):
    """Merkt sich, welche Konten eines Eigentümers in der Auswertung zählen: seine sichtbaren ausser denen ohne Haken.

    ``holder_key`` ist der Name ohne Gross- und Kleinschreibung (leer: die Konten ohne Eigentümer). Die Auswahl bei
    anderen Eigentümern bleibt, wie sie ist; Konten, die der Benutzer nicht sieht, bleiben unberührt aussen vor.
    Gibt die Zahl der Konten des Eigentümers zurück, die jetzt ausgeschlossen sind.
    """
    mine = [a["id"] for a in ledger.accounts(conn, user_id) if a["holder"].casefold() == holder_key]
    hidden = [i for i in mine if i not in shown]
    conn.executemany("DELETE FROM overview_hidden WHERE user_id=? AND account_id=?", [(user_id, i) for i in mine])
    conn.executemany("INSERT INTO overview_hidden (user_id, account_id) VALUES (?,?)", [(user_id, i) for i in hidden])
    return len(hidden)


def _node(key, label, kind, depth, parent, **extra):
    return dict({"key": key, "label": label, "kind": kind, "depth": depth, "parent": parent, "months": [0] * 12,
                 "n": 0, "children": {}}, **extra)


def _holders(conn, user_id):
    """{Schlüssel: {holder, accounts, choices, n_hidden, first}} – der Schlüssel ist der Name ohne Gross- und Kleinschreibung.

    ``choices`` sind alle sichtbaren Konten des Eigentümers für die Auswahl, ``accounts`` die Namen derer, die zählen.
    """
    groups, single = {}, True
    for acc in accounts(conn, user_id):
        single = single and not acc["holder"]    # niemand hat Eigentümer erfasst: eine Auswertung über alles
        group = groups.setdefault(acc["holder"].casefold(), {"spellings": Counter(), "accounts": [], "choices": [],
                                                             "first": None})
        # die Schreibweise des Namens richtet sich nach allen Konten – sie soll nicht mit der Auswahl wechseln
        group["spellings"][acc["holder"]] += 1
        group["choices"].append(acc)
        if not acc["hidden"]:
            group["accounts"].append(acc["name"])
    for key, group in groups.items():
        spellings = group.pop("spellings")
        group.update(key=key, holder=min(spellings, key=lambda name: (-spellings[name], name)), single=single,
                     n_hidden=sum(a["hidden"] for a in group["choices"]))
    for holder, first in conn.execute(
            "SELECT a.holder, MIN(t.booked_on) FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE "
            + ledger.VISIBLE + " AND " + COUNTED + " GROUP BY a.id", (user_id, user_id)):
        group = groups[holder.casefold()]
        month = int(first[:4]) * 12 + int(first[5:7]) - 1
        group["first"] = month if group["first"] is None else min(group["first"], month)
    return groups


def _average(months, counted):
    if not counted:
        return None
    total = sum(months[i] for i in counted)
    return (2 * total + len(counted)) // (2 * len(counted))        # kaufmännisch gerundet


def _flatten(node, counted, rows, shown):
    node["total"] = sum(node["months"])
    node["avg"] = _average(node["months"], counted)
    node["shown"] = shown
    children = node.pop("children")
    node["has_children"] = bool(children)
    rows.append(node)
    # eine einzige Zeile auf einer Ebene ist gleich aufgeklappt
    node["open"] = bool(children) and shown and node["depth"] == 0 and node.pop("alone", False)
    for child in _ordered(children):
        _flatten(child, counted, rows, shown and node["open"])


def _ordered(children):
    nodes = list(children.values())
    if nodes and nodes[0]["kind"] == "party":
        return sorted(nodes, key=lambda n: (-abs(sum(n["months"])), n["label"].casefold()))
    return sorted(nodes, key=lambda n: n["order"])


def build(conn, user, t, period_key="", type_="", category_id=None, today=None):
    """Die Auswertung je Eigentümer: (Zeitraum, [{key, holder, single, accounts, n, rows, saldo, counted, …}]).

    ``rows`` ist der Baum als flache Liste in der Reihenfolge der Anzeige; jede Zeile kennt ihre Tiefe und ihre
    Eltern-Zeile. Leer ohne Recht am Haushalt oder ohne sichtbares Konto. Ein Eigentümer, dessen Konten alle
    ausgeschlossen sind, steht mit leeren ``accounts`` und ``rows`` da.
    """
    span = period(period_key, today)
    if not _may(user, "haushalt"):
        return span, []
    groups = _holders(conn, user["id"])
    if not groups:
        return span, []
    cats = {r["id"]: r for r in conn.execute("SELECT id, parent_id, name FROM categories WHERE tenant_id=tenant()")}
    cat_order = {r[0]: i for i, r in enumerate(conn.execute("SELECT id FROM categories WHERE tenant_id=tenant() ORDER BY sort, name"))}
    convert = fx.Converter(conn, ledger.base_currency(conn))
    sql = ("SELECT t.booked_on, t.amount, t.type, t.category_id, t.counterparty, a.currency, a.holder "
           "FROM transactions t JOIN accounts a ON a.id=t.account_id WHERE t.booked_on>=? AND t.booked_on<? AND "
           + ledger.VISIBLE + " AND " + COUNTED)
    args = [_day(span["months"][0]), _day(span["months"][-1] + 1), user["id"], user["id"]]
    if type_ in ledger.TYPES:
        sql += " AND t.type=?"
        args.append(type_)
    if category_id and category_id in cats:
        ids = ledger.category_ids(conn, category_id)
        sql += " AND t.category_id IN ({})".format(",".join("?" * len(ids)))
        args += ids
    for group in groups.values():
        group.update(types={}, saldo=[0] * 12, n=0, incomplete=False)
    first = span["months"][0]
    for tx in conn.execute(sql, args):
        group = groups[tx["holder"].casefold()]
        value = convert(tx["amount"], tx["currency"], tx["booked_on"])
        if value is None:
            group["incomplete"] = True
            continue
        month = int(tx["booked_on"][:4]) * 12 + int(tx["booked_on"][5:7]) - 1 - first
        group["saldo"][month] += value
        group["n"] += 1
        shown = -value if tx["type"] in COSTS else value
        kind = tx["type"]
        cat = cats.get(tx["category_id"])
        top = cats.get(cat["parent_id"]) if cat and cat["parent_id"] else cat
        sub = cat if cat and top is not cat else None
        node = group["types"].setdefault(kind, _node(kind, t("type." + kind), "type", 0, "", type=kind,
                                                     order=ORDER.index(kind)))
        path = [node]
        key = "{}/g{}".format(kind, top["id"] if top else 0)
        path.append(node["children"].setdefault(key, _node(
            key, top["name"] if top else t("ov.no_category"), "group", 1, kind, type=kind,
            category_id=top["id"] if top else None, group=top["name"] if top else "",
            order=cat_order[top["id"]] if top else len(cat_order))))
        parent, key = key, "{}/s{}".format(key, sub["id"] if sub else 0)
        path.append(path[-1]["children"].setdefault(key, _node(
            key, sub["name"] if sub else t("ov.no_sub"), "sub", 2, parent, type=kind,
            category_id=sub["id"] if sub else (top["id"] if top else None), group=top["name"] if top else "",
            direct=sub is None, order=cat_order[sub["id"]] if sub else len(cat_order))))
        party = " ".join(tx["counterparty"].split())
        parent, key = key, "{}/p:{}".format(key, party.casefold())
        path.append(path[-1]["children"].setdefault(key, _node(
            key, party or t("ov.no_party"), "party", 3, parent, type=kind, category_id=path[-1]["category_id"],
            group=path[-1]["group"], party=party)))
        for item in path:
            item["months"][month] += shown
            item["n"] += 1
    result = []
    for group in sorted(groups.values(), key=lambda g: (not g["holder"], g["holder"].casefold())):
        types = group.pop("types")
        start = group.pop("first")
        counted = [i for i, m in enumerate(span["months"]) if m < span["now"] and start is not None and m >= start]
        if not counted:                           # nur der laufende Monat hat Buchungen
            counted = [i for i, m in enumerate(span["months"]) if m == span["now"] and start is not None and m >= start]
        rows = []
        for node in _ordered(types):
            _hoist(node)
            node["alone"] = len(types) == 1
            _flatten(node, counted, rows, True)
        group.update(rows=rows, counted=len(counted), total=sum(group["saldo"]), avg=_average(group["saldo"], counted),
                     several=len(types) > 1)
        result.append(group)
    return span, result


def _hoist(type_node):
    """Hat eine Kategorie nur Buchungen ohne Unterkategorie, stehen die Gegenparteien gleich unter ihr."""
    for top in type_node["children"].values():
        subs = top["children"]
        if len(subs) == 1 and next(iter(subs.values())).get("direct"):
            only = next(iter(subs.values()))
            top["children"] = only["children"]
            for party in top["children"].values():
                party.update(depth=2, parent=top["key"])


def template(conn, user, t, form, today=None):
    """Belegt eine neue Budgetzeile aus einer Zelle der Auswertung vor: (Jahr, Werte fürs Formular).

    ``take_avg`` oder ``take_total`` nennt die Zeile der Auswertung. Der Durchschnitt wird eine monatliche Zeile, die
    Summe eine jährliche. Gibt es die Zeile nicht (mehr) oder ist nichts zu übernehmen, ist es ``ledger.Invalid``.
    """
    today = today or date.today()
    which = "avg" if form.get("take_avg") else "total"
    key = str(form.get("take_" + which) or "")
    _, groups = build(conn, user, t, str(form.get("zeitraum") or ""), str(form.get("art") or ""),
                      ledger._int(form.get("kategorie")), today)
    group = next((g for g in groups if g["key"] == str(form.get("eigentuemer") or "")), None)
    row = next((r for r in (group["rows"] if group else []) if r["key"] == key), None)
    if not row or row["kind"] == "type" or row["type"] not in BLOCK or (row[which] or 0) <= 0:
        raise ledger.Invalid("ov.gone")
    base = ledger.base_currency(conn)
    unit = 10 ** money.exponent(base)
    amount = (2 * row[which] + unit) // (2 * unit) * unit or unit          # auf ganze Einheiten
    block = BLOCK[row["type"]]
    if which == "total" and block == "variable":
        block = "irregular"                    # ein Jahresbetrag ist eine unregelmässige Ausgabe
    name = row["group"] if row.get("direct") else row["label"]
    values = {"block": block, "grp": row["group"], "name": name[:80],
              "rhythm": "M" if which == "avg" else "Y", "fill": money.plain(amount, base), "first": "1",
              "category_id": row["category_id"] or "", "pattern": classify.keyword(row.get("party") or "")}
    return max(budget.years(conn) + [today.year]), values
