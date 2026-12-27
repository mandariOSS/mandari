# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Beratungsschritte: eine Beratung der Quelle, die unter mehreren Tagesordnungspunkten steht.

Wird eine Vorlage vertagt, steht sie auf den Tagesordnungen mehrerer Sitzungen. Zwei verbreitete Systeme führen dafür
nur eine Beratung (Befund am 26.12.2026):

- SessionNet (Köln, Münster, Düsseldorf) nennt sie in der Vorlage mehrfach unter derselben Kennung, je Sitzung einmal
  mit eigenem Punkt, eigener Sitzung und Rolle; die Beratungsliste nennt nur eine davon. Jeder Punkt nennt die Beratung.
- ALLRIS (Bonn, Osnabrück) hängt die Beratung bei der Vertagung an den Punkt der neuen Sitzung um, oft ohne neues
  ``modified`` (viele Beratungen tragen fest den 01.01.2000). Der frühere Punkt nennt sie danach nicht mehr.

Der Bestand kennt je Kennung eine Zeile mit einem Punkt. Die übrigen Punkte standen deshalb ohne Vorlage da (Köln
11.624, Münster 3.854, Bonn 558), und in der Beratungsfolge fehlte die Vertagung. Jeder Schritt bekommt nun seine
eigene Zeile: Die Zeile der Quelle behält ihren Punkt, jeder weitere steht unter ``<Beratung>#agendaItem=<Punkt>``
(``schritt_kennung``). So finden ihn alle Seiten, die Suche und die eigene Schnittstelle ohne Sonderfall.

``DatabaseStorage.upsert_consultation`` entscheidet beim Schreiben (``HAELT_ANDEREN_PUNKT``): Steht die Zeile der Quelle
an einem anderen, noch gültigen Punkt, geht die Fassung an die Zeile des Schritts. Gültig ist ein Punkt, der (samt
Sitzung) nicht gelöscht ist und zu dem ``_GILT`` passt. Sonst hat die Quelle die Vorlage abgesetzt, und die Zeile
wechselt wie bisher den Punkt. Eine Fassung unter einem Punkt, den der Bestand nicht kennt (nichtöffentliche Sitzung,
Sitzung noch nicht gelesen), bekommt keinen Schritt. Nach den Listen ergänzt
``DatabaseStorage.sync_consultation_steps`` die Punkte, die eine Beratung nennen und keine Zeile haben
(``FEHLENDE_SCHRITTE``), und markiert überholte Schritte als gelöscht (``UEBERHOLTE_SCHRITTE``).

