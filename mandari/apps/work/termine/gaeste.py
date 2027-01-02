# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gäste ohne Konto in Terminumfragen (Issue #1489, Schritt 2).

Wer eine Umfrage ändern darf, schaltet einen Link für Gäste ein (Befehl ``work.appointment_poll.share_link``) und kann
ihn jederzeit widerrufen (``.revoke_link``); ein neuer Link ersetzt den alten. Der Link ist mit ``SECRET_KEY``
signiert und nennt Kennung und Version der Umfrage (``link_token``); eine Token-Spalte gibt es nicht. Ein neuer Link
oder der Widerruf erhöht die Version, ältere Links gelten dann nicht mehr. Solange der Link gilt, zeigt ihn die Seite
der Umfrage allen, die sie ändern dürfen.

Wer den Link hat, sieht nur diese Umfrage: Titel, Ort, Beschreibung und die Vorschläge, nie die Namen oder Antworten
der Mitglieder, nie andere Inhalte der Organisation. Er antwortet mit einem Namen je Vorschlag mit „Ja“, „Wenn nötig“
oder „Nein“ und erhält einen eigenen Link (signiert über seine Kennung), mit dem er die Antwort bis zur Frist ändert.
Ob er die Zahl der Zusagen sieht, folgt der Einstellung der Umfrage (``ergebnis_sichtbar``). Wird der Link
widerrufen, enden auch die eigenen Links der Gäste; ihre Antworten bleiben in der Umfrage stehen.

