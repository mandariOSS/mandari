# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Kennzahlen zu Anträgen und Anfragen (Issue #1769): Eingänge, offene Vorgänge, Bearbeitungsdauer und Fristen je Monat,
aufgeschlüsselt nach Amt, Dezernat, einreichendem Gremium oder Art, dazu die Wartegründe.

- **Vorgänge und Ämter, nie Personen.** Es gibt keine Auswertung je Person; wer gehandelt hat, liest diese Datei nicht.
- **Mindestfallzahl:** Bearbeitungsdauer und Fristquote erscheinen erst ab ``MINDESTFALLZAHL`` abgeschlossenen Vorgängen.
  Ämter und Gremien mit weniger Vorgängen stehen zusammen in einer Zeile.
- **Bearbeitungsdauer:** Tage vom Eingang bis zur Antwort, Umwandlung oder Ablehnung. Zurückgezogene Vorgänge zählen
  nicht, sie enden ohne Zutun der Verwaltung.
- **Bestand vor Issue #1769** trägt kein Abschlussdatum. Umgewandelte Anträge enden dann mit der Anlage ihrer Vorlage; die
  übrigen zählen als Eingang, aber nicht bei Dauer und Bestand (``ohne_datum``).
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Final

from django.db.models import Exists, Min, OuterRef, Q
from django.utils import timezone

from ..models import (
    ANTRAGSARTEN,
    WARTEGRUENDE,
    SessionApplication,
    SessionApplicationProgress,
    SessionOrganization,
    SessionPaper,
)
from ..visibility import paper_q

#: Ab so vielen Vorgängen nennt eine Auswertung Dauer und Fristquote bzw. ein Amt oder Gremium einzeln
MINDESTFALLZAHL: Final = 5
#: Gliederungen (Wert in der Adresse, Bezeichnung)
GLIEDERUNGEN: Final = [("amt", "Amt"), ("dezernat", "Dezernat"), ("gremium", "Gremium"), ("art", "Art")]
#: Alter offener Vorgänge: Obergrenze in Tagen und Bezeichnung
ALTERSSTUFEN: Final = [
    (28, "bis 4 Wochen"),
    (91, "bis 3 Monate"),
    (182, "bis 6 Monate"),
    (365, "bis 1 Jahr"),
    (None, "über 1 Jahr"),
]
ZURUECKGEZOGEN: Final = "withdrawn"
OHNE_AMT: Final = "Noch ohne federführendes Amt"
OHNE_GREMIUM: Final = "Ohne Angabe"
#: Im Bürgerportal statt der Namen der Fraktionen, die über mandari Work einreichen
FRAKTIONEN: Final = "Fraktionen"


@dataclass(frozen=True)
class Auswahl:
    """Filter der Auswertung; leere Angaben heißen alle."""

    jahr: int
    amt: SessionOrganization | None = None
    gremium: SessionOrganization | None = None
    art: str = ""
    #: Ohne nichtöffentliche Vorgänge (Bürgerportal): Vorlage nichtöffentlich oder vertrauliche Angaben am Antrag
    nur_oeffentlich: bool = False


@dataclass(frozen=True)
class Vorgang:
    """Ein Antrag, auf das für die Auswertung Nötige verkürzt."""

    eingang: date
    art: str
    status: str
    ende: date | None
    frist: date | None
    amt: Any
    gremium: Any
    organisation: Any

    @property
    def ohne_datum(self) -> bool:
        return self.ende is None and self.status in SessionApplication.FINAL_STATUSES

    @property
    def offen(self) -> bool:
        return self.status not in SessionApplication.FINAL_STATUSES

    def offen_am(self, tag: date) -> bool:
        """Am Ende dieses Tages in Bearbeitung."""
        if self.eingang > tag or self.ohne_datum:
            return False
        return self.ende is None or self.ende > tag

    @property
    def dauer(self) -> int | None:
        """Tage bis zum Abschluss durch die Verwaltung."""
        if self.ende is None or self.status == ZURUECKGEZOGEN:
            return None
        return max((self.ende - self.eingang).days, 0)


