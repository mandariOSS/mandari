# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Präsentation „Demo-Drehbuch“ im Sitzungsdienst (``setup_demo_praesentation``, Issue #1588).

Auf dem Demo-Mandanten der Basisdemo (Mandant A) entstehen Wahlperiode und Nummernkreis des Profils, ein zweiter
Mandant B mit eigener Drucksachen-Zählung, die Zugänge der Leitstelle, im Profil stadtstaat eine Mandantengruppe mit
Leitstellen-Übersicht und eine gemeinsame Sitzung, ein Einreichungs-Token für die Musterfraktion und die
Drehbuch-Daten: kommende Sitzung mit Ö- und NÖ-Teil, Beratungsfolge, vergangene Sitzung mit Anwesenheit, namentlicher
Abstimmung, Protokoll und Beschlusskontrolle sowie offene Sitzungsgeld-Positionen für das Vier-Augen-Prinzip.

Feste Titel und Slugs sind natürliche Schlüssel, wiederholte Läufe aktualisieren statt zu verdoppeln. Ein erneuter
Lauf setzt die live gespielten Schritte zurück (TOP wieder öffentlich, Sitzungsgeld wieder offen). Vergebene
Vorlagennummern bleiben vergeben, Nummernkreise zählen nur aufwärts.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

from django.core.management.base import CommandError
from django.utils import timezone

from apps.accounts.models import User
from apps.common.demo_daten import DEMO_SESSION_SLUG, DEMO_START_DATE, DEMO_USERS
from apps.common.feldverschluesselung import aktualisieren_oder_anlegen, erster_mit, filtern, pks_mit
from apps.session.models import (
    SessionAgendaItem,
    SessionAllowance,
    SessionAllowanceRate,
    SessionAPIToken,
    SessionApplication,
    SessionAttendance,
    SessionConsultation,
    SessionLegislativeTerm,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionProtocol,
    SessionRole,
    SessionTenant,
    SessionTenantGroup,
    SessionTenantGroupMembership,
    SessionTenantGroupTenant,
    SessionUser,
)
from apps.session.services import (
    agenda_service,
    allowance_service,
    insight_service,
    numbering_service,
    protocol_lock,
    resolution_service,
    voting_service,
)

# ---------------------------------------------------------------------------
# Profile und feste Kennungen (Grundlage der Idempotenz und des Aufräumens)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Profil:
    """Wahlperiode und Nummernkreis-Preset eines Profils (siehe docs/SESSION.md#1-nummernkreise-für-vorlagen-und-drucksachen)."""

    preset: str
    wahlperiode: str
    nummer: int
    beginn: date


PROFILE: dict[str, Profil] = {
    "stadtstaat": Profil("stadtstaat_bezirk", "22. Wahlperiode", 22, date(2024, 6, 9)),
    "nrw": Profil("nrw_verwaltung_politik", "Wahlperiode 2025–2030", 1, date(2025, 11, 1)),
}

MANDANT_B_SLUG = "bezirksamt-musterstadt-sued-demo"
MANDANT_B_NAME = "Bezirksamt Musterstadt-Süd (Demo)"
TOKEN_NAME = "Demo-Drehbuch: Einreichung der Musterfraktion"

SITZUNG_KOMMEND = "Hauptausschuss (Demo-Drehbuch)"
SITZUNG_VERGANGEN = "Hauptausschuss (Demo-Drehbuch, vergangen)"
SITZUNG_VORBERATUNG = "Bauausschuss (Demo-Drehbuch, Vorberatung)"
SITZUNG_B = "Regionalausschuss (Demo-Drehbuch)"
SITZUNG_GEMEINSAM = "Gemeinsame Sitzung Haupt- und Bauausschuss (Demo-Drehbuch)"
#: Kommende Sitzung des Bauausschusses (Ladung noch offen): Ziel des Drehbuch-Antrags („TOP anlegen“)
SITZUNG_BAU_KOMMEND = "Ausschuss für Bauen und Verkehr (Demo-Drehbuch)"
DREHBUCH_SITZUNGEN = (
    SITZUNG_KOMMEND,
    SITZUNG_VERGANGEN,
    SITZUNG_VORBERATUNG,
    SITZUNG_GEMEINSAM,
    SITZUNG_BAU_KOMMEND,
)

#: Mandantengruppe mit Leitstelle (Issue #317), nur im Profil stadtstaat
GRUPPE_SLUG = "bezirke-musterstadt-demo"
GRUPPE_NAME = "Bezirke Musterstadt (Demo)"
TOP_VERKEHR = "Verkehrskonzept Innenstadt: gemeinsame Beratung"

TOP_EROEFFNUNG = "Eröffnung"
TOP_JUGENDZENTRUM = "Anmietung von Räumen für das Jugendzentrum"
TOP_SPORTHALLE = "Sanierung der Sporthalle am Stadtpark"
TOP_MITTEILUNGEN = "Mitteilungen der Verwaltung"
TOP_GRUNDSTUECK = "Grundstücksangelegenheit Flurstück 12/3"
BESCHLUSS_LASTENRAD = "Beschaffung von Lastenrädern für den Bauhof"
BESCHLUSS_HALTESTELLE = "Barrierefreier Umbau der Bushaltestelle Marktplatz"
TOP_REINIGUNG = "Vergabe der Reinigungsleistungen im Rathaus"

#: Gremien der Basisdemo in Mandant A (natürlicher Schlüssel: Name im Mandanten)
GREMIUM_HA = "Hauptausschuss"
GREMIUM_BAU = "Ausschuss für Bauen und Verkehr"
GREMIUM_REGIONAL = "Regionalausschuss"

