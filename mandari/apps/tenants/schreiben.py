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
"""

from __future__ import annotations

from typing import Any

from django.db.models import Q
from django.utils import timezone

from .models import AdministrationContact, CouncilParty, Membership, Organization, Role, Topic, UserInvitation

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
    geloescht, _ = (
        UserInvitation.objects.filter(organization=organization, accepted_at__isnull=True)
        .filter(Q(email__iexact=user.email) | Q(invited_by=user))
        .delete()
    )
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
