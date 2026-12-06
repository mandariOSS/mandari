# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Koalitionen: Gruppen von Organisationen, die gemeinsam Freigaben empfangen (Issue #582, ADR 2026-12-03, Abschnitt 8).

- ``work.coalition.create``: Koalition gründen; die eigene Organisation ist ihr erstes Mitglied und pflegt sie.
- ``work.coalition.invite``: weitere Organisation einladen (aus der Suche der eigenen Partei oder über ihren
  Kurznamen); sie gehört erst nach dem Beitritt dazu.
- ``work.coalition.accept``: Einladung annehmen (beitreten).
- ``work.coalition.leave``: austreten bzw. eine Einladung ablehnen (``action`` nennt, was gemeint ist; passt der Status
  unter der Sperre nicht mehr, ändert sich nichts). Die eigenen Freigaben an die Koalition enden, der Zugriff auf die
  Freigaben der anderen sofort, auch in offenen Bearbeitungen.
- ``work.coalition.rename``: umbenennen.

Jedes Mitglied pflegt die Koalition gleichberechtigt; es gibt keine Leitung. Rechte wie beim Verwalten von
Freigaben: „Dokumente teilen“ und „Gastzugänge und Freigaben verwalten“ (``dienst.verwaltet``), nur die Person selbst
(keine Anwendung in ihrem Namen), denn ein Beitritt öffnet Dokumente. Jede Änderung steht im Prüfprotokoll aller
beteiligten Organisationen (ohne Namen der Koalition), als Pflichteintrag: Fehlt ein Eintrag, auch der im eigenen
Protokoll, schreibt der Befehl nichts fest (409). Nur der Austritt geht als Rückzug durch, wenn ein Spiegel bei einer
anderen Organisation fehlt, mit einem Vermerk im eigenen Protokoll (``audit.spiegeln``); der eigene Eintrag bleibt
Pflicht. Die Kettenköpfe dieser Protokolle sperrt jeder Befehl vorab in fester Reihenfolge
(``audit.kettenkoepfe_sperren``), sonst verklemmen sich etwa zwei gleichzeitige Umbenennungen. Einladungen und Beitritte
erfahren die verwaltenden Mitglieder aller Organisationen der Koalition, auch der handelnden, außer der handelnden
Person selbst.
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
INZWISCHEN_BEIGETRETEN: Final = (
    "Ihre Organisation ist der Koalition inzwischen beigetreten; die Einladung ist angenommen. Wenn Sie nicht dabei "
    "sein möchten, treten Sie aus."
)
NACHFOLGE_UNGEKLAERT: Final = (
    "Gerade ändert sich etwas an einer anderen Organisation dieser Koalition. Bitte versuchen Sie es in einem Moment "
    "erneut."
)
NOCH_NICHT_BEIGETRETEN: Final = (
    "Ihre Organisation ist der Koalition nicht beigetreten, sondern eingeladen. Sie können die Einladung ablehnen."
)
#: Erwarteter Status je Aktion von ``work.coalition.leave`` (ohne Angabe: austreten oder ablehnen, was zutrifft)
AKTIONEN: Final = {
    "leave": (KoalitionMitglied.AKTIV, NOCH_NICHT_BEIGETRETEN),
    "decline": (KoalitionMitglied.EINGELADEN, INZWISCHEN_BEIGETRETEN),
}
ZU_VIELE_EINLADUNGEN: Final = (
    "Ihre Organisation hat heute schon sehr viele Koalitionen gegründet oder Organisationen eingeladen. Bitte versuchen "
    "Sie es morgen erneut."
)

#: Beschreibung im Prüfprotokoll der anderen Organisationen
SPIEGEL_KOALITION: Final = "Koalition einer anderen Organisation"


def _name(kontext: Kontext) -> str:
    name = kontext.texte("name")["name"]
    if not name:
        raise CommandError.rule(NAME_FEHLT, "name")
    return name


