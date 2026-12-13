# Fünfliber

Das Haushaltsbuch für den eigenen Server: Konten und Buchungen, Budget, Depots, Kredite, Sparpläne und
Steuer-Rückstellungen an einem Ort. Bedient wird es im Webbrowser – auf Deutsch, Italienisch, Französisch oder
Englisch.

> **Stand: im Aufbau.** Gebaut sind das Gerüst (E0: Anmeldung, Benutzer mit Rechten je Modul, vier Sprachen,
> Übersicht, Installer), der erste Teil des Haushaltsbuchs (E1: Konten in mehreren Währungen, Buchungen von Hand,
> Kategorien), der Import von Bankdateien (E2: camt, MT940/MT942, CSV, Dubletten, Ablage) und die
> Sicherung mit Borg (E3) und die automatische Einordnung (E4: Regeln, Lernen aus Korrekturen, Überträge erkennen,
> wahlweise ein Sprachmodell), der zweite Teil des Imports (E5: PDF-Auszüge, Netzwerk-Freigabe), das Budget (E6),
> die Sparziele und die Kredite (E7), die Steuern (E8), die Depots (E9), dazu das Vermögen auf der Übersicht und der
> zweite Faktor bei der Anmeldung (E10). Die Übersicht wertet ausserdem die Buchungen je Eigentümer aus – nach Monat,
> Art, Kategorie und Gegenpartei – und gibt Summe oder Durchschnitt als Zeile ans Budget weiter. Konten können Unterkonten haben (mehrere Währungen
> und Sparguthaben unter einer IBAN), und ein Saldoabgleich bucht die Differenz zum echten Stand. Die Raten aktiver Kredite stehen von selbst im Budget; eine Hypothek kann Zins und Rückzahlung getrennt führen (Zins vierteljährlich, Ansparen auf Vorsorgekonten) und aus Teilhypotheken mit eigenem Zinssatz, Beginn und Ende bestehen. Ein Depot kann ein Verrechnungskonto haben: Käufe, die
> dort mit Titel, Stückzahl und Kurs gebucht sind, übernimmt es auf einen Klick. Offen ist Docker als zweiter Weg der Installation – siehe
> [docs/konzept.md](docs/konzept.md).

## Was es einmal kann

| Modul | Inhalt |
|---|---|
| Haushaltsbuch | Buchungen je Konto in mehreren Währungen, automatisch nach Art und Kategorie geordnet |
| Budget | Budget je Jahr und Monat mit Soll und Ist, Rückstellungstopf für unregelmässige Ausgaben |
| Depots | Aktien, Fonds, Kryptowährungen – echt und als Musterdepot mit Spielgeld; Depotauszüge der Bank (SWIFT MT571) einlesen und abgleichen; Depots aus dem Programm «Musterdepot» übernehmen |
| Kredite | Höhe und Stand der Abzahlung, nachgeführt aus den Buchungen |
| Planung | Künftige Ausgaben und der Sparplan dazu |
| Steuern | Schätzung je Jahr und Rückstellungsplan |
| Import | Bankdateien (ISO 20022 camt, SWIFT MT940/MT942, CSV) und Auszüge als PDF (Swisscard, Cornèrcard, Yuh), dazu die Exporte von Yuh (CSV) und Cornèrcard (Excel), im Browser oder über eine Netzwerk-Freigabe |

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
Fünfliber innert einer Minute von selbst ein. Wer in die Freigabe schreiben darf, liefert in jeden Mandanten: Eine
Datei geht an den, dessen Konto ihre Kontonummer trägt. Ein Depotauszug (SWIFT MT571) findet sein Depot über die Depotnummer, die beim Depot hinterlegt ist,
und wartet dort auf den Abgleich.

