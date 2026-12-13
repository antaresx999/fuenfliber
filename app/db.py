"""SQLite-Datenbank: Schritte (Migrationen) und Hilfsfunktionen."""
import contextvars
import logging
import sqlite3
from collections import Counter
from contextlib import contextmanager

from . import config

log = logging.getLogger("fuenfliber.db")

# Schritt 1: Benutzer und ihre Rechte je Modul
V1 = """
CREATE TABLE users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name  TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin','user')),
    lang          TEXT NOT NULL DEFAULT '',
    active        INTEGER NOT NULL DEFAULT 1,
    -- wird bei jedem Passwortwechsel erhöht; ältere Sitzungen gelten dann nicht mehr
    session_epoch INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    last_login    TEXT
);

-- Fehlt die Zeile, hat der Benutzer keinen Zugriff. 1 = lesen, 2 = schreiben.
CREATE TABLE user_rights (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    module  TEXT NOT NULL,
    level   INTEGER NOT NULL CHECK (level IN (1, 2)),
    PRIMARY KEY (user_id, module)
);
"""

# Schritt 2: Konten, Kategorien, Buchungen, Wechselkurse, Einstellungen (Etappe E1).
# Beträge stehen als ganze Zahl in der kleinsten Einheit der Kontowährung (Rappen, Cent).
V2 = """
CREATE TABLE settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT INTO settings (key, value) VALUES ('base_currency', 'CHF');

CREATE TABLE accounts (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('bank','savings','card','cash','other')),
    currency        TEXT NOT NULL,
    institution     TEXT NOT NULL DEFAULT '',
    iban            TEXT NOT NULL DEFAULT '',    -- IBAN oder Kartennummer; ordnet beim Import die Datei zu
    opening_balance INTEGER NOT NULL DEFAULT 0,  -- Saldo vor der ersten Buchung
    opening_date    TEXT,
    note            TEXT NOT NULL DEFAULT '',
    closed          INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Zwei Ebenen: Gruppe (parent_id leer) und Kategorie darunter
CREATE TABLE categories (
    id        INTEGER PRIMARY KEY,
    parent_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,
    name      TEXT NOT NULL COLLATE NOCASE,
    sort      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_categories_parent ON categories(parent_id);

CREATE TABLE transactions (
    id           INTEGER PRIMARY KEY,
    account_id   INTEGER NOT NULL REFERENCES accounts(id),
    booked_on    TEXT NOT NULL,              -- Buchungsdatum JJJJ-MM-TT
    value_on     TEXT,                       -- Valuta
    amount       INTEGER NOT NULL,           -- Eingang positiv, Ausgang negativ
    counterparty TEXT NOT NULL DEFAULT '',
    text         TEXT NOT NULL DEFAULT '',   -- Buchungstext der Bank
    note         TEXT NOT NULL DEFAULT '',   -- eigene Notiz
    type         TEXT NOT NULL CHECK (type IN ('expense','salary','income','transfer','loan','investment')),
    category_id  INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    -- Gegenbuchung eines Übertrags zwischen eigenen Konten
    peer_id      INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    source       TEXT NOT NULL DEFAULT 'manual',
    created_by   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_transactions_account ON transactions(account_id, booked_on);
CREATE INDEX idx_transactions_booked ON transactions(booked_on);
CREATE INDEX idx_transactions_category ON transactions(category_id);
CREATE INDEX idx_transactions_peer ON transactions(peer_id);
CREATE INDEX idx_transactions_created_by ON transactions(created_by);

-- Referenzkurse: so viele Einheiten der Währung kostet ein Euro an diesem Tag
CREATE TABLE fx_rates (
    currency TEXT NOT NULL,
    day      TEXT NOT NULL,
    rate     REAL NOT NULL,
    PRIMARY KEY (currency, day)
) WITHOUT ROWID;
"""


def _v3_default_categories(conn):
    """Schritt 3: Vorgabe-Kategorien in der Sprache der Installation."""
    from . import seed
    seed.default_categories(conn)


# Schritt 4: private Konten. Ein Konto ist gemeinsam (private = 0: alle mit Recht am Modul sehen es)
# oder privat (private = 1: nur die Personen in account_users sehen es – auch Administratoren sonst nicht).
V4 = """
ALTER TABLE accounts ADD COLUMN private INTEGER NOT NULL DEFAULT 0;

CREATE TABLE account_users (
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (account_id, user_id)
) WITHOUT ROWID;
CREATE INDEX idx_account_users_user ON account_users(user_id);
"""

# Schritt 5: Import von Bankdateien (Etappe E2). Ein Import ist ein Auszug aus einer Datei; seine Zeilen warten
# in import_rows, bis er geprüft und eingelesen ist. Eingelesene Buchungen tragen ein Merkmal (fingerprint) und,
# wo die Bank eine nennt, deren Nummer (bank_ref) – daran erkennt ein späterer Import Dubletten.
V5 = """
CREATE TABLE imports (
    id            INTEGER PRIMARY KEY,
    account_id    INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    user_id       INTEGER REFERENCES users(id) ON DELETE SET NULL,
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','done')),
    filename      TEXT NOT NULL,
    format        TEXT NOT NULL,
    sha256        TEXT NOT NULL,
    size          INTEGER NOT NULL,
    stored_path   TEXT NOT NULL DEFAULT '',   -- Ablage des Dokuments, bezogen auf den Ordner «dokumente»
    iban          TEXT NOT NULL DEFAULT '',   -- Kontonummer aus der Datei
    currency      TEXT NOT NULL DEFAULT '',
    date_from     TEXT,
    date_to       TEXT,
    opening       TEXT,                       -- Salden aus der Datei als Dezimalzahl in Textform
    opening_date  TEXT,
    closing       TEXT,
    closing_date  TEXT,
    notes         TEXT NOT NULL DEFAULT '',   -- Hinweise des Lesers (Schlüssel der Sprachdateien, durch Komma getrennt)
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at   TEXT
);
CREATE INDEX idx_imports_account ON imports(account_id);
CREATE INDEX idx_imports_user ON imports(user_id);

CREATE TABLE import_rows (
    id             INTEGER PRIMARY KEY,
    import_id      INTEGER NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    pos            INTEGER NOT NULL,
    booked_on      TEXT NOT NULL,
    value_on       TEXT,
    amount         TEXT NOT NULL,             -- Dezimalzahl in Textform, wie in der Datei
    minor          INTEGER,                   -- Betrag in der kleinsten Einheit der Kontowährung
    counterparty   TEXT NOT NULL DEFAULT '',
    text           TEXT NOT NULL DEFAULT '',
    bank_ref       TEXT NOT NULL DEFAULT '',
    fingerprint    TEXT NOT NULL DEFAULT '',
    -- new: wird eingelesen; duplicate: schon vorhanden; possible: ähnelt einer vorhandenen Buchung (match_id);
    -- error: Betrag passt nicht zur Währung; imported: eingelesen (transaction_id); skipped: bewusst ausgelassen
    status         TEXT NOT NULL DEFAULT 'new'
                   CHECK (status IN ('new','duplicate','possible','error','imported','skipped')),
    match_id       INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL
);
CREATE INDEX idx_import_rows_import ON import_rows(import_id, pos);
CREATE INDEX idx_import_rows_match ON import_rows(match_id);
CREATE INDEX idx_import_rows_transaction ON import_rows(transaction_id);

ALTER TABLE transactions ADD COLUMN import_id INTEGER REFERENCES imports(id) ON DELETE SET NULL;
ALTER TABLE transactions ADD COLUMN fingerprint TEXT;
ALTER TABLE transactions ADD COLUMN bank_ref TEXT;
CREATE INDEX idx_transactions_import ON transactions(import_id);
CREATE INDEX idx_transactions_fingerprint ON transactions(account_id, fingerprint);
CREATE INDEX idx_transactions_bank_ref ON transactions(account_id, bank_ref);
CREATE INDEX idx_transactions_amount ON transactions(account_id, amount, booked_on);
"""

