# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gesamtexport über das Kundenkonto (Issue #1795): Provisioning-API v2 und der Abruf über einen befristeten Link.

Wer seinen Vertrag im Kundenportal verwaltet, bekommt die Daten auch dann, wenn in mandari niemand mehr dafür
zuständig ist oder die Organisation nach Vertragsende gesperrt ist (AVV § 7). Das Paket läuft nicht durch das Portal:
Es bekommt nur einen Link auf mandari, der :data:`LINK_GUELTIG` gilt.

- ``GET /api/provisioning/v2/work/<ref>/exports/``: Exporte des Kundenkontos, die neuesten zuerst
- ``PUT …/exports/<uuid>`` mit ``{"requested_by": "KD-1001", "openpgp_key": "…"}``: anstoßen; die Kennung vergibt das
  Portal, eine Wiederholung ändert nichts (200 statt 201). Läuft schon ein Export: 409 ``export_running``.
- ``GET …/exports/<uuid>``: Stand, bei fertigem Paket mit ``download_url``
- ``DELETE …/exports/<uuid>``: Paket vor Ablauf der Frist löschen

Für Session dasselbe unter ``/api/provisioning/v2/session/<Kürzel des Mandanten>/exports/``. Sichtbar sind nur Exporte,
die das Kundenkonto angestoßen hat; die der Administration bleiben in mandari. Jeder Auftrag und jeder Abruf steht im
Prüfprotokoll, und die Administration bekommt einen Hinweis.

Der Schlüssel des Portals gäbe damit alle Daten aller Kunden heraus. Deshalb ist dieser Weg ab Werk aus und wird eigens
eingeschaltet (``PROVISIONING_V2_EXPORTS``); ohne den Schalter antwortet er mit 404.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Final

from django.apps import apps
from django.conf import settings
from django.core import signing
from django.http import FileResponse, Http404, HttpRequest, JsonResponse
from django.http.response import HttpResponseBase
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from apps.provisioning.v2 import selectors
from apps.provisioning.v2.services import ProvisioningError, is_valid_ref, validation_error
from apps.provisioning.v2.views import ProvisioningV2View, json_body

from . import auftrag as auftraege
from . import befehle, openpgp
from .modell import Exportauftrag

#: So lange gilt ein Link auf das fertige Paket
LINK_GUELTIG: Final = timedelta(minutes=15)
_SALZ: Final = "mandari.gesamtexport.abruf"
_FELDER: Final = frozenset({"requested_by", "openpgp_key"})
_LISTE: Final = 50
#: Bereich der Adresse → Auftragsmodell
MODELLE: Final = {"work": "work.Gesamtexport", "session": "session.SessionGesamtexport"}


def eingeschaltet() -> bool:
    return bool(getattr(settings, "PROVISIONING_V2_EXPORTS", False))


def _modell(bereich: str) -> type[Exportauftrag]:
    try:
        return apps.get_model(MODELLE[bereich])
    except LookupError:  # Modul nicht eingeschaltet
        raise ProvisioningError(404, "not_found") from None


def _mandant(bereich: str, modell: type[Exportauftrag], ref: str) -> Any:
    """Organisation (Referenz des Kundenportals) oder Mandant (Kürzel), auch gesperrte."""
    if not is_valid_ref(ref):
        raise ProvisioningError(404, "not_found")
    if bereich == "work":
        mandant: Any = selectors.find_by_ref(ref)
    else:
        verweis: Any = modell._meta.get_field(modell.mandant_feld)
        mandant = verweis.related_model._base_manager.filter(slug=ref).first()
    if mandant is None:
        raise ProvisioningError(404, "not_found")
    return mandant


def _eingaben(daten: object) -> tuple[str, str]:
    """``requested_by`` (Kundennummer oder Name, 1–200 Zeichen) und ``openpgp_key``; sonst Fehler 400."""
    if not isinstance(daten, dict):
        raise validation_error({"__all__": "JSON-Objekt erwartet"})
    fehler = {str(feld): "unbekanntes Feld" for feld in sorted(set(daten) - _FELDER, key=str)}
    werte: dict[str, str] = {}
    for feld, laenge, pflicht in (("requested_by", 200, True), ("openpgp_key", openpgp.SCHLUESSEL_MAX, False)):
        wert = daten.get(feld, "")
        if not isinstance(wert, str):
            fehler[feld] = "Zeichenkette erwartet"
        elif pflicht and not wert.strip():
            fehler[feld] = "darf nicht leer sein"
        elif len(wert.strip()) > laenge:
            fehler[feld] = f"höchstens {laenge} Zeichen"
        else:
            werte[feld] = wert.strip()
    if fehler:
        raise validation_error(fehler)
    return werte["requested_by"], werte["openpgp_key"]


def abruf_url(auftrag: Exportauftrag) -> str:
    """Absoluter, befristeter Link auf das Paket (auf Basis von ``SITE_URL``, nie der Host der Anfrage)."""
    marke = signing.dumps({"modell": auftrag._meta.label, "id": str(auftrag.pk)}, salt=_SALZ)
    basis = str(getattr(settings, "SITE_URL", "https://mandari.de")).rstrip("/")
    return basis + reverse("gesamtexport_abruf", kwargs={"marke": marke})


