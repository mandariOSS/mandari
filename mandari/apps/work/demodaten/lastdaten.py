# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anträge der Lasttest-Fraktionen (``generate_load_data``, Issues #228, #1588).

Der Befehl legt je Lasttest-Mandant eine Fraktion mit Mitgliedern an (``apps.tenants.schreiben``) und gibt die Themen
der Anträge vor; hier entstehen daraus die Dokumente mit verschlüsseltem Inhalt wie im echten Betrieb.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, cast

from apps.tenants.models import Membership, Organization
from apps.work.motions.models import Motion

#: Status der Anträge, reihum
STATI = ["draft", "review", "submitted", "completed", "internal_review"]


def antraege_anlegen(org: Organization, mitglieder: Sequence[Membership], themen: Sequence[str]) -> int:
    """
    Je Thema ein Dokument (jedes vierte eine Anfrage), Status und Verfasser reihum aus den Mitgliedern; liefert die
    Zahl der Dokumente.
    """
    for i, thema in enumerate(themen):
        antrag = Motion(
            organization=org,
            title=f"Antrag {i + 1}: {thema}",
            motion_type="motion" if i % 4 else "inquiry",
            status=STATI[i % len(STATI)],
            visibility="organization",
            author=mitglieder[i % len(mitglieder)],
            summary=f"Kurzfassung zu {thema}.",
        )
        # Der Editor-Inhalt ist verschlüsselt (Mandantenschlüssel); Absätze wie im echten Betrieb
        cast(Any, antrag).set_content_encrypted(
            f"<h2>Antrag {i + 1}: {thema}</h2>"
            + "".join(f"<p>Begründung Absatz {k + 1}: synthetischer Lasttest-Text.</p>" for k in range(6))
        )
        antrag.save()
    return len(themen)