# Schritt 6: Verlauf der Sicherungen und Wiederherstellungen (Etappe E3)
V6 = """
CREATE TABLE backup_runs (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('auto','manual','restore')),
    started_at  TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT,
    ok          INTEGER,                    -- leer, solange der Lauf nicht fertig ist
    archive     TEXT NOT NULL DEFAULT '',
    size        INTEGER,                    -- Grösse des Archivs vor dem Verdichten, in Bytes
    message     TEXT NOT NULL DEFAULT '',
    user_id     INTEGER REFERENCES users(id) ON DELETE SET NULL
);
CREATE INDEX idx_backup_runs_user ON backup_runs(user_id);
"""

# Schritt 7: automatische Einordnung (Etappe E4). Regeln ordnen Buchungen nach ihrer Gegenpartei ein; sie entstehen
# aus Korrekturen der Benutzer (learned), von Hand (manual) oder aus Antworten des Sprachmodells (llm).
# Eine Regel mit account_id gilt nur für dieses (private) Konto und ist nur für dessen Personen sichtbar.
# classified_by hält fest, wer eine Buchung eingeordnet hat: '' niemand, user, rule, llm, transfer (erkannter Übertrag).
V7 = """
CREATE TABLE rules (
    id          INTEGER PRIMARY KEY,
    account_id  INTEGER REFERENCES accounts(id) ON DELETE CASCADE,
    pattern     TEXT NOT NULL,
    mode        TEXT NOT NULL DEFAULT 'exact' CHECK (mode IN ('exact','contains')),
    type        TEXT NOT NULL DEFAULT '',
    category_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,
    source      TEXT NOT NULL CHECK (source IN ('learned','manual','llm')),
    hits        INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_rules_pattern ON rules(pattern);
CREATE INDEX idx_rules_account ON rules(account_id);
CREATE INDEX idx_rules_category ON rules(category_id);

ALTER TABLE transactions ADD COLUMN classified_by TEXT NOT NULL DEFAULT '';
UPDATE transactions SET classified_by='user' WHERE source='manual';
CREATE INDEX idx_transactions_classified ON transactions(classified_by);
-- für die Suche nach der Gegenbuchung eines Übertrags auf einem anderen Konto
CREATE INDEX idx_transactions_amount_day ON transactions(amount, booked_on);
"""

# Schritt 8: Budget (E6), Sparziele (E7) und Steuern (E8). Beträge in der kleinsten Einheit der Leitwährung.
V8 = """
-- Budget: je Jahr Zeilen in sechs Blöcken, mit einem geplanten Betrag je Monat
CREATE TABLE budget_years (
    year             INTEGER PRIMARY KEY,
    provision_start  INTEGER NOT NULL DEFAULT 0,        -- Stand des Rückstellungstopfs am Jahresanfang
    provision_mode   TEXT NOT NULL DEFAULT 'twelfth' CHECK (provision_mode IN ('twelfth','safe','manual')),
    provision_amount INTEGER NOT NULL DEFAULT 0         -- monatlicher Betrag bei 'manual'
);
CREATE TABLE budget_lines (
    id          INTEGER PRIMARY KEY,
    year        INTEGER NOT NULL REFERENCES budget_years(year) ON DELETE CASCADE,
    block       TEXT NOT NULL CHECK (block IN ('income','tax','fixed','irregular','variable','saving')),
    grp         TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL,
    rhythm      TEXT NOT NULL DEFAULT 'M' CHECK (rhythm IN ('M','Q','H','Y','X')),
    method      TEXT NOT NULL DEFAULT '',
    -- Ist: Buchungen dieser Kategorie und/oder mit diesem Stichwort in Gegenpartei oder Text
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    pattern     TEXT NOT NULL DEFAULT '',
    sort        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_budget_lines_year ON budget_lines(year, block, sort);
CREATE INDEX idx_budget_lines_category ON budget_lines(category_id);
CREATE TABLE budget_amounts (
    line_id INTEGER NOT NULL REFERENCES budget_lines(id) ON DELETE CASCADE,
    month   INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    amount  INTEGER NOT NULL,
    PRIMARY KEY (line_id, month)
) WITHOUT ROWID;

-- Sparziele: Betrag bis zu einem Tag; der Stand folgt den Buchungen auf dem Sparkonto
CREATE TABLE goals (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    topic       TEXT NOT NULL DEFAULT '',
    amount      INTEGER NOT NULL,
    start_on    TEXT NOT NULL,
    due_on      TEXT NOT NULL,
    saved_start INTEGER NOT NULL DEFAULT 0,             -- beim Start schon gespart
    account_id  INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    pattern     TEXT NOT NULL DEFAULT '',               -- nur Buchungen mit diesem Stichwort zählen
    done        INTEGER NOT NULL DEFAULT 0,
    note        TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_goals_account ON goals(account_id);

-- Steuern: je Steuerjahr die erwartete und die definitive Steuer, dazu die Zahlungen ans Steueramt
CREATE TABLE tax_years (
    year           INTEGER PRIMARY KEY,
    own_federal    INTEGER,                             -- eigene Schätzung (leer = hochrechnen)
    own_cantonal   INTEGER,
    final_federal  INTEGER,                             -- definitive Veranlagung (leer = noch offen)
    final_cantonal INTEGER,
    income         INTEGER,                             -- Einkommen des Jahres (leer = aus Budget oder Buchungen)
    due_federal    TEXT,
    due_cantonal   TEXT,
    note           TEXT NOT NULL DEFAULT ''
);
CREATE TABLE tax_payments (
    id             INTEGER PRIMARY KEY,
    paid_on        TEXT NOT NULL,
    year           INTEGER NOT NULL REFERENCES tax_years(year) ON DELETE CASCADE,
    level          TEXT NOT NULL CHECK (level IN ('federal','cantonal')),
    kind           TEXT NOT NULL DEFAULT 'provisional' CHECK (kind IN ('provisional','final','other')),
    detail         TEXT NOT NULL DEFAULT '',
    amount         INTEGER NOT NULL,                    -- Zahlung positiv, Rückerstattung negativ
    transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL
);
CREATE INDEX idx_tax_payments_year ON tax_payments(year);
CREATE UNIQUE INDEX idx_tax_payments_transaction ON tax_payments(transaction_id) WHERE transaction_id IS NOT NULL;
"""