def _stand(auftrag: Exportauftrag, *, mit_link: bool = False) -> dict[str, Any]:
    def zeit(wert: Any) -> str | None:
        return wert.isoformat() if wert else None

    stand: dict[str, Any] = {
        "id": str(auftrag.pk),
        "status": auftrag.status,
        "progress": auftrag.progress,
        "requested_by": str(auftrag.requested_by_name),
        "created_at": zeit(auftrag.created_at),
        "completed_at": zeit(auftrag.completed_at),
        "expires_at": zeit(auftrag.expires_at),
        "downloads": auftrag.downloads,
        "openpgp_fingerprint": str(auftrag.openpgp_fingerprint),
    }
    if auftrag.abrufbar:
        stand |= {
            "filename": auftraege.dateiname(auftrag),
            "size": auftrag.size,
            "sha256": str(auftrag.sha256),
            "records": auftrag.records,
            "files": auftrag.files,
            "unreadable": auftrag.errors,
        }
        if mit_link:
            stand |= {
                "download_url": abruf_url(auftrag),
                "download_url_expires_at": zeit(timezone.now() + LINK_GUELTIG),
            }
    return stand


class _ExportView(ProvisioningV2View):
    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponseBase:
        if not eingeschaltet():
            raise Http404
        try:
            return super().dispatch(request, *args, **kwargs)
        except ProvisioningError as fehler:
            return JsonResponse(fehler.payload(), status=fehler.status)

    def vorbereiten(self, bereich: str, ref: str) -> tuple[type[Exportauftrag], Any, Any]:
        """Modell, Mandant und die Exporte seines Kundenkontos."""
        modell = _modell(bereich)
        mandant = _mandant(bereich, modell, ref)
        eigene = modell._base_manager.filter(
            **{modell.mandant_feld: mandant}, source=Exportauftrag.Anlass.KUNDENKONTO
        ).order_by("-created_at")
        return modell, mandant, eigene


class ExportListeView(_ExportView):
    """``GET /api/provisioning/v2/<work|session>/<ref>/exports/``"""

    def get(self, request: HttpRequest, bereich: str, ref: str) -> JsonResponse:
        _modell_, _mandant_, eigene = self.vorbereiten(bereich, ref)
        return JsonResponse({"exports": [_stand(auftrag) for auftrag in eigene[:_LISTE]]})


class ExportDetailView(_ExportView):
    """``GET``, ``PUT`` und ``DELETE /api/provisioning/v2/<work|session>/<ref>/exports/<uuid>``"""

    def _hole(self, bereich: str, ref: str, kennung: str) -> Exportauftrag:
        auftrag = self.vorbereiten(bereich, ref)[2].filter(pk=kennung).first()
        if auftrag is None:
            raise ProvisioningError(404, "not_found")
        gefunden: Exportauftrag = auftrag
        return gefunden

    def get(self, request: HttpRequest, bereich: str, ref: str, kennung: str) -> JsonResponse:
        return JsonResponse(_stand(self._hole(bereich, ref, kennung), mit_link=True))

    def put(self, request: HttpRequest, bereich: str, ref: str, kennung: str) -> JsonResponse:
        modell, mandant, eigene = self.vorbereiten(bereich, ref)
        try:
            name, schluessel = _eingaben(json_body(request))
        except ProvisioningError:
            raise
        except ValueError:
            return JsonResponse({"error": "invalid_json"}, status=400)
        if (vorhanden := eigene.filter(pk=kennung).first()) is not None:
            return JsonResponse(_stand(vorhanden, mit_link=True))
        if modell._base_manager.filter(pk=kennung).exists():
            raise ProvisioningError(409, "id_conflict", message="Diese Kennung ist schon vergeben.")
        try:
            auftrag = auftraege.anlegen(
                modell,
                mandant,
                schluessel=schluessel,
                id=kennung,
                source=Exportauftrag.Anlass.KUNDENKONTO,
                requested_by_name=name,
            )
        except auftraege.ExportLaeuftError:
            raise ProvisioningError(409, "export_running", message=befehle.LAEUFT_SCHON) from None
        except openpgp.OpenPGPError as fehler:
            raise validation_error({"openpgp_key": fehler.meldung}) from None
        return JsonResponse(_stand(auftrag), status=201)

    def delete(self, request: HttpRequest, bereich: str, ref: str, kennung: str) -> JsonResponse:
        auftrag = self._hole(bereich, ref, kennung)
        if auftrag.laeuft:
            raise ProvisioningError(409, "export_running", message=befehle.WIRD_ERSTELLT)
        if auftrag.status not in (Exportauftrag.Status.GELOESCHT, Exportauftrag.Status.ABGELAUFEN):
            auftraege.loeschen(auftrag)
            auftrag.vermerken("full_export_delete")
        return JsonResponse(_stand(auftrag))


@method_decorator(never_cache, name="dispatch")
class ExportAbrufView(View):
    """
    Paket über den befristeten Link (:func:`abruf_url`), ohne Anmeldung in mandari: Den Link bekommt nur das
    Kundenportal, und es zeigt ihn nur dem angemeldeten Kundenkonto. Ungültig, abgelaufen oder gelöscht: 404.
    """

    #: Kein HEAD: Es zählte als Abruf
    http_method_names = ["get"]

    def get(self, request: HttpRequest, marke: str) -> FileResponse:
        if not eingeschaltet():
            raise Http404
        try:
            angaben = signing.loads(marke, salt=_SALZ, max_age=LINK_GUELTIG)
            modell: Any = apps.get_model(angaben["modell"])
        except (signing.BadSignature, LookupError, ValueError):
            raise Http404 from None
        auftrag = modell._base_manager.filter(pk=angaben["id"], source=Exportauftrag.Anlass.KUNDENKONTO).first()
        if auftrag is None or not auftrag.abrufbar:
            raise Http404
        try:
            antwort = auftraege.ausliefern(auftrag)
        except FileNotFoundError:
            raise Http404 from None
        antwort["Referrer-Policy"] = "no-referrer"
        antwort["X-Robots-Tag"] = "noindex, nofollow"
        return antwort