Sichtbar ist danach nur die Freigabe `fuenfliber`. Was Samba von Haus aus mitbringt – das Heimverzeichnis des
angemeldeten Benutzers und die Drucker – schaltet das Skript ab. Wer diese Freigaben auf demselben Rechner selbst
braucht, startet es mit `SMB_KEEP_DEFAULTS=1`. Ein zweiter Lauf schreibt die Einstellungen neu und fragt, ob das
Passwort ändern soll.

Die Hilfsdateien, die der Finder von macOS beim Kopieren anlegt (`.DS_Store`, `._…`), räumt Fünfliber nach zwei
Minuten selbst aus der Freigabe.

## Mandanten

Eine Installation führt mehrere abgeschlossene Haushaltsbücher nebeneinander – eine Familie, eine einzelne Person,
ein Verein. Jeder Mandant hat eigene Konten, Kategorien, Regeln, Budgets, Sparziele, Kredite, Depots, Steuern,
Importe und eine eigene Leitwährung. Administratoren legen Mandanten unter «Mandanten» an (im Menü oben rechts); nach
einem Update gehört alles Bisherige dem ersten Mandanten «Familie», der sich umbenennen lässt.

Wer in mehreren Mandanten arbeitet, wechselt oben neben dem Namen des Programms. Gezeigt und gerechnet wird immer
genau ein Mandant; nur die Übersicht stellt unter «Alle meine Mandanten» das Vermögen je Mandant und die Summe
nebeneinander. Geld von einem Mandanten in einen anderen ist ein Übertrag: von Hand mit einem Gegenkonto im anderen
Mandanten erfasst, oder von selbst erkannt, wenn die beiden unter «Mandant verwalten» verbunden sind. Wer zwei
Mandanten verwaltet, verschiebt ein Konto samt Buchungen im Formular des Kontos vom einen in den anderen. Titel und Kurse der Depots, Wechselkurse und die Liste der Kontoarten sind für alle gemeinsam.
Der Eingangsordner ist einer für alle: Eine Datei geht an den Mandanten, dessen Konto ihre Kontonummer trägt.

## Benutzer und Rechte

Administratoren legen unter «Benutzer» Konten an, teilen sie Mandanten zu und vergeben dort je Modul eines von drei
Rechten: kein Zugriff, lesen oder schreiben. Dieselbe Person kann in einem Mandanten schreiben und in einem anderen
nur lesen. Administratoren selbst arbeiten in allen Mandanten und dürfen überall schreiben. Wer ein Modul nicht
sehen darf, findet es weder im Menü noch auf der Übersicht.

Ein Mitglied kann **Mandant-Admin** sein: Es darf dann in allen Modulen dieses Mandanten schreiben und verwaltet
unter «Mandant verwalten» (im Menü oben rechts) dessen Mitglieder, ihre Rechte, den Namen und die Leitwährung.
Aufgenommen wird, wer schon ein Benutzerkonto hat – über den genauen Benutzernamen. Benutzerkonten anlegen,
Passwörter setzen, sperren und löschen bleibt Sache der Administratoren des Systems, ebenso das Anlegen und Löschen
von Mandanten.

Was nur einzelne Personen sehen sollen, gehört in einen eigenen Mandanten, in dem nur sie arbeiten – etwa «Anna
privat». Administratoren des Systems sehen jeden Mandanten. Die Trennung schützt in der Oberfläche; wer die
Datenbank-Datei auf dem Server lesen kann, sieht alles (Näheres in [docs/konzept.md](docs/konzept.md)). Bis Fassung
0.31 konnte ein einzelnes Konto oder Depot «privat» sein; beim Update werden solche von selbst zu eigenen Mandanten.

## Zweiter Faktor

Unter «Mein Konto» schaltet jeder Benutzer einen zweiten Faktor ein: Die Anmeldung verlangt dann nach dem Passwort
einen Code aus einer Authenticator-App (TOTP). Beim Einrichten zeigt Fünfliber einmal zehn Wiederherstellungscodes –
bewahre sie getrennt vom Telefon auf. Fehlt beides, setzt ein Administrator den zweiten Faktor in der
Benutzerverwaltung zurück.

