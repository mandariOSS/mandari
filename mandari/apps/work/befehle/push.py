# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geräte für Push-Mitteilungen als Befehle (Issue #1987).

- ``work.push_device.register``: einen Browser oder die installierte App einrichten oder sein Abonnement erneuern.
- ``work.push_device.update``: ob die Mitteilungen dort Titel und Text zeigen.
- ``work.push_device.remove``: Mitteilungen auf einem Gerät beenden.
- ``work.push_device.test``: Probemitteilung an ein Gerät.

Ein Gerät gehört der Person, nicht der Organisation; es genügt die aktive Mitgliedschaft (``EIGENES``), auch als Gast.
Nur die Person selbst: Eine Anwendung könnte sich sonst an ihrer Stelle benachrichtigen lassen. Kein Eintrag im
Prüfprotokoll der Organisation, es ändert sich nichts an ihren Daten.

Die Kennung steht für den Browser, nicht für die Person (``push.kennung``). Schaltet dort gerade jemand anderes Mitteilungen
ein, darf ein Befehl der vorigen Person nichts mehr bewirken: Jede Änderung nennt deshalb Gerät und Person zusammen.
"""

from __future__ import annotations

from typing import Any, Final, cast

from hub.commands import CommandError, HandlerResult

from ..notifications import push, webpush
from ..notifications.models import PushGeraet
from . import EIGENES, Kontext, befehl
from ._dienste import text

EINRICHTEN: Final = "work.push_device.register"
AENDERN: Final = "work.push_device.update"
ENTFERNEN: Final = "work.push_device.remove"
PROBE: Final = "work.push_device.test"

NUR_PERSON: Final = (
    "Mitteilungen auf einem Gerät richtet nur die Person selbst ein, nicht eine Anwendung in ihrem Namen."
)
NICHT_ANGEBOTEN: Final = "Diese Installation bietet keine Push-Mitteilungen an."
UNBEKANNT: Final = "Das Gerät ist nicht bekannt."


def _geraet(kontext: Kontext) -> PushGeraet:
    geraet = PushGeraet.objects.filter(pk=kontext.inhalt["device"], user=kontext.person).first()
    if geraet is None:
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    return geraet


@befehl(EINRICHTEN, recht=EIGENES, nur_person=NUR_PERSON)
def einrichten(kontext: Kontext) -> HandlerResult:
    """Gerät einrichten; ``created`` in der Quittung sagt, ob es neu ist."""
    from apps.accounts.models import UserSession

    if not push.aktiv():
        raise CommandError.rule(NICHT_ANGEBOTEN)
    inhalt = kontext.inhalt
    sitzung = UserSession.objects.filter(pk=inhalt["session"], user=kontext.person).first()
    if sitzung is None or not push.anmeldung_gilt(sitzung, kontext.person):
        raise CommandError.rule(push.ANMELDUNG_UNBEKANNT, "session")
    try:
        abo = webpush.Abo.aus(inhalt["endpoint"], inhalt["p256dh"], inhalt["auth"])
    except webpush.AboUngueltigError as exc:
        raise CommandError.rule(str(exc), "endpoint") from None
    geraet, neu = push.einrichten(
        kontext.person, sitzung, abo, name=text(inhalt, "name"), inhalt_zeigen=inhalt.get("show_content")
    )
    return kontext.quittung(geraet, created=neu)


@befehl(AENDERN, recht=EIGENES, nur_person=NUR_PERSON)
def aendern(kontext: Kontext) -> HandlerResult:
    """Titel und Text auf dem Gerät zeigen oder nicht."""
    geraet = _geraet(kontext)
    eigenes = PushGeraet.objects.filter(pk=geraet.pk, user=kontext.person)
    if not eigenes.update(inhalt_zeigen=bool(kontext.inhalt["show_content"])):
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    return kontext.quittung(geraet)


@befehl(ENTFERNEN, recht=EIGENES, nur_person=NUR_PERSON)
def entfernen(kontext: Kontext) -> HandlerResult:
    """Mitteilungen auf dem Gerät beenden."""
    geraet = _geraet(kontext)
    if not PushGeraet.objects.filter(pk=geraet.pk, user=kontext.person).delete()[0]:
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    return kontext.quittung(geraet)


@befehl(PROBE, recht=EIGENES, nur_person=NUR_PERSON)
def probe(kontext: Kontext) -> HandlerResult:
    """Probemitteilung einreihen."""
    from apps.work.background_tasks import push_probe

    if not push.aktiv():
        raise CommandError.rule(NICHT_ANGEBOTEN)
    geraet = _geraet(kontext)
    cast(Any, push_probe).enqueue(str(geraet.pk), str(geraet.user_id))
    return kontext.quittung(geraet)
