# Fünfliber – Konzept

Stand: 7. Dezember 2026. Dieses Dokument hält fest, was das Programm können soll, was entschieden ist und in
welchen Etappen es entsteht.

## 1. Was Fünfliber ist

Ein Haushaltsbuch für den eigenen Server: Konten und Buchungen, Budget, Depots, Kredite, Sparpläne und
Steuer-Rückstellungen an einem Ort. Bedient wird es im Webbrowser, von jedem Gerät aus.

## 2. Anforderungen

### Rahmen

| Nr. | Anforderung |
|---|---|
| R1 | Öffentlich auf GitHub, Open Source, GPL-3.0 |
| R2 | Zugriff über den Webbrowser, geräteunabhängig |
| R3 | Benutzerverwaltung: Recht je Modul (kein Zugriff, lesen, schreiben), dazu Administratoren |
| R4 | Läuft als Dienst unter Debian, ohne Docker (Docker später möglich) |
| R5 | Intel x64 und ARM, auch Raspberry Pi |
| R6 | Sprachen Deutsch, Italienisch, Französisch, Englisch |
| R7 | Datendateien und PDF einlesen, mehrere gleichzeitig; dazu eine SMB-Freigabe zum Ablegen |
| R8 | Sicherung und Wiederherstellung von Daten und Einstellungen (samt Benutzern) auf einen Borg-Server |

### Module

| Modul | Inhalt |
|---|---|
| Dashboard | Startseite. Kennzahlen aus allen Modulen, Absprung ins Modul |
| 1 Haushaltsbuch | Buchungen je Konto aus Datendateien und Auszügen. Mehrere Währungen. Automatische Einordnung nach Art (Gehalt, Ausgabe, Übertrag, Kredit, sonstige Einnahme …) und nach Kategorie (Haushalt, Essen, Freizeit …), mit Sprachmodell; das System lernt aus Korrekturen |
| 2 Budget | Budget je Jahr: Beträge je Themenbereich und Monat, Rückstellungen für wiederkehrende Ausgaben (Vorbild: bestehende Excel-Datei) |
| 3 Depots | Aktien, Fonds, Kryptowährungen; dazu Musterdepots aus dem bisherigen Programm «Musterdepot» |
| 4 Kredite | Kredite erfassen, Höhe und Stand der Abzahlung; der Stand folgt den Buchungen auf den Konten |
| 5 Sparziele (früher «Planung») | Künftige Ausgaben (Ferien, grössere Vorhaben), Sparplan dazu; der Stand folgt den Buchungen |
| 6 Steuern | Steuern je Jahr schätzen (aus dem Einkommen auf den Konten), Rückstellungsplan (Vorbild: bestehende Excel-Datei) |
| 7 Import | Bankdateien: XML nach ISO 20022 (camt, Fassung 2019), SWIFT MT940 und MT942, CSV. Auszüge als PDF (Kreditkarten, Yuh, Sparkasse). Dubletten erkennen. Überträge erkennen (Konto A → Konto B, Konto → Kreditkarte). Hochladen im Browser oder Ablegen in der SMB-Freigabe mit automatischem Einlesen. Dokumente werden nach Herkunft abgelegt (Konto, Kreditkarte …) |

## 3. Entscheide

| Nr. | Entscheid | Datum |
|---|---|---|
| 1 | Name **Fünfliber**; Ordner, Repository und Dienst heissen `fuenfliber` | 2026-12-07 |
| 2 | **Eigenständig**, ohne fremdes Grundgerüst. Technik wie beim Musterdepot: Python, FastAPI, SQLite, Seiten vom Server, systemd | 2026-12-07 |
| 3 | Kategorisierung: **zuerst gelernte Regeln**, nur Unbekanntes geht an ein Sprachmodell. Der Anbieter ist wählbar (Claude-API, eigener lokaler Dienst) oder ganz aus | 2026-12-07 |
| 4 | Der **Code des Musterdepots wandert ins Projekt** (Modul 3). Echte Depots und Musterdepots teilen Kursabruf und Grafiken | 2026-12-07 |
| 5 | Leitwährung für Summen über alle Konten ist **CHF**; Administratoren ändern sie unter «Einstellungen» | 2026-12-07 |
| 6 | Konten sind **gemeinsam oder privat**. Ein gemeinsames Konto sehen alle mit Recht am Modul; ein privates nur die eingetragenen Personen – **auch Administratoren nicht**. Summen und Kennzahlen rechnen je Benutzer mit den Konten, die er sieht – *abgelöst durch die Mandanten, siehe Entscheid 10* | 2026-12-07 |
| 7 | Wechselkurse sind die **Referenzkurse der Europäischen Zentralbank** (täglich, Verlauf seit 1999). Fünfliber holt sie selbst, nur für die Leitwährung und die Währungen der Konten; mit `FUENFLIBER_OFFLINE=1` unterbleibt der Abruf | 2026-12-07 |
| 8 | In die Summen der Einnahmen und Ausgaben zählen Gehalt, sonstige Einnahme, Ausgabe und **Kredit** (Raten als Ausgabe, eine Auszahlung als Einnahme). Überträge und Geldanlagen bleiben draussen | 2026-12-07 |
| 9 | **Mandanten**: Eine Installation führt mehrere abgeschlossene Haushaltsbücher. Benutzer werden Mandanten zugeteilt und haben ihre Rechte je Mandant; Kategorien und Regeln gehören je einem Mandanten. Der Mandant, in dem jemand arbeitet, hängt an der Anmeldung, nicht an der Adresse | 2026-12-13 |
| 10 | Was nur einzelne Personen sehen sollen, ist ein **eigener Mandant**, kein «privates» Konto mehr. Ein **Administrator des Systems sieht alles** – jeden Mandanten, auch den einer einzelnen Person | 2026-12-13 |

### Was die Trennung der Mandanten leistet – und was nicht

Was einem Mandanten gehört, zeigt Fünfliber nur denen, die in ihm arbeiten: nicht in Listen, nicht in Summen, nicht
in der Suche. Wer etwas für sich allein führen will, bekommt einen eigenen Mandanten («Anna privat»). Das ist ein
Schutz **in der Oberfläche**, keine Verschlüsselung:

- Ein Administrator des Systems arbeitet in jedem Mandanten und sieht alles (Entscheid 10).
- Wer auf dem Server die Datenbank-Datei oder die Sicherung lesen kann, sieht ebenfalls alles.
- Ein Administrator kann das Passwort einer Person neu setzen und sich als sie anmelden. Die Person merkt es daran,
  dass ihr altes Passwort nicht mehr gilt.
- Ein Mandant-Admin entscheidet, wer in seinem Mandanten arbeitet.

Bis Fassung 0.31 konnte ein einzelnes Konto oder Depot «privat» sein (Entscheid 6): Nur die eingetragenen Personen
sahen es, auch Administratoren nicht. Der Datenbank-Schritt 26 macht daraus eigene Mandanten – je bisherigem
Mandanten und je Gruppe von Personen, die Privates teilten, einen:

- Mit einem Konto wandern seine Buchungen, Unterkonten, Importe, die Regeln, die nur für es galten, und die
  Sparziele und Kredite, die an ihm hängen; mit einem Depot seine Einträge und Auszüge.
- Der neue Mandant bekommt eine Kopie der Kategorien und der allgemeinen Regeln des alten – jede Buchung behält so
  ihre Einordnung – und dessen Leitwährung.
- Wer das Private allein sah, wird Mandant-Admin des neuen Mandanten; mehrere Personen bekommen dort die Rechte,
  die sie im alten hatten.
- Was danach über die Grenze zweier Mandanten zeigte, wird gelöst: das Hauptkonto eines Unterkontos, das
  Verrechnungskonto eines Depots. Ein Konto, auf dem für einen Kredit des alten Mandanten angespart wurde, zählt
  dort nicht mehr mit. Ein Übertrag zwischen einem privaten und einem gemeinsamen Konto bleibt ein Übertrag; seine
  Gegenbuchung liegt im anderen Mandanten, ihr Konto ist nur dort mit Namen zu sehen.

Anders als vorher sieht ein Administrator des Systems, was so entstanden ist. Wer etwas führt, das er nicht sehen
soll, nimmt es vor dem Update auf 0.32 aus der Installation.

## 4. Aufbau

- **Ein Programm, eine Datenbank.** SQLite-Datei im Datenordner (`/var/lib/fuenfliber`), daneben die abgelegten
  Dokumente. Das macht Sicherung und Umzug einfach und läuft auf einem Raspberry Pi.
- **Nur Bibliotheken ohne eigenen Maschinencode**, wo es geht – damit die Installation auf x64 und ARM gleich läuft.
- **Seiten vom Server**, wenig eigenes JavaScript, keine fremden Skripte.
- **Module** stehen in `app/modules.py`. Jede Seite prüft das Recht des Benutzers am Modul; Schreibwege verlangen
  das Recht «schreiben».
- **Sprachen** liegen als Dateien in `app/locale/`. Ein Test prüft, dass keine Sprache einen Text auslässt.
- **Geldbeträge** werden als ganze Zahlen in der kleinsten Einheit gespeichert (Rappen, Cent), nie als Kommazahl.
- **Buchungen** tragen eine Art (Ausgabe, Gehalt, sonstige Einnahme, Übertrag, Kredit, Geldanlage) und eine
  Kategorie aus zwei Ebenen (Gruppe und Kategorie). Die Vorgabe-Kategorien entstehen bei der Installation in deren
  Sprache und gehören danach den Benutzern.
