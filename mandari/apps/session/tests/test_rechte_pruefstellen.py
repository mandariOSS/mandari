# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfstellen der Session-Views und ihre Katalogrechte (Issue #772, #775).

Jede geroutete Session-View prüft Rechte des Katalogs (``permission_required``, je Aktion ``ACTION_PERMS``). Ein
bisheriger Rechtename wie ``edit_papers`` steht dabei für sein Leitrecht. Hier steht, welche Stelle mehr oder etwas
anderes als ein Leitrecht prüft: Ein Einzelrecht der Rollenmatrix wirkt nur, wenn seine Stelle genau dieses Recht
verlangt und nicht das bisherige Sammelhäkchen.

Was erst der Inhalt zeigt, steht in :data:`IM_INHALT` – etwa die Rücknahme einer Vorlage im Bearbeiten-Formular oder
die Absage einer Sitzung; der Befehl prüft es. Außerdem: Jedes Recht mit Herkunft hat eine Prüfstelle oder steht mit
Begründung in :data:`OHNE_VIEW`; jedes Recht ohne Herkunft steht in :data:`NEUE_FUNKTIONEN`, und keine heutige Stelle
entspricht ihm.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.urls import URLResolver, get_resolver

from apps.session.einstellungen import ALLE as EINSTELLUNGSRECHTE
from apps.session.permissions import SessionPermissionMixin
from apps.session.rechte import katalog

