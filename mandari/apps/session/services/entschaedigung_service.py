# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entschädigung 2.0 (Issue #152): Regeln, Personengruppen, Vorschläge je Anlass und Prüfhinweise.

Konzept: ``docs/adr/20261209-session-entschaedigung-vorlagen-ablage.md``, Teil A.

- **Regeln** (``SessionEntschaedigungsregel``): je Postenart ein Betrag oder Satz, optional nur für eine
  Personengruppe, einen Anlass, eine Gremiumsart oder ein Gremium, mit Gültigkeit. Es gilt die genaueste Regel, die
  am Tag des Anlasses gilt (:func:`regel_fuer`): Gremium vor Personengruppe vor Gremiumsart vor Anlass.
- **Personengruppe:** festgelegt im Entschädigungsprofil, sonst aus den Mitgliedschaften (:func:`gruppe_aus`).
- **Vorschläge** (:class:`Regelwerk`): je anrechenbarer Anwesenheit und je Teilnahme an einer anerkannten
  Fraktionssitzung das Sitzungsgeld, dazu Fahrtkosten oder Wegepauschale und Verdienstausfall bzw.
  Haushaltsführung, wenn Profil und Regeln es hergeben. Der Abrechnungslauf
  (``allowance_service.generate_allowances``) legt sie als ausstehende Posten an.
- **Sitzungsgeld:** Satz je Gremium und Funktion (``SessionAllowanceRate``), sonst die passende Regel, sonst das
  Standard-Sitzungsgeld des Gremiums bzw. der Fraktion. Ohne Regeln rechnet Session also wie vor Issue #152.
- **Grenzen:** „höchstens je Tag“ und „höchstens je Jahr“ einer Regel zählen die Posten ihrer Art (und ihres
  Anlasses) je Person; „höchstens Stunden je Tag“ zählt die Stunden aller Posten mit Stunden am selben Tag.
- **Stunden:** Dauer der Anwesenheit (Beginn bzw. Ankunft bis Ende bzw. Abgang), nur im Zeitfenster der Regel, plus
  Wegezeit, aufgerundet auf die halbe Stunde.
- **Prüfhinweise** (:func:`pruefhinweise`): was eine Freigabe verhindert oder vorher geklärt sein sollte.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Any

from django.db.models import Q
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from apps.common.feldverschluesselung import Unlesbar

NULL = Decimal("0.00")

ANLASS_GREMIUM = "gremium"
ANLASS_FRAKTION = "fraktion"

SITZUNGSGELD = "sitzungsgeld"
WEGEPAUSCHALE = "wegepauschale"
FAHRTKOSTEN_KM = "fahrtkosten_km"
HAUSHALTSFUEHRUNG = "haushaltsfuehrung"
ARBEITGEBER = "arbeitgeber_erstattung"

#: Art des Verdienstausfalls im Profil → Postenart
VERDIENSTAUSFALL_ART: dict[str, str] = {
    "regel": "verdienstausfall_regel",
    "nachweis": "verdienstausfall_nachweis",
    "selbststaendig": "verdienstausfall_selbststaendig",
    "arbeitgeber": ARBEITGEBER,
}

#: Postenarten mit Stunden als Menge (gemeinsame Grenze „höchstens Stunden je Tag“)
STUNDEN_ARTEN = frozenset({*VERDIENSTAUSFALL_ART.values(), HAUSHALTSFUEHRUNG})

#: Postenarten mit dem Stundensatz aus dem Profil (Regelbetrag ist der Höchstsatz je Stunde)
EIGENER_SATZ = frozenset({"verdienstausfall_nachweis", ARBEITGEBER})

#: Nachweis im Profil (Bescheinigung oder Erklärung mit Ablaufdatum) deckt diese Arten ab
NACHWEIS_IM_PROFIL = frozenset({*VERDIENSTAUSFALL_ART.values(), HAUSHALTSFUEHRUNG}) - {ARBEITGEBER}

#: Nachweise, ohne die ein Posten nicht freigegeben wird
NACHWEIS_PFLICHT = frozenset({"beleg", "bescheinigung", "erklaerung"})

