# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Management-Command: Demo- und Musterumgebung aufbauen.

Erstellt eine vollständige, klar als Demo erkennbare Musterumgebung:

1. Insight:  Fiktive Kommune "Musterstadt (Demo)" als OParlBody mit Gremien,
   Fraktionen, Personen, Sitzungen, Tagesordnungspunkten, Vorlagen (mit Orten für die Karte),
   Beratungen und kleinen PDF-Dateien (synthetisch, ohne OCR).
2. Work:     Organisation "Musterfraktion (Demo)" mit Standard-Rollen,
   fünf Demo-Nutzern (Vorsitz, Mitglied, Sachkundige, nicht vereidigtes Mitglied,
   Gast mit Ordner-Freigabe), Dokumenten, Sitzungsvorbereitung und Aufgaben, das neue Design von Work
   an (#852). Fraktionssitzungen, Sitzungsreihe, Positionen mit Beratungsverlauf und Kommentare
   ergänzt der Work-Befehl setup_demo_work (Issue #884).
3. Session:  SessionTenant "Stadtverwaltung Musterstadt (Demo)" mit Gremien,
   Personen (verschlüsselte Kontaktdaten), Sitzungen, Vorlagen, Anträgen
   und einem Demo-Verwaltungsnutzer.

Jedes Modul schreibt seine Daten selbst (Kennzahl K1, Issue #1588): der RIS-Bestand über
``insight_core.demodaten``, Work über ``apps.work.demodaten``, der Sitzungsdienst über ``apps.session.demodaten``,
Organisation, Rollen und Mitgliedschaften über ``apps.tenants.schreiben`` und die Konten über
``apps.accounts.demokonten``. Dieser Befehl ruft sie nur in der richtigen Reihenfolge auf und reicht die Objekte weiter.

Idempotenz: Alle Objekte werden über feste Demo-Kennungen (Slugs, external_ids
mit Präfix https://demo.mandari.invalid/oparl/...) per update_or_create
angelegt. Ein wiederholter Lauf aktualisiert statt zu duplizieren.

Die Passwörter der Demo-Nutzer werden bei JEDEM Lauf neu generiert und
ausschließlich auf stdout ausgegeben (niemals gespeichert).

Termine: Sitzungen liegen relativ zum Aufbautag (die öffentliche Demo baut nachts neu auf), immer an
einem Werktag um 17 Uhr Ortszeit (``sitzungstermin``) – nie am Wochenende oder an einem Feiertag.

Aufräumen: --reset entfernt sämtliche Demo-Daten (und nur diese) wieder – einschließlich einer
darauf aufgesetzten Präsentationsumgebung (setup_demo_praesentation).

Verwendung:
    python manage.py setup_demo_environment
    python manage.py setup_demo_environment --reset
"""

import secrets
from datetime import date, datetime
from typing import Any, cast

from django.core.management.base import BaseCommand, CommandParser
from django.db import transaction
from django.utils import timezone

from apps.accounts import demokonten
from apps.common.demo import demo_passwort

# Kennungen und Terminregel teilt die Basisdemo mit setup_demo_work (Work-Modul); sie stehen deshalb in der Plattform
# (ausdrücklich weitergegeben: setup_demo_praesentation und Tests importieren sie von hier)
from apps.common.demo_daten import DEMO_ANTRAG_TRINKBRUNNEN as DEMO_ANTRAG_TRINKBRUNNEN
from apps.common.demo_daten import DEMO_BODY_SLUG as DEMO_BODY_SLUG
from apps.common.demo_daten import DEMO_EMAIL_DOMAIN as DEMO_EMAIL_DOMAIN
from apps.common.demo_daten import DEMO_OPARL_PREFIX as DEMO_OPARL_PREFIX
from apps.common.demo_daten import DEMO_ORG_SLUG as DEMO_ORG_SLUG
from apps.common.demo_daten import DEMO_SESSION_SLUG as DEMO_SESSION_SLUG
from apps.common.demo_daten import DEMO_START_DATE as DEMO_START_DATE
from apps.common.demo_daten import DEMO_USERS as DEMO_USERS
from apps.common.demo_daten import demo_ext, termin_am_sitzungstag
from apps.common.demo_daten import ist_sitzungstag as ist_sitzungstag
from apps.common.demo_pdf import demo_pdf
from apps.common.demo_stadt import PERSONEN as BESTAND_PERSONEN
from apps.common.demo_stadt import demo_umfang
from apps.session.demodaten import basisdemo as session_basisdemo
from apps.session.demodaten.basisdemo import DEMO_RATSSITZUNG as DEMO_RATSSITZUNG
from apps.tenants import schreiben
from apps.work.demodaten import basisdemo as work_basisdemo
from insight_core.demodaten import basisdemo as ris_basisdemo
from insight_core.demodaten.basisdemo import DEMO_ORTE as DEMO_ORTE

# ---------------------------------------------------------------------------
# Feste Demo-Kennungen (Grundlage der Idempotenz und des --reset)
# ---------------------------------------------------------------------------

DEMO_PARTY_SLUG = "musterpartei-demo"
#: Ankündigung für die Musterfraktion (Hinweisband auf Start und Glocke, Issue #857); neutral, gilt für jeden Stand
DEMO_ANKUENDIGUNG = {
    "schluessel": "demo-was-ist-neu",
    "titel": "Was ist neu in Work",
    "text": "In der Hilfe lesen Sie, was sich in Work zuletzt geändert hat.",
    "link": "https://docs.mandari.de/work/was-ist-neu/",
    "linktext": "Was ist neu",
}


def aufbautag() -> date:
    """Bezugstag aller relativen Demo-Termine (eigene Funktion, damit Tests ihn festlegen können)."""
    return timezone.localdate()


def sitzungstermin(tage: int, stunde: int = 17) -> datetime:
    """
    Termin ``tage`` Tage nach (negativ: vor) dem Aufbautag um ``stunde`` Uhr Ortszeit, immer an einem Sitzungstag.

    Fällt der Tag auf ein Wochenende oder einen Feiertag, rückt ein kommender Termin auf den nächsten, ein
    vergangener auf den vorherigen Sitzungstag – kommende Sitzungen bleiben kommend, vergangene vergangen.
    """
    return termin_am_sitzungstag(aufbautag(), tage, stunde)


def _ext(kind: str, key: str) -> str:
    """Deterministische Demo-external_id (kollidiert nie mit echten Quellen)."""
    return demo_ext(kind, key)


def _minimal_pdf(title: str, lines: list[str]) -> bytes:
    """Kleines, valides PDF erzeugen (gemeinsam mit dem Musterstadt-Bestand, ``apps.common.demo_pdf``)."""
    return demo_pdf(title, lines)[0]


class Command(BaseCommand):
    help = "Erstellt (oder aktualisiert) die Demo-/Musterumgebung: Kommune, Work-Organisation und Session-Mandant."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Entfernt alle Demo-Daten wieder (nur die über Demo-Kennungen angelegten Objekte).",
        )

    # ------------------------------------------------------------------
    # Einstieg
    # ------------------------------------------------------------------

    def handle(self, *args: Any, **options: Any) -> None:
        if options["reset"]:
            with transaction.atomic():
                self._reset()
            return

        self.counters: dict[str, int] = {}
        self.passwords: dict[str, str] = {}

        # Berechtigungen sicherstellen, bevor Standardrollen entstehen: Sie stammen sonst nur aus einer
        # Datenmigration und fehlen nach einem Datenbank-Flush (z. B. transaktionale Tests) – die
        # Demo-Rollen hätten dann keine Rechte.
        from apps.tenants.models import Permission

        cast(Any, Permission).sync_permissions()

        from django.core.management import call_command

        # Bestand der Musterstadt (apps/common/demo_stadt.py): Jedes Fachmodul legt seinen Teil selbst an
        bestand = {"aufbautag": aufbautag(), "umfang": demo_umfang(), "stdout": self.stdout}
        with transaction.atomic():
            # Work-Bestand zuerst lösen: Positionen und Notizen schützen Tagesordnungspunkte des Insight-Bestands
            call_command("setup_demo_work_bestand", entfernen=True, stdout=self.stdout)
            ris = ris_basisdemo.musterstadt_anlegen(aufbautag(), self._count)
            call_command("setup_demo_insight", **bestand)
            org = self._setup_work(ris)
            call_command("setup_demo_work_bestand", **bestand)
            self._setup_session(ris, org)
            call_command("setup_demo_session", **bestand)

        self._print_summary()

    def _count(self, key: str, n: int = 1) -> None:
        self.counters[key] = self.counters.get(key, 0) + n

    def _make_user(self, key: str) -> Any:
        """Demo-Konto ``key`` (``DEMO_USERS``) mit neuem Passwort; das Passwort steht nur in der Ausgabe."""
        info = DEMO_USERS[key]
        # Öffentliche Demo-Instanz: festes, veröffentlichtes Passwort (Issue #99); sonst jedes Mal neu
        password = demo_passwort() or secrets.token_urlsafe(14)
        user = demokonten.demokonto(
            info["email"], first_name=info["first_name"], last_name=info["last_name"], passwort=password
        )
        self.passwords[info["email"]] = password
        return user

    # ------------------------------------------------------------------
    # 2. Work: Musterfraktion (Demo)
    # ------------------------------------------------------------------

    def _setup_work(self, ris: ris_basisdemo.Musterstadt) -> Any:
        party = schreiben.parteigruppe_aktualisieren_oder_anlegen(
            DEMO_PARTY_SLUG,
            defaults={
                "name": "Musterpartei (Demo)",
                "abbreviation": "MUSTER",
                "description": "Fiktive Partei für die Mandari-Demo-Umgebung.",
                "is_active": True,
            },
        )
        org = schreiben.organisation_aktualisieren_oder_anlegen(
            DEMO_ORG_SLUG,
            defaults={
                "name": "Musterfraktion (Demo)",
                "description": (
                    "Demo-Arbeitsumgebung einer fiktiven Fraktion in der Stadt Musterstadt. "
                    "Alle Inhalte sind synthetisch."
                ),
                "body": ris.body,
                "party_group": party,
                "is_active": True,
                "plan": "community",
                # Neues Erscheinungsbild von Work zuerst in der Demo (Issue #852)
                "work_new_design": True,
            },
        )
        schreiben.ris_gremien_der_organisation_setzen(org, [ris.gremien["fraktion-bunte-liste"]])
        self._count("Work: Organisation")

        # Standard-Rollen (setup_roles-Mechanik)
        roles = schreiben.standardrollen_anlegen(org)
        self._count("Work: Rollen", len(roles))
        role_by_name = {r.name: r for r in roles}

        # --- Nutzer + Mitgliedschaften --------------------------------
        user_vorsitz = self._make_user("vorsitz")
        user_mitglied = self._make_user("mitglied")
        user_gast = self._make_user("gast")

        # Vorsitz und Mitglied sind vereidigt (sehen nicht-öffentliche TOPs), Gäste nie
        vereidigt = {"is_active": True, "is_guest": False, "is_sworn_in": True}
        ms_vorsitz = self._mitgliedschaft(
            org,
            user_vorsitz,
            vereidigt,
            role_by_name["Fraktionsvorsitz"],
            person=ris.personen["anna-amberg"],
            gremien=[ris.gremien["rat"], ris.gremien["hauptausschuss"]],
        )
        ms_mitglied = self._mitgliedschaft(
            org,
            user_mitglied,
            vereidigt,
            role_by_name["Fraktionsmitglied"],
            person=ris.personen["bernd-birkholz"],
            gremien=[ris.gremien["rat"]],
        )

        ms_gast, _ = schreiben.mitgliedschaft_aktualisieren_oder_anlegen(
            org, user_gast, defaults={"is_active": True, "is_guest": True}
        )
        schreiben.rollen_entziehen(ms_gast)

        # Sachkundige Bürgerin (vereidigt, schlägt TOPs vor) und ein noch nicht vereidigtes Mitglied
        self._mitgliedschaft(
            org,
            self._make_user("sachkundig"),
            vereidigt,
            role_by_name["Sachkundige/r Bürger/in"],
            gremien=[ris.gremien["bauausschuss"]],
        )
        self._mitgliedschaft(
            org,
            self._make_user("unvereidigt"),
            {"is_active": True, "is_guest": False, "is_sworn_in": False},
            role_by_name["Fraktionsmitglied"],
            person=ris.personen["dieter-dahl"],
            gremien=[ris.gremien["rat"]],
        )
        self._count("Work: Nutzer/Mitgliedschaften", 5)

        if not org.owner_id:
            schreiben.eigentuemer_speichern(org, user_vorsitz)

        # --- Ordner, Anträge, Sitzungsvorbereitung, Aufgaben ------------
        work_basisdemo.musterfraktion_inhalte(
            org,
            vorsitz=ms_vorsitz,
            mitglied=ms_mitglied,
            gast=user_gast,
            ratssitzung=ris.sitzungen["rat-3"],
            trinkbrunnen=ris.vorlagen["trinkbrunnen"],
            zaehlen=self._count,
        )

        # --- Fraktionssitzungen, Reihe, Positionen, Kommentare -----------------------------------------------
        # Gehört fachlich zu Work und steht deshalb dort (Issue #884); ein eigener Befehl, damit die Plattform die
        # Fraktionssitzungs-Logik (Sitzungsreihe, Standard-Tagesordnung) nicht direkt importiert
        from io import StringIO

        from django.core.management import call_command

        call_command("setup_demo_work", aufbautag=aufbautag(), stdout=self.stdout)

        # --- Ankündigung im Hinweisband auf Start (Issue #857) ----------
        # Über denselben Befehl wie im Betrieb (idempotent über den Schlüssel); Text gilt unabhängig vom Stand
        call_command(
            "work_ankuendigung",
            "--schluessel",
            DEMO_ANKUENDIGUNG["schluessel"],
            "--titel",
            DEMO_ANKUENDIGUNG["titel"],
            "--text",
            DEMO_ANKUENDIGUNG["text"],
            "--link",
            DEMO_ANKUENDIGUNG["link"],
            "--linktext",
            DEMO_ANKUENDIGUNG["linktext"],
            "--rueckmeldung",
            "--organisation",
            DEMO_ORG_SLUG,
            stdout=StringIO(),
        )
        self._count("Work: Ankündigung")

        return org

    @staticmethod
    def _mitgliedschaft(
        org: Any,
        user: Any,
        defaults: dict[str, Any],
        rolle: Any,
        *,
        person: Any = None,
        gremien: list[Any] | None = None,
    ) -> Any:
        """Mitgliedschaft mit einer Rolle, wahlweise mit Person und Gremien im RIS (Mandantenverwaltung)."""
        mitgliedschaft, _ = schreiben.mitgliedschaft_aktualisieren_oder_anlegen(org, user, defaults=defaults)
        schreiben.rollen_setzen(mitgliedschaft, [rolle])
        if person is not None:
            schreiben.ris_person_setzen(mitgliedschaft, person)
        if gremien is not None:
            schreiben.ris_gremien_der_mitgliedschaft_setzen(mitgliedschaft, gremien)
        return mitgliedschaft

    # ------------------------------------------------------------------
    # 3. Session: Stadtverwaltung Musterstadt (Demo)
    # ------------------------------------------------------------------

    def _setup_session(self, ris: ris_basisdemo.Musterstadt, work_org: Any) -> Any:
        konten = {key: self._make_user(key) for key in session_basisdemo.DEMO_SESSION_ROLE_BY_USER}
        return session_basisdemo.musterstadt_anlegen(
            body=ris.body,
            work_org=work_org,
            gremien=ris.gremien,
            personen=ris.personen,
            konten=konten,
            aufbautag=aufbautag(),
            zaehlen=self._count,
        )

    # ------------------------------------------------------------------
    # Reset
    # ------------------------------------------------------------------

    def _reset(self) -> None:
        deleted: list[str] = []

        # Präsentationsumgebung zuerst: Mandant B, Leitstelle und Bürgerportal-Spiegel hängen an der
        # Basisdemo und blieben sonst verwaist zurück (der Spiegel als aktive Quelle ohne Mandant)
        from django.core.management import call_command

        call_command("setup_demo_praesentation", "--reset", stdout=self.stdout)

        count = session_basisdemo.mandant_entfernen()
        deleted.append(f"Session-Mandant (+abhängige Objekte): {count}")

        count = schreiben.organisationen_loeschen(DEMO_ORG_SLUG)
        deleted.append(f"Work-Organisation (+abhängige Objekte): {count}")

        count = schreiben.parteigruppen_loeschen(DEMO_PARTY_SLUG)
        deleted.append(f"Parteigruppe: {count}")

        # Demo-Konten und die Konten des Musterstadt-Bestands (Fraktionsmitglieder ohne Anmeldung)
        demo_emails = [info["email"] for info in DEMO_USERS.values()] + [p.email for p in BESTAND_PERSONEN]
        count = demokonten.konten_loeschen(demo_emails)
        deleted.append(f"Demo-Nutzer (+abhängige Objekte): {count}")

        # Geodaten, Abos und Ratsfragen zeigen mit PROTECT auf die Kommune (Issue #524): In der Demo gehen sie mit
        abgeleitet, count = ris_basisdemo.musterstadt_entfernen()
        deleted.append(f"Geodaten, Abos und Ratsfragen der Demo-Kommune: {abgeleitet}")
        deleted.append(f"OParl-Demo-Quelle inkl. Kommune (+abhängige Objekte): {count}")

        removed_files = ris_basisdemo.demo_dateien_entfernen()
        deleted.append(f"Demo-PDF-Dateien im Media-Verzeichnis: {removed_files}")

        self.stdout.write(self.style.SUCCESS("Demo-Umgebung entfernt:"))
        for line in deleted:
            self.stdout.write(f"  - {line}")

    # ------------------------------------------------------------------
    # Ausgabe
    # ------------------------------------------------------------------

    def _print_summary(self) -> None:
        self.stdout.write(self.style.SUCCESS("\nDemo-Umgebung erfolgreich angelegt/aktualisiert:"))
        for key, value in self.counters.items():
            self.stdout.write(f"  - {key}: {value}")

        self.stdout.write(self.style.WARNING("\nDemo-Zugangsdaten (werden NICHT gespeichert - jetzt notieren!):"))
        for email, password in self.passwords.items():
            self.stdout.write(f"  {email}  ->  {password}")

        self.stdout.write("\nEinstiegspunkte:")
        self.stdout.write(f"  Insight (öffentlich): /  (Kommune 'Musterstadt (Demo)', Slug {DEMO_BODY_SLUG})")
        self.stdout.write(f"  Work:                 /work/{DEMO_ORG_SLUG}/")
        self.stdout.write(f"  Session:              /session/{DEMO_SESSION_SLUG}/")
        self.stdout.write("\nHinweis: Wiederholter Lauf aktualisiert die Daten und rotiert die Passwörter.")
        self.stdout.write("Entfernen mit: python manage.py setup_demo_environment --reset\n")
