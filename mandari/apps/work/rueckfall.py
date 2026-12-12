# SPDX-License-Identifier: AGPL-3.0-or-later
"""Daten von Work, die ältere Images falsch lesen (``apps.common.rueckfall``, ``manage.py rueckfall_pruefen``)."""

from __future__ import annotations

from apps.common.rueckfall import sperre


@sperre(
    "work",
    "0120_freigabe_personen_koalitionen",
    "persönliche Freigabe(n) an Mitglieder anderer Organisationen: Ältere Images läsen sie als Freigabe an die ganze "
    "Organisation (Issue #582)",
)
def persoenliche_freigaben() -> int:
    from apps.work.motions.models import OrganizationShare

    return OrganizationShare.objects.filter(person__isnull=False).count()