Nur Beratungen aus OParl-Schnittstellen: Die Scraper bilden je Punkt eine eigene Kennung (``…#consultation/<n>``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from sqlalchemy import text

from src.client.oparl_compat import consultation_agenda_item, consultation_meeting
from src.storage.ris_events import CONSULTATION_BACKREFS, differing_keys

#: Trennt in der Kennung eines weiteren Schritts die Beratung der Quelle vom Tagesordnungspunkt. Die Anwendung kennt
#: denselben Wert (``mandari/insight_core/services/datenabgleich.py``)
TRENNER: Final = "#agendaItem="


def schritt_kennung(beratung: str, punkt: str) -> str:
    """Kennung des Schritts der Beratung ``beratung`` unter dem Tagesordnungspunkt ``punkt``."""
    return f"{beratung}{TRENNER}{punkt}"


def mehrere_punkte_moeglich(kennung: str) -> bool:
    """Kann die Beratung mehrere Punkte haben? Nicht die der Scraper, deren Kennung selbst ein ``#`` enthält."""
    return bool(kennung) and "#" not in kennung


#: Sitzung und Punkt einer Beratung in den Schreibweisen der Quellen (``consultation_agenda_item``)
_BEZUEGE: Final = ("meeting", "agendaItem", "agendaitem")


def ergaenzte_fassung(bisher: Mapping[str, Any], neu: Mapping[str, Any], vorlage: str | None) -> dict[str, Any]:
    """
    Rohdaten einer Beratung, die in ihrer Vorlage ``vorlage`` eingebettet kam, ergänzt um ``bisher`` (Issue #2004).

    ALLRIS (Bonn, Osnabrück) nennt Sitzung, Punkt und Vorlage nur in der Beratungsliste. Die eingebettete Fassung
    ersetzte sie samt Prüfsumme, die Liste stellte sie wieder her: zwei Änderungen je Beratung und Vollabgleich, ohne
    dass sich etwas geändert hat. Auslassen ist deshalb keine Aussage (wie bei den Spalten, die ein Abgleich nur
    ersetzt und nicht leert). Sagt die neue Fassung nichts anderes, gilt die bisherige unverändert. Sonst gilt die
    neue mit den bisherigen Bezügen, aber ohne Prüfsumme: Die Liste schreibt die Beratung dann wieder vollständig.
    Nennt sie eine andere Sitzung oder einen Punkt, gelten nur ihre eigenen Bezüge.
    """
    auslassbar = CONSULTATION_BACKREFS.union(_BEZUEGE)
    andere_vorlage = bool(vorlage) and bisher.get("paper") not in (None, "", vorlage)
    if not andere_vorlage and all(
        key in auslassbar and neu.get(key) in (None, "") for key in differing_keys(bisher, neu)
    ):
        return dict(bisher)
    sitzung = consultation_meeting(neu)
    if consultation_agenda_item(neu) or (sitzung and sitzung != consultation_meeting(bisher)):
        return dict(neu)
    return {**neu, **{key: bisher[key] for key in _BEZUEGE if bisher.get(key)}}


#: Beratung, die ein Punkt nennt (Adresse oder Objekt mit ``id``)
_NENNT = "coalesce({punkt}.raw_json->'consultation'->>'id', {punkt}.raw_json->>'consultation')"
#: Titel vergleichbar: Groß- und Kleinschreibung und Leerraum egal, Vorlagen kürzt der Ingestor auf 500 Zeichen
_TITEL = "left(lower(btrim(regexp_replace({spalte}, '\\s+', ' ', 'g'))), 480)"
_KOMMUNEN = (
    "(SELECT ob.id FROM oparl_bodies ob JOIN oparl_bodies wb ON wb.source_id = ob.source_id WHERE wb.id = :body)"
)
#: Der Punkt ``t`` gilt noch als Schritt der Beratung zur Vorlage ``p``: Er nennt sie, die Vorlage zählt sie unter ihm
#: auf, oder er nennt keine und trägt den Titel der Vorlage
_GILT = (
    "(" + _NENNT.format(punkt="t") + " = {beratung}"
    " OR p.raw_json->'consultation' @> jsonb_build_array("
    "jsonb_build_object('id', {beratung}, 'agendaItem', t.external_id))"
    " OR (" + _NENNT.format(punkt="t") + " IS NULL"
    " AND " + _TITEL.format(spalte="t.name") + " = " + _TITEL.format(spalte="p.name") + "))"
)

#: Steht die Zeile der Beratung ``:c`` an einem anderen Punkt als ``:t``, der noch gilt? Dann eine Zeile: ob ``:t``
#: samt Sitzung im Bestand steht. Eine über den Titel abgeleitete Zuordnung (Issue #1578) weicht der Quelle immer.
HAELT_ANDEREN_PUNKT = text(
    "SELECT EXISTS (SELECT 1 FROM oparl_agenda_items n JOIN oparl_meetings nm ON nm.id = n.meeting_id"
    " WHERE n.external_id = :t AND n.deleted IS NOT TRUE AND nm.deleted IS NOT TRUE)"
    " FROM oparl_consultations c"
    " JOIN oparl_agenda_items t ON t.external_id = c.agenda_item_external_id AND t.deleted IS NOT TRUE"
    " JOIN oparl_meetings m ON m.id = t.meeting_id AND m.deleted IS NOT TRUE AND m.body_id IN "
    + _KOMMUNEN
    + " LEFT JOIN oparl_papers p ON p.id = c.paper_id"
    " WHERE c.external_id = :c AND c.agenda_item_external_id <> :t AND c.agenda_item_inferred IS NOT TRUE"
    " AND c.deleted IS NOT TRUE AND c.body_id IN " + _KOMMUNEN + " AND " + _GILT.format(beratung="c.external_id")
)

#: Nennt die Quelle zu einer Beratung weder Sitzung noch Punkt mehr: Trägt die Zeile noch eine Sitzung, deren Punkt
#: es nicht mehr gibt (Vorlage von der Tagesordnung genommen)? Dann die beiden bisherigen Bezüge.
BEZUG_ENTFALLEN = text(
    "SELECT c.meeting_external_id, c.agenda_item_external_id FROM oparl_consultations c"
    " WHERE c.external_id = :c AND c.meeting_external_id IS NOT NULL"
    " AND c.agenda_item_inferred IS NOT TRUE AND c.body_id IN "
    + _KOMMUNEN
    + " AND NOT EXISTS (SELECT 1 FROM oparl_agenda_items t"
    " WHERE t.external_id = c.agenda_item_external_id AND t.deleted IS NOT TRUE)"
)

#: Nicht gelöschte Punkte der Kommune ``:body``, die eine Beratung ihrer Quelle nennen, deren Zeile an einem anderen
#: Punkt steht, und unter denen diese Vorlage noch nicht steht. Rohdaten sind die Fassung, die die Vorlage zu diesem
#: Punkt nennt (eigene Rolle), sonst die der Beratung. ``:seit``: nur Sitzungen ab diesem Tag, leer alle.
FEHLENDE_SCHRITTE = text(
    "SELECT c.external_id, t.external_id, m.external_id, coalesce((SELECT x FROM jsonb_array_elements("
    "CASE jsonb_typeof(p.raw_json->'consultation') WHEN 'array' THEN p.raw_json->'consultation' ELSE '[]' END) x"
    " WHERE x->>'id' = c.external_id AND x->>'agendaItem' = t.external_id LIMIT 1), c.raw_json), p.external_id, p.id"
    " FROM oparl_meetings m"
    " JOIN oparl_agenda_items t ON t.meeting_id = m.id AND t.deleted IS NOT TRUE"
    " JOIN oparl_consultations c ON c.external_id = "
    + _NENNT.format(punkt="t")
    + " AND c.deleted IS NOT TRUE AND c.agenda_item_external_id IS NOT NULL"
    " AND c.agenda_item_external_id <> t.external_id AND c.agenda_item_inferred IS NOT TRUE"
    " AND strpos(c.external_id, '#') = 0 AND c.body_id IN " + _KOMMUNEN + " JOIN oparl_papers p ON p.id = c.paper_id"
    " WHERE m.body_id = :body AND m.deleted IS NOT TRUE"
    " AND (CAST(:seit AS timestamptz) IS NULL OR m.start >= CAST(:seit AS timestamptz))"
    " AND NOT EXISTS (SELECT 1 FROM oparl_consultations x WHERE x.agenda_item_external_id = t.external_id"
    " AND x.deleted IS NOT TRUE AND x.paper_id = c.paper_id)"
    " ORDER BY m.start DESC NULLS LAST, t.external_id"
)

#: Schritte der Kommune ``:body``, die nicht mehr gelten: Die Beratung der Quelle ist gelöscht oder steht jetzt selbst
#: an dem Punkt, eine andere Beratung der Quelle verbindet ihn mit derselben Vorlage, oder der Punkt ist gelöscht oder
#: gilt nicht mehr (``_GILT``).
UEBERHOLTE_SCHRITTE = text(
    "SELECT s.external_id FROM oparl_consultations s"
    " LEFT JOIN oparl_consultations c ON c.external_id = split_part(s.external_id, :trenner, 1)"
    " AND c.deleted IS NOT TRUE"
    " LEFT JOIN oparl_agenda_items t ON t.external_id = s.agenda_item_external_id AND t.deleted IS NOT TRUE"
    " LEFT JOIN oparl_meetings m ON m.id = t.meeting_id AND m.deleted IS NOT TRUE"
    " LEFT JOIN oparl_papers p ON p.id = s.paper_id"
    " WHERE s.body_id = :body AND s.deleted IS NOT TRUE AND strpos(s.external_id, :trenner) > 0"
    " AND (c.id IS NULL OR m.id IS NULL OR NOT coalesce(" + _GILT.format(beratung="c.external_id") + ", false)"
    " OR EXISTS (SELECT 1 FROM oparl_consultations x WHERE x.agenda_item_external_id = s.agenda_item_external_id"
    " AND x.deleted IS NOT TRUE AND x.paper_id = s.paper_id AND strpos(x.external_id, :trenner) = 0))"
)