- **Kategorien pflegen:** Gruppen lassen sich mit der Maus in eine andere Reihenfolge ziehen, Kategorien an einen
  anderen Platz – auch in eine andere Gruppe; der Stift öffnet Name und Gruppe (so geht das Umhängen auch ohne
  Maus). Gruppen bleiben Gruppen. Buchungen und Regeln hängen an der Kategorie selbst und folgen von selbst. Das
  Budget führt Gruppen und Zeilen mit Namen; darum wird es nachgezogen, in allen Jahren: Eine umbenannte Gruppe
  heisst auch als Gruppe der Budgetzeilen so; eine umbenannte Kategorie benennt die Zeilen um, die an ihr hängen
  und wie sie hiessen; wechselt sie die Gruppe, wechseln diese Zeilen mit, soweit sie in der alten standen.
- **Änderungen an der Datenbank** kommen als neuer Schritt ans Ende der Liste in `app/db.py`; bestehende Schritte
  ändern sich nie.

### Mandanten

Ein Mandant ist ein abgeschlossenes Haushaltsbuch: eine Familie, eine einzelne Person, ein Verein. Ihm gehören
Konten, Kategorien, Regeln, Budgets, Sparziele, Kredite, Depots, Steuerjahre, Importe und seine Einstellungen
(Leitwährung, Steuer-Kategorie, Reihenfolge der Blöcke im Budget). Gemeinsam für alle bleiben, was nichts über einen
Haushalt sagt oder dem Benutzer gehört: Titel und ihre Kurse, Wechselkurse, die Liste der Kontoarten, die
Beobachtungsliste eines Benutzers, die Einstellungen von Sicherung und Sprachmodell.

**Daten.** Die Tabellen, die einem Mandanten gehören, tragen seine Nummer (`tenant_id`): `accounts`, `categories`,
`rules`, `goals`, `loans`, `portfolios`, `imports`, `budget_years`, `budget_lines`, `budget_notes`, `tax_years`,
`tax_payments`, dazu `tenant_settings` und `user_rights`. Was an ihnen hängt – Buchungen am Konto, Einträge am
Depot, Zeilen eines Imports –, gehört über sie dazu und trägt keine eigene Nummer. Budget- und Steuerjahre haben
Mandant und Jahr als Schlüssel: Zwei Mandanten führen dasselbe Jahr unabhängig.

**Abfragen.** In welchem Mandanten gearbeitet wird, steht für die Dauer einer Anfrage fest (`db.tenant()`); SQL
nennt ihn als Funktion `tenant()`. Jede Abfrage auf eine der Tabellen oben trägt `tenant_id=tenant()` – oder die
Bedingung der Konten, Depots und Importe (`VISIBLE`), die sie enthält. Zwei Sicherungen fangen ein Vergessen auf:

- Ist kein Mandant gesetzt, scheitert die Abfrage – lieber ein Fehler als Daten eines anderen Mandanten. Ein
  Hintergrunddienst nennt den Mandanten ausdrücklich (`db.use_tenant`).
- Wer beim Anlegen einer Zeile den Mandanten vergisst, scheitert am Fremdschlüssel: Die Vorgabe der Spalte ist 0,
  und einen Mandanten 0 gibt es nicht.

`tests/test_mandanten.py` liest dazu den Quelltext und weist jede Anweisung ab, die den Mandanten nicht nennt; die
wenigen Abfragen, die mit Absicht über alle Mandanten gehen, stehen dort mit ihrem Grund. Daneben arbeiten die
Tests mit zwei gefüllten Mandanten und versuchen über die Grenze zu lesen und zu schreiben.

**Benutzer.** Ein Benutzer wird Mandanten zugeteilt (`tenant_users`) und hat dort seine Rechte je Modul
(`user_rights`); im einen kann er schreiben, im anderen nur lesen. Administratoren des Systems verwalten Benutzer
und Mandanten und arbeiten in allen. Ein Benutzer ohne Mandant kann sich anmelden, sieht aber nichts.

**Mandant-Admin.** Ein Mitglied mit der Rolle `admin` (`tenant_users.role`) darf in allen Modulen seines Mandanten
schreiben und verwaltet ihn unter «Mandant verwalten»: Mitglieder aufnehmen und herausnehmen, Rechte je Modul und
Rolle vergeben, Name und Leitwährung. Drei Dinge grenzen die Rolle ab:

- Sie gilt für genau den Mandanten, in dem sie vergeben ist. Wer in einem zweiten Mandanten einfaches Mitglied ist,
  verwaltet dort nichts; die Seite arbeitet immer mit dem Mandanten, in dem der Benutzer gerade arbeitet.
- Benutzerkonten gehören dem System: Anlegen, Passwort, Sperren und Löschen bleiben den Administratoren des Systems,
  ebenso Mandanten anlegen und löschen, Kontoarten, Sprachmodell und Sicherung. Ein Mandant-Admin nimmt nur auf, wer
  schon ein Konto hat – über den genauen Benutzernamen, denn eine Liste aller Benutzer der Installation sieht er
  nicht. (So kann er auch niemanden übernehmen, der noch in anderen Mandanten arbeitet: Das Passwort setzt er nicht.)
- Die eigene Zuteilung ändert niemand selbst – weder herabstufen noch sich herausnehmen. So bleibt ein Mandant
  nicht versehentlich ohne Verwaltung; im Notfall hilft ein Administrator des Systems.

Die Rechte je Modul bleiben gespeichert, solange jemand Mandant-Admin ist, und gelten wieder, sobald er die Rolle
abgibt.

**Wechsel.** Wer in mehreren Mandanten arbeitet, wählt oben neben dem Namen des Programms. Die Wahl gilt für die
Anmeldung – zwei Fenster desselben Browsers zeigen denselben Mandanten, zwei Geräte wechseln unabhängig. Nach dem
Wechsel steht der Benutzer auf der Startseite desselben Moduls, sofern er es dort sehen darf, sonst auf der
Übersicht: Eine einzelne Buchung oder ein Konto gibt es im anderen Mandanten nicht. Nach der nächsten Anmeldung
beginnt er dort, wo er zuletzt war.

**Neuer Mandant.** Er beginnt ohne Konten und ohne Mitglieder. Seine Kategorien sind die Vorgabe von Fünfliber, die
eines bestehenden Mandanten (samt den allgemeinen Regeln, ohne Vorschläge und ohne die Regeln einzelner Konten) oder
keine. Gelöscht wird ein Mandant nur leer: Konten, Depots, Kredite, Sparziele, Importe, Budgets und Steuerjahre
räumt zuerst jemand in ihm weg.

**Was automatisch läuft, bleibt im Mandanten.** Regeln ordnen nur die Buchungen ihres Mandanten ein; ein Übertrag
wird nur zwischen zwei Konten desselben Mandanten erkannt (es sei denn, zwei Mandanten sind verbunden, siehe unten); das Sprachmodell bekommt die Kategorien des Mandanten,
für den es läuft. Der Eingangsordner ist einer für alle und kennt keinen Absender: Eine Datei geht an den
Mandanten, in dem ein gemeinsames Konto (oder Depot) ihre Kontonummer trägt, sonst wartet sie beim ältesten.

**Alle meine Mandanten.** Wer in mehreren Mandanten arbeitet, sieht auf der Übersicht eine Aufstellung: je Mandant
Konten, Depots, Schulden und das Vermögen netto – mit den Rechten, die er dort hat, und in der Leitwährung jenes
Mandanten –, darunter die Summe in der Leitwährung des Mandanten, in dem er gerade arbeitet, zum Kurs von heute.
Ein Klick auf einen Namen wechselt dorthin. Alle anderen Seiten zeigen weiter genau einen Mandanten.

**Überträge zwischen Mandanten.** Geld, das vom Konto der Familie auf ein Konto in «Anna privat» geht, ist in beiden
Haushaltsbüchern ein Übertrag, keine Ausgabe und keine Einnahme. Zwei Wege führen dahin:

- *Von Hand:* Beim Erfassen eines Übertrags stehen als Gegenkonto auch die Konten der anderen Mandanten zur Wahl,
  in denen der Benutzer im Haushaltsbuch schreiben darf. Die Gegenbuchung entsteht im anderen Mandanten.
- *Erkannt:* Zwei Mandanten lassen sich unter «Mandant verwalten» verbinden (`tenant_settings`, Schlüssel
  `transfer_tenants`, in beide Richtungen). Zwischen verbundenen Mandanten sucht die Erkennung der Überträge die
  Gegenbuchung auch im anderen; ein Konto im eigenen Mandanten geht vor. Verbinden kann nur, wer beide verwaltet;
  lösen kann jede Seite. Beim Verbinden wird auch unter den schon gebuchten Buchungen gesucht. Ohne Verbindung
  bleibt es dabei: Was automatisch läuft, bleibt im Mandanten.

