# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stufe einer Unterlage in Formularen (Issue #774): eine Auswahl „Sichtbarkeit“ mit öffentlich, nichtöffentlich und
vertraulich statt zweier Häkchen, die sich widersprechen könnten.

Das Feld ``stufe`` gibt es nur in den Seiten; Befehle kennen ``is_public`` und ``is_confidential``. Seiten, die noch das
Häkchen ``is_public`` senden (vor einem Update geöffnet), ändern an der Stufe „vertraulich“ nichts.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from ..visibility import NICHTOEFFENTLICH, OEFFENTLICH, STUFEN, VERTRAULICH, stufe

FELD: Final = "stufe"

#: Werte der Auswahl in ihrer Reihenfolge
WAHL: Final = (
    (OEFFENTLICH, "Öffentlich"),
    (NICHTOEFFENTLICH, "Nichtöffentlich"),
    (VERTRAULICH, "Vertraulich (nur benannte Personen)"),
)


def aus_post(post: Mapping[str, Any]) -> dict[str, bool]:
    """Stufe aus der gesendeten Seite in der Form der Befehle."""
    gewaehlt = post.get(FELD)
    if gewaehlt in STUFEN:
        return {"is_public": gewaehlt == OEFFENTLICH, "is_confidential": gewaehlt == VERTRAULICH}
    return {"is_public": post.get("is_public") == "on"}


class StufeFormMixin:
    """
    Formular mit den Feldern ``is_public`` und ``is_confidential``, gesendet als eine Auswahl ``stufe``.

    ``form.stufe`` ist der Wert für die Auswahl: gesendet, sonst der Stand des Objekts, beim Anlegen öffentlich.
    """

    def get_form_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = super().get_form_kwargs()  # type: ignore[misc]
        daten = kwargs.get("data")
        if daten is not None and daten.get(FELD) in STUFEN:
            daten = daten.copy()
            for name, gesetzt in aus_post(daten).items():
                daten.pop(name, None)
                if gesetzt:
                    daten[name] = "on"
            kwargs["data"] = daten
        return kwargs

    def get_form(self, form_class: Any = None) -> Any:
        form = super().get_form(form_class)  # type: ignore[misc]
        form.stufen = WAHL
        if not form.is_bound:
            neu = form.instance._state.adding
            form.stufe = OEFFENTLICH if neu else stufe(form.instance)
        elif form.data.get(FELD) in STUFEN:
            form.stufe = form.data[FELD]
        else:
            form.stufe = OEFFENTLICH if form.data.get("is_public") else NICHTOEFFENTLICH
            form.fields.pop("is_confidential", None)
        return form


def neu_vertraulich(form: Any) -> bool:
    """Hat dieses Formular die Unterlage gerade vertraulich gestellt? Dann folgt die Frage, wer sie sehen darf."""
    return bool("is_confidential" in form.changed_data and form.cleaned_data.get("is_confidential"))
