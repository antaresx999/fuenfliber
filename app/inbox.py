"""Eingangsordner: Dateien, die dort abgelegt werden, liest Fünfliber von selbst ein.

Es gibt einen Eingangsordner für alle Mandanten: Eine Datei geht an den Mandanten, bei dem ein gemeinsames Konto
(oder Depot) ihre Kontonummer trägt. Passt keines, wartet sie beim ältesten Mandanten «zu prüfen».

Der Ordner ist für die Netzwerk-Freigabe gedacht (deploy/install-smb.sh). Was dort landet, hat keinen Absender:
Zugeordnet wird nur an gemeinsame Konten. Ein Import ohne Konto oder mit offenen Fragen bleibt «zu prüfen» und ist
für alle mit Recht am Import sichtbar – Auszüge privater Konten gehören darum nicht in die Freigabe.
"""
import logging
import threading
import time

from . import config, db, depot_import, i18n, importers, importing, llm
from .importers import mt571

log = logging.getLogger("fuenfliber.inbox")

FAILED = "fehler"                  # Unterordner für Dateien, die sich nicht lesen liessen
REASON = ".grund.txt"              # daneben liegt je Datei der Grund
SETTLE = 10                        # so viele Sekunden muss eine Datei unverändert liegen (fertig kopiert)
LITTER_AGE = 120                   # so alt müssen Hilfsdateien des Finders sein, bevor sie weggeräumt werden
_seen = {}                         # Pfad -> (Grösse, Änderungszeit) beim letzten Durchgang
_touched = set()                   # Mandanten, die im laufenden Durchgang Buchungen bekommen haben


def _skip(path):
    name = path.name
    return name.startswith((".", "~")) or name.lower() in ("thumbs.db", "desktop.ini") or not path.is_file()


def tidy(age=LITTER_AGE):
    """Räumt weg, was der Finder von macOS beim Kopieren hinterlässt. Gibt die Zahl der entfernten Dateien zurück.

    Das sind «.DS_Store» und die Begleitdateien «._name» – diese erst, wenn die Datei dazu eingelesen und aus dem
    Eingang verschwunden ist, und beide erst nach einer Weile: Der Finder schreibt sie, während er kopiert.
    Andere versteckte Dateien bleiben liegen; was Fünfliber nicht kennt, löscht es nicht.
    """
    removed = 0
    try:
        entries = list(config.INBOX_DIR.iterdir())
    except OSError:
        return 0
    names = {p.name for p in entries}      # Stand zu Beginn: Das Ergebnis hängt nicht von der Reihenfolge ab
    for path in entries:
        name = path.name
        litter = name == ".DS_Store" or (name.startswith("._") and name[2:] not in names)
        try:
            if litter and path.is_file() and time.time() - path.stat().st_mtime >= age:
                path.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def waiting():
    """Dateien, die im Eingang liegen und noch nicht eingelesen sind."""
    try:
        return sorted(p for p in config.INBOX_DIR.iterdir() if not _skip(p))
    except OSError:
        return []


def failures(limit=20):
    """Dateien, die sich nicht lesen liessen, mit dem Grund: [{name, reason}]"""
    folder = config.INBOX_DIR / FAILED
    try:
        files = sorted((p for p in folder.iterdir() if p.is_file() and not p.name.endswith(REASON)),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []
    result = []
    for path in files[:limit]:
        try:
            reason = (folder / (path.name + REASON)).read_text(encoding="utf-8").strip()
        except OSError:
            reason = ""
        result.append({"name": path.name, "reason": reason})
    return result


def _fail(path, reason):
    """Legt die Datei mit dem Grund in den Unterordner «fehler»."""
    folder = config.INBOX_DIR / FAILED
    folder.mkdir(mode=0o770, exist_ok=True)
    target = folder / path.name
    if target.exists():
        target = folder / "{}-{}".format(int(time.time()), path.name)
    path.replace(target)
    (folder / (target.name + REASON)).write_text(reason + "\n", encoding="utf-8")
    log.warning("Eingang: %s nicht eingelesen (%s)", path.name, reason)


def process(path):
    """Liest eine Datei aus dem Eingang ein. Gibt (Auszüge, davon gleich eingelesen) zurück."""
    limit = config.UPLOAD_MAX_MB * 1024 * 1024
    try:
        if path.stat().st_size > limit:
            raise importers.ParseError("imp.err_too_big", mb=config.UPLOAD_MAX_MB)
        data = path.read_bytes()
        if mt571.looks_like(data):         # ein Depotauszug: wartet danach beim Depot auf den Abgleich
            count = depot_import.store_from_inbox(data, path.name)
            path.unlink(missing_ok=True)
            log.info("Eingang: %s gelesen (%d Depotauszüge, warten auf den Abgleich)", path.name, count)
            return count, 0
        statements = importers.parse(data, path.name)
        with db.get() as conn:
            tenant_id = importing.tenant_for(conn, statements)
        with db.use_tenant(tenant_id), db.get() as conn:
            _touched.add(tenant_id)
            ids = importing.store_upload(conn, importing.SYSTEM, path.name, data, statements)
            done = 0
            for import_id in ids:
                imp = importing.get(conn, import_id, importing.SYSTEM)
                if imp and importing.clear(imp):
                    importing.confirm(conn, imp, importing.SYSTEM, take_opening=True)
                    done += 1
    except importers.ParseError as exc:
        _fail(path, i18n.translate(config.DEFAULT_LANG, exc.key, **exc.kw))
        return 0, 0
    path.unlink(missing_ok=True)       # eingelesen oder «zu prüfen»: Das Dokument liegt jetzt in der Ablage
    log.info("Eingang: %s gelesen (%d Auszüge, %d gleich eingelesen)", path.name, len(ids), done)
    return len(ids), done


def scan(settle=SETTLE):
    """Ein Durchgang: Was seit dem letzten Durchgang unverändert und alt genug ist, wird eingelesen.

    Eine Datei geht an den Mandanten, bei dem ein gemeinsames Konto zu ihr passt (``importing.tenant_for``)."""
    current, handled = {}, 0
    _touched.clear()
    tidy()
    for path in waiting():
        try:
            stat = path.stat()
        except OSError:
            continue
        mark = (stat.st_size, stat.st_mtime)
        current[path] = mark
        if _seen.get(path) == mark and time.time() - stat.st_mtime >= settle:
            try:
                handled += process(path)[0]
            except Exception as exc:        # eine einzelne Datei darf den Eingang nicht blockieren
                log.exception("Eingang: %s", path.name)
                try:
                    _fail(path, str(exc)[:300])
                except OSError:
                    pass
            current.pop(path, None)
    _seen.clear()
    _seen.update(current)
    if _touched and llm.settings()["auto"]:
        llm.start_in_background(sorted(_touched))
    return handled


_stop = threading.Event()
_thread = None


def _loop():
    while not _stop.wait(config.INBOX_SECONDS):
        try:
            scan()
        except Exception:
            log.exception("Eingang")


def start():
    global _thread
    if _thread or config.INBOX_SECONDS <= 0:
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="inbox", daemon=True)
    _thread.start()


def stop():
    global _thread
    _stop.set()
    _thread = None
