# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Körperschaften als Befehle (Issue #756, #1589): anlegen, ändern, Standard festlegen. Recht „Einstellungen verwalten“.

- ``session.body.create`` legt eine Körperschaft an, auf Wunsch mit einer Vorlage je Körperschaftstyp (Gremien,
  Geschäftsordnung und Standard-TOPs, ``tenant_provisioning.apply_template``). Körperschaft und Vorlage gelten
  zusammen oder gar nicht. Die Quittung nennt die Schritte der Vorlage (``hinweise``).
- ``session.body.update`` ändert nur die genannten Felder. Eine geleerte Kurzkennung bleibt, wie sie ist
  (Filteradressen ``?body=…`` gelten weiter).
- ``session.body.make_default`` macht eine Körperschaft zur Standardkörperschaft des Mandanten; die bisherige verliert
  das Kennzeichen (``body_service.set_default``).

Geprüft wird mit demselben Formular wie auf der Seite (``SessionBodyForm``): Kurzkennung je Mandant, keine Kreise über
die übergeordnete Körperschaft, die Standardkörperschaft bleibt aktiv. Verstöße kommen als 422 ``unzulaessig`` mit dem
Satz der Seite am Feld. Das Prüfprotokoll schreiben die Signale des Modells; ``@befehl`` nennt darin die Person.
Körperschaften im Mandanten erzeugen keine Ereignisse der Drehscheibe (die Körperschaft der Schnittstelle ist der
Mandant, ``ris.body.changed``).
"""

from __future__ import annotations

import logging
from typing import Any, Final

from django import forms

from hub.commands import CommandError, HandlerResult

from ..models import SessionBody
from ..services import body_service, tenant_provisioning
from . import Kontext, befehl

logger = logging.getLogger(__name__)

ANLEGEN: Final = "session.body.create"
AENDERN: Final = "session.body.update"
STANDARD: Final = "session.body.make_default"
RECHT: Final = "koerperschaft.verwalten"
UNBEKANNT: Final = "Die Körperschaft ist nicht bekannt."


def vorlagen() -> dict[str, tenant_provisioning.GremienVorlage]:
    """Vorlagen je Körperschaftstyp aus der Preset-Datei; eine ungültige Datei ergibt keine Auswahl."""
    try:
        return tenant_provisioning.load_presets().committee_templates
    except tenant_provisioning.ProvisioningError:
        logger.exception("Preset-Datei der Mandanten ist ungültig.")
        return {}


class SessionBodyForm(forms.ModelForm):  # type: ignore[type-arg]
    """
    Körperschaft anlegen oder bearbeiten. Die Datenbankregeln (Kurzkennung je Mandant) prüft das Formular selbst,
    weil der Mandant kein Formularfeld ist – sonst endete eine doppelte Kennung im Serverfehler.
    """

    #: Vorlage je Körperschaftstyp (Issue #757): Gremien, Geschäftsordnung und Standard-TOPs – nur beim Anlegen
    template = forms.ChoiceField(label="Vorlage", required=False)

    class Meta:
        model = SessionBody
        fields = ["name", "short_name", "slug", "body_type", "ags", "rgs", "parent", "is_active"]

    def __init__(self, *args: Any, tenant: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.tenant = tenant
        self.instance.tenant = tenant
        self.templates: dict[str, tenant_provisioning.GremienVorlage] = {}
        if not self.instance._state.adding:
            del self.fields["template"]
        else:
            self.templates = vorlagen()
            choices = [(key, vorlage.label) for key, vorlage in self.templates.items()]
            self.fields["template"].choices = [("", "Ohne Vorlage"), *choices]  # type: ignore[attr-defined]
        parents = SessionBody.objects.filter(tenant=tenant)
        if self.instance.pk:
            parents = parents.exclude(pk=self.instance.pk)
        self.fields["parent"].queryset = parents  # type: ignore[attr-defined]
        body_service.auswahl_sortieren(self.fields["parent"])
        self.fields["slug"].required = False
        self.fields["slug"].help_text = (
            "Leer lassen: bleibt unverändert"
            if self.instance.pk
            else "Leer lassen: wird aus Kurzname bzw. Name gebildet"
        )

    def clean_slug(self) -> str:
        slug = str(self.cleaned_data.get("slug") or "")
        if not slug and self.instance.pk:
            # Beim Bearbeiten bleibt die bisherige Kennung: Filteradressen (?body=…) gelten weiter
            return str(self.instance.slug)
        taken = SessionBody.objects.filter(tenant=self.tenant, slug=slug).exclude(pk=self.instance.pk)
        if slug and taken.exists():
            raise forms.ValidationError("Diese Kurzkennung ist im Mandanten schon vergeben.")
        return slug

    def clean_parent(self) -> SessionBody | None:
        parent: SessionBody | None = self.cleaned_data.get("parent")
        # Keine Kreise: Die eigene Körperschaft darf nicht über ihr stehen (Kette nach oben, begrenzt)
        current, depth = parent, 0
        while current is not None and depth < 20:
            if self.instance.pk and current.pk == self.instance.pk:
                raise forms.ValidationError("Die Körperschaft stünde damit über sich selbst.")
            current, depth = current.parent, depth + 1
        return parent


@befehl(ANLEGEN, recht=RECHT)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Körperschaft anlegen, auf Wunsch mit Vorlage; beides gilt zusammen oder gar nicht."""
    form = _formular(kontext, SessionBody(tenant=kontext.tenant))
    koerperschaft = form.save()
    vorlage = form.templates.get(form.cleaned_data.get("template") or "")
    hinweise = tenant_provisioning.apply_template(koerperschaft, vorlage) if vorlage is not None else []
    return kontext.quittung(koerperschaft, hinweise=hinweise)