#: Nachweise, die als Unterlage mit Ablaufdatum im Profil liegen können; ein Beleg gehört dagegen zum einzelnen Posten
NACHWEIS_DAUERHAFT = frozenset({"bescheinigung", "erklaerung"})

#: Höchster Betrag eines Postens (``SessionAllowance.amount``: acht Stellen, zwei davon nach dem Komma)
SPEICHERGRENZE = Decimal("999999.99")

#: Postenarten, die nur von Hand entstehen (Betrag laut Beleg)
NUR_VON_HAND = frozenset({"fahrtkosten_beleg", "betreuung", "auslage"})

#: Personengruppen in der Reihenfolge, in der eine Mitgliedschaft die andere schlägt
GRUPPEN_VORRANG = (
    "ratsmitglied",
    "bezirksvertretung",
    "sachkundig_buerger",
    "sachkundig_einwohner",
    "hinzugewaehlt",
    "beirat",
    "sonstige",
)

#: Funktionen ohne eigene Entschädigung als Mitglied (hauptamtlich oder Gast)
OHNE_GRUPPE = frozenset({"guest", "hvb", "municipal_director"})


# =============================================================================
# Personengruppe
# =============================================================================


class ProfilUnlesbarError(Exception):
    """Das Entschädigungsprofil ist gerade nicht lesbar (Schlüsseltresor); nichts berechnen, später wiederholen."""


def profil_unlesbar(profil: Any) -> bool:
    """
    Ist eine Angabe des Profils gerade nicht lesbar (``Unlesbar``: Tresor nicht erreichbar, Schlüssel fehlt)?

    Dann darf nichts aus dem Profil gerechnet werden: Eine leer gelesene Personengruppe fiele auf die Mitgliedschaften
    zurück, ein leeres Verkehrsmittel auf die Wegepauschale. Der Posten bliebe falsch, weil spätere Läufe vorhandene
    Posten überspringen.
    """
    return profil is not None and any(
        isinstance(getattr(profil, feld.attname), Unlesbar) for feld in profil._meta.concrete_fields
    )


def gruppe_aus(mitgliedschaften: Iterable[tuple[str, str]]) -> str:
    """Personengruppe aus Mitgliedschaften (Funktion, Gremiumsart); ohne passende Mitgliedschaft „sonstige“."""
    gefunden: set[str] = set()
    for rolle, art in mitgliedschaften:
        if rolle in OHNE_GRUPPE:
            continue
        if rolle == "expert_citizen":
            gefunden.add("sachkundig_buerger")
        elif rolle == "co_opted":
            gefunden.add("hinzugewaehlt")
        elif art == "council":
            gefunden.add("ratsmitglied")
        elif art == "local_council":
            gefunden.add("bezirksvertretung")
        elif art in ("advisory", "youth_council"):
            gefunden.add("beirat")
    return next((gruppe for gruppe in GRUPPEN_VORRANG if gruppe in gefunden), "sonstige")


#: Mitgliedschaft für die Personengruppe: Funktion, Gremiumsart, Beginn, Ende (leer: offen)
Mitgliedschaft = tuple[str, str, date | None, date | None]


def mitgliedschaften(tenant: Any, kennungen: Iterable[Any], start: date, ende: date) -> dict[Any, list[Mitgliedschaft]]:
    """Mitgliedschaften je Person (Kennung), die den Zeitraum berühren, mit ihrer Gültigkeit (eine Abfrage)."""
    from apps.session.models import SessionOrganizationMembership

    zeilen: dict[Any, list[Mitgliedschaft]] = defaultdict(list)
    abfrage = (
        SessionOrganizationMembership.objects.filter(person_id__in=set(kennungen), organization__tenant=tenant)
        .filter(Q(start_date__isnull=True) | Q(start_date__lte=ende))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=start))
        .values_list("person_id", "role", "organization__organization_type", "start_date", "end_date")
    )
    for person_id, rolle, art, von, bis in abfrage:
        zeilen[person_id].append((rolle, art, von, bis))
    return zeilen


