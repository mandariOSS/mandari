# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Benutzer und Einladungen als Befehle (Issues #27, #239, #1589; Befehlsschicht #1588), Recht „Benutzer verwalten“.

- **Einladungen:** ``session.invitation.create`` (per E-Mail mit vorbelegten Rollen), ``.resend`` (neuer Link, neue
  Frist, die sendende Person lädt danach ein) und ``.withdraw``.
- **Annahme:** ``session.invitation.accept`` durch die eingeladene Person. Sie ist noch nicht im Mandanten und braucht
  dafür kein Recht; Nachweis ist das Token aus dem Link, die Anmeldung muss die Adresse der Einladung haben. Über
  Anwendungen nur, wenn die Rollen des Zugangs danach den API-Zugang umfassen (wie jeder Befehl über Anwendungen).
- **Zugänge:** ``session.user.assign_roles``, ``.deactivate`` (zieht offene Einladungen an und von der Person zurück)
  und ``.reactivate``.

Dieselben Schutzregeln wie bisher auf der Seite, jetzt beim Eigentümer und damit auch für Anwendungen:

- **Keine Rechteausweitung:** Jede vergebene, entzogene oder mit einem Zugang zurückgegebene Rolle liegt im eigenen
  Umfang (``permissions.role_within_scope``); Administrator-Rolle und Kontrollrechte nur durch Administratoren.
  Maßgeblich ist die Person des Befehls, nie die Anwendung.
- **Letzter Administrator:** bleibt Administrator und aktiv (409).

Einladungen und Zugänge nennen Personen (``personenbezogen``): Die Quittung trägt nur Kennungen und Codes, die Adresse
steht nur im Inhalt des Befehls und im Prüfprotokoll.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from django.db.models import Q
from django.utils import timezone

from apps.common.feldverschluesselung import filtern, mit_adresse
from hub.commands import Command, CommandError, HandlerResult, command_handler
from hub.commands.channel import SCHNITTSTELLE, current_channel

from ..models import SessionInvitation, SessionRole, SessionUser
from ..permissions import grantable_permissions, role_within_scope
from ..rechte.rollen import administration_q, ist_administration
from ..services import user_invitations
from . import API_ZUGANG, BEREICH, FREIGABE, KEIN_API_ZUGANG, MANDANT_UNBEKANNT, Kontext, _user_id, befehl

EINLADEN: Final = "session.invitation.create"
ERNEUT_SENDEN: Final = "session.invitation.resend"
ZURUECKZIEHEN: Final = "session.invitation.withdraw"
ANNEHMEN: Final = "session.invitation.accept"
ROLLEN_ZUWEISEN: Final = "session.user.assign_roles"
DEAKTIVIEREN: Final = "session.user.deactivate"
REAKTIVIEREN: Final = "session.user.reactivate"
RECHT: Final = "manage_users"
ROLLEN_VERGEBEN: Final = "konto.rollen_verwalten"

#: Meldung, wenn eine Rolle außerhalb des eigenen Umfangs zugewiesen oder entzogen werden soll
AUSSERHALB: Final = (
    "Rollen mit Rechten, die Sie selbst nicht haben – darunter die Administrator-Rolle und die "
    "Kontrollrechte –, weist nur ein Administrator zu oder entzieht sie."
)
#: Meldung, wenn die Person Konten verwaltet, aber keine Rollen vergibt
ROLLEN_FEHLEN: Final = "Rollen vergibt nur, wer Rollen verwalten darf. Bitte ohne Rollen einladen."
#: Meldung bei unbekannter oder fremder Rolle
ROLLE_UNBEKANNT: Final = (
    "Mindestens eine der gewählten Rollen gibt es in diesem Mandanten nicht. Bitte erneut auswählen."
)
ADRESSE_UNGUELTIG: Final = "Bitte eine gültige E-Mail-Adresse angeben."
PERSON_UNBEKANNT: Final = "Der Benutzer ist nicht bekannt."
EINLADUNG_UNBEKANNT: Final = "Die Einladung ist nicht bekannt oder schon angenommen."
EINLADUNG_UNGUELTIG: Final = "Die Einladung ist ungültig, abgelaufen oder schon angenommen."
ANDERE_ADRESSE: Final = "Diese Einladung ist für eine andere E-Mail-Adresse bestimmt."
ANMELDUNG_NOETIG: Final = "Für die Annahme einer Einladung ist eine Anmeldung mit aktivem Konto nötig."
LETZTER_ADMIN: Final = "Der letzte Administrator kann nicht entfernt werden."
LETZTER_AKTIVER_ADMIN: Final = "Der letzte aktive Administrator kann nicht deaktiviert werden."
NICHT_SELBST: Final = "Sie können sich nicht selbst deaktivieren."
KONTO_AUSSERHALB: Final = (
    "Konten mit Rollen, deren Rechte Sie selbst nicht haben, aktiviert oder deaktiviert nur ein Administrator."
)
GRUND_DEAKTIVIERT: Final = "Zugang deaktiviert"