#: Personen der Basisdemo (Schlüssel wie in setup_demo_environment)
PERSONEN = {
    "anna-amberg": ("Anna", "Amberg"),
    "bernd-birkholz": ("Bernd", "Birkholz"),
    "dieter-dahl": ("Dieter", "Dahl"),
    "elif-erden": ("Elif", "Erden"),
    "gisela-grote": ("Gisela", "Grote"),
    "hakan-heller": ("Hakan", "Heller"),
}
#: Zusätzliche Sitze im Hauptausschuss – die Basisdemo besetzt nur drei, eine Abstimmung mit
#: Ja, Nein und Enthaltung braucht mehr Stimmen
HA_ZUSATZ = ("dieter-dahl", "gisela-grote", "hakan-heller")

#: Sitzungsgeld-Sätze des Hauptausschusses je Funktion
SAETZE_HA = {"chair": Decimal("60.00"), "deputy_chair": Decimal("45.00"), "member": Decimal("35.00")}


@dataclass(frozen=True)
class Vorlage:
    """Drehbuch-Vorlage; der Betreff ist der natürliche Schlüssel im Mandanten, die Nummer vergibt der Kreis."""

    name: str
    status: str
    gremium: str
    sachverhalt: str
    beschlussvorschlag: str
    kosten: str = ""  # leer = keine finanziellen Auswirkungen
    oeffentlich: bool = True
    alter_tage: int = 30


VORLAGEN_A = (
    Vorlage(
        TOP_JUGENDZENTRUM,
        "scheduled",
        GREMIUM_HA,
        "Die offene Jugendarbeit zählt inzwischen über 80 Besuche am Tag, Gruppenräume fehlen. Im Erdgeschoss "
        "des Gebäudes Musterweg 12 stehen rund 240 m² leer. Die Verwaltung schlägt vor, die Räume für zunächst "
        "fünf Jahre anzumieten.",
        "Der Hauptausschuss beschließt die Anmietung der Räume im Gebäude Musterweg 12 für das Jugendzentrum "
        "zu den in der Anlage genannten Bedingungen.",
        "Jährliche Miete 28.800 € brutto zuzüglich Nebenkosten, Deckung im Teilhaushalt Jugend.",
        alter_tage=28,
    ),
    Vorlage(
        TOP_SPORTHALLE,
        "scheduled",
        GREMIUM_HA,
        "Für die Sanierung der Sporthalle am Stadtpark liegt die Ausführungsplanung vor: neuer Hallenboden, "
        "barrierefreie Umkleiden und eine Photovoltaikanlage auf dem Dach.",
        "Der Hauptausschuss stimmt der Ausführungsplanung zu und beauftragt die Verwaltung mit der Ausschreibung.",
        "Gesamtkosten 640.000 € brutto aus dem Budget für Schul- und Sportstätten.",
        alter_tage=21,
    ),
    Vorlage(
        TOP_GRUNDSTUECK,
        "scheduled",
        GREMIUM_HA,
        "Die Stadt kann das Flurstück 12/3 für die Erweiterung des Bauhofs erwerben. Kaufpreis und "
        "Verhandlungsspielraum stehen im vertraulichen Vermerk.",
        "Der Hauptausschuss ermächtigt die Verwaltung, die Kaufverhandlungen im Rahmen des vertraulichen "
        "Vermerks zu führen.",
        "Kaufpreis gemäß vertraulichem Vermerk.",
        oeffentlich=False,
        alter_tage=14,
    ),
    Vorlage(
        BESCHLUSS_LASTENRAD,
        "completed",
        GREMIUM_HA,
        "Der Bauhof erledigt viele kurze Wege in der Innenstadt mit Kleintransportern. Drei E-Lastenräder "
        "können einen Teil dieser Fahrten ersetzen.",
        "Der Hauptausschuss beschließt die Beschaffung von drei E-Lastenrädern für den Bauhof.",
        "ca. 24.000 € brutto, Förderquote 40 Prozent.",
        alter_tage=35,
    ),
    Vorlage(
        BESCHLUSS_HALTESTELLE,
        "completed",
        GREMIUM_HA,
        "Die Bushaltestelle Marktplatz ist nicht barrierefrei: Die Bordhöhe beträgt 12 cm, ein Leitsystem für "
        "blinde und sehbehinderte Menschen fehlt.",
        "Der Hauptausschuss beschließt den barrierefreien Umbau der Bushaltestelle Marktplatz.",
        "ca. 65.000 € brutto, Landesförderung ist beantragt.",
        alter_tage=35,
    ),
)

VORLAGEN_B = (
    Vorlage(
        "Neugestaltung des Marktplatzes Süd",
        "approved",
        GREMIUM_REGIONAL,
        "Der Marktplatz im Stadtteil Süd soll mehr Schatten, Sitzgelegenheiten und einen Trinkbrunnen bekommen.",
        "Der Regionalausschuss beschließt die Vorplanung zur Neugestaltung des Marktplatzes Süd.",
        "Planungskosten 35.000 € brutto.",
        alter_tage=12,
    ),
    Vorlage(
        "Radverkehrskonzept für den Stadtteil Süd",
        "approved",
        GREMIUM_REGIONAL,
        "Das Radverkehrskonzept bündelt Lückenschlüsse, Abstellanlagen und sichere Schulwege im Stadtteil Süd.",
        "Der Regionalausschuss nimmt das Radverkehrskonzept zustimmend zur Kenntnis.",
        alter_tage=8,
    ),
)

#: Arbeitsvorrat für die Leitstellen-Übersicht (Profil stadtstaat): eine Vorlage in Prüfung mit Frist
VORLAGE_LEITSTELLE = Vorlage(
    "Sanierung der Stadtteilbibliothek Süd",
    "review",
    GREMIUM_REGIONAL,
    "Dach und Heizung der Stadtteilbibliothek Süd sind sanierungsbedürftig; die Verwaltung legt ein Konzept vor.",
    "Der Regionalausschuss stimmt dem Sanierungskonzept für die Stadtteilbibliothek Süd zu.",
    "ca. 420.000 € brutto aus dem Sanierungsprogramm.",
    alter_tage=6,
)