def gruppe_am(zeilen: Iterable[Mitgliedschaft], tag: date, profil: Any = None) -> str:
    """Personengruppe am Tag: aus dem Profil, sonst aus den Mitgliedschaften, die an diesem Tag gelten."""
    festgelegt = getattr(profil, "personengruppe", "")
    if festgelegt:
        return str(festgelegt)
    return gruppe_aus(
        (rolle, art) for rolle, art, von, bis in zeilen if (von is None or von <= tag) and (bis is None or bis >= tag)
    )


def personengruppen(
    tenant: Any, personen: Iterable[Any], start: date, ende: date, profile: dict[Any, Any] | None = None
) -> dict[Any, str]:
    """Personengruppe je Person (Kennung) im Zeitraum: aus dem Profil, sonst aus den Mitgliedschaften im Zeitraum."""
    kennungen = set(personen)
    profile = profile or {}
    if any(profil_unlesbar(profile.get(kennung)) for kennung in kennungen):
        raise ProfilUnlesbarError
    zeilen = mitgliedschaften(tenant, kennungen, start, ende)
    ergebnis: dict[Any, str] = {}
    for kennung in kennungen:
        festgelegt = getattr(profile.get(kennung), "personengruppe", "")
        ergebnis[kennung] = festgelegt or gruppe_aus((rolle, art) for rolle, art, _von, _bis in zeilen.get(kennung, ()))
    return ergebnis


def personengruppe(person: Any) -> tuple[str, bool]:
    """
    Personengruppe einer Person heute und ob sie im Profil festgelegt ist (für die Personenseite); leer, solange das
    Profil nicht lesbar ist.
    """
    heute = timezone.localdate()
    profil = getattr(person, "entschaedigungsprofil", None) if _hat_profil(person) else None
    try:
        gruppe = personengruppen(person.tenant, [person.pk], heute, heute, {person.pk: profil} if profil else None)
    except ProfilUnlesbarError:
        return "", False
    return gruppe[person.pk], bool(profil and profil.personengruppe)


def _hat_profil(person: Any) -> bool:
    from django.core.exceptions import ObjectDoesNotExist

    try:
        person.entschaedigungsprofil  # noqa: B018 – Zugriff lädt das Profil oder wirft
    except ObjectDoesNotExist:
        return False
    return True


# =============================================================================
# Regeln
# =============================================================================


def gilt_am(regel: Any, tag: date) -> bool:
    return regel.gueltig_ab <= tag and (regel.gueltig_bis is None or regel.gueltig_bis >= tag)


def _genauigkeit(regel: Any) -> tuple[int, date, datetime]:
    punkte = (
        8 * (regel.organization_id is not None)
        + 4 * bool(regel.personengruppe)
        + 2 * bool(regel.gremiumsart)
        + bool(regel.anlass)
    )
    return punkte, regel.gueltig_ab, regel.created_at or timezone.now()


def regel_fuer(regeln: Iterable[Any], art: str, *, gruppe: str, anlass: str, gremium: Any, tag: date) -> Any | None:
    """Genaueste Regel der Art, die für Personengruppe, Anlass und Gremium am Tag gilt (``None``: keine)."""
    passend = [
        regel
        for regel in regeln
        if regel.art == art
        and gilt_am(regel, tag)
        and regel.personengruppe in ("", gruppe)
        and regel.anlass in ("", anlass)
        and regel.gremiumsart in ("", getattr(gremium, "organization_type", ""))
        and regel.organization_id in (None, getattr(gremium, "pk", None))
    ]
    return max(passend, key=_genauigkeit, default=None)


# =============================================================================
# Anlass und Stunden
# =============================================================================


@dataclass(frozen=True)
class Anlass:
    """Grundlage von Vorschlägen: eine Anwesenheit (Gremiensitzung) oder eine Teilnahme an einer Fraktionssitzung."""

    person: Any
    art: str
    gremium: Any
    tag: date
    beginn: datetime | None
    ende: datetime | None
    rolle: str = ""
    attendance: Any = None
    teilnahme: Any = None


def _zeitpunkt(tag: date, uhrzeit: time) -> datetime:
    return timezone.make_aware(datetime.combine(tag, uhrzeit))