@befehl(AENDERN, recht=RECHT)
def aendern(kontext: Kontext) -> HandlerResult:
    """Körperschaft ändern; nur die genannten Felder ändern sich."""
    koerperschaft = kontext.hole(SessionBody, kontext.inhalt["body"], meldung=UNBEKANNT, sperren=True)
    _formular(kontext, koerperschaft).save()
    return kontext.quittung(koerperschaft)


@befehl(STANDARD, recht=RECHT)
def standard_festlegen(kontext: Kontext) -> HandlerResult:
    """Körperschaft zur Standardkörperschaft machen; sie wird dabei aktiv, die bisherige verliert das Kennzeichen."""
    koerperschaft = kontext.hole(SessionBody, kontext.inhalt["body"], meldung=UNBEKANNT)
    body_service.set_default(koerperschaft)
    return kontext.quittung(koerperschaft)


def _formular(kontext: Kontext, koerperschaft: SessionBody) -> SessionBodyForm:
    """Formular mit gespeichertem Stand und Inhalt prüfen; Verstöße als 422 mit dem Satz der Seite am Feld."""
    daten = formulardaten(koerperschaft)
    daten.update({feld: wert for feld, wert in kontext.inhalt.items() if feld != "body"})
    form = SessionBodyForm(data=daten, instance=koerperschaft, tenant=kontext.tenant)
    if not form.is_valid():
        raise CommandError.rules(
            [("" if feld == "__all__" else feld, str(text)) for feld, texte in form.errors.items() for text in texte]
        )
    return form


def formulardaten(koerperschaft: SessionBody) -> dict[str, Any]:
    """Gespeicherter Stand einer Körperschaft in den Feldern des Formulars (neu: die Vorgaben des Modells)."""
    daten: dict[str, Any] = {}
    for feld in SessionBodyForm.Meta.fields:
        wert = getattr(koerperschaft, f"{feld}_id" if feld == "parent" else feld)
        daten[feld] = str(wert) if feld == "parent" and wert is not None else wert
    return daten


def inhalt_aus_formular(form: SessionBodyForm) -> dict[str, Any]:
    """Gültige Werte des Formulars der Seite in der Form des Vertrags (Bezüge als Kennung)."""
    inhalt: dict[str, Any] = {}
    for feld, wert in form.cleaned_data.items():
        if isinstance(wert, SessionBody):
            inhalt[feld] = str(wert.pk)
        elif wert is None or isinstance(wert, bool | str):
            inhalt[feld] = wert
    if not inhalt.get("template"):
        inhalt.pop("template", None)
    return inhalt
