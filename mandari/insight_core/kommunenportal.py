# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gebuchtes Bürgerportal einer Kommune zur Laufzeit (Epic #2040): Erscheinungsbild, Links und Vorschau.

``laden`` liefert den fertigen Stand eines Portals (``Portalgestaltung``) aus dem Cache: Jede Seite im Portal einer
Kommune braucht ihn, geändert wird er selten. Speichern im Admin verwirft ihn sofort (``vergessen``). Jeder Stand trägt
dafür die Fassung, die beim Lesen der Datenbank galt: Was eine gleichzeitige Anfrage noch aus dem alten Stand ablegt, passt
nicht mehr dazu und zählt nicht.

**Vorschau:** Ein nicht freigeschaltetes Portal zeigt sein Erscheinungsbild nur, wer den Vorschau-Link hat
(``/insight/k/<slug>/vorschau/<zeichen>/``). Das Zeichen ist signiert und läuft nach ``VORSCHAU_TAGE`` ab; die Sitzung
des Browsers merkt sich die Kommune, bis man die Vorschau beendet. Zu sehen sind dieselben öffentlichen Daten.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.db import transaction
from django.urls import reverse
from django.utils.safestring import SafeString, mark_safe

from . import gestaltung
from .models_portal import Kommunenportal, Verweis, verweise_lesen

if TYPE_CHECKING:
    from django.db.models.fields.files import FieldFile
    from django.http import HttpRequest

    from .models import OParlBody

CACHE_SECONDS: Final = 300
#: Erhöhen, wenn sich die Felder von ``Portalgestaltung`` oder das erzeugte CSS ändern (alte Stände im Cache)
FASSUNG: Final = 3
#: Im Cache für „diese Kommune hat kein eigenes Portal“ (``None`` heißt dort: nicht bekannt)
_KEINS: Final = "kein"

VORSCHAU_SESSION_KEY: Final = "insight_portal_vorschau"
VORSCHAU_TAGE: Final = 30
_SALT: Final = "insight_core.kommunenportal.vorschau"


@dataclass(frozen=True)
class Portalgestaltung:
    """Stand eines gebuchten Portals, fertig für die Vorlagen (``insight_portal.gestaltung``)."""

    #: Kennung des Portals (``Kommunenportal.pk``)
    kennung: str
    aktiv: bool
    titel: str
    zeile: str
    #: Neben dem Logo; trägt es den Namen der Kommune schon, steht er dort nicht noch einmal
    kopf_titel: str
    kopf_zeile: str
    logo_alt: str
    startseite_titel: str
    kopf_oben: bool
    kopf_dunkel: bool
    fuss_dunkel: bool
    dunkler_modus: bool
    css_text: str
    farbe: str | None
    logo_url: str
    logo_dunkel_url: str
    favicon_url: str
    vorschaubild_url: str
    website_url: str
    #: Kontakt, Leichte Sprache, Gebärdensprache: im Kopf und im Fuß
    service_links: tuple[Verweis, ...] = ()
    #: Impressum, Datenschutz, Barrierefreiheit der Kommune
    pflichtlinks: tuple[Verweis, ...] = ()
    weitere_links: tuple[Verweis, ...] = ()
    datenschutz_url: str = ""
    bereiche_aus: frozenset[str] = field(default_factory=frozenset)
    startseite_aus: frozenset[str] = field(default_factory=frozenset)
    ki_recherche: bool = False
    ki_antworten_am_tag: int = 0
    suche_bedeutung: bool = False

    @property
    def html_attribute(self) -> SafeString:
        """Schalter am ``<html>`` für ``portal-kommune.css`` und ``insight-shell.ts``; nur feste Wörter."""
        attribute = ["data-kommunenportal", f'data-portal-aufbau="{"kopf" if self.kopf_oben else "leiste"}"']
        attribute += [
            f'data-portal-{name}="farbig"' for name in ("kopf", "fuss") if f"--portal-{name}:" in self.css_text
        ]
        if "--portal-streifen:" in self.css_text:
            attribute.append("data-portal-streifen")
        if not self.dunkler_modus:
            attribute.append('data-dunkelmodus="aus"')
        return mark_safe(" ".join(attribute))  # nur die Wörter oben

    @property
    def css(self) -> SafeString:
        # Sicher: Werte beim Speichern geprüft, eigene Regeln ohne „<“ (gestaltung.css, models_portal.css_pruefen)
        return mark_safe(self.css_text)


