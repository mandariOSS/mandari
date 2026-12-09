# SPDX-License-Identifier: AGPL-3.0-or-later
"""Daten von Session, die ältere Images falsch lesen (``apps.common.rueckfall``, ``manage.py rueckfall_pruefen``)."""

from __future__ import annotations

from django.db.models import Q

from apps.common.rueckfall import sperre


@sperre(
    "session",
    "0086_entschaedigung_regeln_profile_fraktionssitzungen",
    "Entschädigungsposten einer anderen Art als Sitzungsgeld oder ohne Anwesenheit: Ältere Images zeigen sie als "
    "Sitzungsgeld oder scheitern an ihnen (Issue #152)",
)
def entschaedigungsposten_neuer_art() -> int:
    from apps.session.models import POSTENART_SITZUNGSGELD, SessionAllowance

    return SessionAllowance.objects.filter(~Q(kind=POSTENART_SITZUNGSGELD) | Q(attendance__isnull=True)).count()


@sperre(
    "session",
    "0089_zahlungsauftraege",
    "Entschädigungsposten im Stand „übergeben“ oder „Rückläufer“: Ältere Images kennen diese Stände nicht und zeigen "
    "sie weder in Listen noch in Summen (Issue #593)",
)
def entschaedigungsposten_im_finanzverfahren() -> int:
    from apps.session.models import SessionAllowance

    return SessionAllowance.objects.filter(status__in=("transferred", "returned")).count()
