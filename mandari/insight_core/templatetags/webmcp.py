# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Deklaratives WebMCP an den Formularen des Bürgerportals (Issue #1309).

KI-Agenten im Browser (Chrome, Origin-Trial) lesen Formulare mit ``toolname`` und ``tooldescription`` als Werkzeug;
die Felder werden zu Parametern (``name``, Beschreibung aus ``toolparamdescription``, sonst aus der Beschriftung).
Lighthouse („Agentisches Browsing“) prüft, dass jedes Formular einer Seite ein Werkzeug ist.

* **Lesende Formulare** (Suchen und Filter, GET) tragen ``toolautosubmit``: Der Agent schickt selbst ab und liest
  die Ergebnisseite (``frontend/js/webmcp.ts``).
* **Schreibende Formulare** (``schreibt``: Abo, Frage an Mandatsträger:innen, Rückmeldung, Fehlermeldung) tragen es
  nicht: Der Agent füllt aus, absenden muss die Person. Einwilligungen (Kästchen mit ``data-einwilligung``) setzt
  ``webmcp.ts`` danach zurück, sie gibt die Person selbst.
* Kein Werkzeug bekommen Konto- und Anmeldeformulare (außerhalb des Bürgerportals) und Seiten, die nur mit einem
  Link aus einer Mail erreichbar sind (Abo verwalten, Antwort der Mandatsträger:innen, Bestätigen).

Je Seite steht jedes Werkzeug höchstens einmal: Die Kopfsuche fehlt auf Übersicht und Suchseite, die ihr eigenes
Suchformular haben; der Kommunenwechsel im Dialog bleibt ohne Werkzeug.

