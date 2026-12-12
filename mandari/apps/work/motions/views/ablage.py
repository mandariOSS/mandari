# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumente verwalten wie in einem Cloud-Speicher (Issue #1820).

- Auswahl in den Papierkorb legen (Liste) sowie Auswahl wiederherstellen oder endgültig löschen (Papierkorb): je
  Dokument der bestehende Befehl (``work.document.trash``, ``.restore``, ``.purge``), Rückmeldung mit Erfolg und
  abgelehnten Dokumenten getrennt.
- Zentraler Dialog „Teilen“ für Dokument und Ordner (Entscheidung vom 29.09.2026 in #582): zeichnet sich nach jeder
  Aktion selbst neu (htmx), mit Meldung oder Fehler im Dialog. Schreibwege über ``work.document.share``,
  ``work.share.*``, ``work.foldershare.*`` und ``work.guest.invite``; die Befehle prüfen alle Rechte.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any, Final, cast

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.generic import View

from apps.common.mixins import WorkViewMixin
from apps.tenants.models import Membership, Organization
from apps.work.befehle import antraege, antrag_freigaben, ausfuehren, einladungen

from .. import ablage, freigaben
from ..models import DocumentFolder, FolderGuestShare, Motion, MotionShare
from ._helpers import _get_org_folder_or_404, kennungen

#: Höchstens so viele Dokumente je Mehrfachaktion (wie ``work.document.move_selection``)
AUSWAHL_GRENZE: Final = 500

#: Ereignis nach einer gelungenen Änderung im Dialog „Teilen“ (die Liste lädt beim Schließen neu)
GEAENDERT: Final = "freigabe-geaendert"

#: Das Dokument wurde gleichzeitig privat: Der Befehl gibt dann niemanden frei, die Aktion bleibt ohne Wirkung
INZWISCHEN_PRIVAT: Final = "Das Dokument ist inzwischen privat. Wählen Sie „Bestimmte Personen“, um es freizugeben."


def _dokumente(anzahl: int) -> str:
    return "1 Dokument" if anzahl == 1 else f"{anzahl} Dokumente"


def _rueckmeldung(erledigt: int, abgelehnt: int, *, getan: str, verboten: str) -> str:
    """Satz über eine Mehrfachaktion, etwa „2 Dokumente in den Papierkorb gelegt. 1 Dokument dürfen Sie nicht …“."""
    teile = []
    if erledigt:
        teile.append(f"{_dokumente(erledigt)} {getan}.")
    if abgelehnt:
        teile.append(f"{_dokumente(abgelehnt)} {'darf' if abgelehnt == 1 else 'dürfen'} Sie nicht {verboten}.")
    return " ".join(teile) or "Keine Dokumente ausgewählt."


def _auswahl(request: Any) -> tuple[list[str], int]:
    """Ausgewählte Dokumente bis zur Grenze und wie viele darüber hinaus unbearbeitet bleiben."""
    alle = kennungen(request.POST.getlist("motion_ids"))
    return alle[:AUSWAHL_GRENZE], max(len(alle) - AUSWAHL_GRENZE, 0)


def _ueberhang(satz: str, uebrig: int) -> str:
    """Rückmeldung um die Dokumente über der Grenze ergänzen (sie bleiben, wo sie sind)."""
    if not uebrig:
        return satz
    return f"{satz} {_dokumente(uebrig)} nicht bearbeitet: höchstens {AUSWAHL_GRENZE} auf einmal."


def _je_dokument(request: Any, befehl: str, ids: list[str]) -> tuple[int, int]:
    """Befehl für jedes Dokument einzeln (eigene Prüfung und eigenes Protokoll); (erledigt, abgelehnt)."""
    erledigt = 0
    for kennung in ids:
        if ausfuehren(request, befehl, {"document": kennung}).ok:
            erledigt += 1
    return erledigt, len(ids) - erledigt


class _Ablage(WorkViewMixin, View):
    """Organisation und Mitgliedschaft der Anfrage (WorkViewMixin.dispatch setzt beide vor jeder Methode)."""

    @property
    def org(self) -> Organization:
        return cast(Organization, self.organization)

    @property
    def member(self) -> Membership:
        return cast(Membership, self.membership)


def _antwort(request: Any, satz: str, erledigt: int, abgelehnt: int, ziel: str, uebrig: int = 0) -> HttpResponse:
    """Meldung für die nächste Seite; per Fetch als JSON (die Liste lädt danach neu), sonst Weiterleitung."""
    satz = _ueberhang(satz, uebrig)
    (messages.success if erledigt and not uebrig else messages.error)(request, satz)
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"done": erledigt, "denied": abgelehnt, "skipped": uebrig, "message": satz})
    return redirect(ziel)