#: Stelle (``modul.View`` bzw. ``modul.View:aktion``) → Rechte, die sie heute gewährt
ZUORDNUNG: dict[str, set[str]] = {
    # Sitzung
    "meetings.MeetingUpdateView": {"sitzung.bearbeiten", "sitzung.absagen"},
    "calendar.MeetingPlanView": {"sitzung.planen"},
    "invitations.MeetingInvitationView": {"sitzung.laden"},
    "invitation_responses.MeetingSerialLetterView": {"sitzung.laden", "sitzung.anwesenheit_fuehren"},
    "invitation_responses.MeetingInvitationReminderView": {"sitzung.laden"},
    "invitation_responses.MeetingLettersSentView": {"sitzung.laden"},
    "invitation_responses.MeetingInvitationStatusView": {"sitzung.laden"},
    "invitation_responses.MeetingInvitationProofView": {"sitzung.laden"},
    "invitation_responses.MeetingResponseEntryView": {"sitzung.laden", "sitzung.anwesenheit_fuehren"},
    # Tagesordnung
    "agenda.AgendaTemplateApplyView": {"tagesordnung.bearbeiten"},
    "agenda.AgendaItemCreateView": {"tagesordnung.bearbeiten"},
    "agenda.AgendaItemUpdateView": {"tagesordnung.bearbeiten"},
    "agenda.AgendaItemDeleteView": {"tagesordnung.bearbeiten"},
    "agenda.AgendaItemMoveView": {"tagesordnung.bearbeiten"},
    "agenda.AgendaItemWithdrawView": {"tagesordnung.bearbeiten"},
    "agenda.AgendaReorderView": {"tagesordnung.bearbeiten"},
    # Vorlage: Rücknahme und Rückkehr in den Entwurf im Bearbeiten-Formular (Status „Zurückgezogen“)
    "papers.PaperUpdateView": {"vorlage.bearbeiten", "vorlage.zurueckziehen"},
    "papers.PaperWorkflowView:submit": {"vorlage.einreichen"},
    "papers.PaperWorkflowView:approve": {"vorlage.freigeben"},
    "papers.PaperWorkflowView:reject": {"vorlage.zurueckweisen"},
    "consultations.ConsultationScheduleView": {"vorlage.terminieren"},
    "consultations.ConsultationForwardView": {"vorlage.terminieren"},
    "cosign.CosignatureActionView": {"vorlage.mitzeichnen"},
    "cosign.MyCosignaturesView": {"vorlage.mitzeichnen"},
    # Antrag, Anfrage: Status, Zielgremium und Vermerke
    "applications.ApplicationProcessView": {"antrag.eingang_bearbeiten", "antrag.zuweisen"},
    # Niederschrift
    "protocols.ProtocolWorkflowView:submit": {"niederschrift.bearbeiten"},
    "protocols.ProtocolWorkflowView:reject": {"niederschrift.genehmigen"},
    "protocols.ProtocolWorkflowView:approve": {"niederschrift.genehmigen"},
    "protocols.ProtocolWorkflowView:publish": {"niederschrift.veroeffentlichen"},
    "protocols.ProtocolWorkflowView:unpublish": {"niederschrift.veroeffentlichen"},
    "protocols.ProtocolCorrectionView": {"niederschrift.berichtigen"},
    "protocols.ProtocolCorrectionDecisionView": {"niederschrift.berichtigen"},
    # Beschluss
    "resolutions.ResolutionRegisterView": {"beschluss.sehen"},
    "resolutions.ResolutionCsvExportView": {"beschluss.sehen"},
    "resolutions.ResolutionExtractPdfView": {"beschluss.sehen"},
    "resolutions.ResolutionMeetingPdfView": {"beschluss.sehen"},
    "resolutions.ResolutionTrackingUpdateView": {"beschluss.umsetzung_bearbeiten"},
    "resolutions.ResolutionForwardingCreateView": {"beschluss.auszug_uebergeben"},
    # Umlaufverfahren
    "voting.CircularListView": {"umlauf.sehen"},
    "voting.CircularDetailView": {"umlauf.sehen"},
    "voting.CircularCreateView": {"umlauf.anlegen"},
    "voting.CircularVoteView": {"umlauf.stimmen_erfassen"},
    "voting.CircularCloseView": {"umlauf.feststellen"},
    # Person, Besetzung, Gremium, Körperschaft
    "persons.PersonListView": {"person.sehen"},
    "persons.PersonDetailView": {"person.sehen", "person.kontaktdaten_sehen"},
    "persons.PersonCreateView": {"person.bearbeiten"},
    "persons.PersonUpdateView": {"person.bearbeiten"},
    "persons.PersonDeactivateView": {"person.bearbeiten"},
    "memberships.MembershipCreateView": {"person.bearbeiten"},
    "memberships.MembershipUpdateView": {"person.bearbeiten"},
    "memberships.MembershipEndView": {"person.bearbeiten"},
    "memberships.MembershipSuccessionView": {"person.bearbeiten"},
    "organizations.OrganizationListView": {"gremium.sehen"},
    "organizations.OrganizationDetailView": {"gremium.sehen"},
    "bodies.BodyListView": {"koerperschaft.verwalten"},
    "bodies.BodyCreateView": {"koerperschaft.verwalten"},
    "bodies.BodyUpdateView": {"koerperschaft.verwalten"},
    "bodies.BodyDefaultView": {"koerperschaft.verwalten"},
    "meeting_formats.BodyLocalRulesView": {"koerperschaft.verwalten"},
    # Sitzungsgeld, Pauschalen
    "allowances.AllowanceListView": set(katalog.SITZUNGSGELD),
    "allowances.AllowanceYearView": set(katalog.SITZUNGSGELD_POSTEN),
    "allowances.AllowanceNoticePdfView": set(katalog.SITZUNGSGELD_POSTEN),
    "allowances.AllowanceCertificateView": set(katalog.SITZUNGSGELD_POSTEN),
    "monthly_allowances.MonthlyAllowanceView": set(katalog.SITZUNGSGELD),
    "entschaedigung.FraktionssitzungenView": set(katalog.SITZUNGSGELD_POSTEN),
    "auszahlung.UeberweisungenView": set(katalog.SITZUNGSGELD_POSTEN),
    "allowances.AllowanceRateSaveView": {"sitzungsgeld.saetze_verwalten"},
    "allowances.AllowanceRateDeleteView": {"sitzungsgeld.saetze_verwalten"},
    "allowances.AllowanceDebtorSaveView": {"sitzungsgeld.saetze_verwalten"},
    "entschaedigung.RegelSpeichernView": {"sitzungsgeld.saetze_verwalten"},
    "entschaedigung.RegelBeendenView": {"sitzungsgeld.saetze_verwalten"},
    "entschaedigung.RegelLoeschenView": {"sitzungsgeld.saetze_verwalten"},
    "entschaedigung.FraktionssitzungAnerkennenView": {"sitzungsgeld.pruefen"},
    "entschaedigung.FraktionssitzungAblehnenView": {"sitzungsgeld.pruefen"},
    "finanzverfahren.UebergabeView": {"sitzungsgeld.exportieren"},
    "allowances.AllowanceApproveView": {"sitzungsgeld.anordnen"},
    "allowances.AllowanceCsvExportView": {"sitzungsgeld.exportieren"},
    "allowances.AllowanceSepaExportView": {"sitzungsgeld.exportieren"},
    "monthly_allowances.MonthlyRateSaveView": {"sitzungsgeld.saetze_verwalten"},
    "monthly_allowances.MonthlyRateDeleteView": {"sitzungsgeld.saetze_verwalten"},
    "monthly_allowances.MonthlyApproveView": {"sitzungsgeld.anordnen"},
    "monthly_allowances.MonthlyCsvExportView": {"sitzungsgeld.exportieren"},
    "monthly_allowances.MonthlySepaExportView": {"sitzungsgeld.exportieren"},
    # Abläufe
    "approvals.FourEyesSettingsView": {"ablauf.verwalten"},
    "approvals.ProtocolApprovalSettingsView": {"ablauf.verwalten"},
    "cosign.CosignSettingsView": {"ablauf.verwalten"},
    "cosign.CosignRuleManageView": {"ablauf.verwalten"},
    # Rollen, Konten, Vertretungen (Amtszuordnung der Mitzeichnung wird mit #775 eine Zuweisung)
    "roles.RoleListView": {"konto.rollen_verwalten"},
    "roles.RoleSaveView": {"konto.rollen_verwalten"},
    "roles.RoleDeleteView": {"konto.rollen_verwalten"},
    "settings.UserListView": {"konto.verwalten", "konto.rollen_verwalten"},
    "settings.UserInviteView": {"konto.verwalten", "konto.rollen_verwalten"},
    "settings.UserRolesUpdateView": {"konto.rollen_verwalten"},
    "cosign.DepartmentAssignmentView": {"konto.rollen_verwalten"},
    "settings.ScopedPermissionsView": {"konto.rollen_verwalten"},
    "settings.UserAssignmentsView": {"konto.rollen_verwalten"},
    "settings.UserAssignmentRevokeView": {"konto.rollen_verwalten"},
    "mandatsrechte.PersonAccessView": {"konto.rollen_verwalten"},
    "approvals.DelegationListView": {"konto.vertretungen_verwalten"},
    "approvals.DelegationCreateView": {"konto.vertretungen_verwalten"},
    "approvals.DelegationRevokeView": {"konto.vertretungen_verwalten"},
    # Einstellungen, Schnittstellen, Veröffentlichung
    "api_tokens.APITokenListView": {"einstellung.schnittstellen_verwalten"},
    "api_tokens.APITokenCreateView": {"einstellung.schnittstellen_verwalten"},
    "api_tokens.APITokenRenewView": {"einstellung.schnittstellen_verwalten"},
    "api_tokens.APITokenRevokeView": {"einstellung.schnittstellen_verwalten"},
    "finanzverfahren.FinanzverfahrenEinstellungenView": {"einstellung.schnittstellen_verwalten"},
    "protokolldienst.ProtokolldienstEinstellungenView": {"einstellung.schnittstellen_verwalten"},
    "anwendungen.OidcApplicationsView": {"einstellung.schnittstellen_verwalten"},
    "ablage.AblageEinstellungenView": {"einstellung.schnittstellen_verwalten"},
    "settings.OParlAccessView": {"einstellung.schnittstellen_verwalten"},
    "settings.OParlLicenseView": {"einstellung.schnittstellen_verwalten"},
    "settings.ImplementationPublishView": {"einstellung.veroeffentlichung_verwalten"},
    "settings.InsightPublishView": {"einstellung.veroeffentlichung_verwalten"},
    "settings.PortalPublicationEndView": {"einstellung.veroeffentlichung_verwalten"},
    # Übersicht: mit jedem Recht, das eine Seite der Einstellungen öffnet
    "settings.SettingsView": set(EINSTELLUNGSRECHTE),
    "antwortfristen.ResponsePeriodSettingsView": {
        "einstellung.verwalten",
        "einstellung.veroeffentlichung_verwalten",
    },
}

