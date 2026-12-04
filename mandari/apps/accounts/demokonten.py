# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Konten der Demo- und Lasttestdaten (Kennzahl K1, Issue #1588).

Konten gehören der Kontenverwaltung (``apps.accounts``). Die Befehle, die Demo- und Lasttestdaten anlegen
(``setup_demo_environment``, ``setup_demo_praesentation``, ``setup_demo_work_bestand``, ``generate_load_data``),
legen ihre Konten über diese Funktionen an und entfernen sie darüber wieder, statt selbst in die Tabelle der Konten
zu schreiben (Regel 2 des Schichtenmodells, ``docs/DATENDREHSCHEIBE.md``, K1).

Die Funktionen prüfen nichts und laufen in der Transaktion des Aufrufers. Welches Passwort ein Demo-Konto bekommt,
entscheidet der Aufrufer; gespeichert wird nur sein Hash.
"""

from __future__ import annotations

from collections.abc import Iterable

from apps.common.feldverschluesselung import pks_wo

from .models import User


def demokonto(email: str, *, first_name: str, last_name: str, passwort: str) -> User:
    """Anmeldbares Konto anlegen oder aktualisieren (aktiv, Adresse bestätigt) und sein Passwort setzen."""
    # Die Adresse ist verschlüsselt (#1696): gefunden wird über den Blind-Index
    user = User.objects.find_by_email(email) or User(email=email)
    user.first_name, user.last_name, user.is_active, user.email_verified = first_name, last_name, True, True
    user.save()
    passwort_setzen(user, passwort)
    return user


def konto_holen_oder_anlegen(email: str, *, first_name: str, last_name: str) -> tuple[User, bool]:
    """Bestehendes Konto unverändert, sonst ein neues (aktiv, Adresse bestätigt); dazu, ob es neu ist."""
    vorhanden = User.objects.find_by_email(email)
    if vorhanden is not None:
        return vorhanden, False
    neu = User.objects.create(
        email=email, first_name=first_name, last_name=last_name, is_active=True, email_verified=True
    )
    return neu, True


def passwort_setzen(user: User, passwort: str) -> None:
    """Neues Passwort setzen (nur die Spalte ``password``)."""
    user.set_password(passwort)
    user.save(update_fields=["password"])


def konto_ohne_anmeldung(email: str, *, first_name: str, last_name: str) -> User:
    """
    Konto, mit dem sich niemand anmeldet (Mitglieder des Musterstadt-Bestands): ohne nutzbares Passwort, aktiv.

    Ein bestehendes Konto mit nutzbarem Passwort verliert es; Name und Status kommen dann aus den Angaben.
    """
    user: User | None = User.objects.find_by_email(email)
    angelegt = user is None
    if user is None:
        user = User.objects.create(email=email, first_name=first_name, last_name=last_name, email_verified=True)
    if angelegt or user.has_usable_password():
        user.set_unusable_password()
        user.first_name, user.last_name, user.is_active = first_name, last_name, True
        user.save(update_fields=["password", "first_name", "last_name", "is_active"])
    return user


def lastkonto_anlegen(email: str, *, passwort_hash: str, first_name: str, last_name: str) -> User:
    """
    Konto für Lasttests mit schon gehashtem Passwort anlegen (aktiv, Adresse bestätigt).

    Alle Lasttest-Konten teilen ein Passwort; der Aufrufer hasht es einmal statt je Konto.
    """
    user = User(
        email=email,
        password=passwort_hash,
        first_name=first_name,
        last_name=last_name,
        is_active=True,
        email_verified=True,
    )
    user.save()
    return user


def konten_loeschen(emails: Iterable[str]) -> int:
    """Konten mit diesen Adressen löschen; liefert die Zahl der gelöschten Objekte (mit abhängigen)."""
    anzahl, _ = User.objects.mit_email(*emails).delete()
    return int(anzahl)


def konten_der_domaene_loeschen(praefix: str, domaene: str) -> int:
    """Konten löschen, deren Adresse mit ``praefix`` beginnt und auf ``@domaene`` endet; liefert ihre Zahl."""
    # Die Adresse ist verschlüsselt (#1696): verglichen wird nach dem Laden
    passt = pks_wo(
        User.objects.all(), "email", lambda w: (w or "").startswith(praefix) and (w or "").endswith(f"@{domaene}")
    )
    anzahl, _ = User.objects.filter(pk__in=passt).delete()
    return int(anzahl)
