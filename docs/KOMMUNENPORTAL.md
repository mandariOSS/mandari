# Kommunenportal: Bürgerportal einer Kommune mit eigenem Erscheinungsbild

Jede gelistete Kommune hat einen Einstieg im gemeinsamen Bürgerportal (`/insight/k/<slug>/`,
[SESSION_MANDANTEN.md](SESSION_MANDANTEN.md), Abschnitt 4). Bucht eine Kommune das Bürgerportal für sich, legt der
Betrieb im Admin unter „Kommunenportale“ ein Portal an (`Kommunenportal`, `mandari/insight_core/models_portal.py`). Der
Einstieg zeigt dann ihr Erscheinungsbild, ihre Pflichtlinks und die Bereiche, die sie zeigen will. Kommunen ohne
Eintrag bleiben unverändert.

## 1. Einrichten

1. **Anlegen:** Admin, „OParl Daten“, „Kommunenportale“, Kommune wählen und speichern. Die Kommune braucht einen Slug.
2. **Vorschlag holen** (Knopf oben): mandari liest die Startseite der Kommune und schlägt Farben, Ecken, Schrift, Logo,
   Symbol und die Pflichtlinks vor. „Vorschlag übernehmen“ trägt die Werte ein; Logo, Symbol und Links nur, wo noch
   nichts steht.
3. **Abgleichen** mit den Gestaltungsvorgaben der Kommune (Farbwerte, Logo als SVG, Schriftlizenz).
4. **Vorschau** (Knopf oben): zeigt das Portal vor der Freischaltung. Der Vorschau-Link auf der Seite lässt sich an die
   Kommune weitergeben und gilt 30 Tage. Zu sehen sind dieselben öffentlichen Daten wie im gemeinsamen Portal.
5. **Freischalten:** Haken bei „Freigeschaltet“. Impressum, Datenschutz und Erklärung zur Barrierefreiheit müssen
   eingetragen sein, denn Anbieter des Portals ist dann die Kommune.

Änderungen an einem freigeschalteten Portal gelten sofort (Zwischenspeicher: höchstens fünf Minuten, Speichern
verwirft ihn).

## 2. Was sich einstellen lässt

| Bereich | Einstellungen |
|---|---|
| Texte | Name des Portals, Zeile darunter, Überschrift der Startseite |
| Aufbau | Kopfleiste oben wie auf kommunalen Websites oder Seitenleiste links; am Handy immer Kopfzeile und Leiste unten |
| Farben | Hauptfarbe (Knöpfe, Links), Fläche des Kopfs, Streifen darunter, Fläche des Fußes |
| Form und Modus | Ecken eckig, leicht gerundet oder gerundet; dunkler Modus wählbar oder aus |
| Schrift | mitgelieferte Schriften für Text und Überschriften, oder eine eigene WOFF2-Datei mit Lizenz |
| Bilder | Logo (mit oder ohne Namen der Kommune), Logo für dunkle Flächen, Symbol im Browser-Reiter, Bild beim Teilen |
| Navigation | Bereiche ausblenden (Themen, Stadtteile, Mitreden, Beschlüsse, Gremien, Personen, Ratsfragen, Karte); Sitzungen und Vorgänge bleiben immer |
| Startseite | Abschnitte ausblenden |
| Links | Website, Impressum, Datenschutz, Barrierefreiheit, Kontakt, Leichte Sprache, Gebärdensprache, acht weitere |
| Eigene CSS-Regeln | für Vorgaben, die sich sonst nicht abbilden lassen |

**Kontraste** hält mandari selbst ein: Aus der Hauptfarbe entstehen die Stufen für Knöpfe und Links nach WCAG 2.2
(`farbskala.py`), auf Kopf und Fuß steht schwarze oder weiße Schrift, je nachdem, was lesbar ist
(`gestaltung.schrift_auf`). Ein helles Gelb als Hauptfarbe wird für Knöpfe deshalb abgedunkelt; der Admin zeigt das
Ergebnis unter „Farben“. Eigene CSS-Regeln prüft niemand automatisch, nach jeder Änderung gehört die Barrierefreiheit
geprüft.

**Eigene CSS-Regeln** dürfen nichts nachladen (`url(…)`, `@import`) und nicht aus dem `<style>` ausbrechen; das Formular
lehnt solche Regeln ab. Regeln an Klassen der Vorlagen können nach einem Update ins Leere laufen. Stabil sind die
Variablen `--portal-kopf`, `--portal-fuss`, `--portal-streifen`, `--portal-ueberschrift`, `--radius` und die Klassen
`.portal-kopf`, `.portal-fuss`, `.portal-titel`, `.portal-bereich`.

**Dateien:** Logos als SVG, PNG, JPEG oder WebP, höchstens 2 MB. Ein SVG mit Skripten oder Verweisen auf fremde Adressen
nimmt das Formular nicht an.

Der Hinweis auf mandari und der Link auf den Quellcode im Fuß bleiben (AGPL-3.0-or-later, Abschnitt 13).

## 3. Vorschlag aus der Website

`mandari/insight_core/services/designvorschlag.py` holt im Worker die Startseite, höchstens sechs Stylesheets und zwei
Bilder, mit einer Sekunde Abstand, samt Weiterleitungen höchstens zwölf Anfragen und nur von öffentlichen Adressen. Es
zählt die Farben nach ihrer Rolle (Knöpfe, Links, Kopf, Fuß), lässt Grautöne und die Vorgabefarben verbreiteter Baukästen weg und sucht die Pflichtlinks nach ihrem
Text. Der Vorschlag ist ein Ausgangspunkt und keine Kopie der Website; übernommen wird er nur in ein Portal, das noch
nicht freigeschaltet ist. Liefert mandari die Schrift der Website nicht mit, nennt der Vorschlag sie beim Namen.

## 4. Technik

- `kommunenportal.py`: Stand des Portals je Anfrage (`PortalContext.gestaltung`), Zwischenspeicher, Vorschau-Link.
- `gestaltung.py`: Angaben werden CSS-Variablen im `<style nonce>` des Seitenkopfs; `static/css/portal-kommune.css` nutzt
  sie.
- `navigation.py`: `menue` stellt die Einträge zusammen; Seitenleiste, Kopfleiste, Leiste unten und Blatt „Mehr“ zeigen
  dieselben.
- Vorlagen: `components/portal_kopf.html`, `components/portal_fuss.html`, `partials/portal_logo.html`.
- Dateien liegen unter `media/bodies/portale/`.