### Wenn sich niemand mehr anmelden kann

Auf dem Server, als root:

```bash
cd /opt/fuenfliber && runuser -u fuenfliber -- venv/bin/python -m app.rescue totp-off admin
```

Das schaltet den zweiten Faktor des Kontos `admin` aus. Mit `password admin` statt `totp-off admin` setzt derselbe
Befehl ein neues, zufälliges Passwort und zeigt es an. Liegt der Datenordner nicht in `/var/lib/fuenfliber`, gehört
`FUENFLIBER_DATA=/pfad/zum/ordner` vor `venv/bin/python`.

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
Hinaus gehen dabei die Kürzel der Titel in Depots, offenen Aufträgen und Beobachtungslisten, bei der Suche
nach einem Titel das Suchwort und beim Einlesen eines Depotauszugs die ISIN neuer Titel – keine Stückzahlen, keine
Beträge. Beides sind frei zugängliche Schnittstellen
ohne Zusage. Mit `FUENFLIBER_OFFLINE=1` unterbleibt auch das; es bleiben Titel mit Kurs von Hand.

Ist die Sicherung eingerichtet, verbindet sich Fünfliber über SSH mit dem eingetragenen Borg-Server.

Ist unter «Einstellungen» ein Sprachmodell eingeschaltet, gehen unbekannte Gegenparteien zur Einordnung an den
gewählten Anbieter (die Claude-API oder einen eigenen Dienst): Gegenpartei, Buchungstext ohne lange Ziffernfolgen,
Richtung und gerundeter Betrag. Ohne Sprachmodell ordnet Fünfliber nur nach Regeln ein, die es aus Korrekturen lernt.

## Sprachmodell auf dem eigenen Rechner

```bash
./deploy/install-llm.sh
```

Das Skript richtet [Ollama](https://ollama.com) mit einem kleinen Modell ein (Qwen 3.5 mit 4 Milliarden Parametern)
und stellt Fünfliber darauf ein. Damit bleibt auch die Einordnung im Haus: Keine Gegenpartei verlässt den Rechner.

- **Was es braucht:** rund 8 GB Arbeitsspeicher und 10 GB Platte, keine Grafikkarte. Geladen werden 1,7 GB für
  Ollama (festgeschriebene Fassung, mit Prüfsumme) und 3,3 GB für das Modell.
- **Tempo:** Auf einem Server mit Xeon E-2468 ohne Grafikkarte dauern 40 Gegenparteien knapp zwei Minuten. Das läuft
  im Hintergrund, und jede Gegenpartei wird nur einmal gefragt.
- **Qualität:** Ein Modell dieser Grösse liegt öfter daneben als ein grosses. Darum gelten seine Antworten nicht
  sofort: Sie warten unter «Einordnung» als Vorschläge, die man ankreuzt, bei Bedarf ändert und übernimmt oder
  verwirft. Die Einstellung dazu («Antworten erst als Vorschlag zeigen») gibt es auch für die Claude-API.
- **In einem Container** sieht Ollama die Prozessoren des ganzen Rechners und bremst sich mit zu vielen Threads
  selbst aus. Das Skript schreibt die Zahl darum fest ins Modell (die Prozessoren des Containers, höchstens 6;
  mehr bringt kaum etwas). Anders: `LLM_THREADS=4 ./deploy/install-llm.sh`.
- **Erst später einschalten:** `LLM_ENABLE=0 ./deploy/install-llm.sh` richtet alles ein und lässt das Sprachmodell
  in Fünfliber aus. Adresse und Modell sind dann eingetragen; eingeschaltet wird unter «Einstellungen».
- **Anderes Modell:** `LLM_MODEL=gemma3:4b ./deploy/install-llm.sh`. Modelle, die vor der Antwort «nachdenken»,
  fragt Fünfliber ohne das; die Einstellung steht bei den übrigen zum Sprachmodell.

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