def _v9_tax_category(conn):
    """Schritt 9: die Kategorie, deren Buchungen als Zahlungen ans Steueramt gelten (die Vorgabe-Kategorie «Steuern»)."""
    from . import seed
    names = {groups[10][1][0] for groups in seed.CATEGORIES.values()}      # «Steuern» in jeder Sprache
    row = conn.execute("SELECT id FROM categories WHERE parent_id IS NOT NULL AND name IN ({}) ORDER BY id LIMIT 1".format(
        ",".join("?" * len(names))), sorted(names)).fetchone()
    conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('tax_category', ?)", (str(row[0]) if row else "",))


# Schritt 10: Kredite (Rest von E7). Beträge in der kleinsten Einheit der Leitwährung.
V10 = """
CREATE TABLE loans (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'loan' CHECK (kind IN ('loan','mortgage','leasing','private','other')),
    lender      TEXT NOT NULL DEFAULT '',
    amount      INTEGER NOT NULL,                       -- Kredithöhe
    start_on    TEXT NOT NULL,
    end_on      TEXT,
    rate        REAL NOT NULL DEFAULT 0,                -- Zinssatz im Jahr, in Prozent
    instalment  INTEGER NOT NULL DEFAULT 0,             -- vereinbarte Rate im Monat
    paid_start  INTEGER NOT NULL DEFAULT 0,             -- beim Erfassen schon getilgt
    account_id  INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    pattern     TEXT NOT NULL DEFAULT '',               -- Stichwort der Zahlungen in Gegenpartei oder Text
    note        TEXT NOT NULL DEFAULT '',
    done        INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_loans_account ON loans(account_id);
"""

# Schritt 11: Depots (E9), übernommen aus dem Programm «Musterdepot».
# Geld steht in der kleinsten Einheit der Depotwährung; Stückzahlen und Kurse sind Kommazahlen.
V11 = """
-- kind: real = Abbild eines echten Depots (ohne Bargeld), paper = Musterdepot mit Spielgeld und Aufträgen
CREATE TABLE portfolios (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'real' CHECK (kind IN ('real','paper')),
    currency    TEXT NOT NULL,
    institution TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    private     INTEGER NOT NULL DEFAULT 0,
    cash        INTEGER NOT NULL DEFAULT 0,             -- nur Musterdepot; folgt aus den Einträgen
    fee_fixed   INTEGER NOT NULL DEFAULT 0,             -- Gebühr je Auftrag
    fee_pct     REAL NOT NULL DEFAULT 0,                -- dazu Prozent vom Kurswert
    fee_min     INTEGER NOT NULL DEFAULT 0,             -- mindestens
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Wer ein privates Depot sieht (wie account_users bei den Konten)
CREATE TABLE portfolio_users (
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    PRIMARY KEY (portfolio_id, user_id)
);

-- Titel. provider: yahoo, coingecko oder manual (Kurs von Hand)
CREATE TABLE instruments (
    id          INTEGER PRIMARY KEY,
    provider    TEXT NOT NULL CHECK (provider IN ('yahoo','coingecko','manual')),
    symbol      TEXT NOT NULL,                          -- Kennung bei der Kursquelle
    ticker      TEXT NOT NULL DEFAULT '',               -- Kürzel für die Anzeige
    name        TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL DEFAULT 'stock' CHECK (kind IN ('stock','etf','fund','crypto','other')),
    currency    TEXT NOT NULL DEFAULT 'USD',
    exchange    TEXT NOT NULL DEFAULT '',
    price       REAL,
    prev_close  REAL,
    price_time  TEXT,                                   -- Zeitpunkt des Kurses (UTC)
    updated_at  TEXT,                                   -- letzte geglückte Abfrage (UTC)
    last_error  TEXT NOT NULL DEFAULT '',               -- Schlüssel der Sprachdateien
    history_at  TEXT,                                   -- wann der Kursverlauf zuletzt geholt wurde
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (provider, symbol)
);

CREATE TABLE price_history (
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
    day           TEXT NOT NULL,
    close         REAL NOT NULL,
    PRIMARY KEY (instrument_id, day)
);

-- Bestand je Depot und Titel; folgt aus den Einträgen (trades) und wird nach jeder Änderung neu gerechnet
CREATE TABLE holdings (
    portfolio_id  INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    quantity      REAL NOT NULL,
    cost          INTEGER NOT NULL,                     -- Einstand samt Gebühren
    PRIMARY KEY (portfolio_id, instrument_id)
);

-- Aufträge im Musterdepot: market wird sofort ausgeführt, limit und stop warten auf den Kurs
CREATE TABLE orders (
    id            INTEGER PRIMARY KEY,
    portfolio_id  INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id),
    side          TEXT NOT NULL CHECK (side IN ('buy','sell')),
    order_type    TEXT NOT NULL CHECK (order_type IN ('market','limit','stop')),
    quantity      REAL NOT NULL,
    limit_price   REAL,
    stop_price    REAL,
    valid_until   TEXT,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','filled','cancelled','rejected','expired')),
    message       TEXT NOT NULL DEFAULT '',             -- Schlüssel der Sprachdateien
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    closed_at     TEXT
);
CREATE INDEX idx_orders_status ON orders(status);

-- Einträge eines Depots. amount = Wirkung aufs Geld, mit Vorzeichen (Kauf negativ, Verkauf und Dividende positiv)
CREATE TABLE trades (
    id            INTEGER PRIMARY KEY,
    portfolio_id  INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    instrument_id INTEGER REFERENCES instruments(id),
    order_id      INTEGER REFERENCES orders(id) ON DELETE SET NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('deposit','withdraw','buy','sell','dividend')),
    traded_on     TEXT NOT NULL,
    quantity      REAL,
    price         REAL,                                 -- Kurs in der Währung des Titels
    fx            REAL,                                 -- 1 Einheit Titelwährung = so viel Depotwährung
    fee           INTEGER NOT NULL DEFAULT 0,
    tax           INTEGER NOT NULL DEFAULT 0,
    amount        INTEGER NOT NULL,
    realized      INTEGER,                              -- Gewinn oder Verlust eines Verkaufs
    note          TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX idx_trades_portfolio ON trades(portfolio_id, traded_on);

CREATE TABLE watchlist (
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, instrument_id)
);
"""

