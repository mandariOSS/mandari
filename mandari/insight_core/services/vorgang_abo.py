# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mail bei Neuem zu einem Vorgang (Issue #2025): eintragen, bestätigen, versenden, beenden.

Ohne Konto, bestätigt über einen Link aus dem Postfach (Double-Opt-in). Was „neu“ ist, sagen dieselben Ereignisse wie
im Feed „Neues zu diesem Vorgang“ (``feed_eintraege.neues_zum_vorgang``). Jedes trägt eine feste Kennung; ein Abo merkt
sich, welche die Person kennt. Mit der Bestätigung gilt alles bis dahin als bekannt.

**Versand:** Der Zeitplan ``vorgang_abos_versenden`` läuft morgens. Je Adresse geht höchstens eine Mail am Tag raus
(``zuletzt_am``), auch bei mehreren Vorgängen. Ereignisse, die mehr als ``NEU_TAGE`` zurückliegen, meldet er nicht: Holt der Abruf einen
alten Bestand nach, ist das keine Neuigkeit. Zurückgenommene Vorgänge und Kommunen, die pausiert, zurückgenommen oder
im Archiv sind, bleiben still. Liegt die Mail im Postausgang, prüft :func:`noch_zustellen` vor dem Versand, ob es das
Abo noch gibt.

**Daten:** Adresse verschlüsselt mit eigenem Schlüssel je Abo (``models.AdressAbo``). Abmelden löscht das Abo samt
Schlüssel sofort, ein unbestätigtes löscht :func:`aufraeumen` nach ``UNBESTAETIGT_TAGE``. Der Link „Alle abbestellen“
trägt den signierten Index der Adresse statt des Tokens eines Abos: Er gilt auch, wenn dieses Abo schon beendet ist.

Schalter ``INSIGHT_VORGANG_MAILS_ENABLED`` (Standard aus): Ohne ihn gibt es weder Formular noch Mails; Abmelden geht
immer.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from itertools import groupby
from typing import Any, Final

from django.conf import settings
from django.core import signing
from django.db import transaction
from django.db.models import QuerySet
from django.urls import reverse
from django.utils import timezone

from apps.common import mail
from apps.common.email import render_email
from apps.common.feldverschluesselung import Unlesbar
from apps.common.mail import ereignisse as mailereignisse
from hub.ris import selectors as ris_selectors

from .. import portaldomains, publication
from ..models import OParlPaper, VorgangAbo, abo_email_index
from . import benachrichtigung, feed_eintraege
from .feeds import Eintrag, text

logger = logging.getLogger(__name__)

#: Mailart (Postausgang, ``MAIL_QUEUE``)
KIND: Final = "insight.vorgang"
#: Ältere Ereignisse sind keine Neuigkeit, auch wenn wir sie erst jetzt kennen
NEU_TAGE: Final = 180
UNBESTAETIGT_TAGE: Final = 14
#: So viele Ereignisse je Vorgang stehen in einer Mail; der Rest steht auf der Seite
JE_VORGANG: Final = 10
_BETREFF_ZEICHEN: Final = 90
#: Abos im Bezug einer Mail (``noch_zustellen``): je 33 Zeichen, die Spalte fasst 255
_ABOS_IM_BEZUG: Final = 7
_NEUES: Final = "neues"
_ALLE_SALT: Final = "insight.vorgang.alle-abmelden"


@dataclass(frozen=True)
class Neuigkeiten:
    """Block einer Mail: der Vorgang, seine neuen Ereignisse (neuestes zuerst) und der Link zum Abmelden."""

    abo: VorgangAbo
    betreff: str
    kommune: str
    adresse: str
    ereignisse: Sequence[Eintrag]
    weitere: int
    abmelden: str


def eingeschaltet() -> bool:
    return bool(getattr(settings, "INSIGHT_VORGANG_MAILS_ENABLED", False))


