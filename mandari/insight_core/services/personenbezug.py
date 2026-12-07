# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlagen mit kritischem Personenbezug (Issue #1560, Datensparsamkeit): kein Suchindex.

Manche Vorgänge nennen Menschen, die kein Amt haben: Eingaben aus der Einwohnerschaft, Bauanträge, Einwendungen und
Stellungnahmen aus der Öffentlichkeit, Personalangelegenheiten, Vorschlagslisten für Schöffinnen und Schöffen,
Stundungen, Widersprüche, Grundstücksgeschäfte. Oder ihre Dokumente enthalten Angaben wie Geburtsdatum, Wohnanschrift,
Bankverbindung oder eine private E-Mail-Adresse. Für diese Vorgänge gilt:

* Die Seite des Vorgangs trägt ``noindex``, die Sitemap nennt sie nicht, ihre Dokumente liefert mandari mit
  ``X-Robots-Tag: noindex`` aus.
* Der Volltext ihrer Dokumente steht nicht im Suchindex: weder am Vorgang (Vorschau) noch an der Datei. Über Titel und
  Vorlagennummer bleibt der Vorgang auffindbar.

Zwei Wege der Erkennung, beide ohne gespeicherte Kennzeichnung (sie gelten sofort für den ganzen Bestand):

* ``grund_nach_art``: nach Art und Titel, ohne Datenbankzugriff. Baut auf dem Schutz der Privatanschriften auf
  (``ortsschutz.grund_nach_art``, Issue #1269).
* ``im_text``: Muster im erkannten Text eines Dokuments. Das Muster ist so geschrieben, dass PostgreSQL (``~*``) und
  Python es gleich lesen (keine Wortgrenzen, keine Rückbezüge): ``grund`` prüft die Dokumente eines Vorgangs in der
  Datenbank, ohne die Texte zu laden, und merkt sich das Ergebnis.

Lieber eine Vorlage zu viel ohne Volltext als eine zu wenig: Die Vorlage selbst bleibt lesbar, es geht nur um die
Auffindbarkeit über Suchmaschinen und die Volltextsuche.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final

from django.core.cache import cache
from django.db.models import Q
from mandari_dokumente import personenbezug as _regeln

from . import ortsschutz

if TYPE_CHECKING:
    from insight_core.models import OParlPaper

# Regeln gemeinsam mit dem Ingestor (``mandari_dokumente.personenbezug``): Schreibt er den Suchindex, gelten sie dort
# genauso
PERSONAL: Final = _regeln.PERSONAL
EINWENDUNGEN: Final = _regeln.EINWENDUNGEN
EINZELFALL: Final = _regeln.EINZELFALL
TEXT: Final = "text"

_PERSONAL: Final = _regeln.PERSONAL_MUSTER
_EINWENDUNGEN: Final = _regeln.EINWENDUNGEN_MUSTER
_EINZELFALL: Final = _regeln.EINZELFALL_MUSTER
TEXT_MUSTER: Final = _regeln.TEXT_MUSTER
grund_nach_art = _regeln.grund_nach_art
im_text = _regeln.im_text

#: So lange gilt das Ergebnis der Prüfung der Dokumente eines Vorgangs
_MERKEN_SEKUNDEN: Final = 6 * 3600


def nach_art_q() -> Q:
    """
    ``grund_nach_art`` als Bedingung für Querysets von Vorgängen (Sitemap): dieselben Muster auf ``paper_type`` und
    ``name``. PostgreSQL schreibt die Wortgrenze ``\\y`` statt ``\\b``; sonst lesen beide die Muster gleich.
    """
    from django.db import connection

    def muster(regel: re.Pattern[str]) -> str:
        return regel.pattern.replace("\\b", "\\y") if connection.vendor == "postgresql" else regel.pattern

    bedingung = Q()
    for regel in (ortsschutz._EINWOHNER_ART, ortsschutz._BAU_ART, _PERSONAL, _EINWENDUNGEN, _EINZELFALL):
        bedingung |= Q(paper_type__iregex=muster(regel))
    for regel in (ortsschutz._EINWOHNER_TITEL, ortsschutz._BAU_TITEL, _PERSONAL, _EINWENDUNGEN, _EINZELFALL):
        bedingung |= Q(name__iregex=muster(regel))
    return bedingung


def mit_angaben_q(prefix: str = "") -> Q:
    """Bedingung „der erkannte Text nennt Angaben zu Privatpersonen“ für Querysets von Dateien (``TEXT_MUSTER``)."""
    feld = f"{prefix}__" if prefix else ""
    return Q(**{f"{feld}text_content__iregex": TEXT_MUSTER})


def _dokumente_mit_angaben(paper: OParlPaper) -> bool:
    """
    Enthält ein Dokument des Vorgangs Angaben zu Privatpersonen? Geprüft wird der ganze erkannte Text in der
    Datenbank. Das Ergebnis gilt, solange sich Zahl und Stand der Dokumente nicht ändern (eine kleine Abfrage je
    Aufruf): Ein neu erkannter Text wird sofort geprüft.
    """
    from django.db.models import Count, Max

    dateien = paper.files.filter(deleted=False, text_content__isnull=False)
    stand = dateien.aggregate(anzahl=Count("pk"), zuletzt=Max("updated_at"))
    if not stand["anzahl"]:
        return False
    schluessel = f"personenbezug:{paper.pk}:{stand['anzahl']}:{stand['zuletzt']:%Y%m%d%H%M%S%f}"
    gemerkt = cache.get(schluessel)
    if gemerkt is None:
        gemerkt = dateien.filter(mit_angaben_q()).exists()
        cache.set(schluessel, gemerkt, _MERKEN_SEKUNDEN)
    return bool(gemerkt)


def grund(paper: OParlPaper) -> str:
    """
    Grund des Personenbezugs eines Vorgangs, sonst leer: nach Art und Titel, nach federführendem Amt und verbundenen
    Vorgängen (``ortsschutz.grund``; hat die Seite ihn schon ermittelt, steht er als ``_ortsschutz`` am Objekt),
    zuletzt nach den Dokumenten. Für die Seite des Vorgangs und seine Dateien.
    """
    eigener = grund_nach_art(paper.paper_type, paper.name)
    if eigener:
        return eigener
    orte = getattr(paper, "_ortsschutz", None)
    if orte is None:
        orte = ortsschutz.grund(paper)
    return orte or (TEXT if _dokumente_mit_angaben(paper) else "")


def datei_ohne_index(datei: Any) -> bool:
    """
    Soll eine ausgelieferte Datei ``X-Robots-Tag: noindex`` tragen? Bei Dateien eines Vorgangs entscheidet der
    Vorgang (``grund``), sonst (Dateien einer Sitzung) ihr eigener Text; eine Abfrage, gemerkt.
    """
    from insight_core.models import OParlFile

    if getattr(datei, "paper_id", None):
        return bool(grund(datei.paper))
    schluessel = f"personenbezug:datei:{datei.pk}:{getattr(datei, 'updated_at', '')}"
    gemerkt = cache.get(schluessel)
    if gemerkt is None:
        gemerkt = OParlFile.objects.filter(mit_angaben_q(), pk=datei.pk).exists()
        cache.set(schluessel, gemerkt, _MERKEN_SEKUNDEN)
    return bool(gemerkt)


def ohne_volltext(paper: Any, texte: Any = (), dokumente_mit_angaben: bool | None = None) -> bool:
    """
    Gehört der Volltext nicht in den Suchindex? Für das Dokument eines Vorgangs und für jede seiner Dateien gleich:
    nach Art und Titel des Vorgangs, nach den übergebenen Texten und nach allen Dokumenten des Vorgangs. Nennt eine
    Anlage ein Geburtsdatum, steht auch der Text der übrigen nicht im Index. ``paper`` darf fehlen (Datei einer
    Sitzung): Dann entscheidet nur ihr eigener Text.

    ``dokumente_mit_angaben``: Ergebnis der Prüfung aller Dokumente, wenn der Aufrufer es schon kennt (der Aufbau des
    Index ermittelt es je Abschnitt in derselben Abfrage, ``search_projection``); sonst eine eigene Abfrage
    (``_dokumente_mit_angaben``).
    """
    art, titel = (getattr(paper, "paper_type", None), getattr(paper, "name", None)) if paper is not None else ("", "")
    if _regeln.ohne_volltext(art, titel, texte):
        return True
    if dokumente_mit_angaben is not None:
        return dokumente_mit_angaben
    return paper is not None and getattr(paper, "pk", None) is not None and _dokumente_mit_angaben(paper)