#: Rechte einer Stelle, die erst der Inhalt zeigt (der Befehl bzw. ein Abschnitt der Seite prüft sie)
IM_INHALT: dict[str, set[str]] = {
    "meetings.MeetingUpdateView": {"sitzung.absagen"},
    "papers.PaperUpdateView": {"vorlage.zurueckziehen"},
    "applications.ApplicationProcessView": {"antrag.zuweisen"},
    "persons.PersonDetailView": {"person.kontaktdaten_sehen"},
    "settings.UserInviteView": {"konto.rollen_verwalten"},
}

#: Geroutete Views ohne eigenes Häkchen: Sie prüfen das Objekt, zu dem sie gehören
OHNE_KLASSENRECHT: dict[str, str] = {
    "files.FileUploadView": "Anlage hochladen: Bearbeitungsrecht am Ziel (Vorlage, Sitzung, TOP) samt Geltungsbereich",
    "files.FileDownloadView": "Anlage öffnen: sichtbar genau wie die Vorlage, die Sitzung oder der TOP dazu",
    "files.FileUpdateView": "Anlage kennzeichnen: Bearbeitungsrecht am Objekt, zu dem sie gehört",
    "files.FileReplaceView": "Anlage ersetzen: Bearbeitungsrecht am Objekt, zu dem sie gehört",
    "files.FileDeleteView": "Anlage löschen: Bearbeitungsrecht am Objekt, zu dem sie gehört",
    "files.FileVersionListView": "Verlauf einer Anlage: sichtbar genau wie die Anlage selbst",
    "files.FileVersionDownloadView": "frühere Fassung einer Anlage: sichtbar genau wie die Anlage selbst",
    "vertraulichkeit.ConfidentialAccessView": "Kreis einer Vorlage, eines TOPs oder einer Anlage: Recht je Art, Kreis",
}