Der Name eines Kontos geht nie über die Grenze: Die Gegenbuchung trägt ihn nicht als Gegenpartei, und die Seite
einer Buchung nennt Konto und Mandant der Gegenbuchung nur dem, der auch dort arbeitet; alle anderen lesen, dass
sie in einem anderen Mandanten liegt.

**Ein Konto in einen anderen Mandanten verschieben.** Ein Konto gehört immer genau einem Mandanten. Wer zwei
Mandanten verwaltet, verschiebt im Formular des Kontos ein Hauptkonto vom einen in den anderen
(`tenants.move_account`); ein Unterkonto geht nur mit seinem Hauptkonto.

- *Es wandern mit:* die Unterkonten, die Buchungen, die Importe und die Regeln, die nur für diese Konten gelten.
- *Kategorien:* Die Kategorien der Buchungen und Regeln werden im Ziel über ihren Namen gesucht (Gruppe und
  Kategorie, ohne Rücksicht auf Gross- und Kleinschreibung); was dort fehlt, wird angelegt. Die Kategorien des
  alten Mandanten bleiben, wie sie sind.
- *Überträge* bleiben Überträge; die Gegenbuchung liegt danach im anderen Mandanten. Wo als Gegenpartei nur der
  Name des anderen Kontos stand (so füllt ihn das Formular), bleibt sie leer.
- *Im alten Mandanten bleibt,* was mehr ist als das Konto, und verliert seine Verbindung dazu: Sparziele und
  Kredite am Konto, Kredite, für die darauf angespart wird, Depots mit dem Konto als Verrechnungskonto (samt dem
  Vermerk, welche Käufe schon übernommen sind) und Steuerzahlungen, die aus einer Buchung des Kontos stammen. Das
  Formular nennt vor dem Verschieben, wie viele es sind.

Zurückschieben geht auf demselben Weg; gelöste Verbindungen und geleerte Gegenparteien kommen dabei nicht wieder.
Budgetzeilen, allgemeine Regeln und die Einstellungen beider Mandanten bleiben unberührt: Was im alten Mandanten
über ein Stichwort Buchungen dieses Kontos fand, findet sie danach nicht mehr.

### Import von Bankdateien

- **Ablauf:** hochladen → prüfen → einlesen. Jede Datei wird gelesen und als Import festgehalten; gebucht wird erst
  auf «Einlesen». Das Konto findet Fünfliber über die IBAN; fehlt sie (CSV), wählt man es.
- **Formate:** camt.053, camt.052, camt.054 (Fassungen .001.02 bis .001.08 und neuer), MT940, MT942 (auch mit dem
  Feld :NS: der Raiffeisen und dem gegliederten Feld :86: deutscher Banken), CSV mit erkennbarer Kopfzeile.
  Sammelbuchungen in camt werden in ihre Einzelzahlungen zerlegt, wenn diese zusammen den Betrag ergeben.
- **Schon vorhanden** ist eine Zeile, wenn auf dem Konto eine eingelesene Buchung mit demselben Merkmal steht
  (Datum, Betrag, Text, Nummer der Bank) oder mit derselben Nummer der Bank und demselben Betrag. Bei mehreren
  gleichen Zeilen zählt die Anzahl: Zwei gleiche Parkgebühren in einer Datei werden beide gebucht.
- **Mögliche Dublette** ist eine Zeile mit demselben Betrag an einem nahen Tag (±3 Tage), wenn die vorhandene
  Buchung von Hand erfasst ist oder aus einem anderen Format stammt und einen ähnlichen Text hat. Sie bleibt
  draussen, bis man sie ankreuzt.
- **Grenze der Erkennung:** Steht dieselbe Buchung (gleicher Tag, Betrag, Text, ohne Nummer der Bank) in zwei
  Dateien, gilt sie beim zweiten Mal als vorhanden – auch wenn es in Wahrheit zwei Buchungen waren. Dafür gibt es
  «trotzdem einlesen», und bei Auszügen mit Saldo (MT940, camt.053) zeigt der Saldo-Vergleich die Lücke.
- **Zurücknehmen:** Ein eingelesener Import lässt sich zurücknehmen. Das löscht die Buchungen, die aus der Datei
  stammen (auch seither geänderte), und den Import selbst; das abgelegte Dokument bleibt, und die Datei lässt sich
  erneut einlesen. So wechselt man etwa von MT940 auf camt.053, ohne Buchungen doppelt zu haben.
- **Mehrere Buchungen löschen:** In der Buchungsliste lassen sich Buchungen ankreuzen (mit der Umschalttaste ein
  ganzer Bereich) oder, für ein einzelnes Konto, alle Treffer der Filter wählen. Eine Seite zeigt je Konto Anzahl,
  Zeitraum und Summe; gelöscht wird erst nach der Bestätigung dort und nur, wenn die Auswahl noch dieselbe ist.
  Beide Wege treffen nur Buchungen auf Konten, die der Benutzer sieht. Die Gegenbuchung eines Übertrags und der
  Anfangssaldo des Kontos bleiben stehen.
- **Auszüge als PDF** haben keine Norm: Jeder Herausgeber hat seinen eigenen Leser. Gebaut sind Swisscard und
  Cornèrcard/BonusCard (Kreditkarten) und Yuh (Kontoauszug, je Währung ein Abschnitt und ein eigener Import). Der
  Text kommt aus dem PDF; ein Scan braucht vorher eine Texterkennung. Auszüge, die nur gegen Ändern gesperrt sind
  (verschlüsselt, aber ohne Passwort zu öffnen), werden gelesen; solche mit Passwort nicht. Wo der Auszug Summen nennt, prüft der Leser
  sie und meldet eine Abweichung. Auszüge von Cornèrcard bis 2025 führen neben Belastungen und Gutschriften eine
  dritte Spalte «Bonuspunkte»: Sie ist kein Betrag, sagt aber, auf welcher Seite er steht (ein Kauf bringt Punkte,
  eine Rückerstattung nimmt sie wieder). Wo Punkte fehlen, entscheidet die Spalte; weil langer Text den Betrag
  verschiebt, gilt am Ende die Verteilung, die zu den Summen des Auszugs passt. Raten aus «Buy Now Pay Later»
  zählen zum Auszug, in dem sie belastet werden, und sind immer Belastungen. Manche Buchungen stehen auf zwei
  Zeilen (eine QR-Rechnung, mit der Karte bezahlt; ein Zuschlag im Ausland): oben Datum und Text, der Betrag erst
  darunter – hinter der Gebühr, die zum Text gehört. Stehen zwei Zahlen am Zeilenende, ist die zweite die Punktzahl,
  ausser sie ist grösser als die erste und steht links der Punkte: Dann ist sie der Betrag. Bei Kreditkarten ist die Schuld ein negativer Saldo: Käufe mindern das
  Kartenkonto, die Zahlung der Rechnung hebt es. Ein Konto findet der Import auch über die Kartennummer oder
  Rechnungseinheit im Feld «IBAN oder Kartennummer»; teilen sich mehrere Konten eine IBAN (Yuh: eines je
  Währung), entscheidet die Währung.
- **Cornèrcard als Excel:** Der Export der Transaktionen (`.xls`, altes Excel-Format; gelesen mit dem Paket
  `xlrd`) hat ein Blatt mit Datum, Beschreibung, Karte, Währung, Betrag und Status. Käufe stehen dort mit Plus,
  Zahlungen mit Minus; fürs Kartenkonto dreht der Leser das Vorzeichen. Datum und Betrag stimmen mit dem Auszug als
  PDF überein. Es fehlen Saldo, Ort und die Angaben zur Fremdwährung; dafür nennt die Datei auch Buchungen, die
  noch auf keinem Auszug stehen. Reservationen (Status nicht «verarbeitet») fallen weg, mit Hinweis. Das Konto
  findet der Import über den Namen der Bank im Namen oder Institut des Kontos («Cornèr», «BonusCard»); ein
  Merkmal aus dem Inhalt der Zeile sorgt dafür, dass ein späterer Export nur die neuen Zeilen bucht. Kommt
  dieselbe Buchung aus PDF und Excel, gibt es die Rückfrage «mögliche Dublette» (gleicher Betrag, naher Tag).
- **Yuh als CSV:** Der Export «alle Aktivitäten» nennt Zahlungen, Währungswechsel, Sparprojekte, Käufe fürs Depot
  und Bonuspunkte in einer Liste, für alle Währungen zusammen. Der Leser macht daraus je Währung einen Auszug und
  fürs Sparguthaben einen eigenen. Ein Währungswechsel wird zu zwei Buchungen der Art «Übertrag» (Abgang in der
  einen, Eingang in der anderen Währung; die Gebühr steckt im Kurs). Sparprojekte notiert Yuh aus Sicht des
  Projekts – fürs Zahlungskonto dreht der Leser das Vorzeichen und bucht die Gegenseite aufs Sparguthaben, beide
  verbunden als Übertrag. Käufe und Verkäufe werden «Geldanlage», mit Titel, Stückzahl und Kurs im Text. Bonuspunkte fallen weg, Bruchteile von Währungen ohne Rappen (Yen) werden
  gerundet. Was die Datei nicht hat: Saldo, Kontonummer, Nummer je Buchung. Die Käufe übernimmt das Modul Depots
  über das Verrechnungskonto (siehe dort).
  - Das Konto findet der Import über den Namen: das eine Hauptkonto, das «Yuh» im Namen oder als Institut trägt,
    samt seinen Unterkonten; die Währung muss stimmen, das Sparguthaben geht aufs Unterkonto der Art «Sparkonto».
  - Statt der Nummer der Bank dient ein Merkmal aus dem Inhalt der Zeile (bei gleichen Zeilen am selben Tag zählt
    die Reihenfolge). Jeder neue Export enthält die alten Zeilen wieder; am Merkmal gelten sie als vorhanden.
  - Auszug als PDF und Export als CSV schreiben dieselbe Buchung mit anderem Text und oft anderem Datum. Zwischen
    zwei Formaten derselben Bank reichen darum Betrag und naher Tag für die Rückfrage «mögliche Dublette».
  - Weil der Saldo fehlt: nach dem Einlesen den Stand mit der Bank vergleichen und beim Konto «Saldo abgleichen».