def abonnierbar(paper: OParlPaper | None) -> bool:
    """Kommt zu diesem Vorgang noch Neues? Nicht bei gelöschten Vorgängen, Pause, Rücknahme oder Archiv der Kommune."""
    return paper is not None and not paper.deleted and publication.body_state(paper.body_id) is None


def _basis(paper: OParlPaper | None = None) -> str:
    """Adresse des Portals in Mails: die eigene Domain der Kommune des Vorgangs, sonst die der Installation."""
    return portaldomains.basis_der_kommune(paper.body_id if paper is not None else None)


def _link(name: str, token: uuid.UUID, paper: OParlPaper) -> str:
    return _basis(paper) + reverse(f"insight_core:insight:{name}", kwargs={"token": token})


def _alle_link(email_index: str) -> str:
    # Gilt für alle Vorgänge der Adresse, auch in anderen Kommunen: deshalb bei der Installation
    kennung = signing.dumps(email_index, salt=_ALLE_SALT)
    return _basis() + reverse("insight_core:insight:vorgang_abo_alle_abmelden", kwargs={"kennung": kennung})


def _ereignisse(paper: OParlPaper) -> list[Eintrag]:
    return feed_eintraege.neues_zum_vorgang(
        paper, feed_eintraege.Adressen(_basis(paper)), body_slug=(paper.body.slug or "") if paper.body else ""
    )


# --- Eintragen, bestätigen, beenden ---------------------------------------------------------------------------------


def eintragen(paper: OParlPaper, email: str) -> tuple[VorgangAbo, bool]:
    """Abo anlegen; ``True``, wenn es schon bestätigt war (dann bleibt es unverändert und löst keine Mail aus)."""
    abo, _ = VorgangAbo.objects.get_or_create(
        paper_id=paper.pk,
        email_index=abo_email_index(email, VorgangAbo.EMAIL_INDEX_ZWECK),
        defaults={"email": email},
    )
    return abo, abo.confirmed


def bestaetigung_anfordern(abo: VorgangAbo, paper: OParlPaper) -> None:
    """Um Bestätigung bitten: als Ereignis für das Abonnement ``insight.benachrichtigung`` oder gleich per Mail."""
    if benachrichtigung.vorgang_abo(benachrichtigung.VORGANG_ABO_BESTAETIGUNG, abo, paper.body_id):
        return
    bestaetigung_senden(abo, paper)


def bestaetigung_laden(nutzlast: Mapping[str, Any], ausloeser: str) -> tuple[VorgangAbo, OParlPaper] | None:
    """Abonnement: das Abo, solange es auf die Bestätigung wartet und zum Vorgang noch Mails möglich sind."""
    abo = VorgangAbo.objects.filter(pk=str(nutzlast.get("paper_subscription") or ""), confirmed=False).first()
    paper = ris_selectors.paper_by_id(abo.paper_id) if abo is not None else None
    if abo is None or paper is None or not eingeschaltet() or not abonnierbar(paper):
        return None
    mailereignisse.lesbar(abo.email)
    return abo, paper


def bestaetigung_senden(abo: VorgangAbo, paper: OParlPaper, *, idempotency_key: str | None = None) -> bool:
    """
    Mail mit dem Bestätigungslink; ``False``, wenn sie nicht rausging (dann lässt sie sich neu anfordern). Aus dem
    Abonnement (``idempotency_key``) geht ein Fehler an den Auftrag, der dann wiederholt wird.
    """
    kontext = {
        "betreff": feed_eintraege.betreff(paper),
        "kommune": paper.body.get_display_name() if paper.body else "",
        "confirm_url": _link("vorgang_abo_bestaetigen", abo.token, paper),
        "vorgang_url": feed_eintraege.Adressen(_basis(paper)).vorgang(paper.pk),
        "tage": UNBESTAETIGT_TAGE,
    }
    html, klartext = render_email("emails/vorgang/bestaetigen.html", kontext)
    return mail.send(
        kind=KIND,
        subject="Bitte bestätigen: E-Mail bei Neuem zu einem Vorgang",
        body=klartext,
        html_body=html,
        from_email=getattr(settings, "INSIGHT_DIGEST_FROM_EMAIL", "") or None,
        to=[abo.email],
        idempotency_key=f"{idempotency_key}:bestaetigung" if idempotency_key else None,
        fail_silently=idempotency_key is None,
    )


