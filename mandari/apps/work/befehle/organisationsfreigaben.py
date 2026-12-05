# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente und Ordner mit anderen Organisationen teilen (Issue #582, ``docs/adr/20261203-freigabe-an-organisationen.md``).

- ``work.organization_share.create``: Dokument oder Ordner einer Organisation derselben Partei oder einer über ihren
  Kurznamen benannten Organisation freigeben, zum Lesen, Kommentieren oder Bearbeiten (bestehende Freigabe: Stufe,
  Ablauf und Herunterladen ändern; eine niedrigere Stufe gilt sofort, auch in offenen Bearbeitungen).
- ``work.organization_share.revoke``: Freigabe entziehen (Eigentümerin).
- ``work.organization_share.decline``: eingehende Freigabe entfernen (empfangende Organisation).

Rechte wie beim Teilen innerhalb der Organisation (``antrag_freigaben``): Dokumente teilt, wer das Freigaberecht am
Dokument hat (``Motion.can_share``), Ordner, wer sie verwalten darf (``ordner_verwalten_erlaubt``), jeweils mit
„Dokumente teilen“. Wer dazu „Gastzugänge und Freigaben verwalten“ hat (``dienst.verwaltet``), entzieht jede Freigabe
der eigenen Organisation und lehnt eingehende ab; „Gastzugänge und Freigaben verwalten“ allein reicht für nichts davon
(Teilen nach außen ist ein Dokumentrecht, Entscheidung 03.12.2026). Das Prüfprotokoll beider Organisationen nennt die
Freigabe ohne Titel.
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Final

from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from ..motions import organisationsfreigaben as dienst
from ..motions.models import OrganizationShare
from ..motions.services import lock_for_save
from . import Kontext, befehl
from .antraege import DOKUMENT, KEINE_BERECHTIGUNG, dokument
from .antrag_details import benachrichtigen
from .antrag_freigaben import KEIN_ORDNERRECHT, _ordner, ordner_verwalten_erlaubt

ANLEGEN: Final = "work.organization_share.create"
ENTZIEHEN: Final = "work.organization_share.revoke"
ENTFERNEN: Final = "work.organization_share.decline"

ZIEL_WAEHLEN: Final = "Bitte genau ein Dokument oder einen Ordner angeben."
EMPFAENGER_WAEHLEN: Final = "Bitte genau eine Organisation angeben: aus der Suche oder über ihren Kurznamen."
UNBEKANNTE_ORGANISATION: Final = "Unter diesem Kurznamen ist keine Organisation bekannt."
NICHT_IM_VERZEICHNIS: Final = (
    "Diese Organisation ist nicht in der Suche Ihrer Partei. Andere Organisationen erreichen Sie über ihren Kurznamen."
)
NICHT_TEILBAR: Final = "Nichtöffentliche Unterlagen lassen sich nicht teilen."
ABLAUF_VERGANGEN: Final = "Das Datum liegt in der Vergangenheit."
PRIVAT_BESTAETIGEN: Final = (
    "Das Dokument ist privat. Teilen setzt „Geteilt“ voraus; bitte bestätigen Sie das (make_shared). Dann lesen auch "
    "Gäste und Organisationen mit, für die Sie einen Ordner über dem Dokument freigegeben haben."
)
ZU_VIELE: Final = (
    "Ihre Organisation hat heute schon sehr viele Freigaben angelegt. Bitte versuchen Sie es morgen erneut."
)
FREIGABE_UNBEKANNT: Final = "Die Freigabe ist nicht bekannt."
STUFE_UNBEKANNT: Final = "Bitte wählen Sie Lesen, Kommentieren oder Bearbeiten."


def _empfaenger(kontext: Kontext) -> Any:
    """Empfangende Organisation: aus dem Verzeichnis (Kennung) oder ausdrücklich benannt (Kurzname)."""
    from apps.tenants.models import Organization

    kennung = kontext.inhalt.get("organization")
    kurzname = str(kontext.inhalt.get("short_name") or "").strip()
    if bool(kennung) == bool(kurzname):
        raise CommandError.rule(EMPFAENGER_WAEHLEN, "organization")
    if kurzname:
        ziel = dienst.per_kurzname(kontext.organization, kurzname)
        if ziel is None:
            raise CommandError.rule(UNBEKANNTE_ORGANISATION, "short_name")
        return ziel
    ziel = Organization.objects.filter(pk=str(kennung), is_active=True).exclude(pk=kontext.organization.pk).first()
    # Kennungen nur aus dem Verzeichnis der eigenen Partei: keine Auskunft über andere Organisationen
    if ziel is None or not dienst.im_verzeichnis(kontext.organization, ziel):
        raise CommandError.rule(NICHT_IM_VERZEICHNIS, "organization")
    return ziel


