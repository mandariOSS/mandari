# SPDX-License-Identifier: AGPL-3.0-or-later
"""Name der Kommune im Satz (``OParlBody.ortsangabe``, Issue #2034): „Mitreden im Kreis Viersen“."""

from __future__ import annotations

import pytest

from insight_core.models import OParlBody


@pytest.mark.parametrize(
    ("name", "erwartet"),
    [
        ("Münster", "in Münster"),
        ("Emmerich am Rhein", "in Emmerich am Rhein"),
        ("Stadtlohn", "in Stadtlohn"),
        ("Kreis Viersen", "im Kreis Viersen"),
        ("Rhein-Kreis Neuss", "im Rhein-Kreis Neuss"),
        ("Landkreis Rotenburg (Wümme)", "im Landkreis Rotenburg (Wümme)"),
        ("Märkischer Kreis", "im Märkischen Kreis"),
        ("Hochsauerlandkreis", "im Hochsauerlandkreis"),
        ("Regionalverband Ruhr", "im Regionalverband Ruhr"),
        ("Regionalrat Köln", "im Regionalrat Köln"),
        ("Amt Itzstedt", "im Amt Itzstedt"),
        ("Kreisstadt Homberg (Efze)", "in der Kreisstadt Homberg (Efze)"),
        ("Gemeinde Sittensen", "in der Gemeinde Sittensen"),
        ("Samtgemeinde Sittensen", "in der Samtgemeinde Sittensen"),
        ("Städteregion Aachen", "in der Städteregion Aachen"),
    ],
)
def test_name_im_satz(name: str, erwartet: str) -> None:
    assert OParlBody(name=name).ortsangabe == erwartet
