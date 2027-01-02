# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldedienst (Single Sign-on) als Befehl (Issue #95, ``apps/session/sso``).

- ``session.sso.configure``: Anmeldung über OpenID Connect oder SAML 2.0 einrichten, ein- oder ausschalten (Recht
  „Einstellungen verwalten“ und eine Administrator-Rolle, nur die Person selbst, nie eine Anwendung). Regeln in
  ``sso.einstellungen``. Nur Administratoren: Die Einrichtung entscheidet, wer sich mit welchen Rollen anmeldet, auch
  mit Rollen, die Personen ohne Administrator-Rolle nicht vergeben dürfen (Sicherheitsprüfung #95).

Das Prüfprotokoll nennt nur die geänderten Felder, nie das Client-Secret oder die Metadaten.
"""

from __future__ import annotations

from typing import Final

from django.core.exceptions import ValidationError

from hub.commands import CommandError, HandlerResult

from ..rechte.rollen import ist_administration
from ..sso import einstellungen
from . import Kontext, befehl

EINRICHTEN: Final = "session.sso.configure"
RECHT: Final = "manage_settings"
NUR_ADMIN: Final = "Den Anmeldedienst richten nur Administratorinnen und Administratoren des Mandanten ein."


@befehl(EINRICHTEN, recht=RECHT, nur_person=True, bestaetigung=True)
def einrichten(kontext: Kontext) -> HandlerResult:
    """Anmeldedienst anlegen oder ändern; ohne ``oidc_client_secret`` bleibt das gespeicherte."""
    if not ist_administration(kontext.session_user):
        raise CommandError.of(403, "keine-berechtigung", NUR_ADMIN)
    try:
        dienst, geaendert = einstellungen.speichern(kontext.tenant, kontext.inhalt)
    except ValidationError as exc:
        raise CommandError.rule(" ".join(exc.messages), "enabled") from None
    if geaendert:
        kontext.protokoll("update", dienst, geaendert=sorted(geaendert), eingeschaltet=dienst.enabled)
    return kontext.quittung(dienst, geaendert=sorted(geaendert), eingeschaltet=dienst.enabled)