@dataclass(frozen=True)
class Dauer:
    """Bearbeitungsdauer und Fristquote abgeschlossener Vorgänge; ``None`` heißt zu wenige für eine Aussage."""

    anzahl: int = 0
    median: int | None = None
    p90: int | None = None
    fristgerecht: int | None = None

    @classmethod
    def aus(cls, vorgaenge: Iterable[Vorgang]) -> Dauer:
        fertig = [v for v in vorgaenge if v.dauer is not None]
        tage = sorted(v.dauer for v in fertig if v.dauer is not None)
        mit_frist = [v for v in fertig if v.frist is not None]
        if len(tage) < MINDESTFALLZAHL:
            return cls(anzahl=len(tage))
        rechtzeitig = sum(1 for v in mit_frist if v.ende is not None and v.frist is not None and v.ende <= v.frist)
        return cls(
            anzahl=len(tage),
            median=round(median(tage)),
            # Nächster Rang: neun von zehn Vorgängen waren nach höchstens so vielen Tagen fertig
            p90=tage[math.ceil(0.9 * len(tage)) - 1],
            fristgerecht=round(rechtzeitig / len(mit_frist) * 100) if len(mit_frist) >= MINDESTFALLZAHL else None,
        )


@dataclass(frozen=True)
class Monat:
    erster: date
    anfragen: int
    antraege: int
    #: Offene Vorgänge am Monatsende, im laufenden Monat am heutigen Tag
    offen: int
    dauer: Dauer

    @property
    def eingaenge(self) -> int:
        return self.anfragen + self.antraege


@dataclass(frozen=True)
class Zeile:
    """Eine Zeile der Aufschlüsselung: Vorgänge mit Eingang oder Abschluss im Jahr und die heute offenen."""

    name: str
    eingaenge: int
    offen: int
    ueberfaellig: int
    dauer: Dauer


@dataclass(frozen=True)
class Wartegrund:
    name: str
    vorgaenge: int
    #: Median der Tage je Meldung, ab der Mindestfallzahl
    tage: int | None


@dataclass
class Kennzahlen:
    auswahl: Auswahl
    monate: list[Monat] = field(default_factory=list)
    offen: int = 0
    ueberfaellig: int = 0
    alter: list[tuple[str, int]] = field(default_factory=list)
    dauer: Dauer = field(default_factory=Dauer)
    wartegruende: list[Wartegrund] = field(default_factory=list)
    ohne_datum: int = 0

    @property
    def eingaenge(self) -> int:
        return sum(monat.eingaenge for monat in self.monate)

    @property
    def leer(self) -> bool:
        return not self.eingaenge and not self.offen and not self.dauer.anzahl


# =============================================================================
# Laden
# =============================================================================


def _tag(zeitpunkt: datetime | None) -> date | None:
    return timezone.localtime(zeitpunkt).date() if zeitpunkt is not None else None


def _filter(auswahl: Auswahl) -> Q:
    bedingung = Q()
    if auswahl.amt is not None:
        # Ein Dezernat umfasst seine Ämter
        bedingung &= Q(lead_department=auswahl.amt) | Q(lead_department__parent=auswahl.amt)
    if auswahl.gremium is not None:
        bedingung &= Q(origin_organization=auswahl.gremium)
    if auswahl.art:
        bedingung &= Q(application_type=auswahl.art)
    if auswahl.nur_oeffentlich:
        bedingung &= Q(additional_info_encrypted__isnull=True)
        # Die Sicht ohne NÖ-Rechte ist die der Öffentlichkeit; was sie nicht zeigt, zählt nicht mit
        vorlagen = SessionPaper.objects.filter(source_application=OuterRef("pk"))
        bedingung &= Q(~Exists(vorlagen.exclude(paper_q(("view_papers",)))))
    return bedingung


def vorgaenge(tenant_id: Any, auswahl: Auswahl) -> list[Vorgang]:
    """Vorgänge, die im Jahr eingegangen, in Bearbeitung gewesen oder abgeschlossen worden sind, und alle offenen."""
    return _laden([tenant_id], auswahl)[tenant_id]


def _laden(tenant_ids: Collection[Any], auswahl: Auswahl) -> dict[Any, list[Vorgang]]:
    beginn = date(auswahl.jahr, 1, 1)
    zeilen = (
        SessionApplication.objects.filter(_filter(auswahl), tenant_id__in=tenant_ids)
        .annotate(umgewandelt=Min("created_papers__created_at"))
        .values_list(
            "tenant_id",
            "submitted_at",
            "application_type",
            "status",
            "completed_on",
            "umgewandelt",
            "response_due",
            "lead_department_id",
            "origin_organization_id",
            "submitting_organization_id",
        )
    )
    geladen: dict[Any, list[Vorgang]] = {tenant_id: [] for tenant_id in tenant_ids}
    for tenant_id, eingang, art, status, ende, umgewandelt, frist, *zuordnung in zeilen:
        if ende is None and status == "converted":
            ende = _tag(umgewandelt)
        tag = _tag(eingang)
        assert tag is not None
        vorgang = Vorgang(tag, art, status, ende, frist, *zuordnung)
        im_jahr = tag.year <= auswahl.jahr and (tag >= beginn or (ende is not None and ende >= beginn))
        if vorgang.offen or im_jahr:
            geladen[tenant_id].append(vorgang)
    return geladen


