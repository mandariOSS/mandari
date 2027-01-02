# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entschädigung 2.0 in der Oberfläche (Issue #152): Regeln, Entschädigungsprofil, Fraktionssitzungen, Posten von Hand.

Alle Views verlangen das Recht ``manage_allowances`` und schreiben nur über die Befehle aus
``apps/session/befehle/entschaedigung.py``. Formularwerte gehen als Text an den Befehl; leere Angaben fehlen im
Inhalt, damit der Vertrag (Muster für Uhrzeiten, Zahlen) nur echte Eingaben prüft.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from datetime import date
from typing import Any
from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import Count, Prefetch, Q
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.common.feldverschluesselung import sortiert

from ..befehle import ausfuehren, entschaedigung
from ..models import (
    SessionAllowance,
    SessionEntschaedigungsregel,
    SessionFraktionssitzung,
    SessionFraktionssitzungTeilnahme,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
)
from ..permissions import SessionViewMixin
from ..rechte.katalog import SITZUNGSGELD_POSTEN
from ..services import allowance_service, entschaedigung_service

RECHT = "manage_allowances"


class AbrechnungsseiteMixin(SessionViewMixin):
    """
    Lesende Seite der Sitzungsgelder (Issue #775): offen mit jedem Einzelrecht an den Positionen; die Vorlage zeigt
    jede Handlung nur mit ihrem Recht. Mit den Sätzen allein sieht niemand Namen und Beträge (``darf_posten``).
    """

    permission_required = list(SITZUNGSGELD_POSTEN)
    permission_require_all = False

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = super().get_context_data(**kwargs)
        context.update(
            darf_posten=self.darf_posten(),
            darf_erfassen=self.has_permission("sitzungsgeld.erfassen"),
            darf_pruefen=self.has_permission("sitzungsgeld.pruefen"),
            darf_anordnen=self.has_permission("sitzungsgeld.anordnen"),
            darf_exportieren=self.has_permission("sitzungsgeld.exportieren"),
            darf_saetze=self.has_permission("sitzungsgeld.saetze_verwalten"),
        )
        return context

    def darf_posten(self) -> bool:
        return any(self.has_permission(recht) for recht in SITZUNGSGELD_POSTEN)


#: Gremiumsarten, für die es Fraktionssitzungen gibt
FRAKTIONSARTEN = ("faction", SessionOrganization.TYPE_GROUP)

#: Textfelder einer Regel, wie das Formular sie sendet
_REGEL_TEXTE = (
    "art",
    "personengruppe",
    "anlass",
    "gremiumsart",
    "organization",
    "betrag",
    "hoechstbetrag",
    "hoechststunden_tag",
    "zuschlag_stunden",
    "zeitfenster_von",
    "zeitfenster_bis",
    "nachweis",
    "steuer",
    "gueltig_ab",
    "gueltig_bis",
)

#: Textfelder des Entschädigungsprofils (leer heißt: Angabe entfernen)
_PROFIL_TEXTE = (
    "personengruppe",
    "kreditornummer",
    "verdienstausfall",
    "stundensatz",
    "arbeitgeber_name",
    "arbeitgeber_iban",
    "arbeitgeber_bic",
    "entfernung_km",
    "verkehrsmittel",
)


def _zeitraum(quelle: Mapping[str, Any]) -> tuple[date, date] | None:
    """Zeitraum aus Formular oder Adresse; ``None``, wenn er ungültig ist."""
    start, ende = allowance_service.parse_period(str(quelle.get("from", "")), str(quelle.get("to", "")))
    return None if start is None or ende is None else (start, ende)


def _zeitraum_oder_monat(quelle: Mapping[str, Any]) -> tuple[date, date]:
    """Zeitraum aus Formular oder Adresse; ungültig: laufender Monat."""
    return _zeitraum(quelle) or allowance_service.laufender_monat()


def _adresse(name: str, tenant_slug: str, zeitraum: tuple[date, date], anker: str = "") -> str:
    query = urlencode({"from": zeitraum[0].isoformat(), "to": zeitraum[1].isoformat()})
    return f"{reverse(f'session:{name}', kwargs={'tenant_slug': tenant_slug})}?{query}{anker}"


