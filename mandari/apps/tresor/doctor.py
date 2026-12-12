# SPDX-License-Identifier: AGPL-3.0-or-later
"""``manage.py doctor``: Schlüsseltresor (Issue #1696)."""

from __future__ import annotations

from django.conf import settings

from apps.common.doctor import Befund, Kontext, fehler, ok, pruefung, warnung


@pruefung("tresor", "Schlüsseltresor (Personenschlüssel)", rang=25)
def pruefe_tresor(kontext: Kontext) -> Befund:
    from apps.tresor import dienst

    eigener = bool(getattr(settings, "TRESOR_DATABASE_URL", ""))
    try:
        zahlen = dienst.stand()
    except Exception as exc:  # noqa: BLE001 - der Text der Ausnahme kann Verbindungsdaten enthalten
        return fehler(
            f"nicht erreichbar ({type(exc).__name__})",
            "Läuft der Dienst tresor-db? Ist TRESOR_DATABASE_URL richtig und migriert (migrate --database tresor)?",
        )
    zeile = (
        f"{zahlen['vergeben']} vergeben, Vorrat {zahlen['vorrat']} ({zahlen['vorrat_gesichert']} gesichert), "
        f"{zahlen['vernichtet']} vernichtet"
    )
    if not eigener:
        hinweis = (
            "Personenschlüssel liegen in der Hauptdatenbank: Eine Löschung wirkt in den Sicherungen erst nach deren "
            "Frist. Eigener Tresor: TRESOR_DATABASE_URL (docs/adr/20261202-personenschluessel-tresor.md)."
        )
        if getattr(settings, "TRESOR_PFLICHT", False):
            return fehler(f"kein eigener Tresor, aber TRESOR_PFLICHT=an; {zeile}", hinweis)
        return warnung(f"kein eigener Tresor; {zeile}", hinweis)
    try:
        from apps.tresor.models import Personenschluessel

        zurueckgeblieben = Personenschluessel.objects.using("default").count()
    except Exception:  # noqa: BLE001 - ohne Tabellen in der Hauptdatenbank ist nichts zurückgeblieben
        zurueckgeblieben = 0
    if zurueckgeblieben:
        return fehler(
            f"{zurueckgeblieben} Personenschlüssel liegen noch in der Hauptdatenbank",
            "Nach dem Einrichten des eigenen Tresors: python manage.py tresor_umzug --apply",
        )
    if zahlen["vorrat"] and not zahlen["vorrat_gesichert"]:
        return warnung(
            f"Vorrat ohne gesicherte Schlüssel; {zeile}",
            "Läuft die Sicherung des Tresors? Sie bestätigt danach mit manage.py tresor_sicherung_bestaetigen.",
        )
    return ok(f"eigener Tresor; {zeile}")