#: Sitzungstermin ``tage`` Tage nach (negativ: vor) dem Aufbautag, an einem Werktag um 17 Uhr (wie die Basisdemo)
Termin = Callable[[int], datetime]


@dataclass
class Top:
    """Tagesordnungspunkt; der Betreff ist der natürliche Schlüssel in der Sitzung."""

    name: str
    vorlage: SessionPaper | None = None
    oeffentlich: bool = True
    felder: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Drehbuch:
    """Die Drehbuch-Sitzungen in Mandant A, für Ausgabe (Links, Spickzettel) und Tests."""

    sitzung_kommend: SessionMeeting
    sitzung_vergangen: SessionMeeting
    top_jugendzentrum: SessionAgendaItem
    beschluss: SessionAgendaItem
    #: Nur im Profil stadtstaat (Issue #317)
    sitzung_gemeinsam: SessionMeeting | None = None


# ---------------------------------------------------------------------------
# Mandanten, Zugänge und Profil
# ---------------------------------------------------------------------------


def demo_mandant() -> SessionTenant | None:
    """Demo-Mandant der Basisdemo (Mandant A), falls angelegt."""
    return SessionTenant.objects.filter(slug=DEMO_SESSION_SLUG).first()


def zugang(mandant: SessionTenant, key: str) -> SessionUser:
    """Zugang des Demo-Kontos ``key`` (``DEMO_USERS``) im Mandanten; fehlt er, ist die Basisdemo unvollständig."""
    gefunden = SessionUser.objects.filter(
        tenant=mandant, user__email_index=User.objects.email_index(DEMO_USERS[key]["email"])
    ).first()
    if gefunden is None:
        raise CommandError(
            f"Demo-Nutzer {DEMO_USERS[key]['email']} fehlt im Mandanten {mandant.slug} – "
            "bitte `python manage.py setup_demo_environment` ausführen."
        )
    return gefunden


def profil_anwenden(mandant: SessionTenant, profil: Profil, hinweise: list[str]) -> None:
    """Wahlperiode des Profils anlegen, die des anderen Profils entfernen, Preset übernehmen."""
    andere = [p.wahlperiode for p in PROFILE.values() if p.wahlperiode != profil.wahlperiode]
    filtern(SessionLegislativeTerm.objects.filter(tenant=mandant), name__in=andere).delete()
    aktualisieren_oder_anlegen(
        SessionLegislativeTerm.objects,
        "name",
        profil.wahlperiode,
        tenant=mandant,
        defaults={"number": profil.nummer, "start_date": profil.beginn},
    )
    vorher = sorted(mandant.number_ranges.filter(is_active=True).values_list("pattern", flat=True))
    numbering_service.apply_preset(mandant, profil.preset)
    nachher = sorted(mandant.number_ranges.filter(is_active=True).values_list("pattern", flat=True))
    drehbuch = [v.name for v in (*VORLAGEN_A, *VORLAGEN_B)]
    if vorher != nachher and filtern(mandant.papers, name__in=drehbuch).exists():
        hinweise.append(
            f"{mandant.name}: Nummernkreis gewechselt – bereits vergebene Nummern bleiben. "
            "Für durchgängig neue Nummern vorher mit --reset aufräumen."
        )


def im_buergerportal_veroeffentlichen(mandant: SessionTenant) -> None:
    """
    OParl-Schnittstelle freischalten (Issue #319) und Beschlüsse samt Umsetzungsstand im Bürgerportal veröffentlichen.

    Das Bürgerportal liest die OParl-Schnittstelle; der Veröffentlichungs-Schalter registriert die OParl-Quelle
    (``apps/session/signals.py``).
    """
    if mandant.oparl_public_since is None:
        mandant.oparl_public_since = timezone.now()
    mandant.insight_publish = True
    mandant.implementation_publish = True
    cast(Any, mandant).save(
        update_fields=["oparl_public_since", "insight_publish", "implementation_publish", "updated_at"]
    )


def mandant_b_anlegen(profil: Profil, hinweise: list[str]) -> SessionTenant:
    """Zweiter Demo-Mandant mit eigener Drucksachen-Zählung, Standardrollen und dem Nummernkreis des Profils."""
    mandant_b, _ = SessionTenant.objects.update_or_create(
        slug=MANDANT_B_SLUG,
        defaults={
            "name": MANDANT_B_NAME,
            "short_name": "Musterstadt-Süd (Demo)",
            "description": "Zweiter Demo-Mandant mit eigener Drucksachen-Zählung. Alle Daten sind synthetisch.",
            "is_active": True,
        },
    )
    # Wie beim Anlegen eines Mandanten (Issue #317): fehlende Standardrollen ergänzen
    cast(Any, SessionRole).ensure_default_roles(mandant_b)
    profil_anwenden(mandant_b, profil, hinweise)
    return mandant_b


def leitstellen_zugaenge(nutzer: Any, mandanten: list[SessionTenant]) -> dict[Any, SessionUser]:
    """Zugänge des Kontos mit der höchsten Administratorrolle in allen genannten Mandanten, je Mandantenkennung."""
    zugaenge: dict[Any, SessionUser] = {}
    for mandant in mandanten:
        eintrag, _ = SessionUser.objects.update_or_create(user=nutzer, tenant=mandant, defaults={"is_active": True})
        admin = mandant.roles.filter(is_admin=True).order_by("-priority").first()
        if admin is not None:
            eintrag.roles.set([admin])
        zugaenge[mandant.pk] = eintrag
    return zugaenge


