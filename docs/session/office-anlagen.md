# Office-Anlagen: Ansicht, Sitzungsmappe, Suche

Word-, Excel- und PowerPoint-Dateien an Vorlagen, Sitzungen, Tagesordnungspunkten und Anträgen verhalten sich im
Sitzungsdienst wie PDF-Anlagen (Issue #1774): Man kann sie ohne Office-Programm ansehen, sie stehen mit ihrem Inhalt in der
Sitzungsmappe, und die Suche findet ihren Text. Die hochgeladene Datei bleibt das Original.

| Format | Ansicht und Mappe | Text für die Suche |
|---|---|---|
| DOCX, XLSX, PPTX, ODT, ODS, ODP | über den PDF-Dienst | immer |
| DOC, XLS, PPT, RTF | über den PDF-Dienst | über den PDF-Dienst |

Den PDF-Dienst startet das Compose-Profil `pdf` oder `gotenberg.enabled` in Helm (`DEPLOYMENT.md`, „PDF der Dokumente über
Chromium“). Er braucht das Image mit LibreOffice.

## Ansehen

Neben jeder PDF- und Office-Anlage steht „Ansehen“ und öffnet sie im Browser. Der Name lädt weiter das Original. Beides
verlangt dieselben Rechte und steht im Prüfprotokoll, die Ansicht mit dem Zusatz „PDF“.

Das PDF entsteht beim ersten Abruf und bleibt verschlüsselt beim Inhalt der Anlage liegen. Eine neue Fassung bekommt ihr
eigenes. Wird der Inhalt gelöscht, verschwindet auch das PDF. Es ist getaggt und nach PDF/UA-1 gekennzeichnet; Titel ist die
erste Zeile des Texts. Wie gut ein Vorleseprogramm damit zurechtkommt, hängt weiter vom Aufbau der Datei ab, etwa von echten
Überschriften und Alternativtexten.

## Sitzungsmappe

Office-Anlagen stehen mit ihren Seiten und einem Lesezeichen in der Gesamt-PDF. Die Grenzen für Größe und Seitenzahl
gelten wie bei PDF-Anlagen. Das ZIP-Paket enthält die Originale.

Lässt sich eine Datei nicht umwandeln (beschädigt, mit Kennwort geschützt), steht an ihrer Stelle eine Verweisseite mit dem
Grund. Dasselbe gilt ohne PDF-Dienst. War der Dienst nur kurz nicht erreichbar, meldet die Sitzung, dass die Mappe erneuert
werden kann.

## Text für die Suche

mandari liest den Text beim Hochladen. Bleibt eine PDF- oder Office-Datei ohne Text, etwa ein Scan, sehen Bearbeitende an der
Anlage „Ohne Text für die Suche“. Ein Dokument mit mehr Text, als die Suche aufnimmt, ist bis zur Grenze durchsuchbar.

## Nach dem Update

Anlagen aus der Zeit davor haben noch keinen Text. Einmal nachholen, zuerst als Vorschau:

```bash
python manage.py anlagen_text_nachholen
python manage.py anlagen_text_nachholen --anwenden
```

Der Befehl ändert nur Office-Anlagen ohne Text. Ein Abbruch schadet nicht, der nächste Lauf macht weiter.

## Datenschutz

Der PDF-Dienst läuft im eigenen Netz, lädt nichts von außen und führt keine Makros aus. Er bekommt den Inhalt und die Art der
Datei, nie ihren Namen, und behält nichts. Die PDF-Fassung ist abgeleitet: Sie steht nicht im Gesamtexport, geht nicht ins DMS
und nicht an die OParl-Schnittstelle.
