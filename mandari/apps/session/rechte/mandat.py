# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rechte aus dem Mandat (Issue #761): was eine Person kraft ihrer Besetzung an Nichtöffentlichem sieht.

Grundlage ist allein die Besetzung einer Person mit verknüpftem Mandatskonto (#1899), dazu ausdrücklich zugewiesene
Einsicht für Personen ohne Mandat (``SessionMandateAccess``). Berechnet wird bei jedem Abruf; endet die Besetzung, endet
das Recht am selben Tag. Es ist ein reines Leserecht: Es öffnet weder den Sitzungsdienst noch einen Schreibweg.

**Zwei Stufen je Gremium**

- ``UNTERLAGEN``: Sitzungen mit nichtöffentlichem Teil, Vorlagen, Anlagen und Niederschriften.
- ``TAGESORDNUNG``: Ladung und Tagesordnung samt den Überschriften nichtöffentlicher Punkte (Zuhörrecht), keine
  Unterlagen und keine nichtöffentlichen Texte.

**Wer was sieht**

- Mitglied, Vorsitz und Stellvertretung im Vorsitz: Unterlagen ihres Gremiums, ebenso Hinzugewählte und sachkundige
  Bürgerinnen und Bürger. Beratende Mitglieder und Grundmandat ebenso, einstellbar.
- Persönliche Stellvertretung (``substitute_for``): nur im Vertretungsfall und nur die eine Sitzung, von der
  Vertretungsanfrage bzw. der Teilnahme bis zu einer einstellbaren Zahl von Tagen danach.
- Gast: nichts Nichtöffentliches.
- Mitglied der Vertretung: die übrigen Gremien seiner Körperschaft nach der Vorgabe (:data:`VORGABEN`), je Körperschaft
  und Gremium einstellbar. Nie etwas aus einer anderen Körperschaft des Mandanten.
- Hauptverwaltungsbeamtin bzw. Hauptverwaltungsbeamter und Gemeindedirektion: alle Gremien ihrer Körperschaft.
- Fraktionsvorsitz: die Gremien, in denen die Fraktion oder Gruppe vertreten ist, einstellbar.
- Ortsrat, Ortsvorsteherin und Ortsvorsteher: ihr Gremium und Vorlagen mit dem Merkmal „Betrifft Ortschaft“. Eine
  Ortschaft ohne Ortsrat führt der Sitzungsdienst als Gremium dieses Typs mit der Ortsvorsteherin als einziger Person.

**Rangfolge.** Vertrauliches (#774) und ein Mitwirkungsverbot gehen allem vor; beides prüfen die Aufrufer
(``visibility.Sicht``, ``pruefung.Zugriff``) vor diesen Rechten. Danach gilt je Gremium die weiteste Stufe, die eine der
Regeln ergibt.

**Erst mit der Ladung.** Vor der Ladung ist die Tagesordnung ein Arbeitsstand der Verwaltung: Sitzungen und ihre
Unterlagen zählen hier erst, wenn die Einladung versandt ist (:func:`geladen_q`). Eine Vorlage gehört dazu, sobald sie
auf der Tagesordnung einer solchen Sitzung steht oder dort beraten wird.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cached_property
from typing import Any, Final

from django.db.models import Q
from django.utils import timezone

UNTERLAGEN: Final = "documents"
TAGESORDNUNG: Final = "agenda"
KEINE: Final = "none"
_RANG: Final = {KEINE: 0, TAGESORDNUNG: 1, UNTERLAGEN: 2}

#: Stände, ab denen eine Sitzung geladen ist, auch ohne Versanddatum (Altbestand, Import)
GELADEN: Final = ("invitation_sent", "in_progress", "completed")

#: Aufgaben, die an einer Besetzung hängen; „Meine Gremien“ (#1903) bietet genau diese an
RUECKMELDUNG: Final = "rueckmeldung"
MAPPE: Final = "sitzungsmappe"
MITWIRKUNGSVERBOT: Final = "mitwirkungsverbot"
BENEHMEN: Final = "benehmen"
UNTERZEICHNUNG: Final = "unterzeichnung"
FREIGABE: Final = "freigabe"
AUFGABEN: Final = {
    RUECKMELDUNG: "Zu- oder Absagen",
    MAPPE: "Sitzungsmappe",
    MITWIRKUNGSVERBOT: "Mitwirkungsverbot anzeigen",
    BENEHMEN: "Benehmen zur Tagesordnung",
    UNTERZEICHNUNG: "Niederschrift unterzeichnen",
    FREIGABE: "Freigaben",
}

#: Anfang des Grundes bei zugewiesener Einsicht (die Seite der Person zeigt sie als eigene Zeile)
ZUGEWIESEN: Final = "Zugewiesen bis"

#: Funktionen, die zur Vertretung einer Körperschaft gehören (in einem Gremium vom Typ „Rat“)
_VERTRETUNG: Final = frozenset({"member", "chair", "deputy_chair", "hvb_deputy"})
_HVB: Final = frozenset({"hvb", "municipal_director"})
_BERATEND: Final = frozenset({"advisor", "basic_mandate"})
_FRAKTIONEN: Final = frozenset({"faction", "group"})
#: Gremientypen ohne Mandat: Ämter und Fachbereiche
_VERWALTUNG: Final = "department"
#: Eigene Teilnahme an einer Sitzung, die einen Vertretungsfall belegt
_TEILNAHME: Final = ("confirmed", "present", "joined_late", "left_early")


@dataclass(frozen=True)
class Regeln:
    """Regeln einer Körperschaft; leere Einstellungen folgen der Vorgabe des Landes."""

    ausschuesse: str = KEINE
    sonderausschuesse: str = KEINE
    ortsraete: str = KEINE
    beratende_noe: bool = True
    fraktionsvorsitz: bool = False
    nachlauf: int = 0
    vertretung: int = 14


#: Ohne eigene Vorgabe des Landes: nur die eigenen Gremien
VORGABE: Final = Regeln()
#: Niedersachsen: § 72 Abs. 2, § 78 Abs. 2 NKomVG (Zuhörrecht) und die Handreichung der Landesbeauftragten für den
#: Datenschutz für kommunale Abgeordnete (Oktober 2021)
VORGABEN: Final[dict[str, Regeln]] = {
    "NI": Regeln(ausschuesse=UNTERLAGEN, sonderausschuesse=TAGESORDNUNG, fraktionsvorsitz=True),
}


def vorgabe(tenant: Any) -> Regeln:
    """Vorgabe nach dem Landesprofil des Mandanten."""
    profil = tenant.state_profile if tenant.state_profile_id else None
    return VORGABEN.get(getattr(profil, "code", ""), VORGABE)


def regeln(body: Any, standard: Regeln) -> Regeln:
    """Regeln einer Körperschaft: ihre Einstellungen, sonst die Vorgabe."""
    if body is None:
        return standard

    def wahl(wert: Any, sonst: Any) -> Any:
        return sonst if wert in ("", None) else wert

    return Regeln(
        ausschuesse=wahl(body.mandate_committees, standard.ausschuesse),
        sonderausschuesse=wahl(body.mandate_special_committees, standard.sonderausschuesse),
        ortsraete=wahl(body.mandate_local_councils, standard.ortsraete),
        beratende_noe=wahl(body.mandate_advisory_non_public, standard.beratende_noe),
        fraktionsvorsitz=wahl(body.mandate_faction_chair, standard.fraktionsvorsitz),
        nachlauf=wahl(body.mandate_grace_days, standard.nachlauf),
        vertretung=wahl(body.mandate_substitute_days, standard.vertretung),
    )


def geladen_q(prefix: str = "") -> Q:
    """Sitzungen, deren Einladung versandt ist (oder die schon laufen bzw. abgeschlossen sind)."""
    return Q(**{f"{prefix}invitation_sent_at__isnull": False}) | Q(**{f"{prefix}meeting_state__in": GELADEN})


def geladen(meeting: Any) -> bool:
    """Geladene Sitzung nach :func:`geladen_q`."""
    return meeting.invitation_sent_at is not None or meeting.meeting_state in GELADEN


@dataclass
class Gremiumsrecht:
    """Was die Person an einem Gremium sieht und darf, mit den Gründen in Worten (für die Seite der Person)."""

    organization_id: str
    stufe: str = KEINE
    gruende: list[str] = field(default_factory=list)
    aufgaben: set[str] = field(default_factory=set)
    #: Nur Sitzungen bis zu diesem Tag (Nachlauf einer beendeten Besetzung)
    nur_bis: date | None = None

    def ergaenzen(self, stufe: str, grund: str, aufgaben: Iterable[str] = ()) -> None:
        """Weitere Regel für dasselbe Gremium: Es gilt die weiteste Stufe."""
        if _RANG[stufe] > _RANG[self.stufe]:
            self.stufe = stufe
        if grund not in self.gruende:
            self.gruende.append(grund)
        self.aufgaben.update(aufgaben)


@dataclass(frozen=True)
class Mandatsrechte:
    """
    Leserechte aus dem Mandat, je Abruf berechnet (:func:`fuer_person`). Ohne Mandat (:data:`OHNE`) leer.

    Die Q-Ausdrücke liefern ``None``, wenn es nichts zu ergänzen gibt; sie werden immer mit „oder“ an die übrigen
    Regeln gehängt und kennen weder Vertrauliches noch ein Mitwirkungsverbot.
    """

    person_id: Any = None
    gremien: tuple[Gremiumsrecht, ...] = ()
    #: Sitzungen aus dem Vertretungsfall und dem Nachlauf
    einzelne_sitzungen: frozenset[str] = frozenset()
    #: Ortschaften (Gremien vom Typ Ortsrat), deren Angelegenheiten die Person sieht
    ortschaften: frozenset[str] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.gremien or self.einzelne_sitzungen or self.ortschaften)

    @cached_property
    def unterlagen_gremien(self) -> frozenset[str]:
        """Gremien, deren Unterlagen die Person sieht."""
        return frozenset(g.organization_id for g in self.gremien if g.stufe == UNTERLAGEN and g.nur_bis is None)

    @cached_property
    def tagesordnung_gremien(self) -> frozenset[str]:
        """Gremien, von denen die Person nur Ladung und Tagesordnung sieht."""
        return frozenset(g.organization_id for g in self.gremien if g.stufe == TAGESORDNUNG and g.nur_bis is None)

    # -- Listenfilter --------------------------------------------------------------------------------------------

    def sitzung_q(self, prefix: str = "") -> Q | None:
        """Geladene Sitzungen, deren Nichtöffentliches die Person kraft Mandats sieht."""
        from .pruefung import sitzungen_der_gremien_q

        treffer = sitzungen_der_gremien_q(self.unterlagen_gremien, prefix)
        if self.einzelne_sitzungen:
            einzeln = Q(**{f"{prefix}pk__in": sorted(self.einzelne_sitzungen)})
            treffer = einzeln if treffer is None else treffer | einzeln
        return None if treffer is None else treffer & geladen_q(prefix)

    def tagesordnung_q(self, prefix: str = "") -> Q | None:
        """Geladene Sitzungen, von denen die Person nur Ladung und Tagesordnung sieht (Zuhörrecht)."""
        from .pruefung import sitzungen_der_gremien_q

        treffer = sitzungen_der_gremien_q(self.tagesordnung_gremien, prefix)
        return None if treffer is None else treffer & geladen_q(prefix)

    def umlauf_q(self, prefix: str = "") -> Q | None:
        """Umlaufverfahren der Gremien, deren Unterlagen die Person sieht."""
        if not self.unterlagen_gremien:
            return None
        return Q(**{f"{prefix}organization_id__in": sorted(self.unterlagen_gremien)})

    def vorlage_q(self, prefix: str = "") -> Q | None:
        """
        Vorlagen auf der Tagesordnung oder in der Beratungsfolge einer Sitzung aus :meth:`sitzung_q`, in einem
        Umlaufverfahren dieser Gremien oder zu einer Ortschaft der Person; nie Arbeitsstände.
        """
        from apps.session.models import (
            SessionAgendaItem,
            SessionCircularResolution,
            SessionConsultation,
            SessionPaper,
        )
        from apps.session.visibility import ARBEITSSTAENDE

        treffer = Q()
        sitzungen = self.sitzung_q("meeting__")
        if sitzungen is not None:
            tops = SessionAgendaItem.objects.filter(sitzungen, paper_id__isnull=False)
            beratungen = SessionConsultation.objects.filter(sitzungen)
            treffer |= Q(**{f"{prefix}pk__in": tops.order_by().values("paper_id")})
            treffer |= Q(**{f"{prefix}pk__in": beratungen.order_by().values("paper_id")})
        umlauf = self.umlauf_q()
        if umlauf is not None:
            umlaeufe = SessionCircularResolution.objects.filter(umlauf, paper_id__isnull=False)
            treffer |= Q(**{f"{prefix}pk__in": umlaeufe.order_by().values("paper_id")})
        if self.ortschaften:
            merkmal = SessionPaper.local_councils.through.objects.filter(
                sessionorganization_id__in=sorted(self.ortschaften)
            )
            beraten = SessionAgendaItem.objects.filter(geladen_q("meeting__"), paper_id__isnull=False)
            folge = SessionConsultation.objects.filter(geladen_q("meeting__"))
            treffer |= Q(**{f"{prefix}pk__in": merkmal.values("sessionpaper_id")}) & (
                Q(**{f"{prefix}pk__in": beraten.order_by().values("paper_id")})
                | Q(**{f"{prefix}pk__in": folge.order_by().values("paper_id")})
            )
        return treffer & ~Q(**{f"{prefix}status__in": ARBEITSSTAENDE}) if treffer else None

    # -- Prüfungen geladener Objekte -----------------------------------------------------------------------------

    @staticmethod
    def _beteiligt(meeting: Any, gremien: Collection[str]) -> bool:
        return bool(gremien) and any(str(org_id) in gremien for org_id in meeting.participating_organization_ids)

    def sieht_sitzung(self, meeting: Any) -> bool:
        """Geladenes Objekt nach :meth:`sitzung_q`."""
        if not geladen(meeting):
            return False
        return str(meeting.pk) in self.einzelne_sitzungen or self._beteiligt(meeting, self.unterlagen_gremien)

    def sieht_tagesordnung(self, meeting: Any) -> bool:
        """Geladenes Objekt nach :meth:`tagesordnung_q`."""
        return self._beteiligt(meeting, self.tagesordnung_gremien) and geladen(meeting)

    def sieht_umlauf(self, umlauf: Any) -> bool:
        """Geladenes Objekt nach :meth:`umlauf_q`."""
        return str(umlauf.organization_id) in self.unterlagen_gremien

    def sieht_vorlage(self, paper: Any) -> bool:
        """
        Geladenes Objekt nach :meth:`vorlage_q`. Die Kennungen kommen aus einer Abfrage je Abruf, nicht je Vorlage.
        """
        return str(paper.pk) in self._vorlagen

    @cached_property
    def _vorlagen(self) -> frozenset[str]:
        from apps.session.models import SessionPaper

        bedingung = self.vorlage_q()
        if bedingung is None:
            return frozenset()
        return frozenset(
            str(pk) for pk in SessionPaper.objects.filter(bedingung).order_by().values_list("pk", flat=True)
        )


#: Ohne Mandat: nichts
OHNE: Final = Mandatsrechte()


def fuer_konto(tenant_id: Any, user_id: Any, *, tag: date | None = None) -> Mandatsrechte:
    """Rechte aus dem Mandat, das dieses Konto im Mandanten hat (``SessionPerson.account``); ohne Mandat leer."""
    from apps.session.models import SessionPerson

    if user_id is None:
        return OHNE
    person = (
        SessionPerson.objects.filter(tenant_id=tenant_id, account_id=user_id, is_active=True)
        .select_related("tenant__state_profile")
        .first()
    )
    return fuer_person(person, tag=tag) if person is not None else OHNE


def fuer_person(person: Any, *, tag: date | None = None) -> Mandatsrechte:
    """
    Rechte aus dem Mandat einer Person am Stichtag. Ob ein Konto verknüpft ist, prüft der Aufrufer; so zeigt die Seite
    der Person auch vor der Einladung, was sie sehen wird.
    """
    if not person.is_active:
        return OHNE
    return _Berechnung(person, tag or timezone.localdate()).ergebnis()


class _Berechnung:
    """Eine Berechnung für eine Person und einen Tag; hält die gelesenen Gremien und Regeln."""

    def __init__(self, person: Any, tag: date) -> None:
        self.person = person
        self.tag = tag
        self.standard = vorgabe(person.tenant)
        self.rechte: dict[str, Gremiumsrecht] = {}
        self.auslaufend: dict[str, Gremiumsrecht] = {}
        self.ortschaften: set[str] = set()
        self.einzelne: set[str] = set()

    # -- Bestand -------------------------------------------------------------------------------------------------

    @cached_property
    def _koerperschaften(self) -> dict[Any, Any]:
        from apps.session.models import SessionBody

        return {body.pk: body for body in SessionBody.objects.filter(tenant_id=self.person.tenant_id)}

    def _koerperschaft(self, organization: Any) -> Any:
        """Körperschaft eines Gremiums; ohne Angabe die Standardkörperschaft (``body_service.body_q``)."""
        if organization.body_id in self._koerperschaften:
            return self._koerperschaften[organization.body_id]
        return next((body for body in self._koerperschaften.values() if body.is_default), None)

    def _regeln(self, organization: Any) -> Regeln:
        return regeln(self._koerperschaft(organization), self.standard)

    @cached_property
    def _gremien(self) -> dict[Any, list[Any]]:
        """Gremien des Mandanten je Körperschaft, ohne Ämter, Fraktionen und Gruppen."""
        from apps.session.models import SessionOrganization

        je_koerperschaft: dict[Any, list[Any]] = defaultdict(list)
        bestand = (
            SessionOrganization.objects.filter(tenant_id=self.person.tenant_id)
            .exclude(organization_type__in=[_VERWALTUNG, *_FRAKTIONEN])
            .only("pk", "body_id", "organization_type", "committee_kind", "mandate_access")
            .order_by()
        )
        for organization in bestand:
            je_koerperschaft[getattr(self._koerperschaft(organization), "pk", None)].append(organization)
        return je_koerperschaft

    def _nachbarn(self, organization: Any) -> list[Any]:
        """Gremien derselben Körperschaft."""
        return self._gremien[getattr(self._koerperschaft(organization), "pk", None)]

    # -- Regeln --------------------------------------------------------------------------------------------------

    def ergebnis(self) -> Mandatsrechte:
        from apps.session.models import SessionOrganizationMembership
        from apps.session.services.membership_service import running_q

        frist = max(
            [self.standard.nachlauf, *(regeln(b, self.standard).nachlauf for b in self._koerperschaften.values())]
        )
        besetzungen = (
            SessionOrganizationMembership.objects.filter(person=self.person)
            .filter(running_q(self.tag) | Q(end_date__lt=self.tag, end_date__gte=self.tag - timedelta(days=frist)))
            .select_related("organization", "substitute_for")
            .order_by("start_date")
        )
        for besetzung in besetzungen:
            ende = besetzung.end_date
            if ende is not None and ende < self.tag:
                if (self.tag - ende).days <= self._regeln(besetzung.organization).nachlauf:
                    self._besetzung(besetzung, nachlauf=True)
                continue
            if besetzung.start_date is None or besetzung.start_date <= self.tag:
                self._besetzung(besetzung, nachlauf=False)
        self._zuweisungen()
        self._nachlauf_sitzungen()
        # Eine beendete Besetzung zählt nur neben keinem laufenden Recht und nur mit Unterlagen (Nachlauf)
        auslaufend = (
            recht
            for kennung, recht in self.auslaufend.items()
            if kennung not in self.rechte and recht.stufe == UNTERLAGEN
        )
        return Mandatsrechte(
            person_id=self.person.pk,
            gremien=(*self.rechte.values(), *auslaufend),
            einzelne_sitzungen=frozenset(self.einzelne),
            ortschaften=frozenset(self.ortschaften),
        )

    def _geben(self, organization_id: Any, stufe: str, grund: str, aufgaben: Iterable[str], bis: date | None) -> None:
        ziel = self.rechte if bis is None else self.auslaufend
        kennung = str(organization_id)
        recht = ziel.setdefault(kennung, Gremiumsrecht(kennung, nur_bis=bis))
        if bis is not None and recht.nur_bis is not None:
            recht.nur_bis = max(recht.nur_bis, bis)
        recht.ergaenzen(stufe, grund, () if bis is not None else aufgaben)

    def _besetzung(self, besetzung: Any, *, nachlauf: bool) -> None:
        organization, rolle = besetzung.organization, besetzung.role
        typ = organization.organization_type
        if typ == _VERWALTUNG or rolle == "guest":
            return
        bis = besetzung.end_date if nachlauf else None
        if besetzung.substitute_for_id is not None:
            if not nachlauf:
                self._vertretung(besetzung)
            return
        regel = self._regeln(organization)
        funktion = besetzung.get_role_display()
        if rolle in _HVB:
            for nachbar in self._nachbarn(organization):
                leitet = (
                    nachbar.organization_type == "committee" and nachbar.committee_kind == "main" and rolle == "hvb"
                )
                aufgaben = {MAPPE, FREIGABE} | ({BENEHMEN, UNTERZEICHNUNG} if leitet else set())
                self._geben(nachbar.pk, UNTERLAGEN, funktion, aufgaben, bis)
            return
        if rolle == "local_mayor" and typ != "local_council":
            return  # Die Ortschaft steht am Gremium vom Typ Ortsrat (siehe Moduldokumentation)
        aufgaben = {RUECKMELDUNG, MAPPE, MITWIRKUNGSVERBOT}
        if rolle == "chair":
            aufgaben |= {BENEHMEN, UNTERZEICHNUNG}
        stufe = TAGESORDNUNG if rolle in _BERATEND and not regel.beratende_noe else UNTERLAGEN
        self._geben(organization.pk, stufe, funktion, aufgaben, bis)
        if typ == "local_council" and not nachlauf:
            self.ortschaften.add(str(organization.pk))
        if typ == "council" and rolle in _VERTRETUNG:
            self._mitglied_der_vertretung(organization, regel, bis)
        if typ in _FRAKTIONEN and rolle == "chair" and regel.fraktionsvorsitz:
            self._fraktionsvorsitz(organization, bis)

    def _mitglied_der_vertretung(self, vertretung: Any, regel: Regeln, bis: date | None) -> None:
        for gremium in self._nachbarn(vertretung):
            if gremium.pk == vertretung.pk:
                continue
            if gremium.organization_type == "council":
                stufe = UNTERLAGEN
            elif gremium.organization_type == "committee":
                stufe = regel.sonderausschuesse if gremium.committee_kind == "special" else regel.ausschuesse
            elif gremium.organization_type == "local_council":
                stufe = regel.ortsraete
            else:
                stufe = KEINE
            stufe = gremium.mandate_access or stufe
            if stufe != KEINE:
                self._geben(gremium.pk, stufe, "Mitglied der Vertretung", {MAPPE} if stufe == UNTERLAGEN else (), bis)

    def _fraktionsvorsitz(self, fraktion: Any, bis: date | None) -> None:
        """Gremien derselben Körperschaft, in denen ein Mitglied der Fraktion einen Sitz hat."""
        from apps.session.models import SessionOrganizationMembership
        from apps.session.services.membership_service import active_q

        laufend = SessionOrganizationMembership.objects.filter(active_q(self.tag)).order_by()
        mitglieder = laufend.filter(organization=fraktion).exclude(role="guest").values("person_id")
        vertreten = set(
            laufend.filter(person__in=mitglieder, substitute_for__isnull=True)
            .exclude(role="guest")
            .values_list("organization_id", flat=True)
        )
        for gremium in self._nachbarn(fraktion):
            stufe = gremium.mandate_access or UNTERLAGEN
            if gremium.pk in vertreten and stufe != KEINE:
                self._geben(gremium.pk, stufe, "Fraktionsvorsitz", {MAPPE} if stufe == UNTERLAGEN else (), bis)

    def _vertretung(self, besetzung: Any) -> None:
        """
        Vertretungsfall: Sitzungen, für die die vertretene Person um Vertretung gebeten hat und diese Person angefragt
        ist, oder an denen sie teilnimmt. Nimmt die vertretene Person ihre Absage zurück, endet er.
        """
        from apps.session.models import SessionAttendance, SessionInvitationRecipient, SessionMeeting

        from .pruefung import sitzungen_der_gremien_q

        seit = self.tag - timedelta(days=self._regeln(besetzung.organization).vertretung)
        erbeten = SessionAttendance.objects.filter(person=besetzung.substitute_for_id, substitute_requested=True)
        angefragt = SessionInvitationRecipient.objects.filter(
            person=self.person, substitute_for=besetzung.substitute_for_id
        )
        nimmt_teil = SessionAttendance.objects.filter(person=self.person, status__in=_TEILNAHME)
        sitzungen = SessionMeeting.objects.filter(
            sitzungen_der_gremien_q({str(besetzung.organization_id)}) or Q(pk__in=[]),
            Q(pk__in=erbeten.order_by().values("meeting_id"), invitation_dispatches__in=angefragt.values("dispatch_id"))
            | Q(pk__in=nimmt_teil.order_by().values("meeting_id")),
            start__date__gte=seit,
        )
        self.einzelne.update(str(pk) for pk in sitzungen.order_by().values_list("pk", flat=True))

    def _zuweisungen(self) -> None:
        """Ausdrücklich zugewiesene Einsicht; ohne Verpflichtung vor Beginn gibt es sie nicht (Datenbankregel)."""
        from apps.session.models import SessionMandateAccess

        gueltig = SessionMandateAccess.objects.filter(
            person=self.person, revoked_at__isnull=True, valid_from__lte=self.tag, valid_until__gte=self.tag
        ).prefetch_related("organizations")
        for zuweisung in gueltig:
            for organization in zuweisung.organizations.all():
                grund = f"{ZUGEWIESEN} {zuweisung.valid_until:%d.%m.%Y}"
                self._geben(organization.pk, UNTERLAGEN, grund, {MAPPE}, None)

    def _nachlauf_sitzungen(self) -> None:
        """Nachlauf: nur Sitzungen bis zum Ende der Besetzung, nie spätere."""
        from apps.session.models import SessionMeeting

        from .pruefung import sitzungen_der_gremien_q

        je_ende: dict[date, set[str]] = defaultdict(set)
        for recht in self.auslaufend.values():
            if recht.stufe == UNTERLAGEN and recht.nur_bis is not None:
                je_ende[recht.nur_bis].add(recht.organization_id)
        for ende, gremien in je_ende.items():
            bedingung = sitzungen_der_gremien_q(gremien)
            if bedingung is not None:
                treffer = SessionMeeting.objects.filter(bedingung, start__date__lte=ende).order_by()
                self.einzelne.update(str(pk) for pk in treffer.values_list("pk", flat=True))
