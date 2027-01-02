# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablage mit Akten und DMS-Anbindung in der Oberfläche (Issue #154, Phasenmodell).

- ``AblageView``: Verwaltung › Ablage, alle Akten, die die Person sehen darf (Vorgangs-, Sitzungs-, Gremienakten und
  freie Ordner), mit Aktenzeichen; „Ordner anlegen“ mit einem Bearbeitungsrecht.
- ``AkteView``: eine Akte mit ihren Dokumenten (Dokumentart, Status, Vertraulichkeit, Führungsstatus, „Im DMS
  öffnen“), Angaben zur Akte, Dokument ablegen (Gremienakte, Ordner) und Einordnen je Dokument, Übergaben an das DMS
  und „An das DMS übergeben“ (Paket 5b).
- ``AussonderungView``: Aussonderungspaket einer Akte als xdomea-Nachricht 0503 (ZIP) zum Herunterladen.
- ``AktenplanView``: Einstellungen › Ablage und DMS › Aktenplan mit Zuordnungsregeln.
- ``AblageEinstellungenView``: Einstellungen › Ablage und DMS › DMS-Anbindung (Zielsystem, Zeitpunkte, Löschfrist,
  Anbindung des Ausgangsadapters mit „Verbindung prüfen“, letzte Übergaben). Das Kennwort erscheint nie.

Die Views lesen nur Formulare; jede Änderung ist ein Befehl aus ``apps.session.befehle.ablage`` (Rechte, Prüfung und
Prüfprotokoll beim Befehl).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any, cast

from django.contrib import messages
from django.core.paginator import Paginator
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.accounts.oidc import bindings, catalog, selectors
from apps.common.feldverschluesselung import sortiert

from .. import audit
from ..ablage import akten, einstellungen, fuehrung, uebergabe
from ..befehle import ablage as befehle
from ..befehle import anlagen as anlagen_befehle
from ..befehle import ausfuehren
from ..befehle import dms as dms_befehle
from ..models import (
    ABLAGE_STATUS,
    AKTE_GREMIUM,
    AKTE_ORDNER,
    AKTE_SITZUNG,
    AKTE_VORGANG,
    AKTENARTEN,
    AUSSONDERUNG,
    DOKUMENTARTEN,
    VORLAGENARTEN,
    ZEITPUNKTE_BESCHLUSS,
    ZEITPUNKTE_NIEDERSCHRIFT,
    ZEITPUNKTE_SITZUNG,
    ZEITPUNKTE_VORLAGE,
    ZIELSYSTEME,
    SessionAblageUebergabe,
    SessionAkte,
    SessionAktenplanRegel,
    SessionOrganization,
    SessionTenant,
)
from ..permissions import LISTE, SessionViewMixin
from .files import _mit_datei

SEHEN = ["view_papers", "view_meetings"]
#: Aktenarten in der Mehrzahl für Filter und Sätze
ARTEN_MEHRZAHL: dict[str, str] = {
    AKTE_VORGANG: "Vorgangsakten",
    AKTE_SITZUNG: "Sitzungsakten",
    AKTE_GREMIUM: "Gremienakten",
    AKTE_ORDNER: "Ordner",
}
FUEHRUNG_TEXT: dict[str, str] = {
    "mandari": "",
    "uebergabe": "Übergabe an das DMS läuft",
    "dms": "Original im DMS",
}
#: Übergaben auf der Akte und in den Einstellungen
UEBERGABEN_LISTE = 10
#: Angaben der Anbindung im Formular → Schlüssel in ihren Einstellungen (wie ``befehle.dms.EINSTELLUNG``)
ANBINDUNG_FELDER = dms_befehle.EINSTELLUNG
AUSSONDERUNG_UNLESBAR = (
    "Das Aussonderungspaket wurde nicht erstellt: Der Inhalt eines Dokuments ist gerade nicht lesbar. "
    "Bitte später erneut versuchen; besteht der Fehler weiter, das Dokument prüfen lassen."
)