# Schritt 12: zweiter Faktor bei der Anmeldung (E10)
V12 = """
ALTER TABLE users ADD COLUMN totp_secret TEXT NOT NULL DEFAULT '';
ALTER TABLE users ADD COLUMN totp_on INTEGER NOT NULL DEFAULT 0;
-- der letzte Zeitschritt, dessen Code gegolten hat: Derselbe Code gilt kein zweites Mal
ALTER TABLE users ADD COLUMN totp_step INTEGER NOT NULL DEFAULT 0;

-- Wiederherstellungscodes: je einmal gültig, gespeichert ist nur die Prüfsumme
CREATE TABLE recovery_codes (
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    used_at   TEXT,
    PRIMARY KEY (user_id, code_hash)
);
"""

# Schritt 13: Depotauszüge der Bank (SWIFT MT571) einlesen und mit dem Depot abgleichen
V13 = """
-- die ISIN verbindet die Titel im Auszug mit den Titeln im Depot
ALTER TABLE instruments ADD COLUMN isin TEXT NOT NULL DEFAULT '';
CREATE INDEX idx_instruments_isin ON instruments(isin);
-- Depotnummer bei der Bank: Daran findet ein Auszug aus dem Eingangsordner sein Depot
ALTER TABLE portfolios ADD COLUMN account_no TEXT NOT NULL DEFAULT '';

-- Ein eingelesener Auszug wartet (state = new), bis seine Vorschläge gebucht oder verworfen sind
CREATE TABLE depot_statements (
    id           INTEGER PRIMARY KEY,
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    day          TEXT NOT NULL,                          -- Stichtag
    account      TEXT NOT NULL DEFAULT '',               -- Depotnummer laut Datei
    filename     TEXT NOT NULL DEFAULT '',
    sha256       TEXT NOT NULL DEFAULT '',
    positions    TEXT NOT NULL,                          -- die Positionen der Datei, als JSON
    notes        TEXT NOT NULL DEFAULT '',
    state        TEXT NOT NULL DEFAULT 'new' CHECK (state IN ('new','booked','dropped')),
    user_id      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    closed_at    TEXT
);
CREATE INDEX idx_depot_statements_portfolio ON depot_statements(portfolio_id, state);
"""

# Schritt 14: Eigentümer der Konten, Kontoart ohne feste Liste (neu: Vorsorgekonto 3a)
def _v14_account_holder(conn):
    """Baut die Tabelle der Konten neu: Die Kontoart verliert ihre feste Liste (CHECK), dazu kommt der Eigentümer.

    SQLite kann eine Prüfregel nicht ändern, nur die Tabelle neu anlegen und die Zeilen hinüberkopieren. Die
    Nummern der Konten bleiben, damit Buchungen, Importe, Regeln, Budgetzeilen, Sparziele und Kredite weiter
    passen; dafür läuft der Schritt ohne Prüfung der Fremdschlüssel (siehe ``init``), die am Ende nachgeholt wird.
    Welche Arten es gibt, prüft das Programm (``ledger.KINDS``) – eine neue Art braucht so keinen Umbau mehr.
    """
    columns = "id, name, kind, currency, institution, iban, opening_balance, opening_date, note, closed, created_at, private"
    conn.execute("""
        CREATE TABLE accounts_new (
            id              INTEGER PRIMARY KEY,
            name            TEXT NOT NULL,
            kind            TEXT NOT NULL,
            currency        TEXT NOT NULL,
            institution     TEXT NOT NULL DEFAULT '',
            iban            TEXT NOT NULL DEFAULT '',
            opening_balance INTEGER NOT NULL DEFAULT 0,
            opening_date    TEXT,
            note            TEXT NOT NULL DEFAULT '',
            closed          INTEGER NOT NULL DEFAULT 0,
            created_at      TEXT NOT NULL DEFAULT (datetime('now')),
            private         INTEGER NOT NULL DEFAULT 0,
            holder          TEXT NOT NULL DEFAULT ''     -- Eigentümer, frei wählbar: «Anna», «Anna und Ben»
        )""")
    before = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
    conn.execute("INSERT INTO accounts_new ({0}) SELECT {0} FROM accounts".format(columns))
    conn.execute("DROP TABLE accounts")
    conn.execute("ALTER TABLE accounts_new RENAME TO accounts")
    if conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] != before:
        raise RuntimeError("Schritt 14: Die Zahl der Konten stimmt nach dem Umbau nicht.")
    # Kontoinhaber laut Bankdatei (camt): Beim Einlesen füllt er den Eigentümer eines Kontos, das noch keinen hat
    conn.execute("ALTER TABLE imports ADD COLUMN holder TEXT NOT NULL DEFAULT ''")


_v14_account_holder.rebuilds = True


# Schritt 15: Kontoarten als Daten – in den Einstellungen umbenennen, ergänzen, löschen, ordnen
V15 = """
CREATE TABLE account_kinds (
    key  TEXT PRIMARY KEY,                 -- steht beim Konto (accounts.kind); eigene Arten: «k» und Zufallszeichen
    name TEXT NOT NULL DEFAULT '',         -- leer: mitgelieferte Art, ihr Name kommt aus den Sprachdateien
    sort INTEGER NOT NULL DEFAULT 0
);
INSERT INTO account_kinds (key, sort) VALUES ('bank', 1), ('savings', 2), ('pillar3a', 3), ('card', 4), ('cash', 5), ('other', 6);
"""

# Schritt 16: Vorschläge des Sprachmodells warten auf eine Bestätigung, bevor sie als Regel gelten
V16 = """
-- active: gilt; proposed: Vorschlag des Sprachmodells, noch nicht bestätigt; rejected: verworfen (gilt nicht, und
-- nach dieser Gegenpartei wird das Modell nicht noch einmal gefragt)
ALTER TABLE rules ADD COLUMN state TEXT NOT NULL DEFAULT 'active';
CREATE INDEX idx_rules_state ON rules(state);
"""

# Schritt 17: Konten, die ein Benutzer aus der Auswertung «Buchungen nach Eigentümer» auf seiner Übersicht ausschliesst.
# Die Auswahl gehört dem Benutzer allein; mit dem Konto oder dem Benutzer verschwindet sie.
V17 = """
CREATE TABLE overview_hidden (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, account_id)
) WITHOUT ROWID;
CREATE INDEX idx_overview_hidden_account ON overview_hidden(account_id);
"""