def _ablauf(kontext: Kontext) -> dt.datetime | None:
    wert = kontext.inhalt.get("expires_on")
    if not wert:
        return None
    datum = dt.date.fromisoformat(str(wert))
    if datum < timezone.localdate():
        raise CommandError.rule(ABLAUF_VERGANGEN, "expires_on")
    return dienst.ablauf_aus_datum(datum)


def _ziel(kontext: Kontext) -> tuple[Any, Any]:
    """(Dokument, Ordner) der Freigabe, genau eines gesetzt; prüft das Recht zum Teilen."""
    hat_dokument, hat_ordner = bool(kontext.inhalt.get("document")), bool(kontext.inhalt.get("folder"))
    if hat_dokument == hat_ordner:
        raise CommandError.rule(ZIEL_WAEHLEN, "document")
    if hat_dokument:
        motion = dokument(kontext)
        if motion.is_sworn_in_only():
            raise CommandError.of(403, "keine-berechtigung", NICHT_TEILBAR)
        if motion.status == "deleted" or not motion.can_share(kontext.membership):
            raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
        return lock_for_save(motion), None
    ordner = _ordner(kontext, sperren=True)
    if ordner.is_sworn_in_only():
        raise CommandError.of(403, "keine-berechtigung", NICHT_TEILBAR)
    if not ordner_verwalten_erlaubt(kontext.membership, ordner):
        raise CommandError.of(403, "keine-berechtigung", KEIN_ORDNERRECHT)
    return None, ordner


def _stufe(kontext: Kontext) -> str:
    """Stufe der Freigabe; ohne Angabe Lesen (der Vertrag lässt nur ``view``, ``comment`` und ``edit`` zu)."""
    stufe = str(kontext.inhalt.get("level") or "view")
    if stufe not in OrganizationShare.LEVELS:
        raise CommandError.rule(STUFE_UNBEKANNT, "level")
    return stufe


