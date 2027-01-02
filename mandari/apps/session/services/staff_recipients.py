# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Empfängerkreis des Sitzungsdienstes für Hinweis-Mails.

Aktive Session-Benutzer mit einer Berechtigung (z. B. ``edit_meetings``). Betrifft ein Hinweis ein
nichtöffentliches Objekt, erhalten ihn nur Personen, die das Objekt selbst sehen dürfen
(``emails(visible=…)`` bzw. :meth:`StaffRecipients.for_meeting`). Wer die Berechtigung nur mit Geltungsbereich hat
(Issue #773), erhält Hinweise zu den Objekten darin (``emails(objekt=…)``). Genutzt von den Fristen-
Erinnerungen (``reminder_service``) und vom Hinweis „Vertretung gesucht“
(``invitation_response_service``) – eigenes Modul, damit beide dieselbe Regel verwenden, ohne sich
gegenseitig zu importieren.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from apps.session.models import SessionTenant, SessionUser
from apps.session.rechte import katalog
from apps.session.rechte.pruefung import Zugriff, eigener_zugriff
from apps.session.visibility import meeting_visible


class StaffRecipients:
    """Empfängerkreis einer Berechtigung: Adressen mit den Rechten der jeweiligen Person."""

    def __init__(self, tenant: SessionTenant, permission: str) -> None:
        self.recht = katalog.LEITRECHTE.get(permission, permission)
        self.people: list[tuple[str, Zugriff]] = []
        users = (
            SessionUser.objects.filter(tenant=tenant, is_active=True, user__is_active=True)
            .select_related("user", "tenant")
            .prefetch_related("roles")
        )
        for su in users:
            zugriff = eigener_zugriff(su)
            if zugriff.irgendwo(self.recht) and su.user.email:
                # Mit der Person: Vertrauliches (Issue #774) erhält nur, wer dafür benannt ist
                self.people.append((su.user.email, zugriff))

    def __bool__(self) -> bool:
        return bool(self.people)

    def emails(self, visible: Callable[[Zugriff], bool] | None = None, *, objekt: Any = None) -> list[str]:
        """
        Adressen – bei Nichtöffentlichem nur derer, die das Objekt selbst sehen dürfen. Ohne ``objekt`` nur Personen mit
        der Berechtigung im ganzen Mandanten.
        """
        return sorted(
            {
                email
                for email, zugriff in self.people
                if (zugriff.mandantenweit(self.recht) if objekt is None else zugriff.gilt_fuer(self.recht, objekt))
                and (visible is None or visible(zugriff))
            }
        )

    def for_meeting(self, meeting: Any) -> list[str]:
        """Adressen für einen Hinweis zu einer Sitzung (nichtöffentlich: nur mit Sichtrecht)."""
        return self.emails(lambda zugriff: meeting_visible(zugriff, meeting), objekt=meeting)