#: Schalter „Suche nach Bedeutung“ der freigeschalteten Portale je Kommune (``sucht_nach_bedeutung``)
_BEDEUTUNG: Final = f"insight_kommunenportale_bedeutung:{FASSUNG}"


def _schluessel(body_id: Any) -> str:
    return f"insight_kommunenportal:{FASSUNG}:{body_id}"


def _fassung_schluessel(bereich: Any) -> str:
    return f"insight_kommunenportal_fassung:{bereich}"


def _gemerkt(schluessel: str, bereich: Any, lesen: Callable[[], Any]) -> Any:
    """Wert aus dem Cache, sonst aus ``lesen``; abgelegt mit der Fassung des Bereichs, die vor dem Lesen galt."""
    fassung_schluessel = _fassung_schluessel(bereich)
    werte = cache.get_many([schluessel, fassung_schluessel])
    fassung = werte.get(fassung_schluessel, "")
    abgelegt, wert = werte.get(schluessel, (None, None))
    if wert is None or abgelegt != fassung:
        wert = lesen()
        cache.set(schluessel, (fassung, wert), CACHE_SECONDS)
    return wert


def vergessen(body_id: Any) -> None:
    """Zwischengespeicherten Stand nach dem Commit verwerfen."""
    neu = {_fassung_schluessel(bereich): uuid.uuid4().hex for bereich in (body_id, _BEDEUTUNG)}
    # Die Fassung muss jeden Stand überleben, der noch die vorige trägt
    transaction.on_commit(lambda: cache.set_many(neu, 2 * CACHE_SECONDS))


def _adresse(datei: FieldFile) -> str:
    return datei.url if datei else ""


def _links(*paare: tuple[str, str]) -> tuple[Verweis, ...]:
    return tuple(Verweis(titel, url) for titel, url in paare if url)


def aus_portal(portal: Kommunenportal, body: OParlBody) -> Portalgestaltung:
    """Angaben der Kommune für die Vorlagen aufbereiten."""
    name = str(body.get_display_name())
    titel, zeile = portal.titel or name, portal.zeile or (name if portal.titel else "Bürgerportal")
    im_logo = bool(portal.logo_mit_namen and portal.logo)
    return Portalgestaltung(
        kennung=str(portal.pk),
        aktiv=portal.aktiv,
        titel=titel,
        zeile=zeile,
        kopf_titel=(portal.titel or "Bürgerportal") if im_logo else titel,
        kopf_zeile=portal.zeile if im_logo else zeile,
        logo_alt=name if im_logo else "",
        startseite_titel=portal.startseite_titel,
        kopf_oben=portal.aufbau == Kommunenportal.Aufbau.KOPF,
        kopf_dunkel=gestaltung.ist_dunkel(portal.kopf_farbe),
        fuss_dunkel=gestaltung.ist_dunkel(portal.fuss_farbe),
        dunkler_modus=portal.dunkler_modus,
        css_text=gestaltung.css(portal),
        farbe=gestaltung.farbe(portal.farbe),
        logo_url=_adresse(portal.logo),
        logo_dunkel_url=_adresse(portal.logo_dunkel),
        favicon_url=_adresse(portal.favicon),
        vorschaubild_url=_adresse(portal.vorschaubild),
        website_url=portal.website_url or body.website or "",
        service_links=_links(
            ("Leichte Sprache", portal.leichte_sprache_url),
            ("Gebärdensprache", portal.gebaerdensprache_url),
            ("Kontakt", portal.kontakt_url),
        ),
        pflichtlinks=_links(
            ("Impressum", portal.impressum_url),
            ("Datenschutz", portal.datenschutz_url),
            ("Barrierefreiheit", portal.barrierefreiheit_url),
        ),
        weitere_links=verweise_lesen(portal.weitere_links),
        datenschutz_url=portal.datenschutz_url,
        bereiche_aus=frozenset(portal.bereiche_aus or ()),
        startseite_aus=frozenset(portal.startseite_aus or ()),
        ki_recherche=portal.ki_recherche,
        ki_antworten_am_tag=portal.ki_antworten_am_tag,
        suche_bedeutung=portal.suche_bedeutung,
    )