# Schritt 18: Unterkonten. Ein Konto kann zu einem Hauptkonto gehören (eine Ebene) – etwa je Währung oder fürs
# Sparen bei einer Bank, die alles unter einer IBAN führt. Ein Auszug kann einen Teil des Kontos meinen (part:
# 'savings' fürs Sparguthaben), und eine Zeile kann ihre Art schon mitbringen (kind: transfer, investment).
V18 = """
ALTER TABLE accounts ADD COLUMN parent_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL;
CREATE INDEX idx_accounts_parent ON accounts(parent_id);
ALTER TABLE imports ADD COLUMN part TEXT NOT NULL DEFAULT '';
ALTER TABLE import_rows ADD COLUMN kind TEXT NOT NULL DEFAULT '';
"""

# Schritt 19: Verrechnungskonto eines Depots. Buchungen der Art «Geldanlage» auf diesem Konto warten beim Depot, bis
# sie als Eintrag übernommen (trade_id) oder abgehakt (skipped) sind. asset_links merkt sich, welcher Titel zur
# Kennung gehört, unter der eine Bank ihn führt («XBT», «MUSTER SW Equity»).
V19 = """
ALTER TABLE portfolios ADD COLUMN account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL;
CREATE INDEX idx_portfolios_account ON portfolios(account_id);
CREATE TABLE cash_trades (
    transaction_id INTEGER PRIMARY KEY REFERENCES transactions(id) ON DELETE CASCADE,
    trade_id       INTEGER REFERENCES trades(id) ON DELETE SET NULL,
    skipped        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_cash_trades_trade ON cash_trades(trade_id);
CREATE TABLE asset_links (
    asset         TEXT PRIMARY KEY,
    instrument_id INTEGER NOT NULL REFERENCES instruments(id) ON DELETE CASCADE
) WITHOUT ROWID;
CREATE INDEX idx_asset_links_instrument ON asset_links(instrument_id);
"""

# Schritt 20: Reihenfolge der Kredite auf ihrer Seite – frei wählbar, für alle dieselbe. Zum Start bleibt, wie es
# bisher stand: nach Beginn.
V20 = """
ALTER TABLE loans ADD COLUMN sort INTEGER NOT NULL DEFAULT 0;
UPDATE loans SET sort = (SELECT COUNT(*) FROM loans o WHERE o.start_on < loans.start_on OR (o.start_on = loans.start_on AND o.id < loans.id));
"""

# Schritt 21: Kredite mit getrennter Rückzahlung (indirekte Amortisation einer Hypothek). mode 'separate': Die
# Zahlungen sind nur Zins, die Schuld bleibt stehen; zurückbezahlt wird später aus dem, was auf den Konten in
# loan_savings angespart ist. rhythm/first_month: wie oft und ab welchem Monat Rate oder Zins fällig sind;
# saving…: der geplante Sparbetrag fürs Budget.
V21 = """
ALTER TABLE loans ADD COLUMN mode TEXT NOT NULL DEFAULT 'combined';
ALTER TABLE loans ADD COLUMN rhythm TEXT NOT NULL DEFAULT 'M';
ALTER TABLE loans ADD COLUMN first_month INTEGER NOT NULL DEFAULT 1;
ALTER TABLE loans ADD COLUMN saving INTEGER NOT NULL DEFAULT 0;
ALTER TABLE loans ADD COLUMN saving_rhythm TEXT NOT NULL DEFAULT 'M';
ALTER TABLE loans ADD COLUMN saving_first INTEGER NOT NULL DEFAULT 1;
CREATE TABLE loan_savings (
    loan_id    INTEGER NOT NULL REFERENCES loans(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    PRIMARY KEY (loan_id, account_id)
) WITHOUT ROWID;
CREATE INDEX idx_loan_savings_account ON loan_savings(account_id);
"""

# Schritt 22: Teilhypotheken. Eine Hypothek kann aus mehreren Teilen bestehen, jeder mit eigenem Betrag, Zinssatz
# und eigener Laufzeit (Beginn und Ende). Kredithöhe und Zins der Hypothek ergeben sich dann aus den Teilen, die
# gerade laufen; Zahlungen und Restschuld bleiben bei der Hypothek als Ganzes.
V22 = """
CREATE TABLE loan_parts (
    id      INTEGER PRIMARY KEY,
    loan_id INTEGER NOT NULL REFERENCES loans(id) ON DELETE CASCADE,
    name    TEXT NOT NULL DEFAULT '',
    amount  INTEGER NOT NULL,
    rate    REAL NOT NULL DEFAULT 0,                 -- Zinssatz im Jahr, in Prozent
    start_on TEXT,                                   -- Laufzeit von (leer: seit Beginn der Hypothek)
    end_on  TEXT,                                    -- Laufzeit bis (leer: ohne Ende)
    sort    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_loan_parts_loan ON loan_parts(loan_id, sort);
"""

# Anmerkungen im Budget: zu einer Zeile der Seite (Monat 0), zu einem ihrer Monatsfelder (1 bis 12) oder als Notiz
# unter einer Tabelle. Die Zeile ist ein Schlüssel der Seite: l<id> für eine Budgetzeile, b-<Block>, saldo-plan,
# pot-in …; page-budget und page-pot für die Notizfelder.
V23 = """
CREATE TABLE budget_notes (
    year       INTEGER NOT NULL REFERENCES budget_years(year) ON DELETE CASCADE,
    row        TEXT NOT NULL,
    month      INTEGER NOT NULL CHECK (month BETWEEN 0 AND 12),
    text       TEXT NOT NULL,
    user_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
    author     TEXT NOT NULL DEFAULT '',             -- Name beim Schreiben; bleibt, auch wenn es den Benutzer nicht mehr gibt
    changed_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (year, row, month)
) WITHOUT ROWID;
"""

# Controlling ist ein Modul mit eigenem Recht: Wer das Haushaltsbuch sah, sieht es weiter. Und ein Sparziel sagt, ob
# seine Rate im Budget steht.
V24 = """
INSERT OR IGNORE INTO user_rights (user_id, module, level)
    SELECT user_id, 'controlling', level FROM user_rights WHERE module='haushalt';
ALTER TABLE goals ADD COLUMN in_budget INTEGER NOT NULL DEFAULT 1;
"""

# Schritt 25: Mandanten. Ein Mandant ist ein abgeschlossenes Haushaltsbuch – eine Familie, eine Person, ein Verein –
# mit eigenen Konten, Kategorien, Regeln, Budgets, Sparzielen, Krediten, Depots, Steuern, Importen und Einstellungen.
# Was es bisher gab, gehört dem ersten Mandanten. Benutzer werden Mandanten zugeteilt (tenant_users) und haben ihre
# Rechte je Mandant (user_rights). Die Tabellen, die einem Mandanten gehören, tragen seine Nummer (tenant_id); was an
# ihnen hängt (Buchungen am Konto, Einträge am Depot …), gehört über sie dazu. Titel, Kurse, Wechselkurse,
# Kontoarten und die Beobachtungslisten der Benutzer bleiben für alle gemeinsam.
TENANT_TABLES = ("accounts", "categories", "rules", "goals", "loans", "portfolios", "imports")
TENANT_SETTINGS = ("base_currency", "tax_category", "budget_blocks")


