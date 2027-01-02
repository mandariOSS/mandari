# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anbindung an einen Protokolldienst als Befehle (Issue #1592, Befehlsschicht #1588, ``docs/PROTOKOLLDIENST.md``).

- ``session.protocol_service.configure``: einschalten, Adresse und API-Schlüssel des Dienstes (Recht „Einstellungen
  verwalten“; Regeln in ``protokolldienst.einstellungen``).
- ``session.minutes_draft.accept`` und ``session.minutes_draft.reject``: Vorschlag des Dienstes übernehmen oder
  verwerfen (Recht „Niederschriften bearbeiten“; Regeln und Sperren in ``protokolldienst.vorschlaege``).

Den Rückweg des Dienstes selbst (``session.minutes_draft.propose``, Dienstkonto mit Bindung an den Mandanten)
behandelt ``protokolldienst.vorschlaege``. Im Prüfprotokoll steht nie ein Schlüssel und nie ein Text der Niederschrift.
"""

from __future__ import annotations

from typing import Final

from django.core.exceptions import ValidationError

from hub.commands import CommandError, HandlerResult
from hub.commands.channel import current_channel

from ..models import SessionMeeting
from ..protokolldienst import einstellungen, vorschlaege
from . import Kontext, befehl

EINRICHTEN: Final = "session.protocol_service.configure"
UEBERNEHMEN: Final = "session.minutes_draft.accept"
VERWERFEN: Final = "session.minutes_draft.reject"
EINSTELLUNGEN: Final = "manage_settings"
NIEDERSCHRIFT: Final = "edit_protocols"
SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."


@befehl(EINRICHTEN, recht="einstellung.schnittstellen_verwalten", nur_person=True)
def einrichten(kontext: Kontext) -> HandlerResult:
    """Anbindung anlegen oder ändern; ohne ``api_key`` bleibt der gespeicherte Schlüssel."""
    inhalt = kontext.inhalt
    try:
        konfiguration, aenderungen = einstellungen.speichern(
            kontext.tenant,
            enabled=bool(inhalt["enabled"]),
            base_url=str(inhalt["base_url"]),
            api_key=str(inhalt.get("api_key") or "").strip() or None,
        )
    except ValidationError as exc:
        meldung = " ".join(exc.messages)
        feld = "enabled" if meldung == einstellungen.EINSCHALTEN_UNVOLLSTAENDIG else "base_url"
        raise CommandError.rule(meldung, feld) from None
    if aenderungen:
        kontext.protokoll("update", konfiguration, **aenderungen)
    return kontext.quittung(konfiguration, geaendert=sorted(aenderungen))


@befehl(UEBERNEHMEN, recht=NIEDERSCHRIFT, im_bereich=True)
def uebernehmen(kontext: Kontext) -> HandlerResult:
    """Vorschlag in den TOP übernehmen; die Quittung nennt Hinweise (etwa: Ergebnis nicht übernommen)."""
    meeting, vorschlag = _sitzung(kontext), kontext.inhalt["proposal"]
    try:
        hinweise = vorschlaege.uebernehmen(
            meeting,
            vorschlag,
            permissions=kontext.rechte,
            session_user=kontext.session_user,
            angaben=current_channel().audit_details(),
        )
    except vorschlaege.VorschlagError as exc:
        raise CommandError.of(409, "vorschlag-nicht-moeglich", exc.user_message) from None
    return HandlerResult(reference=str(vorschlag), data={"hinweise": hinweise})


@befehl(VERWERFEN, recht=NIEDERSCHRIFT, im_bereich=True)
def verwerfen(kontext: Kontext) -> HandlerResult:
    """Vorschlag verwerfen; die Niederschrift bleibt unverändert."""
    meeting, vorschlag = _sitzung(kontext), kontext.inhalt["proposal"]
    try:
        vorschlaege.verwerfen(
            meeting,
            vorschlag,
            permissions=kontext.rechte,
            session_user=kontext.session_user,
            angaben=current_channel().audit_details(),
        )
    except vorschlaege.VorschlagError as exc:
        raise CommandError.of(409, "vorschlag-nicht-moeglich", exc.user_message) from None
    return HandlerResult(reference=str(vorschlag))


def _sitzung(kontext: Kontext) -> SessionMeeting:
    """Sitzung des Mandanten, die die Person sehen darf (nichtöffentliche nur mit dem NÖ-Recht), sonst 404."""
    sichtbar = SessionMeeting.objects.all().visible_to(kontext.rechte).select_related("tenant")
    meeting: SessionMeeting = kontext.hole(sichtbar, kontext.inhalt["meeting"], meldung=SITZUNG_UNBEKANNT)
    return meeting
