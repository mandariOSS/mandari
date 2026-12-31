# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Personen als Befehle (Issue #27, #1589): anlegen, ändern, deaktivieren, reaktivieren.

- Geprüft wird mit demselben Formular wie auf der Seite (``SessionPersonForm``), damit Seite und Schnittstelle dieselben
  Regeln haben: Mandatszeitraum, Einwilligung zur Veröffentlichung der E-Mail, Widerspruch gegen Aufnahmen, IBAN mit
  Prüfziffer und BIC. Verstöße kommen als 422 ``unzulaessig`` mit dem Satz der Seite am Feld.
- Ändern betrifft nur die genannten Felder: Das Formular erhält den gespeicherten Stand, darüber den Inhalt.
- Telefon, Adresse und Bankdaten liegen verschlüsselt. Bankdaten gehören zum Sitzungsgeld: Wer „Sitzungsgeld verwalten“
  nicht hat, ändert sie nicht und nennt sie nicht (sonst 403). Ändert sich das Empfängerkonto, stehen genehmigte
  Auszahlungen wieder auf „Ausstehend“ (``allowance_service.reset_approvals_after_account_change``); die Quittung nennt
  ihre Zahl (``reset_approvals``).
- Drehscheibe (Issue #860): ``ris.person.changed`` über ``hub_events.track``, nur mit Feldern der Schnittstelle.
- Prüfprotokoll: Die Model-Signale schreiben die Einträge (``audit.im_befehl`` nennt die Person des Befehls).
"""

from __future__ import annotations

import datetime
from typing import Any, Final

from django import forms
from django.utils import timezone

from apps.common.feldverschluesselung import Unlesbar
from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..models import PERSON_FELDER, SessionPerson
from ..services import allowance_service
from . import Kontext, befehl

ANLEGEN: Final = "session.person.create"
AENDERN: Final = "session.person.update"
DEAKTIVIEREN: Final = "session.person.deactivate"
REAKTIVIEREN: Final = "session.person.reactivate"
RECHT: Final = "person.bearbeiten"
#: Recht für Bankdaten (Sitzungsgeld)
BANKRECHT: Final = "person.bankdaten_sehen"
BANKFELDER: Final = ("bank_account_holder", "bank_iban", "bank_bic")
UNBEKANNT: Final = "Die Person ist nicht bekannt."
KEIN_BANKRECHT: Final = "Bankdaten ändern nur Personen mit dem Recht „Bankdaten von Personen sehen und ändern“."
NICHT_LESBAR: Final = (
    "Kontakt- oder Bankdaten dieser Person sind gerade nicht lesbar (Schlüsseltresor). Bitte später erneut speichern."
)


class SessionPersonForm(forms.ModelForm):  # type: ignore[type-arg]
    """
    Personen-Formular mit verschlüsselten Kontakt-/Bankfeldern (Issue #27).

    Sicherheit: Telefon, Adresse und Bankdaten werden ausschließlich über
    die generierten Verschlüsselungs-Accessoren gelesen/geschrieben
    (AES-256-GCM mit Tenant-Key) — niemals als Klartext-Modelfelder.
    Bankdaten sind nur für Berechtigte (manage_allowances) sichtbar.

    Kontaktdaten veröffentlichen (Issue #319): Die E-Mail erscheint in der OParl-Schnittstelle nur mit
    Kennzeichen, Datum und Nachweis der Einwilligung. Ohne Kennzeichen entfallen Datum und Nachweis.
    """

    phone = forms.CharField(label="Telefon", required=False, max_length=100)
    address = forms.CharField(label="Adresse", required=False, widget=forms.Textarea(attrs={"rows": 2}))
    bank_account_holder = forms.CharField(label="Kontoinhaber/in", required=False, max_length=200)
    bank_iban = forms.CharField(label="IBAN", required=False, max_length=42)
    bank_bic = forms.CharField(label="BIC", required=False, max_length=15)  # mit Leerzeichen, gespeichert ohne

    class Meta:
        model = SessionPerson
        fields = [
            "title",
            "form_of_address",
            "given_name",
            "family_name",
            "email",
            "contact_publish",
            "contact_consent_date",
            "contact_consent_evidence",
            "delivery_channel",
            # Widerspruch gegen Bild- und Tonaufnahmen (Issue #757)
            "recording_objection",
            "recording_objection_date",
            # Ämter erst ab 18 (Issue #757)
            "adult_from",
            "is_active",
            "start_date",
            "end_date",
        ]

    def __init__(self, *args: Any, show_bank_fields: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Zustellweg (Issue #225): ohne Angabe bleibt es bei E-Mail (Importe, ältere Formulare)
        self.fields["delivery_channel"].required = False
        # Datum als ISO-Text vorbelegen, damit das Datumsfeld des Browsers es anzeigt
        for name in ("contact_consent_date", "recording_objection_date", "adult_from"):
            value = getattr(self.instance, name) if self.instance.pk else None
            if value:
                self.initial[name] = value.isoformat()
        self.show_bank_fields = show_bank_fields
        #: Hat dieses Speichern das Empfängerkonto einer vorhandenen Person geändert? (nach ``save``)
        self.bank_account_changed = False
        if not show_bank_fields:
            for field in ("bank_account_holder", "bank_iban", "bank_bic"):
                del self.fields[field]
        # Entschlüsselte Werte vorbelegen (nur bei bestehender Person)
        if self.instance.pk:
            self.fields["phone"].initial = self.instance.get_phone_decrypted()
            self.fields["address"].initial = self.instance.get_address_decrypted()
            if show_bank_fields:
                self.fields["bank_account_holder"].initial = self.instance.get_bank_account_holder_decrypted()
                self.fields["bank_iban"].initial = self.instance.get_bank_iban_decrypted()
                self.fields["bank_bic"].initial = self.instance.get_bank_bic_decrypted()

    def clean_delivery_channel(self) -> str:
        return str(self.cleaned_data.get("delivery_channel") or "email")

    def clean_bank_iban(self) -> str:
        # IBAN und BIC gehen in die SEPA-Datei: dieselbe Prüfung wie beim Auftraggeberkonto (allowance_service)
        iban = allowance_service.normalize_account_code(self.cleaned_data.get("bank_iban"))
        problem = allowance_service.iban_problem(iban) if iban else ""
        if problem:
            raise forms.ValidationError(f"Die IBAN ist ungültig: {problem}.")
        return iban

    def clean_bank_bic(self) -> str:
        bic = allowance_service.normalize_account_code(self.cleaned_data.get("bank_bic"))
        if bic and not allowance_service.valid_bic(bic):
            raise forms.ValidationError(
                "Die BIC ist ungültig: 8 oder 11 Zeichen, z. B. COBADEFFXXX. Ohne BIC das Feld bitte leer lassen."
            )
        return bic

    def clean(self) -> dict[str, Any]:
        super().clean()
        cleaned = self.cleaned_data
        start, end = cleaned.get("start_date"), cleaned.get("end_date")
        if start is not None and end is not None and end < start:
            self.add_error("end_date", "Das Mandatsende liegt vor dem Mandatsbeginn.")
        # Ohne Widerspruch kein Datum; ein Widerspruch in der Zukunft ist ein Tippfehler
        objection_date = cleaned.get("recording_objection_date")
        if not cleaned.get("recording_objection"):
            cleaned["recording_objection_date"] = None
        elif objection_date is not None and objection_date > timezone.localdate():
            self.add_error("recording_objection_date", "Der Widerspruch kann nicht in der Zukunft liegen.")
        if not cleaned.get("contact_publish"):
            cleaned["contact_consent_date"] = None
            cleaned["contact_consent_evidence"] = ""
            return cleaned
        if not cleaned.get("email") and "email" not in self.errors:
            self.add_error("email", "Ohne E-Mail-Adresse gibt es nichts zu veröffentlichen.")
        consent_date = cleaned.get("contact_consent_date")
        if consent_date is None and "contact_consent_date" not in self.errors:
            self.add_error("contact_consent_date", "Bitte das Datum der Einwilligung angeben.")
        elif consent_date is not None and consent_date > timezone.localdate():
            self.add_error("contact_consent_date", "Die Einwilligung kann nicht in der Zukunft liegen.")
        evidence = (cleaned.get("contact_consent_evidence") or "").strip()
        if not evidence:
            self.add_error("contact_consent_evidence", "Bitte angeben, wo die Einwilligung nachgewiesen ist.")
        cleaned["contact_consent_evidence"] = evidence
        return cleaned

    def save(self, commit: bool = True) -> SessionPerson:
        person = super().save(commit=False)
        if not person.contact_publish:
            # Ohne Kennzeichen keine Einwilligungsangaben (auch wenn das Formular die Felder nicht mitschickt)
            person.contact_consent_date, person.contact_consent_evidence = None, ""
        person.set_phone_encrypted(self.cleaned_data.get("phone", ""))
        person.set_address_encrypted(self.cleaned_data.get("address", ""))
        if self.show_bank_fields:
            konto_vorher = allowance_service.bank_account(person)
            person.set_bank_account_holder_encrypted(self.cleaned_data.get("bank_account_holder", ""))
            person.set_bank_iban_encrypted(self.cleaned_data.get("bank_iban", ""))
            person.set_bank_bic_encrypted(self.cleaned_data.get("bank_bic", ""))
            # Auch das erste Eintragen zählt: Eine Position ohne Konto ist genehmigt, aber noch nicht überweisbar
            self.bank_account_changed = not person._state.adding and konto_vorher != allowance_service.bank_account(
                person
            )
        if commit:
            person.save()
        gespeichert: SessionPerson = person
        return gespeichert


@befehl(ANLEGEN, recht=RECHT)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Person anlegen."""
    person = SessionPerson(tenant=kontext.tenant)
    _speichern(kontext, person)
    return kontext.quittung(person)


@befehl(AENDERN, recht=RECHT)
def aendern(kontext: Kontext) -> HandlerResult:
    """Person ändern; nur die genannten Felder ändern sich."""
    person = kontext.hole(SessionPerson, kontext.inhalt["person"], meldung=UNBEKANNT, sperren=True)
    verfallen = _speichern(kontext, person)
    return kontext.quittung(person, reset_approvals=verfallen)


@befehl(DEAKTIVIEREN, recht=RECHT)
def deaktivieren(kontext: Kontext) -> HandlerResult:
    """Person deaktivieren statt löschen; Historie und Mitgliedschaften bleiben."""
    return _aktiv(kontext, False)


@befehl(REAKTIVIEREN, recht=RECHT)
def reaktivieren(kontext: Kontext) -> HandlerResult:
    """Deaktivierte Person reaktivieren."""
    return _aktiv(kontext, True)


def _aktiv(kontext: Kontext, aktiv: bool) -> HandlerResult:
    person = kontext.hole(SessionPerson, kontext.inhalt["person"], meldung=UNBEKANNT, sperren=True)
    if person.is_active != aktiv:
        with hub_events.track(kontext.tenant) as tracked:
            tracked.person(person)
            person.is_active = aktiv
            person.save(update_fields=["is_active", "updated_at"])
    return kontext.quittung(person, is_active=person.is_active)


def _speichern(kontext: Kontext, person: SessionPerson) -> int:
    """Formular mit gespeichertem Stand und Inhalt prüfen und speichern; Zahl der verfallenen Genehmigungen."""
    bank = BANKRECHT in kontext.rechte
    if not bank and any(feld in kontext.inhalt for feld in BANKFELDER):
        raise CommandError.of(403, "keine-berechtigung", KEIN_BANKRECHT)
    neu = person._state.adding
    if not neu and any(isinstance(getattr(person, feld), Unlesbar) for feld in PERSON_FELDER):
        # Sonst machte das Formular aus dem nicht lesbaren Wert einen leeren und überschriebe den Geheimtext (#1696)
        raise CommandError.of(409, "nicht-lesbar", NICHT_LESBAR)
    # Auch beim Anlegen: Ohne Angabe gelten die Vorgaben des Modells (aktiv, Zustellung per E-Mail)
    daten = formulardaten(person, bank=bank)
    daten.update({feld: wert for feld, wert in kontext.inhalt.items() if feld != "person"})
    form = SessionPersonForm(data=daten, instance=person, show_bank_fields=bank)
    if not form.is_valid():
        raise CommandError.rules(
            [("" if feld == "__all__" else feld, str(text)) for feld, texte in form.errors.items() for text in texte]
        )
    with hub_events.track(kontext.tenant) as tracked:
        tracked.person(form.instance, created=neu)
        gespeichert = form.save()
    if not form.bank_account_changed:
        return 0
    return allowance_service.reset_approvals_after_account_change(gespeichert, kontext.session_user)


def formulardaten(person: SessionPerson, *, bank: bool) -> dict[str, Any]:
    """Gespeicherter Stand einer Person in den Feldern des Formulars (Kontakt- und Bankdaten entschlüsselt)."""
    # Die Zugriffe auf verschlüsselte Felder erzeugt das Modell zur Laufzeit
    verschluesselt: Any = person
    daten: dict[str, Any] = {}
    for feld in SessionPersonForm.Meta.fields:
        wert = getattr(person, feld)
        daten[feld] = wert.isoformat() if isinstance(wert, datetime.date) else wert
    daten["phone"] = verschluesselt.get_phone_decrypted()
    daten["address"] = verschluesselt.get_address_decrypted()
    if bank:
        daten["bank_account_holder"] = verschluesselt.get_bank_account_holder_decrypted()
        daten["bank_iban"] = verschluesselt.get_bank_iban_decrypted()
        daten["bank_bic"] = verschluesselt.get_bank_bic_decrypted()
    return daten


def inhalt_aus_formular(form: SessionPersonForm) -> dict[str, Any]:
    """Gültige Werte des Formulars der Seite in der Form des Vertrags (Daten als ISO-Datum, leer als ``None``)."""
    inhalt: dict[str, Any] = {}
    for feld, wert in form.cleaned_data.items():
        if isinstance(wert, datetime.date):
            inhalt[feld] = wert.isoformat()
        elif wert is None or isinstance(wert, bool | str):
            inhalt[feld] = wert
    return inhalt
