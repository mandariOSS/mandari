# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente und Ordner mit anderen Organisationen teilen (Issue #582, ``docs/adr/20261203-freigabe-an-organisationen.md``).

- ``work.organization_share.create``: Dokument oder Ordner einer Organisation derselben Partei, einer über ihren
  Kurznamen benannten Organisation, nur einer Person dort (E-Mail-Adresse) oder einer Koalition der eigenen
  Organisation freigeben, zum Lesen, Kommentieren oder Bearbeiten (bestehende Freigabe: Stufe, Ablauf und
  Herunterladen ändern; eine niedrigere Stufe gilt sofort, auch in offenen Bearbeitungen).
- ``work.organization_share.revoke``: Freigabe entziehen (Eigentümerin).
- ``work.organization_share.decline``: eingehende Freigabe entfernen (empfangende Organisation; eine persönliche
  Freigabe nur die Person selbst). Freigaben an eine Koalition enden für die eigene Organisation mit dem Austritt.

Rechte wie beim Teilen innerhalb der Organisation (``antrag_freigaben``): Dokumente teilt, wer das Freigaberecht am
Dokument hat (``Motion.can_share``), Ordner, wer sie verwalten darf (``ordner_verwalten_erlaubt``), jeweils mit
„Dokumente teilen“. Wer dazu „Gastzugänge und Freigaben verwalten“ hat (``dienst.verwaltet``), entzieht jede Freigabe
der eigenen Organisation und lehnt eingehende ab; „Gastzugänge und Freigaben verwalten“ allein reicht für nichts davon
(Teilen nach außen ist ein Dokumentrecht, Entscheidung 03.12.2026). Das Prüfprotokoll beider Organisationen nennt die
Freigabe ohne Titel; bei einer persönlichen Freigabe nennt das der empfangenden Organisation auch die Person nicht
(``dienst.spiegel``).
"""

from __future__ import annotations

import datetime as dt
from typing import Any, Final, cast

from django.core.exceptions import ValidationError
from django.utils import timezone

from hub.commands import CommandError, HandlerResult

from ..motions import organisationsfreigaben as dienst
from ..motions.models import Koalition, KoalitionMitglied, OrganizationShare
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
KOALITION_UNBEKANNT: Final = "Ihre Organisation gehört keiner Koalition mit dieser Kennung an."
PERSON_UNBEKANNT: Final = "In dieser Organisation gibt es kein Mitglied mit dieser E-Mail-Adresse."
ZU_VIELE_SUCHEN: Final = (
    "Sie haben in der letzten Stunde sehr oft nach Personen gesucht. Bitte versuchen Sie es später."
)
STUFE_UNBEKANNT: Final = "Bitte wählen Sie Lesen, Kommentieren oder Bearbeiten."
PERSON_LEER: Final = (
    "Bitte geben Sie die E-Mail-Adresse der Person an. Soll die ganze Organisation die Freigabe erhalten, lassen Sie das "
    "Feld weg."
)
KOALITION_ODER_ORGANISATION: Final = (
    "Bitte wählen Sie entweder eine Koalition oder eine Organisation (wahlweise nur eine Person dort), nicht beides."
)


def eigene_koalition(kontext: Kontext, kennung: Any, *, feld: str = "coalition", sperren: bool = False) -> Koalition:
    """
    Koalition, der die Organisation des Befehls angehört (beigetreten), sonst 422 ohne Auskunft über andere.

    Mit ``sperren`` ist die Koalition bis zum Ende des Befehls gesperrt, und die Mitgliedschaft wird danach neu gelesen:
    Wartet die Sperre auf einen gleichzeitigen Austritt, liefert PostgreSQL die Koalition nach dessen Abschluss noch,
    ohne die Verknüpfung mit der inzwischen gelöschten Mitgliedschaft erneut zu prüfen.
    """
    abfrage = Koalition.objects.filter(
        mitglieder__organization=kontext.organization, mitglieder__status=KoalitionMitglied.AKTIV
    )
    try:
        koalition = (abfrage.select_for_update(of=("self",)) if sperren else abfrage).filter(pk=str(kennung)).first()
    except (ValueError, ValidationError):
        koalition = None
    if koalition is not None and sperren:
        dabei = KoalitionMitglied.objects.filter(
            koalition=koalition, organization=kontext.organization, status=KoalitionMitglied.AKTIV
        ).exists()
        koalition = koalition if dabei else None
    if koalition is None:
        raise CommandError.rule(KOALITION_UNBEKANNT, feld)
    return koalition


def empfangende_organisation(kontext: Kontext) -> Any:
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


def _empfaenger(kontext: Kontext, bestehend: Any) -> tuple[Any, Any, Koalition | None, OrganizationShare | None]:
    """
    (Organisation, Person, Koalition, bestehende persönliche Freigabe) der Freigabe: eine Koalition der eigenen
    Organisation (``coalition``) oder eine Organisation, wahlweise nur eine Person dort (``person``, E-Mail-Adresse).

    Mit Person kommt dies nach allen anderen Prüfungen, und jede Anfrage zählt als Suche (gedrosselt): Hat die eigene
    Organisation dieses Dokument bzw. diesen Ordner schon persönlich mit der Adresse geteilt (``bestehend``), wird diese
    Freigabe geändert, ohne Tageslimit und ohne Suche unter den Mitgliedern. Gezählt wird trotzdem, sonst ließe sich
    ungedrosselt raten, ob eine Adresse (etwa eine neue) zu einer Person gehört, mit der man schon teilt. Sonst gilt das
    Tageslimit, dann die Suche, und keine spätere Meldung verrät, ob die Adresse Mitglied ist.
    """
    email = _person(kontext)
    if kontext.inhalt.get("coalition"):
        if kontext.inhalt.get("organization") or kontext.inhalt.get("short_name") or email:
            raise CommandError.rule(KOALITION_ODER_ORGANISATION, "coalition")
        # Gesperrt: Ein gleichzeitiger Austritt der eigenen Organisation wartet auf diese Freigabe (und beendet sie)
        return None, None, eigene_koalition(kontext, kontext.inhalt["coalition"], sperren=True), None
    organisation = empfangende_organisation(kontext)
    if not email:
        return organisation, None, None, None
    if dienst.personensuche_gedrosselt(kontext.membership):
        raise CommandError.rule(ZU_VIELE_SUCHEN, "person")
    vorhanden = dienst.persoenliche_freigabe(bestehend, organisation, email)
    if vorhanden is not None:
        return organisation, vorhanden.person, None, vorhanden
    if dienst.zu_viele_neue(kontext.organization):
        raise CommandError.rule(ZU_VIELE)
    person = dienst.person_in(organisation, email)
    if person is None:
        raise CommandError.rule(PERSON_UNBEKANNT, "person")
    return organisation, person, None, None


def _person(kontext: Kontext) -> str:
    """
    E-Mail-Adresse aus ``person`` ohne Leerraum am Rand; ``""`` ohne das Feld. Ein vorhandenes, aber leeres Feld (auch
    nur Leerzeichen) ist ein Fehler, nie eine Freigabe an die ganze Organisation: Gemeint war eine Person.
    """
    if "person" not in kontext.inhalt:
        return ""
    email = str(kontext.inhalt["person"] or "").strip()
    if not email:
        raise CommandError.rule(PERSON_LEER, "person")
    return email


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


def _bestehende(kontext: Kontext, bestehend: Any) -> OrganizationShare:
    """Bestehende Freigabe dieses Dokuments oder Ordners der eigenen Organisation (``share``), sonst 422."""
    if _person(kontext) or any(kontext.inhalt.get(feld) for feld in ("organization", "short_name", "coalition")):
        raise CommandError.rule(EMPFAENGER_WAEHLEN, "share")
    try:
        # Ohne select_related: Die Sperre (FOR UPDATE) verträgt keine äußeren Verknüpfungen auf nullbare Felder
        gefunden = bestehend.filter(pk=str(kontext.inhalt["share"])).first()
    except (ValueError, ValidationError):
        gefunden = None
    if gefunden is None:
        raise CommandError.rule(FREIGABE_UNBEKANNT, "share")
    return cast(OrganizationShare, gefunden)


def _stufe(kontext: Kontext) -> str:
    """Stufe der Freigabe; ohne Angabe Lesen (der Vertrag lässt nur ``view``, ``comment`` und ``edit`` zu)."""
    stufe = str(kontext.inhalt.get("level") or "view")
    if stufe not in OrganizationShare.LEVELS:
        raise CommandError.rule(STUFE_UNBEKANNT, "level")
    return stufe


@befehl(ANLEGEN, recht=dienst.TEILEN)
def anlegen(kontext: Kontext) -> HandlerResult:
    """
    Dokument oder Ordner mit einer anderen Organisation, einer Person dort oder einer Koalition teilen (Lesen,
    Kommentieren, Bearbeiten); bestehende ändern.
    """
    motion, ordner = _ziel(kontext)
    ablauf = _ablauf(kontext)
    stufe = _stufe(kontext)
    # Leere Person: derselbe Fehler auf beiden Wegen (mit und ohne ``share``), vor jeder Suche
    _person(kontext)
    # Privat heißt privat: Wer ein privates Dokument teilt, stellt es ausdrücklich auf „Geteilt“ (das öffnet es auch
    # über Ordner-Freigaben der Person)
    privat = motion is not None and motion.visibility == "private"
    if privat and not kontext.inhalt.get("make_shared"):
        raise CommandError.rule(PRIVAT_BESTAETIGEN, "make_shared")

    bestehend = OrganizationShare.objects.select_for_update().filter(
        organization=kontext.organization, motion=motion, folder=ordner
    )
    freigabe: OrganizationShare | None
    if kontext.inhalt.get("share"):
        # Bestehende Freigabe über ihre Kennung ändern (Stufe, Ablauf, Herunterladen), ohne Empfänger zu nennen
        freigabe = _bestehende(kontext, bestehend)
        empfaenger, person, koalition = freigabe.recipient, freigabe.person, freigabe.koalition
    else:
        # Die Suche nach einer Person kommt nach allen anderen Prüfungen (``_empfaenger``): Keine spätere Meldung verrät
        # dann, ob die Adresse Mitglied ist (das Tageslimit gilt für neue persönliche Freigaben deshalb schon dort)
        empfaenger, person, koalition, freigabe = _empfaenger(kontext, bestehend)
        if freigabe is None:
            if koalition is not None:
                bestehend = bestehend.filter(koalition=koalition)
            else:
                bestehend = bestehend.filter(recipient=empfaenger, person=person, koalition__isnull=True)
            freigabe = bestehend.first()

    # Vor dem ersten Eintrag: die Kettenköpfe aller beteiligten Protokolle in fester Reihenfolge (gegen Verklemmungen)
    from apps.work.faction import audit

    empfangende = koalition.aktive_organisationen() if koalition is not None else [empfaenger]
    audit.kettenkoepfe_sperren([kontext.organization, *empfangende])
    if privat:
        motion.visibility = "shared"
        motion.save(update_fields=["visibility", "updated_at"])
        kontext.protokoll("update", motion, beschreibung=DOKUMENT, sichtbarkeit="shared")
    empfaenger_angaben = {
        "recipient": str(empfaenger.pk) if empfaenger is not None else None,
        "person": str(person.pk) if person is not None else None,
        "coalition": str(koalition.pk) if koalition is not None else None,
    }
    if freigabe is None:
        if dienst.zu_viele_neue(kontext.organization):
            raise CommandError.rule(ZU_VIELE)
        freigabe = OrganizationShare(
            organization=kontext.organization,
            motion=motion,
            folder=ordner,
            recipient=empfaenger,
            person=person,
            koalition=koalition,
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
        return kontext.quittung(freigabe, **empfaenger_angaben, created=True)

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
        dienst.spiegel(
            freigabe,
            "update",
            **{k: v for k, v in dienst.angaben(freigabe).items() if k not in ("empfaenger", "person", "koalition")},
        )
    return kontext.quittung(freigabe, **empfaenger_angaben, created=False)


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
        OrganizationShare.objects.select_related("motion", "folder", "recipient", "person__user", "koalition"),
        kontext.inhalt["share"],
        meldung=FREIGABE_UNBEKANNT,
        sperren=True,
    )
    if not _darf_entziehen(kontext, freigabe):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    from apps.work.faction import audit

    audit.kettenkoepfe_sperren(dienst.beteiligte(freigabe))
    quittung = kontext.quittung(freigabe)
    kontext.protokoll("delete", freigabe, **dienst.angaben(freigabe))
    dienst.spiegel(freigabe, "delete", rueckzug=True, grund="entzogen")
    freigabe.delete()
    return quittung


@befehl(ENTFERNEN, recht=("motions.view", dienst.TEILEN, dienst.VERWALTEN), alle=False)
def entfernen(kontext: Kontext) -> HandlerResult:
    """
    Eingehende Freigabe einer anderen Organisation entfernen (von der empfangenden Organisation aus): wer dort alle
    Freigaben verwaltet (``dienst.verwaltet``, auch ohne „Anträge sehen“), bzw. bei einer persönlichen Freigabe die
    Person selbst (nur sie sieht sie). Das Recht am Befehl deckt beide Wege (eines genügt), die Fachfunktion prüft den
    jeweiligen.
    """
    freigabe: OrganizationShare = kontext.hole(
        OrganizationShare.objects.select_related("organization", "recipient", "koalition"),
        kontext.inhalt["share"],
        meldung=FREIGABE_UNBEKANNT,
        sperren=True,
        recipient=kontext.organization,
    )
    if freigabe.person_id:
        # Persönliche Freigaben kennt nur die Person; für alle anderen gibt es sie nicht
        if freigabe.person_id != kontext.membership.pk:
            raise CommandError.of(404, "nicht-gefunden", FREIGABE_UNBEKANNT)
    elif not dienst.verwaltet(kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    from apps.work.faction import audit

    audit.kettenkoepfe_sperren([kontext.organization, freigabe.organization])
    quittung = kontext.quittung(freigabe)
    # Hier im Protokoll der empfangenden Organisation, bei der Eigentümerin mit Kennzeichen „von der Empfängerin“. Eine
    # persönliche Freigabe nennt dort weder die Person noch, wer sie entfernt hat (das ist die Person, ``spiegel``)
    if freigabe.person_id:
        dienst.spiegel(freigabe, "delete", rueckzug=True, grund="von_der_person_entfernt")
    else:
        kontext.protokoll("delete", freigabe, beschreibung=dienst.SPIEGEL_EINGANG, von=freigabe.organization.name)
    # Entfernen ist ein Rückzug: Scheitert der Eintrag bei der Eigentümerin, steht hier ein Vermerk (``audit.spiegeln``)
    audit.spiegeln(
        "delete",
        freigabe,
        organization=freigabe.organization,
        vermerk_bei=kontext.organization,
        rueckzug=True,
        changes={
            **dienst.angaben(freigabe),
            "entfernt_von": "Person" if freigabe.person_id else "empfangende Organisation",
        },
        request=dienst.OHNE_ANFRAGE,
    )
    freigabe.delete()
    return quittung


def bei_privat_entziehen(kontext: Kontext, motion: Any) -> int:
    """
    Ein Dokument wird privat: Freigaben an andere Organisationen enden (privat heißt privat). Jede steht im
    Prüfprotokoll beider Organisationen. Gibt die Zahl zurück.
    """
    from apps.work.faction import audit

    # Erst die Freigaben (wie ``entziehen`` und ``entfernen``: Zeile, dann Kettenköpfe), dann die Köpfe
    freigaben = list(
        OrganizationShare.objects.select_for_update(of=("self",))
        .filter(motion=motion)
        .select_related("recipient", "organization")
    )
    audit.kettenkoepfe_sperren(
        [
            kontext.organization,
            *(organisation for freigabe in freigaben for organisation in dienst.beteiligte(freigabe)),
        ]
    )
    anzahl = 0
    for freigabe in freigaben:
        kontext.protokoll("delete", freigabe, grund="dokument_privat", **dienst.angaben(freigabe))
        dienst.spiegel(freigabe, "delete", rueckzug=True, grund="dokument_privat")
        freigabe.delete()
        anzahl += 1
    return anzahl