def inhalte_b(mandant_b: SessionTenant, leitstelle: SessionUser, termin: Termin) -> None:
    """Mandant B: zwei Gremien, zwei Vorlagen mit eigener Nummernfolge, eine kommende Sitzung."""
    gremien = _gremien(mandant_b, {"Hauptausschuss": "HA", GREMIUM_REGIONAL: "RegA"})
    vorlagen = [_vorlage(mandant_b, v, gremien, leitstelle, leitstelle) for v in VORLAGEN_B]
    sitzung = _sitzung(mandant_b, gremien[GREMIUM_REGIONAL], SITZUNG_B, termin(10), "scheduled", leitstelle)
    _tagesordnung(sitzung, [Top(TOP_EROEFFNUNG), *(Top(v.name, v) for v in vorlagen)])


def gruppe_einrichten(
    mandanten: list[SessionTenant], nutzer: Any, leitstelle_b: SessionUser, *, mit_gruppe: bool, hinweise: list[str]
) -> SessionTenantGroup | None:
    """
    Mandantengruppe beider Bezirke mit der Leitstelle (Profil stadtstaat, Issue #317).

    Die Leitstelle sieht auf einer Seite die Arbeitsvorräte beider Bezirke. In B liegt dafür eine
    Vorlage in Prüfung mit Frist. Andere Profile entfernen Gruppe und Vorlage wieder.
    """
    if not mit_gruppe:
        SessionTenantGroup.objects.filter(slug=GRUPPE_SLUG).delete()
        filtern(SessionPaper.objects.filter(tenant__in=mandanten), name=VORLAGE_LEITSTELLE.name).delete()
        return None
    gruppe, _ = SessionTenantGroup.objects.update_or_create(
        slug=GRUPPE_SLUG,
        defaults={
            "name": GRUPPE_NAME,
            "description": "Demo: beide Bezirke mit gemeinsamer Leitstelle. Alle Daten sind synthetisch.",
            "is_active": True,
        },
    )
    for mandant in mandanten:
        zuordnung = SessionTenantGroupTenant.objects.filter(tenant=mandant).first()
        if zuordnung is None:
            SessionTenantGroupTenant.objects.create(group=gruppe, tenant=mandant)
        elif zuordnung.group_id != gruppe.pk:
            hinweise.append(
                f"{mandant.name} gehört bereits einer anderen Mandantengruppe an und wurde nicht umgehängt."
            )
    mitglied, angelegt = SessionTenantGroupMembership.objects.get_or_create(
        group=gruppe,
        user=nutzer,
        defaults={"role": SessionTenantGroupMembership.ROLE_LEITSTELLE, "note": "Demo-Drehbuch"},
    )
    if not angelegt and (not mitglied.is_active or mitglied.role != SessionTenantGroupMembership.ROLE_LEITSTELLE):
        mitglied.is_active, mitglied.role = True, SessionTenantGroupMembership.ROLE_LEITSTELLE
        mitglied.save(update_fields=["is_active", "role", "updated_at"])

    # Arbeitsvorrat in B: eine Vorlage in Prüfung mit Frist (noch nicht freigegeben)
    mandant_b = mandanten[-1]
    v = VORLAGE_LEITSTELLE
    aktualisieren_oder_anlegen(
        SessionPaper.objects,
        "name",
        v.name,
        tenant=mandant_b,
        defaults={
            "paper_type": "proposal",
            "status": v.status,
            "is_public": v.oeffentlich,
            "main_text": v.sachverhalt,
            "resolution_text": v.beschlussvorschlag,
            "date": timezone.localdate() - timedelta(days=v.alter_tage),
            "deadline": timezone.localdate() + timedelta(days=5),
            "main_organization": erster_mit(SessionOrganization.objects.filter(tenant=mandant_b), "name", v.gremium),
            "has_financial_impact": bool(v.kosten),
            "financial_impact_note": v.kosten,
            "created_by": leitstelle_b,
            "approved_by": None,
            "approved_at": None,
        },
    )
    return gruppe


# ---------------------------------------------------------------------------
# Einreichung aus Work
# ---------------------------------------------------------------------------


def einreichungs_token(mandant: SessionTenant, verwaltung: SessionUser) -> str:
    """Einreichungs-Token für den Mandanten neu ausstellen (ein früheres entfällt); liefert den Klartext."""
    SessionAPIToken.objects.filter(
        pk__in=pks_mit(SessionAPIToken.objects.filter(tenant=mandant), "name", [TOKEN_NAME])
    ).delete()
    _token, roh = SessionAPIToken.create_token(
        mandant,
        TOKEN_NAME,
        can_submit_applications=True,
        can_read_meetings=True,
        can_read_papers=True,
        description="Einreichungs-Token der Präsentationsumgebung (setup_demo_praesentation).",
        created_by=verwaltung,
    )
    return str(roh)


def eingang_entfernen(application_id: Any) -> None:
    """Eingang eines eingereichten Antrags samt daraus umgewandelter Vorlagen und Anlagen löschen (Probe zurücksetzen)."""
    if application_id is None:
        return
    eingang = SessionApplication.objects.filter(pk=application_id).first()
    if eingang is None:
        return
    for vorlage in eingang.created_papers.all():
        vorlage.delete()
    # Anlagen des Eingangs (Antragsfassung, Anhänge) blieben sonst ohne Antrag zurück
    eingang.files.all().delete()
    eingang.delete()


# ---------------------------------------------------------------------------
# Bausteine
# ---------------------------------------------------------------------------


def _gremien(mandant: SessionTenant, namen: dict[str, str]) -> dict[str, SessionOrganization]:
    gremien: dict[str, SessionOrganization] = {}
    for name, kurz in namen.items():
        gremien[name], _ = aktualisieren_oder_anlegen(
            SessionOrganization.objects,
            "name",
            name,
            tenant=mandant,
            defaults={
                "short_name": kurz,
                "organization_type": "committee",
                "default_meeting_location": "Bezirksamt Süd",
                "is_active": True,
            },
        )
    return gremien