def _zuschneiden(
    beginn: datetime, ende: datetime | None, tag: date, ankunft: Any, abgang: Any
) -> tuple[datetime, datetime | None]:
    """
    Zeitraum auf Ankunft und Abgang der Person begrenzen.

    Uhrzeiten ohne Datum gelten am Tag des Anlasses. Reicht der Anlass über Mitternacht, gehört eine Ankunft vor
    seinem Beginn zum Folgetag (Sitzung 23:00 bis 2:00, Ankunft 0:30); ein Abgang vor der Ankunft ebenso.
    """
    folgetag = tag + timedelta(days=1)
    if ankunft is not None:
        da = _zeitpunkt(tag, ankunft)
        if da < beginn and ende is not None and _zeitpunkt(folgetag, ankunft) <= ende:
            da = _zeitpunkt(folgetag, ankunft)
        beginn = max(beginn, da)
    if abgang is not None and ende is not None:
        weg = _zeitpunkt(tag, abgang)
        if weg < beginn:
            weg = _zeitpunkt(folgetag, abgang)
        ende = min(ende, weg)
    return beginn, ende


def anlass_aus_anwesenheit(attendance: Any) -> Anlass:
    meeting = attendance.meeting
    tag = timezone.localtime(meeting.start).date()
    beginn = timezone.localtime(meeting.actual_start or meeting.start)
    roh_ende = meeting.actual_end or meeting.end
    ende = timezone.localtime(roh_ende) if roh_ende else None
    beginn, ende = _zuschneiden(beginn, ende, tag, attendance.arrival_time, attendance.departure_time)
    return Anlass(
        person=attendance.person,
        art=ANLASS_GREMIUM,
        gremium=meeting.organization,
        tag=tag,
        beginn=beginn,
        ende=ende,
        rolle=attendance.role,
        attendance=attendance,
    )


def anlass_aus_teilnahme(teilnahme: Any) -> Anlass:
    sitzung = teilnahme.sitzung
    beginn = _zeitpunkt(sitzung.datum, sitzung.beginn)
    ende = _zeitpunkt(sitzung.datum, sitzung.ende)
    if ende <= beginn:
        ende = _zeitpunkt(sitzung.datum + timedelta(days=1), sitzung.ende)
    beginn, bis = _zuschneiden(beginn, ende, sitzung.datum, teilnahme.ankunft, teilnahme.abgang)
    return Anlass(
        person=teilnahme.person,
        art=ANLASS_FRAKTION,
        gremium=sitzung.fraktion,
        tag=sitzung.datum,
        beginn=beginn,
        ende=bis,
        teilnahme=teilnahme,
    )


def halbe_stunde_auf(stunden: Decimal) -> Decimal:
    """Auf die halbe Stunde aufrunden: 1,1 → 1,5; 2,5 → 2,5."""
    return (stunden * 2).to_integral_value(rounding=ROUND_CEILING) / 2


def stunden(anlass: Anlass, regel: Any) -> Decimal | None:
    """
    Anrechenbare Stunden eines Anlasses nach der Regel; ``None``: Ende unbekannt (nicht berechenbar).

    Nur werktags (wenn die Regel es verlangt), nur im Zeitfenster der Regel; die Wegezeit kommt nur hinzu, wenn im
    Zeitfenster überhaupt Zeit anfällt.
    """
    if anlass.beginn is None or anlass.ende is None:
        return None
    if regel.nur_werktags and anlass.tag.weekday() >= 5:
        return NULL
    beginn, ende = anlass.beginn, anlass.ende
    if regel.zeitfenster_von is not None:
        beginn = max(beginn, _zeitpunkt(anlass.tag, regel.zeitfenster_von))
    if regel.zeitfenster_bis is not None:
        ende = min(ende, _zeitpunkt(anlass.tag, regel.zeitfenster_bis))
    sekunden = max((ende - beginn).total_seconds(), 0)
    if not sekunden:
        return NULL
    roh = Decimal(int(sekunden)) / Decimal(3600) + (regel.zuschlag_stunden or NULL)
    return halbe_stunde_auf(roh)