Browser ohne WebMCP übergehen die Attribute. Chrome meldet die Werkzeuge während des Origin-Trials nur mit Token an
(``WEBMCP_ORIGIN_TRIAL_TOKEN``).
"""

from __future__ import annotations

from django import template
from django.utils.html import format_html
from django.utils.safestring import SafeString

register = template.Library()

#: Werkzeuge: Beschreibung (was es tut und wann ein Agent es nimmt, ohne Felder aufzuzählen) und ihre Felder
WERKZEUGE: dict[str, dict[str, object]] = {
    "ratsinfo_suchen": {
        "beschreibung": (
            "Durchsucht die öffentlichen Ratsinformationen dieser Kommune: Vorgänge und Vorlagen, Sitzungen, "
            "Personen und Gremien. Für Fragen, was der Rat zu einem Thema, einer Straße oder einem Ort berät "
            "oder beschlossen hat."
        ),
        "felder": {"q": "Suchbegriff, etwa ein Thema, eine Straße oder ein Aktenzeichen"},
    },
    "kommune_finden": {
        "beschreibung": (
            "Findet eine Kommune im Bürgerportal und öffnet ihre Ratsinformationen. Zuerst nutzen, wenn eine "
            "Frage eine bestimmte Stadt, Gemeinde oder einen Kreis betrifft."
        ),
        "felder": {"q": "Name der Kommune oder Postleitzahl"},
    },
    "ratsinfo_alle_suchen": {
        "beschreibung": (
            "Durchsucht die öffentlichen Ratsinformationen aller Kommunen im Bürgerportal: Vorgänge und Vorlagen, "
            "Sitzungen und Dokumente. Für Fragen ohne bestimmte Kommune oder zum Vergleich mehrerer Kommunen."
        ),
        "felder": {"q": "Suchbegriff, etwa ein Thema oder eine Straße"},
    },
    "umgebung_finden": {
        "beschreibung": (
            "Zeigt Vorgänge mit Ortsbezug im Umkreis einer Adresse in dieser Kommune, etwa Bauvorhaben oder "
            "Verkehrsplanungen. Für Fragen, was in der Nähe eines Ortes geplant oder beschlossen ist."
        ),
        "felder": {"q": "Straße, Adresse oder Stadtteil"},
    },
    "sitzungen_suchen": {
        "beschreibung": (
            "Sucht Sitzungen der Gremien dieser Kommune nach Gremium oder Thema; die Treffer verlinken Tagesordnung, "
            "Unterlagen und Ergebnisse."
        ),
        "felder": {"q": "Name eines Gremiums oder Thema, etwa Bauausschuss"},
    },
    "gremien_suchen": {
        "beschreibung": "Sucht Gremien dieser Kommune (Rat, Ausschüsse, Bezirksvertretungen, Fraktionen) nach Namen.",
        "felder": {"q": "Name oder Teil des Namens, etwa Ausschuss für Verkehr"},
    },
    "personen_suchen": {
        "beschreibung": (
            "Sucht Mitglieder von Rat und Ausschüssen dieser Kommune nach Namen; die Treffer zeigen Fraktion und "
            "Mitgliedschaften."
        ),
        "felder": {"q": "Name oder Teil des Namens"},
    },
    "vorgaenge_filtern": {
        "beschreibung": (
            "Listet Vorgänge dieser Kommune (Vorlagen, Anträge, Anfragen), gefiltert nach Suchbegriff, Art und "
            "antragstellender Fraktion. Eine Vorlagennummer öffnet den Vorgang direkt."
        ),
        "felder": {"q": "Suchbegriff oder Vorlagennummer"},
    },
    "beschluesse_filtern": {
        "beschreibung": (
            "Listet Beschlüsse dieser Kommune, gefiltert nach Thema, Gremium, Einbringer, Ergebnis und Zeitraum."
        ),
        "felder": {},
    },
    "umsetzung_filtern": {
        "beschreibung": (
            "Zeigt, wie weit Beschlüsse dieser Kommune umgesetzt sind, gefiltert nach Suchbegriff, Gremium und Jahr."
        ),
        "felder": {
            "q": "Suchbegriff im Beschluss",
            "gremium": "Gremium, das beschlossen hat",
            "jahr": "Jahr des Beschlusses",
            "offen": "Nur Beschlüsse, deren Umsetzung noch offen ist",
        },
    },
    "protokolle_suchen": {
        "beschreibung": "Sucht Protokolle (Niederschriften) der Sitzungen dieser Kommune nach Begriff und Jahr.",
        "felder": {"q": "Suchbegriff im Protokoll"},
    },
    "fragen_filtern": {
        "beschreibung": (
            "Listet öffentliche Fragen von Bürger:innen an Mandatsträger:innen dieser Kommune mit ihren Antworten, "
            "gefiltert nach Suchbegriff, Thema und Fraktion."
        ),
        "felder": {
            "q": "Suchbegriff in Frage oder Antwort",
            "thema": "Thema der Frage",
            "fraktion": "Fraktion der befragten Person",
            "sort": "Reihenfolge der Liste",
        },
    },
    "mandatstraeger_suchen": {
        "beschreibung": (
            "Findet Mandatsträger:innen dieser Kommune nach Name oder Fraktion, um ihre Antworten auf Fragen von "
            "Bürger:innen zu lesen oder ihnen eine Frage zu stellen."
        ),
        "felder": {"q": "Name oder Fraktion"},
    },
    # Schreibende Formulare: ohne toolautosubmit, absenden muss die Person
    "benachrichtigung_einrichten": {
        "beschreibung": (
            "Füllt das Abo für Benachrichtigungen per E-Mail aus, etwa zu einem Stichwort. Absenden und die "
            "Bestätigung per Mail übernimmt die Person selbst."
        ),
        "felder": {"keyword": "Stichwort, zu dem Benachrichtigungen kommen sollen"},
        "schreibt": True,
    },
    "beschluss_abonnieren": {
        "beschreibung": (
            "Füllt das Abo für Nachrichten zur Umsetzung dieses Beschlusses aus. Einwilligung und Absenden übernimmt "
            "die Person selbst."
        ),
        "felder": {},
        "schreibt": True,
    },
    "vorgang_abonnieren": {
        "beschreibung": (
            "Füllt die Anmeldung für E-Mails bei Neuem zu diesem Vorgang aus. Einwilligung und Absenden übernimmt die "
            "Person selbst."
        ),
        "felder": {},
        "schreibt": True,
    },
    "frage_stellen": {
        "beschreibung": (
            "Füllt eine öffentliche Frage an diese Mandatsträgerin oder diesen Mandatsträger aus. Einwilligung und "
            "Absenden übernimmt die Person selbst."
        ),
        "felder": {},
        "schreibt": True,
    },
    "seite_bewerten": {
        "beschreibung": "Rückmeldung, ob diese Seite des Bürgerportals geholfen hat. Ja oder Nein wählt die Person.",
        "felder": {},
        "schreibt": True,
    },
    "rueckmeldung_ergaenzen": {
        "beschreibung": (
            "Ergänzt die Rückmeldung zu dieser Seite um einen Satz: Fehler melden, Idee vorschlagen oder Kommune "
            "vorschlagen. Absenden übernimmt die Person selbst."
        ),
        "felder": {},
        "schreibt": True,
    },
    "fehler_melden": {
        "beschreibung": ("Füllt eine Fehlermeldung an das Team von mandari aus. Absenden übernimmt die Person selbst."),
        "felder": {},
        "schreibt": True,
    },
}


@register.simple_tag
def webmcp_werkzeug(name: str) -> SafeString:
    """Attribute am ``<form>``: ``toolname``, ``tooldescription`` und bei lesenden Werkzeugen ``toolautosubmit``."""
    werkzeug = WERKZEUGE[name]
    if werkzeug.get("schreibt"):
        return format_html('toolname="{}" tooldescription="{}"', name, werkzeug["beschreibung"])
    return format_html('toolname="{}" tooldescription="{}" toolautosubmit', name, werkzeug["beschreibung"])


@register.simple_tag
def webmcp_feld(name: str, feld: str) -> SafeString:
    """Attribut an einem Feld eines Werkzeugs: ``toolparamdescription``."""
    felder = WERKZEUGE[name]["felder"]
    assert isinstance(felder, dict)
    return format_html('toolparamdescription="{}"', felder[feld])