def _melden(request: HttpRequest, ergebnis: Any, erfolg: str) -> dict[str, Any] | None:
    """Ausgang eines Befehls als Hinweis; bei Erfolg die Angaben der Quittung, sonst ``None``."""
    if ergebnis.quittung is not None:
        messages.success(request, erfolg)
        return dict(ergebnis.quittung.data)
    messages.error(request, ergebnis.meldung)
    return None


def _ganzzahl(roh: str) -> int | None:
    try:
        return int(roh)
    except (TypeError, ValueError):
        return None


# =============================================================================
# Regeln
# =============================================================================


def regel_inhalt(regel: Any) -> dict[str, Any]:
    """Inhalt für ``session.allowance_rule.save`` aus einer gespeicherten Regel (zum Beenden einer Fassung)."""
    inhalt: dict[str, Any] = {
        "rule": str(regel.pk),
        "art": regel.art,
        "personengruppe": regel.personengruppe,
        "anlass": regel.anlass,
        "gremiumsart": regel.gremiumsart,
        "betrag": str(regel.betrag),
        "zuschlag_stunden": str(regel.zuschlag_stunden),
        "nur_werktags": regel.nur_werktags,
        "nachweis": regel.nachweis,
        "steuer": regel.steuer,
        "gueltig_ab": regel.gueltig_ab.isoformat(),
    }
    if regel.organization_id:
        inhalt["organization"] = str(regel.organization_id)
    for feld in ("hoechstbetrag", "hoechststunden_tag"):
        if getattr(regel, feld) is not None:
            inhalt[feld] = str(getattr(regel, feld))
    for feld in ("zeitfenster_von", "zeitfenster_bis"):
        if getattr(regel, feld) is not None:
            inhalt[feld] = getattr(regel, feld).strftime("%H:%M")
    for feld in ("hoechstzahl_tag", "hoechstzahl_jahr"):
        if getattr(regel, feld) is not None:
            inhalt[feld] = getattr(regel, feld)
    if regel.gueltig_bis is not None:
        inhalt["gueltig_bis"] = regel.gueltig_bis.isoformat()
    return inhalt


class RegelSpeichernView(SessionViewMixin, View):
    """Regel nach Hauptsatzung und Landesrecht anlegen."""

    permission_required = "sitzungsgeld.saetze_verwalten"
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        zurueck = _adresse("allowances", tenant_slug, _zeitraum_oder_monat(request.POST), "#regeln-titel")
        inhalt: dict[str, Any] = {
            feld: wert for feld in _REGEL_TEXTE if (wert := str(request.POST.get(feld, "")).strip())
        }
        inhalt["nur_werktags"] = request.POST.get("nur_werktags") == "on"
        for feld in ("hoechstzahl_tag", "hoechstzahl_jahr"):
            roh = str(request.POST.get(feld, "")).strip()
            if not roh:
                continue
            zahl = _ganzzahl(roh)
            if zahl is None or not 1 <= zahl <= 366:
                messages.error(request, "Bitte als Höchstzahl eine ganze Zahl von 1 bis 366 angeben.")
                return redirect(zurueck)
            inhalt[feld] = zahl
        ergebnis = ausfuehren(request, entschaedigung.REGEL_SETZEN, inhalt)
        _melden(request, ergebnis, "Regel gespeichert. Sie gilt für alle Läufe ab ihrem ersten Tag.")
        return redirect(zurueck)


class RegelBeendenView(SessionViewMixin, View):
    """Regel zu einem Tag beenden („gültig bis“), etwa wenn die Satzung neue Beträge festlegt."""

    permission_required = "sitzungsgeld.saetze_verwalten"
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str, rule_id: Any) -> HttpResponse:
        regel = get_object_or_404(SessionEntschaedigungsregel, pk=rule_id, tenant=self.session_tenant)
        inhalt = regel_inhalt(regel)
        gueltig_bis = str(request.POST.get("gueltig_bis", "")).strip()
        if gueltig_bis:
            inhalt["gueltig_bis"] = gueltig_bis
        else:
            inhalt.pop("gueltig_bis", None)
        ergebnis = ausfuehren(request, entschaedigung.REGEL_SETZEN, inhalt)
        _melden(
            request,
            ergebnis,
            "Regel beendet. Für die Zeit danach bitte eine neue Regel anlegen."
            if gueltig_bis
            else "Die Regel gilt wieder unbefristet.",
        )
        return redirect(_adresse("allowances", tenant_slug, _zeitraum_oder_monat(request.POST), "#regeln-titel"))


