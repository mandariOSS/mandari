# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mail-Versand der Organisation als Befehle (Issue #1590, Einstellungen › E-Mail, Issue #65).

- ``work.organization.update_mail_delivery``: Versandweg (mandari oder eigenes SMTP), Rückfall auf mandari und die
  Zugangsdaten des eigenen Servers. Das Passwort ändert sich nur, wenn eines genannt ist; ändern sich Server, Port oder
  Benutzer ohne neues Passwort, verfällt das gespeicherte. Die Quittung nennt unter ``server_missing``, dass eigenes
  SMTP ohne Server gewählt ist, und unter ``password_discarded``, dass das gespeicherte Passwort verfallen ist.
- ``work.organization.send_test_mail``: Testmail an die eigene Adresse über den eingestellten Weg; die Quittung nennt
  den Weg unter ``route`` (``smtp`` oder ``mandari``).

Recht in der Organisation wie auf der Seite: „Organisationseinstellungen bearbeiten“. Die Regeln (öffentlich
erreichbarer Server, Mail-Port, gültige Absender-Adresse) stehen unverändert im Dienst; das Passwort liegt nur
verschlüsselt und erscheint weder in Quittung noch Protokoll. Der Vertrag ist personenbezogen (Absender und Benutzer
können Personen nennen): Der Idempotenzspeicher hält dann nur einen Hash mit Schlüssel der Installation fest, aus dem
sich auch ein kurzes Passwort nicht erraten lässt.
"""

from __future__ import annotations

from typing import Final

from hub.commands import HandlerResult

from ..organization import services
from . import Kontext, befehl
from ._dienste import dienstfehler, text

EINSTELLUNGEN: Final = "work.organization.update_mail_delivery"
TESTMAIL: Final = "work.organization.send_test_mail"
RECHT: Final = "organization.edit"


@befehl(EINSTELLUNGEN, recht=RECHT, nur_person=True)
def einstellungen(kontext: Kontext) -> HandlerResult:
    """Versandweg und Zugangsdaten speichern; nicht genannte Felder bleiben, wie sie sind."""
    organisation = kontext.organization
    inhalt = kontext.inhalt
    hatte_passwort = bool(organisation.smtp_password_encrypted)
    angaben = services.EmailSettingsInput(
        mail_sender_mode=str(inhalt.get("mail_sender_mode", organisation.mail_sender_mode)),
        smtp_fallback_to_mandari=bool(inhalt.get("smtp_fallback_to_mandari", organisation.smtp_fallback_to_mandari)),
        smtp_host=text(inhalt, "smtp_host", organisation.smtp_host),
        smtp_port_raw=str(inhalt.get("smtp_port", organisation.smtp_port)),
        smtp_username=text(inhalt, "smtp_username", organisation.smtp_username),
        smtp_use_tls=bool(inhalt.get("smtp_use_tls", organisation.smtp_use_tls)),
        smtp_from_email=text(inhalt, "smtp_from_email", organisation.smtp_from_email),
        smtp_from_name=text(inhalt, "smtp_from_name", organisation.smtp_from_name),
        smtp_password=str(inhalt.get("smtp_password", "")),
        smtp_password_clear=bool(inhalt.get("smtp_password_clear", False)),
    )
    with dienstfehler():
        server_fehlt = services.save_email_settings(organisation, angaben)
    verworfen = hatte_passwort and not angaben.smtp_password_clear and not organisation.smtp_password_encrypted
    kontext.protokoll(
        "update",
        organisation,
        bereich="email",
        versandweg=organisation.mail_sender_mode,
        passwort_hinterlegt=bool(organisation.smtp_password_encrypted),
    )
    return kontext.quittung(organisation, server_missing=server_fehlt, password_discarded=verworfen)


@befehl(TESTMAIL, recht=RECHT)
def testmail(kontext: Kontext) -> HandlerResult:
    """Testmail an die Adresse der handelnden Person über den eingestellten Versandweg."""
    organisation = kontext.organization
    with dienstfehler():
        services.send_test_email(organisation, str(kontext.person.email or ""))
    return kontext.quittung(organisation, route=services.test_mail_route(organisation))