# =============================================================================
# Einladungen
# =============================================================================


@befehl(EINLADEN, recht=RECHT, bestaetigung=lambda inhalt, mandant: bool(inhalt.get("roles")))
def einladen(kontext: Kontext) -> HandlerResult:
    """
    Person per E-Mail einladen; sie tritt erst mit der Annahme bei.

    Auch Personen mit Konto werden nur eingeladen, nie ungefragt aufgenommen, und die Meldung verrät nicht, ob es zur
    Adresse schon ein Konto gibt.
    """
    email = str(kontext.inhalt["email"]).strip().lower()
    if not email or "@" not in email:
        raise CommandError.rule(ADRESSE_UNGUELTIG, "email")
    rollen = _rollen(kontext, kontext.inhalt.get("roles", ()))
    if rollen:
        kontext.verlange(ROLLEN_VERGEBEN, ROLLEN_FEHLEN)
    if not _im_umfang(kontext.session_user, rollen):
        raise CommandError.of(403, "keine-berechtigung", AUSSERHALB)
    from apps.accounts.models import User

    # Bereits aktives Mitglied dieses Mandanten (steht ohnehin in der Benutzerliste)?
    if SessionUser.objects.filter(
        tenant=kontext.tenant, is_active=True, user__email_index=User.objects.email_index(email)
    ).exists():
        raise CommandError.of(409, "bereits-mitglied", f"{email} ist bereits Mitglied dieses Mandanten.")
    offen = filtern(
        SessionInvitation.objects.filter(
            tenant=kontext.tenant, accepted_at__isnull=True, expires_at__gt=timezone.now()
        ),
        email=email,
    )
    if offen.exists():
        raise CommandError.of(409, "einladung-offen", f"Für {email} ist bereits eine Einladung offen.")
    einladung = SessionInvitation.create_for_tenant(
        tenant=kontext.tenant, email=email, invited_by=kontext.session_user, roles=rollen
    )
    _protokoll_einladung(kontext, "create", einladung, angelegt=True)
    # Gemeinsames Mail-Layout, Standardversand, Absendername nennt den Mandanten (#239)
    versendet = user_invitations.send_user_invitation(einladung)
    return kontext.quittung(einladung, versendet=versendet)


@befehl(ERNEUT_SENDEN, recht=RECHT)
def erneut_senden(kontext: Kontext) -> HandlerResult:
    """
    Offene, noch gültige Einladung mit neuem Link erneut senden; die Gültigkeit läuft ab jetzt neu (#239).

    Wer erneut sendet, lädt danach ein (im eigenen Rechteumfang geprüft): Die Einladung hängt am Zugang dieser Person,
    nicht mehr an dem der ursprünglich einladenden. Neuer Link, neue Frist und die einladende Person sind auch nach
    einem gescheiterten Versand gespeichert; die Quittung nennt, ob die Mail versendet ist.
    """
    einladung = _offene_einladung(kontext)
    if not einladung.is_valid:
        raise CommandError.rule(f"Die Einladung an {einladung.email} ist abgelaufen. Bitte neu einladen.", "invitation")
    rollen = list(einladung.roles.all())
    if rollen:
        kontext.verlange(
            ROLLEN_VERGEBEN, "Diese Einladung vergibt Rollen; erneut sendet sie nur, wer Rollen verwalten darf."
        )
    if not _im_umfang(kontext.session_user, rollen):
        raise CommandError.of(403, "keine-berechtigung", AUSSERHALB)
    bisher = {}
    if einladung.invited_by is not None and einladung.invited_by_id != kontext.session_user.pk:
        bisher["eingeladen_von_bisher"] = einladung.invited_by.user.email
    versendet = user_invitations.resend_user_invitation(einladung, invited_by=kontext.session_user)
    _protokoll_einladung(kontext, "update", einladung, erneut_gesendet=versendet, **bisher)
    return kontext.quittung(einladung, versendet=versendet)


@befehl(ZURUECKZIEHEN, recht=RECHT)
def zurueckziehen(kontext: Kontext) -> HandlerResult:
    """Offene Einladung zurückziehen; ihr Link gilt danach nicht mehr."""
    einladung = _offene_einladung(kontext)
    quittung = kontext.quittung(einladung)
    _protokoll_einladung(kontext, "delete", einladung, zurueckgezogen=True)
    einladung.delete()
    return quittung