@befehl(ANLEGEN, recht=dienst.TEILEN)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Dokument oder Ordner mit einer anderen Organisation teilen (Lesen, Kommentieren, Bearbeiten); bestehende ändern."""
    motion, ordner = _ziel(kontext)
    empfaenger = _empfaenger(kontext)
    ablauf = _ablauf(kontext)
    stufe = _stufe(kontext)

    if motion is not None and motion.visibility == "private":
        # Privat heißt privat: Wer ein privates Dokument teilt, stellt es ausdrücklich auf „Geteilt“ (das öffnet es auch
        # über Ordner-Freigaben der Person)
        if not kontext.inhalt.get("make_shared"):
            raise CommandError.rule(PRIVAT_BESTAETIGEN, "make_shared")
        motion.visibility = "shared"
        motion.save(update_fields=["visibility", "updated_at"])
        kontext.protokoll("update", motion, beschreibung=DOKUMENT, sichtbarkeit="shared")

    freigabe = (
        OrganizationShare.objects.select_for_update()
        .filter(organization=kontext.organization, recipient=empfaenger, motion=motion, folder=ordner)
        .first()
    )
    if freigabe is None:
        if dienst.zu_viele_neue(kontext.organization):
            raise CommandError.rule(ZU_VIELE)
        freigabe = OrganizationShare(
            organization=kontext.organization,
            motion=motion,
            folder=ordner,
            recipient=empfaenger,
            level=stufe,
            allow_download=bool(kontext.inhalt.get("allow_download", True)),
            expires_at=ablauf,
            created_by=kontext.membership,
        )
        freigabe.save()
        kontext.protokoll("create", freigabe, **dienst.angaben(freigabe))
        # Die empfangende Organisation sieht im eigenen Protokoll, welche Stufe sie bekommen hat
        dienst.spiegel(freigabe, "create", stufe=freigabe.level)
        benachrichtigen(lambda: dienst.benachrichtigen(freigabe))
        return kontext.quittung(freigabe, recipient=str(empfaenger.pk), created=True)

    felder = []
    if "level" in kontext.inhalt and freigabe.level != stufe:
        # Herabgestuft gilt sofort: Das Signal lässt offene Bearbeitungen ihre Stufe neu bestimmen (freigaben.py)
        freigabe.level = stufe
        felder.append("level")
    if "expires_on" in kontext.inhalt:
        freigabe.expires_at = ablauf
        felder.append("expires_at")
    if "allow_download" in kontext.inhalt:
        freigabe.allow_download = bool(kontext.inhalt["allow_download"])
        felder.append("allow_download")
    if felder:
        freigabe.save(update_fields=felder)
        kontext.protokoll("update", freigabe, **dienst.angaben(freigabe))
        dienst.spiegel(freigabe, "update", **{k: v for k, v in dienst.angaben(freigabe).items() if k != "empfaenger"})
    return kontext.quittung(freigabe, recipient=str(empfaenger.pk), created=False)


def _darf_entziehen(kontext: Kontext, freigabe: OrganizationShare) -> bool:
    if not kontext.darf(dienst.TEILEN):
        return False
    if dienst.verwaltet(kontext.membership):
        return True
    if freigabe.motion is not None:
        return bool(freigabe.motion.can_share(kontext.membership))
    return freigabe.folder is not None and ordner_verwalten_erlaubt(kontext.membership, freigabe.folder)


@befehl(ENTZIEHEN, recht=dienst.TEILEN)
def entziehen(kontext: Kontext) -> HandlerResult:
    """Freigabe an eine andere Organisation entziehen; sie wirkt ab dem nächsten Aufruf nicht mehr."""
    freigabe: OrganizationShare = kontext.hole(
        OrganizationShare.objects.select_related("motion", "folder", "recipient"),
        kontext.inhalt["share"],
        meldung=FREIGABE_UNBEKANNT,
        sperren=True,
    )
    if not _darf_entziehen(kontext, freigabe):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    quittung = kontext.quittung(freigabe)
    kontext.protokoll("delete", freigabe, **dienst.angaben(freigabe))
    dienst.spiegel(freigabe, "delete", grund="entzogen")
    freigabe.delete()
    return quittung


@befehl(ENTFERNEN, recht=(dienst.TEILEN, dienst.VERWALTEN))
def entfernen(kontext: Kontext) -> HandlerResult:
    """Eingehende Freigabe einer anderen Organisation entfernen (von der empfangenden Organisation aus)."""
    freigabe: OrganizationShare = kontext.hole(
        OrganizationShare.objects.select_related("organization", "recipient"),
        kontext.inhalt["share"],
        meldung=FREIGABE_UNBEKANNT,
        sperren=True,
        recipient=kontext.organization,
    )
    quittung = kontext.quittung(freigabe)
    # Hier im Protokoll der empfangenden Organisation, bei der Eigentümerin mit Kennzeichen „von der Empfängerin“
    kontext.protokoll("delete", freigabe, beschreibung=dienst.SPIEGEL_EINGANG, von=freigabe.organization.name)
    from apps.work.faction import audit

    audit.log_event(
        "delete",
        freigabe,
        organization=freigabe.organization,
        membership=None,
        changes={**dienst.angaben(freigabe), "entfernt_von": "empfangende Organisation"},
        request=dienst.OHNE_ANFRAGE,
    )
    freigabe.delete()
    return quittung


def bei_privat_entziehen(kontext: Kontext, motion: Any) -> int:
    """
    Ein Dokument wird privat: Freigaben an andere Organisationen enden (privat heißt privat). Jede steht im
    Prüfprotokoll beider Organisationen. Gibt die Zahl zurück.
    """
    anzahl = 0
    for freigabe in OrganizationShare.objects.filter(motion=motion).select_related("recipient", "organization"):
        kontext.protokoll("delete", freigabe, grund="dokument_privat", **dienst.angaben(freigabe))
        dienst.spiegel(freigabe, "delete", grund="dokument_privat")
        freigabe.delete()
        anzahl += 1
    return anzahl
