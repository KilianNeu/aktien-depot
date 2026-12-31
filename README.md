# Aktien-Übungsdepot für Home Assistant

Handelt mit Spielgeld nach geprüften Ideen: Freies Geld liegt im ETF. Eine KI sucht an Börsentagen nach Ereignissen und analysiert Firmen, die davon profitieren könnten. Gekauft wird nur bei einer klaren These. Es gibt keine Verbindung zu einem Broker.

Zum Vergleich laufen drei weitere Depots mit: nur ETF, zufällige Aktien zur selben Zeit und eine einfache Trend-Regel.

## Einrichten

Voraussetzung ist Home Assistant OS auf einem 64-Bit-Gerät mit etwa 500 MB freiem Arbeitsspeicher.

1. In Home Assistant **Einstellungen > Apps > App installieren** öffnen.
2. Oben rechts im Menü **Repositories** wählen und diese Adresse hinzufügen: `https://github.com/KilianNeu/aktien-depot`
3. Das **Aktien-Übungsdepot** in der Liste öffnen, installieren und starten. Installation und erster Kursabruf dauern jeweils einige Minuten.
4. **In Seitenleiste anzeigen** einschalten.

Neue Versionen zeigt Home Assistant unter **Einstellungen** als Update an.

## Ablauf

- **Werktags morgens:** Die KI trägt ihre Analyse in das Tagebuch auf dem Zweig `ideen` ein. Was sie dabei beachtet, steht in `AUFTRAG.md`.
- **Alle 30 Minuten:** Der Wächter prüft ohne KI 30 Märkte, die eigenen Aktien und die Schlagzeilen von neun Medien. Bei Ungewöhnlichem startet er höchstens zweimal am Tag eine zusätzliche Analyse.
- **Alle 10 Minuten:** Die App holt neue Einträge ab, prüft sie und plant Orders für die nächste Eröffnung.
- **Täglich nach 22:30 Uhr:** Kurse laden, Orders ausführen, Depot bewerten, Notbremse prüfen.

## Wächter mit Claude verbinden

1. Im Browser [claude.ai/code/routines](https://claude.ai/code/routines) öffnen, die Aufgabe „Tägliche Aktien-Suche“ wählen und im Menü **Edit** antippen.
2. Bei **Trigger** auf **+** und **API** gehen. Die **Fire URL** kopieren, dann **Generate token** antippen und das Token kopieren. Es wird nur einmal angezeigt.
3. In Home Assistant die App öffnen, unter **Konfiguration** beides eintragen, speichern und die App neu starten.
4. Im Reiter „Tagebuch“ auf **Verbindung testen** tippen.

Das Token kann nur diese eine Aufgabe starten. Es gehört nirgendwo anders hin, auch nicht in einen Chat.

## Feste Grenzen in der App

- 10 % oder 20 % des Depots pro Idee, alle Ideen zusammen höchstens 40 %
- Ein Kauf braucht zwei Quellen und eine vollständige Analyse
- Verkauf bei 25 % Verlust oder wenn eine These nach 6 Monaten nicht bestätigt wird
- Jede Order kostet 1 € und den Kursabstand: 0,2 % bei Aktien, 0,05 % beim ETF

## Gut zu wissen

- Kurse kommen von Yahoo Finance. Die Quelle ist inoffiziell, nur für private Nutzung gedacht und kann ausfallen. Verpasste Tage werden nachgeholt.
- Steuern sind geschätzt: ohne Kirchensteuer, ausländische Quellensteuer und Vorabpauschale.
- Alle Käufe, Verkäufe und Analysen lassen sich im Reiter „Tagebuch“ als Tabelle laden.
- Bei einem Update von Version 1 oder 2 beginnt das Depot neu. Der alte Stand bleibt als Datei erhalten.
- Dieses Projekt ist keine Anlageberatung.

## Ohne Home Assistant testen

`pip install -r requirements.txt`, dann `python app.py` und http://127.0.0.1:8099 öffnen.