def _bereichszuweisungen_aufheben(zugang: SessionUser) -> None:
    """Aktive Zuweisungen mit Geltungsbereich oder Frist eines Zugangs aufheben (bleiben als Nachweis, gemeldet)."""
    from ..models import SessionRoleAssignment
    from ..rechte import zuweisungen

    for zuweisung in SessionRoleAssignment.objects.filter(user=zugang, revoked_at__isnull=True).exclude(
        zuweisungen.spiegel_q()
    ):
        zuweisungen.aufheben(zuweisung)


def _rollen_der_einladung(einladung: SessionInvitation) -> list[SessionRole]:
    """
    Rollen, die eine Einladung beim Annehmen verleiht: nur die im heutigen Umfang der einladenden Person (wie Work,
    ``_invitation_roles``). Wer seit dem Einladen Rechte verloren hat, verleiht sie über eine offene Einladung nicht
    mehr. Einladungen ohne einladende Person (Mandanteneinrichtung) bleiben unverändert.
    """
    # Eine seither deaktivierte Rolle verleiht nichts mehr (#775)
    rollen = [rolle for rolle in einladung.roles.all() if rolle.is_active]
    einladende = einladung.invited_by if einladung.invited_by_id else None
    if einladende is None:
        return rollen
    vergebbar = grantable_permissions(einladende)
    admin = ist_administration(einladende, frisch=True)
    return [rolle for rolle in rollen if role_within_scope(rolle, vergebbar, admin=admin)]


@command_handler(ANNEHMEN, 1, exposure=FREIGABE)
def annehmen(command: Command) -> HandlerResult:
    """
    Einladung annehmen: Zugang mit den Rollen der Einladung, unter Sperre geprüft und vergeben.

    Ein aktiver Zugang behält seine Rollen, die Einladung ergänzt sie (#775). Ein neuer oder deaktivierter Zugang erhält
    genau die Rollen der Einladung.

    Kein ``@befehl``: Die Person ist noch nicht im Mandanten. Geprüft werden Mandant, aktives Konto der Person, die
    Einladung zum Token (gültig, offen, Zugang der einladenden Person besteht) und die Adresse. Zwischen Prüfung und
    Vergabe kann die einladende Person nicht deaktiviert und die Einladung nicht zurückgezogen werden. Verliehen
    werden nur Rollen im heutigen Umfang der einladenden Person (``_rollen_der_einladung``).
    """
    from apps.accounts.models import User

    from .. import audit
    from ..models import SessionTenant
    from ..permissions import SessionPermissionChecker
    from ..services.delegation_service import annotate_active

    art, _, kennung = command.tenant_ref.partition(":")
    tenant = SessionTenant.objects.filter(pk=kennung, is_active=True).first() if art == BEREICH else None
    if tenant is None:
        raise CommandError.of(404, "mandant-unbekannt", MANDANT_UNBEKANNT)
    user_id = _user_id(command.actor_ref)
    user = User.objects.filter(pk=user_id, is_active=True).first() if user_id is not None else None
    if user is None:
        raise CommandError.of(403, "keine-berechtigung", ANMELDUNG_NOETIG)
    einladung = user_invitations.open_invitation(command.body["token"], lock=True)
    if einladung is None or einladung.tenant_id != tenant.pk:
        raise CommandError.of(404, "nicht-gefunden", EINLADUNG_UNGUELTIG)
    if user.email.lower() != einladung.email:
        raise CommandError.of(403, "andere-adresse", ANDERE_ADRESSE)

    if not user.email_verified:
        # Der Einladungslink kam per E-Mail – die Adresse ist damit bestätigt
        user.email_verified = True
        user.save(update_fields=["email_verified"])
    zugang, neu = SessionUser.objects.get_or_create(user=user, tenant=tenant)
    # Unter Sperre: Rollen und Status, die das Prüfprotokoll nennt, ändert niemand gleichzeitig (wie rollen_zuweisen)
    zugang = SessionUser.objects.select_for_update(of=("self",)).get(pk=zugang.pk)
    war_aktiv = not neu and zugang.is_active
    zugang.is_active = True
    zugang.save()
    alte_rollen = [] if neu else list(zugang.roles.all())
    eingeladen = _rollen_der_einladung(einladung)
    if war_aktiv:
        # Ein bestehender Zugang behält seine Rollen; die Einladung ergänzt sie (#775)
        zugang.roles.add(*eingeladen)
    else:
        # Neuer oder deaktivierter Zugang: genau die Rollen der Einladung – frühere Rechte kommen nicht still zurück,
        # auch keine Zuweisungen mit Geltungsbereich oder Frist
        zugang.roles.set(eingeladen)
        _bereichszuweisungen_aufheben(zugang)
    neue_rollen = list(zugang.roles.all())
    weg = current_channel().audit_details()
    # Annahme durch die eingeladene Person; die Rollen vergeben hat die einladende Person (Issue #221)
    einladende = einladung.invited_by if einladung.invited_by_id else None
    audit.log_event(
        "update",
        einladung,
        tenant=tenant,
        user=zugang,
        changes={**einladung_angaben(einladung, angenommen=True), **weg},
    )
    audit.log_role_assignment(
        zugang,
        alte_rollen,
        neue_rollen,
        user=einladende if einladende is not None and einladende.tenant_id == tenant.pk else None,
        reason="Einladung angenommen",
        extra={"eingeladen_von": einladende.user.email if einladende is not None else None, **weg},
    )
    einladung.accepted_at = timezone.now()
    einladung.accepted_by = user
    einladung.save(update_fields=["accepted_at", "accepted_by"])

    if current_channel().kind == SCHNITTSTELLE:
        # Wie jeder Befehl über Anwendungen: nur mit „API-Zugang“ aus den Rollen des Zugangs nach der Annahme
        geprueft = annotate_active(SessionUser.objects.prefetch_related("roles")).get(pk=zugang.pk)
        if API_ZUGANG not in SessionPermissionChecker(geprueft).permissions:
            raise CommandError.of(403, "keine-berechtigung", KEIN_API_ZUGANG)
    return HandlerResult(reference=str(zugang.pk), aggregate_id=zugang.pk, data={"invitation": str(einladung.pk)})


