# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schreibzugriffe der Mandantenverwaltung für die Fachmodule (Kennzahl K1, Issue #1590).

Mitgliedschaften, Einladungen, Rollen, Themen, Verwaltungskontakte, Ratsfraktionen und Spalten der Organisation
gehören der Mandantenverwaltung (``apps.tenants``). Nur sie schreibt diese Tabellen (Regel 2 des Schichtenmodells,
``docs/DATENDREHSCHEIBE.md``, K1). Work ruft diese Funktionen aus seinen Befehlen und Diensten auf, statt selbst über
das ORM zu schreiben; Rechte, Prüfprotokoll und Mails bleiben beim Befehl von Work.

Ein eigener Befehl der Mandantenverwaltung je Schreibzugriff ginge nicht: Befehle laufen in einer eigenen, nicht
schachtelbaren Transaktion, und eine fachliche Handlung von Work (etwa „Einladung annehmen“) muss mit ihren
Schreibzugriffen gemeinsam gelingen. Die Funktionen laufen deshalb in der Transaktion des Aufrufers.

Die Funktionen prüfen keine Rechte und keine Fachregeln; sie schreiben genau das Genannte und nichts darüber hinaus.

Auch die Befehle, die Demo- und Lasttestdaten anlegen (``setup_demo_environment``, ``setup_demo_work_bestand``,
``generate_load_data``), schreiben Organisationen, Parteigruppen, Rollen und Mitgliedschaften nur hierüber (Abschnitt
„Demo- und Lasttestdaten“, Issue #1588).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, cast

from django.db.models import Q
from django.utils import timezone

from apps.common.feldverschluesselung import mit_adresse

from .models import (
    AdministrationContact,
    CouncilParty,
    Membership,
    Organization,
    PartyGroup,
    Role,
    Topic,
    UserInvitation,
)

# ---------------------------------------------------------------------------
# Mitgliedschaften
# ---------------------------------------------------------------------------


def mitgliedschaft_anlegen(organization: Organization, user: Any, **felder: Any) -> Membership:
    """Neue Mitgliedschaft der Person in der Organisation (``felder`` wie am Modell, etwa ``is_guest``)."""
    return Membership.objects.create(organization=organization, user=user, **felder)


def mitgliedschaft_holen_oder_anlegen(
    organization: Organization, user: Any, *, defaults: dict[str, Any]
) -> tuple[Membership, bool]:
    """Bestehende Mitgliedschaft unverändert, sonst eine neue mit ``defaults``; dazu, ob sie neu ist."""
    return Membership.objects.get_or_create(organization=organization, user=user, defaults=defaults)


def mitgliedschaft_loeschen(member: Membership) -> None:
    """Mitgliedschaft löschen (Rollen, Gremien und Fachgebiete hängen an ihr und entfallen mit)."""
    member.delete()


def loeschdaten_aktiver_leeren() -> int:
    """
    Liegengebliebene Löschdaten aktiver Mitgliedschaften still leeren (sie sind nicht im Auslauf, Issue #1237);
    liefert die Zahl der geänderten Zeilen.
    """
    return (
        Membership.objects.filter(is_active=True)
        .filter(Q(deletion_scheduled_at__isnull=False) | Q(deletion_reminder_days__isnull=False))
        .update(deletion_scheduled_at=None, deletion_reminder_days=None)
    )


def mitgliedschaft_speichern(member: Membership, *, felder: list[str]) -> None:
    """Genau die genannten Spalten der Mitgliedschaft aus der Instanz schreiben (``save(update_fields=…)``)."""
    member.save(update_fields=felder)


def einzelrechte_ergaenzen(member: Membership, permissions: Any) -> None:
    """Einzelrechte der Mitgliedschaft um ``permissions`` ergänzen; bestehende bleiben."""
    member.individual_permissions.add(*permissions)


def gefolgte_gremien_zuordnen(member: Membership, committees: Any) -> None:
    """„Meine Gremien“ der Mitgliedschaft (Auswahl der Person) durch ``committees`` ersetzen."""
    member.followed_organizations.set(committees)


def fachgebiete_zuordnen(member: Membership, topics: Any) -> None:
    """Fachgebiete der Mitgliedschaft durch ``topics`` ersetzen."""
    member.expertise_topics.set(topics)


def erinnerung_vormerken(member: Membership, days: int) -> bool:
    """
    Erinnerungsstufe vor dem Versand bedingt vermerken (Auslauf, Issue #1237): nur, solange die Mitgliedschaft
    deaktiviert ist, ihr Löschdatum gleich blieb und die Stufe noch nicht verschickt ist. Von zwei Läufen gelingt es
    nur einem.
    """
    vorgemerkt = (
        Membership.objects.filter(pk=member.pk, is_active=False, deletion_scheduled_at=member.deletion_scheduled_at)
        .filter(Q(deletion_reminder_days__isnull=True) | Q(deletion_reminder_days__gt=days))
        .update(deletion_reminder_days=days)
    )
    return bool(vorgemerkt)


# ---------------------------------------------------------------------------
# Einladungen
# ---------------------------------------------------------------------------


def offene_einladungen_verwerfen(organization: Organization, user: Any) -> int:
    """Offene Einladungen an die Person und von ihr in der Organisation löschen; liefert ihre Zahl."""
    offene = UserInvitation.objects.filter(organization=organization, accepted_at__isnull=True)
    # Adressen verschlüsselt (#1695): Vergleich nach dem Laden
    an_die_person = list(mit_adresse(offene, user.email).values_list("pk", flat=True))
    geloescht, _ = offene.filter(Q(pk__in=an_die_person) | Q(invited_by=user)).delete()
    return int(geloescht)


# ---------------------------------------------------------------------------
# Organisation
# ---------------------------------------------------------------------------


def eigentuemer_setzen_wenn_leer(organization: Organization, user: Any) -> bool:
    """
    Eigentümer setzen, nur solange die Spalte in der Datenbank leer ist; nur diese Spalte und ``updated_at``.

    Die übergebene Organisation kann überholt sein (geladen mit einer Einladung); ihr übriger Stand wird nicht
    zurückgeschrieben. Liefert, ob gesetzt wurde, und setzt dann auch die Instanz.
    """
    gesetzt = Organization.objects.filter(pk=organization.pk, owner__isnull=True).update(
        owner=user, updated_at=timezone.now()
    )
    if gesetzt:
        organization.owner = user
    return bool(gesetzt)


def organisation_speichern(organization: Organization, *, felder: list[str]) -> None:
    """
    Genau die genannten Spalten der Organisation aus der Instanz schreiben (``save(update_fields=…)``, mit Signalen).
    Die Instanz stammt meist vom Beginn der Anfrage; ein vollständiges Speichern schriebe auch Spalten zurück, die
    inzwischen ein anderer Weg geändert hat.
    """
    cast(Any, organization).save(update_fields=felder)


def organisation_spalten_schreiben(organization_id: Any, **spalten: Any) -> int:
    """
    Genau die genannten Spalten der Organisation schreiben, ohne ``save()`` (keine Signale, kein neues
    ``updated_at``, keine veralteten Werte anderer Felder). Liefert die Zahl der geänderten Zeilen.
    """
    return Organization.objects.filter(pk=organization_id).update(**spalten)


# ---------------------------------------------------------------------------
# Rollen und Themen
# ---------------------------------------------------------------------------


def rolle_anlegen(organization: Organization, **felder: Any) -> Role:
    """Neue Rolle der Organisation (``felder`` wie am Modell); Rechte vergibt der Aufrufer."""
    return Role.objects.create(organization=organization, **felder)


def thema_anlegen(organization: Organization, *, name: str, color: str) -> Topic:
    """Neues Thema am Ende des Themenkatalogs der Organisation."""
    sort_order = Topic.objects.filter(organization=organization).count()
    return Topic.objects.create(organization=organization, name=name, color=color, sort_order=sort_order)


def thema_speichern(topic: Topic, *, name: str, color: str, sort_order: int) -> None:
    """Name, Farbe und Sortierung eines Themas schreiben."""
    topic.name = name
    topic.color = color
    topic.sort_order = sort_order
    topic.save()


def thema_loeschen(topic: Topic) -> None:
    """Thema löschen; Dokumente und Fachgebiete verlieren nur die Zuordnung."""
    topic.delete()


# ---------------------------------------------------------------------------
# Rat und Verwaltung
# ---------------------------------------------------------------------------


def verwaltungskontakt_anlegen(organization: Organization, *, label: str, email: str) -> AdministrationContact:
    """Neuer Kontakt in der Verwaltung."""
    return AdministrationContact.objects.create(organization=organization, label=label, email=email)


def verwaltungskontakt_loeschen(organization: Organization, contact_id: Any) -> bool:
    """Kontakt in der Verwaltung löschen; ``False``, wenn die Organisation keinen mit dieser Kennung hat."""
    geloescht, _ = AdministrationContact.objects.filter(id=contact_id, organization=organization).delete()
    return bool(geloescht)


def ratsfraktion_anlegen(organization: Organization, **felder: Any) -> CouncilParty:
    """Neue Ratsfraktion (``felder`` wie am Modell)."""
    return CouncilParty.objects.create(organization=organization, **felder)


def vertragsangaben_aendern(org: Organization, data: dict[str, Any]) -> list[str]:
    """
    Vertragsangaben einer Organisation aus dem Kundenportal ändern (Bereitstellung, ``PATCH
    /api/provisioning/organizations/<slug>/``): Plan, aktiv, Grenzen für Mitglieder und Gäste, Rechnungsreferenz und
    Parteien. Ungültige Werte bleiben unbeachtet; das Ergebnis nennt die geänderten Felder (leer: nichts Gültiges).
    """
    fields: list[str] = []
    if "plan" in data and isinstance(data["plan"], str) and data["plan"].strip():
        org.plan = data["plan"].strip()
        fields.append("plan")
    if "is_active" in data and isinstance(data["is_active"], bool):
        org.is_active = data["is_active"]
        fields.append("is_active")
    if "member_limit" in data and (data["member_limit"] is None or isinstance(data["member_limit"], int)):
        org.member_limit = data["member_limit"]
        fields.append("member_limit")
    # guest_limit: Integer >= 0 (Portal-Addon setzt den Wert; Standard 25)
    if "guest_limit" in data and isinstance(data["guest_limit"], int) and data["guest_limit"] >= 0:
        org.guest_limit = data["guest_limit"]
        fields.append("guest_limit")
    if "billing_reference" in data and isinstance(data["billing_reference"], str):
        org.billing_reference = data["billing_reference"].strip()
        fields.append("billing_reference")

    # Parteien: Liste von Namen — get_or_create je Name
    parties_updated = False
    if "parties" in data and isinstance(data["parties"], list) and all(isinstance(p, str) for p in data["parties"]):
        names = [p.strip() for p in data["parties"] if p.strip()]
        parties: list[PartyGroup] = []
        for name in names:
            party = PartyGroup.objects.filter(name__iexact=name).first()
            if party is None:
                party = PartyGroup.objects.create(name=name)
            if party not in parties:
                parties.append(party)
        # Primäre Parteigruppe (FK) bleibt immer verknüpft
        if org.party_group and org.party_group not in parties:
            parties.append(org.party_group)
        org.parties.set(parties)
        parties_updated = True

    if fields:
        org.save(update_fields=fields + ["updated_at"])
    return fields + (["parties"] if parties_updated else [])


# ---------------------------------------------------------------------------
# Demo- und Lasttestdaten
# ---------------------------------------------------------------------------


def parteigruppe_aktualisieren_oder_anlegen(slug: str, *, defaults: dict[str, Any]) -> PartyGroup:
    """Parteigruppe mit diesem Slug auf ``defaults`` bringen oder neu anlegen."""
    gruppe, _ = PartyGroup.objects.update_or_create(slug=slug, defaults=defaults)
    return gruppe


def parteigruppen_loeschen(slug: str) -> int:
    """Parteigruppe mit diesem Slug löschen; liefert die Zahl der gelöschten Objekte."""
    anzahl, _ = PartyGroup.objects.filter(slug=slug).delete()
    return int(anzahl)


def organisation_anlegen(**felder: Any) -> Organization:
    """Neue Organisation (``felder`` wie am Modell); Rollen und Mitglieder legt der Aufrufer an."""
    return Organization.objects.create(**felder)


def organisation_aktualisieren_oder_anlegen(slug: str, *, defaults: dict[str, Any]) -> Organization:
    """Organisation mit diesem Slug auf ``defaults`` bringen oder neu anlegen."""
    organization, _ = Organization.objects.update_or_create(slug=slug, defaults=defaults)
    return organization


def organisationen_loeschen(slug: str) -> int:
    """Organisation mit diesem Slug samt allem, was an ihr hängt, löschen; liefert die Zahl der gelöschten Objekte."""
    anzahl, _ = Organization.objects.filter(slug=slug).delete()
    return int(anzahl)


def organisationen_mit_praefix_loeschen(praefix: str) -> int:
    """Organisationen, deren Slug mit ``praefix`` beginnt, samt allem, was an ihnen hängt, löschen."""
    anzahl, _ = Organization.objects.filter(slug__startswith=praefix).delete()
    return int(anzahl)


def eigentuemer_speichern(organization: Organization, user: Any) -> None:
    """Eigentümer setzen und speichern (nur die Spalte ``owner``)."""
    organization.owner = user
    organization.save(update_fields=["owner"])


def ris_gremien_der_organisation_setzen(organization: Organization, gremien: Iterable[Any]) -> None:
    """Gremien des RIS, die die Organisation vertritt (``oparl_organizations``), auf genau diese setzen."""
    organization.oparl_organizations.set(list(gremien))


def standardrollen_anlegen(organization: Organization) -> list[Role]:
    """Standardrollen der Organisation anlegen bzw. auf den Stand der Vorgabe bringen."""
    return cast(list[Role], cast(Any, Role).create_default_roles(organization))


def mitgliedschaft_aktualisieren_oder_anlegen(
    organization: Organization, user: Any, *, defaults: dict[str, Any]
) -> tuple[Membership, bool]:
    """Mitgliedschaft der Person auf ``defaults`` bringen oder neu anlegen; dazu, ob sie neu ist."""
    return Membership.objects.update_or_create(organization=organization, user=user, defaults=defaults)


def rollen_setzen(member: Membership, roles: Iterable[Role]) -> None:
    """Rollen der Mitgliedschaft auf genau diese setzen."""
    member.roles.set(list(roles))


def rollen_entziehen(member: Membership) -> None:
    """Alle Rollen der Mitgliedschaft entfernen."""
    member.roles.clear()


def ris_person_setzen(member: Membership, person: Any) -> None:
    """Person im RIS der Mitgliedschaft setzen (nur diese Spalte)."""
    member.oparl_person = person
    member.save(update_fields=["oparl_person"])


def ris_gremien_der_mitgliedschaft_setzen(member: Membership, gremien: Iterable[Any]) -> None:
    """Gremien im RIS der Mitgliedschaft (``oparl_committees``) auf genau diese setzen."""
    member.oparl_committees.set(list(gremien))


def ratsfraktion_speichern(party: CouncilParty, **felder: Any) -> None:
    """Felder einer Ratsfraktion schreiben (``felder`` wie am Modell)."""
    for feld, wert in felder.items():
        setattr(party, feld, wert)
    party.save()


def ratsfraktion_loeschen(party: CouncilParty) -> None:
    """Ratsfraktion löschen."""
    party.delete()
