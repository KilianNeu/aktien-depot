# Aktien-Übungsdepot für Home Assistant

Wählt zweimal im Jahr 20 Aktien aus rund 1.500 Werten aus Europa und den USA und handelt sie mit Spielgeld. Ein ETF-Depot und ein Zufalls-Depot laufen zum Vergleich mit. Es gibt keine Verbindung zu einem Broker.

## Einrichten

Voraussetzung ist Home Assistant OS auf einem 64-Bit-Gerät mit etwa 500 MB freiem Arbeitsspeicher.

1. In Home Assistant **Einstellungen > Apps > App installieren** öffnen.
2. Oben rechts im Menü **Repositories** wählen und diese Adresse hinzufügen: `https://github.com/KilianNeu/aktien-depot`
3. Das **Aktien-Übungsdepot** in der Liste öffnen, installieren und starten. Installation und erster Kursabruf dauern jeweils einige Minuten.
4. **In Seitenleiste anzeigen** einschalten.

Neue Versionen zeigt Home Assistant unter **Einstellungen** als Update an.

## Ablauf

- **Täglich nach 22:30 Uhr:** Kurse der eigenen Aktien laden, geplante Orders ausführen, Depot bewerten.
- **Einmal pro Woche:** Rangliste aller Aktien erneuern, nur zum Anschauen.
- **Im Januar und Juli:** neue Auswahl. Der erste Kauf ist gleich nach der Installation, die nächste Auswahl frühestens 60 Tage später.

## Gut zu wissen

- Kurse und Gewinne kommen von Yahoo Finance. Die Quelle ist inoffiziell, nur für private Nutzung gedacht und kann ausfallen. Dann wird nicht gehandelt, verpasste Tage werden nachgeholt.
- Alle Beträge sind in Euro umgerechnet.
- Steuern sind geschätzt: ohne Kirchensteuer, ausländische Quellensteuer und die Vorabpauschale beim ETF.
- Die Aktienliste steht in `aktien.csv` (Stand Dezember 2026). Nach einer Änderung die App neu bauen.

## Ohne Home Assistant testen

`pip install -r requirements.txt`, dann `python app.py` und http://127.0.0.1:8099 öffnen.