# =============================================================================
# Zugänge
# =============================================================================


@befehl(ROLLEN_ZUWEISEN, recht=ROLLEN_VERGEBEN, nur_person=True, bestaetigung=True)
def rollen_zuweisen(kontext: Kontext) -> HandlerResult:
    """Rollen einer Person ersetzen; jede hinzugefügte oder entzogene Rolle liegt im eigenen Umfang."""
    ziel = kontext.hole(SessionUser, kontext.inhalt["user"], meldung=PERSON_UNBEKANNT, sperren=True)
    rollen = _rollen(kontext, kontext.inhalt["roles"])
    alte_rollen = list(ziel.roles.all())
    if not _im_umfang(kontext.session_user, set(alte_rollen) ^ set(rollen)):
        raise CommandError.of(403, "keine-berechtigung", AUSSERHALB)
    # Schutz: Der letzte Administrator darf sich nicht selbst entmachten
    if (
        ist_administration(ziel, frisch=True)
        and not any(rolle.is_admin for rolle in rollen)
        and not _weitere_admins(kontext, ziel)
    ):
        raise CommandError.of(409, "letzter-administrator", LETZTER_ADMIN)
    ziel.roles.set(rollen)
    from .. import audit

    # Rollen- und Rechteänderung direkt protokollieren (Issue #221)
    audit.log_role_assignment(
        ziel, alte_rollen, rollen, user=kontext.session_user, extra=current_channel().audit_details()
    )
    return kontext.quittung(ziel)


@befehl(DEAKTIVIEREN, recht=RECHT, nur_person=True)
def deaktivieren(kontext: Kontext) -> HandlerResult:
    """
    Zugang deaktivieren und offene Einladungen an die Person und von ihr zurückziehen (wie in Work).

    Nach einer Deaktivierung gibt nur eine Entscheidung der Verwaltung den Zugang zurück: direktes Reaktivieren oder
    eine danach neu ausgestellte Einladung. Jeder Rückzug steht im Prüfprotokoll; die Quittung nennt die Kennungen.
    """
    ziel = _zugang(kontext)
    if not ziel.is_active:
        return kontext.quittung(ziel, status="unveraendert", zurueckgezogen=[])
    # Schutz: letzter aktiver Admin bleibt
    if ist_administration(ziel, frisch=True) and not _weitere_admins(kontext, ziel):
        raise CommandError.of(409, "letzter-administrator", LETZTER_AKTIVER_ADMIN)
    ziel.is_active = False
    ziel.save()
    offene_des_mandanten = SessionInvitation.objects.filter(tenant=kontext.tenant, accepted_at__isnull=True)
    an_die_person = mit_adresse(offene_des_mandanten, ziel.user.email).values_list("pk", flat=True)
    offene = offene_des_mandanten.filter(Q(pk__in=list(an_die_person)) | Q(invited_by=ziel))
    zurueckgezogen = []
    for einladung in offene.select_related("invited_by__user").prefetch_related("roles"):
        _protokoll_einladung(kontext, "delete", einladung, zurueckgezogen=True, grund=GRUND_DEAKTIVIERT)
        zurueckgezogen.append(str(einladung.pk))
    offene.delete()
    return kontext.quittung(ziel, status="deaktiviert", zurueckgezogen=sorted(zurueckgezogen))


