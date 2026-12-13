# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Provisioning-API v2: Rundmail an alle Konten (Issue #1935) – Eingabe prüfen, anlegen, wiederholen.

Den Versand selbst übernimmt ``apps.accounts.rundmail``. Hier steht nur, was die Schnittstelle annimmt:

- Eine Kennung (``ref``) steht für genau eine Rundmail. Dieselbe Anfrage noch einmal ändert nichts und verschickt
  nichts doppelt; läuft das Einreihen noch, stößt sie es erneut an (nur noch offene Konten). Ein anderer Inhalt unter
  derselben Kennung gibt 409 ``content_conflict``. ``recipients`` ist als Kennung reserviert (Pfad der Anzahlen).
- Angelegt wird nur, wenn die erwartete Empfängerzahl (``expected_recipients``) noch stimmt; genau diese Konten hält
  mandari dann fest. So verschickt mandari nie an mehr Konten, als im aufrufenden System bestätigt wurden.
- Jede neue Rundmail steht im Sicherheitsprotokoll (Ereignis ``betrieb``, Aktion ``rundmail``) mit Kennung und
  Empfängerzahl, ohne Inhalt.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.http import HttpRequest

from apps.accounts import rundmail as dienst
from apps.accounts.models import Rundmail

from .services import ProvisioningError, validation_error

FELDER: Final = frozenset({"category", "subject", "text", "html", "reply_to", "expected_recipients", "requested_by"})
BETREFF_MAX: Final = 200
TEXT_MAX: Final = 100_000
HTML_MAX: Final = 500_000
ANGEFORDERT_MAX: Final = 200


class KonfliktError(ProvisioningError):
    """409 mit fester Kennung, Meldung und weiteren Angaben (etwa der aktuellen Empfängerzahl)."""

    def __init__(self, code: str, message: str, **angaben: Any) -> None:
        super().__init__(409, code, message=message)
        self.angaben = angaben

    def payload(self) -> dict[str, Any]:
        return {**super().payload(), **self.angaben}


@dataclass(frozen=True)
class Angaben:
    kategorie: str
    betreff: str
    text: str
    html: str
    antwort_an: str
    erwartet: int
    angefordert_von: str

    def inhalt(self) -> tuple[str, str, str, str, str]:
        return (self.kategorie, self.betreff, self.text, self.html, self.antwort_an)


def _inhalt(rundmail: Rundmail) -> tuple[str, str, str, str, str]:
    return (rundmail.kategorie, rundmail.betreff, rundmail.text, rundmail.html, rundmail.antwort_an)


def _text(data: Mapping[str, Any], feld: str, grenze: int, fehler: dict[str, str]) -> str:
    wert = data.get(feld)
    if not isinstance(wert, str) or not wert.strip() or len(wert) > grenze:
        fehler[feld] = f"Pflicht, Text mit höchstens {grenze} Zeichen"
        return ""
    return wert


def _wahlfrei(data: Mapping[str, Any], feld: str) -> Any:
    """Wahlfreies Textfeld: fehlend oder ``null`` = leer; alles andere bleibt für die Typprüfung, wie es ist."""
    wert = data.get(feld)
    return "" if wert is None else wert