def _vorlage(
    mandant: SessionTenant,
    vorlage: Vorlage,
    gremien: dict[str, SessionOrganization],
    ersteller: SessionUser,
    freigabe: SessionUser,
) -> SessionPaper:
    """Vorlage ohne Nummer anlegen – die Nummer vergibt der Nummernkreis beim ersten Speichern."""
    datum = timezone.localdate() - timedelta(days=vorlage.alter_tage)
    paper, _ = aktualisieren_oder_anlegen(
        SessionPaper.objects,
        "name",
        vorlage.name,
        tenant=mandant,
        defaults={
            "paper_type": "proposal",
            "status": vorlage.status,
            "is_public": vorlage.oeffentlich,
            "main_text": vorlage.sachverhalt,
            "resolution_text": vorlage.beschlussvorschlag,
            "date": datum,
            "main_organization": gremien[vorlage.gremium],
            "has_financial_impact": bool(vorlage.kosten),
            "financial_impact_note": vorlage.kosten,
            "created_by": ersteller,
            "approved_by": freigabe,
            "approved_at": timezone.make_aware(datetime.combine(datum, datetime.min.time())),
        },
    )
    return paper


def _sitzung(
    mandant: SessionTenant,
    gremium: SessionOrganization,
    name: str,
    beginn: datetime,
    status: str,
    ersteller: SessionUser,
    **weitere: Any,
) -> SessionMeeting:
    ort, strasse = ("Rathaus Musterstadt", "Rathausplatz 1")
    if mandant.slug != DEMO_SESSION_SLUG:
        ort, strasse = ("Bezirksamt Süd", "Marktplatz 5")
    sitzung, _ = aktualisieren_oder_anlegen(
        SessionMeeting.objects,
        "name",
        name,
        tenant=mandant,
        organization=gremium,
        defaults={
            "start": beginn,
            "end": beginn + timedelta(hours=3),
            "location": ort,
            "room": "Sitzungssaal 1",
            "street_address": strasse,
            "postal_code": "12345",
            "locality": "Musterstadt",
            "meeting_state": status,
            "is_public": True,
            "cancelled": False,
            "created_by": ersteller,
            **weitere,
        },
    )
    return sitzung


def _tagesordnung(sitzung: SessionMeeting, tops: list[Top]) -> dict[str, SessionAgendaItem]:
    """TOPs in der angegebenen Reihenfolge; Nummern (Ö 1..n, NÖ N1..) vergibt renumber_agenda."""
    punkte: dict[str, SessionAgendaItem] = {}
    for reihenfolge, top in enumerate(tops, start=1):
        punkte[top.name], _ = aktualisieren_oder_anlegen(
            SessionAgendaItem.objects,
            "name",
            top.name,
            meeting=sitzung,
            parent=None,
            defaults={
                "order": reihenfolge,
                "number": str(reihenfolge) if top.oeffentlich else f"N{reihenfolge}",
                "is_public": top.oeffentlich,
                "is_withdrawn": False,
                "paper": top.vorlage,
                **top.felder,
            },
        )
    agenda_service.renumber_agenda(sitzung)
    for punkt in punkte.values():
        punkt.refresh_from_db()
    return punkte


def _beratung(
    vorlage: SessionPaper,
    gremium: SessionOrganization,
    top: SessionAgendaItem,
    rolle: str,
    reihenfolge: int,
    ergebnis: str = "pending",
) -> None:
    """Station der Beratungsfolge, terminiert auf einen TOP (natürlicher Schlüssel: Vorlage + Gremium)."""
    SessionConsultation.objects.update_or_create(
        paper=vorlage,
        organization=gremium,
        defaults={
            "role": rolle,
            "authoritative": rolle == "decision",
            "order": reihenfolge,
            "meeting": top.meeting,
            "agenda_item": top,
            "result": ergebnis,
        },
    )


# ---------------------------------------------------------------------------
# Drehbuch in Mandant A
# ---------------------------------------------------------------------------