#: Rechte mit Herkunft ohne eigene View-Prüfstelle → wo sie heute wirken
OHNE_VIEW: dict[str, str] = {
    "sitzung.noe_sehen": "Prüfungen in Views, Diensten und visible_to() (view_non_public_meetings)",
    "vorlage.noe_sehen": "Prüfungen in Views, Diensten und visible_to() (view_non_public_papers)",
    "niederschrift.noe_sehen": "nichtöffentliche Teile der Niederschrift (view_non_public_meetings)",
    "person.bankdaten_sehen": "Bankdaten in Person und Betroffenenauskunft",
    "einstellung.api_nutzen": "Session-API (access_api)",
    "einstellung.oparl_lesen": "ohne Wirkung: die OParl-Schnittstelle ist öffentlich",
    "sitzung.loeschen": "keine Prüfstelle: das Häkchen prüft heute keine Stelle",
    "vorlage.loeschen": "keine Prüfstelle: das Häkchen prüft heute keine Stelle",
    "antrag.beantworten": "Befehle session.application.* des Geschäftsgangs (Issue #1769) oder federführendes Amt",
}

#: Rechte ohne Herkunft: Die Funktion gibt es noch nicht; bis zur Rollenmatrix nur in der Administrator-Vollmacht
NEUE_FUNKTIONEN: dict[str, str] = {
    "tagesordnung.benehmen_erklaeren": "Benehmen bzw. Einvernehmen zur Tagesordnung (Ablauf-Regelwerk)",
    "tagesordnung.freigeben": "Freigabe der Tagesordnung als Station (Ablauf-Regelwerk)",
    "vorlage.veroeffentlichen": "keine eigene Aktion: öffentlich wird eine Vorlage mit der Freigabe",
    "niederschrift.unterzeichnen": "Unterzeichnung der Niederschrift als Station",
    "ablauf.station_uebersteuern": "Station eines Ablaufs übersteuern (Ablauf-Regelwerk)",
    "konto.rechteauskunft": "Rechteauskunft (#776)",
}


def _views() -> dict[str, type[SessionPermissionMixin]]:
    """Geroutete Views mit Häkchenprüfung, Schlüssel ``modul.View``."""
    gefunden: dict[str, type[SessionPermissionMixin]] = {}

    def laufen(muster: list[Any]) -> None:
        for eintrag in muster:
            if isinstance(eintrag, URLResolver):
                laufen(eintrag.url_patterns)
                continue
            klasse = getattr(eintrag.callback, "view_class", None)
            if klasse is not None and issubclass(klasse, SessionPermissionMixin):
                assert klasse.__module__.startswith("apps.session.views."), klasse
                gefunden[f"{klasse.__module__.rsplit('.', 1)[1]}.{klasse.__name__}"] = klasse

    laufen(get_resolver().url_patterns)
    return gefunden