- **Art aus der Datei:** Nennt eine Datei die Art eindeutig (Übertrag zwischen den eigenen Währungen, Kauf fürs
  Depot), wird die Buchung gleich so angelegt und zählt nicht zu den offenen; alles andere ordnet die Automatik ein.
- **Eingangsordner und SMB-Freigabe:** `deploy/install-smb.sh` richtet die Freigabe «fuenfliber» ein (Samba,
  eigener Benutzer nur für die Freigabe). Was dort abgelegt wird, liest Fünfliber innert einer Minute ein und
  entfernt es aus der Freigabe. Passt das Konto und ist nichts zu entscheiden, wird gleich gebucht; sonst bleibt
  der Auszug «zu prüfen». Unlesbares landet im Unterordner «fehler», mit dem Grund daneben. Der Eingang hat keinen
  Absender: Eine Datei geht an den Mandanten, dessen Konto ihre Kontonummer trägt; was ohne Konto bleibt, wartet
  beim ältesten Mandanten und ist dort für alle mit Recht am Import zu sehen.
- **Art und Kategorie:** Eingelesene Buchungen sind zunächst «Ausgabe» oder «Sonstige Einnahme», ohne Kategorie;
  danach greift die automatische Einordnung.
- **Ablage:** Das Dokument liegt nach dem Einlesen unter `dokumente/konto-<Nr>/<Jahr>/`. Einen Import und sein
  Dokument sieht, wer das Konto sieht.

### Automatische Einordnung

- **Reihenfolge** nach jedem Import: Überträge erkennen, Regeln anwenden; was dann noch offen ist, kann ans
  Sprachmodell gehen. Was ein Benutzer selbst eingeordnet oder durch Speichern bestätigt hat, fasst die Automatik
  nie mehr an.
- **Regeln** hängen an der Gegenpartei (ohne Gegenpartei am Buchungstext). Verglichen wird ohne Gross- und
  Kleinschreibung, Ziffern und Satzzeichen: «Coop-3333 Aarau» und «coop aarau» sind dasselbe. Eine Regel trifft
  «genau» oder wenn Gegenpartei oder Text das Stichwort als ganzes Wort «enthält». Vorrang: von Hand vor gelernt
  vor Sprachmodell, genau vor enthält, länger vor kürzer.
- **Lernen:** Ändert ein Benutzer Art oder Kategorie einer Buchung, entsteht daraus eine Regel für diese
  Gegenpartei, und gleichartige Buchungen ohne eigene Bestätigung werden gleich mit eingeordnet.
- **Überträge:** Zwei Buchungen auf verschiedenen eigenen Konten mit demselben Betrag in Gegenrichtung, derselben
  Währung und höchstens drei Tagen Abstand werden als Übertrag verbunden – der Dauerauftrag aufs Sparkonto wie die
  Zahlung der Kreditkartenrechnung. Das kann zwei Buchungen treffen, die nur zufällig zusammenpassen; gibt man
  einer Seite eine andere Art, löst sich die Verbindung und bleibt gelöst. Überträge zwischen Konten in
  verschiedenen Währungen erkennt Fünfliber nicht.
- **Sprachmodell** (wählbar: Claude-API, eigener Dienst mit OpenAI-kompatibler Schnittstelle, oder aus): Gefragt
  wird nur nach Gegenparteien ohne Regel und jede nur einmal – die Antwort wird zur Regel oder, mit «Antworten
  erst als Vorschlag zeigen» (die Vorgabe), zu einem Vorschlag. Hinaus gehen je
  Gegenpartei eine Beispiel-Buchung mit Gegenpartei, Buchungstext (lange Ziffernfolgen unkenntlich), Richtung und
  gerundetem Betrag, dazu die Liste der Kategorien; keine Kontonummern, Salden oder Namen von Konten und
  Benutzern. Das gilt für jeden Mandanten: Wer ein Sprachmodell einschaltet, schickt die Gegenparteien aller
  hinaus. Der Schlüssel der API liegt im Datenordner, nicht in der Datenbank und nicht in der Sicherung.
- **Vorschläge:** Ein Vorschlag gilt nicht, bis ihn jemand übernimmt; bis dahin bleibt die Buchung ohne
  Einordnung. Die Seite «Einordnung» zeigt die offenen Vorschläge mit einer Beispiel-Buchung und der Zahl der
  Buchungen, die sie träfen – die mit den meisten zuerst. Art und Kategorie lassen sich vor dem Übernehmen
  ändern (dann gilt die Regel als von Hand). Ein verworfener Vorschlag bleibt als Merkzettel stehen: Er ordnet
  nichts ein, und das Modell fragt nicht noch einmal danach, bis man die verworfenen vergessen lässt. Eine
  Korrektur an der Buchung selbst ersetzt den Vorschlag durch die gelernte Regel.
- **Modell auf dem eigenen Rechner:** `deploy/install-llm.sh` richtet Ollama (festgeschriebene Fassung mit
  Prüfsumme, nur lokal erreichbar) und ein Modell mit 4 Milliarden Parametern ein. Gemessen am 2026-12-08 auf
  einem Xeon E-2468 ohne Grafikkarte, mit Fünflibers Auftrag und 40 erfundenen Buchungen in einem Stapel:
  Qwen 3.5 in 106 Sekunden, 29 Kategorien genau, 6 nur in der richtigen Gruppe, 1 offen gelassen, 4 falsch, Art
  37 von 40 richtig; Gemma 3 in 100 Sekunden, 20 genau, 8 nur Gruppe, 11 falsch. Mehr als 6 Threads bringen
  nichts (rund 14 Token je Sekunde, begrenzt vom Arbeitsspeicher); mehr Threads als Prozessoren – in einem
  Container die Regel, wenn man nichts einstellt – bringen das Modell zum Stillstand. Modelle, die vor der
  Antwort «nachdenken», werden ohne das gefragt (`reasoning_effort: none`): Mit Nachdenken brauchte Qwen 3.5
  fast fünf Minuten für 10 Buchungen.
- **Regeln nur für ein Konto:** Aus der Zeit der privaten Konten können Regeln stammen, die nur für ein Konto
  gelten; sie bleiben, neue entstehen so nicht mehr.

### Budget, Sparziele und Steuern

Die drei Module greifen ineinander, wie in einer Jahresplanung auf einem Tabellenblatt: Das Budget holt die
Sparraten aus den Sparzielen und die Steuerrückstellung aus den Steuern.

- **Budget:** je Jahr Zeilen in sechs Blöcken – Einnahmen, Steuern, Rückstellungen und Sparen, feste Ausgaben
  monatlich, variable Ausgaben und feste Ausgaben unregelmässig – mit Rhythmus, Zahlart und einem Betrag je Monat.
  Der Saldo ist Einnahmen minus Steuern, Rückstellungen und Sparen, monatliche und variable Ausgaben; die
  unregelmässigen zahlt der Topf. Darum stehen sie nicht im Raster, sondern mit ihren Zeilen im Abschnitt des
  Rückstellungstopfs, zwischen Einlage und Stand.
- **Rechnung des Saldos:** Über dem Raster zeigt eine Treppe aus Balken, wie der Saldo nach Plan entsteht: die
  Einnahmen, je Block ein Abzug, am Ende was bleibt – mit der Summe des Jahres und dem Durchschnitt je Monat. Die
  Zeile «Saldo nach Plan» ist im Raster farbig hervorgehoben.
- **Ist:** Eine Buchung zählt für höchstens eine Zeile – zuerst für eine mit passendem Stichwort, sonst für die
  erste mit ihrer Kategorie. Das Stichwort darf wie beim Kredit eine Referenz- oder Vertragsnummer sein (Ziffern
  bleiben, Leerzeichen zählen nicht); dasselbe gilt für das Stichwort eines Sparziels. Was keine Zeile trifft, erscheint als «ohne Budgetzeile». Gerechnet wird in der
  Leitwährung, mit den Konten, die der Benutzer sieht.
- **Rückstellungstopf:** monatlich ein Zwölftel der unregelmässigen Jahresausgaben (auf 100 aufgerundet), oder so
  viel, dass der Topf in keinem Monat ins Minus fällt, oder ein eigener Betrag. Die Seite zeigt den Stand Monat
  für Monat und warnt, wenn er nicht reicht. Die Tabelle des Topfs hat dieselben Spalten in derselben Breite wie
  das Raster darüber; in der Spalte «Jahr» stehen die Summen, beim Stand der Stand am Jahresende.