class MotionTrashSelectionView(_Ablage):
    """Ausgewählte Dokumente in den Papierkorb legen (je Dokument ``work.document.trash``)."""

    permission_required = "motions.view"

    def post(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        ids, uebrig = _auswahl(request)
        erledigt, abgelehnt = _je_dokument(request, antraege.IN_DEN_PAPIERKORB, ids)
        satz = _rueckmeldung(erledigt, abgelehnt, getan="in den Papierkorb gelegt", verboten="löschen")
        liste = reverse("work:documents", kwargs={"org_slug": self.org.slug})
        return _antwort(request, satz, erledigt, abgelehnt, liste, uebrig)


class TrashSelectionView(_Ablage):
    """Auswahl im Papierkorb wiederherstellen oder endgültig löschen (``work.document.restore`` bzw. ``.purge``)."""

    permission_required = "motions.edit"

    AKTIONEN: Final = {
        "restore": (antraege.WIEDERHERSTELLEN, "wiederhergestellt", "wiederherstellen"),
        "purge": (antraege.ENDGUELTIG_LOESCHEN, "endgültig gelöscht", "endgültig löschen"),
    }

    def post(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        aktion = self.AKTIONEN.get(request.POST.get("aktion", ""))
        if aktion is None:
            return JsonResponse({"error": "Unbekannte Aktion."}, status=400)
        befehl, getan, verboten = aktion
        ids, uebrig = _auswahl(request)
        erledigt, abgelehnt = _je_dokument(request, befehl, ids)
        satz = _rueckmeldung(erledigt, abgelehnt, getan=getan, verboten=verboten)
        papierkorb = reverse("work:document_trash", kwargs={"org_slug": self.org.slug})
        return _antwort(request, satz, erledigt, abgelehnt, papierkorb, uebrig)


# =============================================================================
# Dialog „Teilen“
# =============================================================================


def _adresse(freigabe: MotionShare | FolderGuestShare) -> str:
    """Adresse der Person einer persönlichen Freigabe (für den Befehl, der über die Adresse freigibt)."""
    return freigabe.user.email if freigabe.user is not None else ""


def _stufe(post: Any) -> str:
    stufe = post.get("level", "view")
    return stufe if stufe in dict(ablage.STUFEN) else "view"


def _download(post: Any) -> dict[str, str]:
    """„Herunterladen“ zum Weitergeben in einer Rückfrage: nur, wenn es mitkam (``freigaben.download_update``)."""
    return {"allow_download": "1" if freigaben.download_choice(post) else "0"} if "allow_download" in post else {}


class _TeilenDialog(_Ablage):
    """
    Gemeinsamer Ablauf der Dialoge: GET zeichnet den Inhalt, POST führt eine Aktion (``aktion``) aus und zeichnet ihn
    mit Meldung oder Fehler neu. Nach einer gelungenen Änderung löst die Antwort ``freigabe-geaendert`` aus.
    """

    vorlage = ""

    def aktionen(self) -> dict[str, Callable[[Any, Any], dict[str, Any]]]:  # pragma: no cover – in den Unterklassen
        """Aktion (Feld ``aktion``) → Methode, die mit Ziel und Formulardaten die Rückmeldung liefert."""
        raise NotImplementedError

    def ziel(self) -> Any:  # pragma: no cover – in den Unterklassen
        raise NotImplementedError

    def angaben(self, ziel: Any) -> dict[str, Any]:  # pragma: no cover – in den Unterklassen
        raise NotImplementedError

    def zeichnen(self, ziel: Any, **zusatz: Any) -> HttpResponse:
        kontext = {
            "organization": self.organization,
            "membership": self.membership,
            # Nur beim Öffnen springt der Fokus ins Adressfeld, nicht nach jeder Änderung im Dialog
            "erstaufruf": self.request.method == "GET",
            **self.angaben(ziel),
            **zusatz,
        }
        antwort = render(self.request, self.vorlage, kontext)
        if zusatz.get("meldung"):
            antwort["HX-Trigger"] = json.dumps({GEAENDERT: True})
        return antwort

    def get(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        return self.zeichnen(self.ziel())

    def post(self, request: Any, *args: Any, **kwargs: Any) -> HttpResponse:
        ziel = self.ziel()
        methode = self.aktionen().get(request.POST.get("aktion", ""))
        if methode is None:
            return self.zeichnen(ziel, fehler="Unbekannte Aktion.")
        zusatz = methode(ziel, request.POST)
        if not zusatz.get("einladen"):
            # Neu lesen, auch nach einem Fehler (eine gleichzeitige Änderung soll der Dialog zeigen)
            try:
                ziel = self.ziel()
            except (Http404, PermissionDenied):
                return self.ohne_zugriff(zusatz)
        return self.zeichnen(ziel, **zusatz)

    def ohne_zugriff(self, zusatz: dict[str, Any]) -> HttpResponse:
        """
        Die Aktion nahm der Person selbst den Zugriff (etwa die eigene Freigabe entzogen): Rückmeldung ohne Angaben zum
        Dokument oder Ordner; die Liste lädt beim Schließen neu.
        """
        kontext = {"titel": "Teilen", "meldung": zusatz.get("meldung", ""), "fehler": zusatz.get("fehler", "")}
        antwort = render(self.request, "work/motions/neu/teilen/_ohne_zugriff.html", kontext)
        antwort["HX-Trigger"] = json.dumps({GEAENDERT: True})
        return antwort

    def ergebnis(self, ergebnis: Any, meldung: str) -> dict[str, Any]:
        return {"meldung": meldung} if ergebnis.ok else {"fehler": ergebnis.meldung}

    def freigabe_ergebnis(self, ergebnis: Any, meldung: str) -> dict[str, Any]:
        """Wie ``ergebnis``; quittiert der Befehl ein privates Dokument, hat er niemanden freigegeben (Konflikt)."""
        if ergebnis.ok and ergebnis.quittung.data.get("visibility") == "private":
            return {"fehler": INZWISCHEN_PRIVAT}
        return self.ergebnis(ergebnis, meldung)

    def person_oder_einladung(self, ergebnis: Any, post: Any, meldung: str) -> dict[str, Any]:
        """Adresse ohne Mitglied oder Gast: Wer Gäste einladen darf, bekommt das Angebot, sonst die Meldung."""
        problem = ergebnis.problem
        adresse = post.get("email", "").strip()
        if problem is not None and problem.kind == antrag_freigaben.KEIN_MITGLIED_ART:
            if self.member.has_permission("guests.invite") and "@" in adresse:
                return {
                    "einladen": {
                        "email": adresse,
                        "level": _stufe(post),
                        "allow_download": freigaben.download_choice(post),
                    }
                }
            return {"fehler": f"„{adresse}“ ist kein Mitglied und kein Gast dieser Organisation."}
        return self.freigabe_ergebnis(ergebnis, meldung)

    def einladen(self, inhalt: dict[str, Any], post: Any) -> dict[str, Any]:
        adresse = post.get("email", "").strip().lower()
        inhalt |= {
            "email": adresse,
            "share_level": _stufe(post),
            "allow_download": freigaben.download_choice(post),
        }
        ergebnis = ausfuehren(self.request, einladungen.GAST_EINLADEN, inhalt)
        return self.ergebnis(ergebnis, f"{adresse} ist als Gast eingeladen und erhält eine Mail mit dem Zugang.")


class DocumentShareDialogView(_TeilenDialog):
    """Dialog „Teilen“ eines Dokuments: allgemeiner Zugriff, Personen und Gäste, andere Organisationen."""

    permission_required = "motions.share"
    vorlage = "work/motions/neu/teilen/_dokument.html"

    def aktionen(self) -> dict[str, Callable[[Any, Any], dict[str, Any]]]:
        return {
            "zugriff": self.zugriff,
            "person": self.person,
            "stufe": self.stufe,
            "herunterladen": self.herunterladen,
            "entziehen": self.entziehen,
            "einladen": self.gast_einladen,
        }

    def ziel(self) -> Motion:
        motion = ablage.sichtbares_dokument(self.member, self.kwargs["motion_id"])
        if motion is None:
            raise Http404("Dokument nicht gefunden")
        if not motion.can_share(self.member):
            raise PermissionDenied("Dieses Dokument dürfen Sie nicht teilen.")
        return motion

    def angaben(self, motion: Motion) -> dict[str, Any]:
        org = {"org_slug": self.org.slug}
        return {
            "motion": motion,
            "dialog_url": reverse("work:document_share_dialog", kwargs={**org, "motion_id": motion.id}),
            "organisationen_url": reverse("work:document_organisationen", kwargs={**org, "motion_id": motion.id}),
            # An privaten Dokumenten gibt der Befehl niemanden frei: Stufen stehen dort als Text
            "stufe_aendern": motion.visibility != "private",
            # Wer das private Dokument mit „Bestimmte Personen“ über Ordner-Freigaben zusätzlich sieht
            "beim_teilen": ablage.sichtbar_beim_teilen(motion),
            **ablage.dokument_freigaben(motion, self.member),
        }

    def _freigabe(self, motion: Motion, post: Any) -> MotionShare:
        gefunden = ablage.dokumentfreigabe(motion, kennungen([post.get("share", "")]))
        if gefunden is None:
            raise Http404("Freigabe nicht gefunden")
        return gefunden

    def zugriff(self, motion: Motion, post: Any) -> dict[str, Any]:
        sichtbarkeit = post.get("visibility", "")
        if sichtbarkeit not in dict(Motion.VISIBILITY_CHOICES):
            return {"fehler": "Bitte wählen Sie, wer das Dokument sieht."}
        inhalt: dict[str, Any] = {"document": str(motion.id), "visibility": sichtbarkeit}
        if post.get("guest_shares") in (freigaben.GUEST_SHARES_REVOKE, freigaben.GUEST_SHARES_KEEP):
            inhalt["guest_shares"] = post["guest_shares"]
        ergebnis = ausfuehren(self.request, antrag_freigaben.TEILEN, inhalt)
        return self.ergebnis(ergebnis, "Zugriff geändert.")

    def person(self, motion: Motion, post: Any) -> dict[str, Any]:
        adresse = post.get("email", "").strip()
        if not adresse:
            return {"fehler": "Bitte geben Sie eine E-Mail-Adresse ein."}
        inhalt: dict[str, Any] = {"document": str(motion.id), "email": adresse, "level": _stufe(post)}
        # Ein privates Dokument wird für die Person „geteilt“; sonst bleibt die Sichtbarkeit, wie sie ist. Gelten dann
        # Ordner-Freigaben der Autor:in an Gäste oder andere Organisationen, fragt der Dialog vorher nach
        if motion.visibility == "private":
            zusaetzlich = ablage.sichtbar_beim_teilen(motion)
            if zusaetzlich and post.get("ordner_bestaetigt") != "1":
                return {
                    "bestaetigen": {
                        "email": adresse,
                        "level": _stufe(post),
                        "zusaetzlich": zusaetzlich,
                        **_download(post),
                    }
                }
            inhalt["visibility"] = "shared"
        inhalt |= freigaben.download_update(post)
        ergebnis = ausfuehren(self.request, antrag_freigaben.TEILEN, inhalt)
        return self.person_oder_einladung(ergebnis, post, f"Für {adresse} freigegeben.")

    def stufe(self, motion: Motion, post: Any) -> dict[str, Any]:
        freigabe = self._freigabe(motion, post)
        if motion.visibility == "private":
            # Der Befehl gibt an privaten Dokumenten niemanden frei; die Stufe bliebe unverändert
            return {"fehler": "Wählen Sie zuerst „Bestimmte Personen“, um Stufen zu ändern."}
        inhalt = {"document": str(motion.id), "email": _adresse(freigabe), "level": _stufe(post)}
        ergebnis = ausfuehren(self.request, antrag_freigaben.TEILEN, inhalt)
        return self.freigabe_ergebnis(ergebnis, "Stufe geändert.")

    def herunterladen(self, motion: Motion, post: Any) -> dict[str, Any]:
        freigabe = self._freigabe(motion, post)
        erlaubt = freigaben.download_choice(post, default=False)
        inhalt = {"share": str(freigabe.id), "allow_download": erlaubt}
        ergebnis = ausfuehren(self.request, antrag_freigaben.FREIGABE_AENDERN, inhalt)
        return self.ergebnis(ergebnis, "Herunterladen erlaubt." if erlaubt else "Herunterladen abgeschaltet.")

    def entziehen(self, motion: Motion, post: Any) -> dict[str, Any]:
        freigabe = self._freigabe(motion, post)
        ergebnis = ausfuehren(self.request, antrag_freigaben.FREIGABE_ENTZIEHEN, {"share": str(freigabe.id)})
        return self.ergebnis(ergebnis, "Freigabe entzogen.")

    def gast_einladen(self, motion: Motion, post: Any) -> dict[str, Any]:
        rueckmeldung = self.einladen({"documents": [str(motion.id)]}, post)
        adresse = post.get("email", "").strip().lower()
        if rueckmeldung.get("fehler") or ablage.persoenlich_freigegeben(motion, adresse):
            return rueckmeldung
        # Die Einladung gibt nur eigene und organisationsweite Dokumente frei; ein geteiltes Dokument anderer gibt die
        # Freigabe dieses Dialogs frei (dieselbe Prüfung wie für jede Person), erst danach meldet der Dialog Erfolg
        freigabe = self.person(motion, post)
        if freigabe.get("bestaetigen"):
            return rueckmeldung | freigabe
        if freigabe.get("fehler") or freigabe.get("einladen"):
            grund = freigabe.get("fehler", "")
            return {
                "fehler": f"{adresse} ist als Gast eingeladen, das Dokument ließ sich aber nicht freigeben. {grund}"
            }
        return rueckmeldung


class FolderShareDialogView(_TeilenDialog):
    """Dialog „Teilen“ eines Ordners: Freigaben an Gäste (rekursiv) und an andere Organisationen."""

    permission_required = ["guests.manage", "motions.share"]
    permission_require_all = False
    vorlage = "work/motions/neu/teilen/_ordner.html"

    def aktionen(self) -> dict[str, Callable[[Any, Any], dict[str, Any]]]:
        return {
            "person": self.person,
            "stufe": self.stufe,
            "herunterladen": self.herunterladen,
            "entziehen": self.entziehen,
            "einladen": self.gast_einladen,
        }

    def ziel(self) -> DocumentFolder:
        folder: DocumentFolder = _get_org_folder_or_404(  # type: ignore[no-untyped-call]
            self.org, self.kwargs["folder_id"], self.member
        )
        if folder.is_sworn_in_only():
            raise Http404("Ordner nicht gefunden")
        if not antrag_freigaben.ordner_verwalten_erlaubt(self.member, folder):
            raise PermissionDenied(antrag_freigaben.KEIN_ORDNERRECHT)
        return folder

    def angaben(self, folder: DocumentFolder) -> dict[str, Any]:
        org = {"org_slug": self.org.slug}
        return {
            "folder": folder,
            "dialog_url": reverse("work:document_folder_share_dialog", kwargs={**org, "folder_id": folder.id}),
            "organisationen_url": reverse("work:folder_organisationen", kwargs={**org, "folder_id": folder.id}),
            "darf_organisationen": self.member.has_permission("motions.share"),
            "stufe_aendern": True,
            **ablage.ordner_freigaben(folder, self.member),
        }

    def _freigabe(self, folder: DocumentFolder, post: Any) -> FolderGuestShare:
        gefunden = ablage.ordnerfreigabe(folder, kennungen([post.get("share", "")]))
        if gefunden is None:
            raise Http404("Freigabe nicht gefunden")
        return gefunden

    def person(self, folder: DocumentFolder, post: Any) -> dict[str, Any]:
        adresse = post.get("email", "").strip()
        if not adresse:
            return {"fehler": "Bitte geben Sie eine E-Mail-Adresse ein."}
        inhalt = {"folder": str(folder.id), "email": adresse, "level": _stufe(post), **freigaben.download_update(post)}
        ergebnis = ausfuehren(self.request, antrag_freigaben.ORDNERFREIGABE_SPEICHERN, inhalt)
        return self.person_oder_einladung(ergebnis, post, f"Ordner für {adresse} freigegeben.")

    def stufe(self, folder: DocumentFolder, post: Any) -> dict[str, Any]:
        freigabe = self._freigabe(folder, post)
        inhalt = {"folder": str(folder.id), "email": _adresse(freigabe), "level": _stufe(post)}
        ergebnis = ausfuehren(self.request, antrag_freigaben.ORDNERFREIGABE_SPEICHERN, inhalt)
        return self.ergebnis(ergebnis, "Stufe geändert.")

    def herunterladen(self, folder: DocumentFolder, post: Any) -> dict[str, Any]:
        freigabe = self._freigabe(folder, post)
        erlaubt = freigaben.download_choice(post, default=False)
        inhalt = {"share": str(freigabe.id), "allow_download": erlaubt}
        ergebnis = ausfuehren(self.request, antrag_freigaben.ORDNERFREIGABE_AENDERN, inhalt)
        return self.ergebnis(ergebnis, "Herunterladen erlaubt." if erlaubt else "Herunterladen abgeschaltet.")

    def entziehen(self, folder: DocumentFolder, post: Any) -> dict[str, Any]:
        freigabe = self._freigabe(folder, post)
        ergebnis = ausfuehren(self.request, antrag_freigaben.ORDNERFREIGABE_ENTZIEHEN, {"share": str(freigabe.id)})
        return self.ergebnis(ergebnis, "Freigabe entzogen.")

    def gast_einladen(self, folder: DocumentFolder, post: Any) -> dict[str, Any]:
        return self.einladen({"folders": [str(folder.id)]}, post)