def _gedeckelt(betrag: Decimal, hoechstbetrag: Decimal | None) -> Decimal:
    betrag = betrag.quantize(Decimal("0.01"))
    return min(betrag, hoechstbetrag) if hoechstbetrag is not None else betrag


# =============================================================================
# Vorschläge
# =============================================================================


@dataclass
class Vorschlag:
    """Ein Posten, wie ihn der Abrechnungslauf anlegt."""

    kind: str
    amount: Decimal
    regel: Any = None
    menge: Decimal | None = None
    einzelsatz: Decimal | None = None
    steuer: str = ""
    zahlungsempfaenger: str = "person"
    nachweis: str = ""


@dataclass
class _Zaehler:
    """Posten und Stunden je Person für die Grenzen der Regeln (Bestand plus neue Posten des Laufs)."""

    anzahl: Counter[tuple[Any, ...]] = field(default_factory=Counter)
    stunden: defaultdict[tuple[Any, date], Decimal] = field(default_factory=lambda: defaultdict(Decimal))

    def zaehlen(self, person_id: Any, kind: str, art: str, tag: date | None, menge: Decimal | None) -> None:
        if tag is None:
            return
        for bereich in {"", art}:
            self.anzahl[(person_id, kind, bereich, tag)] += 1
            self.anzahl[(person_id, kind, bereich, tag.year)] += 1
        if kind in STUNDEN_ARTEN and menge:
            self.stunden[(person_id, tag)] += menge

    def erlaubt(self, person_id: Any, vorschlag: Vorschlag, tag: date) -> bool:
        regel = vorschlag.regel
        if regel is None:
            return True
        schluessel = (person_id, vorschlag.kind, regel.anlass)
        if regel.hoechstzahl_tag is not None and self.anzahl[(*schluessel, tag)] >= regel.hoechstzahl_tag:
            return False
        return not (
            regel.hoechstzahl_jahr is not None and self.anzahl[(*schluessel, tag.year)] >= regel.hoechstzahl_jahr
        )

    def stunden_frei(self, person_id: Any, tag: date, gewuenscht: Decimal, regel: Any) -> Decimal:
        if regel.hoechststunden_tag is None:
            return gewuenscht
        frei: Decimal = max(regel.hoechststunden_tag - self.stunden[(person_id, tag)], NULL)
        return min(gewuenscht, frei)


def _art_des_postens(attendance_id: Any, teilnahme_id: Any) -> str:
    if attendance_id is not None:
        return ANLASS_GREMIUM
    return ANLASS_FRAKTION if teilnahme_id is not None else ""


