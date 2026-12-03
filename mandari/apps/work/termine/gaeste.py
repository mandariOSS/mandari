# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gäste ohne Konto in Terminumfragen (Issue #1489, Schritt 2).

Wer eine Umfrage ändern darf, erzeugt einen Link für Gäste (Befehl ``work.appointment_poll.share_link``) und kann ihn
jederzeit widerrufen (``.revoke_link``); ein neuer Link ersetzt den alten. Vom Token steht nur der SHA-256-Hash in der
Datenbank (``apps.common.tokens``), den Link zeigt die Seite einmal nach dem Erzeugen.

Wer den Link hat, sieht nur diese Umfrage: Titel, Ort, Beschreibung und die Vorschläge, nie die Namen oder Antworten
der Mitglieder, nie andere Inhalte der Organisation. Er antwortet mit einem Namen je Vorschlag mit „Ja“, „Wenn nötig“
oder „Nein“ und erhält einen eigenen Link (ebenfalls nur als Hash gespeichert), mit dem er die Antwort bis zur Frist
ändert. Ob er die Zahl der Zusagen sieht, folgt der Einstellung der Umfrage (``ergebnis_sichtbar``). Wird der Link
widerrufen, enden auch die eigenen Links der Gäste; ihre Antworten bleiben in der Umfrage stehen.