- **Bedienung des Rasters:** Blöcke und Gruppen lassen sich zuklappen (eine Gruppe zeigt dann wie immer ihre
  Summe je Monat); was zu ist, merkt sich der Browser, für alle Jahre gleich. Wer schreiben darf, hat vor jeder
  eigenen Zeile zwei Symbole: bearbeiten und – nach Rückfrage – löschen. Zeilen, die von selbst entstehen
  (Kredite, Rückstellung, Sparziele, Steuern), haben keine.
- **Verschieben mit der Maus:** Wer schreiben darf, zieht eine eigene Zeile an einen anderen Platz – innerhalb
  ihrer Gruppe, in eine andere Gruppe oder in einen anderen Block, auch zu den unregelmässigen beim Topf und
  zurück. Die Beträge wandern mit; was der Block für den Saldo bedeutet, gilt ab dann für die Zeile. Ebenso
  lassen sich die fünf Blöcke des Rasters in eine andere Reihenfolge ziehen; sie gilt für alle Jahre und alle
  Benutzer (Einstellung `budget_blocks`). Zeilen ohne Gruppe stehen in ihrem Block immer zuerst, die Gruppen
  folgen nach dem Alphabet.
- **Kredite im Raster:** Die Zeilen, die aus den Krediten kommen, stehen in ihrem Block in der Gruppe «Kredite».
  Eine eigene Zeile darf in dieselbe Gruppe.
- **Durchschnitt:** Beide Tabellen haben rechts von «Jahr» die Spalte «Ø Monat» – die Spalte «Jahr» durch zwölf,
  beim Stand des Topfs der Durchschnitt der zwölf Stände.
- **Anmerkungen:** Beide Tabellen haben als letzte Spalte «Anmerkungen» – ein Text je Zeile, auch für Summen- und
  Saldozeilen. Dazu kann jedes Monatsfeld eine Anmerkung tragen, wie in einer Tabellenkalkulation: Eine markierte
  Ecke zeigt sie an, der Text erscheint beim Darüberfahren, ein Klick öffnet sie mit Verfasser und Zeit der letzten
  Änderung. Wer schreiben darf, öffnet das Fenster mit einem Klick in die Spalte «Anmerkungen» oder einem
  Doppelklick auf ein Monatsfeld und wechselt darin zwischen der Zeile und ihren Monaten. Unter dem Raster und
  unter dem Rückstellungstopf steht je ein Feld für Notizen. Alles gilt je Jahr (Tabelle `budget_notes`: Jahr,
  Schlüssel der Zeile, Monat 0 bis 12). Beim Übernehmen in ein anderes Jahr wandert die Anmerkung zur Zeile mit,
  die zu einzelnen Monaten und die Notizen nicht. Lesen darf, wer das Budget lesen darf.
- **Gruppe einer Zeile:** Das Formular bietet die Gruppe als Auswahl an: die Gruppen des Haushaltsbuchs (oberste
  Ebene der Kategorien) und daneben, was es bisher nur im Budget des Jahres gibt. Über «+» entsteht eine neue
  Gruppe; wer im Haushaltsbuch schreiben darf, legt sie auf Wunsch gleich auch dort an. Gespeichert ist der Name
  der Gruppe, nicht ein Verweis: Wird die Gruppe im Haushaltsbuch umbenannt, bleibt die Zeile bei ihrem Namen.
- **Ein Jahr löschen:** Das Budget eines Jahres lässt sich als Ganzes löschen – seine Zeilen mit den Beträgen und
  die Einstellungen des Topfs. Buchungen, Kredite, Sparziele und Steuern bleiben.
- **Sparziele im Budget:** Jedes Sparziel sagt, ob es im Budget berücksichtigt wird (`goals.in_budget`, Schritt 24,
  Vorgabe ja). Nur dann zählt seine Rate in der Zeile «Sparziele» des Budgets. Der Bereich heisst im Menü
  «Sparziele» (früher «Planung»; die Adresse `/planung` bleibt).
- **Kachel Budget:** Die Übersicht zeigt Soll und Ist des laufenden Monats. Gibt es fürs laufende Jahr kein
  Budget, zeigt sie das nächste Jahr, das eines hat (sonst das letzte), mit dem Saldo des ganzen Jahres.
- **Sparziele:** Betrag, Start und Fälligkeit; die Rate verteilt, was fehlt, auf die Monate vom Start bis zur
  Fälligkeit, beide mitgezählt. Der Stand folgt den Buchungen auf dem gewählten Sparkonto – mit Stichwort nur den
  passenden; teilen sich Ziele ohne Stichwort ein Konto, wird das früher fällige zuerst gefüllt.
- **Steuern:** je Steuerjahr und Ebene (Bund; Kanton und Gemeinde) die erwartete Steuer, die Zahlungen und was
  offen ist. Erwartet ist die definitive Veranlagung, sonst die eigene Schätzung, sonst eine Hochrechnung: die
  letzte definitive Steuer im Verhältnis des Einkommens. **Das ist eine Faustregel, keine Berechnung nach Tarif.**
  Zahlungen kommen aus den Buchungen der Steuer-Kategorie; Fünfliber schlägt Steuerjahr, Ebene und Art aus dem
  Buchungstext vor, übernommen wird von Hand. Zurückzulegen ist das Offene, verteilt bis zur Fälligkeit.

### Kredite

Ein Kredit ist ein Eintrag mit Art (Kredit, Hypothek, Leasing, Privatdarlehen, Sonstiges), Kredithöhe, Beginn,
Zinssatz und Rate – kein Konto. Das Guthaben auf den Konten bleibt darum ohne Schulden gerechnet; die Restschuld
steht in ihrem eigenen Modul und auf der Übersicht.

- **Stand aus den Buchungen:** Als Zahlung zählt jeder Ausgang seit dem Beginn, der das Stichwort des Kredits in
  Gegenpartei oder Buchungstext trägt – auf dem gewählten Konto oder, ohne Konto, auf allen Konten, die der
  Benutzer sieht. Als Stichwort geht auch die Referenz- oder Vertragsnummer, wie sie camt.053 mitliefert:
  Enthält das Stichwort Ziffern, spielen Leerzeichen und Satzzeichen keine Rolle, und die Nummer darf ein Stück
  einer längeren sein. Ohne Stichwort gilt, was als «schon getilgt» eingetragen ist. Fremdwährung wird zum Tageskurs
  in die Leitwährung gerechnet.
  Liegen Buchungen mit dem Stichwort vor dem Beginn, weist die Seite des Kredits darauf hin (Anzahl und erstes Datum):
  Sie zählen nicht, und meist ist dann der Beginn zu spät eingetragen.
- **Zins und Tilgung:** Der Zins läuft nach Tagen auf der Restschuld auf, nach der Bankmethode 30/360 (jeder
  Monat 30 Tage). Eine Zahlung begleicht zuerst den aufgelaufenen Zins, der Rest tilgt. Deckt sie den Zins nicht,
  wird der Rest vorgetragen; die Restschuld wächst nicht. Dieselbe Rechnung passt für den Ratenkredit, für die
  Hypothek (die Rate deckt nur den Zins) und – mit Zinssatz null – für Leasing und zinslose Darlehen, bei denen
  als Kredithöhe die Summe aller Raten gilt. **Die Aufteilung ist gerechnet, nicht von der Bank gelesen;** sie
  kann um kleine Beträge abweichen.
- **Voraussichtliches Ende:** aus Restschuld, Zinssatz und Monatsrate; deckt die Rate den Zins nicht, sagt die
  Seite das.
- **Sichtbarkeit:** Ein Kredit gehört seinem Mandanten und allen dort mit Recht auf das Modul. Angerechnet werden
  die Zahlungen auf den Konten dieses Mandanten.
- **Zwei Bereiche, eigene Reihenfolge:** Die Seite zeigt aktive und abgeschlossene Kredite in je einem
  aufklappbaren Bereich (der Browser merkt sich, was offen war). Innerhalb eines Bereichs lassen sich die Kacheln
  ziehen oder mit Pfeilen verschieben; die Reihenfolge steht in der Datenbank (`loans.sort`, Schritt 20) und gilt
  für alle. Getauscht werden nur die Plätze der verschobenen Kredite: Was jemand nicht sieht, bleibt, wo es ist.
- **Raten im Budget:** Die Rate jedes aktiven Kredits steht von selbst als Zeile im Block «feste Ausgaben» des
  Budgets – in jedem Monat, in dem der Kredit läuft (ab Beginn bis zum vereinbarten Ende, sonst bis er mit dieser
  Rate abbezahlt wäre). Ist ist, was der Kredit sich aus den Buchungen holt; diese Buchungen zählen dann nicht
  noch einmal als «ohne Budget» oder in einer Zeile nach Kategorie. Führt eine eigene Budgetzeile des Jahres
  dasselbe Stichwort wie der Kredit, bleibt sie, und die automatische Zeile entfällt.
- **Fälligkeit:** Rate oder Zins sind monatlich, viertel-, halbjährlich oder jährlich fällig, ab einem ersten
  Monat im Jahr (`loans.rhythm`, `first_month`, Schritt 21). Das Ende aus der Rate rechnet mit diesem Rhythmus.
  Im Budget ist eine monatliche Rate eine feste Ausgabe; eine seltenere steht im Block der unregelmässigen
  Ausgaben und fliesst damit in den Rückstellungstopf: ein Zwölftel im Monat zurücklegen, damit die Zahlung
  bezahlt werden kann, wenn sie fällig ist.
