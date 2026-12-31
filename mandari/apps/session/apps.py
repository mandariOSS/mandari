# SPDX-License-Identifier: AGPL-3.0-or-later
"""Session app configuration."""

import contextlib

from django.apps import AppConfig


class SessionConfig(AppConfig):
    """Configuration for the Session RIS app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.session"
    verbose_name = "Session RIS"
    verbose_name_plural = "Session RIS"

    def ready(self):
        """Initialize app when Django starts."""
        # Import signals to register them
        with contextlib.suppress(ImportError):
            from . import signals  # noqa: F401

        # Rückmeldung an die einreichende Fraktion (Issues #316, #1590): Jede Änderung, die den Stand eines eingereichten
        # Antrags betreffen kann, meldet Session als Hinweis an Work (``hub.hinweise``), wie bisher immer angemeldet
        from . import rueckmeldung_hinweise

        rueckmeldung_hinweise.register()

        # Körperschaften (Issue #756): Nach jedem migrate Gremien und Vorlagen ohne Körperschaft zuordnen –
        # Nachzügler eines älteren Images (Containerwechsel, Rückfall). Idempotent.
        from django.db.models.signals import post_migrate

        from .services.body_service import post_migrate_assign

        post_migrate.connect(post_migrate_assign, sender=self, dispatch_uid="session_bodies_post_migrate")

        # Ablage (Issue #154): Akten für Vorlagen, Sitzungen und Gremien, die ein älteres Image während des Deploys
        # ohne Akte angelegt hat. Idempotent.
        from .ablage.akten import post_migrate_anlegen

        post_migrate.connect(post_migrate_anlegen, sender=self, dispatch_uid="session_ablage_akten_post_migrate")

        # Rollenzuweisungen (Issue #772): Spiegel von SessionUser.roles bei jeder Änderung und nach jedem migrate
        # nachführen (Änderungen eines älteren Images, Massenänderungen ohne Signal). Idempotent.
        from django.db.models.signals import m2m_changed

        from .models import SessionUser
        from .rechte.zuweisungen import post_migrate_abgleichen, rollen_geaendert

        m2m_changed.connect(rollen_geaendert, sender=SessionUser.roles.through, dispatch_uid="session_rollen_spiegel")
        post_migrate.connect(post_migrate_abgleichen, sender=self, dispatch_uid="session_rollen_post_migrate")

        # Demo-Organisationen (Issue #1406): Ein Konto mit Session-Zugang bleibt trotz abgelaufener Work-Demo
        # anmeldbar
        from apps.tenants import demo

        demo.weiteren_zugang_melden(_hat_session_zugang)

        # Kontoregeln der Plattform (Übernahme per Adresse, verwaiste Konten, zweiter Faktor, Anmeldeprotokoll):
        # Session meldet an, was die Plattform über Session-Mandanten wissen muss (``apps.accounts.anbindungen``)
        from .konten import anmelden as konten_anbinden

        konten_anbinden()

        # Anmeldedienst (Issue #95): nach dem zweiten Schritt von mandari die wartende Anmeldung übernehmen
        from django.contrib.auth.signals import user_logged_in

        from .sso import anmeldung_uebernehmen

        user_logged_in.connect(anmeldung_uebernehmen, dispatch_uid="session_sso_anmeldung_uebernehmen")

        # Abgeschaltet (MODUL_SESSION=aus, Issue #1594): keine Befehle, keine Bereiche der Schnittstelle
        from apps.common import module

        if not module.aktiv(module.SESSION):
            return

        # Befehle beim Dispatcher der Installation registrieren (submission.submit, Issue #540)
        # Echtzeit-Aktualisierung (Issue #1821): Themen der Sitzungen (Cockpit, Sitzungsseite) über die gemeinsame
        # Verbindung ws/echtzeit/
        from . import (
            commands,  # noqa: F401 – der Import registriert die Handler
            echtzeit,
        )

        echtzeit.register()

        # Entzogene Rechte wirken in offenen Seiten sofort (Issue #1883)
        from .rechte import entzug

        entzug.register()

        # Befehle der Befehlsschicht (Issue #1588): Mandantenbereich der Schnittstelle und Befehle von Session
        from .befehle import register as befehle_anmelden

        befehle_anmelden()

        # Abfragen anderer Module an Session (Issue #1590): Work liest Ladungen und Verbindungsstand nur hierüber
        from . import abfragen  # noqa: F401 – der Import meldet die Abfragen an

        # Bereiche der gemeinsamen Schnittstelle anmelden: OParl je Mandant, Session-API v1 (Issue #1205)
        from .api import schnittstelle
        from .protokolldienst import vorschlaege  # noqa: F401 – Befehl session.minutes_draft.propose

        schnittstelle.register()

        # Bindung von Diensten an einen Mandanten (Profil Nichtöffentliches, Issue #565): die Plattform speichert nur
        # die fachfreie Kennung, Session löst Kurznamen auf und nennt den Mandanten
        from .api import nichtoeffentlich

        nichtoeffentlich.register()


def _hat_session_zugang(user) -> bool:
    """True, wenn das Konto in einem aktiven Mandanten aktiv ist (Demo-Organisationen, Issue #1406)."""
    from .models import SessionUser

    return SessionUser.objects.filter(user=user, is_active=True, tenant__is_active=True).exists()