def bestaetigen(abo: VorgangAbo, paper: OParlPaper) -> None:
    """Bestätigung aus dem Postfach; alles bis hierher gilt als bekannt."""
    abo.confirmed = True
    abo.confirmed_at = timezone.now()
    abo.gemeldet = [ereignis.kennung for ereignis in _ereignisse(paper)]
    abo.save(update_fields=["confirmed", "confirmed_at", "gemeldet"])


def beenden(abo: VorgangAbo) -> None:
    """Abo löschen, samt Schlüssel der Adresse."""
    abo.delete()


def alle_der_adresse(kennung: str) -> QuerySet[VorgangAbo]:
    """Abos zum Link „Alle abbestellen“; leer, wenn es keine mehr gibt oder die Signatur nicht stimmt."""
    try:
        email_index = signing.loads(kennung, salt=_ALLE_SALT)
    except signing.BadSignature:
        return VorgangAbo.objects.none()
    return VorgangAbo.objects.filter(email_index=email_index)


def alle_beenden(abos: QuerySet[VorgangAbo]) -> None:
    """Abos aus :func:`alle_der_adresse` löschen, samt Schlüsseln der Adresse."""
    abos.delete()


# --- Versand --------------------------------------------------------------------------------------------------------


def _vorgaenge(abos: Iterable[VorgangAbo]) -> dict[uuid.UUID, OParlPaper]:
    """Vorgänge der Abos, zu denen es noch Neues geben kann."""
    kennungen = {abo.paper_id for abo in abos}
    gefunden = (ris_selectors.paper_by_id(kennung) for kennung in kennungen)
    return {paper.pk: paper for paper in gefunden if paper is not None and abonnierbar(paper)}


def _neues(abo: VorgangAbo, paper: OParlPaper, ereignisse: Sequence[Eintrag], seit: datetime) -> Neuigkeiten | None:
    bekannt = set(abo.gemeldet)
    neu = [e for e in ereignisse if e.kennung not in bekannt and e.zeitpunkt >= seit]
    if not neu:
        return None
    neu.sort(key=lambda e: e.zeitpunkt, reverse=True)
    return Neuigkeiten(
        abo=abo,
        betreff=feed_eintraege.betreff(paper) or feed_eintraege.kennzeichen(paper),
        kommune=paper.body.get_display_name() if paper.body else "",
        adresse=feed_eintraege.Adressen(_basis(paper)).vorgang(paper.pk),
        ereignisse=neu[:JE_VORGANG],
        weitere=max(0, len(neu) - JE_VORGANG),
        abmelden=_link("vorgang_abo_abmelden", abo.token, paper),
    )


def noch_zustellen(bezug: str) -> bool:
    """
    Prüfung des Postausgangs vor jedem Versuch (``mail.vor_dem_versand``): Wer sich inzwischen abgemeldet hat, bekommt
    keine Mail mehr. Eine Sammelmail geht raus, solange eines ihrer Abos besteht. Bestätigungen gehen immer raus.
    """
    if not bezug.startswith(f"{_NEUES}:"):
        return True
    _, _, *abos = bezug.split(":")
    return eingeschaltet() and VorgangAbo.objects.filter(pk__in=abos).exists()


def _bezug(bloecke: Sequence[Neuigkeiten], tag: date) -> str:
    """Idempotenzschlüssel der Mail: Tag und Abos, so viele in die Spalte passen (255 Zeichen)."""
    return ":".join([_NEUES, tag.isoformat(), *(block.abo.pk.hex for block in bloecke[:_ABOS_IM_BEZUG])])


