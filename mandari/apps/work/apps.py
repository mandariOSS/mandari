# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Work module app configuration.

The Work module provides a collaborative workspace for political organizations
including meetings preparation, motion management, faction meetings, and tasks.
"""

from django.apps import AppConfig


class WorkConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.work"
    label = "work"
    verbose_name = "Work Portal"

    def ready(self):
        # Änderungshistorie (Audit) für Fraktionssitzungen registrieren (Issue #66)
        from apps.work.faction import audit as faction_audit

        faction_audit.register()

        # Neue Organisation bekommt ihre Standard-Sitzungsart „Fraktionssitzung“ (Issue #1231)
        from apps.work.faction import sitzungsarten

        sitzungsarten.register()

        # Neue und reaktivierte Mitglieder, neue Rollen und Gremien: in kommende Fraktionssitzungen eintragen (Issue #1288)
        from apps.work.faction import teilnahme

        teilnahme.register()

        # Protokollkette: Die vorherige Sitzung ist der Termin davor, auch nach Absagen, Verschieben, Löschen (Issue #1295)
        from apps.work.faction import kette

        kette.register()

        # Vorlagen aus dem RIS für eine neu angelegte Fraktionssitzung vorschlagen (Issue #1826)
        from apps.work.faction import ris_vorschlaege

        ris_vorschlaege.register()

        # Durchlauf der Vorlage (Issue #1839): Aufgaben „Position vorschlagen“ folgen Beschluss und Wegfall des TOPs
        from apps.work.durchlauf import zustaendigkeit

        zustaendigkeit.register()

        # Dokument-Freigaben beim Entfernen einer Mitgliedschaft aufräumen
        from apps.work.motions import signals as motion_signals

        motion_signals.register()

        # Entzug von Freigaben, Mitgliedschaften und Rechten wirkt sofort in geöffneten Bearbeitungen (Issue #582)
        from apps.work.motions import freigaben

        freigaben.register()

        # Mitgliedschaft gelöscht: persönliche Einträge weg, Organisationsinhalte bleiben (Issue #420)
        from apps.work.organization import member_data

        member_data.register()

        # Mitgliedschaft deaktiviert: Geräte der Ende-zu-Ende-Verschlüsselung entfallen (Issue #1697)
        from apps.work.e2e import signale as e2e_signale

        e2e_signale.register()

        # Verknüpfungen mit Tagesordnungspunkten: fachlichen Anker beim Verknüpfen festhalten (Issue #547)
        from apps.work.ris import verknuepfungen

        verknuepfungen.register()

        # Suche über die eigenen Inhalte: Änderungen als work.content.changed melden, nur mit WORK_SUCHE=aktiv (#1698)
        from apps.work.suche import ereignisse as suche_ereignisse

        suche_ereignisse.register()

        # Sichtschutz für Nichtöffentliches: jede Anmeldung beginnt verdeckt (Issue #1201)
        from apps.work import sichtschutz

        sichtschutz.register()

        # Eigene Anwendungen einer Organisation über die Anmeldung von mandari: Art bei der Plattform anmelden (#1591).
        # Abgeschaltet (MODUL_WORK=aus, #1594) gibt es keine; Anwendungen einer Organisation erhalten dann keinen Scope.
        from apps.common import module

        if module.aktiv(module.WORK):
            from apps.work.organization import anwendungen

            anwendungen.register()

            # Echtzeit-Aktualisierung (Issue #1821): Themen, ihre Prüfung und die Modelle, die Änderungen melden.
            # Abgeschaltet gibt es keine Work-Themen und damit keine Abos (Abschaltvertrag, apps/common/module.py)
            from apps.work import echtzeit

            echtzeit.register()

            # Befehle der Befehlsschicht (Issue #1590): Mandantenbereich der Schnittstelle und Befehle von Work
            from apps.work.befehle import register as befehle_anmelden

            befehle_anmelden()

            # Abfragen anderer Module an Work (Issue #152): Session prüft daran eine gemeldete Fraktionssitzung
            from apps.work import auskunft  # noqa: F401 – der Import meldet die Abfragen an

            # Abfragen von Work in der gemeinsamen Schnittstelle (Issue #1591, Scope work:lesen)
            from apps.work.abfragen import BEREICH as ABFRAGEN
            from hub.api.openapi import register_area

            register_area(ABFRAGEN)

            # Öffentliche Sitzungen der Fraktionen ohne Anmeldung, Nachfolger der Fraktions-API v1 (Issue #1590)
            from apps.work.abfragen_oeffentlich import BEREICH as OEFFENTLICH

            register_area(OEFFENTLICH)

        # Demo nach der Frist gelöscht: Datenexporte außerhalb der Dateifelder mit entfernen (Issue #1575)
        from apps.tenants import demo
        from apps.work.files import remove_organization_exports_on_commit

        demo.beim_loeschen_melden(remove_organization_exports_on_commit)

        # Benachrichtigungsmails im Postausgang: vor jedem Versand prüfen, ob die Empfängerin sie noch bekommen darf
        # (deaktiviert, Bezug verloren; Issue #529)
        from apps.common import mail
        from apps.work import background_tasks

        mail.vor_dem_versand(background_tasks.MAILART, background_tasks.benachrichtigungsmail_zustellen)
