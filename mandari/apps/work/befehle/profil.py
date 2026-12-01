# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Profil der Person in der Organisation als Befehle (Issue #1590): alles, was die Seiten unter „Profil“ ändern.

Jeder Befehl ändert nur Angaben der handelnden Person; er braucht dasselbe Recht wie die Seite („Start ansehen“).
Profil, Profilbild und Kalender-Feed erreichen wie die Profilseite auch Gastzugänge.

- ``work.profile.update``: Vor- und Nachname, Telefon und Profilbild (Anlage des Befehls, über die Schnittstelle als
  Teil ``attachment`` einer Anfrage mit ``multipart/form-data``).
- ``work.profile.remove_avatar``: Profilbild entfernen; die Quittung nennt unter ``removed``, ob es eines gab.
- ``work.calendar_feed.regenerate``: neue Adresse des persönlichen Kalender-Feeds (Issue #70). Das Token erzeugt der
  Aufrufer (mindestens 43 Zeichen); gespeichert ist nur sein Hash, die Quittung nennt es nie. Wie andere Zugangsdaten
  des eigenen Kontos nur durch die Person selbst, nicht durch eine Anwendung in ihrem Namen (403).
- ``work.profile.update_visibility``: Kurzvorstellung, Sichtbarkeit von E-Mail und Telefon, bevorzugter Kontaktweg.
- ``work.profile.follow_committees``: „Meine Gremien“ (nur Gremien der verknüpften Kommunen).
- ``work.profile.update_expertise``: eigene Fachgebiete aus dem Themenkatalog.
- ``work.notification_preference.update``: Kanäle, Zusammenfassung, Ruhezeiten und Arten der Benachrichtigungen.
- ``work.absence.create``, ``work.absence.cancel``: Abwesenheit mit Stellvertretung eintragen und stornieren.

Die Regeln stehen unverändert in den Diensten (``apps/work/organization/services.py``); ihre Hindernisse kommen mit
demselben Satz zurück. Kein Eintrag im Änderungsprotokoll der Organisation, außer bei Abwesenheiten: Sie betreffen
Sitzungen und Stellvertretung in der Organisation.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final

from hub.commands import CommandError, HandlerResult
from hub.commands.channel import current_channel

from ..organization import selectors, services
from ..organization.models import MemberAbsence
from . import Kontext, befehl, formulare
from ._dienste import dienstfehler, nicht_gefunden, text, verweigert

PROFIL: Final = "work.profile.update"
BILD_ENTFERNEN: Final = "work.profile.remove_avatar"
KALENDER: Final = "work.calendar_feed.regenerate"
SICHTBARKEIT: Final = "work.profile.update_visibility"
GREMIEN: Final = "work.profile.follow_committees"
FACHGEBIETE: Final = "work.profile.update_expertise"
BENACHRICHTIGUNGEN: Final = "work.notification_preference.update"
ABWESENHEIT: Final = "work.absence.create"
ABWESENHEIT_STORNIEREN: Final = "work.absence.cancel"

#: Recht der Profilseiten
RECHT: Final = "dashboard.view"

ABWESENHEIT_UNBEKANNT: Final = "Die Abwesenheit ist nicht bekannt."
NUR_PERSON: Final = "Den Kalender-Feed erneuert nur die Person selbst, nicht eine Anwendung in ihrem Namen."
TOKEN_ZU_KURZ: Final = "Das Token braucht mindestens 43 Zeichen aus einem sicheren Zufallsgenerator."
#: wie in Session (``session.api_token.create``): 409, ohne zu verraten, wem das Token gehört
TOKEN_VERGEBEN: Final = "Dieses Token ist schon vergeben. Bitte ein neues erzeugen."
ART_UNBEKANNT: Final = "Diese Art von Benachrichtigungen lässt sich nicht einstellen."
#: Mindestlänge eines Tokens, das der Aufrufer erzeugt (``apps.common.tokens.new_token`` liefert 43 Zeichen)
TOKEN_MINDESTLAENGE: Final = 43


@befehl(PROFIL, recht=RECHT, gaeste=True)
def profil(kontext: Kontext) -> HandlerResult:
    """Name, Telefon und Profilbild der Person; nicht genannte Felder bleiben, wie sie sind."""
    person = kontext.person
    inhalt = kontext.inhalt
    bild = formulare.dateien(kontext, "avatar")
    with dienstfehler(feld="avatar"):
        services.update_profile(
            person,
            first_name=text(inhalt, "first_name", person.first_name),
            last_name=text(inhalt, "last_name", person.last_name),
            phone=text(inhalt, "phone", person.phone),
            avatar=bild[0] if bild else None,
        )
    return kontext.quittung(kontext.membership)


@befehl(BILD_ENTFERNEN, recht=RECHT, gaeste=True)
def bild_entfernen(kontext: Kontext) -> HandlerResult:
    """Profilbild entfernen; ohne Profilbild ändert sich nichts."""
    entfernt = services.remove_avatar(kontext.person)
    return kontext.quittung(kontext.membership, removed=entfernt)


@befehl(KALENDER, recht=RECHT, gaeste=True, nur_person=NUR_PERSON)
def kalender(kontext: Kontext) -> HandlerResult:
    """Neues Token des persönlichen Kalender-Feeds; die bisherige Adresse gilt sofort nicht mehr."""
    if current_channel().client_id:
        raise verweigert(NUR_PERSON)
    token = str(kontext.inhalt["token"])
    if len(token) < TOKEN_MINDESTLAENGE:
        raise CommandError.rule(TOKEN_ZU_KURZ, "token")
    from django.db import IntegrityError, transaction

    from apps.common.tokens import hash_token
    from apps.work.faction.models import CalendarFeedToken

    # Das Token erzeugt der Aufrufer; trägt es schon ein anderer Feed, gibt es 409 statt eines Serverfehlers an der
    # Eindeutigkeit (auf Staging gefunden, 30.11.2026). Das eigene bisherige Token darf erneut kommen.
    if CalendarFeedToken.objects.filter(token=hash_token(token)).exclude(user=kontext.person).exists():
        raise CommandError.of(409, "token-vergeben", TOKEN_VERGEBEN)
    hatte_feed = CalendarFeedToken.objects.filter(user=kontext.person).exists()
    try:
        with transaction.atomic():
            services.regenerate_calendar_feed(kontext.person, token=token)
    except IntegrityError:
        # zwei gleichzeitige Anfragen mit demselben Token
        raise CommandError.of(409, "token-vergeben", TOKEN_VERGEBEN) from None
    return kontext.quittung(kontext.membership, renewed=hatte_feed)


@befehl(SICHTBARKEIT, recht=RECHT)
def sichtbarkeit(kontext: Kontext) -> HandlerResult:
    """Kurzvorstellung und Kontaktangaben; nicht genannte Felder bleiben, wie sie sind."""
    inhalt = kontext.inhalt
    bisher = selectors.profile_settings(kontext.person)
    services.save_profile_visibility(
        kontext.person,
        bio=text(inhalt, "bio", bisher["bio"]),
        show_email=bool(inhalt.get("show_email", bisher["show_email"])),
        show_phone=bool(inhalt.get("show_phone", bisher["show_phone"])),
        preferred_contact=str(inhalt.get("preferred_contact", bisher["preferred_contact"])),
        contact_signal=text(inhalt, "contact_signal", bisher["contact_signal"]),
    )
    return kontext.quittung(kontext.membership)


def _kennungen(kontext: Kontext, feld: str) -> list[str]:
    return [str(kennung) for kennung in kontext.inhalt.get(feld, [])]


@befehl(GREMIEN, recht=RECHT)
def gremien(kontext: Kontext) -> HandlerResult:
    """„Meine Gremien“ ersetzen; Gremien anderer Kommunen fallen weg."""
    services.save_followed_committees(kontext.organization, kontext.membership, _kennungen(kontext, "committees"))
    anzahl: Any = kontext.membership.followed_organizations.count()
    return kontext.quittung(kontext.membership, count=anzahl)


@befehl(FACHGEBIETE, recht=RECHT)
def fachgebiete(kontext: Kontext) -> HandlerResult:
    """Eigene Fachgebiete ersetzen; Themen anderer Organisationen fallen weg."""
    services.update_member_expertise(kontext.organization, kontext.membership, _kennungen(kontext, "topics"))
    anzahl: Any = kontext.membership.expertise_topics.count()
    return kontext.quittung(kontext.membership, count=anzahl)


@befehl(BENACHRICHTIGUNGEN, recht=RECHT)
def benachrichtigungen(kontext: Kontext) -> HandlerResult:
    """Benachrichtigungen einstellen; nur die genannten Angaben und Arten ändern sich."""
    from apps.work.notifications.models import CONFIGURABLE_TYPES

    angaben = dict(kontext.inhalt)
    unbekannt = sorted(set(angaben.get("types", {})) - set(CONFIGURABLE_TYPES))
    if unbekannt:
        raise CommandError.rules([(f"/types/{art}", ART_UNBEKANNT) for art in unbekannt])
    einstellungen = services.update_notification_preferences(kontext.membership, **angaben)
    return kontext.quittung(einstellungen)


@befehl(ABWESENHEIT, recht=RECHT)
def abwesenheit(kontext: Kontext) -> HandlerResult:
    """Abwesenheit eintragen; auf Wunsch Sitzungen im Zeitraum absagen und die Stellvertretung benachrichtigen."""
    inhalt = kontext.inhalt
    angaben = services.AbsenceInput(
        start_date=str(inhalt["start_date"]) if inhalt.get("start_date") else None,
        end_date=str(inhalt["end_date"]) if inhalt.get("end_date") else None,
        reason=text(inhalt, "reason"),
        deputy_id=str(inhalt["deputy"]) if inhalt.get("deputy") else None,
        auto_decline_meetings=bool(inhalt.get("auto_decline_meetings", False)),
        notify_deputy=bool(inhalt.get("notify_deputy", False)),
    )
    with dienstfehler():
        eintrag = services.create_absence(kontext.organization, kontext.membership, angaben)
    kontext.protokoll(
        "create",
        eintrag,
        beschreibung="Abwesenheit",
        von=_tag(eintrag.start_date),
        bis=_tag(eintrag.end_date),
        vertretung=bool(eintrag.deputy_id),
    )
    return kontext.quittung(eintrag)


@befehl(ABWESENHEIT_STORNIEREN, recht=RECHT)
def abwesenheit_stornieren(kontext: Kontext) -> HandlerResult:
    """Eigene Abwesenheit stornieren; Abwesenheiten anderer sind 404."""
    kennung = kontext.inhalt["absence"]
    with nicht_gefunden(ABWESENHEIT_UNBEKANNT):
        eintrag: MemberAbsence = selectors.get_absence_or_404(kontext.organization, kontext.membership, kennung)
    services.cancel_absence(kontext.organization, kontext.membership, eintrag.pk)
    kontext.protokoll("update", eintrag, beschreibung="Abwesenheit", storniert=True)
    return kontext.quittung(eintrag)


def _tag(wert: Any) -> str:
    return wert.isoformat() if isinstance(wert, date) else str(wert)