# =============================================================================
# Auswerten
# =============================================================================


def _monatsenden(jahr: int, heute: date) -> Iterator[tuple[date, date]]:
    """Erster und letzter Tag je Monat, im laufenden Monat bis heute; künftige Monate fehlen."""
    for monat in range(1, 13):
        erster = date(jahr, monat, 1)
        if erster > heute:
            return
        naechster = date(jahr + monat // 12, monat % 12 + 1, 1)
        yield erster, min(naechster - timedelta(days=1), heute)


def _im_jahr_beendet(bestand: Iterable[Vorgang], jahr: int) -> list[Vorgang]:
    return [v for v in bestand if v.ende is not None and v.ende.year == jahr]


def _ueberfaellig(bestand: Iterable[Vorgang], heute: date) -> int:
    return sum(1 for v in bestand if v.offen and v.frist is not None and v.frist < heute)


def auswerten(tenant_id: Any, auswahl: Auswahl, bestand: list[Vorgang] | None = None) -> Kennzahlen:
    """Kennzahlen eines Jahres; offene, überfällige und das Alter gelten für heute."""
    heute = timezone.localdate()
    bestand = vorgaenge(tenant_id, auswahl) if bestand is None else bestand
    ergebnis = Kennzahlen(auswahl)
    for erster, letzter in _monatsenden(auswahl.jahr, heute):
        neu = Counter(v.art == "inquiry" for v in bestand if erster <= v.eingang <= letzter)
        ergebnis.monate.append(
            Monat(
                erster=erster,
                anfragen=neu[True],
                antraege=neu[False],
                offen=sum(1 for v in bestand if v.offen_am(letzter)),
                dauer=Dauer.aus(v for v in bestand if v.ende is not None and erster <= v.ende <= letzter),
            )
        )
    offene = [v for v in bestand if v.offen]
    ergebnis.offen = len(offene)
    ergebnis.ueberfaellig = _ueberfaellig(offene, heute)
    ergebnis.alter = _alter(offene, heute)
    ergebnis.dauer = Dauer.aus(_im_jahr_beendet(bestand, auswahl.jahr))
    ergebnis.ohne_datum = sum(1 for v in bestand if v.ohne_datum)
    ergebnis.wartegruende = _wartegruende(tenant_id, auswahl)
    return ergebnis


def _alter(offene: list[Vorgang], heute: date) -> list[tuple[str, int]]:
    stufen = [0] * len(ALTERSSTUFEN)
    for vorgang in offene:
        tage = (heute - vorgang.eingang).days
        stufen[next(i for i, (bis, _) in enumerate(ALTERSSTUFEN) if bis is None or tage <= bis)] += 1
    return [(name, anzahl) for (_, name), anzahl in zip(ALTERSSTUFEN, stufen, strict=True)]


def _wartegruende(tenant_id: Any, auswahl: Auswahl) -> list[Wartegrund]:
    """Wartegründe der Zwischenstände, die im Jahr galten: Vorgänge je Grund und wie lange sie warteten."""
    beginn = timezone.make_aware(datetime(auswahl.jahr, 1, 1))
    ende = timezone.make_aware(datetime(auswahl.jahr + 1, 1, 1))
    passend = SessionApplication.objects.filter(_filter(auswahl), tenant_id=tenant_id)
    meldungen = (
        SessionApplicationProgress.objects.filter(application__in=passend, created_at__lt=ende)
        .filter(Q(ended_at__isnull=True) | Q(ended_at__gte=beginn))
        .exclude(waiting_reason="")
        .values_list("application_id", "waiting_reason", "created_at", "ended_at")
    )
    jetzt = timezone.now()
    antraege: dict[str, set[Any]] = defaultdict(set)
    tage: dict[str, list[int]] = defaultdict(list)
    for antrag, grund, seit, bis in meldungen:
        antraege[grund].add(antrag)
        tage[grund].append(((bis or jetzt) - seit).days)
    namen = dict(WARTEGRUENDE)
    zeilen = [
        Wartegrund(
            namen[grund],
            len(kennungen),
            round(median(tage[grund])) if len(kennungen) >= MINDESTFALLZAHL else None,
        )
        for grund, kennungen in antraege.items()
    ]
    return sorted(zeilen, key=lambda zeile: (-zeile.vorgaenge, zeile.name))


def _zeile(name: str, teil: list[Vorgang], jahr: int) -> Zeile:
    return Zeile(
        name=name,
        eingaenge=sum(1 for v in teil if v.eingang.year == jahr),
        offen=sum(1 for v in teil if v.offen),
        ueberfaellig=_ueberfaellig(teil, timezone.localdate()),
        dauer=Dauer.aus(_im_jahr_beendet(teil, jahr)),
    )


def je_mandant(tenant_ids: Collection[Any], jahr: int) -> dict[Any, Zeile]:
    """Eine Zeile je Mandant für die Leitstelle (Issue #317), in einer Abfrage."""
    return {tenant_id: _zeile("", teil, jahr) for tenant_id, teil in _laden(tenant_ids, Auswahl(jahr)).items()}


def aufschluesseln(tenant_id: Any, auswahl: Auswahl, nach: str, bestand: list[Vorgang] | None = None) -> list[Zeile]:
    """
    Aufschlüsselung nach Amt, Dezernat, Gremium oder Art, die meisten Eingänge zuerst.

    Ämter und Gremien mit weniger als ``MINDESTFALLZAHL`` Vorgängen stehen zusammen in der letzten Zeile, damit sich von
    einer Zahl nicht auf eine einzelne Person im Amt schließen lässt.
    """
    bestand = vorgaenge(tenant_id, auswahl) if bestand is None else bestand
    gruppen: dict[str, list[Vorgang]] = defaultdict(list)
    benennen = _benenner(tenant_id, nach, bestand, oeffentlich=auswahl.nur_oeffentlich)
    for vorgang in bestand:
        gruppen[benennen(vorgang)].append(vorgang)

    fest = {OHNE_AMT, OHNE_GREMIUM, *([FRAKTIONEN] if auswahl.nur_oeffentlich else [])}
    klein = [] if nach == "art" else [name for name, teil in gruppen.items() if len(teil) < MINDESTFALLZAHL]
    klein = [name for name in klein if name not in fest]
    zeilen = [_zeile(name, teil, auswahl.jahr) for name, teil in gruppen.items() if name not in klein]
    zeilen.sort(key=lambda z: (z.name in fest, -z.eingaenge, -z.offen, z.name.casefold()))
    if klein:
        zusammen = [vorgang for name in klein for vorgang in gruppen[name]]
        einheit = "Gremien" if nach == "gremium" else "Dezernate" if nach == "dezernat" else "Ämter"
        name = f"{einheit} mit weniger als {MINDESTFALLZAHL} Vorgängen ({len(klein)})"
        zeilen.append(_zeile(name, zusammen, auswahl.jahr))
    return zeilen


def _benenner(tenant_id: Any, nach: str, bestand: list[Vorgang], *, oeffentlich: bool = False) -> Any:
    if nach == "art":
        arten = dict(ANTRAGSARTEN)
        return lambda v: arten.get(v.art, v.art)
    einheiten = {
        einheit.pk: einheit
        for einheit in SessionOrganization.objects.filter(tenant_id=tenant_id).only("name", "parent_id", "tenant_id")
    }
    if nach == "gremium":
        from apps.tenants.models import Organization

        # Einreichungen aus mandari Work ohne eingetragenes Gremium: der Name der Fraktion
        kennungen = {v.organisation for v in bestand if v.gremium is None and v.organisation is not None}
        fraktionen: dict[Any, str] = dict.fromkeys(kennungen, FRAKTIONEN)
        if not oeffentlich:
            fraktionen = dict(Organization.objects.filter(pk__in=kennungen).values_list("pk", "name"))
        return lambda v: (
            einheiten[v.gremium].name if v.gremium in einheiten else fraktionen.get(v.organisation, OHNE_GREMIUM)
        )

    def amt(vorgang: Vorgang) -> str:
        einheit = einheiten.get(vorgang.amt)
        if einheit is None:
            return OHNE_AMT
        if nach == "dezernat" and einheit.parent_id in einheiten:
            einheit = einheiten[einheit.parent_id]
        return str(einheit.name)

    return amt


def jahre(tenant_id: Any) -> list[int]:
    """Jahre mit Eingängen, das laufende immer; das neueste zuerst."""
    erster = SessionApplication.objects.filter(tenant_id=tenant_id).aggregate(erster=Min("submitted_at"))["erster"]
    heute = timezone.localdate().year
    beginn = timezone.localtime(erster).year if erster is not None else heute
    return list(range(heute, min(beginn, heute) - 1, -1))