def _koepfe_sperren(kontext: Kontext, koalition: Koalition, *weitere: Any) -> None:
    """
    Vor dem ersten Eintrag: die Kettenköpfe der Protokolle der eigenen Organisation, aller Organisationen der Koalition
    und ``weitere`` in fester Reihenfolge sperren (``audit.kettenkoepfe_sperren``).
    """
    from apps.work.faction import audit

    audit.kettenkoepfe_sperren([kontext.organization, *koalition.aktive_organisationen(), *weitere])


def _protokoll_der_anderen(
    kontext: Kontext, koalition: Koalition, aktion: str, objekt: Any, *, rueckzug: bool = False, **angaben: Any
) -> None:
    """
    Spiegel im Prüfprotokoll aller anderen Organisationen der Koalition (ohne IP-Adresse, ohne Namen), als
    Pflichteintrag (``audit.spiegeln``; ein Austritt als Rückzug scheitert nicht daran, dann mit Vermerk).
    """
    from apps.work.faction import audit

    for organisation in koalition.aktive_organisationen():
        if organisation.pk == kontext.organization.pk:
            continue
        audit.spiegeln(
            aktion,
            objekt,
            organization=organisation,
            vermerk_bei=kontext.organization,
            rueckzug=rueckzug,
            changes={"von": kontext.organization.name, "koalition": str(koalition.pk), **angaben},
            request=dienst.OHNE_ANFRAGE,
            object_repr=SPIEGEL_KOALITION,
        )


def _informieren(organisationen: list[Any], titel: str, text: str, koalition: Koalition, *, ausser: Any = None) -> None:
    """
    Die verwaltenden Mitglieder dieser Organisationen informieren (Reiter „Koalitionen“), gesperrte Organisationen
    nicht, die handelnde Person (``ausser``) auch nicht: Sie weiß es schon, die übrigen Verwaltenden ihrer Organisation
    nicht (ADR 2026-12-03, Abschnitt 8).
    """
    from apps.work.notifications.models import NotificationType
    from apps.work.notifications.services import NotificationHub

    for organisation in organisationen:
        if not organisation.is_active:
            continue
        link = reverse("work:organisationsfreigaben", kwargs={"org_slug": organisation.slug}) + "?reiter=koalitionen"
        for mitglied in dienst.benachrichtigte(organisation):
            if ausser is not None and mitglied.pk == ausser.pk:
                continue
            NotificationHub.send(
                recipient=mitglied,
                notification_type=NotificationType.MOTION_SHARED,
                title=titel,
                message=text,
                link=link,
                metadata={"koalition_id": str(koalition.pk)},
            )


@befehl(GRUENDEN, recht=RECHTE, nur_person=NUR_PERSON)
def gruenden(kontext: Kontext) -> HandlerResult:
    """Koalition gründen; die eigene Organisation ist ihr erstes Mitglied."""
    name = _name(kontext)
    if dienst.zu_viele_einladungen(kontext.organization):
        raise CommandError.rule(ZU_VIELE_EINLADUNGEN)
    koalition = Koalition(organization=kontext.organization, name=name)
    koalition.save()
    KoalitionMitglied.objects.create(
        koalition=koalition,
        organization=kontext.organization,
        status=KoalitionMitglied.AKTIV,
        eingeladen_von=kontext.organization,
        beigetreten_am=timezone.now(),
    )
    kontext.pflichteintrag("create", koalition)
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
    _koepfe_sperren(kontext, koalition, ziel)
    einladung = KoalitionMitglied.objects.create(
        koalition=koalition, organization=ziel, status=KoalitionMitglied.EINGELADEN, eingeladen_von=kontext.organization
    )
    kontext.pflichteintrag("create", einladung, organisation=ziel.name, koalition=str(koalition.pk))
    _protokoll_der_anderen(kontext, koalition, "create", einladung, eingeladen=ziel.name)
    from apps.work.faction import audit

    audit.spiegeln(
        "create",
        einladung,
        organization=ziel,
        vermerk_bei=kontext.organization,
        changes={"von": kontext.organization.name, "koalition": str(koalition.pk)},
        request=dienst.OHNE_ANFRAGE,
        object_repr="Einladung in eine Koalition",
    )
    name = koalition.name
    handelnd = kontext.membership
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
            koalition.aktive_organisationen(),
            "Einladung in Ihre Koalition",
            f"{kontext.organization.name} hat {ziel.name} in die Koalition „{name}“ eingeladen. Nach dem Beitritt liest "
            f"{ziel.name} mit, was mit der Koalition geteilt ist.",
            koalition,
            ausser=handelnd,
        )
    )
    return kontext.quittung(koalition, organization=str(ziel.pk))


