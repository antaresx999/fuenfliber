# Fünfliber

Das Haushaltsbuch für den eigenen Server: Konten und Buchungen, Budget, Depots, Kredite, Sparpläne und
Steuer-Rückstellungen an einem Ort. Bedient wird es im Webbrowser – auf Deutsch, Italienisch, Französisch oder
Englisch.

> **Stand: im Aufbau.** Gebaut sind das Gerüst (E0: Anmeldung, Benutzer mit Rechten je Modul, vier Sprachen,
> Übersicht, Installer), der erste Teil des Haushaltsbuchs (E1: Konten in mehreren Währungen, Buchungen von Hand,
> Kategorien, private Konten), der Import von Bankdateien (E2: camt, MT940/MT942, CSV, Dubletten, Ablage) und die
> Sicherung mit Borg (E3) und die automatische Einordnung (E4: Regeln, Lernen aus Korrekturen, Überträge erkennen,
> wahlweise ein Sprachmodell), der zweite Teil des Imports (E5: PDF-Auszüge, Netzwerk-Freigabe), das Budget (E6),
> die Sparziele und die Kredite (E7), die Steuern (E8) und die Depots (E9). Offen ist E10 (Übersicht abrunden, zweiter
> Faktor, Docker) – siehe [docs/konzept.md](docs/konzept.md).

## Was es einmal kann

| Modul | Inhalt |
|---|---|
| Haushaltsbuch | Buchungen je Konto in mehreren Währungen, automatisch nach Art und Kategorie geordnet |
| Budget | Budget je Jahr und Monat mit Soll und Ist, Rückstellungstopf für unregelmässige Ausgaben |
| Depots | Aktien, Fonds, Kryptowährungen – echt und als Musterdepot mit Spielgeld; Depots aus dem Programm «Musterdepot» lassen sich übernehmen |
| Kredite | Höhe und Stand der Abzahlung, nachgeführt aus den Buchungen |
| Planung | Künftige Ausgaben und der Sparplan dazu |
| Steuern | Schätzung je Jahr und Rückstellungsplan |
| Import | Bankdateien (ISO 20022 camt, SWIFT MT940/MT942, CSV) und Auszüge als PDF (Swisscard, Cornèrcard, Yuh), im Browser oder über eine Netzwerk-Freigabe |

## Installieren

Auf Debian 12 oder neuer (x64 oder ARM, auch Raspberry Pi OS), als root:

```bash
git clone https://github.com/antaresx999/fuenfliber.git && cd fuenfliber && ./deploy/install.sh
```

Das Skript richtet den Dienst `fuenfliber` ein (Programm in `/opt/fuenfliber`, Daten in `/var/lib/fuenfliber`,
Einstellungen in `/etc/fuenfliber.env`) und nennt am Ende Adresse und erstes Administrator-Konto.

Aktualisieren: `git pull && ./deploy/install.sh` – Daten und Einstellungen bleiben erhalten.

Die Seite gehört hinter einen Reverse Proxy mit HTTPS; dann in `/etc/fuenfliber.env` `FUENFLIBER_COOKIE_SECURE=1`
setzen.

## Netzwerk-Freigabe für Bankdateien

```bash
./deploy/install-smb.sh
```

Das Skript richtet die Samba-Freigabe `fuenfliber` ein und fragt nach ihrem Passwort. Was dort abgelegt wird, liest
Fünfliber innert einer Minute von selbst ein. Auszüge privater Konten gehören nicht in die Freigabe – lade sie im
Browser hoch.

## Benutzer und Rechte

Administratoren legen unter «Benutzer» Konten an und vergeben je Modul eines von drei Rechten: kein Zugriff, lesen
oder schreiben. Administratoren selbst dürfen überall schreiben. Wer ein Modul nicht sehen darf, findet es weder im
Menü noch auf der Übersicht.

Im Haushaltsbuch ist ein Konto gemeinsam oder privat. Ein privates Konto und seine Buchungen sehen nur die
eingetragenen Personen – auch Administratoren nicht. Das schützt in der Oberfläche; wer die Datenbank-Datei auf dem
Server lesen kann, sieht alles (Näheres in [docs/konzept.md](docs/konzept.md)).

## Sicherung

Unter «Sicherung» richten Administratoren die tägliche Sicherung auf einen Borg-Server ein: Adresse des
Repositorys eintragen, den angezeigten SSH-Schlüssel auf dem Borg-Server hinterlegen, den Server bestätigen,
Repository anlegen. Gesichert werden Datenbank, Dokumente und die Einstellungsdatei, verschlüsselt mit einer
Passphrase. **Bewahre Adresse und Passphrase ausserhalb des Rechners auf** – ohne sie ist die Sicherung wertlos.
Wiederherstellen geht auf derselben Seite, auch auf einem frisch installierten Rechner
(Näheres in [docs/konzept.md](docs/konzept.md)).

## Verbindungen nach aussen

Fünfliber holt einmal am Tag die Referenzkurse der Europäischen Zentralbank (`ecb.europa.eu`), sobald die Leitwährung
oder ein Konto nicht in Euro läuft. Dabei gehen keine eigenen Daten hinaus. Mit `FUENFLIBER_OFFLINE=1` in
`/etc/fuenfliber.env` unterbleibt der Abruf; Summen über mehrere Währungen fehlt dann der Kurs.

Gibt es Depots, holt Fünfliber alle fünf Minuten Kurse: von Yahoo Finance (`query1.finance.yahoo.com`,
`query2.finance.yahoo.com`) für Aktien, ETFs und Fonds, von CoinGecko (`api.coingecko.com`) für Kryptowährungen.
Hinaus gehen dabei die Kürzel der Titel in Depots, offenen Aufträgen und Beobachtungslisten und, bei der Suche
nach einem Titel, das Suchwort – keine Stückzahlen, keine Beträge. Beides sind frei zugängliche Schnittstellen
ohne Zusage. Mit `FUENFLIBER_OFFLINE=1` unterbleibt auch das; es bleiben Titel mit Kurs von Hand.

Ist die Sicherung eingerichtet, verbindet sich Fünfliber über SSH mit dem eingetragenen Borg-Server.

Ist unter «Einstellungen» ein Sprachmodell eingeschaltet, gehen unbekannte Gegenparteien zur Einordnung an den
gewählten Anbieter (die Claude-API oder einen eigenen Dienst): Gegenpartei, Buchungstext ohne lange Ziffernfolgen,
Richtung und gerundeter Betrag. Ohne Sprachmodell ordnet Fünfliber nur nach Regeln ein, die es aus Korrekturen lernt.

## Entwickeln

```bash
python3 -m venv venv && venv/bin/pip install -r requirements.txt -r requirements-test.txt
```

```bash
FUENFLIBER_DATA=./data FUENFLIBER_ADMIN_PASSWORD=ein-test-passwort venv/bin/uvicorn app.main:app --port 8124
```

```bash
venv/bin/python -m pytest -q
```

- Texte der Oberfläche stehen in `app/locale/<sprache>.json`. Ein Test prüft, dass keine Sprache einen Text auslässt.
- Änderungen an der Datenbank kommen als neuer Schritt ans Ende von `MIGRATIONS` in `app/db.py`.
- Eigene Bankdateien und Auszüge gehören nie ins Repository (Ordner `privat/` ist ausgenommen).

## Lizenz

GPL-3.0, siehe [LICENSE](LICENSE).