- **Zins und Rückzahlung getrennt** (`loans.mode = 'separate'`, die indirekte Amortisation einer Hypothek):
  Vom Konto der Zahlungen geht nur der Zins ab, die Schuld bleibt stehen. Jede Zahlung ist darum ganz Zins, und
  ein Ende aus der Rate gibt es nicht. Ohne eingetragenen Betrag gilt als Zins je Fälligkeit, was Restschuld und
  Zinssatz für die Periode ergeben. Für die Rückzahlung wird auf anderen Konten angespart, etwa Vorsorgekonten
  (`loan_savings`); ihr ganzes Guthaben steht dem Kredit als «angespart» gegenüber, mindert die Restschuld aber
  nicht – auch im Vermögen zählt beides für sich. Gezählt wird nur, was der Benutzer sieht; ein Konto, das er
  nicht sieht, bleibt beim Speichern verbunden. Der Sparbetrag mit eigenem Rhythmus kommt als Zeile in den
  Block «Sparen» des Budgets; Ist sind die Eingänge auf diesen Konten.
- **Teilhypotheken** (`loan_parts`, Schritt 22): Eine Hypothek kann aus mehreren Teilen bestehen, jeder mit
  eigenem Betrag, Zinssatz und eigener Laufzeit von–bis. Ein Teil zählt von seinem Beginn bis zu seinem Ende,
  beide Tage mitgezählt; ohne Beginn seit dem Beginn der Hypothek, ohne Ende ohne Ende. Kredithöhe ist die Summe
  der Teile, die heute laufen, der Zinssatz ihr gewichteter Schnitt; beides lässt sich nicht mehr von Hand
  setzen. Der Zins wird je Teil für die Tage seiner Laufzeit gerechnet (30/360), gerundet und zusammengezählt –
  für den Zins je Fälligkeit, die Zeile im Budget (je Periode, darum nicht in jedem Monat gleich) und die Teilung
  in Zins und Tilgung. Zahlungen, Tilgung und Restschuld gelten der Hypothek als Ganzes: Jeder laufende Teil
  trägt die Restschuld im Verhältnis seiner Höhe. Eine Verlängerung ist ein neuer Teil mit Beginn am Tag nach
  dem Ende des alten; so bleibt der frühere Satz für die Vergangenheit stehen, und ein schon vereinbarter
  künftiger Satz zählt im Budget ab seinem Beginn. Ist ein Teil abgelaufen, ohne dass seither ein neuer begonnen
  hat, warnen Kachel und Detailseite. Läuft gar kein Teil, gilt der nächste oder der letzte Stand als Kredithöhe,
  damit aus der Hypothek keine ohne Schuld wird. Das Ende aus der Rate rechnet mit dem heutigen Schnitt. Teile
  gibt es nur bei der Art Hypothek.

### Sicherung und Wiederherstellung

- **Was gesichert wird:** ein in sich stimmiger Stand der Datenbank (Benutzer, Rechte, Konten, Buchungen,
  Einstellungen), die abgelegten Dokumente und eine Kopie der Einstellungsdatei `/etc/fuenfliber.env`.
- **Was nie ins Archiv geht:** die Einstellungen der Sicherung selbst – Adresse des Repositorys, Passphrase,
  SSH-Schlüssel. Sie liegen im Ordner `sicherung` des Datenordners. Zum Wiederherstellen auf einem neuen Rechner
  braucht es darum die Adresse und die Passphrase von aussen (Seite «Sicherung», Abschnitt «Für den Notfall»).
- **Wie:** Borg, verschlüsselt (repokey-blake2), über SSH mit einem eigenen Schlüssel der Installation. Verbunden
  wird nur mit einem Rechner, dessen Schlüssel ein Administrator bestätigt hat. Täglich ab der eingestellten
  Stunde; alte Archive werden nach Tagen, Wochen und Monaten ausgedünnt.
- **Was als gelungen gilt:** nur ein Borg, das sauber fertig wird. Ein Fehler oder ein von aussen beendetes Borg
  gilt als misslungen und steht mit dem Grund im Verlauf. Nach zwei Tagen ohne gelungene Sicherung warnt die
  Übersicht – auch wenn noch nie eine gelungen ist.
- **Wiederherstellen:** Ein Administrator wählt ein Archiv und bestätigt mit seinem Passwort. Datenbank und
  Dokumente werden ersetzt; der bisherige Stand bleibt als Kopie im Ordner `sicherung`. Eine ältere Sicherung wird
  auf den heutigen Stand der Tabellen gehoben, eine aus einer neueren Fassung abgewiesen. Die Einstellungsdatei
  aus der Sicherung liegt danach zum Nachsehen bereit; `/etc` schreibt der Dienst nicht.
- **Auf einem neuen Rechner:** Fünfliber installieren, als Administrator anmelden, unter «Sicherung» Adresse und
  Passphrase eintragen, den neuen SSH-Schlüssel auf dem Borg-Server eintragen, Server bestätigen, Archive
  anzeigen, wiederherstellen.
- **Wer das darf:** nur Administratoren. Wer wiederherstellen kann oder die Passphrase kennt, kann alles lesen –
  jeden Mandanten.

### Depots

Der Code des Programms «Musterdepot» ist als Modul übernommen (Kursabruf, Aufträge, Grafiken) und um echte Depots
ergänzt. Beide Arten teilen Titel, Kurse und Seiten.

- **Echtes Depot:** bildet ab, was bei der Bank liegt. Käufe, Verkäufe und Dividenden trägt man mit Datum und den
  Zahlen der Abrechnung ein (Stück, Kurs, Wechselkurs, Gebühr, Steuer). Es führt kein Bargeld – das Geld dazu
  liegt auf einem Konto im Haushaltsbuch, die Buchung dort trägt die Art «Geldanlage».
- **Musterdepot:** ein Spiel mit Spielgeld. Aufträge (bestens, Limit, Stop) werden zum zuletzt geholten Kurs
  ausgeführt, Gebühren nach der Regel des Depots gerechnet; Öffnungszeiten der Börsen bleiben unbeachtet. Einträge
  mit Datum gehen auch hier, etwa um ein echtes Depot nachzubauen.
- **Der Bestand folgt aus den Einträgen.** Nach jeder Änderung rechnet Fünfliber Bestand, Einstand, Gewinn der
  Verkäufe und Bargeld der Reihe nach neu. Der Einstand ist der Durchschnitt der Käufe; ein Verkauf nimmt seinen
  Anteil mit. Darum lässt sich ein Eintrag von Hand löschen und neu erfassen – solange der Rest aufgeht (nie mehr
  verkauft als vorhanden, im Musterdepot nie Bargeld im Minus). Ausgeführte Aufträge bleiben.
- **Bewertung:** Wert = Stück × letzter Kurs × Wechselkurs (im Musterdepot plus Bargeld). Gewinn gesamt = Wert
  minus eingesetztes Geld = offener Kursgewinn + Gewinn der Verkäufe + Dividenden. «Heute» ist die Kursbewegung
  der Titel seit dem Vortag. Fehlt ein Kurs oder Wechselkurs, sagt die Seite, dass der Wert unvollständig ist.
- **Verlauf:** Die Grafik wird nicht mitgeschrieben, sondern gerechnet – aus Einträgen, Kursverlauf der Titel und
  den Wechselkursen der EZB. Ein Kauf von vor drei Jahren zeigt darum sofort drei Jahre Verlauf.
- **Kurse:** Aktien, ETFs und Fonds von Yahoo Finance, Kryptowährungen von CoinGecko (in US-Dollar). Beides sind
  frei zugängliche Schnittstellen ohne Zusage; fällt eine aus, bleibt der letzte Kurs stehen und der Titel trägt
  einen Hinweis. Für alles andere gibt es Titel mit Kurs von Hand. Ein Hintergrunddienst holt alle fünf Minuten
  die Kurse der Titel in Depots, offenen Aufträgen und Beobachtungslisten und prüft die offenen Aufträge.
  **Wechselkurse** kommen wie überall von der EZB (Tageskurse), nicht von den Kursquellen.
- **Sichtbarkeit:** Ein Depot gehört seinem Mandanten. Die Liste der Titel zeigt nur, was in dessen Depots liegt,
  auf der eigenen Beobachtungsliste steht oder noch von niemandem gebraucht wird. Der Kurs eines Titels selbst
  ist für alle derselbe.
