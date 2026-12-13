"""Vier Sprachen: Vollständigkeit der Dateien und Wahl der Sprache."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import budget, depots, i18n, ledger, loans, modules, quotes, taxes
from app.main import app

from .conftest import csrf_of, login

APP = Path(__file__).parent.parent / "app"
WORDS = {"de": "Anmelden", "it": "Accedi", "fr": "Se connecter", "en": "Sign in"}


def test_alle_sprachen_haben_dieselben_texte():
    keys = set(i18n.TEXTS["de"])
    for lang in i18n.LANGS:
        assert set(i18n.TEXTS[lang]) == keys, lang
        for key, text in i18n.TEXTS[lang].items():
            german = i18n.TEXTS["de"][key]
            assert type(text) is type(german) and text, (lang, key)
            if isinstance(text, list):
                assert len(text) == len(german), (lang, key)
            else:   # dieselben Platzhalter wie im Deutschen
                assert set(re.findall(r"{(\w+)}", text)) == set(re.findall(r"{(\w+)}", german)), (lang, key)


def test_jeder_verwendete_text_ist_vorhanden():
    used = set()
    for path in list((APP / "templates").glob("*.html")) + list(APP.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        used |= set(re.findall(r"""\bt\(\s*['"]([a-z0-9_.]+)['"]""", source))          # t('schluessel')
        used |= set(re.findall(r"""['"]((?:error|users|account|login|dash|level|module|nav|hh|settings|imp|bak|cls|bud|goal|tax|loan|dep|ov|tenant)\.[a-z0-9_]+)['"]""", source))
    for m in modules.MODULES:      # was geplant ist, zeigen nur Module, die noch nicht gebaut sind
        used |= {"mod.{}.{}".format(m["key"], part) for part in ("name", "desc") + (() if m.get("built") else ("plan",))}
    used |= {"kind." + k for k in ledger.KINDS} | {"type." + k for k in ledger.TYPES}
    used |= {"imp.state_" + s for s in ("new", "duplicate", "possible", "error", "imported", "skipped")}
    used |= {"bak.kind_" + k for k in ("auto", "manual", "restore")}
    used |= {"cls.provider_" + k for k in ("off", "anthropic", "local")} | {"cls.mode_" + k for k in ("exact", "contains")}
    used |= {"cls.source_" + k for k in ("learned", "manual", "llm")} | {"cls.by_" + k for k in ("rule", "llm", "transfer")}
    used |= {"months"} | {"bud.block_" + k for k in budget.BLOCKS} | {"bud.rhythm_" + k for k in budget.RHYTHMS}
    used |= {"bud.method_" + k for k in budget.METHODS if k} | {"bud.virtual_" + k for k in ("provision", "goals", "tax")}
    used |= {"bud.loose_income", "bud.loose_variable", "bud.mark_ok", "bud.mark_over", "bud.mark_short", "bud.mark_missing"} | {"goal.state_" + k for k in ("done", "reached", "ahead", "behind", "overdue")}
    used |= {"tax.level_" + k for k in taxes.LEVELS} | {"tax.kind_" + k for k in taxes.KINDS}
    used |= {"tax.basis_" + k for k in ("final", "own", "projected", "last", "none")}
    used |= {"tax.income_" + k for k in ("own", "budget", "booked", "projected", "none")}
    used |= {"loan.kind_" + k for k in loans.KINDS}
    for kind in depots.KINDS:
        used |= {"dep.kind_" + kind + tail for tail in ("", "_hint", "_plural")}
        used |= {"dep.{}_{}".format(part, kind) for part in ("sum_value", "sum_gain", "invested", "chart_hint", "entries_intro", "entry_help")}
    used |= {"dep.title_kind_" + k for k in quotes.KINDS} | {"dep.range_" + k for k in depots.RANGES}
    used |= {"dep.tx_" + k for k in ("buy", "sell", "dividend", "deposit", "withdraw")} | {"dep.order_" + k for k in depots.ORDER_TYPES}
    used |= {"dep.status_" + k for k in ("open", "filled", "cancelled", "rejected", "expired")}
    used |= {"dep.msg_cash_deposit", "dep.msg_cash_withdraw"} | {"dep.msg_entry_" + k for k in depots.ENTRY_KINDS}
    used |= {"dep.msg_order_{}_{}".format(state, side) for state in ("filled", "open") for side in depots.SIDES}
    used |= {"dash.part_" + k for k in ("accounts", "depots", "loans")}
    used |= {"dep.stmt_state_" + k for k in ("new", "booked", "dropped")}
    used |= {"settings.kind_up", "settings.kind_down"}
    used |= {"loan.section_open", "loan.section_done"} | {"loan.mode_" + m for m in loans.MODES} | {"loan.due_" + m for m in loans.MODES}
    used = {k for k in used if not k.endswith((".html", ".", "_"))}   # Namen von Vorlagen und zusammengesetzte Schlüssel
    assert len(used) > 60
    missing = sorted(k for k in used if k not in i18n.TEXTS["de"])
    assert not missing, missing
    # error.<Statuscode> setzt die Fehlerseite aus dem Code zusammen
    unused = sorted(k for k in i18n.TEXTS["de"] if k not in used and not re.fullmatch(r"error\.\d+", k))
    assert not unused, unused


def test_sprache_des_browsers():
    for lang, word in WORDS.items():
        c = TestClient(app, headers={"accept-language": "{0}-CH,{0};q=0.9,es;q=0.5".format(lang)})
        html = c.get("/login").text
        assert word in html and '<html lang="{}">'.format(lang) in html
    # Unbekannte Sprache: die Vorgabe (Deutsch)
    assert WORDS["de"] in TestClient(app, headers={"accept-language": "es"}).get("/login").text
    assert i18n.from_header("fr;q=0.5, it;q=0.8, en;q=abc") == "it"


def test_sprache_waehlen_vor_der_anmeldung():
    c = TestClient(app, headers={"accept-language": "de"})
    r = c.post("/sprache", data={"csrf": csrf_of(c), "lang": "fr", "next": "/login"})
    assert WORDS["fr"] in r.text
    assert WORDS["fr"] in c.get("/login").text
    c.post("/sprache", data={"csrf": csrf_of(c), "lang": "xx", "next": "/login"})   # Unbekanntes ändert nichts
    assert WORDS["fr"] in c.get("/login").text


def test_sprache_gehoert_zum_konto(admin, make_user):
    c = make_user("giulia", {"haushalt": 1, "import": 2}, lang="it")
    html = c.get("/").text
    assert "Ciao Giulia" in html and "Libro dei conti" in html and "Importazione" in html
    assert "Ancora nulla di importato" in c.get("/import").text
    assert "Ancora nessun conto" in c.get("/haushalt").text
    assert "Questo modulo non è abilitato" in c.get("/steuern").text      # auch Fehlermeldungen
    # Wahl in der Fusszeile gilt fürs Konto – auch auf einem anderen Gerät
    c.post("/sprache", data={"csrf": c.csrf, "lang": "en", "next": "/"})
    other = TestClient(app, headers={"accept-language": "de"})
    assert login(other, "giulia", "benutzer-passwort").status_code == 303
    assert "Hello Giulia" in other.get("/").text
    # «Wie im Browser» im eigenen Konto
    other.post("/konto", data={"csrf": other.csrf, "action": "profile", "display_name": "Giulia", "lang": ""})
    other.cookies.delete("lang")
    assert "Hallo Giulia" in other.get("/").text