class Regelwerk:
    """
    Regeln, Sätze, Profile, Personengruppen und Zähler eines Mandanten für einen Abrechnungslauf.

    Lädt alles in wenigen Abfragen (:meth:`laden`) und rechnet dann je Anlass ohne weitere Abfragen.
    """

    def __init__(
        self,
        regeln: Sequence[Any],
        saetze: dict[tuple[Any, str], Decimal],
        profile: dict[Any, Any],
        mitgliedschaften: dict[Any, list[Mitgliedschaft]],
        zaehler: _Zaehler,
    ) -> None:
        self.regeln = regeln
        self.saetze = saetze
        self.profile = profile
        self.mitgliedschaften = mitgliedschaften
        self.zaehler = zaehler
        self._gruppen: dict[tuple[Any, date], str] = {}
        #: Anlässe, für die Stunden nicht berechenbar waren (Ende der Sitzung fehlt)
        self.ohne_dauer = 0
        #: Personen mit Verdienstausfall nach eigenem Satz, aber ohne Stundensatz im Profil
        self.ohne_satz = 0
        #: Vorschläge über der Speichergrenze (Art, Tag, Regel): nicht angelegt, sondern gemeldet
        self.zu_hoch: list[tuple[str, date, Any]] = []
        #: Personen, deren Profil gerade nicht lesbar ist: für sie entsteht in diesem Lauf nichts
        self.unlesbar = {person_id for person_id, profil in profile.items() if profil_unlesbar(profil)}

    @classmethod
    def laden(cls, tenant: Any, personen: Iterable[Any], start: date, ende: date) -> Regelwerk:
        from apps.session.models import (
            SessionAllowance,
            SessionAllowanceRate,
            SessionEntschaedigungsprofil,
            SessionEntschaedigungsregel,
        )
        from apps.session.services.allowance_service import zeitraum_q

        kennungen = set(personen)
        regeln = list(
            SessionEntschaedigungsregel.objects.filter(tenant=tenant, gueltig_ab__lte=ende).filter(
                Q(gueltig_bis__isnull=True) | Q(gueltig_bis__gte=start)
            )
        )
        saetze = {
            (satz.organization_id, satz.role): satz.amount
            for satz in SessionAllowanceRate.objects.filter(organization__tenant=tenant)
        }
        profile = {
            profil.person_id: profil
            for profil in SessionEntschaedigungsprofil.objects.filter(tenant=tenant, person_id__in=kennungen)
        }
        zeilen = mitgliedschaften(tenant, kennungen, start, ende)
        zaehler = _Zaehler()
        mit_grenzen = any(
            r.hoechstzahl_tag is not None or r.hoechstzahl_jahr is not None or r.hoechststunden_tag is not None
            for r in regeln
        )
        if mit_grenzen and kennungen:
            bestand = (
                SessionAllowance.objects.filter(tenant=tenant, person_id__in=kennungen)
                .exclude(status="cancelled")
                .filter(zeitraum_q(date(start.year, 1, 1), date(ende.year, 12, 31)))
                .annotate(
                    anlass_tag=Coalesce(
                        TruncDate("attendance__meeting__start"), "fraktionsteilnahme__sitzung__datum", "datum"
                    )
                )
                .values_list("person_id", "kind", "attendance_id", "fraktionsteilnahme_id", "anlass_tag", "menge")
            )
            for person_id, kind, attendance_id, teilnahme_id, tag, menge in bestand:
                zaehler.zaehlen(person_id, kind, _art_des_postens(attendance_id, teilnahme_id), tag, menge)
        return cls(regeln, saetze, profile, zeilen, zaehler)

    # --- Rechnen -----------------------------------------------------------------------------------------------

    def gruppe(self, person_id: Any, tag: date) -> str:
        """Personengruppe am Tag des Anlasses (Profil vor Mitgliedschaften, die an diesem Tag gelten)."""
        schluessel = (person_id, tag)
        if schluessel not in self._gruppen:
            self._gruppen[schluessel] = gruppe_am(
                self.mitgliedschaften.get(person_id, ()), tag, self.profile.get(person_id)
            )
        return self._gruppen[schluessel]

    def regel(self, art: str, anlass: Anlass) -> Any | None:
        return regel_fuer(
            self.regeln,
            art,
            gruppe=self.gruppe(anlass.person.pk, anlass.tag),
            anlass=anlass.art,
            gremium=anlass.gremium,
            tag=anlass.tag,
        )

    def vorschlaege(self, anlass: Anlass) -> list[Vorschlag]:
        """Posten für einen Anlass: Sitzungsgeld, Fahrt und Zeit, soweit Regeln und Profil sie hergeben."""
        if anlass.person.pk in self.unlesbar:
            return []
        profil = self.profile.get(anlass.person.pk)
        ergebnis: list[Vorschlag] = []
        for vorschlag in (self._sitzungsgeld(anlass, profil), self._fahrt(anlass, profil), self._zeit(anlass, profil)):
            if vorschlag is None:
                continue
            if vorschlag.amount > SPEICHERGRENZE:
                # Regel oder Profil ergeben einen unmöglichen Betrag: melden statt kürzen und statt den Lauf scheitern lassen
                self.zu_hoch.append((vorschlag.kind, anlass.tag, vorschlag.regel))
                continue
            ergebnis.append(vorschlag)
        return ergebnis

    def _sitzungsgeld(self, anlass: Anlass, profil: Any) -> Vorschlag:
        regel = self.regel(SITZUNGSGELD, anlass)
        if regel is None:
            betrag = anlass.gremium.allowance_amount or NULL
            if anlass.art == ANLASS_GREMIUM:
                betrag = self.saetze.get((anlass.gremium.pk, anlass.rolle), betrag)
            return Vorschlag(SITZUNGSGELD, betrag, steuer="aufwand")
        nachweis = self.nachweis_stand(SITZUNGSGELD, regel, profil, anlass.tag)
        satz = self.saetze.get((anlass.gremium.pk, anlass.rolle)) if anlass.art == ANLASS_GREMIUM else None
        if satz is not None:
            return Vorschlag(SITZUNGSGELD, satz, regel=regel, steuer=regel.steuer, nachweis=nachweis)
        return Vorschlag(
            SITZUNGSGELD,
            _gedeckelt(regel.betrag, regel.hoechstbetrag),
            regel=regel,
            steuer=regel.steuer,
            nachweis=nachweis,
        )

    def _fahrt(self, anlass: Anlass, profil: Any) -> Vorschlag | None:
        km = profil.entfernung if profil is not None else None
        if profil is not None and profil.verkehrsmittel == "kfz" and km:
            regel = self.regel(FAHRTKOSTEN_KM, anlass)
            if regel is not None:
                menge = (km * 2).quantize(Decimal("0.01"))
                return Vorschlag(
                    FAHRTKOSTEN_KM,
                    _gedeckelt(menge * regel.betrag, regel.hoechstbetrag),
                    regel=regel,
                    menge=menge,
                    einzelsatz=regel.betrag,
                    steuer=regel.steuer,
                    nachweis=self.nachweis_stand(FAHRTKOSTEN_KM, regel, profil, anlass.tag),
                )
        regel = self.regel(WEGEPAUSCHALE, anlass)
        if regel is None:
            return None
        return Vorschlag(
            WEGEPAUSCHALE,
            _gedeckelt(regel.betrag, regel.hoechstbetrag),
            regel=regel,
            steuer=regel.steuer,
            nachweis=self.nachweis_stand(WEGEPAUSCHALE, regel, profil, anlass.tag),
        )

    def _zeit(self, anlass: Anlass, profil: Any) -> Vorschlag | None:
        if profil is None:
            return None
        art = VERDIENSTAUSFALL_ART.get(profil.verdienstausfall)
        if art is None and profil.haushaltsfuehrung:
            art = HAUSHALTSFUEHRUNG
        if art is None:
            return None
        regel = self.regel(art, anlass)
        if regel is None:
            return None
        anrechenbar = stunden(anlass, regel)
        if anrechenbar is None:
            self.ohne_dauer += 1
            return None
        anrechenbar = self.zaehler.stunden_frei(anlass.person.pk, anlass.tag, anrechenbar, regel)
        if anrechenbar <= 0:
            return None
        satz = regel.betrag
        if art in EIGENER_SATZ:
            eigener = profil.stundensatz_betrag
            if eigener is None:
                self.ohne_satz += 1
                return None
            satz = min(eigener, regel.betrag)
        return Vorschlag(
            art,
            _gedeckelt(anrechenbar * satz, regel.hoechstbetrag),
            regel=regel,
            menge=anrechenbar,
            einzelsatz=satz,
            steuer=regel.steuer,
            zahlungsempfaenger="arbeitgeber" if art == ARBEITGEBER else "person",
            nachweis=self.nachweis_stand(art, regel, profil, anlass.tag),
        )

    @staticmethod
    def nachweis_stand(art: str, regel: Any, profil: Any, tag: date) -> str:
        """
        Stand des Nachweises: leer (nicht nötig), ``liegt_vor`` oder ``fehlt``.

        ``liegt_vor`` nur, wenn die Regel eine Bescheinigung oder Erklärung verlangt und das Profil eine am Tag gültige
        hat (Verdienstausfall, Haushaltsführung). Einen Beleg verlangt die Regel je Posten, den ersetzt das Profil nie.
        """
        if regel.nachweis not in NACHWEIS_PFLICHT:
            return ""
        gueltig_bis = getattr(profil, "nachweis_gueltig_bis", None)
        if (
            regel.nachweis in NACHWEIS_DAUERHAFT
            and art in NACHWEIS_IM_PROFIL
            and gueltig_bis is not None
            and gueltig_bis >= tag
        ):
            return "liegt_vor"
        return "fehlt"

    def erlaubt(self, anlass: Anlass, vorschlag: Vorschlag) -> bool:
        return self.zaehler.erlaubt(anlass.person.pk, vorschlag, anlass.tag)

    def zaehlen(self, anlass: Anlass, vorschlag: Vorschlag) -> None:
        self.zaehler.zaehlen(anlass.person.pk, vorschlag.kind, anlass.art, anlass.tag, vorschlag.menge)


