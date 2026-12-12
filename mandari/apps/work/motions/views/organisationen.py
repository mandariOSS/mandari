# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente und Ordner mit anderen Organisationen teilen (Issue #582, ``docs/adr/20261203-freigabe-an-organisationen.md``).

- ``TeilenMitOrganisationenView``: Freigaben eines Dokuments oder Ordners an andere Organisationen (Eigentümerin):
  Organisation derselben Partei suchen oder über den Kurznamen benennen, wahlweise nur eine Person dort (E-Mail-Adresse)
  oder eine Koalition der eigenen Organisation, teilen, Stufe ändern, entziehen.
- ``MitUnsGeteiltView``: „Mit uns geteilt“ (eingehend, zum Lesen und Entfernen), „Von uns geteilt“ (ausgehend) und
  „Koalitionen“ (gründen, einladen, beitreten, umbenennen, austreten; Befehle ``work.coalition.*``).
- ``GeteiltesDokumentView``, ``GeteiltesDokumentExportView``, ``GeteilterAnhangView``: ein Dokument einer anderen
  Organisation im eigenen Arbeitsbereich lesen, exportieren und Anhänge laden. Ohne wirksame Freigabe 404.

Schreibwege nur über die Befehle ``work.organization_share.*`` und ``work.coalition.*``; die Seiten lesen Formulare und
zeigen Ergebnisse.
"""

from __future__ import annotations

from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.http.response import HttpResponseBase
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import content_disposition_header
from django.views.generic import TemplateView, View

from apps.common.feldverschluesselung import sortiert
from apps.common.mixins import WorkViewMixin
from apps.work import echtzeit
from apps.work.befehle import ausfuehren
from apps.work.rahmen import NeueVorlageMixin

from .. import organisationsfreigaben as dienst
from ..models import DocumentFolder, Motion, MotionDocument, OrganizationShare, external_reader
from ._helpers import _get_org_folder_or_404

#: Aktionen der Formulare
ANLEGEN = "anlegen"
STUFE = "stufe"
ENTZIEHEN = "entziehen"
ENTFERNEN = "entfernen"
#: Aktionen im Reiter „Koalitionen“ und die Befehle dazu
KOALITION_AKTIONEN = {
    "koalition_gruenden": ("work.coalition.create", "Koalition gegründet."),
    "koalition_einladen": ("work.coalition.invite", "Eingeladen. Die Organisation gehört nach ihrem Beitritt dazu."),
    "koalition_beitreten": ("work.coalition.accept", "Beigetreten."),
    "koalition_austreten": ("work.coalition.leave", "Ausgetreten."),
    "koalition_ablehnen": ("work.coalition.leave", "Einladung abgelehnt."),
    "koalition_umbenennen": ("work.coalition.rename", "Umbenannt."),
}
#: Austreten und Ablehnen sind derselbe Befehl; ``action`` nennt ihm, was das Formular meinte
KOALITION_ERWARTET = {"koalition_austreten": "leave", "koalition_ablehnen": "decline"}

#: Stufen im Teilen-Dialog mit Erklärung (Teil 2 von #582)
STUFEN_ERKLAERT = (
    ("view", "Lesen", "Text, Anhänge und Export, soweit Herunterladen erlaubt ist."),
    ("comment", "Kommentieren", "dazu Kommentare und Änderungsvorschläge."),
    ("edit", "Bearbeiten", "dazu Titel und Text ändern, auch gemeinsam im Editor."),
)

#: Vorgaben des Formulars „Organisation hinzufügen“ (``TeilenMitOrganisationenView``)
FORMULAR_LEER: dict[str, Any] = {
    "organization": "",
    "short_name": "",
    "person": "",
    "coalition": "",
    "party": "",
    "level": "view",
    "expires_on": "",
    "allow_download": True,
    "make_shared": False,
}

#: Art eines Downloads im Prüfprotokoll der Eigentümerin
DOWNLOAD_EXPORT = "Export"
DOWNLOAD_ANHANG = "Anhang"


def _kommentare_e2e(organization: Any) -> bool:
    from apps.work.e2e.dienste import ist_aktiv

    return bool(ist_aktiv(organization))


def _partei_angaben(organization: Any, membership: Any) -> dict[str, Any]:
    """
    Auswahl „An die ganze Partei“ (Issue #1820): die Parteien, an die geteilt werden kann (bestätigte Partei und
    übergeordnete), nur für Mitglieder, die die Freigaben der Organisation verwalten. Ist die Partei gesetzt, aber
    nicht bestätigt, sehen diese stattdessen einen Hinweis.
    """
    if not dienst.verwaltet(membership):
        return {"parteien": [], "partei_unbestaetigt": False}
    parteien = dienst.parteien_zum_teilen(organization)
    return {"parteien": parteien, "partei_unbestaetigt": not parteien and bool(organization.party_group_id)}


def _meldung(request: Any, ergebnis: Any, erfolg: str) -> None:
    if ergebnis.ok:
        messages.success(request, erfolg)
    else:
        messages.error(request, ergebnis.meldung)


# =============================================================================
# Eigentümerin: Dokument oder Ordner teilen
# =============================================================================


class TeilenMitOrganisationenView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Freigaben eines Dokuments oder Ordners an andere Organisationen ansehen, anlegen und entziehen."""

    template_name = "work/motions/organisationen_teilen.html"
    neue_vorlage = "work/motions/neu/organisationen_teilen.html"
    permission_required = "motions.share"

    def _ziel(self) -> tuple[Motion | None, DocumentFolder | None]:
        from apps.work.befehle.antrag_freigaben import ordner_verwalten_erlaubt

        ansicht: Any = self
        if "motion_id" in self.kwargs:
            motion = get_object_or_404(Motion, id=self.kwargs["motion_id"], organization=ansicht.organization)
            if motion.access_level(ansicht.membership, status_lock=False) == "none":
                raise Http404("Dokument nicht gefunden")
            if motion.status == "deleted" or not motion.can_share(ansicht.membership):
                raise PermissionDenied("Keine Berechtigung, dieses Dokument zu teilen.")
            return motion, None
        finden: Any = _get_org_folder_or_404
        folder: DocumentFolder = finden(ansicht.organization, self.kwargs["folder_id"], ansicht.membership)
        # Entziehen bleibt auch ohne „Anträge anzeigen“ möglich; neu teilen nicht (``darf_hinzufuegen``, Befehl)
        if folder.is_sworn_in_only() or not ordner_verwalten_erlaubt(ansicht.membership, folder):
            raise PermissionDenied("Keine Berechtigung, diesen Ordner zu teilen.")
        return None, folder

    def _adresse(self) -> str:
        ansicht: Any = self
        slug = str(ansicht.organization.slug)
        if "motion_id" in self.kwargs:
            return reverse(
                "work:document_organisationen", kwargs={"org_slug": slug, "motion_id": self.kwargs["motion_id"]}
            )
        return reverse("work:folder_organisationen", kwargs={"org_slug": slug, "folder_id": self.kwargs["folder_id"]})

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        oben: Any = super()
        context: dict[str, Any] = oben.get_context_data(**kwargs)
        ansicht: Any = self
        motion, folder = self._ziel()
        # Nach einer Ablehnung kommt die Suche mit dem Formular (verborgenes Feld), damit die Treffer bleiben
        suche = (self.request.GET.get("q") or self.request.POST.get("q") or "").strip()[:100]
        context.setdefault("formular", FORMULAR_LEER)
        context.setdefault("formular_gesendet", False)
        context.update(
            {
                "active_nav": "documents",
                "ziel_dokument": motion,
                "ziel_ordner": folder,
                "ziel_titel": motion.title if motion else (folder.name if folder else ""),
                "freigaben": dienst.ausgehende(ansicht.organization, motion=motion, folder=folder),
                "suche": suche,
                # Wie der Befehl: Einen Ordner teilt (und stuft) nur, wer „Anträge anzeigen“ hat; entziehen darf, wer
                # den Ordner verwaltet
                "darf_hinzufuegen": motion is not None or ansicht.membership.has_permission("motions.view"),
                "treffer": dienst.verzeichnis(ansicht.organization, suche) if suche else [],
                "suche_zu_kurz": bool(suche) and len(suche) < dienst.SUCHE_MINDESTENS,
                "mit_partei": bool(dienst.partei_wurzeln(ansicht.organization)),
                "heute": timezone.localdate().isoformat(),
                "stufen": OrganizationShare.LEVEL_CHOICES,
                "stufen_erklaert": STUFEN_ERKLAERT,
                # Koalitionen, denen die eigene Organisation angehört (als Empfängerin wählbar)
                "koalitionen": dienst.koalitionen(ansicht.organization),
                # Die ganze Partei (Issue #1820): nur mit bestätigter Partei und für die Verwaltung der Freigaben
                **_partei_angaben(ansicht.organization, ansicht.membership),
                # Kommentare von außen sind dann nicht Ende-zu-Ende verschlüsselt (Hinweis im Dialog)
                "kommentare_e2e": _kommentare_e2e(ansicht.organization),
                "zurueck": (
                    reverse(
                        "work:document_editor", kwargs={"org_slug": ansicht.organization.slug, "motion_id": motion.id}
                    )
                    if motion
                    else reverse("work:documents", kwargs={"org_slug": ansicht.organization.slug})
                    + f"?ordner={folder.id if folder else ''}"
                ),
                "adresse": self._adresse(),
            }
        )
        return context

    def post(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        from apps.work.befehle.organisationsfreigaben import ANLEGEN as BEFEHL_ANLEGEN
        from apps.work.befehle.organisationsfreigaben import ENTZIEHEN as BEFEHL_ENTZIEHEN

        motion, folder = self._ziel()
        aktion = request.POST.get("aktion")
        ansicht: Any = self
        ziel_inhalt: dict[str, Any] = (
            {"document": str(motion.id)} if motion else {"folder": str(folder.id if folder else "")}
        )
        if aktion == STUFE:
            # Stufe einer bestehenden Freigabe ändern: derselbe Befehl wie beim Teilen, Empfängerin über ihren Kurznamen
            freigabe = next(
                (
                    f
                    for f in dienst.ausgehende(ansicht.organization, motion=motion, folder=folder)
                    if str(f.id) == request.POST.get("share", "")
                ),
                None,
            )
            if freigabe is None:
                messages.error(request, "Die Freigabe ist nicht bekannt.")
                return redirect(self._adresse())
            # Über die Kennung: ohne Empfänger zu nennen, also auch ohne erneute Suche nach einer Person
            ergebnis = ausfuehren(
                request,
                BEFEHL_ANLEGEN,
                {**ziel_inhalt, "share": str(freigabe.id), "level": request.POST.get("level", "")},
            )
            _meldung(request, ergebnis, "Stufe geändert.")
            return redirect(self._adresse())
        if aktion == ENTZIEHEN:
            ergebnis = ausfuehren(request, BEFEHL_ENTZIEHEN, {"share": request.POST.get("share", "")})
            _meldung(request, ergebnis, "Freigabe entzogen.")
            return redirect(self._adresse())
        if aktion != ANLEGEN:
            return redirect(self._adresse())
        return self._anlegen(request, motion, ziel_inhalt)

    def _anlegen(self, request: Any, motion: Motion | None, ziel_inhalt: dict[str, Any]) -> HttpResponse:
        """
        Formular „Organisation hinzufügen“ an ``work.organization_share.create``. Lehnt die Seite oder der Befehl ab,
        zeigt sie das Formular mit den Eingaben wieder (statt sie zu verwerfen), samt Suche.
        """
        from apps.work.befehle.organisationsfreigaben import ANLEGEN as BEFEHL_ANLEGEN
        from apps.work.befehle.organisationsfreigaben import (
            KOALITION_ODER_ORGANISATION,
            PARTEI_ODER_ANDERE,
            PERSON_LEER,
        )

        post = request.POST
        formular = {
            "organization": post.get("organization", ""),
            "short_name": post.get("short_name", "").strip(),
            "person": post.get("person", ""),
            "coalition": post.get("coalition", ""),
            "party": post.get("party", ""),
            "level": post.get("level") or "view",
            "expires_on": post.get("expires_on", ""),
            "allow_download": post.get("allow_download") == "1",
            "make_shared": post.get("make_shared") == "1",
        }

        def abgelehnt(meldung: str) -> HttpResponse:
            messages.error(request, meldung)
            antwort: HttpResponse = self.render_to_response(
                self.get_context_data(formular=formular, formular_gesendet=True)
            )
            return antwort

        inhalt: dict[str, Any] = {**ziel_inhalt, "level": formular["level"]}
        # Keine Angabe stillschweigend verwerfen: Koalition und Organisation bzw. Person zugleich ist widersprüchlich
        # (sonst erhielte eine ganze Koalition, was für eine Person gedacht war). Die Seite lehnt es ab, der Befehl
        # ebenso. Treffer der Suche gehen wie bisher dem Kurznamen vor.
        if formular["party"]:
            andere = formular["organization"] or formular["short_name"] or formular["coalition"]
            if andere or formular["person"].strip():
                return abgelehnt(PARTEI_ODER_ANDERE)
            inhalt["party"] = formular["party"]
        if formular["coalition"]:
            if formular["organization"] or formular["short_name"] or formular["person"].strip():
                return abgelehnt(KOALITION_ODER_ORGANISATION)
            inhalt["coalition"] = formular["coalition"]
        if formular["organization"]:
            inhalt["organization"] = formular["organization"]
        elif formular["short_name"]:
            inhalt["short_name"] = formular["short_name"]
        # Ein ausgefülltes Personenfeld, das nach dem Kürzen leer ist (nur Leerzeichen), ist ein Fehler wie beim Befehl:
        # Gemeint war eine Person, nie die ganze Organisation. Fehlt das Feld oder ist es ganz leer, gilt die
        # Organisation.
        if formular["person"]:
            if not formular["person"].strip():
                return abgelehnt(PERSON_LEER)
            inhalt["person"] = formular["person"].strip()
        # Leer heißt ohne Ablauf; so lässt sich eine abgelaufene Freigabe durch erneutes Teilen wieder öffnen
        inhalt["expires_on"] = formular["expires_on"] or None
        inhalt["allow_download"] = formular["allow_download"]
        if motion is not None and formular["make_shared"]:
            inhalt["make_shared"] = True
        ergebnis = ausfuehren(request, BEFEHL_ANLEGEN, inhalt)
        if not ergebnis.ok:
            return abgelehnt(ergebnis.meldung)
        messages.success(
            request,
            "Geteilt. Die Organisationen der Partei finden es unter „Mit uns geteilt“."
            if formular["party"]
            else "Geteilt. Die Organisation findet es unter „Mit uns geteilt“.",
        )
        return redirect(self._adresse())


# =============================================================================
# Mit uns geteilt / Von uns geteilt
# =============================================================================


class MitUnsGeteiltView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    Was andere Organisationen mit dieser geteilt haben (zum Lesen) und, für die Verwaltung der Freigaben, was diese
    Organisation mit anderen geteilt hat. Freigegebene Ordner lassen sich innerhalb des Teilbaums durchblättern.
    """

    template_name = "work/motions/mit_uns_geteilt.html"
    neue_vorlage = "work/motions/neu/mit_uns_geteilt.html"
    permission_required = "motions.view"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        oben: Any = super()
        context: dict[str, Any] = oben.get_context_data(**kwargs)
        ansicht: Any = self
        darf_verwalten = dienst.verwaltet(ansicht.membership)
        gewuenscht = self.request.GET.get("reiter")
        reiter = gewuenscht if gewuenscht in ("ausgang", "koalitionen") and darf_verwalten else "eingang"
        context.update({"active_nav": "documents", "reiter": reiter, "darf_verwalten": darf_verwalten})
        # Echtzeit (Issue #1821): Freigaben an die Organisation, ihre Parteien und persönliche Freigaben
        context["echtzeit_geteilt"] = echtzeit.themen_mit_uns_geteilt(ansicht.membership)
        if reiter == "ausgang":
            context["ausgehende"] = dienst.ausgehende(ansicht.organization)
            return context
        if reiter == "koalitionen":
            context["koalitionen"] = [
                {
                    "koalition": koalition,
                    "mitglieder": list(koalition.mitglieder.select_related("organization").order_by("created_at")),
                }
                for koalition in dienst.koalitionen(ansicht.organization)
            ]
            context["einladungen"] = dienst.einladungen(ansicht.organization)
            context["mit_partei"] = bool(dienst.partei_wurzeln(ansicht.organization))
            return context

        ordner_freigaben = dienst.geteilte_ordner(ansicht.membership)
        ordner_param = self.request.GET.get("ordner")
        if ordner_param:
            try:
                aktuell = DocumentFolder.objects.select_related("organization").get(pk=ordner_param)
            except (DocumentFolder.DoesNotExist, ValueError, ValidationError):
                raise Http404("Ordner nicht gefunden") from None
            if aktuell.id not in ordner_freigaben:
                raise Http404("Ordner nicht gefunden")
            freigabe = ordner_freigaben[aktuell.id]
            pfad = [ordner for ordner in aktuell.get_ancestors() if ordner.id in ordner_freigaben]
            context.update(
                {
                    "aktueller_ordner": aktuell,
                    "ordner_freigabe": freigabe,
                    "ordner_pfad": pfad,
                    # Ordnernamen verschlüsselt (#1695): im Speicher sortiert
                    "unterordner": [k for k in sortiert(aktuell.children.all(), "name") if k.id in ordner_freigaben],
                    # Titel verschlüsselt (#1695): im Speicher sortiert
                    "ordner_dokumente": sortiert(
                        Motion.shared_with(ansicht.membership).filter(folder=aktuell).select_related("document_type"),
                        "title",
                    ),
                }
            )
            return context

        sichtbar = set(Motion.shared_with(ansicht.membership).values_list("id", flat=True))
        gruppen: dict[Any, dict[str, Any]] = {}
        # Erreicht dasselbe Dokument die Person auf mehreren Wegen (Organisation, persönlich, Koalition), steht jede
        # Freigabe mit ihrem Weg da: So lässt sich jede einzeln entfernen
        for share in dienst.eingehende(ansicht.membership) if external_reader(ansicht.membership) else []:
            if share.motion_id and share.motion_id not in sichtbar:
                continue
            if share.folder is not None and (
                share.folder_id not in ordner_freigaben or share.folder.is_sworn_in_only()
            ):
                continue
            gruppe = gruppen.setdefault(
                share.organization_id, {"organisation": share.organization, "dokumente": [], "ordner": []}
            )
            (gruppe["dokumente"] if share.motion_id else gruppe["ordner"]).append(share)
        context["gruppen"] = list(gruppen.values())
        return context

    def post(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        from apps.work.befehle.organisationsfreigaben import ENTFERNEN as BEFEHL_ENTFERNEN
        from apps.work.befehle.organisationsfreigaben import ENTZIEHEN as BEFEHL_ENTZIEHEN

        ansicht: Any = self
        aktion = request.POST.get("aktion")
        ziel = reverse("work:organisationsfreigaben", kwargs={"org_slug": ansicht.organization.slug})
        if aktion in KOALITION_AKTIONEN:
            befehl_name, erfolg = KOALITION_AKTIONEN[aktion]
            inhalt: dict[str, Any] = {}
            if aktion != "koalition_gruenden":
                inhalt["coalition"] = request.POST.get("coalition", "")
            if aktion in ("koalition_gruenden", "koalition_umbenennen"):
                inhalt["name"] = request.POST.get("name", "")
            if aktion in KOALITION_ERWARTET:
                # Der Befehl prüft unter der Sperre, ob die Organisation noch eingeladen bzw. noch Mitglied ist: Ein
                # altes Fenster beendet keine inzwischen angenommene Mitgliedschaft
                inhalt["action"] = KOALITION_ERWARTET[aktion]
            if aktion == "koalition_einladen":
                if request.POST.get("organization"):
                    inhalt["organization"] = request.POST["organization"]
                else:
                    inhalt["short_name"] = request.POST.get("short_name", "").strip()
            ergebnis = ausfuehren(request, befehl_name, inhalt)
            _meldung(request, ergebnis, erfolg)
            ziel += "?reiter=koalitionen"
        elif aktion == ENTFERNEN:
            ergebnis = ausfuehren(request, BEFEHL_ENTFERNEN, {"share": request.POST.get("share", "")})
            _meldung(request, ergebnis, "Freigabe entfernt.")
        elif aktion == ENTZIEHEN:
            ergebnis = ausfuehren(request, BEFEHL_ENTZIEHEN, {"share": request.POST.get("share", "")})
            _meldung(request, ergebnis, "Freigabe entzogen.")
            ziel += "?reiter=ausgang"
        return redirect(ziel)


# =============================================================================
# Ein geteiltes Dokument lesen
# =============================================================================


class _GeteiltesDokumentMixin:
    """Dokument einer anderen Organisation, das die Person über eine Freigabe lesen darf, sonst 404."""

    organization: Any
    membership: Any
    kwargs: dict[str, Any]

    def geteiltes_dokument(self) -> Motion:
        motion = get_object_or_404(
            Motion.objects.select_related("organization", "document_type").exclude(organization=self.organization),
            id=self.kwargs["motion_id"],
        )
        # 404 statt 403: Fremde Kennungen verraten nichts
        if motion.access_level(self.membership, status_lock=False) == "none":
            raise Http404("Dokument nicht gefunden")
        return motion

    def protokollieren(self, motion: Motion, art: str, **angaben: Any) -> None:
        """Download im Prüfprotokoll der Eigentümerin (ohne Titel), wie bei Gästen (Issue #582)."""
        from apps.work.faction import audit

        audit.log_event(
            "external_download",
            motion,
            organization=motion.organization,
            membership=None,
            changes={"art": art, "organisation": self.organization.name, **angaben},
            # Keine IP-Adresse und Browserkennung der lesenden Person ins Protokoll der Eigentümerin
            request=dienst.OHNE_ANFRAGE,
            is_internal=False,
            object_repr="Dokument",
        )


class GeteiltesDokumentView(_GeteiltesDokumentMixin, NeueVorlageMixin, WorkViewMixin, TemplateView):
    """
    Ein Dokument einer anderen Organisation lesen: Inhalt, Anhänge, Export (wenn erlaubt). Mit der Stufe
    „Kommentieren“ oder „Bearbeiten“ öffnet es im Editor des eigenen Arbeitsbereichs (``DocumentEditorView``).
    """

    template_name = "work/motions/geteiltes_dokument.html"
    neue_vorlage = "work/motions/neu/geteiltes_dokument.html"
    permission_required = "motions.view"

    def get(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        motion = self.geteiltes_dokument()
        if motion.editor_access_level(self.membership) in ("comment", "edit"):
            return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)
        oben: Any = super()
        antwort: HttpResponse = oben.get(request, *args, **kwargs)
        return antwort

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        from ..druck import druck_inhalt
        from ..export_service import ExportTooLargeError

        oben: Any = super()
        context: dict[str, Any] = oben.get_context_data(**kwargs)
        motion = self.geteiltes_dokument()
        freigaben = motion._external_shares(self.membership)
        try:
            inhalt = druck_inhalt(motion)
            zu_gross = False
        except ExportTooLargeError:
            inhalt, zu_gross = "", True
        context.update(
            {
                "active_nav": "documents",
                "motion": motion,
                "eigentuemerin": motion.organization,
                "inhalt": inhalt,
                "zu_gross": zu_gross,
                "anhaenge": list(motion.documents.order_by("uploaded_at")),
                "darf_herunterladen": motion.can_download(self.membership),
                "geteilt_seit": min(share.created_at for share in freigaben),
                "gilt_bis": min((s.expires_at for s in freigaben if s.expires_at), default=None),
            }
        )
        return context


class GeteiltesDokumentExportView(_GeteiltesDokumentMixin, WorkViewMixin, View):
    """Export eines geteilten Dokuments (PDF, Word, OpenDocument, Markdown, Text), wenn die Freigabe es erlaubt."""

    permission_required = "motions.view"

    def get(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        from ..export_service import PDF_TABLES_TOO_LARGE, ExportTooLargeError, motion_export_service
        from ..formate import FORMATE, TABELLEN_ZU_GROSS, exportieren

        motion = self.geteiltes_dokument()
        if not motion.can_download(self.membership):
            raise PermissionDenied("Herunterladen ist für diese Freigabe nicht erlaubt.")
        format_ = request.GET.get("format", "pdf")
        sicherer_titel = "".join(c for c in motion.title if c.isalnum() or c in " -_").strip()[:50] or "Dokument"
        if format_ == "pdf":
            try:
                inhalt = motion_export_service.export_to_pdf(motion)
            except ExportTooLargeError:
                return JsonResponse({"error": PDF_TABLES_TOO_LARGE}, status=400)
            antwort = HttpResponse(inhalt, content_type="application/pdf")
            antwort["Content-Disposition"] = content_disposition_header(True, f"{sicherer_titel}.pdf") or "attachment"
            self.protokollieren(motion, DOWNLOAD_EXPORT, format="pdf")
            return antwort
        exportformat = FORMATE.get(format_)
        if exportformat is None:
            raise Http404("Unbekanntes Format")
        try:
            inhalt = exportieren(motion, exportformat.schluessel)
        except ExportTooLargeError:
            return JsonResponse({"error": TABELLEN_ZU_GROSS}, status=400)
        antwort = HttpResponse(inhalt, content_type=exportformat.content_type)
        antwort["Content-Disposition"] = (
            content_disposition_header(True, f"{sicherer_titel}.{exportformat.endung}") or "attachment"
        )
        self.protokollieren(motion, DOWNLOAD_EXPORT, format=exportformat.schluessel)
        return antwort


class GeteilterAnhangView(_GeteiltesDokumentMixin, WorkViewMixin, View):
    """Anhang eines geteilten Dokuments herunterladen, wenn die Freigabe es erlaubt."""

    permission_required = "motions.view"

    def get(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponseBase:
        from apps.work.files import attachment_response

        motion = self.geteiltes_dokument()
        if not motion.can_download(self.membership):
            raise PermissionDenied("Herunterladen ist für diese Freigabe nicht erlaubt.")
        anhang = get_object_or_404(MotionDocument, id=kwargs["document_id"], motion=motion)
        if not anhang.file:
            raise Http404("Datei nicht gefunden.")
        antwort = attachment_response(
            anhang.file,
            anhang.filename or str(anhang.file.name or "").rsplit("/", 1)[-1],
            allow_pdf_inline="vorschau" in request.GET,
        )
        self.protokollieren(motion, DOWNLOAD_ANHANG, anhang_id=str(anhang.pk))
        return antwort


__all__ = [
    "GeteilterAnhangView",
    "GeteiltesDokumentExportView",
    "GeteiltesDokumentView",
    "MitUnsGeteiltView",
    "TeilenMitOrganisationenView",
]
