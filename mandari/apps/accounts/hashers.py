# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Passwort-Hasher (#1885).

mandari speichert Passwörter mit Argon2id. Anders als PBKDF2, das nur Rechenzeit kostet, bindet Argon2id je Versuch
auch Arbeitsspeicher. Grafikkarten und Spezialhardware raten gestohlene Hashes deshalb um Größenordnungen langsamer.

Die Parameter folgen der OWASP-Empfehlung (Password Storage Cheat Sheet, Argon2id mit 19 MiB, zwei Durchläufen und
einem Faden) statt Djangos Vorgabe. Djangos Vorgabe nimmt 100 MiB und acht Fäden je Anmeldung, das wäre bei vielen
gleichzeitigen Anmeldungen zu viel für den Speicher des Webprozesses.

Bestehende Hashes (PBKDF2 oder Argon2 mit anderen Parametern) ersetzt Django bei der nächsten erfolgreichen Anmeldung
von selbst (``must_update``). Eine Migration oder ein Zurücksetzen ist nicht nötig.
"""

from __future__ import annotations

from django.contrib.auth.hashers import Argon2PasswordHasher


class MandariArgon2PasswordHasher(Argon2PasswordHasher):
    """Argon2id mit den OWASP-Parametern: 19 MiB Speicher, zwei Durchläufe, ein Faden."""

    time_cost = 2
    memory_cost = 19 * 1024  # KiB
    parallelism = 1