@befehl(REAKTIVIEREN, recht=RECHT, nur_person=True, bestaetigung=True)
def reaktivieren(kontext: Kontext) -> HandlerResult:
    """Zugang mit seinen bisherigen Rollen reaktivieren."""
    ziel = _zugang(kontext)
    if ziel.is_active:
        return kontext.quittung(ziel, status="unveraendert")
    ziel.is_active = True
    ziel.save()
    return kontext.quittung(ziel, status="reaktiviert")


# =============================================================================
# Hilfen
# =============================================================================


def _rollen(kontext: Kontext, kennungen: Iterable[Any]) -> list[SessionRole]:
    """
    Aktive Rollen des Mandanten zu den Kennungen; eine fremde oder unbekannte ergibt 422 an ``roles``.

    Gesperrt bis zum Ende des Befehls: Sonst bekäme eine Rolle zwischen Umfangsprüfung und Zuweisung weitere Rechte oder
    würde gelöscht.
    """
    gesucht = {str(kennung) for kennung in kennungen}
    rollen = list(
        SessionRole.objects.select_for_update()
        .filter(tenant=kontext.tenant, is_active=True, id__in=gesucht)
        .order_by("pk")
    )
    if len(rollen) != len(gesucht):
        raise CommandError.rule(ROLLE_UNBEKANNT, "roles")
    return rollen


def _im_umfang(session_user: Any, rollen: Iterable[SessionRole]) -> bool:
    """Darf die Person alle genannten Rollen zuweisen bzw. entziehen? (keine Rechteausweitung)"""
    vergebbar = grantable_permissions(session_user)
    admin = ist_administration(session_user)
    return all(role_within_scope(rolle, vergebbar, admin=admin) for rolle in rollen)


def _weitere_admins(kontext: Kontext, ziel: SessionUser) -> bool:
    """Gibt es neben ``ziel`` einen aktiven Administrator im Mandanten?"""
    return (
        SessionUser.objects.filter(administration_q(), tenant=kontext.tenant, is_active=True)
        .exclude(pk=ziel.pk)
        .exists()
    )


def _zugang(kontext: Kontext) -> SessionUser:
    """Zugang zum Aktivieren oder Deaktivieren: nicht der eigene, Rollen im eigenen Umfang."""
    ziel: SessionUser = kontext.hole(SessionUser, kontext.inhalt["user"], meldung=PERSON_UNBEKANNT, sperren=True)
    if ziel.pk == kontext.session_user.pk:
        raise CommandError.rule(NICHT_SELBST, "user")
    # Keine Rechteausweitung: Reaktivieren gibt die Rollen des Kontos zurück
    if not _im_umfang(kontext.session_user, ziel.roles.all()):
        raise CommandError.of(403, "keine-berechtigung", KONTO_AUSSERHALB)
    return ziel


def _offene_einladung(kontext: Kontext) -> SessionInvitation:
    einladung: SessionInvitation = kontext.hole(
        SessionInvitation.objects.select_related("invited_by__user"),
        kontext.inhalt["invitation"],
        meldung=EINLADUNG_UNBEKANNT,
        sperren=True,
        tenant=kontext.tenant,
        accepted_at__isnull=True,
    )
    return einladung


def einladung_angaben(einladung: SessionInvitation, **weitere: Any) -> dict[str, Any]:
    """Protokollangaben einer Einladung: Adresse, Rollen, einladende Person, Gültigkeit."""
    einladende = einladung.invited_by if einladung.invited_by_id else None
    return {
        "einladung": einladung.email,
        "rollen": sorted(rolle.name for rolle in einladung.roles.all()),
        "eingeladen_von": einladende.user.email if einladende is not None else None,
        "gueltig_bis": einladung.expires_at.isoformat() if einladung.expires_at else None,
        **weitere,
    }


def _protokoll_einladung(kontext: Kontext, aktion: str, einladung: SessionInvitation, **weitere: Any) -> None:
    """Einladen, erneut Senden und Zurückziehen im Prüfprotokoll (wer, an wen, mit welchen Rollen)."""
    kontext.protokoll(aktion, einladung, **einladung_angaben(einladung, **weitere))
