# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Koalitionen: Gruppen von Organisationen, die gemeinsam Freigaben empfangen (Issue #582, ADR 2026-12-03, Abschnitt 8).

- ``work.coalition.create``: Koalition gründen; die eigene Organisation ist ihr erstes Mitglied und pflegt sie.
- ``work.coalition.invite``: weitere Organisation einladen (aus der Suche der eigenen Partei oder über ihren
  Kurznamen); sie gehört erst nach dem Beitritt dazu.
- ``work.coalition.accept``: Einladung annehmen (beitreten).
- ``work.coalition.leave``: austreten bzw. eine Einladung ablehnen. Die eigenen Freigaben an die Koalition enden,
  der Zugriff auf die Freigaben der anderen sofort, auch in offenen Bearbeitungen.
- ``work.coalition.rename``: umbenennen.

Jedes Mitglied pflegt die Koalition gleichberechtigt; es gibt keine Leitung. Rechte wie beim Verwalten von
Freigaben: „Dokumente teilen“ und „Gastzugänge und Freigaben verwalten“ (``dienst.verwaltet``), nur die Person selbst
(keine Anwendung in ihrem Namen), denn ein Beitritt öffnet Dokumente. Jede Änderung steht im Prüfprotokoll aller
beteiligten Organisationen (ohne Namen der Koalition), Einladungen und Beitritte erfahren die verwaltenden Mitglieder
aller Organisationen der Koalition.
"""

from __future__ import annotations

from typing import Any, Final

from django.urls import reverse
from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from ..motions import organisationsfreigaben as dienst
from ..motions.models import Koalition, KoalitionMitglied, OrganizationShare
from . import Kontext, befehl
from .antrag_details import benachrichtigen
from .organisationsfreigaben import eigene_koalition, empfangende_organisation

GRUENDEN: Final = "work.coalition.create"
EINLADEN: Final = "work.coalition.invite"
BEITRETEN: Final = "work.coalition.accept"
AUSTRETEN: Final = "work.coalition.leave"
UMBENENNEN: Final = "work.coalition.rename"

RECHTE: Final = (dienst.TEILEN, dienst.VERWALTEN)
NUR_PERSON: Final = "Koalitionen pflegt nur die Person selbst, keine Anwendung in ihrem Namen."

NAME_FEHLT: Final = "Bitte geben Sie der Koalition einen Namen."
SCHON_MITGLIED: Final = "Diese Organisation gehört der Koalition schon an."
SCHON_EINGELADEN: Final = "Diese Organisation ist schon eingeladen."
KEINE_EINLADUNG: Final = "Ihre Organisation hat keine offene Einladung in diese Koalition."
KEIN_MITGLIED: Final = "Ihre Organisation gehört dieser Koalition nicht an und ist nicht eingeladen."
ZU_VIELE_EINLADUNGEN: Final = (
    "Ihre Organisation hat heute schon sehr viele Organisationen eingeladen. Bitte versuchen Sie es morgen erneut."
)

#: Beschreibung im Prüfprotokoll der anderen Organisationen
SPIEGEL_KOALITION: Final = "Koalition einer anderen Organisation"


def _name(kontext: Kontext) -> str:
    name = kontext.texte("name")["name"]
    if not name:
        raise CommandError.rule(NAME_FEHLT, "name")
    return name


def _protokoll_der_anderen(kontext: Kontext, koalition: Koalition, aktion: str, objekt: Any, **angaben: Any) -> None:
    """Spiegel im Prüfprotokoll aller anderen Organisationen der Koalition (ohne IP-Adresse, ohne Namen)."""
    from apps.work.faction import audit

    for organisation in koalition.aktive_organisationen():
        if organisation.pk == kontext.organization.pk:
            continue
        audit.log_event(
            aktion,
            objekt,
            organization=organisation,
            membership=None,
            changes={"von": kontext.organization.name, "koalition": str(koalition.pk), **angaben},
            request=dienst.OHNE_ANFRAGE,
            object_repr=SPIEGEL_KOALITION,
        )


def _informieren(organisationen: list[Any], titel: str, text: str, koalition: Koalition) -> None:
    """Die verwaltenden Mitglieder dieser Organisationen informieren (Reiter „Koalitionen“)."""
    from apps.work.notifications.models import NotificationType
    from apps.work.notifications.services import NotificationHub

    for organisation in organisationen:
        link = reverse("work:organisationsfreigaben", kwargs={"org_slug": organisation.slug}) + "?reiter=koalitionen"
        for mitglied in dienst.benachrichtigte(organisation):
            NotificationHub.send(
                recipient=mitglied,
                notification_type=NotificationType.MOTION_SHARED,
                title=titel,
                message=text,
                link=link,
                metadata={"koalition_id": str(koalition.pk)},
            )


def _andere(kontext: Kontext, koalition: Koalition) -> list[Any]:
    return [o for o in koalition.aktive_organisationen() if o.pk != kontext.organization.pk]


@befehl(GRUENDEN, recht=RECHTE, nur_person=NUR_PERSON)
def gruenden(kontext: Kontext) -> HandlerResult:
    """Koalition gründen; die eigene Organisation ist ihr erstes Mitglied."""
    koalition = Koalition(organization=kontext.organization, name=_name(kontext))
    koalition.save()
    KoalitionMitglied.objects.create(
        koalition=koalition,
        organization=kontext.organization,
        status=KoalitionMitglied.AKTIV,
        eingeladen_von=kontext.organization,
        beigetreten_am=timezone.now(),
    )
    kontext.protokoll("create", koalition)
    return kontext.quittung(koalition)


@befehl(EINLADEN, recht=RECHTE, nur_person=NUR_PERSON)
def einladen(kontext: Kontext) -> HandlerResult:
    """Organisation in die Koalition einladen; sie gehört erst nach ihrem Beitritt dazu."""
    koalition = eigene_koalition(kontext, kontext.inhalt["coalition"], sperren=True)
    ziel = empfangende_organisation(kontext)
    bisher = KoalitionMitglied.objects.filter(koalition=koalition, organization=ziel).first()
    if bisher is not None:
        raise CommandError.rule(SCHON_MITGLIED if bisher.status == KoalitionMitglied.AKTIV else SCHON_EINGELADEN)
    if dienst.zu_viele_einladungen(kontext.organization):
        raise CommandError.rule(ZU_VIELE_EINLADUNGEN)
    einladung = KoalitionMitglied.objects.create(
        koalition=koalition, organization=ziel, status=KoalitionMitglied.EINGELADEN, eingeladen_von=kontext.organization
    )
    kontext.protokoll("create", einladung, organisation=ziel.name, koalition=str(koalition.pk))
    _protokoll_der_anderen(kontext, koalition, "create", einladung, eingeladen=ziel.name)
    from apps.work.faction import audit

    audit.log_event(
        "create",
        einladung,
        organization=ziel,
        membership=None,
        changes={"von": kontext.organization.name, "koalition": str(koalition.pk)},
        request=dienst.OHNE_ANFRAGE,
        object_repr="Einladung in eine Koalition",
    )
    name = koalition.name
    benachrichtigen(
        lambda: _informieren(
            [ziel],
            "Einladung in eine Koalition",
            f"{kontext.organization.name} lädt Ihre Organisation in die Koalition „{name}“ ein. Nach dem Beitritt "
            "erreichen Freigaben an die Koalition alle ihre Organisationen.",
            koalition,
        )
    )
    benachrichtigen(
        lambda: _informieren(
            _andere(kontext, koalition),
            "Einladung in Ihre Koalition",
            f"{kontext.organization.name} hat {ziel.name} in die Koalition „{name}“ eingeladen. Nach dem Beitritt liest "
            f"{ziel.name} mit, was mit der Koalition geteilt ist.",
            koalition,
        )
    )
    return kontext.quittung(koalition, organization=str(ziel.pk))


@befehl(BEITRETEN, recht=RECHTE, nur_person=NUR_PERSON)
def beitreten(kontext: Kontext) -> HandlerResult:
    """Einladung annehmen: Ab jetzt erreichen Freigaben an die Koalition auch die eigene Organisation."""
    einladung = (
        KoalitionMitglied.objects.select_for_update()
        .select_related("koalition")
        .filter(
            koalition_id=_kennung(kontext.inhalt["coalition"]),
            organization=kontext.organization,
            status=KoalitionMitglied.EINGELADEN,
        )
        .first()
    )
    if einladung is None:
        raise CommandError.rule(KEINE_EINLADUNG, "coalition")
    einladung.status = KoalitionMitglied.AKTIV
    einladung.beigetreten_am = timezone.now()
    einladung.save(update_fields=["status", "beigetreten_am"])
    koalition = einladung.koalition
    kontext.protokoll("update", einladung, status="beigetreten", koalition=str(koalition.pk))
    _protokoll_der_anderen(kontext, koalition, "update", einladung, beigetreten=kontext.organization.name)
    name = koalition.name
    benachrichtigen(
        lambda: _informieren(
            _andere(kontext, koalition),
            "Neue Organisation in Ihrer Koalition",
            f"{kontext.organization.name} ist der Koalition „{name}“ beigetreten und liest ab jetzt mit, was mit der "
            "Koalition geteilt ist.",
            koalition,
        )
    )
    return kontext.quittung(koalition)


def _kennung(wert: Any) -> str:
    import uuid

    try:
        return str(uuid.UUID(str(wert)))
    except ValueError:
        raise CommandError.rule(KEIN_MITGLIED, "coalition") from None


@befehl(AUSTRETEN, recht=RECHTE, nur_person=NUR_PERSON)
def austreten(kontext: Kontext) -> HandlerResult:
    """
    Austreten (oder eine Einladung ablehnen). Die eigenen Freigaben an die Koalition enden, der Zugriff auf die
    Freigaben der anderen sofort. Pflegte die eigene Organisation die Koalition, übernimmt das Mitglied, das am
    längsten dabei ist; ohne Mitglieder endet die Koalition.
    """
    koalition = (
        Koalition.objects.select_for_update()
        .filter(pk=_kennung(kontext.inhalt["coalition"]), mitglieder__organization=kontext.organization)
        .first()
    )
    if koalition is None:
        raise CommandError.rule(KEIN_MITGLIED, "coalition")
    mitgliedschaft = KoalitionMitglied.objects.get(koalition=koalition, organization=kontext.organization)
    war_mitglied = mitgliedschaft.status == KoalitionMitglied.AKTIV
    beendet = 0
    if war_mitglied:
        for freigabe in OrganizationShare.objects.filter(
            organization=kontext.organization, koalition=koalition
        ).select_related("motion", "folder", "koalition"):
            kontext.protokoll("delete", freigabe, grund="austritt", **dienst.angaben(freigabe))
            dienst.spiegel(freigabe, "delete", grund="austritt")
            freigabe.delete()
            beendet += 1
    kontext.protokoll(
        "delete", mitgliedschaft, koalition=str(koalition.pk), grund="austritt" if war_mitglied else "abgelehnt"
    )
    _protokoll_der_anderen(
        kontext,
        koalition,
        "delete",
        mitgliedschaft,
        **({"ausgetreten": kontext.organization.name} if war_mitglied else {"abgelehnt": kontext.organization.name}),
    )
    mitgliedschaft.delete()
    # Vor dem Löschen der Koalition (danach fehlt ihre Kennung)
    quittung = kontext.quittung(koalition, ended_shares=beendet)

    if koalition.organization_id == kontext.organization.pk:
        nachfolge = (
            KoalitionMitglied.objects.filter(koalition=koalition, status=KoalitionMitglied.AKTIV)
            .select_related("organization")
            .order_by("beigetreten_am", "created_at")
            .first()
        )
        if nachfolge is None:
            # Niemand mehr dabei (Freigaben an die Koalition gibt es nur von Mitgliedern, die eigenen enden oben): Die
            # Koalition endet samt offenen Einladungen
            koalition.delete()
            return quittung
        # Den Namen mit dem Schlüssel der neuen pflegenden Organisation verschlüsseln
        name = koalition.name
        koalition.organization = nachfolge.organization
        koalition.name = name
        koalition.save(update_fields=["organization", "name"])
    return quittung


@befehl(UMBENENNEN, recht=RECHTE, nur_person=NUR_PERSON)
def umbenennen(kontext: Kontext) -> HandlerResult:
    """Koalition umbenennen (jedes Mitglied)."""
    koalition = eigene_koalition(kontext, kontext.inhalt["coalition"], sperren=True)
    koalition.name = _name(kontext)
    koalition.save(update_fields=["name"])
    kontext.protokoll("update", koalition, feld="name")
    _protokoll_der_anderen(kontext, koalition, "update", koalition, feld="name")
    return kontext.quittung(koalition)
