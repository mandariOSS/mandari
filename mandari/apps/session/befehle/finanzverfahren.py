# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Finanzverfahren als Befehle (Issue #593, ADR 20261209, Teil A5): Anbindung, Übergabe, Rückmeldung.

**Anbindung** (Recht „Einstellungen verwalten“): Die Verbindung liegt bei der Drehscheibe
(``hub.adapters.anbindungen``, verschlüsselt mit dem Hauptschlüssel); Session nimmt nur das Formular entgegen.

- ``session.finance_connection.configure``: einschalten, Adresse, Buchungskreis, Belegart, Kontierung (Sachkonto und
  Kostenstelle, auf Wunsch je Postenart), Benutzer und Kennwort des Kommunikationsbenutzers. Ein leeres Kennwort lässt
  das gespeicherte stehen. Im Protokoll stehen nur die Namen der geänderten Angaben.
- ``session.finance_connection.check``: Verbindung prüfen (Anmeldung und Lesezugriff, ohne zu buchen).

**Übergabe** (Recht „Sitzungsgeld verwalten“): ``session.allowance.transfer`` bündelt die genehmigten, noch nicht
exportierten Posten eines Zeitraums je Person zu Zahlungsaufträgen (``zahlungsauftrag_service``) und schreibt je
Auftrag das Ereignis ``session.payment.ordered``. Das Ereignis entsteht unabhängig vom Schalter der
Session-Ereignisse: Es ist der Auftrag an den Adapter, nicht die Meldung einer Änderung.

**Rückmeldung**: ``session.payment_order.confirm_transfer`` (gebucht, mit Belegnummer), ``.confirm_payment``
(ausgezahlt), ``.reject`` (abgelehnt, die Posten sind wieder offen) und ``.report_return`` (Rückläufer). Sie sendet
der Adapter als ``system:adapter.finanzverfahren.sap_s4`` im Prozess; über die Schnittstelle kann sie auch eine
Integrationsplattform der Kommune senden, mit dem Recht „Sitzungsgeld verwalten“. Wiederholte Rückmeldungen ändern
nichts; eine Rückmeldung, die zum Stand nicht passt (etwa „gebucht“ nach „abgelehnt“), ergibt 409.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Final

from apps.events import CanonicalRef, publish, tenant_ref
from hub.commands import CommandError, HandlerResult

from ..models import POSTENARTEN, SessionZahlungsauftrag
from ..services import allowance_service, zahlungsauftrag_service
from . import BEREICH, Kontext, befehl
from .abrechnung import PERSONENBEZOGEN, RECHT, _gremium, _kennung, _zeitraum, _zeitraum_text

EINRICHTEN: Final = "session.finance_connection.configure"
PRUEFEN: Final = "session.finance_connection.check"
UEBERGEBEN: Final = "session.allowance.transfer"
GEBUCHT: Final = "session.payment_order.confirm_transfer"
AUSGEZAHLT: Final = "session.payment_order.confirm_payment"
ABGELEHNT: Final = "session.payment_order.reject"
ZURUECK: Final = "session.payment_order.report_return"
EINSTELLUNGEN: Final = "manage_settings"

#: Ereignis je Zahlungsauftrag (Vertrag ``hub/contracts/schemas/session.payment.ordered``)
ANGEORDNET: Final = "session.payment.ordered"

KEIN_FINANZVERFAHREN: Final = (
    "Es ist kein Finanzverfahren angebunden. Bitte unter Einstellungen › Finanzverfahren einrichten oder die "
    "SEPA-Datei nutzen."
)
ZEITRAUM_UEBERGABE: Final = "Ungültiger Zeitraum für die Übergabe."
AUFTRAG_UNBEKANNT: Final = "Der Zahlungsauftrag ist nicht bekannt."
AUFTRAG_ABGESCHLOSSEN: Final = "Der Zahlungsauftrag hat schon einen anderen Stand; die Rückmeldung passt nicht dazu."
UNVOLLSTAENDIG: Final = "Zum Einschalten braucht es {}."
ANBINDUNG_FEHLER: Final = "Die Anbindung ließ sich nicht speichern: {}"

#: Pflichtangaben zum Einschalten: Feld des Formulars → Bezeichnung in der Meldung
PFLICHT: Final = {
    "base_url": "die Adresse",
    "company_code": "den Buchungskreis",
    "gl_account": "ein Sachkonto",
    "user": "den Kommunikationsbenutzer",
}
#: Angaben des Formulars → Schlüssel in den Einstellungen der Anbindung (``hub.adapters.finanzverfahren``)
EINSTELLUNG: Final = {
    "company_code": "buchungskreis",
    "document_type": "belegart",
    "gl_account": "sachkonto",
    "cost_center": "kostenstelle",
    "user": "benutzer",
}
ARTEN: Final = frozenset(art for art, _ in POSTENARTEN)


# =============================================================================
# Anbindung
# =============================================================================