def _senden(adresse: str, bloecke: Sequence[Neuigkeiten], tag: date) -> None:
    erster = bloecke[0]
    betreff = (
        f"Neues zu „{text(erster.betreff, _BETREFF_ZEICHEN)}“"
        if len(bloecke) == 1
        else f"Neues zu {len(bloecke)} Vorgängen"
    )
    alle = _alle_link(str(erster.abo.email_index))
    html, klartext = render_email(
        "emails/vorgang/neues.html", {"betreff": betreff, "bloecke": bloecke, "alle_abmelden": alle}
    )
    mail.send(
        kind=KIND,
        subject=betreff,
        body=klartext,
        html_body=html,
        from_email=getattr(settings, "INSIGHT_DIGEST_FROM_EMAIL", "") or None,
        to=[adresse],
        idempotency_key=_bezug(bloecke, tag),
        headers={"List-Unsubscribe": f"<{alle}>", "List-Unsubscribe-Post": "List-Unsubscribe=One-Click"},
    )


def versenden(jetzt: datetime | None = None) -> int:
    """
    Je Adresse eine Mail mit allem Neuen zu ihren Vorgängen; Zahl der Mails. Scheitert eine, bleibt sie für morgen
    vorgemerkt, die übrigen gehen raus.
    """
    if not eingeschaltet():
        return 0
    jetzt = jetzt or timezone.now()
    seit, heute = jetzt - timedelta(days=NEU_TAGE), timezone.localdate(jetzt)
    abos = list(VorgangAbo.objects.filter(confirmed=True).order_by("email_index", "created_at"))
    vorgaenge = _vorgaenge(abos)
    ereignisse: dict[uuid.UUID, list[Eintrag]] = {pk: _ereignisse(paper) for pk, paper in vorgaenge.items()}
    versendet = 0
    for _, gruppe in groupby(abos, key=lambda abo: abo.email_index):
        alle_abos = list(gruppe)
        if any(abo.zuletzt_am == heute for abo in alle_abos):
            continue  # heute schon geschrieben: Neues seither kommt morgen
        eigene = [abo for abo in alle_abos if abo.paper_id in vorgaenge]
        moegliche = (_neues(abo, vorgaenge[abo.paper_id], ereignisse[abo.paper_id], seit) for abo in eigene)
        bloecke = [block for block in moegliche if block is not None]
        if not bloecke:
            continue
        adresse: Any = next((b.abo.email for b in bloecke if b.abo.email and not isinstance(b.abo.email, Unlesbar)), "")
        if not adresse:
            logger.warning("Vorgangs-Abo ohne lesbare Adresse übersprungen", extra={"abo": str(bloecke[0].abo.pk)})
            continue
        try:
            with transaction.atomic():
                for block in bloecke:
                    # Bekanntes bleibt bekannt: Ein Dokument, das zwischendurch fehlte, ist danach nicht wieder neu
                    alle = {e.kennung for e in ereignisse[block.abo.paper_id]}
                    block.abo.gemeldet = sorted(alle.union(block.abo.gemeldet))
                    block.abo.save(update_fields=["gemeldet"])
                # An allen Abos der Adresse: Die Tagesgrenze gilt auch, wenn das gemeldete Abo heute noch endet
                VorgangAbo.objects.filter(email_index=bloecke[0].abo.email_index).update(zuletzt_am=heute)
                _senden(adresse, bloecke, heute)
        except Exception as exc:  # noqa: BLE001 – ein Postfach hält die übrigen nicht auf; ohne Adresse im Log
            logger.warning("Mail zu Vorgängen fehlgeschlagen", extra={"fehler": type(exc).__name__})
            continue
        versendet += 1
    return versendet


def aufraeumen(jetzt: datetime | None = None) -> int:
    """Unbestätigte Abos nach ``UNBESTAETIGT_TAGE`` löschen (auch ohne Schalter); Zahl der gelöschten."""
    grenze = (jetzt or timezone.now()) - timedelta(days=UNBESTAETIGT_TAGE)
    _, je_art = VorgangAbo.objects.filter(confirmed=False, created_at__lt=grenze).delete()
    return je_art.get(VorgangAbo._meta.label, 0)