def _v25_tenants(conn):
    from . import seed
    run = conn.execute
    run("""
        CREATE TABLE tenants (
            id         INTEGER PRIMARY KEY,
            name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        )""")
    run("INSERT INTO tenants (id, name) VALUES (1, ?)", (seed.tenant_name(),))
    # Wer zu einem Mandanten gehört. Administratoren des Systems stehen nicht hier: Sie verwalten alle Mandanten.
    # role: member, oder admin = verwaltet diesen Mandanten
    run("""
        CREATE TABLE tenant_users (
            tenant_id INTEGER NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            role      TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('member','admin')),
            PRIMARY KEY (tenant_id, user_id)
        ) WITHOUT ROWID""")
    run("CREATE INDEX idx_tenant_users_user ON tenant_users(user_id)")
    # wo der Benutzer zuletzt gearbeitet hat: Dort beginnt er nach der Anmeldung
    run("ALTER TABLE users ADD COLUMN tenant_id INTEGER REFERENCES tenants(id) ON DELETE SET NULL")
    run("INSERT INTO tenant_users (tenant_id, user_id) SELECT 1, id FROM users WHERE role<>'admin'")

    counts = {}

    def rebuild(table, create, columns, select=None):
        """Legt ``table`` neu an (``create`` beschreibt ``<table>_new``) und kopiert die Zeilen hinüber."""
        counts[table] = run("SELECT COUNT(*) FROM {}".format(table)).fetchone()[0]
        run(create)
        run("INSERT INTO {}_new (tenant_id, {}) SELECT 1, {} FROM {}".format(table, columns, select or columns, table))

    def swap(table):
        run("DROP TABLE {}".format(table))
        run("ALTER TABLE {0}_new RENAME TO {0}".format(table))
        if run("SELECT COUNT(*) FROM {}".format(table)).fetchone()[0] != counts[table]:
            raise RuntimeError("Schritt 25: Die Zahl der Zeilen in {} stimmt nach dem Umbau nicht.".format(table))

    # Rechte je Mandant
    rebuild("user_rights", """
        CREATE TABLE user_rights_new (
            tenant_id INTEGER NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            module    TEXT NOT NULL,
            level     INTEGER NOT NULL CHECK (level IN (1, 2)),
            PRIMARY KEY (tenant_id, user_id, module)
        ) WITHOUT ROWID""", "user_id, module, level")
    swap("user_rights")
    run("CREATE INDEX idx_user_rights_user ON user_rights(user_id)")

    # Einstellungen je Mandant: Leitwährung, Steuer-Kategorie, Reihenfolge der Blöcke im Budget
    run("""
        CREATE TABLE tenant_settings (
            tenant_id INTEGER NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
            key       TEXT NOT NULL,
            value     TEXT NOT NULL,
            PRIMARY KEY (tenant_id, key)
        ) WITHOUT ROWID""")
    marks = ",".join("?" * len(TENANT_SETTINGS))
    run("INSERT INTO tenant_settings (tenant_id, key, value) SELECT 1, key, value FROM settings WHERE key IN ({})".format(marks),
        TENANT_SETTINGS)
    run("DELETE FROM settings WHERE key IN ({})".format(marks), TENANT_SETTINGS)

    # Die Vorgabe 0 ist Absicht: Einen Mandanten 0 gibt es nicht. Wer beim Anlegen den Mandanten vergisst, scheitert
    # darum am Fremdschlüssel, statt dass die Zeile still bei irgendeinem Mandanten landet.
    for table in TENANT_TABLES:
        run("ALTER TABLE {} ADD COLUMN tenant_id INTEGER NOT NULL DEFAULT 0 REFERENCES tenants(id)".format(table))
        run("UPDATE {} SET tenant_id=1".format(table))
        run("CREATE INDEX idx_{0}_tenant ON {0}(tenant_id)".format(table))

    # Budget und Steuern: Das Jahr war der Schlüssel – jetzt sind es Mandant und Jahr.
    rebuild("budget_years", """
        CREATE TABLE budget_years_new (
            tenant_id        INTEGER NOT NULL REFERENCES tenants(id),
            year             INTEGER NOT NULL,
            provision_start  INTEGER NOT NULL DEFAULT 0,
            provision_mode   TEXT NOT NULL DEFAULT 'twelfth' CHECK (provision_mode IN ('twelfth','safe','manual')),
            provision_amount INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (tenant_id, year)
        ) WITHOUT ROWID""", "year, provision_start, provision_mode, provision_amount")
    rebuild("budget_lines", """
        CREATE TABLE budget_lines_new (
            id          INTEGER PRIMARY KEY,
            tenant_id   INTEGER NOT NULL,
            year        INTEGER NOT NULL,
            block       TEXT NOT NULL CHECK (block IN ('income','tax','fixed','irregular','variable','saving')),
            grp         TEXT NOT NULL DEFAULT '',
            name        TEXT NOT NULL,
            rhythm      TEXT NOT NULL DEFAULT 'M' CHECK (rhythm IN ('M','Q','H','Y','X')),
            method      TEXT NOT NULL DEFAULT '',
            category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
            pattern     TEXT NOT NULL DEFAULT '',
            sort        INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY (tenant_id, year) REFERENCES budget_years(tenant_id, year) ON DELETE CASCADE
        )""", "id, year, block, grp, name, rhythm, method, category_id, pattern, sort")
    rebuild("budget_notes", """
        CREATE TABLE budget_notes_new (
            tenant_id  INTEGER NOT NULL,
            year       INTEGER NOT NULL,
            row        TEXT NOT NULL,
            month      INTEGER NOT NULL CHECK (month BETWEEN 0 AND 12),
            text       TEXT NOT NULL,
            user_id    INTEGER REFERENCES users(id) ON DELETE SET NULL,
            author     TEXT NOT NULL DEFAULT '',
            changed_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (tenant_id, year, row, month),
            FOREIGN KEY (tenant_id, year) REFERENCES budget_years(tenant_id, year) ON DELETE CASCADE
        ) WITHOUT ROWID""", "year, row, month, text, user_id, author, changed_at")
    rebuild("tax_years", """
        CREATE TABLE tax_years_new (
            tenant_id      INTEGER NOT NULL REFERENCES tenants(id),
            year           INTEGER NOT NULL,
            own_federal    INTEGER,
            own_cantonal   INTEGER,
            final_federal  INTEGER,
            final_cantonal INTEGER,
            income         INTEGER,
            due_federal    TEXT,
            due_cantonal   TEXT,
            note           TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (tenant_id, year)
        ) WITHOUT ROWID""", "year, own_federal, own_cantonal, final_federal, final_cantonal, income, due_federal, due_cantonal, note")
    rebuild("tax_payments", """
        CREATE TABLE tax_payments_new (
            id             INTEGER PRIMARY KEY,
            tenant_id      INTEGER NOT NULL,
            paid_on        TEXT NOT NULL,
            year           INTEGER NOT NULL,
            level          TEXT NOT NULL CHECK (level IN ('federal','cantonal')),
            kind           TEXT NOT NULL DEFAULT 'provisional' CHECK (kind IN ('provisional','final','other')),
            detail         TEXT NOT NULL DEFAULT '',
            amount         INTEGER NOT NULL,
            transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
            FOREIGN KEY (tenant_id, year) REFERENCES tax_years(tenant_id, year) ON DELETE CASCADE
        )""", "id, paid_on, year, level, kind, detail, amount, transaction_id")
    for table in ("budget_lines", "budget_notes", "budget_years", "tax_payments", "tax_years"):      # zuerst, was verweist
        swap(table)
    run("CREATE INDEX idx_budget_lines_year ON budget_lines(tenant_id, year, block, sort)")
    run("CREATE INDEX idx_budget_lines_category ON budget_lines(category_id)")
    run("CREATE INDEX idx_tax_payments_year ON tax_payments(tenant_id, year)")
    run("CREATE UNIQUE INDEX idx_tax_payments_transaction ON tax_payments(transaction_id) WHERE transaction_id IS NOT NULL")


