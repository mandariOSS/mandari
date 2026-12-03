# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Work-Teil der Präsentation „Demo-Drehbuch“ (``setup_demo_praesentation``, Issue #1588).

Die Musterfraktion bekommt einen Antrag im Entwurf, den sie im Drehbuch bei der Verwaltung einreicht, und ist über
einen Einreichungs-Token mit dem Demo-Mandanten verbunden. Ein erneuter Lauf nimmt eine Einreichung aus der Probe
zurück; den Eingang beim Sitzungsdienst entfernt dessen Funktion (``apps.session.demodaten.drehbuch``).
"""

from __future__ import annotations

from typing import Any, cast

from apps.common.feldverschluesselung import aktualisieren_oder_anlegen, erster_mit, pks_mit
from apps.tenants.models import Membership, Organization
from apps.work.motions import ris_submission
from apps.work.motions.models import AdministrationConnection, Motion

ANTRAG_TITEL = "Antrag: Inklusiver Spielplatz im Musterviertel (Demo)"
#: Titel des Drehbuch-Antrags bis Oktober 2026 – das Aufräumen entfernt ihn in älteren Demo-Datenbanken mit
ANTRAG_TITEL_FRUEHER = ("Antrag: Tempo 30 vor der Grundschule am Musterweg (Demo)",)
ANTRAG_INHALT = (
    "<h2>Antrag: Inklusiver Spielplatz im Musterviertel</h2>"
    "<h3>Beschlussvorschlag</h3>"
    "<p>Die Verwaltung wird beauftragt, auf der städtischen Brachfläche an der Ecke Musterweg/Lindenstraße einen "
    "inklusiven Spielplatz für Kinder von zwei bis zwölf Jahren zu planen und dem Ausschuss für Bauen und Verkehr "
    "einen Entwurf mit Kostenschätzung vorzulegen. Kinder und Eltern aus dem Viertel werden an der Planung "
    "beteiligt.</p>"
    "<h3>Begründung</h3>"
    "<p>Im Musterviertel leben rund 900 Kinder unter zwölf Jahren. Der nächste Spielplatz liegt mehr als einen "
    "Kilometer entfernt am Stadtpark, auf dem Weg dorthin liegen zwei Hauptstraßen. Die Fläche an der "
    "Lindenstraße gehört der Stadt und liegt seit Jahren brach. Ein inklusiver Spielplatz mit barrierefreien "
    "Wegen, Sand- und Wasserspiel und Schattenplätzen gibt allen Kindern einen Ort zum Spielen, auch Kindern im "
    "Rollstuhl.</p>"
    "<h3>Finanzielle Auswirkungen</h3>"
    "<p>Planung ca. 25.000 Euro brutto aus dem Budget für Spiel- und Freiflächen; die Baukosten ermittelt die "
    "Verwaltung mit dem Entwurf.</p>"
)


def verbindung_nutzbar(fraktion: Organization, mandant: Any) -> bool:
    """Ist die Fraktion schon nutzbar mit dem Mandanten verbunden (dann bleibt die Verbindung, wie sie ist)?"""
    bestehend = AdministrationConnection.objects.filter(organization=fraktion, tenant=mandant, is_active=True).first()
    return bestehend is not None and bool(ris_submission.connection_state(bestehend)[0])


def verbinden(fraktion: Organization, roh: str, vorsitz: Membership) -> None:
    """Die Fraktion mit dem Einreichungs-Token (Klartext) verbinden, wie über die Seite „Verwaltung verbinden“."""
    ris_submission.connect_with_token(fraktion, roh, vorsitz)


def verbindung_entfernen(fraktion: Organization, mandant_slug: str) -> int:
    """Verbindung der Fraktion zum Mandanten löschen; liefert die Zahl der gelöschten Objekte."""
    anzahl, _ = AdministrationConnection.objects.filter(organization=fraktion, tenant__slug=mandant_slug).delete()
    return int(anzahl)


def drehbuch_antrag(fraktion: Organization) -> Motion | None:
    """Der Drehbuch-Antrag der Fraktion, falls vorhanden."""
    return erster_mit(Motion.objects.filter(organization=fraktion), "title", ANTRAG_TITEL)


def drehbuch_antraege(fraktion: Organization) -> list[Motion]:
    """Drehbuch-Anträge der Fraktion, auch mit früherem Titel (zum Aufräumen)."""
    alle = Motion.objects.filter(organization=fraktion)
    return list(alle.filter(pk__in=pks_mit(alle, "title", (ANTRAG_TITEL, *ANTRAG_TITEL_FRUEHER))))


def verwaltungsereignisse_entfernen(antrag: Motion) -> None:
    """Rückmeldungen der Verwaltung zum Antrag löschen (Probe zurücksetzen); den Eingang räumt der Sitzungsdienst."""
    antrag.administration_events.all().delete()


def antrag_entfernen(antrag: Motion) -> None:
    """Antrag löschen."""
    antrag.delete()


def drehbuch_antrag_anlegen(fraktion: Organization, vorsitz: Membership) -> Motion:
    """Drehbuch-Antrag im Entwurf, ohne Einreichung; ein bestehender wird auf diesen Stand zurückgesetzt."""
    antrag, _ = aktualisieren_oder_anlegen(
        Motion.objects,
        "title",
        ANTRAG_TITEL,
        organization=fraktion,
        defaults={
            "motion_type": "motion",
            "status": "draft",
            "visibility": "organization",
            "author": vorsitz,
            "responsible": vorsitz,
            "summary": "Entwurf: inklusiver Spielplatz auf der Brachfläche an der Lindenstraße im Musterviertel.",
            "folder": None,
            "session_application": None,
            "administration_status": "",
            "submitted_at": None,
        },
    )
    cast(Any, antrag).set_content_encrypted(ANTRAG_INHALT)
    antrag.save()
    return antrag