class RegelLoeschenView(SessionViewMixin, View):
    """Regel löschen, solange nicht nach ihr abgerechnet wurde."""

    permission_required = "sitzungsgeld.saetze_verwalten"
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str, rule_id: Any) -> HttpResponse:
        regel = get_object_or_404(SessionEntschaedigungsregel, pk=rule_id, tenant=self.session_tenant)
        ergebnis = ausfuehren(request, entschaedigung.REGEL_LOESCHEN, {"rule": str(regel.pk)})
        _melden(request, ergebnis, "Regel gelöscht.")
        return redirect(_adresse("allowances", tenant_slug, _zeitraum_oder_monat(request.POST), "#regeln-titel"))


def regeln_fuer_liste(tenant: Any) -> list[Any]:
    """Regeln des Mandanten für die Einstellungen, mit ``in_gebrauch`` (schon abgerechnet: nur beenden)."""
    regeln: list[Any] = list(
        SessionEntschaedigungsregel.objects.filter(tenant=tenant)
        .select_related("organization")
        .annotate(posten_anzahl=Count("posten"))
    )
    heute = timezone.localdate()
    for regel in regeln:
        regel.in_gebrauch = regel.posten_anzahl > 0
        regel.beendet = regel.gueltig_bis is not None and regel.gueltig_bis < heute
        regel.einheit = _einheit(regel.art)
    return regeln


def _einheit(art: str) -> str:
    """Bezug des Betrags einer Regel für die Liste („je Stunde“, „je km“)."""
    if art in entschaedigung_service.STUNDEN_ARTEN or art == entschaedigung_service.ARBEITGEBER:
        return "je Stunde"
    if art == entschaedigung_service.FAHRTKOSTEN_KM:
        return "je km"
    if art in (entschaedigung_service.SITZUNGSGELD, entschaedigung_service.WEGEPAUSCHALE):
        return "je Sitzung"
    return "je Posten"


# =============================================================================
# Entschädigungsprofil
# =============================================================================


class ProfilSpeichernView(SessionViewMixin, View):
    """Entschädigungsprofil einer Person speichern (von der Personenseite)."""

    permission_required = RECHT
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str, person_id: Any) -> HttpResponse:
        person = get_object_or_404(SessionPerson, pk=person_id, tenant=self.session_tenant)
        inhalt: dict[str, Any] = {feld: str(request.POST.get(feld, "")).strip() for feld in _PROFIL_TEXTE}
        inhalt["person"] = str(person.pk)
        inhalt["haushaltsfuehrung"] = request.POST.get("haushaltsfuehrung") == "on"
        inhalt["nachweis_gueltig_bis"] = str(request.POST.get("nachweis_gueltig_bis", "")).strip() or None
        ergebnis = ausfuehren(request, entschaedigung.PROFIL_SETZEN, inhalt)
        daten = _melden(request, ergebnis, "Entschädigungsprofil gespeichert.")
        if daten is not None:
            zurueckgesetzt = daten.get("genehmigungen_zurueckgesetzt") or 0
            if zurueckgesetzt:
                messages.warning(
                    request,
                    f"Das Konto des Arbeitgebers hat sich geändert: {zurueckgesetzt} genehmigte Position(en) "
                    "müssen erneut genehmigt werden.",
                )
        adresse = reverse("session:person_detail", kwargs={"tenant_slug": tenant_slug, "person_id": person.pk})
        return redirect(f"{adresse}#entschaedigung-titel")


# =============================================================================
# Fraktionssitzungen
# =============================================================================


def fraktionen_mit_mitgliedern(tenant: Any, start: date, ende: date) -> list[Any]:
    """Fraktionen und Gruppen mit ihren Mitgliedern im Zeitraum (für die Meldung), Namen sortiert."""
    fraktionen: list[Any] = sortiert(
        SessionOrganization.objects.filter(tenant=tenant, organization_type__in=FRAKTIONSARTEN, is_active=True),
        "name",
    )
    mitglieder: dict[Any, dict[Any, Any]] = defaultdict(dict)
    mitgliedschaften = (
        SessionOrganizationMembership.objects.filter(organization__in=[f.pk for f in fraktionen])
        .filter(Q(start_date__isnull=True) | Q(start_date__lte=ende))
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=start))
        .select_related("person")
    )
    for mitgliedschaft in mitgliedschaften:
        mitglieder[mitgliedschaft.organization_id][mitgliedschaft.person_id] = mitgliedschaft.person
    for fraktion in fraktionen:
        fraktion.mitglieder = sortiert(list(mitglieder[fraktion.pk].values()), "family_name", "given_name")
    return fraktionen


