# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tagesordnungs-Service für das Session RIS (Issue #26).

Zentrale Logik für:
- Automatische Neu-Nummerierung (Ö-Teil 1..n, NÖ-Teil getrennt N1..Nm,
  Unterpunkte 5.1, 5.2, …)
- Ö/NÖ-Gruppierung für Tagesordnungs- und Einladungsansichten
- Umsortieren (Drag-and-drop-Reihenfolge, Auf/Ab)
- Freigabestand: Auf eine Tagesordnung kommen nur freigegebene Vorlagen (Issue #721)
"""

from typing import Any

from django.db.models import F
from django.utils import timezone

from apps.session.models import SessionAgendaItem, SessionMeeting
from apps.session.rechte.kreis import NIEMAND, Kreis
from apps.session.services import protocol_lock
from apps.session.services.numbering_service import FREIGEGEBEN

#: Freigegebene Stände einer Vorlage (dieselben wie für die Nummernvergabe): nur so kommt sie auf eine
#: Tagesordnung (Issue #721)
RELEASED_PAPER_STATUSES = frozenset(FREIGEGEBEN)


def scheduling_error(paper: Any) -> str:
    """
    Grund, warum eine Vorlage (noch) nicht auf eine Tagesordnung kommt; leer, wenn sie freigegeben ist.

    Entwürfe, Vorlagen in Prüfung und zurückgezogene Vorlagen werden nicht terminiert – weder über die
    Beratungsfolge noch über die Tagesordnung (Issue #721). Erst die Freigabe (Mitzeichnung, Vier-Augen-Prüfung)
    macht eine Vorlage beratungsfähig.
    """
    if paper is None or paper.status in RELEASED_PAPER_STATUSES:
        return ""
    return (
        f"Die Vorlage {paper.display_reference} ist nicht freigegeben (Status „{paper.get_status_display()}“). "
        "Auf die Tagesordnung kommen nur freigegebene Vorlagen."
    )


#: Stände vor der Freigabe: Für eine Vorlage im Entwurf oder in Prüfung gibt es noch kein Beratungsergebnis
NOT_YET_RELEASED_PAPER_STATUSES = frozenset({"draft", "review"})


def manual_result_error(paper: Any) -> str:
    """
    Grund, warum an einer Beratungsstation dieser Vorlage (noch) kein Ergebnis von Hand eingetragen wird; leer,
    sobald sie freigegeben war.

    Ein Ergebnis ohne TOP hält eine Beratung fest, die nicht über eine Tagesordnung dieses Systems lief. Beraten
    wird aber erst eine freigegebene Vorlage (:func:`scheduling_error`): Im Entwurf und in Prüfung gibt es noch
    nichts festzuhalten. An einer zurückgezogenen Vorlage bleibt das Ergebnis möglich, etwa „Zurückgezogen“ an den
    Stationen, die noch ausstanden, oder ein nachgetragenes oder berichtigtes Ergebnis. Die beschlossene Fassung
    kennzeichnet ein Ergebnis ohne TOP ohnehin nur an einer freigegebenen Vorlage
    (``paper_version_service.record_consultation``).
    """
    if paper is None or paper.status not in NOT_YET_RELEASED_PAPER_STATUSES:
        return ""
    return (
        f"Die Vorlage {paper.display_reference} ist noch nicht freigegeben (Status „{paper.get_status_display()}“). "
        "Ein Beratungsergebnis lässt sich erst nach der Freigabe eintragen."
    )


def visibility_errors(item: SessionAgendaItem) -> dict[str, str]:
    """
    Ö/NÖ-Regeln eines TOPs (Feld -> Meldung; leer = in Ordnung).

    - Unterpunkte teilen die Öffentlichkeit ihres TOPs: ein nicht-öffentlicher Unterpunkt unter
      einem öffentlichen TOP verriete sich über Nummer und Einladung, ein öffentlicher unter einem
      nicht-öffentlichen den ganzen NÖ-TOP.
    - Eine nicht-öffentliche Vorlage steht nie auf einem öffentlichen TOP (sonst erschiene ihr
      Betreff in Tagesordnung, Einladung und Bürgerportal). Das gilt auch für die Unterpunkte eines
      TOP, der öffentlich wird: Sie folgen ihm (:func:`cascade_visibility`).
    - Eine geheimhaltungspflichtige Angelegenheit (``requires_secrecy``, Issue #754) wird nie öffentlich beraten –
      sonst erschienen Betreff, Beschluss und Niederschrift im Bürgerportal und über OParl. Auch ein TOP, dessen
      Unterpunkt geheimhaltungspflichtig ist, bleibt nichtöffentlich.
    - Vertrauliches (Issue #774) ist nie öffentlich. Ein TOP mit vertraulicher Vorlage oder vertraulichem Oberpunkt
      bleibt vertraulich, und ein TOP mit einem eigens vertraulichen Unterpunkt wird nicht öffentlich.
    """
    from apps.session.services import vertraulichkeit

    errors: dict[str, str] = {}
    if item.is_confidential and item.is_public:
        errors["is_public"] = vertraulichkeit.NIE_OEFFENTLICH
    elif not item.is_confidential and vertraulichkeit.abgeleitet(item):
        errors["is_confidential"] = vertraulichkeit.TOP_FOLGT
    parent = item.parent
    if parent is not None and parent.is_public != item.is_public:
        teil = "öffentlich" if parent.is_public else "nicht-öffentlich"
        errors.setdefault(
            "is_public", f"Unterpunkte haben dieselbe Öffentlichkeit wie ihr TOP – TOP {parent.number} ist {teil}."
        )
    if item.is_public and getattr(item, "requires_secrecy", False):
        errors.setdefault(
            "is_public",
            "Eine geheimhaltungspflichtige Angelegenheit kann nur nichtöffentlich beraten werden – bitte "
            "„öffentlich“ abwählen.",
        )
    if not item.is_public and getattr(item, "kind", "") == item.KIND_RESIDENTS_QUESTIONS:
        # Einwohnerfragestunde (Issue #757): nur in öffentlicher Sitzung (z. B. § 62 NKomVG)
        errors.setdefault(
            "is_public", "Die Einwohnerfragestunde gehört in den öffentlichen Teil – bitte „öffentlich“ wählen."
        )
    paper = item.paper
    if item.is_public and paper is not None and not paper.is_public:
        errors["paper"] = (
            f"Die Vorlage {paper.display_reference} ist nicht-öffentlich und kann nur auf einem "
            "nicht-öffentlichen TOP beraten werden."
        )
    if item.is_public and item.pk is not None:
        # Unterpunkte mit nichtöffentlicher Vorlage: Nummer nennen, die Vorlage nicht (eigenes Sichtrecht)
        nummern = list(
            item.sub_items.filter(paper__isnull=False, paper__is_public=False)
            .order_by("order")
            .values_list("number", flat=True)
        )
        if nummern:
            errors.setdefault(
                "is_public",
                f"Unterpunkt {', '.join(nummern)} berät eine nicht-öffentliche Vorlage – der TOP kann deshalb "
                "nicht öffentlich werden.",
            )
        geheim = list(item.sub_items.filter(requires_secrecy=True).order_by("order").values_list("number", flat=True))
        if geheim:
            errors.setdefault(
                "is_public",
                f"Unterpunkt {', '.join(geheim)} ist geheimhaltungspflichtig – der TOP kann deshalb nicht öffentlich "
                "werden.",
            )
        vertraulich = [
            punkt.number
            for punkt in item.sub_items.filter(is_confidential=True).select_related("paper").order_by("order")
            if (punkt.paper is not None and punkt.paper.is_confidential) or vertraulichkeit.kreis(punkt).exists()
        ]
        if vertraulich:
            errors.setdefault(
                "is_public",
                f"Unterpunkt {', '.join(vertraulich)} ist vertraulich – der TOP kann deshalb nicht öffentlich werden.",
            )
    return errors


def paper_item_name(paper: Any) -> str:
    """
    Betreff eines TOP, der aus der Beratungsfolge einer Vorlage entsteht: „Nummer: Titel“.

    Vor der Nummernvergabe (Nummernkreis „bei der Freigabe“) nur der Titel – die Nummer ergänzt
    :func:`sync_paper_item_names`, sobald sie vergeben ist.
    """
    name = f"{paper.reference}: {paper.name}" if paper.reference else paper.name
    return str(name)[:500]


def sync_paper_item_names(paper: Any) -> int:
    """
    Nummer nachziehen: TOPs, die vor der Vergabe aus der Beratungsfolge der Vorlage entstanden sind,
    tragen danach „Nummer: Titel“. Nur Betreffe, die noch genau dem Titel entsprechen (bzw. dem
    früheren „: Titel“ ohne Nummer), werden angepasst – von Hand geänderte bleiben unberührt.
    TOPs aus Sitzungen mit genehmigter Niederschrift behalten den genehmigten Betreff
    (``protocol_lock``); sonst scheiterte die Freigabe der Vorlage an der Sperre.

    Returns:
        Anzahl der angepassten TOPs.
    """
    if not paper.reference or not paper.pk:
        return 0
    name = paper_item_name(paper)
    ohne_nummer = {str(paper.name)[:500], f": {paper.name}"[:500]}
    anzahl = 0
    # Betreff verschlüsselt (#1695): verglichen nach dem Laden, unter den wenigen TOPs der Vorlage
    kandidaten = SessionAgendaItem.objects.filter(paper=paper).exclude(
        meeting__protocol__status__in=protocol_lock.LOCKED_STATUSES
    )
    items = [item for item in kandidaten if item.name in ohne_nummer and item.name != name]
    # Einzeln gespeichert: Audit-Eintrag je TOP wie bei jeder anderen Änderung des Betreffs
    for item in items:
        item.name = name
        item.save(update_fields=["name", "updated_at"])
        anzahl += 1
    return anzahl


def cascade_visibility(item: SessionAgendaItem) -> int:
    """
    Unterpunkte folgen der Öffentlichkeit ihres TOPs (einzeln gespeichert: Audit + Rücknahme).

    Vorher prüft :func:`visibility_errors` den TOP samt Unterpunkten; ein öffentlich werdender TOP mit
    nichtöffentlicher Vorlage an einem Unterpunkt wird dort abgelehnt.
    """
    anzahl = 0
    for child in item.sub_items.exclude(is_public=item.is_public):
        child.is_public = item.is_public
        if item.is_public:
            child.is_confidential = False  # war es nur wegen des TOP (sonst lehnt visibility_errors ab)
        child.save()
        anzahl += 1
    return anzahl


def insertion_order(meeting: SessionMeeting, *, is_public: bool, parent_id: Any = None) -> int:
    """
    Reihenfolge (``order``) für einen neu ergänzten TOP.

    Ein TOP kommt hinter die regulären TOPs seines Teils (öffentlich bzw. nichtöffentlich), aber vor
    die Ende-TOPs am Schluss dieses Teils (``is_end_item``, z. B. „Verschiedenes“). Dazu rücken diese
    Ende-TOPs und alles danach um eins auf; der neue TOP erhält den Platz des ersten von ihnen.
    Ohne Ende-TOPs am Schluss – und für Unterpunkte, die nur unter ihren Geschwistern sortiert
    werden – kommt er ans Ende. Die Nummern vergibt anschließend :func:`renumber_agenda`.

    Raises:
        protocol_lock.ProtocolLockedError: Niederschrift genehmigt – keine neuen TOPs (vor dem Aufrücken)
    """
    protocol_lock.ensure_unlocked(meeting.pk, protocol_lock.MESSAGE_AGENDA)
    items = list(
        meeting.agenda_items.order_by("order", "created_at").values("order", "parent_id", "is_public", "is_end_item")
    )
    append = max((item["order"] for item in items), default=0) + 1
    if parent_id is not None:
        return append
    section = [item for item in items if item["parent_id"] is None and item["is_public"] == is_public]
    closing = []
    for item in reversed(section):
        if not item["is_end_item"]:
            break
        closing.append(item)
    if not closing:
        return append
    target = int(closing[-1]["order"])
    meeting.agenda_items.filter(order__gte=target).update(order=F("order") + 1)
    return target


def renumber_agenda(meeting: SessionMeeting) -> None:
    """
    Nummeriert die Tagesordnung einer Sitzung neu.

    Regeln:
    - Öffentlicher Teil: 1..n
    - Nichtöffentlicher Teil: getrennt nummeriert als N1..Nm
    - Unterpunkte erhalten <Eltern-Nr>.<lfd> (z. B. 5.1, N2.1)
    - Abgesetzte TOPs behalten ihre Nummer (Absetzung wird dokumentiert,
      nicht wegnummeriert)

    Die Nummern-/Reihenfolge-Updates laufen als bulk_update und erzeugen
    bewusst keine Audit-Einträge — protokolliert wird die auslösende
    Aktion (Verschieben, Ö/NÖ-Wechsel, Anlegen, Löschen) selbst.

    Nach der Genehmigung der Niederschrift bleiben die Nummern, wie sie in der Niederschrift stehen
    (``protocol_lock``) – auch wenn ein TOP danach auf nichtöffentlich gesetzt wird.
    """
    if protocol_lock.is_locked(meeting.pk) and not protocol_lock.is_permitted(meeting.pk):
        return
    items = list(meeting.agenda_items.order_by("order", "created_at"))

    children: dict = {}
    for item in items:
        if item.parent_id:
            children.setdefault(item.parent_id, []).append(item)

    top_public = [i for i in items if i.parent_id is None and i.is_public]
    top_non_public = [i for i in items if i.parent_id is None and not i.is_public]

    changed = []
    order_counter = 0

    def assign(item, number):
        nonlocal order_counter
        order_counter += 1
        if item.number != number or item.order != order_counter:
            item.number = number
            item.order = order_counter
            changed.append(item)
        else:
            item.order = order_counter

    for section_items, prefix in [(top_public, ""), (top_non_public, "N")]:
        for idx, item in enumerate(section_items, start=1):
            number = f"{prefix}{idx}"
            assign(item, number)
            for sub_idx, sub_item in enumerate(children.get(item.id, []), start=1):
                assign(sub_item, f"{number}.{sub_idx}")

    if changed:
        # updated_at mitsetzen: bulk_update umgeht auto_now, der Spiegel im Bürgerportal zieht
        # neue Nummern sonst nie nach (inkrementeller Abgleich per modified_since)
        jetzt = timezone.now()
        for item in changed:
            item.updated_at = jetzt
        SessionAgendaItem.objects.bulk_update(changed, ["number", "order", "updated_at"])
        # Sofort im Bürgerportal nachziehen: Nach einem Ö/NÖ-Wechsel stünde dort sonst bis zum
        # nächsten Abgleich eine Lücke („1, 3“)
        if meeting.is_public:
            from django.db import transaction

            from apps.session.oparl_publication import sync_agenda_numbers_to_portal

            nummern = [(item.id, item.number) for item in changed if item.is_public]
            if nummern:
                transaction.on_commit(lambda: sync_agenda_numbers_to_portal(meeting.tenant_id, nummern))


#: Titel eines vertraulichen TOP für alle, die nicht im benannten Kreis stehen
TITEL_VERTRAULICH = "Vertraulicher Tagesordnungspunkt"


def platzhalter(item: SessionAgendaItem) -> SessionAgendaItem:
    """
    Vertraulicher TOP für alle außerhalb des benannten Kreises (Issue #774): Nummer und Platz in der Tagesordnung,
    sonst nichts. Eigene Kennung, damit weder Stimmen noch Anlagen oder Berichtigungen des echten TOP folgen;
    ``sortier_id`` trägt dessen Kennung nur zum Umsortieren. Speichern ist gesperrt (``SessionAgendaItem.verdeckt``).
    """
    leer = SessionAgendaItem(
        meeting=item.meeting,
        number=item.number,
        order=item.order,
        name=TITEL_VERTRAULICH,
        is_public=False,
        is_confidential=True,
        is_supplementary=item.is_supplementary,
    )
    leer.verdeckt = True
    leer.sortier_id = item.pk  # type: ignore[attr-defined]
    leer.children_list = []  # type: ignore[attr-defined]
    return leer


def grouped_agenda(meeting: SessionMeeting, include_non_public: bool = True, *, kreis: Kreis = NIEMAND):
    """
    Tagesordnung Ö/NÖ-gruppiert für Anzeige/Einladung.

    Returns:
        dict mit "public" und "non_public": Listen von Top-Level-TOPs, jeweils mit vorgeladenen
        ``item.children_list``-Unterpunkten, und "verdeckt": Kennungen der vertraulichen TOPs, an deren Stelle ein
        Platzhalter steht.

    Vertrauliche TOPs (Issue #774) stehen nur für den benannten Kreis mit Inhalt da, dann auch ohne NÖ-Recht. Ohne
    ``kreis`` (Ladung, Serienbrief, Sitzungsmappe) steht immer der Platzhalter.

    Die öffentliche Fassung (``include_non_public=False``: Ladung an Gäste, Serienbrief,
    Vertretungsanfrage, Ö-Niederschrift, Nutzer ohne NÖ-Recht) einer nichtöffentlichen Sitzung
    ist leer: Dort ist jeder TOP nichtöffentlich, auch wenn er selbst als öffentlich markiert ist.
    """
    if not include_non_public and not meeting.is_public:
        return {"public": [], "non_public": [], "verdeckt": set()}
    qs = meeting.agenda_items.select_related("paper", "parent").order_by("order", "number")
    items = []
    verdeckt: set = set()
    for item in qs:
        item.meeting = meeting
        if not item.is_confidential or kreis.top(item):
            items.append(item)
            continue
        verdeckt.add(item.pk)
        if include_non_public:
            leer = platzhalter(item)
            leer.parent_id = item.parent_id
            items.append(leer)
    # Unterpunkte eines verdeckten TOP: nur, was die Person selbst sieht; dann steht er an dessen Stelle
    items = [item for item in items if item.parent_id not in verdeckt or not item.verdeckt]

    children: dict = {}
    for item in items:
        # Öffentliche Ansichten (Einladung an Gäste, Ö-Niederschrift, Nutzer ohne NÖ-Recht):
        # nie nicht-öffentliche Unterpunkte, auch nicht unter einem öffentlichen TOP (vertrauliche stehen hier nur für
        # den benannten Kreis)
        if item.parent_id and (include_non_public or item.is_public or item.is_confidential):
            children.setdefault(item.parent_id, []).append(item)
    for item in items:
        item.children_list = children.get(item.id, [])

    # Einwohnerfragestunde (Issue #757): Zeitrahmen aus der Geschäftsordnung und Regel des Landesrechts am TOP
    # (Detailseite, Ladung); nur abgefragt, wenn die Sitzung einen solchen TOP hat
    questions = [item for item in items if item.kind == SessionAgendaItem.KIND_RESIDENTS_QUESTIONS]
    if questions:
        from apps.session.services import state_law_service

        note = state_law_service.residents_questions_note(meeting)
        for item in questions:
            item.residents_questions_note = note

    def nichtoeffentlich(item: SessionAgendaItem) -> bool:
        if item.is_public or not (include_non_public or item.is_confidential):
            return False
        return item.parent_id is None or item.parent_id in verdeckt

    return {
        "public": [i for i in items if i.parent_id is None and i.is_public],
        "non_public": [i for i in items if nichtoeffentlich(i)],
        "verdeckt": verdeckt,
    }


def apply_order(meeting: SessionMeeting, ordered_ids: list) -> None:
    """
    Neue Reihenfolge (z. B. aus Drag-and-drop) übernehmen und neu nummerieren.

    Unbekannte IDs werden ignoriert; nicht genannte TOPs behalten ihre
    relative Position hinter den genannten.
    """
    items = {str(i.id): i for i in meeting.agenda_items.all()}
    order_counter = 0
    changed = []
    seen = set()
    for item_id in ordered_ids:
        item = items.get(str(item_id))
        if item is None or str(item_id) in seen:
            continue
        seen.add(str(item_id))
        order_counter += 1
        if item.order != order_counter:
            item.order = order_counter
            changed.append(item)
    # Nicht genannte Items hinten anstellen (stabil)
    remaining = [i for key, i in items.items() if key not in seen]
    remaining.sort(key=lambda i: i.order)
    for item in remaining:
        order_counter += 1
        if item.order != order_counter:
            item.order = order_counter
            changed.append(item)
    if changed:
        protocol_lock.ensure_unlocked(meeting.pk, protocol_lock.MESSAGE_AGENDA)
        SessionAgendaItem.objects.bulk_update(changed, ["order"])
    renumber_agenda(meeting)


def move_item(item: SessionAgendaItem, direction: str) -> bool:
    """
    TOP innerhalb seiner Gruppe (gleicher Teil, gleiche Ebene) verschieben.

    Args:
        item: der zu verschiebende TOP
        direction: "up" oder "down"

    Returns:
        True, wenn verschoben wurde.
    """
    siblings = list(
        SessionAgendaItem.objects.filter(
            meeting=item.meeting,
            parent=item.parent,
            is_public=item.is_public,
        ).order_by("order", "created_at")
    )
    try:
        idx = [s.id for s in siblings].index(item.id)
    except ValueError:
        return False

    target_idx = idx - 1 if direction == "up" else idx + 1
    if target_idx < 0 or target_idx >= len(siblings):
        return False

    other = siblings[target_idx]
    protocol_lock.ensure_unlocked(item.meeting_id, protocol_lock.MESSAGE_AGENDA)
    item.order, other.order = other.order, item.order
    SessionAgendaItem.objects.bulk_update([item, other], ["order"])
    renumber_agenda(item.meeting)
    return True
