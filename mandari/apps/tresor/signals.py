# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Löschen heißt Schlüssel vernichten (Issue #1696).

Wird ein Inhaber eines Personenschlüssels gelöscht – auf welchem Weg auch immer, auch als Kaskade –, wird die
Vernichtung seines Schlüssels in derselben Transaktion im Sicherheitsprotokoll vorgemerkt und nach dem Commit im
Tresor ausgeführt. Damit sind seine Daten auch in jeder Sicherung der Hauptdatenbank unlesbar. Rollt die Löschung
zurück, bleibt der Schlüssel; scheitert die Vernichtung, holt ``tresor_abgleich --nur-vernichten`` sie nach.
"""

from __future__ import annotations

from typing import Any

from django.apps import apps
from django.db.models.signals import post_delete

from apps.tresor import dienst
from apps.tresor.models import Vernichtung

#: Inhaber eines Personenschlüssels → Anlass der Vernichtung beim Löschen
INHABER: dict[str, str] = {
    "accounts.User": Vernichtung.Anlass.KONTO_GELOESCHT,
    "session.SessionPerson": Vernichtung.Anlass.PERSON_GELOESCHT,
}


def schluessel_beim_loeschen_vernichten(sender: Any, instance: Any, using: str, **kwargs: Any) -> None:
    anlass = INHABER.get(sender._meta.label)
    if anlass is None:
        return
    dienst.vernichtung_vormerken(getattr(instance, "personenschluessel", None), anlass, using=using)


def verbinden() -> None:
    """Nur für die Inhaber-Modelle: Ein Empfänger ohne ``sender`` schaltete das schnelle Löschen aller Modelle ab."""
    for label in INHABER:
        post_delete.connect(
            schluessel_beim_loeschen_vernichten,
            sender=apps.get_model(label),
            dispatch_uid=f"tresor_vernichten_{label}",
        )