@befehl(EINRICHTEN, recht="einstellung.schnittstellen_verwalten", nur_person=True)
def einrichten(kontext: Kontext) -> HandlerResult:
    """Anbindung anlegen oder ändern; ohne ``password`` bleibt das gespeicherte Kennwort."""
    from hub.adapters import anbindungen

    inhalt = kontext.inhalt
    mandant = zahlungsauftrag_service.mandant_ref(kontext.tenant)
    bisher = anbindungen.ansicht(anbindungen.holen(mandant, zahlungsauftrag_service.ADAPTER))
    einstellungen = {ziel: str(inhalt.get(feld) or "").strip() for feld, ziel in EINSTELLUNG.items()}
    for art, konto in sorted(dict(inhalt.get("accounts") or {}).items()):
        if art not in ARTEN:
            raise CommandError.rule("Unbekannte Postenart in der Kontierung.", "accounts")
        einstellungen[f"sachkonto.{art}"] = str(konto.get("gl_account") or "").strip()
        einstellungen[f"kostenstelle.{art}"] = str(konto.get("cost_center") or "").strip()
    einstellungen = {schluessel: wert for schluessel, wert in einstellungen.items() if wert}
    kennwort = str(inhalt.get("password") or "")  # zeichengenau (Leerzeichen am Rand gehören zum Kennwort)
    aktiv = bool(inhalt["enabled"])
    if aktiv:
        fehlt = [feld for feld in PFLICHT if not str(inhalt.get(feld) or "").strip()]
        if not kennwort and "passwort" not in bisher["zugang_belegt"]:
            fehlt.append("password")
        if fehlt:
            text = PFLICHT.get(fehlt[0], "das Kennwort")
            raise CommandError.rule(UNVOLLSTAENDIG.format(text), fehlt[0])
    try:
        anbindung = anbindungen.speichern(
            mandant,
            zahlungsauftrag_service.ADAPTER,
            aktiv=aktiv,
            adresse=str(inhalt.get("base_url") or ""),
            einstellungen=einstellungen,
            zugang={"passwort": kennwort},
        )
    except anbindungen.AnbindungError as fehler:
        feld = "base_url" if fehler.feld == "adresse" else fehler.feld
        raise CommandError.rule(fehler.meldung, feld) from None
    neu = anbindungen.ansicht(anbindung)
    vorher, nachher = bisher["einstellungen"], neu["einstellungen"]
    geaendert = sorted(
        {schluessel for schluessel in ("aktiv", "adresse") if neu[schluessel] != bisher[schluessel]}
        | {schluessel for schluessel in set(vorher) | set(nachher) if vorher.get(schluessel) != nachher.get(schluessel)}
        | ({"kennwort"} if kennwort else set())
    )
    if geaendert:
        kontext.protokoll("update", kontext.tenant, finanzverfahren={"geaendert": geaendert})
    return HandlerResult(reference=str(anbindung.pk), data={"geaendert": geaendert})


@befehl(PRUEFEN, recht="einstellung.schnittstellen_verwalten")
def pruefen(kontext: Kontext) -> HandlerResult:
    """Verbindung prüfen; die Quittung nennt den festen Code (``ok`` bei Erfolg)."""
    from hub.adapters import anbindungen

    anbindung = anbindungen.holen(zahlungsauftrag_service.mandant_ref(kontext.tenant), zahlungsauftrag_service.ADAPTER)
    if anbindung is None:
        raise CommandError.of(409, "kein-finanzverfahren", KEIN_FINANZVERFAHREN)
    ergebnis = anbindungen.pruefen(anbindung)
    kontext.protokoll("update", kontext.tenant, finanzverfahren={"geprueft": ergebnis})
    return HandlerResult(reference=str(anbindung.pk), data={"ergebnis": ergebnis})


# =============================================================================
# Übergabe
# =============================================================================


@befehl(UEBERGEBEN, recht="sitzungsgeld.exportieren")
def uebergeben(kontext: Kontext) -> HandlerResult:
    """
    Genehmigte Posten des Zeitraums an das Finanzverfahren übergeben (je Person ein Zahlungsauftrag).

    Ohne eingeschaltete Anbindung 409. Vorher werden offene Posten ohne Grundlage storniert, wie vor dem SEPA-Export.
    """
    start, ende = _zeitraum(kontext, ZEITRAUM_UEBERGABE)
    gremium = _gremium(kontext)
    if not zahlungsauftrag_service.anbindung_bereit(kontext.tenant):
        raise CommandError.of(409, "kein-finanzverfahren", KEIN_FINANZVERFAHREN)
    storniert = allowance_service.cancel_obsolete_allowances(kontext.tenant, start, ende, gremium)
    auswahl = allowance_service.listed_allowances(
        kontext.tenant, start, ende, kontext.rechte, organization_id=_kennung(gremium)
    )
    ergebnis = zahlungsauftrag_service.uebergeben(
        kontext.tenant, auswahl, zeitraum=(start, ende), von=kontext.session_user
    )
    mandant = tenant_ref(BEREICH, kontext.tenant.pk)
    for auftrag in ergebnis.auftraege:
        publish(
            ANGEORDNET,
            version=1,
            aggregate=CanonicalRef("PaymentOrder", auftrag.pk),
            tenant=mandant,
            visibility=PERSONENBEZOGEN,
            payload={"payment_order": str(auftrag.pk), "reference": auftrag.referenz},
            actor_ref=kontext.command.actor_ref,
            correlation_id=kontext.command.correlation_id,
        )
    zahlen = {
        "auftraege": len(ergebnis.auftraege),
        "posten": ergebnis.posten,
        "summe": f"{ergebnis.summe:.2f}",
        "an_arbeitgeber": ergebnis.an_arbeitgeber,
        "andere_waehrung": ergebnis.andere_waehrung,
        "storniert": storniert,
    }
    if ergebnis.auftraege or storniert:
        kontext.protokoll(
            "create",
            kontext.tenant,
            finanzverfahren_uebergabe={
                "zeitraum": _zeitraum_text(start, ende),
                "referenzen": [auftrag.referenz for auftrag in ergebnis.auftraege],
                **zahlen,
                "ohne_kreditor": len(ergebnis.ohne_kreditor),
                "profil_nicht_lesbar": len(ergebnis.profil_nicht_lesbar),
            },
        )
    return HandlerResult(
        reference=str(kontext.tenant.pk),
        data={
            **zahlen,
            "ohne_kreditor": [str(kennung) for kennung in ergebnis.ohne_kreditor],
            "profil_nicht_lesbar": [str(kennung) for kennung in ergebnis.profil_nicht_lesbar],
        },
    )