def drehbuch_anlegen(mandant: SessionTenant, *, termin: Termin, mit_gruppe: bool) -> Drehbuch:
    """Drehbuch-Daten in Mandant A; ``mit_gruppe``: gemeinsame Sitzung (Profil stadtstaat), sonst wird sie entfernt."""
    verwaltung = zugang(mandant, "verwaltung")
    sachbearbeitung = zugang(mandant, "sachbearbeitung")
    protokoll = zugang(mandant, "protokoll")
    gremien = {
        g.name: g
        for g in filtern(SessionOrganization.objects.filter(tenant=mandant), name__in=[GREMIUM_HA, GREMIUM_BAU])
    }
    personen: dict[str, SessionPerson] = {}
    for key, (vorname, nachname) in PERSONEN.items():
        person = filtern(SessionPerson.objects.filter(tenant=mandant), given_name=vorname, family_name=nachname).first()
        if person is not None:
            personen[key] = person
    if len(gremien) != 2 or len(personen) != len(PERSONEN):
        raise CommandError(
            "Gremien oder Personen der Basisdemo fehlen – bitte `python manage.py setup_demo_environment` ausführen."
        )
    ha, bau = gremien[GREMIUM_HA], gremien[GREMIUM_BAU]

    for key in HA_ZUSATZ:
        SessionOrganizationMembership.objects.update_or_create(
            organization=ha,
            person=personen[key],
            start_date=DEMO_START_DATE,
            defaults={"role": "member", "has_voting_rights": True},
        )

    vorlagen = {v.name: _vorlage(mandant, v, gremien, sachbearbeitung, verwaltung) for v in VORLAGEN_A}
    geheim = vorlagen[TOP_GRUNDSTUECK]
    cast(Any, geheim).set_confidential_text_encrypted(
        "Vertraulicher Vermerk (Demo): Verhandlungsspielraum bis 95 € je m², Gutachten liegt vor."
    )
    geheim.save()

    # --- Vorberatung im Bauausschuss (vergangen, Empfehlung) -------
    vorberatung = _sitzung(mandant, bau, SITZUNG_VORBERATUNG, termin(-10), "completed", verwaltung)
    tops_bau = _tagesordnung(
        vorberatung,
        [
            Top(TOP_EROEFFNUNG),
            Top(
                TOP_JUGENDZENTRUM,
                vorlagen[TOP_JUGENDZENTRUM],
                felder={
                    "vote_result": "approved",
                    "votes_yes": 3,
                    "votes_no": 0,
                    "votes_abstain": 0,
                    "resolution_text": "Der Ausschuss für Bauen und Verkehr empfiehlt dem Hauptausschuss, "
                    "der Anmietung zuzustimmen.",
                },
            ),
        ],
    )

    # --- Kommende Sitzung des Bauausschusses (geplant, Ladung noch offen) ---------------
    # Dorthin bringt die Verwaltung im Drehbuch die Vorlage aus dem Work-Antrag („TOP anlegen“).
    bau_kommend = _sitzung(mandant, bau, SITZUNG_BAU_KOMMEND, termin(9), "scheduled", verwaltung)
    tops_bau_kommend = _tagesordnung(bau_kommend, [Top(TOP_EROEFFNUNG), Top(TOP_MITTEILUNGEN)])
    # Eine Probe hängt dort einen TOP an; der nächste Lauf nimmt ihn wieder heraus
    bau_kommend.agenda_items.exclude(pk__in=[top.pk for top in tops_bau_kommend.values()]).delete()

    # --- Kommende Sitzung (Einladung fristgerecht versandt) --------
    beginn = termin(7)
    kommend = _sitzung(
        mandant,
        ha,
        SITZUNG_KOMMEND,
        beginn,
        "invitation_sent",
        verwaltung,
        # Ladungsfrist des Gremiums (Geschäftsordnung) plus einen Tag Puffer
        invitation_sent_at=beginn - timedelta(days=(ha.invitation_period_days or 0) + 1),
        invitation_text="Hiermit lade ich zur Sitzung des Hauptausschusses ein. Die Unterlagen stehen im "
        "Ratsinformationssystem bereit.",
    )
    tops_kommend = _tagesordnung(
        kommend,
        [
            Top(TOP_EROEFFNUNG),
            Top(TOP_JUGENDZENTRUM, vorlagen[TOP_JUGENDZENTRUM]),
            Top(TOP_SPORTHALLE, vorlagen[TOP_SPORTHALLE]),
            Top(TOP_GRUNDSTUECK, vorlagen[TOP_GRUNDSTUECK], oeffentlich=False),
        ],
    )

    # --- Beratungsfolge: Bauausschuss (Vorberatung) → Hauptausschuss (Entscheidung)
    jugendzentrum = vorlagen[TOP_JUGENDZENTRUM]
    _beratung(jugendzentrum, bau, tops_bau[TOP_JUGENDZENTRUM], "preliminary", 1, "approved")
    _beratung(jugendzentrum, ha, tops_kommend[TOP_JUGENDZENTRUM], "decision", 2)
    # Die übrigen Vorlagen haben eine Station – so verlinkt auch das Bürgerportal TOP und Vorgang
    for name in (TOP_SPORTHALLE, TOP_GRUNDSTUECK):
        _beratung(vorlagen[name], ha, tops_kommend[name], "decision", 1)

    vergangen, beschluss = _vergangene_sitzung(mandant, ha, vorlagen, personen, verwaltung, protokoll, termin)
    return Drehbuch(
        sitzung_kommend=kommend,
        sitzung_vergangen=vergangen,
        top_jugendzentrum=tops_kommend[TOP_JUGENDZENTRUM],
        beschluss=beschluss,
        sitzung_gemeinsam=_gemeinsame_sitzung(mandant, ha, bau, verwaltung, termin, mit_gruppe=mit_gruppe),
    )