def parse(data: Any) -> Angaben:
    """Körper eines ``PUT`` prüfen; Fehler je Feld als 400 ``validation``. Unbekannte Felder sind Fehler."""
    if not isinstance(data, dict):
        raise validation_error({"body": "JSON-Objekt erwartet"})
    fehler: dict[str, str] = dict.fromkeys(sorted(set(data) - FELDER), "unbekanntes Feld")

    kategorie = data.get("category")
    if kategorie not in Rundmail.Kategorie.values:
        fehler["category"] = "sicherheit, betrieb, information oder konto"
    betreff = _text(data, "subject", BETREFF_MAX, fehler)
    if betreff and ("\n" in betreff or "\r" in betreff):
        fehler["subject"] = "eine Zeile"
    text = _text(data, "text", TEXT_MAX, fehler)
    html = _text(data, "html", HTML_MAX, fehler)
    if text and html and not dienst.passt_in_postausgang(text, html):
        fehler["html"] = "Text und HTML zusammen größer, als der Postausgang annimmt (MAIL_QUEUE_MAX_BYTES)"

    antwort_an = _wahlfrei(data, "reply_to")
    if not isinstance(antwort_an, str):
        fehler["reply_to"] = "E-Mail-Adresse oder leer"
        antwort_an = ""
    elif antwort_an:
        try:
            validate_email(antwort_an)
        except ValidationError:
            fehler["reply_to"] = "E-Mail-Adresse oder leer"

    erwartet = data.get("expected_recipients")
    if isinstance(erwartet, bool) or not isinstance(erwartet, int) or erwartet < 1:
        fehler["expected_recipients"] = "Pflicht, ganze Zahl ≥ 1 (bestätigte Empfängerzahl)"
        erwartet = 0

    angefordert_von = _wahlfrei(data, "requested_by")
    if not isinstance(angefordert_von, str) or len(angefordert_von) > ANGEFORDERT_MAX:
        fehler["requested_by"] = f"Text mit höchstens {ANGEFORDERT_MAX} Zeichen"
        angefordert_von = ""

    if fehler:
        raise validation_error(fehler)
    return Angaben(
        kategorie=str(kategorie),
        betreff=betreff.strip(),
        text=text,
        html=html,
        antwort_an=antwort_an.strip().lower(),
        erwartet=int(erwartet),
        angefordert_von=angefordert_von.strip(),
    )


def _wiederholung(vorhanden: Rundmail, angaben: Angaben) -> tuple[Rundmail, bool]:
    if _inhalt(vorhanden) != angaben.inhalt():
        raise KonfliktError("content_conflict", "Unter dieser Kennung gibt es schon eine Rundmail mit anderem Inhalt.")
    if vorhanden.status == Rundmail.Status.LAEUFT:
        # Einreihen noch nicht fertig (etwa ein Auftrag, der nie lief): erneut anstoßen, ohne doppelte Mails
        dienst.starten(vorhanden)
    return vorhanden, False


def put(ref: str, angaben: Angaben, request: HttpRequest) -> tuple[Rundmail, bool]:
    """Rundmail anlegen und den Versand anstoßen bzw. eine Wiederholung beantworten; liefert (Rundmail, neu)."""
    vorhanden = Rundmail.objects.filter(ref=ref).first()
    if vorhanden is not None:
        return _wiederholung(vorhanden, angaben)
    if not dienst.postausgang_bereit():
        raise KonfliktError(
            "queue_required",
            "Rundmails gehen nur über den Postausgang (TASKS_BACKEND=journal mit laufendem Worker).",
        )
    konten = list(dienst.empfaenger().values_list("pk", flat=True))
    anzahl = len(konten)
    if anzahl == 0:
        raise KonfliktError("no_recipients", "Es gibt keine aktiven Konten mit bestätigter Adresse.", recipient_count=0)
    if anzahl != angaben.erwartet:
        raise KonfliktError(
            "recipient_count_changed",
            "Die Zahl der Empfänger hat sich geändert. Bitte neu bestätigen.",
            recipient_count=anzahl,
        )
    from apps.accounts.security_audit import record_operation

    try:
        with transaction.atomic():
            neu = Rundmail.objects.create(
                ref=ref,
                kategorie=angaben.kategorie,
                betreff=angaben.betreff,
                text=angaben.text,
                html=angaben.html,
                antwort_an=angaben.antwort_an,
                angefordert_von=angaben.angefordert_von,
                empfaenger_anzahl=anzahl,
            )
            dienst.festhalten(neu, konten)
            # Protokoll und Rundmail gemeinsam: ohne Eintrag kein Versand
            record_operation(request, "rundmail", rundmail=str(neu.pk), ref=ref, empfaenger=anzahl)
            transaction.on_commit(lambda: dienst.starten(neu))
    except IntegrityError:
        # Gleichzeitig mit derselben Kennung angelegt: wie eine Wiederholung behandeln
        vorhanden = Rundmail.objects.filter(ref=ref).first()
        if vorhanden is None:
            raise
        return _wiederholung(vorhanden, angaben)
    return neu, True