# =============================================================================
# Posten von Hand
# =============================================================================


def nachweis_fuer_neuen_posten(
    tenant: Any, art: str, anlass_art: str, gremium: Any, person: Any, tag: date
) -> tuple[Any, str]:
    """
    Regel und Nachweis-Stand für einen Posten, den die Verwaltung von Hand anlegt: wie im Lauf, also mit der
    Personengruppe und einer gültigen Bescheinigung oder Erklärung aus dem Profil; Belegposten ohne Regel brauchen
    einen Nachweis. ``ProfilUnlesbarError``, solange das Profil nicht lesbar ist.
    """
    from apps.session.models import SessionEntschaedigungsprofil, SessionEntschaedigungsregel

    regeln = SessionEntschaedigungsregel.objects.filter(tenant=tenant, art=art)
    profil = SessionEntschaedigungsprofil.objects.filter(tenant=tenant, person=person).first()
    gruppe = personengruppen(tenant, [person.pk], tag, tag, {person.pk: profil} if profil else None)[person.pk]
    regel = regel_fuer(regeln, art, gruppe=gruppe, anlass=anlass_art, gremium=gremium, tag=tag)
    if regel is None:
        return None, ("fehlt" if art in NUR_VON_HAND else "")
    return regel, Regelwerk.nachweis_stand(art, regel, profil, tag)