def _vergangene_sitzung(
    mandant: SessionTenant,
    ha: SessionOrganization,
    vorlagen: dict[str, SessionPaper],
    personen: dict[str, SessionPerson],
    verwaltung: SessionUser,
    protokoll: SessionUser,
    termin: Termin,
) -> tuple[SessionMeeting, SessionAgendaItem]:
    """Anwesenheit, Abstimmung, Protokoll, Beschlusskontrolle und Sitzungsgeld."""
    heute = timezone.localdate()
    jetzt = timezone.now()
    vergangen = _sitzung(mandant, ha, SITZUNG_VERGANGEN, termin(-21), "completed", verwaltung)
    # Die Drehbuch-Niederschrift ist genehmigt und damit gesperrt (Issue #318). Der Aufbau setzt
    # Tagesordnung, Stimmen und Niederschrift bei jedem Lauf auf den Ausgangsstand – als Datenpflege,
    # nicht als Änderung der Niederschrift.
    with protocol_lock.permit(vergangen.pk):
        tops = _tagesordnung(
            vergangen,
            [
                Top(
                    TOP_EROEFFNUNG,
                    felder={
                        "protocol_note": "Der Vorsitz eröffnet die Sitzung und stellt die Beschlussfähigkeit fest."
                    },
                ),
                Top(
                    BESCHLUSS_LASTENRAD,
                    vorlagen[BESCHLUSS_LASTENRAD],
                    felder={
                        "voting_method": "roll_call",
                        "vote_result": "approved",
                        "resolution_text": vorlagen[BESCHLUSS_LASTENRAD].resolution_text,
                        "protocol_note": "Die Verwaltung erläutert Förderung und Einsatzplanung. Namentliche "
                        "Abstimmung auf Antrag eines Mitglieds.",
                        "implementation_status": "in_progress",
                        "implementation_recipient": "Bauhof (Demo)",
                        "implementation_deadline": heute + timedelta(days=14),
                        "implementation_note": "Ausschreibung veröffentlicht, Angebotsfrist läuft.",
                        "implementation_public": True,
                        "implementation_public_note": "Die Ausschreibung läuft, die Räder kommen voraussichtlich "
                        "im nächsten Quartal.",
                        "implementation_updated_at": jetzt - timedelta(days=3),
                        "implementation_updated_by": verwaltung,
                    },
                ),
                Top(
                    BESCHLUSS_HALTESTELLE,
                    vorlagen[BESCHLUSS_HALTESTELLE],
                    felder={
                        "voting_method": "summary",
                        "vote_result": "approved",
                        "votes_yes": 5,
                        "votes_no": 0,
                        "votes_abstain": 0,
                        "resolution_text": vorlagen[BESCHLUSS_HALTESTELLE].resolution_text,
                        "implementation_status": "open",
                        "implementation_recipient": "Tiefbauamt (Demo)",
                        # Frist bereits verstrichen: zeigt Überfällig-Filter und Erinnerung
                        "implementation_deadline": heute - timedelta(days=7),
                        "implementation_public": True,
                        "implementation_updated_at": None,
                        "implementation_updated_by": None,
                    },
                ),
                Top(
                    TOP_REINIGUNG,
                    oeffentlich=False,
                    felder={"vote_result": "approved", "votes_yes": 4, "votes_no": 0, "votes_abstain": 1},
                ),
            ],
        )
        for name in (BESCHLUSS_LASTENRAD, BESCHLUSS_HALTESTELLE):
            _beratung(vorlagen[name], ha, tops[name], "decision", 1, "approved")
        reinigung = tops[TOP_REINIGUNG]
        cast(Any, reinigung).set_resolution_text_encrypted(
            "Der Auftrag wird an den wirtschaftlichsten Bieter (Angebot Nr. 2) vergeben."
        )
        cast(Any, reinigung).set_protocol_note_encrypted("Beratung der Angebote unter Ausschluss der Öffentlichkeit.")
        reinigung.save()

        # --- Anwesenheit und namentliche Abstimmung --------------------
        anwesenheit = [
            ("anna-amberg", "present", "chair"),
            ("elif-erden", "present", "deputy_chair"),
            ("bernd-birkholz", "present", "member"),
            ("dieter-dahl", "present", "member"),
            ("gisela-grote", "present", "member"),
            ("hakan-heller", "excused", "member"),
        ]
        for key, status, rolle in anwesenheit:
            SessionAttendance.objects.update_or_create(
                meeting=vergangen,
                person=personen[key],
                defaults={
                    "status": status,
                    "role": rolle,
                    "has_voting_rights": True,
                    "excuse_reason": "Terminüberschneidung (Demo)" if status == "excused" else "",
                },
            )
        lastenrad = tops[BESCHLUSS_LASTENRAD]
        voting_service.capture_votes(
            lastenrad,
            {
                personen["anna-amberg"]: "yes",
                personen["elif-erden"]: "yes",
                personen["bernd-birkholz"]: "no",
                personen["dieter-dahl"]: "yes",
                personen["gisela-grote"]: "abstain",
            },
            recorded_by=protokoll,
        )
        # Beschlussnummern (B/<Jahr>/<lfd>) – einmal vergeben, bleiben bei jedem weiteren Lauf
        resolution_service.ensure_numbers_for_meeting(vergangen)

        # --- Protokoll: Ö-Teil im Klartext, NÖ-Teil verschlüsselt ------
        niederschrift, _ = SessionProtocol.objects.update_or_create(
            meeting=vergangen,
            defaults={
                "content": (
                    "Sitzung des Hauptausschusses (Demo-Drehbuch).\n\n"
                    f"TOP 1 – {TOP_EROEFFNUNG}: Der Vorsitz stellt die ordnungsgemäße Ladung und die "
                    "Beschlussfähigkeit fest.\n\n"
                    f"TOP 2 – {BESCHLUSS_LASTENRAD}: Namentliche Abstimmung, angenommen mit 3 Ja-Stimmen, "
                    "1 Nein-Stimme und 1 Enthaltung.\n\n"
                    f"TOP 3 – {BESCHLUSS_HALTESTELLE}: Einstimmig angenommen."
                ),
                "status": "approved",
                "created_by": protokoll,
                "approved_by": verwaltung,
                "approved_at": jetzt - timedelta(days=14),
                "approval_note": "Genehmigt durch den Vorsitz (Demo).",
                "chair_name": personen["anna-amberg"].display_name,
                "recorder_name": f"{protokoll.user.first_name} {protokoll.user.last_name}".strip(),
            },
        )
        cast(Any, niederschrift).set_content_encrypted(
            f"Nichtöffentlicher Teil – TOP N1 {TOP_REINIGUNG}: Der Ausschuss vergibt den Auftrag an den "
            "wirtschaftlichsten Bieter (4 Ja-Stimmen, 1 Enthaltung)."
        )
        niederschrift.save()

    _sitzungsgeld(mandant, ha, vergangen, verwaltung)
    return vergangen, lastenrad