Kein Befehl für die Antwort eines Gastes (``docs/adr/20261128-api-first-ohne-ausnahme.md``, Abgrenzung wie bei der
Eingangsbestätigung #580): Der Gast antwortet ohne Anmeldung und ohne Person in Work, das Token ist das einzige Recht.
Geschrieben wird nur über diesen Dienst, nie in der View, und jede Antwort steht im Prüfprotokoll der Organisation.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any, Final

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone

from apps.common.tokens import find_by_token, hash_token

from .models import Terminumfrage, UmfrageGast, UmfrageGastAntwort, VorschlagAntwort

#: Längste Eingabe für den Namen eines Gastes
NAME_MAX: Final = 100
#: Aufrufe der Gastseiten je IP-Adresse und Zeitfenster, ungültige Tokens zählen strenger
AUFRUFE: Final = 120
AUFRUFE_FENSTER: Final = 600
FEHLER: Final = 20
FEHLER_FENSTER: Final = 3600

NAME_FEHLT: Final = "Bitte geben Sie Ihren Namen an."
KEINE_WAHL: Final = "Bitte antworten Sie auf mindestens einen Vorschlag."
GESCHLOSSEN: Final = "Die Umfrage nimmt keine Antworten mehr an."

WAHLEN: Final = frozenset({VorschlagAntwort.JA, VorschlagAntwort.NOTFALLS, VorschlagAntwort.NEIN})


# =============================================================================
# Link für Gäste
# =============================================================================


def link_setzen(umfrage: Terminumfrage, token: str) -> None:
    """Neuen Link für Gäste setzen (Hash des Tokens); der bisherige Link gilt nicht mehr."""
    umfrage.gast_token = hash_token(token)
    umfrage.gast_link_seit = timezone.now()
    umfrage.save(update_fields=["gast_token", "gast_link_seit", "updated_at"])


def link_widerrufen(umfrage: Terminumfrage) -> bool:
    """Link für Gäste widerrufen; auch die eigenen Links der Gäste gelten dann nicht mehr. ``False`` ohne Link."""
    if not umfrage.gast_token:
        return False
    umfrage.gast_token = None
    umfrage.gast_link_seit = None
    umfrage.save(update_fields=["gast_token", "gast_link_seit", "updated_at"])
    return True


def _adresse(name: str, token: str) -> str:
    pfad = reverse(name, kwargs={"token": token})
    return f"{str(getattr(settings, 'SITE_URL', '')).rstrip('/')}{pfad}"


def link(token: str) -> str:
    """Adresse der Umfrage für Gäste zum Token."""
    return _adresse("work:umfrage_gast", token)


def eigener_link(token: str) -> str:
    """Adresse, unter der ein Gast seine Antwort ändert."""
    return _adresse("work:umfrage_gast_antwort", token)


def umfrage_zum_link(token: object) -> Terminumfrage | None:
    """Umfrage zum Link für Gäste (aktive Organisation) oder ``None``."""
    return find_by_token(
        Terminumfrage.objects.filter(organization__is_active=True, gast_token__isnull=False).select_related(
            "organization"
        ),
        token,
        "gast_token",
    )


def gast_zum_link(token: object) -> UmfrageGast | None:
    """Gast zu seinem eigenen Link, solange die Umfrage einen Link für Gäste hat, sonst ``None``."""
    return find_by_token(
        UmfrageGast.objects.filter(
            umfrage__organization__is_active=True, umfrage__gast_token__isnull=False
        ).select_related("umfrage__organization"),
        token,
        "token",
    )


# =============================================================================
# Antworten und Sichtbarkeit
# =============================================================================


def frist_vorbei(umfrage: Terminumfrage, heute: date | None = None) -> bool:
    return umfrage.antwort_bis is not None and (heute or timezone.localdate()) > umfrage.antwort_bis


def nimmt_antworten(umfrage: Terminumfrage) -> bool:
    """Gäste antworten, solange die Umfrage offen ist und die Frist nicht vorbei."""
    return umfrage.abgeschlossen_am is None and not frist_vorbei(umfrage)


def ergebnis_sichtbar(umfrage: Terminumfrage, *, hat_geantwortet: bool) -> bool:
    """Sieht jemand ohne Recht zum Ändern die Antworten der anderen? Nach der Einstellung der Umfrage."""
    if umfrage.ergebnis_sichtbar == Terminumfrage.ERGEBNIS_NACH_ANTWORT:
        return hat_geantwortet or umfrage.abgeschlossen_am is not None
    if umfrage.ergebnis_sichtbar == Terminumfrage.ERGEBNIS_NACH_FRIST:
        return umfrage.abgeschlossen_am is not None or frist_vorbei(umfrage)
    return True


class AntwortAbgelehntError(ValueError):
    """Antwort eines Gastes abgelehnt; der Text steht so auf der Seite."""


@transaction.atomic
def antworten(
    umfrage: Terminumfrage, name: str, wahlen: Mapping[str, str], gast: UmfrageGast | None = None
) -> UmfrageGast:
    """
    Antwort eines Gastes speichern (``wahlen``: Kennung des Vorschlags → ja, notfalls oder nein). Ohne ``gast`` entsteht
    ein neuer Gast; sein eigener Link steht danach einmal in ``plain_token``. Wirft ``AntwortAbgelehntError``.
    """
    from apps.work.faction import audit

    # Unter derselben Zeilensperre wie das Festlegen: nach dem Abschluss keine Antwort mehr
    umfrage = Terminumfrage.objects.select_for_update().select_related("organization").get(pk=umfrage.pk)
    if not nimmt_antworten(umfrage) or not umfrage.gast_token:
        raise AntwortAbgelehntError(GESCHLOSSEN)
    name = " ".join(str(name or "").split())[:NAME_MAX]
    if not name:
        raise AntwortAbgelehntError(NAME_FEHLT)
    vorschlaege = {str(v.pk): v for v in umfrage.vorschlaege.all()}
    gueltig = {kennung: wahl for kennung, wahl in wahlen.items() if kennung in vorschlaege and wahl in WAHLEN}
    if not gueltig:
        raise AntwortAbgelehntError(KEINE_WAHL)
    neu = gast is None
    if gast is None:
        gast = UmfrageGast(umfrage=umfrage)
        gast.issue_token()
    ablage: Any = gast  # Verschlüsselungsmethoden ohne Typangaben
    ablage.set_name_encrypted(name)
    gast.save()
    for kennung, wahl in gueltig.items():
        UmfrageGastAntwort.objects.update_or_create(gast=gast, vorschlag=vorschlaege[kennung], defaults={"wahl": wahl})
    # Prüfprotokoll der Organisation: ohne Namen und ohne Titel
    audit.log_event(
        "participation",
        umfrage,
        organization=umfrage.organization,
        membership=None,
        changes={"gast": str(gast.pk), "antworten": len(gueltig), "neu": neu},
        object_repr="Terminumfrage",
    )
    return gast


def namen(gaeste: list[UmfrageGast]) -> dict[Any, str]:
    """Entschlüsselte Namen der Gäste, gekennzeichnet als Gast."""
    ergebnis = {}
    for gast in gaeste:
        ablage: Any = gast
        ergebnis[gast.pk] = f"{ablage.get_name_decrypted() or 'Gast'} (Gast)"
    return ergebnis


def zaehlen(umfrage: Terminumfrage) -> dict[Any, dict[str, int]]:
    """Je Vorschlag die Zahl der Antworten je Wahl, von Mitgliedern und Gästen (ohne Namen)."""
    zahlen: dict[Any, dict[str, int]] = {}
    for vorschlag in umfrage.vorschlaege.all():
        zahlen[vorschlag.pk] = dict.fromkeys(WAHLEN, 0)
    for vorschlag_id, wahl in VorschlagAntwort.objects.filter(vorschlag__umfrage=umfrage).values_list(
        "vorschlag_id", "wahl"
    ):
        if vorschlag_id in zahlen and wahl in WAHLEN:
            zahlen[vorschlag_id][wahl] += 1
    for vorschlag_id, wahl in UmfrageGastAntwort.objects.filter(vorschlag__umfrage=umfrage).values_list(
        "vorschlag_id", "wahl"
    ):
        if vorschlag_id in zahlen and wahl in WAHLEN:
            zahlen[vorschlag_id][wahl] += 1
    return zahlen


# =============================================================================
# Schutz der öffentlichen Seiten
# =============================================================================


def _zaehlen(schluessel: str, fenster: int) -> int:
    if cache.add(schluessel, 1, timeout=fenster):
        return 1
    try:
        return int(cache.incr(schluessel))
    except ValueError:
        cache.add(schluessel, 1, timeout=fenster)
        return 1


def gedrosselt(request: HttpRequest) -> bool:
    """Zu viele Aufrufe oder ungültige Links von dieser Adresse?"""
    from apps.accounts.two_factor_policy import client_ip

    ip = client_ip(request) or "unbekannt"
    if int(cache.get(f"work-umfrage-gast:fehler:{ip}", 0) or 0) >= FEHLER:
        return True
    return _zaehlen(f"work-umfrage-gast:aufrufe:{ip}", AUFRUFE_FENSTER) > AUFRUFE


def fehler_merken(request: HttpRequest) -> None:
    from apps.accounts.two_factor_policy import client_ip

    _zaehlen(f"work-umfrage-gast:fehler:{client_ip(request) or 'unbekannt'}", FEHLER_FENSTER)
