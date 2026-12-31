# Sitzungsdienst auf Smartphone und Tablet

Der Sitzungsdienst läuft im Browser auf jedem Gerät ab 360 Pixeln Breite (Issue #944). Eine App ist nicht nötig, und es
gibt keine verkleinerte Fassung: Jede Seite, jedes Formular und jede Einstellung ist auch am Smartphone vollständig da.

| Gerät | Breite | Aufbau |
|---|---|---|
| Smartphone | 360 bis 767 px | eine Spalte, Hauptbereiche in der Leiste unten, alles Weitere unter „Mehr“ |
| Tablet, kleines Fenster | 768 bis 1023 px | wie am Smartphone, Listen und Formulare nutzen die Breite |
| Rechner, Tablet quer | ab 1024 px | Seitenleiste links, Angaben neben dem Inhalt |

Geeignet sind die aktuellen Fassungen von Chrome, Edge, Firefox und Safari, auch auf Android, iPhone und iPad.

## Mit dem Finger

- **Tagesordnung:** Punkte rücken mit „nach oben“ und „nach unten“ um einen Platz. Ziehen geht zusätzlich mit der Maus.
- **Cockpit:** TOP aufrufen, Kommen und Gehen, Abstimmung und Ergebnis lassen sich im Sitzungssaal am Tablet oder
  Smartphone erfassen. Beide Geräte zeigen denselben Stand.
- **Vorlagen:** Prüfen, mitzeichnen, freigeben und zurückweisen geht unterwegs.
- **Beschlussregister:** „Bearbeiten“ klappt Umsetzungsstand und Übergabe am Beschluss auf.

Breite Tabellen rollen in sich, die Seite selbst nie zur Seite. Bedienelemente sind nach WCAG 2.2 (2.5.8) mindestens
24 × 24 Pixel groß oder haben genug Abstand.

## Prüfung

Zwei Tests in `mandari/tests_e2e/` halten das fest:

- `test_session_alle_seiten_mobil.py` öffnet jede Seite des Sitzungsdienstes bei 360, 390 und 768 px. Die Seiten kommen aus
  den Routen: Eine neue Seite wird von selbst geprüft. Braucht ihre Adresse ein Objekt, das der Test nicht kennt, schlägt
  er fehl und nennt die Route; das Beispiel gehört dann in `_beispiele`.
- `test_session_mobil_ablaeufe.py` spielt die vier Abläufe oben mit Touch durch, in der Größe eines Smartphones und eines
  Tablets.

Beide scheitern, wenn etwas seitlich aus dem Bild ragt, Text in den Nachbarn läuft, ein Feld zusammengedrückt ist, der
aktive Reiter verdeckt ist oder ein Bedienelement zu klein ist.