def nachweis_noetig(posten: Any) -> bool:
    """Braucht der Posten einen Nachweis (laut Regel, ohne Regel bei Belegposten)? Dann ist „nicht nötig“ keine Wahl."""
    if posten.regel_id is not None:
        return bool(posten.regel.nachweis in NACHWEIS_PFLICHT)
    return bool(posten.kind in NUR_VON_HAND)


# =============================================================================
# Prüfhinweise
# =============================================================================


def pruefhinweise(positionen: Iterable[Any]) -> dict[Any, list[str]]:
    """
    Hinweise je Posten für die Prüfansicht: was die Freigabe verhindert oder vorher geklärt sein sollte.

    - Nachweis fehlt (die Freigabe überspringt solche Posten)
    - kein Empfängerkonto (Person bzw. Arbeitgeber), die SEPA-Datei ließe den Posten aus
    - mehrere Sitzungsgelder am selben Tag (Hinweis, keine Sperre; begrenzen lässt es sich mit einer Regel)
    """
    from apps.session.services.allowance_service import payee_account

    hinweise: dict[Any, list[str]] = defaultdict(list)
    konten: dict[tuple[Any, str], bool] = {}
    sitzungsgelder: Counter[tuple[Any, Any]] = Counter()
    liste = list(positionen)
    for posten in liste:
        if posten.kind == SITZUNGSGELD and posten.status != "cancelled" and posten.anlass_datum is not None:
            sitzungsgelder[(posten.person_id, posten.anlass_datum)] += 1
    for posten in liste:
        if posten.status == "cancelled":
            continue
        if posten.nachweis == "fehlt":
            hinweise[posten.pk].append("Nachweis fehlt")
        if posten.status in ("pending", "approved") and not posten.export_reference:
            schluessel = (posten.person_id, posten.zahlungsempfaenger)
            if schluessel not in konten:
                konten[schluessel] = bool(payee_account(posten)[1])
            if not konten[schluessel]:
                hinweise[posten.pk].append(
                    "Keine IBAN des Arbeitgebers"
                    if posten.zahlungsempfaenger == "arbeitgeber"
                    else "Keine IBAN hinterlegt"
                )
        if posten.kind == SITZUNGSGELD and sitzungsgelder[(posten.person_id, posten.anlass_datum)] > 1:
            hinweise[posten.pk].append("Mehrere Sitzungsgelder am selben Tag")
    return dict(hinweise)