def laden(body: OParlBody) -> Portalgestaltung | None:
    """Portal der Kommune, auch ein noch nicht freigeschaltetes; ``None``, wenn sie keines gebucht hat."""

    def lesen() -> Portalgestaltung | str:
        portal = Kommunenportal.objects.filter(body_id=body.pk).first()
        return aus_portal(portal, body) if portal is not None else _KEINS

    stand = _gemerkt(_schluessel(body.pk), body.pk, lesen)
    return stand if isinstance(stand, Portalgestaltung) else None


def fuer_anfrage(body: OParlBody, *, vorschau: bool) -> Portalgestaltung | None:
    """Portal, das diese Anfrage zeigen darf: freigeschaltet oder in der Vorschau."""
    portal = laden(body)
    return portal if portal is not None and (portal.aktiv or vorschau) else None


# ---------------------------------------------------------------------------
# KI-Assistent und Suche
# ---------------------------------------------------------------------------


def assistent_an(portal: Portalgestaltung | None) -> bool:
    """
    Bietet die Seite den KI-Assistenten an? Im gebuchten Portal entscheidet die Kommune (``ki_recherche``), im
    gemeinsamen die Installation (``INSIGHT_KI_ASSISTENT``). Ob ein Anbieter eingerichtet ist, prüft die Chatseite.
    """
    return portal.ki_recherche if portal is not None else bool(getattr(settings, "INSIGHT_KI_ASSISTENT", True))


def sucht_nach_bedeutung(body_id: Any) -> bool | None:
    """
    Schalter „Suche nach Bedeutung“ am freigeschalteten Portal der Kommune; ``None`` ohne ein solches Portal
    (``insight_search.vektor.suche.aktiv``).
    """

    def lesen() -> dict[str, bool]:
        portale = Kommunenportal.objects.filter(aktiv=True).values_list("body_id", "suche_bedeutung")
        return {str(kennung): an for kennung, an in portale}

    schalter: dict[str, bool] = _gemerkt(_BEDEUTUNG, _BEDEUTUNG, lesen)
    return schalter.get(str(body_id))


# ---------------------------------------------------------------------------
# Vorschau
# ---------------------------------------------------------------------------


def vorschau_pfad(body: OParlBody) -> str:
    """Vorschau-Link für die Kommune, ab jetzt ``VORSCHAU_TAGE`` gültig; leer ohne Slug."""
    if not body.slug:
        return ""
    zeichen = signing.dumps(str(body.pk), salt=_SALT)
    return reverse("insight_core:insight:portal_preview", kwargs={"slug": body.slug, "zeichen": zeichen})


def vorschau_gueltig(zeichen: str, body: OParlBody) -> bool:
    try:
        wert = signing.loads(zeichen, salt=_SALT, max_age=VORSCHAU_TAGE * 24 * 3600)
    except signing.BadSignature:
        return False
    return bool(wert == str(body.pk))


def in_vorschau(request: HttpRequest, body: OParlBody) -> bool:
    session = getattr(request, "session", None)
    return session is not None and session.get(VORSCHAU_SESSION_KEY) == str(body.pk)


def vorschau_beginnen(request: HttpRequest, body: OParlBody) -> None:
    request.session[VORSCHAU_SESSION_KEY] = str(body.pk)


def vorschau_beenden(request: HttpRequest) -> None:
    request.session.pop(VORSCHAU_SESSION_KEY, None)