def _sitzungsgeld(
    mandant: SessionTenant, ha: SessionOrganization, vergangen: SessionMeeting, verwaltung: SessionUser
) -> None:
    """Sätze des Hauptausschusses und offene Positionen, erzeugt von der Verwaltung (Vier-Augen-Prinzip)."""
    for rolle, betrag in SAETZE_HA.items():
        SessionAllowanceRate.objects.update_or_create(
            organization=ha, role=rolle, defaults={"amount": betrag, "currency": "EUR"}
        )
    # Probe zurücksetzen: Positionen wieder offen und von der Verwaltung erzeugt
    for position in SessionAllowance.objects.filter(attendance__meeting=vergangen):
        if position.status == "pending" and position.created_by_id == verwaltung.pk:
            continue
        position.status = "pending"
        position.created_by = verwaltung
        position.approved_by = None
        position.approved_at = None
        position.paid_at = None
        position.export_reference = ""
        position.export_date = None
        position.save()
    tag = timezone.localtime(vergangen.start).date()
    allowance_service.generate_allowances(mandant, tag, tag, organization=ha, created_by=verwaltung)


def _gemeinsame_sitzung(
    mandant: SessionTenant,
    ha: SessionOrganization,
    bau: SessionOrganization,
    verwaltung: SessionUser,
    termin: Termin,
    *,
    mit_gruppe: bool,
) -> SessionMeeting | None:
    """
    Gemeinsame Sitzung von Haupt- und Bauausschuss (Profil stadtstaat, Issue #317).

    Hakan Heller sitzt in beiden Ausschüssen: Die Ladung nennt ihn einmal, er hat eine Stimme.
    """
    if not mit_gruppe:
        filtern(SessionMeeting.objects.filter(tenant=mandant), name=SITZUNG_GEMEINSAM).delete()
        return None
    sitzung = _sitzung(mandant, ha, SITZUNG_GEMEINSAM, termin(14), "scheduled", verwaltung)
    sitzung.joint_organizations.set([bau])
    _tagesordnung(sitzung, [Top(TOP_EROEFFNUNG), Top(TOP_VERKEHR)])
    return sitzung


# ---------------------------------------------------------------------------
# Bürgerportal
# ---------------------------------------------------------------------------


def buergerportal_quelle(mandant: SessionTenant) -> Any:
    """OParl-Quelle des Mandanten für das Bürgerportal registrieren bzw. aktivieren (wie der Veröffentlichungs-Schalter)."""
    quelle, _ = insight_service.register_source(mandant)
    return quelle


# ---------------------------------------------------------------------------
# Aufräumen
# ---------------------------------------------------------------------------


def drehbuch_entfernen(mandant_a: SessionTenant) -> tuple[int, int, int]:
    """
    Drehbuch-Daten in Mandant A entfernen und ihn auf den Stand der Basisdemo bringen (Standard-Nummernkreis, keine
    Veröffentlichung). Liefert die Zahl der gelöschten Token, Sitzungen (mit abhängigen) und Vorlagen (mit
    Beratungsfolge).
    """
    token, _ = SessionAPIToken.objects.filter(
        pk__in=pks_mit(SessionAPIToken.objects.filter(tenant=mandant_a), "name", [TOKEN_NAME])
    ).delete()
    sitzungen = filtern(SessionMeeting.objects.filter(tenant=mandant_a), name__in=DREHBUCH_SITZUNGEN)
    # Die Drehbuch-Niederschrift ist genehmigt (Issue #318); das Aufräumen der Präsentation ist
    # Datenpflege und löscht die Sitzung ausdrücklich mit (Sperre bei Sammel-Löschen, Issue #427).
    with ExitStack() as erlaubt:
        for pk in sitzungen.values_list("pk", flat=True):
            erlaubt.enter_context(protocol_lock.permit(pk))
        anzahl_sitzungen, _ = sitzungen.delete()
    anzahl_vorlagen, _ = filtern(
        SessionPaper.objects.filter(tenant=mandant_a), name__in=[v.name for v in VORLAGEN_A]
    ).delete()
    hauptausschuss = filtern(SessionOrganization.objects.filter(tenant=mandant_a), name=GREMIUM_HA)
    SessionAllowanceRate.objects.filter(organization__in=hauptausschuss, role__in=list(SAETZE_HA)).delete()
    # Namen sind verschlüsselt (#1695): die Zusatz-Personen nach dem Laden bestimmen
    zusatz_personen = [
        p.pk
        for key in HA_ZUSATZ
        for p in filtern(
            SessionPerson.objects.filter(tenant=mandant_a), given_name=PERSONEN[key][0], family_name=PERSONEN[key][1]
        )
    ]
    SessionOrganizationMembership.objects.filter(
        person_id__in=zusatz_personen,
        organization__in=hauptausschuss,
        start_date=DEMO_START_DATE,
    ).delete()
    filtern(
        SessionLegislativeTerm.objects.filter(tenant=mandant_a), name__in=[p.wahlperiode for p in PROFILE.values()]
    ).delete()
    # Zurück auf den Stand der Basisdemo: Standard-Nummernkreis, keine Veröffentlichung
    numbering_service.apply_preset(mandant_a, "standard")
    mandant_a.insight_publish = False
    mandant_a.implementation_publish = False
    cast(Any, mandant_a).save(update_fields=["insight_publish", "implementation_publish", "updated_at"])
    return int(token), int(anzahl_sitzungen), int(anzahl_vorlagen)


def gruppe_entfernen() -> int:
    """Mandantengruppe mit Leitstelle samt Zuordnungen löschen; liefert die Zahl der gelöschten Objekte."""
    anzahl, _ = SessionTenantGroup.objects.filter(slug=GRUPPE_SLUG).delete()
    return int(anzahl)


def mandant_b_entfernen() -> int:
    """Mandant B samt allem, was an ihm hängt, löschen; liefert die Zahl der gelöschten Objekte."""
    anzahl, _ = SessionTenant.objects.filter(slug=MANDANT_B_SLUG).delete()
    return int(anzahl)