- **Verrechnungskonto:** Ein echtes Depot kann ein Konto des Haushaltsbuchs als Verrechnungskonto tragen – das
  Hauptkonto, von dem die Käufe abgehen, samt seinen Unterkonten (Schritt 19 der Datenbank). Buchungen der Art
  «Geldanlage» auf diesem Konto warten dann beim Depot unter «Käufe aus dem Konto».
  - Nennt die Bankdatei Titel, Stückzahl und Kurs (der Export von Yuh schreibt sie in den Buchungstext), wird
    daraus auf einen Klick ein Kauf oder Verkauf im Depot, mit dem Datum der Buchung. Die Gebühr ist, was über
    Stückzahl mal Kurs hinaus vom Konto abging. Ging das Geld in einer anderen Währung ab als der des Depots
    (Bitcoin aus dem Dollar-Unterkonto), gilt der Wechselkurs des Tages; fehlt er, wird nichts gebucht.
  - Den Titel schlägt Fünfliber aus der Kennung der Bank vor: Börsenkürzel wie «MUSTER SW Equity» werden zur
    Notierung bei Yahoo (MUSTER.SW), bekannte Kryptowährungen zu ihrer Kennung bei CoinGecko. Zur Wahl stehen
    daneben die vorhandenen Titel und «Kurs von Hand» mit dem Kurs der Abrechnung. Die Zuordnung merkt sich
    Fünfliber je Kennung (`asset_links`); beim nächsten Export genügt der Klick.
  - Geldanlagen ohne Einzelheiten (von Hand erfasst, aus einem Auszug als PDF) stehen in einer zweiten Liste: im
    Depot von Hand erfassen und abhaken – oder abhaken, was nicht ins Depot gehört.
  - Am Konto ändert die Übernahme nichts. Die Verbindung steht in `cash_trades`: Wird der Eintrag im Depot
    gelöscht, wartet die Buchung wieder; wird die Buchung gelöscht, bleibt der Eintrag im Depot.
  - Die Liste zeigt Buchungen des Kontos. Sie sieht nur, wer das Konto sieht und das Haushaltsbuch lesen darf;
    alle anderen erfahren beim Depot nichts vom Verrechnungskonto und können es nicht aus Versehen lösen.
  - Nicht dabei: Dividenden (die Datei nennt den Titel nur im Text) und Bonuspunkte.
- **Depotauszug der Bank (SWIFT MT571):** Ein Auszug nennt den Bestand an einem Stichtag – Titel, Stückzahl,
  Kurs, Wert –, aber keine Käufe und Verkäufe. Fünfliber vergleicht ihn mit dem Bestand des echten Depots am selben
  Tag und schlägt für jeden Unterschied einen Eintrag vor: einen Kauf oder Verkauf der fehlenden Stück zum Kurs des
  Auszugs. Gebucht wird, was der Benutzer ankreuzt. Was im Depot liegt und im Auszug fehlt, ist als Verkauf
  vorgeschlagen, aber nicht angekreuzt. **Der Einstand einer so entstandenen Position ist der Kurs des Stichtags,
  nicht der wirkliche Kaufpreis;** wer ihn genau will, trägt die Käufe mit den Zahlen der Abrechnung ein. Titel
  werden über die ISIN verbunden (ohne ISIN über den Valor oder den Namen). Für eine neue ISIN sucht Fünfliber bei
  Yahoo Finance eine Notierung in der Währung des Auszugs; findet es keine, entsteht ein Titel mit Kurs von Hand,
  den jeder Auszug nachführt. Obligationen mit Kurs in Prozent zählen als Nennwert × Prozent ÷ 100. Auszüge kommen
  über die Seite des Depots oder über den Eingangsordner; dort finden sie ihr Depot über die Depotnummer – nur
  gemeinsame Depots, wie bei den Konten.
- **Übernahme aus dem Programm «Musterdepot»:** Administratoren laden dessen Datenbank hoch; ihre Depots
  entstehen als Musterdepots im Mandanten, in dem übernommen wird, samt Titeln, Buchungen, Aufträgen und
  Kursverlauf; die Beobachtungslisten gehen an die Benutzer mit demselben Benutzernamen. Bestand und Bargeld werden aus den Buchungen neu gerechnet.

### Übersicht und Vermögen

Die Übersicht zeigt oben das Vermögen: Guthaben der Konten, Wert der echten Depots und – mit Minus – die
Restschuld der Kredite, dazu die Summe netto und ihren Verlauf.

- Gerechnet wird in der Leitwährung und nur mit dem, was der Benutzer sieht: Module ohne Recht fehlen ganz,
  was anderen Mandanten gehört ebenso. Zwei Personen mit verschiedenen Rechten sehen darum verschiedene Zahlen.
- Musterdepots zählen nicht, geschlossene Konten auch nicht.
- **Auswahl im Verlauf:** Über der Grafik wählt man, was die Kurve zeigt – Konten, Depots, Schulden, einzeln oder
  zusammen (mindestens ein Teil). Gezeigt wird die Summe der gewählten Teile, Schulden mit Minus; der Browser
  merkt sich die Auswahl. Sie gibt nichts frei, was das Recht nicht hergibt.
- **Eigentümer:** Jedes Konto kann einen Eigentümer tragen – freier Text wie «Anna» oder «Anna und Ben», nicht an
  die Benutzer von Fünfliber gebunden (auch ein Kind kann ein Konto haben). Sobald ein sichtbares Konto einen
  trägt, zeigt die Übersicht die Guthaben der offenen Konten je Eigentümer, mit den Namen der Konten; solche ohne
  Eigentümer stehen am Schluss. Der Eigentümer sagt nichts darüber, wer das Konto sieht – das regeln Mandant und Rechte.
  Ein Auszug im Format camt nennt den Kontoinhaber; beim Einlesen trägt Fünfliber ihn ein, solange beim Konto
  keiner steht. Depots und Kredite haben keinen Eigentümer.
- **Unterkonten:** Manche Banken führen unter einer IBAN mehrere Währungen und ein Sparguthaben. Dafür kann ein
  Konto zu einem Hauptkonto gehören (`accounts.parent_id`, Schritt 18 der Datenbank). Ein Unterkonto bleibt ein
  gewöhnliches Konto mit einer Währung, eigenen Buchungen und eigenem Saldo – Budget, Regeln und Auswertungen
  rechnen unverändert. Neu ist nur die Klammer: In der Kontenliste stehen die Unterkonten eingerückt unter dem
  Hauptkonto, und dort steht die Summe aller in der Leitwährung; unter «Konten nach Eigentümer» steht das
  Hauptkonto für alle.
  - Es gibt eine Ebene: Ein Unterkonto hat keine Unterkonten, und wer welche hat, wird selbst keines.
  - Institut, IBAN und Eigentümer gelten vom Hauptkonto und werden beim Speichern an die Unterkonten
    weitergegeben. Haupt- und Unterkonto gehören demselben Mandanten.
  - Wird das Hauptkonto gelöscht, bleiben die Unterkonten als eigenständige Konten.
  - Beim Import fehlt oft nur das Unterkonto einer Währung: Ein offener Auszug ohne Konto bietet «Unterkonto
    anlegen» unter dem passenden Hauptkonto an (gefunden über die IBAN oder den Namen der Bank).
- **Saldo abgleichen:** Beim Konto nennt man den echten Stand an einem Tag; weicht der gerechnete ab, bucht
  Fünfliber die Differenz als eine Korrekturbuchung an diesem Tag («Saldoabgleich»). Gedacht für Quellen ohne
  Saldo, bei denen eine Lücke sonst nie auffiele.
- **Controlling – Buchungen nach Eigentümer:** Unter dem eigenen Menüpunkt «Controlling» – einem Modul mit eigenem
  Recht in der Benutzerverwaltung (seit Schritt 24; wer bis dahin das Haushaltsbuch sah, hat es behalten), ohne
  Kachel auf der Übersicht – steht je Eigentümer eine einklappbare Auswertung seiner Buchungen, Monat
  für Monat: ein Kalenderjahr oder – als Vorgabe – die zwölf abgeschlossenen Monate vor dem laufenden. Die Zeilen
  bilden einen Baum aus Art, Kategorie, Unterkategorie und Gegenpartei; jede Ebene lässt sich aufklappen. Filtern
  lässt sich nach Art und nach Kategorie. Am Schluss stehen die Summe und der Durchschnitt je Monat.
  - Ausgaben, Kreditraten und Geldanlagen stehen als Kosten mit Plus da (eine Rückerstattung senkt sie), Einnahmen
    ebenso; Überträge und der Saldo zeigen, was unter dem Strich aufs Konto kam. Gerechnet wird in der Leitwährung
    zum Kurs des Buchungstags, auch mit geschlossenen Konten – und wie überall nur mit denen, die der Benutzer sieht.
  - Der Durchschnitt zählt nur abgeschlossene Monate, und erst ab dem Monat der ersten Buchung des Eigentümers:
    Wer im Juni anfängt, soll seine Kosten nicht durch zwölf teilen. Die Summe nennt alles im Zeitraum.
  - Hat noch kein Konto einen Eigentümer, gibt es eine Auswertung über alle Konten.
  - Im Kasten eines Eigentümers schliesst jeder Benutzer unter «Konten» einzelne Konten dieses Eigentümers aus –
    etwa das Sparkonto oder ein gemeinsames Konto. Zur Wahl stehen nur dessen Konten; die Auswahl bei den anderen
    bleibt, wie sie ist. Sie gilt nur für den Benutzer und bleibt gespeichert (Tabelle `overview_hidden`, Schritt 17
    der Datenbank); auch wer nur lesen darf, kann sie treffen. Sind alle Konten eines Eigentümers ausgeschlossen,
    bleibt sein Kasten stehen – sonst gäbe es keinen Weg zurück. Wer nur ein Konto hat, bekommt keine Auswahl. Ein ausgeschlossenes Konto fehlt in den Zeilen, in
    der Liste der Konten, beim ersten Monat des Durchschnitts und bei der Übernahme ins Budget. Das Vermögen
    darüber rechnet weiter mit allen Konten. Ein Übertrag auf ein ausgeschlossenes Konto hebt sich nicht mehr
    auf: Er steht dann als Abgang da.
  - Wer am Budget schreiben darf, übernimmt einen Wert mit einem Klick: Der Durchschnitt belegt eine monatliche
    Zeile vor (bei Ausgaben im Block «variabel»), die Summe eine jährliche (bei Ausgaben «unregelmässig») – mit
    Name, Gruppe, Kategorie und, bei einer Gegenpartei, deren Namen als Stichwort. Gespeichert wird erst im
    Formular; dort lässt sich auch das Jahr wählen. Die Werte reisen im Formular, nicht in der Adresse – so stehen
    weder Beträge noch Gegenparteien im Protokoll des Servers.
