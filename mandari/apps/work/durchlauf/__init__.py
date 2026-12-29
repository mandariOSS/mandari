# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Der Durchlauf einer Vorlage durch die Gremien (Issue #1839): was zwischen Einladung und Ergebnis von selbst geschieht.

Nach dem Muster **Ereignis → Ablauf → Vorschlag → Mensch entscheidet** führen vier Abläufe eine Vorlage weiter, die Work
der Fraktionssitzung vorgeschlagen hat (``apps.work.faction.ris_vorschlaege``, Issue #1826):

- **Zuständigkeit** (``zustaendigkeit.py``): Nimmt die Fraktion den Vorschlag an, bekommt ein Mitglied aus dem
  beratenden Gremium die Aufgabe „Position vorschlagen“. Sie erledigt sich mit der Position.
- **Rede** (``rede.py``): Steht in der Vorbereitung, wer redet, bekommt die Person die Aufgabe „Rede vorbereiten“. Sie
  wandert mit, wenn jemand anderes redet, und schließt sich, wenn der TOP entfällt.
- **Position** (``position.py``): Kommt die Vorlage ins nächste Gremium, schlägt die Vorbereitung dort die bisherige
  Position mit Herkunft vor. Gibt es eine neue Fassung oder hat das Gremium anders entschieden, berät die Fraktion neu.
- **Ergebnis** (``ergebnis.py``): Das Ergebnis aus dem Ratsinformationssystem steht an der Position. Weicht es ab, sieht
  die Vorbereitung einen Hinweis, und die Zuständigen bekommen Bescheid.

Alles bleibt in der Organisation, nach außen geht nichts, und kein Ablauf überschreibt eine Eingabe. Jeder ist unter
Einstellungen › Fraktionssitzungen abschaltbar (:data:`SCHALTER`, Standard an).

Den Takt geben die Ereignisse der Datendrehscheibe vor (Abonnement ``work.durchlauf``, ``abgleich.py``), dazu stündlich
der Erzeugungslauf der Sitzungen: Dass eine Sitzung vorbei ist, meldet kein Ereignis. Der Abgleich stellt jedes Mal
denselben Sollzustand her; doppelt zugestellte Ereignisse ändern nichts.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from apps.tenants.models import Organization

ZUSTAENDIGKEIT: Final = "auto_position_tasks"
REDE: Final = "auto_speech_tasks"
POSITION: Final = "carry_positions"
ERGEBNIS: Final = "ris_outcomes"

#: Schalter der Abläufe (``organization.settings["faction"]``), in der Reihenfolge der Einstellungen
SCHALTER: Final = (ZUSTAENDIGKEIT, REDE, POSITION, ERGEBNIS)


def eingeschaltet(organization: Organization, schalter: str) -> bool:
    from apps.work.faction.regeln import einstellungen_der_organisation

    return bool(einstellungen_der_organisation(organization).get(schalter, True))