class FraktionssitzungenView(AbrechnungsseiteMixin, TemplateView):
    """Gemeldete Fraktionssitzungen im Zeitraum: melden, anerkennen, ablehnen."""

    template_name = "session/neu/fraktionssitzungen.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = super().get_context_data(**kwargs)
        zeitraum = _zeitraum(self.request.GET)
        if zeitraum is None:
            messages.error(self.request, "Ungültiger Zeitraum — es wird der laufende Monat angezeigt.")
            zeitraum = allowance_service.laufender_monat()
        start, ende = zeitraum
        sitzungen: list[Any] = list(
            SessionFraktionssitzung.objects.filter(tenant=self.session_tenant, datum__gte=start, datum__lte=ende)
            .select_related("fraktion", "entschieden_von__user")
            .prefetch_related(
                Prefetch("teilnahmen", queryset=SessionFraktionssitzungTeilnahme.objects.select_related("person"))
            )
            .annotate(
                posten_anzahl=Count(
                    "teilnahmen__allowances",
                    filter=~Q(teilnahmen__allowances__status="cancelled"),
                )
            )
        )
        for sitzung in sitzungen:
            sitzung.teilnehmende = sortiert([t.person for t in sitzung.teilnahmen.all()], "family_name", "given_name")
        context.update(
            period_start=start,
            period_end=ende,
            sitzungen=sitzungen,
            gemeldet_anzahl=sum(1 for s in sitzungen if s.status == SessionFraktionssitzung.STATUS_GEMELDET),
            anerkannt_anzahl=sum(1 for s in sitzungen if s.status == SessionFraktionssitzung.STATUS_ANERKANNT),
            abgelehnt_anzahl=sum(1 for s in sitzungen if s.status == SessionFraktionssitzung.STATUS_ABGELEHNT),
            fraktionen=fraktionen_mit_mitgliedern(self.session_tenant, start, ende),
            arten=SessionFraktionssitzung.ART_CHOICES,
        )
        return context


class FraktionssitzungMeldenView(SessionViewMixin, View):
    """Fraktionssitzung mit Teilnehmenden melden (Erfassung im Sitzungsdienst)."""

    permission_required = RECHT
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        inhalt: dict[str, Any] = {
            feld: wert
            for feld in ("faction", "datum", "beginn", "ende", "art", "bezeichnung")
            if (wert := str(request.POST.get(feld, "")).strip())
        }
        personen = [kennung for kennung in request.POST.getlist("teilnehmende") if kennung]
        inhalt["teilnehmende"] = [{"person": kennung} for kennung in dict.fromkeys(personen)]
        ergebnis = ausfuehren(request, entschaedigung.FRAKTION_MELDEN, inhalt)
        if ergebnis.quittung is not None:
            anzahl = ergebnis.quittung.data.get("teilnehmende", 0)
            messages.success(request, f"Fraktionssitzung mit {anzahl} Teilnehmenden gemeldet. Bitte anerkennen.")
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(_adresse("allowance_faction_meetings", tenant_slug, _zeitraum_oder_monat(request.POST)))


class _FraktionssitzungAktion(SessionViewMixin, View):
    """Gemeinsamer Rahmen für Anerkennen, Ablehnen und Löschen einer Fraktionssitzung."""

    permission_required = RECHT
    http_method_names = ["post"]
    befehl = ""
    erfolg = ""

    def inhalt(self, request: HttpRequest, sitzung: Any) -> dict[str, Any]:
        return {"faction_meeting": str(sitzung.pk)}

    def post(self, request: HttpRequest, tenant_slug: str, faction_meeting_id: Any) -> HttpResponse:
        sitzung = get_object_or_404(SessionFraktionssitzung, pk=faction_meeting_id, tenant=self.session_tenant)
        ergebnis = ausfuehren(request, self.befehl, self.inhalt(request, sitzung))
        daten = _melden(request, ergebnis, self.erfolg)
        if daten is not None and daten.get("storniert"):
            messages.info(request, f"{daten['storniert']} offene Position(en) dieser Sitzung storniert.")
        return redirect(_adresse("allowance_faction_meetings", tenant_slug, _zeitraum_oder_monat(request.POST)))


