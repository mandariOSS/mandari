# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Management Command: hybriden Schlüsselaustausch X25519MLKEM768 prüfen (Post-Quanten-Kryptografie, Issue #1924).

Server von außen prüfen (ohne Angabe: ``SITE_URL`` und ``MONITOR_TLS_HOSTS``):
    python manage.py tls_hybrid_pruefen
    python manage.py tls_hybrid_pruefen mandari.example.com mail.example.com:465 mail.example.com:25+smtp
Was dieses System selbst ausgehend anbietet (Mailversand, Abrufe, Schnittstellen):
    python manage.py tls_hybrid_pruefen --ausgehend

Die Prüfung schickt je Server ein einzelnes ClientHello; es entsteht keine Verbindung und es wird nichts übertragen
(apps/common/tls_hybrid.py). Ende mit Status 1, wenn ein geprüfter Server das Verfahren nicht anbietet.
"""

from __future__ import annotations

import ssl
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.common import tls_hybrid


def ziel_lesen(angabe: str) -> tuple[str, int, str]:
    """``host``, ``host:port`` oder ``host:port+smtp`` (STARTTLS) zerlegen."""
    starttls = ""
    if angabe.endswith("+smtp"):
        angabe, starttls = angabe[: -len("+smtp")], "smtp"
    host, _, port = angabe.partition(":")
    if not host or (port and not port.isdigit()):
        raise CommandError(f"Ziel nicht lesbar: {angabe}")
    return host, int(port or 443), starttls


class Command(BaseCommand):
    help = "Prüft, ob Server den hybriden Schlüsselaustausch X25519MLKEM768 anbieten (Post-Quanten-Kryptografie)"

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("ziele", nargs="*", help="host, host:port oder host:port+smtp (STARTTLS)")
        parser.add_argument(
            "--ausgehend", action="store_true", help="zeigen, was dieses System selbst beim Verbindungsaufbau anbietet"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["ausgehend"]:
            self._ausgehend()
            return
        from apps.common.service_levels import tls_hosts

        ziele = list(options["ziele"]) or tls_hosts()
        if not ziele:
            raise CommandError("Kein Ziel: Host angeben oder SITE_URL (https) bzw. MONITOR_TLS_HOSTS setzen")
        fehlt = 0
        for angabe in ziele:
            host, port, starttls = ziel_lesen(angabe)
            try:
                angeboten, erlaeuterung = tls_hybrid.pruefe_server(host, port, starttls=starttls)
            except (OSError, ValueError) as exc:
                angeboten, erlaeuterung = False, f"nicht prüfbar: {exc}"
            fehlt += not angeboten
            zeile = f"  [{'JA' if angeboten else 'NEIN':4}] {angabe}: {erlaeuterung}"
            self.stdout.write(zeile if angeboten else self.style.WARNING(zeile))
        if fehlt:
            raise CommandError(f"{fehlt} von {len(ziele)} ohne {tls_hybrid.NAME}")

    def _ausgehend(self) -> None:
        angebot = tls_hybrid.eigenes_angebot()
        self.stdout.write(f"  {ssl.OPENSSL_VERSION}")
        self.stdout.write(
            f"  Gruppen: {', '.join(tls_hybrid.gruppenname(g) for g in angebot.gruppen) or 'nicht lesbar'}"
        )
        self.stdout.write(
            f"  Schlüsselanteile: {', '.join(tls_hybrid.gruppenname(g) for g in angebot.schluesselanteile) or 'keine'}"
        )
        if not angebot.hybrid:
            raise CommandError(
                f"Dieses System schickt keinen Schlüsselanteil für {tls_hybrid.NAME} mit (braucht OpenSSL ab 3.5)"
            )
        self.stdout.write(self.style.SUCCESS(f"  Ausgehend hybrid: {tls_hybrid.NAME} wird angeboten"))