Kein Befehl für die Antwort eines Gastes (``docs/adr/20261128-api-first-ohne-ausnahme.md``, Abgrenzung wie bei der
Eingangsbestätigung #580): Der Gast antwortet ohne Anmeldung und ohne Person in Work, der signierte Link ist das
einzige Recht. Geschrieben wird nur über diesen Dienst, nie in der View, und jede Antwort steht im Prüfprotokoll der
Organisation.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any, Final

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpRequest
from django.urls import reverse
from django.utils import timezone

from apps.common.cache_ausfall import lesen_streng

from .models import Terminumfrage, UmfrageGast, UmfrageGastAntwort, VorschlagAntwort

#: Längste Eingabe für den Namen eines Gastes
NAME_MAX: Final = 100
#: Aufrufe der Gastseiten je IP-Adresse und Zeitfenster; gefälschte Signaturen zählen strenger (widerrufene oder
#: veraltete Links nicht, sonst sperrten Link-Prüfer alter Mails eine ganze Adresse)
AUFRUFE: Final = 120
AUFRUFE_FENSTER: Final = 600
FEHLER: Final = 30
FEHLER_FENSTER: Final = 3600

NAME_FEHLT: Final = "Bitte geben Sie Ihren Namen an."
KEINE_WAHL: Final = "Bitte antworten Sie auf mindestens einen Vorschlag."
GESCHLOSSEN: Final = "Die Umfrage nimmt keine Antworten mehr an."

WAHLEN: Final = frozenset({VorschlagAntwort.JA, VorschlagAntwort.NOTFALLS, VorschlagAntwort.NEIN})


# =============================================================================
# Link für Gäste
# =============================================================================


#: Salz der signierten Links (Link der Umfrage, eigener Link eines Gastes)
SALZ_LINK: Final = "work.terminumfrage.gastlink"
SALZ_GAST: Final = "work.terminumfrage.gast"


def link_setzen(umfrage: Terminumfrage) -> None:
    """Neuen Link für Gäste einschalten; ein bisheriger Link gilt nicht mehr (neue Version)."""
    umfrage.gast_link_version += 1
    umfrage.gast_link_seit = timezone.now()
    umfrage.save(update_fields=["gast_link_version", "gast_link_seit", "updated_at"])


def link_widerrufen(umfrage: Terminumfrage) -> bool:
    """Link für Gäste widerrufen; auch die eigenen Links der Gäste gelten dann nicht mehr. ``False`` ohne Link."""
    if umfrage.gast_link_seit is None:
        return False
    umfrage.gast_link_version += 1
    umfrage.gast_link_seit = None
    umfrage.save(update_fields=["gast_link_version", "gast_link_seit", "updated_at"])
    return True


def link_token(umfrage: Terminumfrage) -> str:
    """Signiertes Token des Links für Gäste (Kennung und Version der Umfrage)."""
    return signing.Signer(salt=SALZ_LINK).sign_object([str(umfrage.pk), umfrage.gast_link_version])


def gast_token(gast: UmfrageGast) -> str:
    """
    Signiertes Token des eigenen Links eines Gastes, gebunden an die Version des Links der Umfrage: Ein neuer Link oder
    der Widerruf beendet auch die eigenen Links der Gäste, ein später eingeschalteter Link belebt sie nicht wieder.
    """
    return signing.Signer(salt=SALZ_GAST).sign_object([str(gast.pk), gast.umfrage.gast_link_version])


def _adresse(name: str, token: str) -> str:
    pfad = reverse(name, kwargs={"token": token})
    return f"{str(getattr(settings, 'SITE_URL', '')).rstrip('/')}{pfad}"


def link(umfrage: Terminumfrage) -> str:
    """Adresse der Umfrage für Gäste; nur sinnvoll, solange der Link gilt (``gast_link_seit``)."""
    return _adresse("work:umfrage_gast", link_token(umfrage))


def eigener_link(gast: UmfrageGast) -> str:
    """Adresse, unter der ein Gast seine Antwort ändert."""
    return _adresse("work:umfrage_gast_antwort", gast_token(gast))


def signatur_gueltig(token: object, salz: str = SALZ_LINK) -> bool:
    """Trägt das Token eine gültige Signatur (auch wenn der Link inzwischen widerrufen ist)?"""
    return _entpacken(token, salz) is not None


def _entpacken(token: object, salz: str) -> list[Any] | None:
    if not isinstance(token, str) or not token or len(token) > 256:
        return None
    try:
        # Ohne Zeitstempel: Derselbe Link ergibt bei jeder Berechnung dieselbe Adresse
        daten = signing.Signer(salt=salz).unsign_object(token)
    except signing.BadSignature:
        return None
    return daten if isinstance(daten, list) and len(daten) == 2 else None


def umfrage_zum_link(token: object) -> Terminumfrage | None:
    """Umfrage zum Link für Gäste (gültige Signatur, aktuelle Version, Link aktiv, Organisation aktiv) oder ``None``."""
    daten = _entpacken(token, SALZ_LINK)
    if daten is None:
        return None
    kennung, version = daten
    try:
        return (
            Terminumfrage.objects.select_related("organization")
            .filter(
                pk=str(kennung),
                gast_link_version=int(version),
                gast_link_seit__isnull=False,
                organization__is_active=True,
            )
            .first()
        )
    except (ValueError, TypeError, ValidationError):
        return None


def gast_zum_link(token: object) -> UmfrageGast | None:
    """
    Gast zu seinem eigenen Link, solange der Link der Umfrage in derselben Version gilt (``gast_token``), sonst
    ``None``.
    """
    daten = _entpacken(token, SALZ_GAST)
    if daten is None:
        return None
    gast_id, version = daten
    try:
        return (
            UmfrageGast.objects.select_related("umfrage__organization")
            .filter(
                pk=str(gast_id),
                umfrage__gast_link_version=int(version),
                umfrage__gast_link_seit__isnull=False,
                umfrage__organization__is_active=True,
            )
            .first()
        )
    except (ValueError, TypeError, ValidationError):
        return None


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
    ein neuer Gast (eigener Link: ``eigener_link``). Wirft ``AntwortAbgelehntError``.
    """
    from apps.work.faction import audit

    # Unter derselben Zeilensperre wie das Festlegen: nach dem Abschluss keine Antwort mehr
    umfrage = Terminumfrage.objects.select_for_update().select_related("organization").get(pk=umfrage.pk)
    if not nimmt_antworten(umfrage) or umfrage.gast_link_seit is None:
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
    # Nur Antworten der Gefragten (wie die Übersicht der Mitglieder)
    gefragte = umfrage.teilnahmen.values("membership_id")
    for vorschlag_id, wahl in VorschlagAntwort.objects.filter(
        vorschlag__umfrage=umfrage, membership_id__in=gefragte
    ).values_list("vorschlag_id", "wahl"):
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
    if int(lesen_streng(f"work-umfrage-gast:fehler:{ip}", 0) or 0) >= FEHLER:
        return True
    return _zaehlen(f"work-umfrage-gast:aufrufe:{ip}", AUFRUFE_FENSTER) > AUFRUFE


def fehler_merken(request: HttpRequest) -> None:
    from apps.accounts.two_factor_policy import client_ip

    _zaehlen(f"work-umfrage-gast:fehler:{client_ip(request) or 'unbekannt'}", FEHLER_FENSTER)
