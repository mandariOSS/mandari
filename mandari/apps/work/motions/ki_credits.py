# SPDX-License-Identifier: AGPL-3.0-or-later
"""
KI-Credits in Work (Issue #1641): freies Monatskontingent je Organisation und gekauftes Guthaben.

- **Credits statt Tokens:** Ein Aufruf kostet ``(Eingabe-Token × Eingabepreis + Ausgabe-Token × Ausgabepreis)``
  in EUR, umgerechnet mit dem Einkaufswert eines Credits (``AISettings.ki_credit_wert`` je 1.000 Credits). Der Preis
  kommt von der Modellstufe des Aufrufs (``apps.common.ki_anbieter.Stufe``); die Organisation sieht nur Credits.
- **Reihenfolge:** zuerst das freie Monatskontingent (``Organization.ki_credits_monat``, leer: Standard aus den
  KI-Einstellungen), dann das Guthaben (``KiGuthabenkonto``). Guthaben verfällt nicht und wird nie negativ.
- **Vorab belegen, danach berichtigen** wie bei den Tokens: ``reservieren`` belegt die Schätzung unter Zeilensperre
  (Monatszeile, dann Konto: immer dieselbe Reihenfolge), ``berichtigen`` setzt den echten Verbrauch. Was zurückgeht,
  geht zuerst ans Guthaben; was über die Schätzung hinausgeht, kommt aus dem Rest des Monats, dann aus dem Guthaben
  und, wenn beides fehlt, als Überzug auf den Monat (dann ist bis Monatsende Schluss, ohne Schulden im Guthaben).
- **Ohne Credits:** Organisationen mit eigenem Schlüssel zahlen ihren Anbieter selbst (``KiEndpunkt.preis`` ist
  ``None``); ihre Aufrufe kosten keine Credits.
- **Aufladen** (``aufladen``): je Organisation und Referenz genau einmal, auch bei Wiederholung derselben Anfrage aus
  dem ERP (Provisioning-API v2).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import TYPE_CHECKING, Any, Final

from django.db import transaction
from django.utils import timezone

if TYPE_CHECKING:
    from apps.common.ki_anbieter import Preis

_MILLION: Final = Decimal(1_000_000)
_TAUSEND: Final = Decimal(1000)
_GENAUIGKEIT: Final = Decimal("0.001")
_NULL: Final = Decimal(0)
#: Einkaufswert von 1.000 Credits, wenn in den Einstellungen nichts Brauchbares steht
STANDARD_CREDIT_WERT: Final = Decimal("0.86")
#: Liegt nur eine Gesamtzahl Token vor, gilt dieser Anteil als Ausgabe (Eingabe zu Ausgabe etwa 8:1)
AUSGABE_ANTEIL: Final = Decimal(1) / Decimal(9)

#: Meldung, wenn Monatskontingent und Guthaben nicht mehr reichen
AUFGEBRAUCHT: Final = (
    "Die KI-Credits sind aufgebraucht. Zum Monatsbeginn gibt es neue; zusätzliche Credits lassen sich unter "
    "Einstellungen › Organisation › KI-Credits nachkaufen."
)


def _aufrunden(wert: Decimal) -> Decimal:
    return wert.quantize(_GENAUIGKEIT, rounding=ROUND_CEILING)


def credit_wert() -> Decimal:
    """Einkaufswert eines Credits in EUR (aus den KI-Einstellungen, je 1.000 Credits eingetragen)."""
    from apps.common.models import AISettings

    je_tausend = Decimal(AISettings.get_settings().ki_credit_wert or 0)
    if je_tausend <= 0:
        je_tausend = STANDARD_CREDIT_WERT
    return je_tausend / _TAUSEND


def credits_fuer(preis: Preis | None, *, eingabe: int, ausgabe: int) -> Decimal:
    """Credits eines Aufrufs aus seinen Token; ohne Preis (eigener Schlüssel) 0."""
    if preis is None:
        return _NULL
    euro = (Decimal(max(0, int(eingabe))) * preis.eingabe + Decimal(max(0, int(ausgabe))) * preis.ausgabe) / _MILLION
    return _aufrunden(euro / credit_wert())


def aufteilen(gesamt: int) -> tuple[int, int]:
    """Eingabe- und Ausgabe-Token aus einer Gesamtzahl (``AUSGABE_ANTEIL``), wenn der Anbieter nur sie nennt."""
    gesamt = max(0, int(gesamt))
    ausgabe = int((Decimal(gesamt) * AUSGABE_ANTEIL).to_integral_value(rounding=ROUND_CEILING))
    return gesamt - ausgabe, ausgabe


def monatskontingent(organization: Any) -> int:
    """Freie Credits je Kalendermonat: Wert der Organisation, sonst der Standard der KI-Einstellungen."""
    eigener = getattr(organization, "ki_credits_monat", None)
    if eigener is not None:
        return int(eigener)
    from apps.common.models import AISettings

    return int(AISettings.get_settings().ki_credits_monat)


def eigener_schluessel(organization: Any) -> bool:
    """Hat die Organisation einen eigenen KI-Schlüssel? Dann laufen ihre Aufrufe ohne Credits."""
    return bool(getattr(organization, "ai_api_key_encrypted", None))


def monatsbeginn(stichtag: date | None = None) -> date:
    return (stichtag or timezone.localdate()).replace(day=1)


@dataclass(frozen=True)
class CreditBelegung:
    """Vor einem Aufruf belegte Credits: aus dem Monat ``monat`` (erster Tag) und aus dem Guthaben."""

    monat: date
    aus_frei: Decimal = _NULL
    aus_guthaben: Decimal = _NULL

    @property
    def gesamt(self) -> Decimal:
        return self.aus_frei + self.aus_guthaben


@dataclass(frozen=True)
class KiStand:
    """Stand für Anzeige und Schnittstelle: Monatskontingent, davon verbraucht, Guthaben (alles in Credits)."""

    monat_credits: int
    monat_verbraucht: Decimal
    guthaben: Decimal
    aus_guthaben_verbraucht: Decimal = _NULL

    @property
    def monat_rest(self) -> Decimal:
        return max(_NULL, Decimal(self.monat_credits) - self.monat_verbraucht)

    @property
    def verfuegbar(self) -> Decimal:
        return self.monat_rest + self.guthaben

    @property
    def erschoepft(self) -> bool:
        return self.verfuegbar <= 0

    def als_dict(self) -> dict[str, int]:
        """Ganze Credits für Anzeige und JSON: Verbrauch aufgerundet, Rest und Guthaben abgerundet."""
        return {
            "monat": self.monat_credits,
            "verbraucht": min(self.monat_credits, int(self.monat_verbraucht.to_integral_value(rounding=ROUND_CEILING))),
            "rest": int(self.monat_rest.to_integral_value(rounding=ROUND_FLOOR)),
            "guthaben": int(self.guthaben.to_integral_value(rounding=ROUND_FLOOR)),
            "guthaben_verbraucht": int(self.aus_guthaben_verbraucht.to_integral_value(rounding=ROUND_CEILING)),
        }


def stand(organization: Any, stichtag: date | None = None) -> KiStand:
    """Stand des laufenden Monats (ohne Sperre, nur zum Anzeigen)."""
    from .models import KiGuthabenkonto, OrganizationAITokenUsage

    zeile = (
        OrganizationAITokenUsage.objects.filter(
            organization=organization,
            period_type=OrganizationAITokenUsage.PERIOD_MONTH,
            period_start=monatsbeginn(stichtag),
        )
        .only("credits_frei", "credits_guthaben")
        .first()
    )
    konto = KiGuthabenkonto.objects.filter(organization=organization).only("stand").first()
    return KiStand(
        monat_credits=monatskontingent(organization),
        monat_verbraucht=Decimal(zeile.credits_frei) if zeile else _NULL,
        guthaben=Decimal(konto.stand) if konto else _NULL,
        aus_guthaben_verbraucht=Decimal(zeile.credits_guthaben) if zeile else _NULL,
    )


def staende(organizations: list[Any], stichtag: date | None = None) -> dict[Any, KiStand]:
    """Stand vieler Organisationen mit zwei Abfragen (Liste der Provisioning-API), Schlüssel ist ``pk``."""
    from apps.common.models import AISettings

    from .models import KiGuthabenkonto, OrganizationAITokenUsage

    kennungen = [org.pk for org in organizations]
    zeilen = {
        z.organization_id: z
        for z in OrganizationAITokenUsage.objects.filter(
            organization_id__in=kennungen,
            period_type=OrganizationAITokenUsage.PERIOD_MONTH,
            period_start=monatsbeginn(stichtag),
        ).only("organization_id", "credits_frei", "credits_guthaben")
    }
    konten = {
        k.organization_id: Decimal(k.stand)
        for k in KiGuthabenkonto.objects.filter(organization_id__in=kennungen).only("organization_id", "stand")
    }
    standard = int(AISettings.get_settings().ki_credits_monat)
    ergebnis: dict[Any, KiStand] = {}
    for org in organizations:
        zeile = zeilen.get(org.pk)
        eigener = getattr(org, "ki_credits_monat", None)
        ergebnis[org.pk] = KiStand(
            monat_credits=int(eigener) if eigener is not None else standard,
            monat_verbraucht=Decimal(zeile.credits_frei) if zeile else _NULL,
            guthaben=konten.get(org.pk, _NULL),
            aus_guthaben_verbraucht=Decimal(zeile.credits_guthaben) if zeile else _NULL,
        )
    return ergebnis


def _gesperrt(organization: Any, monat: date) -> tuple[Any, Any]:
    """Monatszeile und Guthabenkonto unter Zeilensperre, in dieser Reihenfolge (beide bei Bedarf angelegt)."""
    from .models import KiGuthabenkonto, OrganizationAITokenUsage

    OrganizationAITokenUsage.objects.get_or_create(
        organization=organization,
        period_type=OrganizationAITokenUsage.PERIOD_MONTH,
        period_start=monat,
        defaults={"tokens_used": 0, "requests_count": 0},
    )
    zeile = OrganizationAITokenUsage.objects.select_for_update().get(
        organization=organization, period_type=OrganizationAITokenUsage.PERIOD_MONTH, period_start=monat
    )
    KiGuthabenkonto.objects.get_or_create(organization=organization)
    konto = KiGuthabenkonto.objects.select_for_update().get(organization=organization)
    return zeile, konto


def reservieren(organization: Any, credits: Decimal, stichtag: date | None = None) -> CreditBelegung | None:
    """
    ``credits`` belegen: erst aus dem Rest des Monats, dann aus dem Guthaben. ``None``, wenn beides zusammen nicht
    reicht; dann ist nichts belegt.
    """
    monat = monatsbeginn(stichtag)
    credits = _aufrunden(max(_NULL, Decimal(credits)))
    if credits <= 0:
        return CreditBelegung(monat)
    with transaction.atomic():
        zeile, konto = _gesperrt(organization, monat)
        rest = max(_NULL, Decimal(monatskontingent(organization)) - Decimal(zeile.credits_frei))
        aus_frei = min(credits, rest)
        aus_guthaben = credits - aus_frei
        if aus_guthaben > Decimal(konto.stand):
            return None
        zeile.credits_frei = Decimal(zeile.credits_frei) + aus_frei
        zeile.credits_guthaben = Decimal(zeile.credits_guthaben) + aus_guthaben
        zeile.save(update_fields=["credits_frei", "credits_guthaben", "updated_at"])
        if aus_guthaben:
            konto.stand = Decimal(konto.stand) - aus_guthaben
            konto.save(update_fields=["stand", "updated_at"])
    return CreditBelegung(monat, aus_frei, aus_guthaben)


def berichtigen(organization: Any, belegung: CreditBelegung, tatsaechlich: Decimal) -> CreditBelegung:
    """
    Belegung auf den echten Verbrauch ``tatsaechlich`` setzen (0: ganz zurücknehmen); Rückgabe: die neue Belegung.

    Zurück geht zuerst der Anteil aus dem Guthaben. Mehrverbrauch kommt aus dem Rest des Monats, dann aus dem
    Guthaben; reicht beides nicht, zählt der Rest als Überzug des Monats (das Guthaben wird nie negativ).
    """
    tatsaechlich = _aufrunden(max(_NULL, Decimal(tatsaechlich)))
    delta = tatsaechlich - belegung.gesamt
    if delta == 0:
        return belegung
    with transaction.atomic():
        zeile, konto = _gesperrt(organization, belegung.monat)
        frei = Decimal(zeile.credits_frei)
        aus_guthaben_monat = Decimal(zeile.credits_guthaben)
        guthaben = Decimal(konto.stand)
        if delta < 0:
            zurueck = -delta
            an_guthaben = min(zurueck, belegung.aus_guthaben)
            an_frei = min(zurueck - an_guthaben, belegung.aus_frei)
            neu = CreditBelegung(belegung.monat, belegung.aus_frei - an_frei, belegung.aus_guthaben - an_guthaben)
            frei = max(_NULL, frei - an_frei)
            aus_guthaben_monat = max(_NULL, aus_guthaben_monat - an_guthaben)
            guthaben += an_guthaben
        else:
            rest = max(_NULL, Decimal(monatskontingent(organization)) - frei)
            mehr_frei = min(delta, rest)
            mehr_guthaben = min(delta - mehr_frei, guthaben)
            ueberzug = delta - mehr_frei - mehr_guthaben
            neu = CreditBelegung(
                belegung.monat, belegung.aus_frei + mehr_frei + ueberzug, belegung.aus_guthaben + mehr_guthaben
            )
            frei += mehr_frei + ueberzug
            aus_guthaben_monat += mehr_guthaben
            guthaben -= mehr_guthaben
        zeile.credits_frei = frei
        zeile.credits_guthaben = aus_guthaben_monat
        zeile.save(update_fields=["credits_frei", "credits_guthaben", "updated_at"])
        if guthaben != Decimal(konto.stand):
            konto.stand = guthaben
            konto.save(update_fields=["stand", "updated_at"])
    return neu


def verbrauchen(organization: Any, credits: Decimal, stichtag: date | None = None) -> CreditBelegung:
    """Verbrauch ohne vorherige Belegung buchen (wie ``berichtigen`` von null aus)."""
    return berichtigen(organization, CreditBelegung(monatsbeginn(stichtag)), credits)


def ueberzogen(organization: Any, stichtag: date | None = None) -> bool:
    """Monat über dem Kontingent und kein Guthaben mehr: Mehrverbrauch ging als Überzug auf den Monat."""
    aktuell = stand(organization, stichtag)
    return aktuell.monat_verbraucht > aktuell.monat_credits and aktuell.guthaben <= 0


class AufladungError(ValueError):
    """Aufladung abgelehnt (Menge, Referenz oder Guthaben würde negativ)."""


def aufladen(organization: Any, *, credits: Any, referenz: str, art: str = "", notiz: str = "") -> tuple[Any, bool]:
    """
    Guthaben aufladen (``art`` Aufladung, nur positiv) oder korrigieren (Korrektur, auch negativ, nie unter null).

    Je Organisation und ``referenz`` genau einmal: Eine Wiederholung gibt die bestehende Buchung mit ``False``
    zurück, ohne erneut zu buchen. Rückgabe: Buchung und ob sie neu ist.
    """
    from .models import KiGuthabenBuchung, KiGuthabenkonto

    art = art or KiGuthabenBuchung.Art.AUFLADUNG
    if art not in KiGuthabenBuchung.Art.values:
        raise AufladungError("Unbekannte Art der Buchung.")
    referenz = str(referenz or "").strip()
    if not referenz or len(referenz) > 100:
        raise AufladungError("Referenz fehlt oder ist länger als 100 Zeichen.")
    try:
        menge = _aufrunden(Decimal(str(credits)))
    except (ArithmeticError, ValueError) as exc:
        raise AufladungError("Credits sind keine Zahl.") from exc
    if not menge.is_finite() or abs(menge) >= Decimal("1e10"):
        raise AufladungError("Credits außerhalb des erlaubten Bereichs.")
    if art == KiGuthabenBuchung.Art.AUFLADUNG and menge <= 0:
        raise AufladungError("Eine Aufladung braucht mehr als 0 Credits.")
    if menge == 0:
        raise AufladungError("Eine Korrektur um 0 Credits bucht nichts.")
    with transaction.atomic():
        KiGuthabenkonto.objects.get_or_create(organization=organization)
        konto = KiGuthabenkonto.objects.select_for_update().get(organization=organization)
        vorhanden = KiGuthabenBuchung.objects.filter(organization=organization, referenz=referenz).first()
        if vorhanden is not None:
            return vorhanden, False
        neu = Decimal(konto.stand) + menge
        if neu < 0:
            raise AufladungError("Das Guthaben würde negativ.")
        konto.stand = neu
        konto.save(update_fields=["stand", "updated_at"])
        buchung = KiGuthabenBuchung.objects.create(
            organization=organization,
            art=art,
            credits=menge,
            stand_danach=neu,
            referenz=referenz,
            notiz=str(notiz or "").strip()[:200],
        )
    return buchung, True


# --- Seite Einstellungen › Organisation › KI-Credits ------------------------------------------------------------

#: Richtwerte je Aufgabe: Beschriftung, Stufe, typische Token (geschätzt wie vor dem Aufruf)
RICHTWERTE: Final[tuple[tuple[str, str, int], ...]] = (
    ("Frage an die Ratsdaten", "mittel", 12_000),
    ("Antwortentwurf auf eine Anfrage", "hoch", 16_000),
    ("Text verbessern im Editor", "mittel", 4_000),
    ("Titel vorschlagen", "niedrig", 1_200),
)


def kaufen_url(organization: Any) -> str:
    """Adresse zum Nachkaufen (``KI_CREDITS_KAUFEN_URL``) mit der Referenz der Organisation; leer: kein Knopf."""
    from urllib.parse import urlencode

    from django.conf import settings

    basis = str(getattr(settings, "KI_CREDITS_KAUFEN_URL", "") or "").strip()
    if not basis.startswith("https://"):
        return ""
    ref = (getattr(organization, "provisioning_ref", None) or "").strip()
    if not ref:
        return basis
    return f"{basis}{'&' if '?' in basis else '?'}{urlencode({'organisation': ref})}"


def richtwerte() -> list[dict[str, Any]]:
    """Typische Kosten je Aufgabe in ganzen Credits (aufgerundet, mindestens 1) zu den Preisen der Stufen."""
    from apps.common.ki_anbieter import preis_der_stufe
    from apps.common.models import AISettings

    ki = AISettings.get_settings()
    werte = []
    for label, stufe, token in RICHTWERTE:
        eingabe, ausgabe = aufteilen(token)
        credits = credits_fuer(preis_der_stufe(ki, stufe), eingabe=eingabe, ausgabe=ausgabe)
        werte.append({"label": label, "credits": max(1, int(credits.to_integral_value(rounding=ROUND_CEILING)))})
    return werte


def naechster_monat(heute: date) -> date:
    return date(heute.year + (heute.month == 12), heute.month % 12 + 1, 1)


def seite(organization: Any) -> dict[str, Any]:
    """Kontext der Seite KI-Credits: Stand, Anteil verbraucht, Aufladungen, Richtwerte, Adresse zum Nachkaufen."""
    from .models import KiGuthabenBuchung

    werte = stand(organization).als_dict()
    return {
        "ki_aus": not organization.ai_enabled,
        "eigener_schluessel": eigener_schluessel(organization),
        "credits": werte,
        "anteil": min(100, round(100 * werte["verbraucht"] / werte["monat"])) if werte["monat"] else 100,
        "neue_credits_am": naechster_monat(timezone.localdate()),
        "buchungen": list(KiGuthabenBuchung.objects.filter(organization=organization).order_by("-created_at")[:20]),
        "kaufen_url": kaufen_url(organization),
        "richtwerte": richtwerte(),
    }