def _zahl_oder_leer(roh: Any) -> Any:
    """Zahl aus dem Formular, leer als ``None``; anderes geht an den Befehl, dessen Vertrag es ablehnt."""
    text = str(roh or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return text


def _melden(request: HttpRequest, ergebnis: Any, erfolg: str) -> bool:
    if ergebnis.ok:
        messages.success(request, erfolg)
        return True
    messages.error(request, ergebnis.meldung)
    return False


class _AblageMixin(SessionViewMixin):
    @property
    def tenant(self) -> SessionTenant:
        return cast(SessionTenant, self.session_tenant)

    def darf_bearbeiten(self, art: str) -> bool:
        noetig = befehle.AKTEN_RECHTE.get(art, befehle.BEARBEITEN)
        return bool(set(noetig) & set(self.session_permissions))


class AblageView(_AblageMixin, TemplateView):
    """Alle sichtbaren Akten, neueste zuerst, nach Art gefiltert; Ordner anlegen."""

    template_name = "session/neu/ablage.html"
    permission_required = SEHEN
    im_bereich = LISTE
    permission_require_all = False
    paginate_by = 30

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        art = str(self.request.GET.get("art", ""))
        if art not in ARTEN_MEHRZAHL:
            art = ""
        auswahl = akten.sichtbare_akten(self.tenant, self.session_permissions).order_by("-created_at", "id")
        if art:
            auswahl = auswahl.filter(art=art)
        seite = Paginator(auswahl, self.paginate_by).get_page(self.request.GET.get("page"))
        regelwerk = akten.Regelwerk.laden(self.tenant)
        context.update(
            {
                "akten": [
                    {
                        "akte": akte,
                        "titel": akten.titel(akte),
                        "aktenzeichen": regelwerk.aktenzeichen(akte),
                        "art_text": akte.get_art_display(),
                    }
                    for akte in seite.object_list
                ],
                "page_obj": seite,
                "paginator": seite.paginator,
                "art": art,
                "arten": list(ARTEN_MEHRZAHL.items()),
                "einstellung": einstellungen.eingerichtet(self.tenant),
                "darf_ordner_anlegen": self.darf_bearbeiten(AKTE_ORDNER),
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        titel = str(request.POST.get("titel", "")).strip()
        ergebnis = ausfuehren(request, befehle.AKTE_ANLEGEN, {"titel": titel})
        quittung = ergebnis.quittung
        if _melden(request, ergebnis, f"Ordner „{titel}“ angelegt.") and quittung and quittung.aggregate_id:
            return redirect("session:ablage_akte", tenant_slug=self.tenant.slug, akte_id=quittung.aggregate_id)
        return redirect("session:ablage", tenant_slug=self.tenant.slug)


class AkteView(_AblageMixin, TemplateView):
    """Eine Akte mit Dokumenten, Angaben und den Formularen zum Ablegen und Einordnen."""

    template_name = "session/neu/ablage_akte.html"
    permission_required = SEHEN
    im_bereich = LISTE
    permission_require_all = False

    def akte(self) -> SessionAkte:
        kennung = self.kwargs["akte_id"]  # Adresse mit <uuid:akte_id>
        akte = akten.sichtbare_akten(self.tenant, self.session_permissions).filter(pk=kennung).first()
        if akte is None:
            raise Http404("Akte nicht gefunden")
        return akte

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        akte = self.akte()
        rechte = self.session_permissions
        regelwerk = akten.Regelwerk.laden(self.tenant)
        eintrag = regelwerk.eintrag(akte)
        dokumente = [
            {
                "datei": datei,
                "dokumentart": akten.dokumentart(datei),
                "dokumentart_text": akten.dokumentart_text(datei),
                "status": akten.status(datei),
                "stufe": akten.vertraulichkeit(datei),
                "fuehrung_text": FUEHRUNG_TEXT.get(datei.fuehrung, ""),
                "dms_link": akten.dms_link(datei),
                "schreibgeschuetzt": fuehrung.schreibgeschuetzt(datei),
                "abgelegt": akten.ist_abgelegt(datei),
                "aufbewahrung": regelwerk.aufbewahrung(akte, datei),
                "darf_bearbeiten": anlagen_befehle.darf_bearbeiten(datei, rechte),
            }
            for datei in akten.dokumente(akte, rechte)
        ]
        ablage = akte.art in befehle.ABLAGE_AKTEN
        einstellung = einstellungen.eingerichtet(self.tenant)
        laufend = uebergabe.laufende([akte.pk]).get(akte.pk)
        darf_bearbeiten = self.darf_bearbeiten(akte.art)
        context.update(
            {
                "akte": akte,
                "titel": akten.titel(akte),
                "eintrag": eintrag,
                "von_hand": bool(akte.aktenplan_id),
                "nach_regel": None if akte.aktenplan_id else eintrag,
                "aufbewahrung": regelwerk.aufbewahrung(akte),
                "dokumente": dokumente,
                "darf_bearbeiten": darf_bearbeiten,
                "ablage_akte": ablage,
                # Aktive Einträge und der von Hand zugeordnete, auch wenn er inzwischen inaktiv ist: sonst ginge die
                # Zuordnung beim nächsten Speichern von Titel oder Frist stillschweigend verloren
                "eintraege": akten.aktenplan(self.tenant, nur_aktive=True, auch=akte.aktenplan_id),
                "ziele": _ablageziele(self.tenant, rechte) if ablage else [],
                "dokumentarten": DOKUMENTARTEN,
                "status_wahl": ABLAGE_STATUS,
                "bezug": _bezug(akte, self.tenant.slug),
                "einstellung": einstellung,
                # Übergaben an das DMS (Paket 5b): Protokoll, „An das DMS übergeben“, Aussonderungspaket
                "uebergaben": _uebergaben(uebergabe.protokoll(self.tenant, akte=akte)[:UEBERGABEN_LISTE], {akte.pk}),
                "uebergabe_laeuft": laufend is not None,
                "darf_uebergeben": darf_bearbeiten and laufend is None and uebergabe.bereit(einstellung),
                "darf_aussondern": "manage_settings" in rechte and len(dokumente) == akten.alle_dokumente(akte).count(),
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        akte = self.akte()
        zurueck = redirect("session:ablage_akte", tenant_slug=self.tenant.slug, akte_id=akte.pk)
        aktion = str(request.POST.get("aktion", ""))
        if aktion == "akte":
            inhalt: dict[str, Any] = {
                "record": str(akte.pk),
                "file_plan": str(request.POST.get("file_plan", "")).strip() or None,
                "aufbewahrung_jahre": _zahl_oder_leer(request.POST.get("aufbewahrung_jahre")),
            }
            if akte.art == AKTE_ORDNER:
                inhalt["titel"] = str(request.POST.get("titel", "")).strip()
            _melden(request, ausfuehren(request, befehle.AKTE_AENDERN, inhalt), "Angaben zur Akte gespeichert.")
        elif aktion == "ablegen":
            datei = request.FILES.get("datei")
            if datei is None:
                messages.error(request, "Bitte eine Datei wählen.")
                return zurueck
            inhalt = {
                "record": str(akte.pk),
                "dokumentart": str(request.POST.get("dokumentart", "")),
                "vertraulichkeit": befehle.OEFFENTLICH
                if request.POST.get("oeffentlich") == "on"
                else "nichtoeffentlich",
            }
            ergebnis = _mit_datei(request, befehle.ABLEGEN, inhalt, datei)
            _melden(request, ergebnis, f"„{datei.name}“ abgelegt.")
        elif aktion == "einordnen":
            inhalt = {
                "file": str(request.POST.get("file", "")),
                "dokumentart": str(request.POST.get("dokumentart", "")),
                "ablage_status": str(request.POST.get("ablage_status", "")),
                "aufbewahrung_jahre": _zahl_oder_leer(request.POST.get("aufbewahrung_jahre")),
            }
            ziel = str(request.POST.get("record", "")).strip()
            if ziel and ziel != str(akte.pk):
                inhalt["record"] = ziel
            _melden(request, ausfuehren(request, befehle.EINORDNEN, inhalt), "Dokument eingeordnet.")
        elif aktion == "loeschen":
            ergebnis = ausfuehren(request, befehle.AKTE_LOESCHEN, {"record": str(akte.pk)})
            if _melden(request, ergebnis, "Ordner gelöscht."):
                return redirect("session:ablage", tenant_slug=self.tenant.slug)
        elif aktion == "uebergeben":
            ergebnis = ausfuehren(request, dms_befehle.UEBERGEBEN, {"record": str(akte.pk)})
            _melden(
                request,
                ergebnis,
                "Die Dokumente gehen an das DMS. Bis zur Rückmeldung sind sie in mandari schreibgeschützt.",
            )
        else:
            messages.error(request, "Unbekannte Aktion.")
        return zurueck


class AussonderungView(_AblageMixin, View):
    """
    Aussonderungspaket einer Akte für das Archiv: xdomea-Nachricht 0503 (Fassung 4.0.0) mit allen Dokumenten als ZIP.

    Recht „Einstellungen verwalten“, und die Person muss jedes Dokument der Akte sehen dürfen (das Paket enthält auch
    die nichtöffentlichen); das Paket entsteht aus genau den geprüften Dokumenten. Der Abruf steht immer im
    Prüfprotokoll, scheitert der Eintrag, gibt es kein Paket. Ist ein gespeicherter Inhalt nicht lesbar, gibt es
    ebenfalls keins, sondern eine Meldung. Die Akte bleibt unverändert; Bewertung und Löschung nach der Übernahme durch
    das Archiv sind Folgepunkte.
    """

    permission_required = "manage_settings"
    http_method_names = ["get"]

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        from hub.adapters.dms import xdomea_paket

        akte = akten.sichtbare_akten(self.tenant, self.session_permissions).filter(pk=self.kwargs["akte_id"]).first()
        if akte is None:
            raise Http404("Akte nicht gefunden")
        sichtbar = set(akten.dokumente(akte, self.session_permissions).values_list("pk", flat=True))
        if sichtbar != set(akten.alle_dokumente(akte).values_list("pk", flat=True)):
            raise Http404("Akte nicht gefunden")
        try:
            kopf, dokumente, geloescht = uebergabe.aussonderung(akte, nur=sichtbar)
        except uebergabe.AussonderungError:
            messages.error(request, AUSSONDERUNG_UNLESBAR)
            return redirect("session:ablage_akte", tenant_slug=self.tenant.slug, akte_id=akte.pk)
        paket = xdomea_paket.aussonderung_0503(kopf, dokumente, prozess=str(uuid.uuid4()), zeitpunkt=timezone.now())
        # Verbindlich wie beim Dateiabruf (views/files.py): ohne Eintrag im Prüfprotokoll kein Paket
        audit.log_event(
            "download",
            akte,
            tenant=self.tenant,
            user=self.session_user,
            request=request,
            changes={
                "dokument": "Aussonderungspaket (xdomea 0503)",
                "dokumente": len(dokumente),
                **({"ohne_inhalt": geloescht} if geloescht else {}),
            },
            object_repr=audit.read_reference(akte),
        )
        antwort = HttpResponse(paket.inhalt, content_type="application/zip")
        antwort["Content-Disposition"] = f'attachment; filename="{paket.name}"'
        return antwort


def _uebergaben(auswahl: Iterable[SessionAblageUebergabe], sichtbar: set[Any]) -> list[dict[str, Any]]:
    """Übergaben für Listen; den Titel einer Akte nennt die Liste nur, wenn die Person die Akte sehen darf."""
    return [
        {
            "zeit": eintrag.created_at,
            "akte_id": eintrag.akte_id if eintrag.akte_id in sichtbar else None,
            "titel": akten.titel(eintrag.akte) if eintrag.akte_id in sichtbar else "",
            "ziel": eintrag.get_ziel_display(),
            "anlass": eintrag.get_anlass_display(),
            "status": eintrag.status,
            "status_text": eintrag.get_status_display(),
            "grund": uebergabe.grund(eintrag.fehlercode) if eintrag.status == eintrag.ABGELEHNT else "",
            "dokumente": len(eintrag.dokumente),
        }
        for eintrag in auswahl
    ]


def _ablageziele(tenant: SessionTenant, rechte: Any) -> list[dict[str, Any]]:
    """Gremienakten und Ordner als Ziel zum Verschieben, nach Titel."""
    ziele = akten.sichtbare_akten(tenant, rechte).filter(art__in=befehle.ABLAGE_AKTEN)
    return sorted(({"akte": a, "titel": akten.titel(a)} for a in ziele), key=lambda z: z["titel"].lower())


def _bezug(akte: SessionAkte, slug: str) -> tuple[str, str] | None:
    """(Beschriftung, Adresse) des Objekts, zu dem die Akte gehört; Ordner haben keins."""
    if akte.art == AKTE_VORGANG and akte.paper_id:
        return "Zur Vorlage", reverse("session:paper_detail", kwargs={"tenant_slug": slug, "paper_id": akte.paper_id})
    if akte.art == AKTE_SITZUNG and akte.meeting_id:
        adresse = reverse("session:meeting_detail", kwargs={"tenant_slug": slug, "meeting_id": akte.meeting_id})
        return "Zur Sitzung", adresse
    if akte.art == AKTE_GREMIUM and akte.organization_id:
        kwargs = {"tenant_slug": slug, "organization_id": akte.organization_id}
        return "Zum Gremium", reverse("session:organization_detail", kwargs=kwargs)
    return None


class AktenplanView(_AblageMixin, TemplateView):
    """Einstellungen › Ablage und DMS › Aktenplan: Einträge mit Zuordnungsregeln."""

    template_name = "session/neu/einstellungen/aktenplan.html"
    permission_required = "manage_settings"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        eintraege = akten.aktenplan(self.tenant)
        regeln: dict[Any, list[SessionAktenplanRegel]] = {}
        for regel in SessionAktenplanRegel.objects.filter(tenant=self.tenant).select_related("organization"):
            regeln.setdefault(regel.eintrag_id, []).append(regel)
        context.update(
            {
                "eintraege": [{"eintrag": e, "regeln": regeln.get(e.pk, [])} for e in eintraege],
                "aktenarten": AKTENARTEN[:3],
                "vorlagenarten": VORLAGENARTEN,
                "aussonderung_wahl": AUSSONDERUNG,
                "gremien": sortiert(SessionOrganization.objects.filter(tenant=self.tenant, is_active=True), "name"),
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        aktion = str(request.POST.get("aktion", ""))
        post = request.POST
        if aktion in ("anlegen", "aendern"):
            inhalt: dict[str, Any] = {
                "kennzeichen": str(post.get("kennzeichen", "")).strip(),
                "titel": str(post.get("titel", "")).strip(),
                "aufbewahrung_jahre": _zahl_oder_leer(post.get("aufbewahrung_jahre")),
                "aussonderung": str(post.get("aussonderung", "bewerten")),
            }
            if aktion == "aendern":
                inhalt["is_active"] = post.get("is_active") == "on"
            if aktion == "anlegen":
                ergebnis = ausfuehren(request, befehle.PLAN_ANLEGEN, inhalt)
                _melden(request, ergebnis, f"Eintrag {inhalt['kennzeichen']} angelegt.")
            else:
                inhalt["file_plan"] = str(post.get("file_plan", ""))
                ergebnis = ausfuehren(request, befehle.PLAN_AENDERN, inhalt)
                _melden(request, ergebnis, f"Eintrag {inhalt['kennzeichen']} gespeichert.")
        elif aktion == "loeschen":
            ergebnis = ausfuehren(request, befehle.PLAN_LOESCHEN, {"file_plan": str(post.get("file_plan", ""))})
            _melden(request, ergebnis, "Eintrag gelöscht.")
        elif aktion == "regel":
            inhalt = {
                "file_plan": str(post.get("file_plan", "")),
                "aktenart": str(post.get("aktenart", "")),
                "paper_type": str(post.get("paper_type", "")),
                "organization": str(post.get("organization", "")).strip() or None,
            }
            _melden(request, ausfuehren(request, befehle.REGEL_ANLEGEN, inhalt), "Regel angelegt.")
        elif aktion == "regel_loeschen":
            inhalt = {"file_plan_rule": str(post.get("file_plan_rule", ""))}
            _melden(request, ausfuehren(request, befehle.REGEL_LOESCHEN, inhalt), "Regel gelöscht.")
        else:
            messages.error(request, "Unbekannte Aktion.")
        return redirect("session:settings_aktenplan", tenant_slug=self.tenant.slug)


class AblageEinstellungenView(_AblageMixin, TemplateView):
    """
    Einstellungen › Ablage und DMS › DMS-Anbindung: Zielsystem, Zeitpunkte der Übergabe, Löschfrist der Kopie; liefert
    mandari selbst, die Anbindung des Ausgangsadapters (Adresse, Zielordner, Zugang) mit „Verbindung prüfen“ und die
    letzten Übergaben. Formulare mit ``aktion=fachregeln|anbindung|pruefen``.
    """

    template_name = "session/neu/einstellungen/dms.html"
    permission_required = "einstellung.schnittstellen_verwalten"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        from hub.adapters import anbindungen, verbindung

        context: dict[str, Any] = cast(Any, super()).get_context_data(**kwargs)
        einstellung = einstellungen.fuer_mandant(self.tenant)
        ziel = einstellung.ziel if einstellung else ""
        name = einstellungen.ADAPTER.get(ziel)
        anbindung = anbindungen.holen(uebergabe.mandant_ref(self.tenant.pk), name) if name else None
        ansicht = anbindungen.ansicht(anbindung)
        werte = {feld: ansicht["einstellungen"].get(schluessel, "") for feld, schluessel in ANBINDUNG_FELDER.items()}
        liste = list(uebergabe.protokoll(self.tenant)[:UEBERGABEN_LISTE])
        sichtbar = set(
            akten.sichtbare_akten(self.tenant, self.session_permissions)
            .filter(pk__in=[eintrag.akte_id for eintrag in liste])
            .values_list("pk", flat=True)
        )
        context.update(
            {
                "einstellung": einstellung,
                "ziel": ziel,
                "zielsysteme": ZIELSYSTEME,
                "zeitpunkte": [
                    (feld, text, wahl, getattr(einstellung, feld) if einstellung else standard)
                    for feld, text, wahl, standard in (
                        ("zeitpunkt_vorlage", "Vorlagen mit Anlagen", ZEITPUNKTE_VORLAGE, "freigabe"),
                        ("zeitpunkt_niederschrift", "Niederschriften", ZEITPUNKTE_NIEDERSCHRIFT, "genehmigung"),
                        ("zeitpunkt_beschluss", "Beschlussauszüge", ZEITPUNKTE_BESCHLUSS, "beschluss"),
                        ("zeitpunkt_sitzung", "Einladung und Sitzungsanlagen", ZEITPUNKTE_SITZUNG, "genehmigung"),
                    )
                ],
                "dienstkonten": selectors.bound_services(
                    bindings.compose(bindings.TENANT, str(self.tenant.pk)), catalog.ABLAGE_LESEN
                ),
                "scope": catalog.ABLAGE_LESEN,
                "adresse": self.request.build_absolute_uri(f"/api/mandari/v1/ablage/{self.tenant.slug}/"),
                # Anbindung des Ausgangsadapters (Paket 5b); vom Zugang nur, ob ein Kennwort hinterlegt ist
                "liefert": name is not None,
                "anbindung": ansicht,
                "werte": {"base_url": ansicht["adresse"], **werte},
                "kennwort_hinterlegt": "passwort" in ansicht["zugang_belegt"],
                "geprueft_am": anbindung.geprueft_am if anbindung is not None else None,
                "pruefergebnis": uebergabe.grund(ansicht["pruefergebnis"]) if ansicht.get("pruefergebnis") else "",
                "pruefung_ok": ansicht.get("pruefergebnis") == "ok",
                "freigegebene_hosts": sorted(verbindung.erlaubte_hosts()),
                "uebergaben": _uebergaben(liste, sichtbar),
            }
        )
        return context

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        aktion = str(request.POST.get("aktion", "fachregeln"))
        if aktion == "anbindung":
            self._anbindung(request)
        elif aktion == "pruefen":
            self._pruefen(request)
        else:
            self._fachregeln(request)
        return redirect("session:settings_dms", tenant_slug=self.tenant.slug)

    def _fachregeln(self, request: HttpRequest) -> None:
        post = request.POST
        inhalt: dict[str, Any] = {
            "ziel": str(post.get("ziel", "")),
            "zeitpunkt_vorlage": str(post.get("zeitpunkt_vorlage", "freigabe")),
            "zeitpunkt_niederschrift": str(post.get("zeitpunkt_niederschrift", "genehmigung")),
            "zeitpunkt_beschluss": str(post.get("zeitpunkt_beschluss", "beschluss")),
            "zeitpunkt_sitzung": str(post.get("zeitpunkt_sitzung", "genehmigung")),
            "kopie_loeschen_monate": _zahl_oder_leer(post.get("kopie_loeschen_monate")),
        }
        _melden(
            request, ausfuehren(request, befehle.ABLAGE_EINSTELLEN, inhalt), "Einstellungen der Ablage gespeichert."
        )

    def _anbindung(self, request: HttpRequest) -> None:
        post = request.POST
        inhalt: dict[str, Any] = {
            "enabled": post.get("enabled") == "on",
            "base_url": str(post.get("base_url", "")).strip(),
        }
        for feld in ANBINDUNG_FELDER:
            inhalt[feld] = str(post.get(feld, "")).strip()
        kennwort = str(post.get("password", ""))  # zeichengenau; leer lässt das gespeicherte stehen
        if kennwort:
            inhalt["password"] = kennwort
        _melden(
            request, ausfuehren(request, dms_befehle.EINRICHTEN, inhalt), "Die Anbindung an das DMS ist gespeichert."
        )

    def _pruefen(self, request: HttpRequest) -> None:
        ergebnis = ausfuehren(request, dms_befehle.PRUEFEN, {})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return
        code = str(ergebnis.quittung.data["ergebnis"])
        if code == "ok":
            messages.success(request, uebergabe.grund(code))
        else:
            messages.error(request, uebergabe.grund(code))
