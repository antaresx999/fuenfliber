"""Die Module des Programms und die Rechte der Benutzer daran.

Namen und Beschreibungen stehen in den Sprachdateien unter ``mod.<key>.…``.
"""

NONE, READ, WRITE = 0, 1, 2

# icon: Pfad für ein 24×24-Sinnbild (Strichzeichnung); stage: Etappe aus docs/konzept.md;
# built: Das Modul hat eigene Seiten (sonst zeigt seine Adresse, was geplant ist)
MODULES = [
    {"key": "haushalt", "path": "/haushalt", "stage": "E1", "built": True,
     "icon": "M4 5h16v14H4zM4 10h16M8 14h3"},
    {"key": "budget", "path": "/budget", "stage": "E6", "built": True,
     "icon": "M5 20V10M10 20V4M15 20v-8M20 20v-5"},
    {"key": "depot", "path": "/depots", "stage": "E9", "built": True,
     "icon": "M4 17l5-5 4 3 7-8M15 7h5v5"},
    {"key": "kredit", "path": "/kredite", "stage": "E7", "built": True,
     "icon": "M3 10l9-6 9 6M5 10v9M19 10v9M9 13v6M15 13v6M3 20h18"},
    {"key": "planung", "path": "/planung", "stage": "E7", "built": True,
     "icon": "M5 6h14v14H5zM5 10h14M9 3v4M15 3v4M9 15l2 2 4-4"},
    {"key": "steuer", "path": "/steuern", "stage": "E8", "built": True,
     "icon": "M6 3h9l4 4v14H6zM14 3v5h5M9 13h6M9 17h6"},
    {"key": "import", "path": "/import", "stage": "E2", "built": True,
     "icon": "M12 4v11M7 10l5 5 5-5M5 20h14"},
]
BY_KEY = {m["key"]: m for m in MODULES}
KEYS = [m["key"] for m in MODULES]


def rights_of(conn, user):
    """Recht je Modul als {key: 0|1|2}. Administratoren dürfen überall schreiben."""
    if user["role"] == "admin":
        return {k: WRITE for k in KEYS}
    rights = {k: NONE for k in KEYS}
    for row in conn.execute("SELECT module, level FROM user_rights WHERE user_id=?", (user["id"],)):
        if row["module"] in rights:
            rights[row["module"]] = row["level"]
    return rights


def set_rights(conn, user_id, rights):
    conn.execute("DELETE FROM user_rights WHERE user_id=?", (user_id,))
    for key, level in rights.items():
        if key in BY_KEY and level in (READ, WRITE):
            conn.execute("INSERT INTO user_rights (user_id, module, level) VALUES (?,?,?)", (user_id, key, level))


def visible(rights):
    return [m for m in MODULES if rights.get(m["key"], NONE) >= READ]


# «Controlling» ist kein Modul mit eigenem Recht, sondern eine Auswertung des Haushaltsbuchs mit eigenem Platz im
# Hauptmenü: Wer das Haushaltsbuch lesen darf, sieht sie.
CONTROLLING = {"key": "controlling", "path": "/controlling", "label": "nav.controlling"}


def nav(rights):
    """Die Einträge des Hauptmenüs: die sichtbaren Module, dazu «Controlling» hinter Haushaltsbuch und Budget."""
    items = visible(rights)
    if rights.get("haushalt", NONE) >= READ:
        at = max((i for i, m in enumerate(items) if m["key"] in ("haushalt", "budget")), default=-1) + 1
        items = items[:at] + [CONTROLLING] + items[at:]
    return items


# Kennzahlen fürs Dashboard: Ein gebautes Modul trägt hier eine Funktion (conn, user, t) -> [(Bezeichnung, Wert)] ein.
SUMMARIES = {}


def summary(conn, user, key, t):
    return SUMMARIES[key](conn, user, t) if key in SUMMARIES else []