- **Kontoarten:** Mitgeliefert sind Bankkonto, Sparkonto, Vorsorgekonto 3a, Kreditkarte, Bargeld, Sonstiges. Die
  Art ordnet die Liste der Konten und steht bei jedem Konto; gerechnet wird mit allen gleich. Administratoren
  ändern die Liste in den Einstellungen: umbenennen, hinzufügen, löschen, in der Reihenfolge verschieben. Die
  mitgelieferten Arten heissen in jeder Sprache passend, bis jemand sie umbenennt – danach gilt der eine Name
  für alle; ein leeres Feld stellt die Übersetzung wieder her. Eigene Arten haben nur den einen Namen. Wird
  eine Art gelöscht, bleiben ihre Konten und stehen ohne Art am Schluss der Liste. Abgewiesen oder gezählt wird
  dabei nicht: Die Kontoarten gelten für alle Mandanten, und die Zahl verriete, was es in anderen gibt.
- Der Verlauf wird gerechnet, nicht mitgeschrieben: je Tag der Anfangssaldo plus die Buchungen bis dahin, der Wert
  der Depots aus Einträgen und Kursen, die Kredithöhe minus das bis dahin Getilgte – umgerechnet zum Wechselkurs
  des Tages. Bis gut ein Jahr zurück gibt es einen Punkt je Woche, darüber einen je Monatsende.
- Ein Konto zählt ab dem ersten Tag, den es kennt (Datum des Anfangssaldos oder erste Buchung). Wo die Bücher
  beginnen, macht die Linie darum einen Sprung – das ist der Anfang der Aufzeichnung, kein Geldeingang.

### Zweiter Faktor bei der Anmeldung

Jeder Benutzer kann in seinem Konto einen zweiten Faktor einschalten: Einmalcodes aus einer Authenticator-App
(TOTP nach RFC 6238 – sechs Ziffern, 30 Sekunden). Die Anmeldung verlangt dann nach dem Passwort den Code.

- **Einrichten:** Passwort eingeben, QR-Code scannen, mit einem Code bestätigen – erst dann ist er eingeschaltet.
  Danach zeigt Fünfliber einmal zehn Wiederherstellungscodes für den Fall, dass das Telefon fehlt; jeder gilt
  einmal, gespeichert ist nur ihre Prüfsumme.
- **Schutz:** Ein Code gilt kein zweites Mal. Nach fünf falschen Codes ist für das Konto zehn Minuten Schluss.
  Ausschalten und neue Wiederherstellungscodes verlangen das Passwort, das Ausschalten dazu einen Code.
- **Wenn das Telefon weg ist:** Ein Administrator setzt den zweiten Faktor in der Benutzerverwaltung zurück.
  Kann sich kein Administrator mehr anmelden, hilft auf dem Server `python -m app.rescue` (siehe README).
- **Was er nicht leistet:** Das Geheimnis steht lesbar in der Datenbank – sonst liesse sich kein Code prüfen. Wer
  die Datenbank lesen kann, kann Codes erzeugen. Der zweite Faktor schützt vor einem erratenen oder abgegriffenen
  Passwort, nicht vor jemandem mit Zugriff auf den Server. Er ist freiwillig; erzwingen lässt er sich noch nicht.

## 5. Etappen

| Etappe | Inhalt | Stand |
|---|---|---|
| E0 | Gerüst: Anmeldung, Benutzer, Rechte je Modul, vier Sprachen, Dashboard, Installer und Dienst | gebaut |
| E1 | Konten (Bank, Kreditkarte, Bargeld) in mehreren Währungen, Buchungen von Hand, Kategorien und Arten | gebaut |
| E2 | Import I: camt.053/camt.052/camt.054, MT940/MT942, CSV; mehrere Dateien auf einmal; Dubletten; Ablage der Dokumente | gebaut |
| E3 | Sicherung und Wiederherstellung mit Borg | gebaut |
| E4 | Automatische Einordnung: Regeln, Lernen aus Korrekturen, Sprachmodell; Überträge erkennen | gebaut |
| E5 | Import II: Auszüge als PDF (Swisscard, Cornèrcard, Yuh); SMB-Freigabe mit automatischem Einlesen. Sparkasse fehlt noch (kein Muster) | gebaut |
| E6 | Budget je Jahr mit Rückstellungen | gebaut |
| E7 | Kredite und Planung mit Sparplan | gebaut |
| E8 | Steuern | gebaut |
| E9 | Depots: Musterdepot übernehmen, echte Depots, Kurse | gebaut |
| E10 | Dashboard mit Kennzahlen aller Module; zweiter Faktor bei der Anmeldung; Docker als zweiter Weg | gebaut, ohne Docker |

| M1 | Mandanten: abgeschlossene Haushaltsbücher, Zuteilung der Benutzer, Rechte je Mandant, Wechsel in der Kopfzeile | gebaut |
| M2 | Rolle «Mandant-Admin»: verwaltet Mitglieder, Rechte und Einstellungen seines Mandanten | gebaut |
| M3 | Private Konten und Depots in eigene Mandanten überführen; die Sichtbarkeit je Konto entfällt | gebaut |
| M4 | Gesamtsicht über alle eigenen Mandanten auf der Übersicht; Überträge zwischen Mandanten | gebaut |
| M5 | Ein Konto samt Buchungen in einen anderen Mandanten verschieben | gebaut |

Die Sicherung kommt früh (E3), weil ab E2 echte Kontodaten im System liegen.

## 6. Offen

| Nr. | Frage | Braucht es für |
|---|---|---|
| 1 | Übernahme eines bestehenden Budgets aus einer Tabelle (heute: Zeilen von Hand erfassen oder ein Jahr kopieren) | – |
| 2 | Echte Beispieldateien: Geprüft ist bisher MT942 mit dem Feld :NS:. Die Leser für camt, MT940 und CSV sind nur an selbst gebauten Dateien nach der Norm geprüft; für die PDF-Auszüge (E5) braucht es Muster. Echte Bankdateien bleiben ausserhalb des Repositorys | E2, E5 |
| 3 | PDF-Auszüge weiterer Herausgeber (Sparkasse und andere): Je Herausgeber braucht es ein Muster. Vom Cornèrcard-Auszug lag nur ein Monat ohne gewöhnliche Käufe vor – deren Zeilen sind nach bestem Wissen gebaut und am ersten echten Auszug zu prüfen | E5 |
| 4 | Die Claude-API ist nur gegen eine nachgestellte Schnittstelle geprüft, nie mit einem echten Aufruf (der kostet Geld und braucht einen Schlüssel). Vor dem Verlass darauf einmal mit eigenem Schlüssel probieren | E4 |
| 5 | Steuern nach Tarif von Kanton und Gemeinde rechnen statt hochrechnen – ein eigenes Vorhaben | – |
| 6 | Zeile «CSV → SWIFT MT940 und MT942» in der Funktionsliste: verstanden als drei Formate nebeneinander (XML, SWIFT MT940/MT942, CSV) | E2 |
| 7 | Kredite: variable Zinssätze (der Satz gilt heute für die ganze Laufzeit), Restwert beim Leasing | – |
| 8 | Depots: Dividenden aus den Buchungen des Verrechnungskontos übernehmen; Aktiensplits; Steuerwerte fürs Wertschriftenverzeichnis; Käufe und Verkäufe aus Abrechnungen der Bank einlesen (der Depotauszug MT571 nennt nur den Bestand) | – |
| 9 | Kursquellen: Yahoo Finance ist am 2026-12-07 echt geprüft (Suche, Kurs, Verlauf), CoinGecko nur die Suche – Kurs und Verlauf einer Kryptowährung sind gegen nachgestellte Antworten geprüft. Beide Quellen sind ohne Zusage; ändert eine ihre Schnittstelle, braucht `app/quotes.py` eine Anpassung | E9 |
| 10 | Docker als zweiter Weg der Installation (am 2026-12-07 zurückgestellt); den zweiten Faktor für alle vorschreiben können | – |
| 11 | Der Leser für SWIFT MT571 ist nur an selbst gebauten Dateien nach der alten Norm ISO 7775 geprüft – eine öffentliche Beschreibung der Felder war nicht zu finden. Am ersten echten Auszug der Bank prüfen und anpassen (wie beim Feld :NS: in MT942) | Depots |
