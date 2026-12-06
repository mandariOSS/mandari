# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mails von Session aus Ereignissen melden (Issue #529, Ablauf in ``apps.common.mail.ereignisse``).

Vorlagen-Freigabelauf (``paper_mail``): ``session.paper.submitted`` (zur Freigabe vorgelegt: Freigabeberechtigte und
ihre Vertretungen) und ``session.paper.rejected`` (zurückgewiesen im Freigabelauf oder an einer Mitzeichnungsstation:
erstellende Person und ihre Vertretung). Die Nutzlast nennt nur die Vorlage und gegebenenfalls die Station; Anmerkung,
Titel und Empfänger liest das Abonnement ``session.benachrichtigung`` (``benachrichtigung_abonnement``) beim Versand.

Schalter ``SESSION_NOTIFICATION_SUBSCRIPTION`` (``aus``, ``schatten``, ``aktiv``; Standard ``aus``).

Bewusst weiter in der Anfrage: die Ladung samt ihren Erinnerungen (fristrelevant, Zustellvermerk je Empfänger, der
Knopf „Erinnern“ meldet versandt und gescheitert) und die Einladung in den Sitzungsdienst (die Quittung meldet, ob sie
rausging; der Link entsteht mit ihr).
"""

from __future__ import annotations

from typing import Any, Final

from django.conf import settings

from apps.common.mail import ereignisse
from apps.events import tenant_ref

NAME: Final = "session.benachrichtigung"
VORGELEGT: Final = "session.paper.submitted"
ZURUECKGEWIESEN: Final = "session.paper.rejected"


def schalter() -> str:
    return ereignisse.modus(getattr(settings, "SESSION_NOTIFICATION_SUBSCRIPTION", "aus"))


def melden(typ: str, paper: Any, *, actor_ref: str | None = None, **payload: Any) -> bool:
    """
    Ereignis zur Vorlage schreiben; ``True``, wenn das Abonnement die Mail versendet. ``actor_ref``: handelnde Person
    in der Hülle (``user:<uuid>``), sonst die der Anfrage.
    """
    return ereignisse.melden(
        NAME,
        schalter(),
        typ,
        aggregate=("Paper", paper.pk),
        tenant=tenant_ref("session", paper.tenant_id),
        payload={"paper": paper.pk, **payload},
        actor_ref=actor_ref,
    )