def _pruefstellen() -> dict[str, set[str]]:
    """Stelle → Katalogrechte, die sie prüft (bei Aktionen je Aktion); ein bisheriger Name steht für sein Leitrecht."""
    stellen: dict[str, set[str]] = {}
    for name, klasse in _views().items():
        aktionen = getattr(klasse, "ACTION_PERMS", None)
        if aktionen:
            stellen.update({f"{name}:{aktion}": {recht} for aktion, recht in aktionen.items()})
            continue
        rechte = klasse.permission_required
        if rechte is None:
            continue
        stellen[name] = {rechte} if isinstance(rechte, str) else set(rechte)
    return {name: {katalog.LEITRECHTE.get(recht, recht) for recht in rechte} for name, rechte in stellen.items()}


def _rechte_der_stelle(stelle: str, geprueft: set[str]) -> set[str]:
    return geprueft | IM_INHALT.get(stelle, set())


@pytest.fixture(scope="module")
def pruefstellen() -> dict[str, set[str]]:
    return _pruefstellen()


def test_views_gefunden(pruefstellen: dict[str, set[str]]) -> None:
    assert len(pruefstellen) > 150
    assert {"papers.PaperUpdateView", "meetings.MeetingUpdateView", "papers.PaperWorkflowView:approve"} <= set(
        pruefstellen
    )


def test_jede_stelle_prueft_genau_ihr_recht(pruefstellen: dict[str, set[str]]) -> None:
    """Eingetragene Stellen prüfen genau das Eingetragene; ohne Eintrag bleibt es bei Leitrechten (Issue #775)."""
    leitrechte = set(katalog.LEITRECHTE.values())
    abweichend = {
        stelle: sorted(rechte)
        for stelle, rechte in sorted(pruefstellen.items())
        if (
            _rechte_der_stelle(stelle, rechte) != ZUORDNUNG[stelle] if stelle in ZUORDNUNG else not rechte <= leitrechte
        )
    }
    assert not abweichend


def test_zuordnung_ohne_veraltete_eintraege(pruefstellen: dict[str, set[str]]) -> None:
    assert set(ZUORDNUNG) <= set(pruefstellen) and set(IM_INHALT) <= set(ZUORDNUNG)
    for rechte in ZUORDNUNG.values():
        assert rechte and rechte <= set(katalog.KATALOG)


def test_views_ohne_klassenrecht_sind_benannt() -> None:
    ohne = {
        name
        for name, klasse in _views().items()
        if klasse.permission_required is None and not getattr(klasse, "ACTION_PERMS", None)
    }
    assert ohne == set(OHNE_KLASSENRECHT)


def test_jedes_recht_mit_herkunft_hat_eine_pruefstelle(pruefstellen: dict[str, set[str]]) -> None:
    genutzt = set().union(*(_rechte_der_stelle(stelle, rechte) for stelle, rechte in pruefstellen.items()))
    mit_herkunft = {recht.kennung for recht in katalog.RECHTE if recht.herkunft}
    assert not genutzt & set(OHNE_VIEW)
    assert genutzt | set(OHNE_VIEW) == mit_herkunft


def test_rechte_ohne_herkunft_gibt_es_heute_nicht(pruefstellen: dict[str, set[str]]) -> None:
    ohne_herkunft = {recht.kennung for recht in katalog.RECHTE if recht.herkunft is None}
    assert ohne_herkunft == set(NEUE_FUNKTIONEN)
    genutzt = set().union(*(_rechte_der_stelle(stelle, rechte) for stelle, rechte in pruefstellen.items()))
    assert not genutzt & ohne_herkunft


def test_ruecknahme_und_absage_folgen_aus_dem_bearbeiten() -> None:
    """Rücknahme einer Vorlage und Absage einer Sitzung gibt es heute mit dem Bearbeiten-Häkchen."""
    assert katalog.KATALOG["vorlage.zurueckziehen"].herkunft == "edit_papers"
    assert katalog.KATALOG["sitzung.absagen"].herkunft == "edit_meetings"
    assert katalog.KATALOG["sitzung.loeschen"].herkunft == "delete_meetings"
    assert {"vorlage.zurueckziehen"} <= katalog.rechte_aus_haekchen(["edit_papers"])
    assert {"sitzung.absagen", "sitzung.planen"} <= katalog.rechte_aus_haekchen(["edit_meetings"])
    assert "sitzung.absagen" not in katalog.rechte_aus_haekchen(["delete_meetings"])