# =============================================================================
# Rückmeldung des Finanzverfahrens
# =============================================================================


def _auftrag(kontext: Kontext) -> Any:
    return kontext.hole(
        SessionZahlungsauftrag, kontext.inhalt["payment_order"], meldung=AUFTRAG_UNBEKANNT, sperren=True
    )


def _rueckmeldung(
    kontext: Kontext, auftrag: Any, geaendert: bool, passt: tuple[str, ...], **angaben: Any
) -> HandlerResult:
    """Quittung einer Rückmeldung: geändert oder schon so (dann nichts); passt der Stand nicht, 409."""
    if not geaendert and auftrag.status not in passt:
        raise CommandError.of(409, "stand-passt-nicht", AUFTRAG_ABGESCHLOSSEN)
    if geaendert:
        kontext.protokoll("update", auftrag, zahlungsauftrag={"stand": auftrag.status, **angaben})
    return kontext.quittung(auftrag, stand=auftrag.status, geaendert=geaendert)


@befehl(GEBUCHT, recht=RECHT, systemauftrag=zahlungsauftrag_service.SYSTEMAUFTRAG)
def gebucht(kontext: Kontext) -> HandlerResult:
    """Das Finanzverfahren hat den Beleg gebucht (Belegnummer, etwa ``1010/2026/5100000123``)."""
    auftrag = _auftrag(kontext)
    beleg = kontext.texte("document")["document"]
    geaendert = zahlungsauftrag_service.gebucht(auftrag, beleg)
    passt = (SessionZahlungsauftrag.UEBERGEBEN, SessionZahlungsauftrag.AUSGEZAHLT, SessionZahlungsauftrag.ZURUECK)
    return _rueckmeldung(kontext, auftrag, geaendert, passt, beleg=beleg)


@befehl(AUSGEZAHLT, recht=RECHT, systemauftrag=zahlungsauftrag_service.SYSTEMAUFTRAG)
def ausgezahlt(kontext: Kontext) -> HandlerResult:
    """Ausgleich im Finanzverfahren: ausgezahlt am ``paid_on``."""
    auftrag = _auftrag(kontext)
    tag = date.fromisoformat(str(kontext.inhalt["paid_on"]))
    geaendert = zahlungsauftrag_service.ausgezahlt(auftrag, tag)
    passt = (SessionZahlungsauftrag.AUSGEZAHLT, SessionZahlungsauftrag.ZURUECK)
    return _rueckmeldung(kontext, auftrag, geaendert, passt, tag=tag.isoformat())


@befehl(ABGELEHNT, recht=RECHT, systemauftrag=zahlungsauftrag_service.SYSTEMAUFTRAG)
def abgelehnt(kontext: Kontext) -> HandlerResult:
    """Das Finanzverfahren hat den Beleg abgelehnt (fester Code); die Posten sind wieder offen."""
    auftrag = _auftrag(kontext)
    code = str(kontext.inhalt["code"])
    geaendert = zahlungsauftrag_service.abgelehnt(auftrag, code)
    return _rueckmeldung(kontext, auftrag, geaendert, (SessionZahlungsauftrag.ABGELEHNT,), code=code)


@befehl(ZURUECK, recht=RECHT, systemauftrag=zahlungsauftrag_service.SYSTEMAUFTRAG)
def zurueck(kontext: Kontext) -> HandlerResult:
    """Die Zahlung kam zurück (Rückläufer, fester Code)."""
    auftrag = _auftrag(kontext)
    code = str(kontext.inhalt["code"])
    geaendert = zahlungsauftrag_service.zurueckgekommen(auftrag, code)
    return _rueckmeldung(kontext, auftrag, geaendert, (SessionZahlungsauftrag.ZURUECK,), code=code)
