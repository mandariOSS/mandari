# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hinweise auf Start (Issues #857, #1967).

- Band oben im Inhalt (``hinweis_fuer_start``, ``templates/work/partials/hinweisband.html``): die Empfehlung, das Konto
  mit einem zweiten Faktor zu schützen (nur ohne zweiten Faktor). „Später“ stellt sie für
  ``ZWEI_FAKTOR_SPAETER_TAGE`` Tage zurück; der Zeitpunkt steht in ``User.settings`` (gilt für die Person in allen
  Organisationen).
- Kurzmeldung unten rechts (``ankuendigung_fuer_start``, ``templates/partials/toasts.html``): die neueste ungelesene
  Ankündigung, etwa „Was ist neu in Work“. Jeder Browser zeigt sie einmal; ungelesen bleibt sie in der Glocke.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from django.urls import reverse
from django.utils import timezone

from apps.accounts.einstellungen import einstellung_setzen
from apps.accounts.two_factor_policy import two_factor_recommended
from apps.tenants.models import Membership
from apps.work.notifications import ankuendigung

#: Schlüssel in ``User.settings``: bis wann die Empfehlung zum zweiten Faktor zurückgestellt ist (ISO-Zeitpunkt)
ZWEI_FAKTOR_SPAETER_SCHLUESSEL = "zwei_faktor_hinweis_spaeter_bis"
ZWEI_FAKTOR_SPAETER_TAGE = 30


@dataclass(frozen=True)
class Hinweis:
    """Inhalt des Hinweisbands."""

    titel: str
    text: str
    link: str
    linktext: str
    icon: str
    #: POST-Adresse, die den Hinweis zurückstellt, und die Beschriftung der Schaltfläche dafür
    ausblenden_url: str
    ausblenden_text: str


@dataclass(frozen=True)
class Ankuendigungsmeldung:
    """Inhalt der Meldung unten rechts zu einer Ankündigung."""

    #: Merkt sich der Browser, damit er die Ankündigung nur einmal zeigt: je Person, für alle ihre Organisationen
    kennung: str
    titel: str
    text: str
    #: POST-Adresse, die die Ankündigung als gelesen markiert (Schließen und Folgen des Links)
    gelesen_url: str
    link: str
    linktext: str
    #: Zweiter Link „Rückmeldung geben“ (leer: keiner)
    rueckmeldung_url: str

    @property
    def als_meldung(self) -> dict[str, Any]:
        """Für den Stapel der Kurzmeldungen (``frontend/js/alpine/toast.ts``)."""
        aktionen = [
            {"text": self.linktext, "link": self.link, "gelesen": True},
            {"text": "Rückmeldung geben", "link": self.rueckmeldung_url, "gelesen": False},
        ]
        return {
            "kennung": self.kennung,
            "titel": self.titel,
            "message": self.text,
            "gelesen_url": self.gelesen_url,
            "aktionen": [aktion for aktion in aktionen if aktion["link"]],
        }


def ankuendigung_fuer_start(membership: Membership) -> Ankuendigungsmeldung | None:
    """Die neueste Ankündigung, solange sie ungelesen ist, oder ``None``."""
    benachrichtigung = ankuendigung.neueste_ungelesene(membership)
    if benachrichtigung is None:
        return None
    org_slug = membership.organization.slug
    metadaten = benachrichtigung.metadata or {}
    rueckmeldung_url = ""
    if metadaten.get("rueckmeldung") and not membership.is_guest:
        rueckmeldung_url = reverse("work:support", kwargs={"org_slug": org_slug})
    schluessel = metadaten.get(ankuendigung.METADATEN_SCHLUESSEL) or benachrichtigung.id
    return Ankuendigungsmeldung(
        kennung=f"{membership.user_id}:{schluessel}",
        titel=benachrichtigung.title,
        text=benachrichtigung.message,
        gelesen_url=reverse(
            "work:notification_mark_read", kwargs={"org_slug": org_slug, "notification_id": benachrichtigung.id}
        ),
        link=benachrichtigung.link,
        linktext=metadaten.get("linktext") or ankuendigung.LINKTEXT_STANDARD,
        rueckmeldung_url=rueckmeldung_url,
    )


def hinweis_fuer_start(membership: Membership) -> Hinweis | None:
    """Empfehlung für Konten ohne zweiten Faktor, solange sie nicht mit „Später“ zurückgestellt ist."""
    user = membership.user
    # Zurückgestellt zuerst: kostet keine Abfrage
    if membership.is_guest or zwei_faktor_zurueckgestellt(user) or not two_factor_recommended(user):
        return None
    org_slug = membership.organization.slug
    return Hinweis(
        titel="Schützen Sie Ihr Konto mit einem zweiten Faktor",
        text=(
            "Wer nur Ihr Passwort kennt, kommt dann nicht mehr in Ihr Konto: Sie bestätigen die Anmeldung zusätzlich "
            "mit einem Code aus einer Authenticator-App. Die Einrichtung dauert etwa eine Minute."
        ),
        link=reverse("work:security", kwargs={"org_slug": org_slug}),
        linktext="Einrichten",
        icon="shield",
        ausblenden_url=reverse("work:two_factor_hint_later", kwargs={"org_slug": org_slug}),
        ausblenden_text="Später",
    )


def zwei_faktor_zurueckgestellt(user: Any, *, jetzt: datetime | None = None) -> bool:
    """True, solange die Empfehlung zum zweiten Faktor mit „Später“ zurückgestellt ist."""
    wert = (getattr(user, "settings", None) or {}).get(ZWEI_FAKTOR_SPAETER_SCHLUESSEL)
    if not isinstance(wert, str):
        return False
    try:
        bis = datetime.fromisoformat(wert)
    except ValueError:
        return False
    if timezone.is_naive(bis):
        bis = timezone.make_aware(bis)
    return (jetzt or timezone.now()) < bis


def zwei_faktor_spaeter(user: Any) -> None:
    """„Später“: Empfehlung zum zweiten Faktor für ``ZWEI_FAKTOR_SPAETER_TAGE`` Tage zurückstellen."""
    bis = (timezone.now() + timedelta(days=ZWEI_FAKTOR_SPAETER_TAGE)).isoformat()
    einstellung_setzen(user, ZWEI_FAKTOR_SPAETER_SCHLUESSEL, bis)