_v25_tenants.rebuilds = True


# Schritt 26: Was «privat» war, wird ein eigener Mandant. Bisher konnte ein Konto oder Depot privat sein: Nur die
# eingetragenen Personen sahen es. Das leisten jetzt die Mandanten – ein privates Konto ist ein Konto in einem
# Mandanten, in dem nur diese Personen arbeiten. Je Mandant und je Gruppe von Personen, die Privates teilen, entsteht
# ein Mandant («Anna privat»); die Eigenschaft «privat» und die Tabellen der Personen je Konto und Depot entfallen.
def _v26_private_to_tenants(conn):
    """Überführt private Konten und Depots in eigene Mandanten.

    Mit einem Konto wandern seine Buchungen, seine Importe, die Regeln, die nur für es gelten, und die Sparziele und
    Kredite, die an ihm hängen. Der neue Mandant bekommt eine Kopie der Kategorien und allgemeinen Regeln des
    alten, damit jede Buchung ihre Einordnung behält, und dessen Einstellungen. Wer das Private allein sah, verwaltet
    den neuen Mandanten; mehrere Personen bekommen dort die Rechte, die sie im alten hatten.

    Was danach über die Grenze zweier Mandanten zeigte, wird gelöst: das Hauptkonto eines Unterkontos und das
    Verrechnungskonto eines Depots. Ein Übertrag zwischen einem privaten und einem gemeinsamen Konto bleibt ein
    Übertrag; seine Gegenbuchung liegt dann im anderen Mandanten.
    """
    from . import seed
    run = conn.execute
    names = {r[0]: r[2] or r[1] for r in run("SELECT id, username, display_name FROM users")}
    people = {}
    for kind, table, key in (("a", "account_users", "account_id"), ("p", "portfolio_users", "portfolio_id")):
        for item, user_id in run("SELECT {}, user_id FROM {}".format(key, table)):
            people.setdefault((kind, item), set()).add(user_id)
    groups = {}          # (bisheriger Mandant, Personen) -> {"a": [Konten], "p": [Depots]}
    for kind, table in (("a", "accounts"), ("p", "portfolios")):
        for item, source in run("SELECT id, tenant_id FROM {} WHERE private=1 ORDER BY id".format(table)).fetchall():
            who = frozenset(u for u in people.get((kind, item), ()) if u in names)
            groups.setdefault((source, who), {"a": [], "p": []})[kind].append(item)

    for (source, who), items in sorted(groups.items(), key=lambda g: (g[0][0], sorted(g[0][1]))):
        wanted = seed.private_tenant_name([names[u] for u in sorted(who, key=lambda u: names[u].lower())])
        name, number = wanted, 1
        while run("SELECT 1 FROM tenants WHERE name=?", (name,)).fetchone():
            number += 1
            name = "{} {}".format(wanted[:56], number)
        new = run("INSERT INTO tenants (name) VALUES (?)", (name,)).lastrowid
        # Kategorien und allgemeine Regeln des alten Mandanten, mit neuen Nummern
        run("CREATE TEMP TABLE IF NOT EXISTS category_map (old INTEGER PRIMARY KEY, new INTEGER NOT NULL)")
        run("DELETE FROM temp.category_map")
        for row in run("SELECT id, parent_id, name, sort FROM categories WHERE tenant_id=? ORDER BY parent_id IS NOT NULL, id",
                       (source,)).fetchall():
            parent = run("SELECT new FROM temp.category_map WHERE old=?", (row[1],)).fetchone() if row[1] else None
            copy = run("INSERT INTO categories (tenant_id, parent_id, name, sort) VALUES (?,?,?,?)",
                       (new, parent[0] if parent else None, row[2], row[3])).lastrowid
            run("INSERT INTO temp.category_map (old, new) VALUES (?,?)", (row[0], copy))
        mapped = "(SELECT m.new FROM temp.category_map m WHERE m.old=category_id)"
        run("INSERT INTO rules (tenant_id, pattern, mode, type, category_id, source, hits) SELECT ?, pattern, mode, type, " + mapped +
            ", source, 0 FROM rules WHERE tenant_id=? AND account_id IS NULL AND state='active'", (new, source))
        # Einstellungen: Leitwährung und Reihenfolge der Blöcke wie bisher, die Steuer-Kategorie in der Kopie
        run("INSERT INTO tenant_settings (tenant_id, key, value) SELECT ?, key, value FROM tenant_settings WHERE tenant_id=? "
            "AND key<>'tax_category'", (new, source))
        run("INSERT INTO tenant_settings (tenant_id, key, value) SELECT ?, 'tax_category', COALESCE((SELECT CAST(m.new AS TEXT) "
            "FROM temp.category_map m WHERE m.old=CAST(s.value AS INTEGER)), '') FROM tenant_settings s WHERE s.tenant_id=? "
            "AND s.key='tax_category'", (new, source))
        # die Personen: Wer das Private allein sah, verwaltet den Mandanten; mehrere behalten ihre Rechte von bisher
        for user_id in sorted(who):
            run("INSERT INTO tenant_users (tenant_id, user_id, role) VALUES (?,?,?)", (new, user_id, "admin" if len(who) == 1 else "member"))
            run("INSERT INTO user_rights (tenant_id, user_id, module, level) SELECT ?, user_id, module, level FROM user_rights "
                "WHERE tenant_id=? AND user_id=?", (new, source, user_id))
        # Konten samt allem, was an ihnen hängt
        accounts = ",".join(str(i) for i in items["a"]) or "NULL"
        run("UPDATE accounts SET tenant_id=?, private=0 WHERE id IN ({})".format(accounts), (new,))
        run("UPDATE transactions SET category_id=" + mapped + " WHERE category_id IS NOT NULL AND account_id IN ({})".format(accounts))
        run("UPDATE rules SET tenant_id=?, category_id=" + mapped + " WHERE account_id IN ({})".format(accounts), (new,))
        for table in ("imports", "goals", "loans"):
            run("UPDATE {} SET tenant_id=? WHERE account_id IN ({})".format(table, accounts), (new,))
        run("UPDATE portfolios SET tenant_id=?, private=0 WHERE id IN ({})".format(",".join(str(i) for i in items["p"]) or "NULL"), (new,))
        log.warning("Schritt 26: %d private Konten und %d private Depots gehören jetzt dem Mandanten «%s»", len(items["a"]), len(items["p"]), name)
    run("DROP TABLE IF EXISTS temp.category_map")
    # was jetzt über die Grenze zweier Mandanten zeigte
    run("UPDATE accounts SET parent_id=NULL WHERE parent_id IS NOT NULL AND tenant_id<>(SELECT h.tenant_id FROM accounts h WHERE h.id=accounts.parent_id)")
    run("UPDATE portfolios SET account_id=NULL WHERE account_id IS NOT NULL AND tenant_id<>(SELECT a.tenant_id FROM accounts a WHERE a.id=portfolios.account_id)")
    run("DROP TABLE account_users")
    run("DROP TABLE portfolio_users")
    for table in ("accounts", "portfolios"):
        try:
            run("ALTER TABLE {} DROP COLUMN private".format(table))
        except sqlite3.OperationalError:       # SQLite vor 3.35 kann das nicht: Die Spalte bleibt dann stehen, ohne Bedeutung
            run("UPDATE {} SET private=0".format(table))


