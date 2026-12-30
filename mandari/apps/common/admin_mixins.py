# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wiederkehrende Bausteine für Admin-Klassen.

Die Mixins stehen in der Basisliste vor ``ModelAdmin`` bzw. ``TabularInline``. Die Rechte-Methoden
nehmen ``obj`` optional an und passen damit sowohl zu ``ModelAdmin.has_add_permission(request)``
als auch zu ``InlineModelAdmin.has_add_permission(request, obj)``.
"""

import copy
from typing import Any

from django.contrib.admin import helpers
from django.core.exceptions import FieldDoesNotExist
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse
from django.utils.html import format_html
from django.utils.safestring import SafeString


class NoAddAdminMixin:
    """Keine Datensätze im Admin anlegen; sie entstehen im Betrieb."""

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class ReadOnlyAdminMixin(NoAddAdminMixin):
    """Nur ansehen: weder anlegen noch ändern. Löschen regelt die Admin-Klasse selbst."""

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class ImmutableAdminMixin(ReadOnlyAdminMixin):
    """Protokolle und Nachweise: weder anlegen, ändern noch löschen."""

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class BestaetigungAdminMixin:
    """
    Speichern und Löschen brauchen eine frische Anmeldung oder Bestätigung (``apps.accounts.bestaetigung``, #1885): für
    Konten, Rollen, Zugänge und alles, was sich nicht zurückholen lässt.
    """

    #: Nur das Löschen ist heikel, gewöhnliche Änderungen sind frei
    bestaetigung_nur_loeschen = False

    def _bestaetigen(self, request: HttpRequest, *, loeschen: bool) -> None:
        from apps.accounts.bestaetigung import verlangen

        if request.method == "POST" and (loeschen or not self.bestaetigung_nur_loeschen):
            verlangen(request)

    def changeform_view(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        self._bestaetigen(request, loeschen=False)
        return super().changeform_view(request, *args, **kwargs)  # type: ignore[misc]

    def delete_view(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        self._bestaetigen(request, loeschen=True)
        return super().delete_view(request, *args, **kwargs)  # type: ignore[misc]

    def changelist_view(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        self._bestaetigen(request, loeschen=request.POST.get("action") == "delete_selected")
        return super().changelist_view(request, *args, **kwargs)  # type: ignore[misc]


def sortierpfad(model_admin: Any, spalte: Any) -> str | None:
    """Wonach die Admin-Liste eine Spalte sortiert: das Feld selbst oder ``admin_order_field`` einer Methode."""
    if isinstance(spalte, str):
        try:
            model_admin.model._meta.get_field(spalte)
        except FieldDoesNotExist:
            spalte = getattr(model_admin, spalte, None) or getattr(model_admin.model, spalte, None)
        else:
            return spalte
    ordnung = getattr(spalte, "admin_order_field", None)
    return ordnung if isinstance(ordnung, str) else None


class GeheimtextNichtSortierbarMixin:
    """
    Spalten mit verschlüsselten Feldern (auch über ``admin_order_field``) sind in der Admin-Liste nicht sortierbar:
    Die Datenbank sortierte nach dem Geheimtext, die Reihenfolge wäre sinnlos (``apps/common/feldverschluesselung.py``).
    """

    def get_sortable_by(self, request: HttpRequest) -> Any:
        from apps.common.feldverschluesselung import pfad_verschluesselt

        spalten = super().get_sortable_by(request)  # type: ignore[misc]
        erlaubt = []
        for spalte in spalten:
            pfad = sortierpfad(self, spalte)
            if pfad is None or not pfad_verschluesselt(self.model, pfad):  # type: ignore[attr-defined]
                erlaubt.append(spalte)
        return erlaubt


#: Höchstens so viele Zeilen der (schon gefilterten) Admin-Liste liest die Suche in verschlüsselten Feldern
GEHEIMTEXT_SUCHE_ZEILEN = 5000


def geheimer_suchpfad(model: Any, eintrag: str) -> str | None:
    """
    Das verschlüsselte Feld eines ``search_fields``-Eintrags (``email``, ``user__email``, ``^name``,
    ``name__iexact``) als Pfad ohne Präfix und Lookup; ``None``, wenn der Eintrag auf Klartext sucht.
    """
    from apps.common.feldverschluesselung import pfad_verschluesselt

    teile = eintrag.lstrip("^=@").split("__")
    for anzahl in range(1, len(teile) + 1):
        pfad = "__".join(teile[:anzahl])
        if pfad_verschluesselt(model, pfad):
            return pfad
    return None


class GeheimtextSucheMixin:
    """
    Suche der Admin-Liste auch in verschlüsselten Feldern, auch über Beziehungen wie ``organization__name``: in
    ``geheimtext_suchfelder`` und in den verschlüsselten Einträgen von ``search_fields`` (etwa ``user__email`` aus
    einer Bibliothek). Die Datenbank sucht nur in den Klartext-Einträgen von ``search_fields``, im Geheimtext träfe sie
    nie den Klartext, aber zufällig Zeichenfolgen der Verschlüsselung. Die verschlüsselten Felder vergleicht die Liste
    nach dem Entschlüsseln im Speicher, ohne Groß- und Kleinschreibung.

    Wie die Suche von Django gilt das je Wort (``smart_split``, Anführungszeichen halten zusammen): Jedes Wort muss in
    mindestens einem Feld stehen, gleich ob im Klartext oder verschlüsselt („Frieda Bürgerverein“ trifft Name „Frieda
    Bürger“ mit Organisation „Bürgerverein“).

    Gelesen werden höchstens ``GEHEIMTEXT_SUCHE_ZEILEN`` Zeilen der Liste mit ihren Filtern und in ihrer Sortierung;
    liegen mehr vor, bittet ein Hinweis, nach Mandant oder Gremium zu filtern.
    """

    geheimtext_suchfelder: tuple[str, ...] = ()

    def get_search_results(self, request: HttpRequest, queryset: Any, search_term: str) -> tuple[Any, bool]:
        from django.db.models import Q
        from django.utils.text import smart_split

        from apps.common.feldverschluesselung import suchwoerter

        eintraege = list(self.get_search_fields(request) or ())  # type: ignore[attr-defined]
        geheim = {eintrag: geheimer_suchpfad(self.model, eintrag) for eintrag in eintraege}  # type: ignore[attr-defined]
        klartext = [eintrag for eintrag, pfad in geheim.items() if pfad is None]
        im_speicher = tuple(dict.fromkeys([*self.geheimtext_suchfelder, *(pfad for pfad in geheim.values() if pfad)]))
        if not im_speicher:
            ohne: tuple[Any, bool] = super().get_search_results(request, queryset, search_term)  # type: ignore[misc]
            return ohne
        # Je Wort: so, wie Django es zerlegt (für die Datenbank), und klein geschrieben (für den Speicher)
        woerter = [(roh, nadeln[0]) for roh in smart_split(search_term or "") if (nadeln := suchwoerter(roh))]
        if not woerter:
            return queryset, False

        treffer: dict[str, list[Any]] = {nadel: [] for _roh, nadel in woerter}
        zeilen = queryset.values_list("pk", *im_speicher)[: GEHEIMTEXT_SUCHE_ZEILEN + 1]
        for gelesen, (kennung, *werte) in enumerate(zeilen.iterator(chunk_size=500), start=1):
            if gelesen > GEHEIMTEXT_SUCHE_ZEILEN:
                from django.contrib import messages

                messages.info(
                    request,
                    f"Verschlüsselte Felder durchsucht nur in den ersten {GEHEIMTEXT_SUCHE_ZEILEN} Einträgen; "
                    "für eine vollständige Suche nach Mandant oder Gremium filtern.",
                )
                break
            texte = [str(wert or "").casefold() for wert in werte]
            for nadel, kennungen in treffer.items():
                if any(nadel in text for text in texte):
                    kennungen.append(kennung)

        ergebnis = queryset
        for roh, nadel in woerter:
            bedingung = Q(pk__in=treffer[nadel])
            if klartext:
                bedingung |= Q(pk__in=self._datenbanksuche(request, queryset, roh, klartext).values("pk"))
            ergebnis = ergebnis.filter(bedingung)
        return ergebnis, False

    def _datenbanksuche(self, request: HttpRequest, queryset: Any, wort: str, klartext: list[str]) -> Any:
        """Suche von Django nach einem Wort, nur in den Klartext-Einträgen von ``search_fields``."""
        if len(klartext) == len(self.get_search_fields(request) or ()):  # type: ignore[attr-defined]
            return super().get_search_results(request, queryset, wort)[0]  # type: ignore[misc]
        # Eine Kopie der Admin-Klasse für diese Anfrage, die geteilte Instanz bleibt unverändert
        nur_klartext = copy.copy(self)
        nur_klartext.search_fields = klartext  # type: ignore[attr-defined]
        return super(GeheimtextSucheMixin, nur_klartext).get_search_results(request, queryset, wort)[0]  # type: ignore[misc]


class SingletonAdminMixin:
    """Genau ein Datensatz: anlegen nur, solange keiner existiert; löschen nie."""

    model: Any

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return not self.model.objects.exists()

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


def confirm_before_change(
    model_admin: Any, request: HttpRequest, *, title: str, text: str, back_url: str
) -> HttpResponse | None:
    """
    Ändernde Admin-Aktion hinter einem Link (Zeilen- und Detailknöpfe): Der Aufruf (GET) zeigt nur eine Bestätigung,
    ausgeführt wird erst mit dem abgeschickten Formular (POST, CSRF-geschützt über ``admin_view``). Sonst genügte ein
    fremder Link oder eine fremde Seite, um die Aktion im Namen eines angemeldeten Admin-Kontos auszulösen.

    ``None`` heißt: Die Anfrage ist das abgeschickte Formular, die Aktion läuft. Sonst die Bestätigungsseite.
    """
    if request.method == "POST":
        return None
    context = {
        **model_admin.admin_site.each_context(request),
        "opts": model_admin.model._meta,
        "title": title,
        "text": text,
        "back_url": back_url,
    }
    return TemplateResponse(request, "admin/aktion_bestaetigen.html", context)


def confirm_selected(
    model_admin: Any, request: HttpRequest, queryset: Any, *, action: str, title: str, text: str
) -> HttpResponse | None:
    """
    Ändernde Sammelaktion der Listenansicht, die sich nicht zurücknehmen lässt: Das Formular der Liste zeigt erst
    eine Bestätigung mit den gewählten Objekten; ausgeführt wird mit dem abgeschickten Formular dieser Seite
    (``post=ja``), nach dem Muster der Löschbestätigung von Django. Ein Klick in der falschen Zeile oder auf „alle
    auswählen“ löst so allein nichts aus. ``action`` ist der Name der Aktion, unter dem die Liste sie erneut aufruft.

    ``None`` heißt: Die Anfrage ist die bestätigte, die Aktion läuft. Sonst die Bestätigungsseite.
    """
    if request.POST.get("post") == "ja":
        return None
    context = {
        **model_admin.admin_site.each_context(request),
        "opts": model_admin.model._meta,
        "title": title,
        "text": text,
        # Zurück in die Liste mit ihren Filtern; dorthin geht auch das Formular
        "back_url": request.get_full_path(),
        "objects": list(queryset),
        "hidden": [("action", action), ("post", "ja")],
        "action_checkbox_name": helpers.ACTION_CHECKBOX_NAME,
    }
    return TemplateResponse(request, "admin/aktion_bestaetigen.html", context)


def status_text(color: str, label: object) -> SafeString:
    """Farbiger, fetter Status-Text für Admin-Listen."""
    return format_html('<span style="color: {}; font-weight: 600;">{}</span>', color, label)


def status_pill(color: str, label: object) -> SafeString:
    """Weißer Status-Text auf farbiger Pille für Admin-Listen."""
    return format_html(
        '<span style="background: {}; color: white; padding: 2px 8px; border-radius: 9999px; '
        'font-size: 0.75rem;">{}</span>',
        color,
        label,
    )
