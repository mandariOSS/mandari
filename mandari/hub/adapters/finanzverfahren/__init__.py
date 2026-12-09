# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ausgangsadapter für Finanzverfahren der Kommunen (Issue #593, ADR 20261209, Teil A5).

- ``sap_s4``: SAP S/4HANA über die Programmierschnittstellen (Journal Entry – Post, Belegposten lesen,
  Geschäftspartner). Bucht je Zahlungsauftrag einen Kreditorenbeleg und gleicht täglich ab, was ausgezahlt ist.

Die Adapter übersetzen nur: Was gezahlt wird, entscheidet das Fachmodul (Genehmigung im Vier-Augen-Prinzip), bevor es
das Ereignis ``session.payment.ordered`` schreibt. Inhalte lesen sie über die Abfragen des Eigentümers, Ergebnisse
melden sie über dessen Befehle zurück (``docs/adr/20260929-adapter-rahmen.md``, Nachtrag vom 09.12.2026).
"""