class FraktionssitzungAnerkennenView(_FraktionssitzungAktion):
    """Gemeldete Fraktionssitzung anerkennen: Sie geht in den nächsten Abrechnungslauf."""

    permission_required = "sitzungsgeld.pruefen"
    befehl = entschaedigung.FRAKTION_ANERKENNEN
    erfolg = "Fraktionssitzung anerkannt. Der nächste Abrechnungslauf berücksichtigt sie."


class FraktionssitzungAblehnenView(_FraktionssitzungAktion):
    """Fraktionssitzung mit Begründung ablehnen; offene Posten werden storniert."""

    permission_required = "sitzungsgeld.pruefen"
    befehl = entschaedigung.FRAKTION_ABLEHNEN
    erfolg = "Fraktionssitzung abgelehnt."

    def inhalt(self, request: HttpRequest, sitzung: Any) -> dict[str, Any]:
        return {"faction_meeting": str(sitzung.pk), "anmerkung": str(request.POST.get("anmerkung", "")).strip()}


class FraktionssitzungLoeschenView(_FraktionssitzungAktion):
    """Meldung löschen, solange es keine Posten dazu gibt (etwa bei einer doppelten Meldung)."""

    befehl = entschaedigung.FRAKTION_LOESCHEN
    erfolg = "Meldung gelöscht."


# =============================================================================
# Posten von Hand
# =============================================================================


class PostenAnlegenView(SessionViewMixin, View):
    """Posten von Hand: Fahrkarte, Kinderbetreuung, Auslage oder eine Korrektur zu einer Sitzung oder einem Tag."""

    permission_required = RECHT
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str) -> HttpResponse:
        inhalt: dict[str, Any] = {
            feld: wert
            for feld in ("person", "kind", "betrag", "beschreibung")
            if (wert := str(request.POST.get(feld, "")).strip())
        }
        anlass = str(request.POST.get("anlass", "")).strip()
        art, _, kennung = anlass.partition(":")
        if art == "sitzung" and kennung:
            inhalt["meeting"] = kennung
        elif art == "fraktion" and kennung:
            inhalt["faction_meeting"] = kennung
        elif datum := str(request.POST.get("datum", "")).strip():
            inhalt["datum"] = datum
        inhalt["nachweis_liegt_vor"] = request.POST.get("nachweis_liegt_vor") == "on"
        ergebnis = ausfuehren(request, entschaedigung.POSTEN_ANLEGEN, inhalt)
        if ergebnis.quittung is not None:
            daten = ergebnis.quittung.data
            text = f"Posten über {daten['betrag']} EUR angelegt."
            if daten.get("nachweis") == "fehlt":
                text += " Der Nachweis fehlt noch; ohne ihn wird der Posten nicht genehmigt."
            messages.success(request, text)
        else:
            messages.error(request, ergebnis.meldung)
        return redirect(_adresse("allowances", tenant_slug, _zeitraum_oder_monat(request.POST), "#positionen-titel"))


class PostenNachweisView(SessionViewMixin, View):
    """Nachweis eines ausstehenden Postens als vorliegend kennzeichnen (Teil der Prüfung)."""

    permission_required = RECHT
    http_method_names = ["post"]

    def post(self, request: HttpRequest, tenant_slug: str, allowance_id: Any) -> HttpResponse:
        posten = get_object_or_404(SessionAllowance, pk=allowance_id, tenant=self.session_tenant)
        ergebnis = ausfuehren(
            request, entschaedigung.POSTEN_AENDERN, {"allowance": str(posten.pk), "nachweis": "liegt_vor"}
        )
        _melden(request, ergebnis, "Nachweis liegt vor. Der Posten kann genehmigt werden.")
        return redirect(_adresse("allowances", tenant_slug, _zeitraum_oder_monat(request.POST), "#positionen-titel"))