# Neue Schritte kommen ans Ende; bestehende ändern sich nie.
# Ein Schritt ist SQL-Text oder eine Funktion, die die offene Verbindung bekommt. Trägt die Funktion das Merkmal
# ``rebuilds``, baut sie eine Tabelle neu und läuft ohne Prüfung der Fremdschlüssel; geprüft wird vor dem Abschluss.
MIGRATIONS = [V1, V2, _v3_default_categories, V4, V5, V6, V7, V8, _v9_tax_category, V10, V11, V12, V13,
              _v14_account_holder, V15, V16, V17, V18, V19, V20, V21, V22, V23, V24, _v25_tenants, _v26_private_to_tenants]


# --------------------------------------------------------------------------- #
# Der Mandant, in dem gerade gearbeitet wird
# --------------------------------------------------------------------------- #
#
# Er gilt für die laufende Anfrage (web.current_user setzt ihn aus der Anmeldung) oder für einen Abschnitt eines
# Hintergrunddienstes (``use_tenant``). Abfragen nennen ihn als SQL-Funktion ``tenant()``: Jede Abfrage auf eine
# Tabelle mit ``tenant_id`` trägt die Bedingung ``tenant_id=tenant()`` – oder die Bedingung ``VISIBLE`` der Konten
# und Depots, die sie enthält. Ist kein Mandant gesetzt, scheitert die Abfrage: lieber ein Fehler als Daten eines
# anderen Mandanten. tests/test_mandanten.py prüft, dass keine Abfrage die Bedingung vergisst.

_tenant = contextvars.ContextVar("fuenfliber_tenant", default=None)
NO_TENANT = 0          # für Benutzer ohne Mandant: Diese Nummer trägt keine Zeile


def tenant():
    """Die Nummer des Mandanten, in dem gerade gearbeitet wird."""
    value = _tenant.get()
    if value is None:
        raise RuntimeError("Kein Mandant gesetzt.")
    return value


def set_tenant(tenant_id):
    """Setzt den Mandanten für den Rest der laufenden Anfrage (oder des laufenden Fadens)."""
    _tenant.set(tenant_id)


@contextmanager
def use_tenant(tenant_id):
    """Arbeitet für die Dauer des Blocks in einem Mandanten – für Hintergrunddienste und die Verwaltung."""
    token = _tenant.set(tenant_id)
    try:
        yield tenant_id
    finally:
        _tenant.reset(token)


def connect():
    conn = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    # «deterministic»: SQLite fragt je Ausführung einer Anweisung einmal, nicht je Zeile
    conn.create_function("tenant", 0, tenant, deterministic=True)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def get():
    """Verbindung mit Transaktion: alles oder nichts."""
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
    except BaseException:
        conn.close()
        raise
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def init():
    conn = connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for number, step in enumerate(MIGRATIONS[version:], start=version + 1):
            rebuilds = getattr(step, "rebuilds", False)
            if rebuilds:        # lässt sich nur ausserhalb einer Transaktion umschalten
                conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("BEGIN IMMEDIATE")
            try:
                dangling = _dangling(conn) if rebuilds else None
                if callable(step):
                    step(conn)
                else:
                    for statement in _statements(step):
                        conn.execute(statement)
                if rebuilds:        # der Umbau darf keinen Verweis ins Leere zeigen lassen, der vorher gestimmt hat
                    broken = _dangling(conn) - dangling
                    if broken:
                        raise RuntimeError("Schritt {}: {} Verweise zeigen nach dem Umbau ins Leere: {}".format(
                            number, sum(broken.values()), sorted(broken)[:5]))
                conn.execute("PRAGMA user_version = {}".format(number))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            finally:
                if rebuilds:
                    conn.execute("PRAGMA foreign_keys = ON")
    finally:
        conn.close()


def _dangling(conn):
    """Verweise, die ins Leere zeigen, gezählt je (Tabelle, Zeile, Zieltabelle)."""
    return Counter((r[0], r[1], r[2]) for r in conn.execute("PRAGMA foreign_key_check"))


def _statements(script):
    """Teilt SQL-Text in ganze Anweisungen (Strichpunkte in Texten und Auslösern bleiben heil).

    Jede Anweisung endet am Ende einer Zeile – zwei Anweisungen auf einer Zeile gehen nicht.
    """
    buf = ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                yield buf
            buf = ""
    if buf.strip():
        yield buf


def setting(conn, key, default=None):
    """Eine Einstellung des Mandanten, in dem gearbeitet wird."""
    row = conn.execute("SELECT value FROM tenant_settings WHERE tenant_id=tenant() AND key=?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(conn, key, value):
    conn.execute("INSERT OR REPLACE INTO tenant_settings (tenant_id, key, value) VALUES (tenant(), ?, ?)", (key, str(value)))


def one(conn, sql, args=()):
    row = conn.execute(sql, args).fetchone()
    return dict(row) if row else None


def all_(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]
