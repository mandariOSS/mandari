# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fehlermeldungen von Nutzerinnen und Nutzern („Problem melden“, ``views_feedback.py``).

Eine Meldung kommt auch ohne Anmeldung (Fehlerseite) und ist eine Nachricht an den Betrieb, keine Fachdaten eines
Mandanten; sie läuft deshalb nicht über die Befehlsschicht, wird aber nur hier geschrieben, nie in der View
(Kennzahl K9).
"""

from __future__ import annotations

from typing import Any

from .models import ProblemReport


def melden(
    *,
    error_id: str,
    url: str,
    message: str,
    browser_info: str,
    user: Any,
    email: str,
    ip_address: str | None,
) -> ProblemReport:
    """Meldung speichern; die Grenze je Adresse und Stunde prüft die View vorher."""
    return ProblemReport.objects.create(
        error_id=error_id,
        url=url,
        message=message,
        browser_info=browser_info,
        user=user,
        email=email,
        ip_address=ip_address,
    )