@befehl(BEITRETEN, recht=RECHTE, nur_person=NUR_PERSON)
def beitreten(kontext: Kontext) -> HandlerResult:
    """
    Einladung annehmen: Ab jetzt erreichen Freigaben an die Koalition auch die eigene Organisation.

    Gesperrt wird wie beim Austreten erst die Koalition, dann die Einladung (dieselbe Reihenfolge, keine Verklemmung,
    wenn zugleich jemand ablehnt); die Einladung wird erst unter der Sperre gelesen.
    """
    koalition = (
        Koalition.objects.select_for_update(of=("self",))
        .filter(pk=_kennung(kontext.inhalt["coalition"]), mitglieder__organization=kontext.organization)
        .first()
    )
    einladung = (
        KoalitionMitglied.objects.select_for_update()
        .filter(koalition=koalition, organization=kontext.organization, status=KoalitionMitglied.EINGELADEN)
        .first()
        if koalition is not None
        else None
    )
    if koalition is None or einladung is None:
        raise CommandError.rule(KEINE_EINLADUNG, "coalition")
    einladung.status = KoalitionMitglied.AKTIV
    einladung.beigetreten_am = timezone.now()
    einladung.save(update_fields=["status", "beigetreten_am"])
    _koepfe_sperren(kontext, koalition)
    kontext.pflichteintrag("update", einladung, status="beigetreten", koalition=str(koalition.pk))
    _protokoll_der_anderen(kontext, koalition, "update", einladung, beigetreten=kontext.organization.name)
    name = koalition.name
    handelnd = kontext.membership
    benachrichtigen(
        lambda: _informieren(
            koalition.aktive_organisationen(),
            "Neue Organisation in Ihrer Koalition",
            f"{kontext.organization.name} ist der Koalition „{name}“ beigetreten und liest ab jetzt mit, was mit der "
            "Koalition geteilt ist.",
            koalition,
            ausser=handelnd,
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
    Freigaben der anderen sofort. Pflegte die eigene Organisation die Koalition, übernimmt das aktive Mitglied, das am
    längsten dabei ist, ohne aktives das dienstälteste (``dienst.nachfolge``); ohne Mitglieder endet die Koalition.

    Mit ``action`` (``leave`` bzw. ``decline``) nur, wenn die Organisation unter der Sperre noch Mitglied bzw. noch
    eingeladen ist; sonst ändert sich nichts. So beendet „Ablehnen“ in einem alten Fenster keine Mitgliedschaft, die
    inzwischen jemand angenommen hat (``work.coalition.accept`` sperrt dieselbe Zeile).

    Sperren: Koalition, Mitgliedschaft, eigene Freigaben an die Koalition, bei der Pflege die Organisationen der übrigen
    Mitglieder (``dienst.nachfolge`` liest ihren Status unter der Sperre), zuletzt die Kettenköpfe. Sperrt gerade
    jemand die Organisation eines Mitglieds, das vor der Nachfolge an der Reihe wäre, endet der Austritt mit 409
    (``NACHFOLGE_UNGEKLAERT``, wiederholbar) statt die Pflege am vorgesehenen Mitglied vorbei zu übergeben.
    """
    koalition = (
        Koalition.objects.select_for_update(of=("self",))
        .filter(pk=_kennung(kontext.inhalt["coalition"]), mitglieder__organization=kontext.organization)
        .first()
    )
    mitgliedschaft = (
        KoalitionMitglied.objects.select_for_update()
        .filter(koalition=koalition, organization=kontext.organization)
        .first()
        if koalition is not None
        else None
    )
    if koalition is None or mitgliedschaft is None:
        raise CommandError.rule(KEIN_MITGLIED, "coalition")
    if kontext.inhalt.get("action") in AKTIONEN:
        erwartet, meldung = AKTIONEN[kontext.inhalt["action"]]
        if mitgliedschaft.status != erwartet:
            raise CommandError.rule(meldung, "action")
    war_mitglied = mitgliedschaft.status == KoalitionMitglied.AKTIV
    # Die eigenen Freigaben an die Koalition vor den Kettenköpfen sperren (wie ``entziehen``: Zeile, dann Köpfe)
    freigaben = (
        list(
            OrganizationShare.objects.select_for_update(of=("self",))
            .filter(organization=kontext.organization, koalition=koalition)
            .select_related("motion", "folder", "koalition")
        )
        if war_mitglied
        else []
    )
    pflegt = koalition.organization_id == kontext.organization.pk
    try:
        nachfolge = dienst.nachfolge(koalition, kontext.organization, sperren=True) if pflegt else None
    except dienst.NachfolgeUngeklaertError:
        raise CommandError.of(409, "konflikt", NACHFOLGE_UNGEKLAERT) from None
    _koepfe_sperren(kontext, koalition)
    beendet = 0
    for freigabe in freigaben:
        kontext.pflichteintrag("delete", freigabe, grund="austritt", **dienst.angaben(freigabe))
        dienst.spiegel(freigabe, "delete", rueckzug=True, grund="austritt")
        freigabe.delete()
        beendet += 1
    kontext.pflichteintrag(
        "delete",
        mitgliedschaft,
        koalition=str(koalition.pk),
        grund="austritt" if war_mitglied else "abgelehnt",
    )
    _protokoll_der_anderen(
        kontext,
        koalition,
        "delete",
        mitgliedschaft,
        rueckzug=True,
        **({"ausgetreten": kontext.organization.name} if war_mitglied else {"abgelehnt": kontext.organization.name}),
    )
    mitgliedschaft.delete()
    # Vor dem Löschen der Koalition (danach fehlt ihre Kennung)
    quittung = kontext.quittung(koalition, ended_shares=beendet)

    if pflegt:
        if nachfolge is None:
            # Niemand mehr dabei (Freigaben an die Koalition gibt es nur von Mitgliedern, die eigenen enden oben): Die
            # Koalition endet samt offenen Einladungen
            koalition.delete()
            return quittung
        # Den Namen mit dem Schlüssel der neuen pflegenden Organisation verschlüsseln
        dienst.pflege_uebergeben(koalition, nachfolge)
    return quittung


@befehl(UMBENENNEN, recht=RECHTE, nur_person=NUR_PERSON)
def umbenennen(kontext: Kontext) -> HandlerResult:
    """
    Koalition umbenennen (jedes Mitglied). Festgeschrieben nur mit dem Spiegel in jeder anderen Organisation der
    Koalition (Pflichteintrag).
    """
    koalition = eigene_koalition(kontext, kontext.inhalt["coalition"], sperren=True)
    koalition.name = _name(kontext)
    _koepfe_sperren(kontext, koalition)
    koalition.save(update_fields=["name"])
    kontext.pflichteintrag("update", koalition, feld="name")
    _protokoll_der_anderen(kontext, koalition, "update", koalition, feld="name")
    return kontext.quittung(koalition)
