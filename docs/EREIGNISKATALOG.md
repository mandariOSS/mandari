<!-- Erzeugt aus dem Vertragsregister. Nicht von Hand ändern, sondern neu erzeugen:
     python scripts/check_event_contracts.py --write-catalog -->

# Ereigniskatalog

Alle Ereignisse und Befehle der Datendrehscheibe mit Version, Eigentümer, Sichtbarkeit, Feldern und
Beispielen. Quelle sind die Schemas unter [`mandari/hub/contracts/schemas/`](../mandari/hub/contracts/schemas/);
Regeln für Namen, Sichtbarkeit und Änderungen stehen in
[Verträge für Ereignisse und Befehle](adr/20260929-ereignisvertraege.md). Eine bestehende Version
ändert sich nur ergänzend (neue optionale Felder, neue Codes); alles andere ergibt eine neue Version.
Die CI prüft das und erzeugt diese Datei neu (`scripts/check_event_contracts.py`).

In der Spalte „Pflicht“ kennzeichnet „Inhalt“ ein Inhaltsfeld eines Befehls und „Person“ ein Feld, das
eine Person nennt: Nach einer DSGVO-Löschung (`redact`) wird die Nutzlast personenbezogener Einträge,
die diese Person nennen, im Journal geleert.

## Übersicht

| Typ | Art | Versionen | Eigentümer | Sichtbarkeit | Titel |
|---|---|---|---|---|---|
| `attendance.respond` | Befehl | 1 | `apps.session` | personenbezogen | Zu- oder Absage zur Sitzung |
| `attendance.response_recorded` | Ereignis | 1 | `apps.session` | personenbezogen | Zu- oder Absage erfasst |
| `core.membership.changed` | Ereignis | 1 | `apps.tenants` | personenbezogen | Mitgliedschaft geändert |
| `core.user.registered` | Ereignis | 1 | `apps.accounts` | personenbezogen | Konto angelegt oder bestätigt |
| `invitation.acknowledge` | Befehl | 1 | `apps.session` | personenbezogen | Empfang einer Ladung bestätigen |
| `portal.decision.implementation_changed` | Ereignis | 1 | `apps.portal` | intern | Umsetzungsstand eines Beschlusses geändert |
| `portal.decision_subscription.confirmation_requested` | Ereignis | 1 | `apps.portal` | intern | Bestätigung eines Beschluss-Abos angefordert |
| `portal.paper_subscription.confirmation_requested` | Ereignis | 1 | `apps.portal` | intern | Bestätigung eines Vorgangs-Abos angefordert |
| `portal.question.answer_published` | Ereignis | 1 | `apps.portal` | intern | Antwort auf Ratsfrage freigeschaltet |
| `portal.question.answered` | Ereignis | 1 | `apps.portal` | intern | Ratsfrage beantwortet |
| `portal.question.published` | Ereignis | 1 | `apps.portal` | intern | Ratsfrage freigeschaltet |
| `portal.question.reminder_requested` | Ereignis | 1 | `apps.portal` | intern | Erinnerung an Ratsfrage angefordert |
| `portal.question.submitted` | Ereignis | 1 | `apps.portal` | intern | Ratsfrage eingereicht |
| `portal.question.verified` | Ereignis | 1 | `apps.portal` | intern | Ratsfrage bestätigt |
| `portal.subscriber.confirmation_requested` | Ereignis | 1 | `apps.portal` | intern | Bestätigung eines Insight-Abos angefordert |
| `ris.agendaitem.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Tagesordnung geändert |
| `ris.body.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Kommune geändert |
| `ris.broadcast.agenda_item_started` | Ereignis | 1 | `hub.live` | oeffentlich | Tagesordnungspunkt in der Übertragung begonnen |
| `ris.broadcast.ended` | Ereignis | 1 | `hub.live` | oeffentlich | Live-Übertragung beendet |
| `ris.broadcast.paused` | Ereignis | 1 | `hub.live` | oeffentlich | Pause im Ablauf der Sitzung begonnen |
| `ris.broadcast.resumed` | Ereignis | 1 | `hub.live` | oeffentlich | Pause im Ablauf der Sitzung beendet |
| `ris.broadcast.speaker_changed` | Ereignis | 1 | `hub.live` | intern | Wortmeldung in der Übertragung |
| `ris.broadcast.started` | Ereignis | 1 | `hub.live` | oeffentlich | Live-Übertragung begonnen |
| `ris.consultation.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Beratungsfolge geändert |
| `ris.file.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Anlage geändert |
| `ris.file.text_extracted` | Ereignis | 1 | `hub.ris` | intern | Text einer Anlage erkannt |
| `ris.legislativeterm.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Wahlperiode geändert |
| `ris.location.changed` | Ereignis | 1 | `hub.ris` | oeffentlich | Ort geändert |
| `ris.meeting.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Sitzung geändert |
| `ris.meeting.invited` | Ereignis | 1 | `hub.ris` | nichtoeffentlich | Ladung versendet |
| `ris.meeting.scheduled` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Sitzung angesetzt |
| `ris.membership.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Mitgliedschaft geändert |
| `ris.object.depublished` | Ereignis | 1 | `hub.ris` | oeffentlich | Objekt zurückgenommen |
| `ris.organization.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Gremium geändert |
| `ris.paper.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Vorlage geändert |
| `ris.paper.created` | Ereignis | 1 | `hub.ris` | nichtoeffentlich | Vorlage angelegt |
| `ris.paper.located` | Ereignis | 1 | `hub.ris` | intern | Verortung einer Vorlage geändert |
| `ris.paper.released` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Vorlage freigegeben |
| `ris.person.changed` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Person geändert |
| `ris.person.faction_assigned` | Ereignis | 1 | `hub.ris` | oeffentlich | Fraktion einer Person zugeordnet |
| `ris.protocol.approved` | Ereignis | 1 | `hub.ris` | nichtoeffentlich | Niederschrift genehmigt |
| `ris.protocol.draft_accepted` | Ereignis | 1 | `hub.ris` | intern, nichtoeffentlich | Vorschlag für die Niederschrift übernommen |
| `ris.protocol.draft_proposed` | Ereignis | 1 | `hub.ris` | intern, nichtoeffentlich | Entwurf der Niederschrift vorgeschlagen |
| `ris.protocol.draft_rejected` | Ereignis | 1 | `hub.ris` | intern, nichtoeffentlich | Vorschlag für die Niederschrift verworfen |
| `ris.protocol.published` | Ereignis | 1 | `hub.ris` | oeffentlich | Niederschrift veröffentlicht |
| `ris.resolution.adopted` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Beschluss gefasst |
| `ris.resolution.implementation_changed` | Ereignis | 1 | `hub.ris` | oeffentlich | Umsetzungsstand geändert |
| `ris.source.published` | Ereignis | 1 | `hub.ris` | oeffentlich | Kommune im Bürgerportal veröffentlicht |
| `ris.voting.recorded` | Ereignis | 1 | `hub.ris` | nichtoeffentlich, oeffentlich | Abstimmung erfasst |
| `session.agendaitem.call` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungspunkt aufrufen |
| `session.agendaitem.call_next` | Befehl | 1 | `apps.session` | nichtoeffentlich | Nächsten Tagesordnungspunkt aufrufen |
| `session.agendaitem.cancel_vote` | Befehl | 1 | `apps.session` | nichtoeffentlich | Abstimmung abbrechen |
| `session.agendaitem.close_vote` | Befehl | 1 | `apps.session` | nichtoeffentlich | Abstimmung schließen |
| `session.agendaitem.create` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungspunkt anlegen |
| `session.agendaitem.defer` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungspunkt vertagen |
| `session.agendaitem.delete` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungspunkt löschen |
| `session.agendaitem.end` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungspunkt beenden |
| `session.agendaitem.move` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungspunkt verschieben |
| `session.agendaitem.open_vote` | Befehl | 1 | `apps.session` | nichtoeffentlich | Abstimmung öffnen |
| `session.agendaitem.reorder` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnung neu ordnen |
| `session.agendaitem.restore` | Befehl | 1 | `apps.session` | nichtoeffentlich | Absetzung eines Tagesordnungspunkts aufheben |
| `session.agendaitem.update` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungspunkt ändern |
| `session.agendaitem.withdraw` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungspunkt absetzen |
| `session.allowance.add` | Befehl | 1 | `apps.session` | personenbezogen | Entschädigungsposten anlegen |
| `session.allowance.approve` | Befehl | 1 | `apps.session` | intern | Sitzungsgeld genehmigen |
| `session.allowance.approved` | Ereignis | 1 | `apps.session` | personenbezogen | Entschädigungsposten genehmigt |
| `session.allowance.cancel` | Befehl | 1 | `apps.session` | personenbezogen | Sitzungsgeld-Position stornieren |
| `session.allowance.export_csv` | Befehl | 1 | `apps.session` | intern | CSV-Datei Sitzungsgeld abrufen |
| `session.allowance.export_sepa` | Befehl | 1 | `apps.session` | intern | SEPA-Datei Sitzungsgeld erzeugen |
| `session.allowance.export_year_csv` | Befehl | 1 | `apps.session` | intern | Jahresübersicht Sitzungsgeld abrufen |
| `session.allowance.generate` | Befehl | 1 | `apps.session` | intern | Abrechnungslauf Sitzungsgeld |
| `session.allowance.transfer` | Befehl | 1 | `apps.session` | intern | Entschädigung an das Finanzverfahren übergeben |
| `session.allowance.update` | Befehl | 1 | `apps.session` | personenbezogen | Entschädigungsposten ändern |
| `session.allowance_claim.accept` | Befehl | 1 | `apps.session` | personenbezogen | Angabe zur Entschädigung übernehmen |
| `session.allowance_claim.reject` | Befehl | 1 | `apps.session` | personenbezogen | Angabe zur Entschädigung ablehnen |
| `session.allowance_claim.submit` | Befehl | 1 | `apps.session` | personenbezogen | Angabe zur Entschädigung einreichen |
| `session.allowance_claim.withdraw` | Befehl | 1 | `apps.session` | personenbezogen | Angabe zur Entschädigung zurückziehen |
| `session.allowance_profile.save` | Befehl | 1 | `apps.session` | personenbezogen | Entschädigungsprofil speichern |
| `session.allowance_rate.delete` | Befehl | 1 | `apps.session` | intern | Entschädigungssatz löschen |
| `session.allowance_rate.save` | Befehl | 1 | `apps.session` | intern | Entschädigungssatz setzen |
| `session.allowance_rule.delete` | Befehl | 1 | `apps.session` | intern | Entschädigungsregel löschen |
| `session.allowance_rule.save` | Befehl | 1 | `apps.session` | intern | Entschädigungsregel speichern |
| `session.api_token.create` | Befehl | 1 | `apps.session` | intern | Einreichungs-Zugang anlegen |
| `session.api_token.renew` | Befehl | 1 | `apps.session` | intern | Einreichungs-Zugang erneuern |
| `session.api_token.revoke` | Befehl | 1 | `apps.session` | intern | Einreichungs-Zugang zurückziehen |
| `session.application.answer` | Befehl | 1 | `apps.session` | nichtoeffentlich | Antrag beantworten |
| `session.application.convert` | Befehl | 1 | `apps.session` | nichtoeffentlich | Antrag in eine Vorlage umwandeln |
| `session.application.process` | Befehl | 1 | `apps.session` | nichtoeffentlich | Antrag bearbeiten |
| `session.application_progress.delete` | Befehl | 1 | `apps.session` | nichtoeffentlich | Zwischenstand zurücknehmen |
| `session.application_progress.report` | Befehl | 1 | `apps.session` | nichtoeffentlich | Zwischenstand melden |
| `session.application_station.cancel` | Befehl | 1 | `apps.session` | nichtoeffentlich | Anforderung zurückziehen |
| `session.application_station.complete` | Befehl | 1 | `apps.session` | nichtoeffentlich | Stellungnahme abgeben |
| `session.application_station.request` | Befehl | 1 | `apps.session` | nichtoeffentlich | Stellungnahme anfordern |
| `session.attendance.add` | Befehl | 1 | `apps.session` | personenbezogen | Person zur Anwesenheit ergänzen |
| `session.attendance.change` | Befehl | 1 | `apps.session` | personenbezogen | Anwesenheit wechseln |
| `session.attendance.generate` | Befehl | 1 | `apps.session` | personenbezogen | Anwesenheitsliste erzeugen |
| `session.attendance.remove` | Befehl | 1 | `apps.session` | personenbezogen | Anwesenheitszeile entfernen |
| `session.attendance.update` | Befehl | 1 | `apps.session` | personenbezogen | Anwesenheit erfassen |
| `session.attendance_disruption.create` | Befehl | 1 | `apps.session` | personenbezogen | Störung einer zugeschalteten Person vermerken |
| `session.attendance_disruption.delete` | Befehl | 1 | `apps.session` | personenbezogen | Störungsvermerk entfernen |
| `session.attendance_disruption.end` | Befehl | 1 | `apps.session` | personenbezogen | Störung beenden |
| `session.attendance_disruption.report` | Befehl | 1 | `apps.session` | personenbezogen | Störung einer zugeschalteten Person vermerken |
| `session.attendance_disruption.resolve` | Befehl | 1 | `apps.session` | personenbezogen | Störung beenden |
| `session.attendance_disruption.update` | Befehl | 1 | `apps.session` | personenbezogen | Störungsvermerk korrigieren |
| `session.body.create` | Befehl | 1 | `apps.session` | intern | Körperschaft anlegen |
| `session.body.make_default` | Befehl | 1 | `apps.session` | intern | Standardkörperschaft festlegen |
| `session.body.save_local_rules` | Befehl | 1 | `apps.session` | intern | Ortsrecht einer Körperschaft speichern |
| `session.body.update` | Befehl | 1 | `apps.session` | intern | Körperschaft ändern |
| `session.circular_resolution.close` | Befehl | 1 | `apps.session` | nichtoeffentlich | Umlauf abschließen |
| `session.circular_resolution.create` | Befehl | 1 | `apps.session` | nichtoeffentlich | Umlaufbeschluss starten |
| `session.circular_vote.record` | Befehl | 1 | `apps.session` | nichtoeffentlich | Rücklauf erfassen |
| `session.confidential_access.recover` | Befehl | 1 | `apps.session` | personenbezogen | Zugang zu einer vertraulichen Unterlage wiederherstellen |
| `session.confidential_access.save` | Befehl | 1 | `apps.session` | personenbezogen | Kreis einer vertraulichen Unterlage festlegen |
| `session.consultation.create` | Befehl | 1 | `apps.session` | nichtoeffentlich | Beratungsstation anlegen |
| `session.consultation.delete` | Befehl | 1 | `apps.session` | nichtoeffentlich | Beratungsstation entfernen |
| `session.consultation.forward` | Befehl | 1 | `apps.session` | nichtoeffentlich | An die nächste Station weiterleiten |
| `session.consultation.move` | Befehl | 1 | `apps.session` | nichtoeffentlich | Beratungsstation verschieben |
| `session.consultation.schedule` | Befehl | 1 | `apps.session` | nichtoeffentlich | Beratungsstation terminieren |
| `session.consultation.update` | Befehl | 1 | `apps.session` | nichtoeffentlich | Beratungsstation ändern |
| `session.cosignature.reject` | Befehl | 1 | `apps.session` | nichtoeffentlich | Mitzeichnung zurückweisen |
| `session.cosignature.sign` | Befehl | 1 | `apps.session` | nichtoeffentlich | Mitzeichnen |
| `session.cosignaturerule.create` | Befehl | 1 | `apps.session` | intern | Mitzeichnungsregel anlegen |
| `session.cosignaturerule.delete` | Befehl | 1 | `apps.session` | intern | Mitzeichnungsregel löschen |
| `session.delegation.create` | Befehl | 1 | `apps.session` | personenbezogen | Vertretung eintragen |
| `session.delegation.revoke` | Befehl | 1 | `apps.session` | personenbezogen | Vertretung aufheben |
| `session.department.assign` | Befehl | 1 | `apps.session` | intern | Benutzer einem Amt zuordnen |
| `session.department.unassign` | Befehl | 1 | `apps.session` | intern | Zuordnung zu einem Amt entfernen |
| `session.device.create` | Befehl | 1 | `apps.session` | intern | Endgerät aufnehmen |
| `session.device.issue` | Befehl | 1 | `apps.session` | personenbezogen | Endgerät ausgeben |
| `session.device.repair` | Befehl | 1 | `apps.session` | intern | Endgerät wieder einsatzbereit |
| `session.device.report_defect` | Befehl | 1 | `apps.session` | intern | Endgerät als defekt erfassen |
| `session.device.retire` | Befehl | 1 | `apps.session` | intern | Endgerät ausmustern |
| `session.device.return` | Befehl | 1 | `apps.session` | intern | Endgerät zurücknehmen |
| `session.device_grant.approve` | Befehl | 1 | `apps.session` | intern | Zuschuss genehmigen |
| `session.device_grant.cancel` | Befehl | 1 | `apps.session` | intern | Zuschuss stornieren |
| `session.device_grant.create` | Befehl | 1 | `apps.session` | personenbezogen | Endgeräte-Zuschuss erfassen |
| `session.device_grant.pay` | Befehl | 1 | `apps.session` | intern | Zuschuss als ausgezahlt markieren |
| `session.dms_connection.check` | Befehl | 1 | `apps.session` | intern | Anbindung an das DMS prüfen |
| `session.dms_connection.configure` | Befehl | 1 | `apps.session` | intern | Anbindung an das DMS einrichten |
| `session.documenttemplate.delete` | Befehl | 1 | `apps.session` | intern | Word-Hausvorlage entfernen |
| `session.documenttemplate.save` | Befehl | 1 | `apps.session` | intern | Word-Hausvorlage hinterlegen |
| `session.faction_meeting.delete` | Befehl | 1 | `apps.session` | intern | Fraktionssitzung löschen |
| `session.faction_meeting.recognize` | Befehl | 1 | `apps.session` | intern | Fraktionssitzung anerkennen |
| `session.faction_meeting.reject` | Befehl | 1 | `apps.session` | intern | Fraktionssitzung ablehnen |
| `session.faction_meeting.report` | Befehl | 1 | `apps.session` | personenbezogen | Fraktionssitzung melden |
| `session.faction_meeting.submit` | Befehl | 1 | `apps.session` | personenbezogen | Fraktionssitzung aus Work melden |
| `session.faction_meeting.update` | Befehl | 1 | `apps.session` | personenbezogen | Fraktionssitzung ändern |
| `session.file.classify` | Befehl | 1 | `apps.session` | nichtoeffentlich | Dokument einordnen |
| `session.file.delete` | Befehl | 1 | `apps.session` | nichtoeffentlich | Anlage löschen |
| `session.file.replace` | Befehl | 1 | `apps.session` | nichtoeffentlich | Anlage ersetzen |
| `session.file.update` | Befehl | 1 | `apps.session` | nichtoeffentlich | Anlage ändern |
| `session.file.upload` | Befehl | 1 | `apps.session` | nichtoeffentlich | Anlage hochladen |
| `session.file_plan.create` | Befehl | 1 | `apps.session` | intern | Eintrag im Aktenplan anlegen |
| `session.file_plan.delete` | Befehl | 1 | `apps.session` | intern | Eintrag im Aktenplan löschen |
| `session.file_plan.update` | Befehl | 1 | `apps.session` | intern | Eintrag im Aktenplan ändern |
| `session.file_plan_rule.create` | Befehl | 1 | `apps.session` | intern | Zuordnungsregel anlegen |
| `session.file_plan_rule.delete` | Befehl | 1 | `apps.session` | intern | Zuordnungsregel löschen |
| `session.fileblob.purge` | Befehl | 1 | `apps.session` | nichtoeffentlich | Inhalt endgültig löschen |
| `session.filing_settings.save` | Befehl | 1 | `apps.session` | intern | Fachregeln der Ablage speichern |
| `session.finance_connection.check` | Befehl | 1 | `apps.session` | intern | Anbindung an das Finanzverfahren prüfen |
| `session.finance_connection.configure` | Befehl | 1 | `apps.session` | intern | Anbindung an das Finanzverfahren einrichten |
| `session.four_eyes.configure` | Befehl | 1 | `apps.session` | intern | Vier-Augen-Prinzip einstellen |
| `session.full_export.create` | Befehl | 1 | `apps.session` | personenbezogen | Gesamtexport anstoßen |
| `session.full_export.delete` | Befehl | 1 | `apps.session` | personenbezogen | Gesamtexport löschen |
| `session.grant.changed` | Ereignis | 1 | `apps.session` | personenbezogen | Rollenzuweisung geändert |
| `session.housetemplate.create` | Befehl | 1 | `apps.session` | intern | Hausvorlage anlegen |
| `session.housetemplate.delete` | Befehl | 1 | `apps.session` | intern | Hausvorlage löschen |
| `session.housetemplate.update` | Befehl | 1 | `apps.session` | intern | Hausvorlage ändern |
| `session.implementation.update` | Befehl | 1 | `apps.session` | nichtoeffentlich | Beschlusskontrolle pflegen |
| `session.implementation_tracking.save` | Befehl | 1 | `apps.session` | intern | Umsetzungsstand veröffentlichen |
| `session.invitation.accept` | Befehl | 1 | `apps.session` | personenbezogen | Einladung annehmen |
| `session.invitation.acknowledge` | Befehl | 1 | `apps.session` | personenbezogen | Empfang einer Ladung vermerken |
| `session.invitation.create` | Befehl | 1 | `apps.session` | personenbezogen | Person einladen |
| `session.invitation.post_letters` | Befehl | 1 | `apps.session` | personenbezogen | Briefe einer Ladung als versandt vermerken |
| `session.invitation.record_response` | Befehl | 1 | `apps.session` | personenbezogen | Rückmeldung zur Ladung eintragen |
| `session.invitation.remind` | Befehl | 1 | `apps.session` | personenbezogen | An die Ladung erinnern |
| `session.invitation.resend` | Befehl | 1 | `apps.session` | personenbezogen | Einladung erneut senden |
| `session.invitation.send` | Befehl | 1 | `apps.session` | nichtoeffentlich | Ladung versenden |
| `session.invitation.withdraw` | Befehl | 1 | `apps.session` | personenbezogen | Einladung zurückziehen |
| `session.legislativeterm.create` | Befehl | 1 | `apps.session` | intern | Wahlperiode anlegen |
| `session.legislativeterm.delete` | Befehl | 1 | `apps.session` | intern | Wahlperiode löschen |
| `session.legislativeterm.start` | Befehl | 1 | `apps.session` | intern | Wahlperiode wechseln |
| `session.legislativeterm.update` | Befehl | 1 | `apps.session` | intern | Wahlperiode ändern |
| `session.mandate.changed` | Ereignis | 1 | `apps.session` | personenbezogen | Recht aus dem Mandat geändert |
| `session.mandate_access.create` | Befehl | 1 | `apps.session` | personenbezogen | Einsicht für eine Person ohne Mandat zuweisen |
| `session.mandate_access.revoke` | Befehl | 1 | `apps.session` | personenbezogen | Zugewiesene Einsicht aufheben |
| `session.mandate_account.accept` | Befehl | 1 | `apps.session` | personenbezogen | Einladung zum Mandatskonto annehmen |
| `session.mandate_account.invite` | Befehl | 1 | `apps.session` | personenbezogen | Zum Mandatskonto einladen |
| `session.mandate_account.unlink` | Befehl | 1 | `apps.session` | personenbezogen | Mandatskonto lösen |
| `session.mandate_account.withdraw` | Befehl | 1 | `apps.session` | personenbezogen | Einladung zum Mandatskonto zurückziehen |
| `session.mandate_api.save` | Befehl | 1 | `apps.session` | intern | Anwendungen für Mandatskonten zulassen |
| `session.mandate_rules.save` | Befehl | 1 | `apps.session` | intern | Rechte aus dem Mandat festlegen |
| `session.meeting.apply_agenda_template` | Befehl | 1 | `apps.session` | nichtoeffentlich | Tagesordnungsvorlage übernehmen |
| `session.meeting.close` | Befehl | 1 | `apps.session` | nichtoeffentlich | Sitzung schließen |
| `session.meeting.create` | Befehl | 1 | `apps.session` | nichtoeffentlich | Sitzung anlegen |
| `session.meeting.create_series` | Befehl | 1 | `apps.session` | nichtoeffentlich | Sitzungstermine einer Serie anlegen |
| `session.meeting.interrupt` | Befehl | 1 | `apps.session` | nichtoeffentlich | Sitzung unterbrechen |
| `session.meeting.open` | Befehl | 1 | `apps.session` | nichtoeffentlich | Sitzung eröffnen |
| `session.meeting.resume` | Befehl | 1 | `apps.session` | nichtoeffentlich | Sitzung fortsetzen |
| `session.meeting.update` | Befehl | 1 | `apps.session` | nichtoeffentlich | Sitzung ändern, verschieben oder absagen |
| `session.meetingpackage.request` | Befehl | 1 | `apps.session` | nichtoeffentlich | Sitzungsmappe anfordern |
| `session.membership.create` | Befehl | 1 | `apps.session` | personenbezogen | Gremium besetzen |
| `session.membership.end` | Befehl | 1 | `apps.session` | personenbezogen | Besetzung beenden |
| `session.membership.replace` | Befehl | 1 | `apps.session` | personenbezogen | Nachrücken |
| `session.membership.update` | Befehl | 1 | `apps.session` | personenbezogen | Besetzung ändern |
| `session.minutes_draft.accept` | Befehl | 1 | `apps.session` | nichtoeffentlich | Vorschlag des Protokolldienstes übernehmen |
| `session.minutes_draft.propose` | Befehl | 1 | `apps.session` | nichtoeffentlich | Entwurf der Niederschrift vorschlagen |
| `session.minutes_draft.reject` | Befehl | 1 | `apps.session` | nichtoeffentlich | Vorschlag des Protokolldienstes verwerfen |
| `session.monthly_allowance.approve` | Befehl | 1 | `apps.session` | intern | Monatspauschalen genehmigen |
| `session.monthly_allowance.cancel` | Befehl | 1 | `apps.session` | personenbezogen | Monatspauschale stornieren |
| `session.monthly_allowance.export_csv` | Befehl | 1 | `apps.session` | intern | CSV-Datei Monatspauschalen abrufen |
| `session.monthly_allowance.export_sepa` | Befehl | 1 | `apps.session` | intern | SEPA-Datei Monatspauschalen erzeugen |
| `session.monthly_allowance.generate` | Befehl | 1 | `apps.session` | intern | Monatslauf Pauschalen |
| `session.monthly_rate.assign` | Befehl | 1 | `apps.session` | personenbezogen | Monatspauschale zuordnen |
| `session.monthly_rate.create` | Befehl | 1 | `apps.session` | intern | Monatspauschale anlegen |
| `session.monthly_rate.delete` | Befehl | 1 | `apps.session` | intern | Monatspauschale löschen |
| `session.monthly_rate.unassign` | Befehl | 1 | `apps.session` | personenbezogen | Zuordnung einer Monatspauschale entfernen |
| `session.monthly_rate.update` | Befehl | 1 | `apps.session` | intern | Monatspauschale ändern |
| `session.numbering_preset.apply` | Befehl | 1 | `apps.session` | intern | Voreinstellung für Nummernkreise übernehmen |
| `session.numberrange.advance` | Befehl | 1 | `apps.session` | intern | Nächste Nummer setzen |
| `session.numberrange.create` | Befehl | 1 | `apps.session` | intern | Nummernkreis anlegen |
| `session.numberrange.update` | Befehl | 1 | `apps.session` | intern | Nummernkreis ändern |
| `session.oparl_access.save` | Befehl | 1 | `apps.session` | intern | OParl-Schnittstelle freischalten oder sperren |
| `session.oparl_license.save` | Befehl | 1 | `apps.session` | intern | Lizenz der offenen Daten festlegen |
| `session.organization.create` | Befehl | 1 | `apps.session` | intern | Gremium anlegen |
| `session.organization.set_active` | Befehl | 1 | `apps.session` | intern | Gremium aktivieren oder deaktivieren |
| `session.organization.update` | Befehl | 1 | `apps.session` | intern | Gremium ändern |
| `session.paper.approve` | Befehl | 1 | `apps.session` | nichtoeffentlich | Vorlage freigeben |
| `session.paper.create` | Befehl | 1 | `apps.session` | nichtoeffentlich | Vorlage anlegen |
| `session.paper.derive` | Befehl | 1 | `apps.session` | nichtoeffentlich | Unternummer anlegen |
| `session.paper.reject` | Befehl | 1 | `apps.session` | nichtoeffentlich | Vorlage zurückweisen |
| `session.paper.rejected` | Ereignis | 1 | `apps.session` | intern | Vorlage zurückgewiesen |
| `session.paper.save_content` | Befehl | 1 | `apps.session` | nichtoeffentlich | Dokument einer Vorlage speichern |
| `session.paper.submit` | Befehl | 1 | `apps.session` | nichtoeffentlich | Vorlage zur Freigabe vorlegen |
| `session.paper.submitted` | Ereignis | 1 | `apps.session` | intern | Vorlage zur Freigabe vorgelegt |
| `session.paper.update` | Befehl | 1 | `apps.session` | nichtoeffentlich | Vorlage ändern |
| `session.paperkind.create` | Befehl | 1 | `apps.session` | intern | Vorlagenart anlegen |
| `session.paperkind.update` | Befehl | 1 | `apps.session` | intern | Vorlagenart ändern |
| `session.paperversion.create` | Befehl | 1 | `apps.session` | nichtoeffentlich | Fassung sichern |
| `session.paperversion.restore` | Befehl | 1 | `apps.session` | nichtoeffentlich | Fassung wiederherstellen |
| `session.payment.confirm` | Befehl | 1 | `apps.session` | intern | SEPA-Datei als ausgezahlt bestätigen |
| `session.payment.exported` | Ereignis | 1 | `apps.session` | personenbezogen | Zahlungsdatei erzeugt |
| `session.payment.import_statement` | Befehl | 1 | `apps.session` | personenbezogen | Kontoauszug zu SEPA-Dateien übernehmen |
| `session.payment.ordered` | Ereignis | 1 | `apps.session` | personenbezogen | Zahlungsauftrag an das Finanzverfahren |
| `session.payment.reissue` | Befehl | 1 | `apps.session` | personenbezogen | Rückläufer noch einmal auszahlen |
| `session.payment.report_return` | Befehl | 1 | `apps.session` | personenbezogen | Rückläufer einer Überweisung erfassen |
| `session.payment_order.confirm_payment` | Befehl | 1 | `apps.session` | personenbezogen | Zahlungsauftrag ausgezahlt |
| `session.payment_order.confirm_transfer` | Befehl | 1 | `apps.session` | personenbezogen | Zahlungsauftrag gebucht |
| `session.payment_order.reject` | Befehl | 1 | `apps.session` | personenbezogen | Zahlungsauftrag abgelehnt |
| `session.payment_order.report_return` | Befehl | 1 | `apps.session` | personenbezogen | Rückläufer zum Zahlungsauftrag |
| `session.person.create` | Befehl | 1 | `apps.session` | personenbezogen | Person anlegen |
| `session.person.deactivate` | Befehl | 1 | `apps.session` | personenbezogen | Person deaktivieren |
| `session.person.reactivate` | Befehl | 1 | `apps.session` | personenbezogen | Person reaktivieren |
| `session.person.update` | Befehl | 1 | `apps.session` | personenbezogen | Person ändern |
| `session.portal_publication.save` | Befehl | 1 | `apps.session` | intern | Veröffentlichung im Bürgerportal einstellen |
| `session.privacy_purge.run` | Befehl | 1 | `apps.session` | intern | Löschlauf starten |
| `session.privacy_settings.save` | Befehl | 1 | `apps.session` | intern | Datenschutz-Einstellungen speichern |
| `session.processing_feedback.save` | Befehl | 1 | `apps.session` | intern | Rückmeldung zur Bearbeitung festlegen |
| `session.processing_statistics.publish` | Befehl | 1 | `apps.session` | intern | Zahlen zu Anträgen veröffentlichen |
| `session.protocol.approve` | Befehl | 1 | `apps.session` | nichtoeffentlich | Niederschrift genehmigen |
| `session.protocol.create` | Befehl | 1 | `apps.session` | nichtoeffentlich | Niederschrift anlegen |
| `session.protocol.publish` | Befehl | 1 | `apps.session` | nichtoeffentlich | Niederschrift veröffentlichen |
| `session.protocol.reject` | Befehl | 1 | `apps.session` | nichtoeffentlich | Niederschrift zurückweisen |
| `session.protocol.submit` | Befehl | 1 | `apps.session` | nichtoeffentlich | Niederschrift zur Prüfung geben |
| `session.protocol.unpublish` | Befehl | 1 | `apps.session` | nichtoeffentlich | Veröffentlichung der Niederschrift zurücknehmen |
| `session.protocol.update` | Befehl | 1 | `apps.session` | nichtoeffentlich | Niederschrift bearbeiten |
| `session.protocol_approval.configure` | Befehl | 1 | `apps.session` | intern | Genehmigungsweg der Niederschrift einstellen |
| `session.protocol_correction.confirm` | Befehl | 1 | `apps.session` | nichtoeffentlich | Berichtigung bestätigen |
| `session.protocol_correction.propose` | Befehl | 1 | `apps.session` | nichtoeffentlich | Berichtigung der Niederschrift beantragen |
| `session.protocol_correction.reject` | Befehl | 1 | `apps.session` | nichtoeffentlich | Berichtigung ablehnen |
| `session.protocol_service.configure` | Befehl | 1 | `apps.session` | intern | Anbindung an einen Protokolldienst einrichten |
| `session.record.confirm_transfer` | Befehl | 1 | `apps.session` | intern | Übergabe an das DMS bestätigt |
| `session.record.create` | Befehl | 1 | `apps.session` | intern | Ordner in der Ablage anlegen |
| `session.record.delete` | Befehl | 1 | `apps.session` | intern | Ordner löschen |
| `session.record.reject` | Befehl | 1 | `apps.session` | intern | Übergabe an das DMS abgelehnt |
| `session.record.transfer` | Befehl | 1 | `apps.session` | intern | Akte an das DMS übergeben |
| `session.record.transfer_requested` | Ereignis | 1 | `apps.session` | intern | Übergabe an das DMS angefordert |
| `session.record.update` | Befehl | 1 | `apps.session` | nichtoeffentlich | Akte ändern |
| `session.record.upload` | Befehl | 1 | `apps.session` | nichtoeffentlich | Dokument in der Ablage ablegen |
| `session.reference_label.save` | Befehl | 1 | `apps.session` | intern | Bezeichnung der Nummer speichern |
| `session.reminder_settings.save` | Befehl | 1 | `apps.session` | intern | Erinnerungen einstellen |
| `session.resolution_forwarding.create` | Befehl | 1 | `apps.session` | nichtoeffentlich | Übergabe eines Beschlussauszugs dokumentieren |
| `session.resolution_number.assign` | Befehl | 1 | `apps.session` | nichtoeffentlich | Beschlussnummern vergeben |
| `session.response_period.delete` | Befehl | 1 | `apps.session` | intern | Antwortfrist löschen |
| `session.response_period.save` | Befehl | 1 | `apps.session` | intern | Antwortfrist festlegen |
| `session.role.changed` | Ereignis | 1 | `apps.session` | intern | Rolle geändert |
| `session.role.create` | Befehl | 1 | `apps.session` | intern | Rolle anlegen |
| `session.role.delete` | Befehl | 1 | `apps.session` | intern | Rolle löschen |
| `session.role.update` | Befehl | 1 | `apps.session` | intern | Rolle ändern |
| `session.role_assignment.create` | Befehl | 1 | `apps.session` | intern | Rolle mit Geltungsbereich oder Frist zuweisen |
| `session.role_assignment.revoke` | Befehl | 1 | `apps.session` | intern | Zuweisung mit Geltungsbereich oder Frist aufheben |
| `session.scoped_permissions.save` | Befehl | 1 | `apps.session` | intern | Rechte mit Geltungsbereich ein- oder ausschalten |
| `session.sepa_debtor.save` | Befehl | 1 | `apps.session` | intern | Auftraggeberkonto für den SEPA-Export setzen |
| `session.sso.configure` | Befehl | 1 | `apps.session` | intern | Anmeldedienst (Single Sign-on) einrichten |
| `session.standard_agenda_item.create` | Befehl | 1 | `apps.session` | intern | Standard-TOP anlegen |
| `session.standard_agenda_item.delete` | Befehl | 1 | `apps.session` | intern | Standard-TOP löschen |
| `session.standard_agenda_item.update` | Befehl | 1 | `apps.session` | intern | Standard-TOP ändern |
| `session.tenant.save_meeting_formats` | Befehl | 1 | `apps.session` | intern | Sitzungsformate einstellen |
| `session.textblock.create` | Befehl | 1 | `apps.session` | intern | Textbaustein anlegen |
| `session.textblock.delete` | Befehl | 1 | `apps.session` | intern | Textbaustein löschen |
| `session.textblock.update` | Befehl | 1 | `apps.session` | intern | Textbaustein ändern |
| `session.two_factor_policy.save` | Befehl | 1 | `apps.session` | intern | Zwei-Faktor-Pflicht einstellen |
| `session.user.assign_roles` | Befehl | 1 | `apps.session` | personenbezogen | Rollen zuweisen |
| `session.user.deactivate` | Befehl | 1 | `apps.session` | personenbezogen | Zugang deaktivieren |
| `session.user.reactivate` | Befehl | 1 | `apps.session` | personenbezogen | Zugang reaktivieren |
| `session.voting.record` | Befehl | 1 | `apps.session` | nichtoeffentlich | Abstimmung erfassen |
| `submission.progress_changed` | Ereignis | 1 | `apps.session` | nichtoeffentlich | Bearbeitung einer Einreichung fortgeschritten |
| `submission.received` | Ereignis | 1 | `apps.session` | nichtoeffentlich | Einreichung eingegangen |
| `submission.status_changed` | Ereignis | 1 | `apps.session` | nichtoeffentlich | Bearbeitungsstand einer Einreichung geändert |
| `submission.submit` | Befehl | 1 | `apps.session` | nichtoeffentlich | Antrag einreichen |
| `submission.withdraw` | Befehl | 1 | `apps.session` | nichtoeffentlich | Einreichung zurückziehen |
| `work.absence.cancel` | Befehl | 1 | `apps.work` | personenbezogen | Abwesenheit stornieren |
| `work.absence.create` | Befehl | 1 | `apps.work` | personenbezogen | Abwesenheit eintragen |
| `work.administration_contact.create` | Befehl | 1 | `apps.work` | personenbezogen | Verwaltungskontakt anlegen |
| `work.administration_contact.delete` | Befehl | 1 | `apps.work` | personenbezogen | Verwaltungskontakt entfernen |
| `work.agenda_item_note.create` | Befehl | 1 | `apps.work` | nichtoeffentlich | Beitrag zur Diskussion eines TOPs |
| `work.agenda_item_note.delete` | Befehl | 1 | `apps.work` | nichtoeffentlich | Beitrag zur Diskussion löschen |
| `work.agenda_item_position.acknowledge_outcome` | Befehl | 1 | `apps.work` | nichtoeffentlich | Abweichendes Ergebnis zur Kenntnis nehmen |
| `work.agenda_item_position.adopt_previous` | Befehl | 1 | `apps.work` | nichtoeffentlich | Position aus der letzten Beratung übernehmen |
| `work.agenda_item_position.dismiss_previous` | Befehl | 1 | `apps.work` | nichtoeffentlich | Position aus der letzten Beratung verwerfen |
| `work.agenda_item_position.save` | Befehl | 1 | `apps.work` | nichtoeffentlich | Position zu einem TOP speichern |
| `work.agenda_private_note.save` | Befehl | 1 | `apps.work` | nichtoeffentlich | Private Notiz zu einem TOP speichern |
| `work.agenda_speech_note.create_document` | Befehl | 1 | `apps.work` | nichtoeffentlich | Redebeitrag als Dokument anlegen |
| `work.agenda_speech_note.delete` | Befehl | 1 | `apps.work` | nichtoeffentlich | Redebeitrag zu einem TOP löschen |
| `work.agenda_speech_note.save` | Befehl | 1 | `apps.work` | nichtoeffentlich | Redebeitrag zu einem TOP speichern |
| `work.application.create` | Befehl | 1 | `apps.work` | intern | Anwendung registrieren |
| `work.application.delete` | Befehl | 1 | `apps.work` | intern | Anwendung löschen |
| `work.application.lock` | Befehl | 1 | `apps.work` | intern | Anwendung sperren |
| `work.application.renew_secret` | Befehl | 1 | `apps.work` | intern | Neues Client-Secret setzen |
| `work.application.unlock` | Befehl | 1 | `apps.work` | intern | Anwendung entsperren |
| `work.appointment.create` | Befehl | 1 | `apps.work` | intern | Termin anlegen |
| `work.appointment.delete` | Befehl | 1 | `apps.work` | intern | Termin löschen |
| `work.appointment.respond` | Befehl | 1 | `apps.work` | intern | Auf eine Einladung antworten |
| `work.appointment.update` | Befehl | 1 | `apps.work` | intern | Termin ändern |
| `work.appointment_poll.add_proposal` | Befehl | 1 | `apps.work` | intern | Vorschlag ergänzen |
| `work.appointment_poll.create` | Befehl | 1 | `apps.work` | intern | Terminumfrage anlegen |
| `work.appointment_poll.decide` | Befehl | 1 | `apps.work` | intern | Terminumfrage festlegen |
| `work.appointment_poll.delete` | Befehl | 1 | `apps.work` | intern | Terminumfrage löschen |
| `work.appointment_poll.respond` | Befehl | 1 | `apps.work` | intern | Auf eine Terminumfrage antworten |
| `work.appointment_poll.revoke_link` | Befehl | 1 | `apps.work` | intern | Link für Gäste einer Terminumfrage widerrufen |
| `work.appointment_poll.share_link` | Befehl | 1 | `apps.work` | intern | Link für Gäste einer Terminumfrage einschalten |
| `work.approval.decide` | Befehl | 1 | `apps.work` | intern | Freigabe entscheiden |
| `work.approval.request` | Befehl | 1 | `apps.work` | intern | Freigabe anfragen |
| `work.calendar_device.create` | Befehl | 1 | `apps.work` | intern | Zugang für ein Kalenderprogramm anlegen |
| `work.calendar_device.delete` | Befehl | 1 | `apps.work` | intern | Zugang für ein Kalenderprogramm entfernen |
| `work.calendar_feed.regenerate` | Befehl | 1 | `apps.work` | personenbezogen | Kalender-Feed erneuern |
| `work.change_request.approve` | Befehl | 1 | `apps.work` | personenbezogen | Änderungsantrag genehmigen |
| `work.change_request.reject` | Befehl | 1 | `apps.work` | personenbezogen | Änderungsantrag ablehnen |
| `work.change_request.submit` | Befehl | 1 | `apps.work` | personenbezogen | Änderungsantrag einreichen |
| `work.change_request.withdraw` | Befehl | 1 | `apps.work` | personenbezogen | Änderungsantrag zurückziehen |
| `work.checklistitem.create` | Befehl | 1 | `apps.work` | intern | Punkt der Checkliste anlegen |
| `work.checklistitem.delete` | Befehl | 1 | `apps.work` | intern | Punkt der Checkliste löschen |
| `work.checklistitem.toggle` | Befehl | 1 | `apps.work` | intern | Punkt der Checkliste abhaken |
| `work.coalition.accept` | Befehl | 1 | `apps.work` | intern | Einladung in eine Koalition annehmen |
| `work.coalition.create` | Befehl | 1 | `apps.work` | intern | Koalition gründen |
| `work.coalition.invite` | Befehl | 1 | `apps.work` | intern | Organisation in eine Koalition einladen |
| `work.coalition.leave` | Befehl | 1 | `apps.work` | intern | Aus einer Koalition austreten |
| `work.coalition.rename` | Befehl | 1 | `apps.work` | intern | Koalition umbenennen |
| `work.comment.create` | Befehl | 1 | `apps.work` | intern | Kommentar anlegen |
| `work.comment.resolve` | Befehl | 1 | `apps.work` | intern | Kommentar erledigen |
| `work.content.changed` | Ereignis | 1 | `apps.work` | intern | Inhalt einer Organisation geändert |
| `work.council_party.create` | Befehl | 1 | `apps.work` | personenbezogen | Ratsfraktion anlegen |
| `work.council_party.delete` | Befehl | 1 | `apps.work` | personenbezogen | Ratsfraktion löschen |
| `work.council_party.update` | Befehl | 1 | `apps.work` | personenbezogen | Ratsfraktion ändern |
| `work.data_export.create` | Befehl | 1 | `apps.work` | personenbezogen | Datenexport anstoßen |
| `work.data_export.delete` | Befehl | 1 | `apps.work` | personenbezogen | Datenexport löschen |
| `work.document.approval_decided` | Ereignis | 1 | `apps.work` | intern | Freigabe eines Dokuments entschieden |
| `work.document.approval_requested` | Ereignis | 1 | `apps.work` | intern | Freigabe eines Dokuments angefragt |
| `work.document.assign` | Befehl | 1 | `apps.work` | intern | Federführung übertragen |
| `work.document.assign_contributors` | Befehl | 1 | `apps.work` | intern | Mitarbeit festlegen |
| `work.document.assign_topics` | Befehl | 1 | `apps.work` | intern | Themen zuordnen |
| `work.document.assigned` | Ereignis | 1 | `apps.work` | intern | Federführung eines Dokuments übertragen |
| `work.document.change_due_date` | Befehl | 1 | `apps.work` | intern | Frist ändern |
| `work.document.change_status` | Befehl | 1 | `apps.work` | intern | Status eines Dokuments ändern |
| `work.document.commented` | Ereignis | 1 | `apps.work` | intern | Dokument kommentiert |
| `work.document.create` | Befehl | 1 | `apps.work` | intern | Dokument anlegen |
| `work.document.create_from_inquiry` | Befehl | 1 | `apps.work` | personenbezogen | Antwortentwurf als Dokument übernehmen |
| `work.document.import` | Befehl | 1 | `apps.work` | intern | Dokumente aus PDF oder DOCX übernehmen |
| `work.document.link_meeting` | Befehl | 1 | `apps.work` | intern | Bezugssitzung setzen |
| `work.document.link_parent` | Befehl | 1 | `apps.work` | intern | Bezugsantrag setzen |
| `work.document.move` | Befehl | 1 | `apps.work` | intern | Dokument verschieben |
| `work.document.move_selection` | Befehl | 1 | `apps.work` | intern | Dokumente verschieben |
| `work.document.purge` | Befehl | 1 | `apps.work` | intern | Dokument endgültig löschen |
| `work.document.record_submission` | Befehl | 1 | `apps.work` | intern | Einreichung am Dokument festhalten |
| `work.document.restore` | Befehl | 1 | `apps.work` | intern | Dokument aus dem Papierkorb wiederherstellen |
| `work.document.save` | Befehl | 1 | `apps.work` | intern | Dokument speichern |
| `work.document.save_live` | Befehl | 1 | `apps.work` | intern | Stand der Live-Bearbeitung sichern |
| `work.document.set_draft_mark` | Befehl | 1 | `apps.work` | intern | Dokument als Entwurf kennzeichnen |
| `work.document.share` | Befehl | 1 | `apps.work` | intern | Dokument teilen |
| `work.document.shared` | Ereignis | 1 | `apps.work` | intern | Dokument für eine Person freigegeben |
| `work.document.status_changed` | Ereignis | 1 | `apps.work` | intern | Dokumentstatus in Work geändert |
| `work.document.trash` | Befehl | 1 | `apps.work` | intern | Dokument in den Papierkorb legen |
| `work.document_attachment.create` | Befehl | 1 | `apps.work` | intern | Anhänge an ein Dokument hängen |
| `work.document_attachment.delete` | Befehl | 1 | `apps.work` | intern | Anhang entfernen |
| `work.document_attachment.rename` | Befehl | 1 | `apps.work` | intern | Anhang umbenennen |
| `work.documenttype.create` | Befehl | 1 | `apps.work` | intern | Dokumenttyp anlegen |
| `work.documenttype.delete` | Befehl | 1 | `apps.work` | intern | Dokumenttyp löschen |
| `work.documenttype.update` | Befehl | 1 | `apps.work` | intern | Dokumenttyp ändern |
| `work.e2e_backup.create` | Befehl | 1 | `apps.work` | intern | Schlüsselsicherung anlegen (Ende-zu-Ende) |
| `work.e2e_backup.discard_previous` | Befehl | 1 | `apps.work` | intern | Frühere Schlüsselsicherung verwerfen (Ende-zu-Ende) |
| `work.e2e_backup.store_keys` | Befehl | 1 | `apps.work` | intern | Sitzungen sichern (Ende-zu-Ende) |
| `work.e2e_device.delete` | Befehl | 1 | `apps.work` | intern | Gerät entfernen (Ende-zu-Ende) |
| `work.e2e_device.upload_keys` | Befehl | 1 | `apps.work` | intern | Geräteschlüssel hochladen (Ende-zu-Ende) |
| `work.e2e_identity.upload` | Befehl | 1 | `apps.work` | intern | Identität hochladen (Ende-zu-Ende) |
| `work.e2e_key.claim` | Befehl | 1 | `apps.work` | intern | Einmalschlüssel abholen (Ende-zu-Ende) |
| `work.e2e_to_device.acknowledge` | Befehl | 1 | `apps.work` | intern | Empfang bestätigen (Ende-zu-Ende) |
| `work.e2e_to_device.send` | Befehl | 1 | `apps.work` | intern | Nachricht an Geräte senden (Ende-zu-Ende) |
| `work.e2e_vault.store` | Befehl | 1 | `apps.work` | intern | Tresor speichern (Ende-zu-Ende) |
| `work.encrypted_agenda_item_note.create` | Befehl | 1 | `apps.work` | nichtoeffentlich | Verschlüsselt zur Diskussion eines TOPs beitragen |
| `work.encrypted_comment.create` | Befehl | 1 | `apps.work` | intern | Dokument verschlüsselt kommentieren |
| `work.factionagendaitem.accept` | Befehl | 1 | `apps.work` | nichtoeffentlich | Vorschlag aufnehmen |
| `work.factionagendaitem.add_in_session` | Befehl | 1 | `apps.work` | nichtoeffentlich | TOP in der laufenden Sitzung ergänzen |
| `work.factionagendaitem.add_link` | Befehl | 1 | `apps.work` | nichtoeffentlich | Verweis am TOP ergänzen |
| `work.factionagendaitem.assign_tasks` | Befehl | 1 | `apps.work` | nichtoeffentlich | Aufgaben aus dem TOP vergeben |
| `work.factionagendaitem.clear_decision` | Befehl | 1 | `apps.work` | nichtoeffentlich | Abstimmung entfernen |
| `work.factionagendaitem.create` | Befehl | 1 | `apps.work` | nichtoeffentlich | TOP eintragen |
| `work.factionagendaitem.create_task` | Befehl | 1 | `apps.work` | nichtoeffentlich | Aufgabe zum TOP anlegen |
| `work.factionagendaitem.delete` | Befehl | 1 | `apps.work` | nichtoeffentlich | TOP löschen |
| `work.factionagendaitem.link_motion` | Befehl | 1 | `apps.work` | nichtoeffentlich | Dokument am TOP verknüpfen |
| `work.factionagendaitem.link_paper` | Befehl | 1 | `apps.work` | nichtoeffentlich | RIS-Vorlage am TOP verknüpfen |
| `work.factionagendaitem.move` | Befehl | 1 | `apps.work` | nichtoeffentlich | TOP verschieben |
| `work.factionagendaitem.move_in_session` | Befehl | 1 | `apps.work` | nichtoeffentlich | TOP in der laufenden Sitzung verschieben |
| `work.factionagendaitem.proposal_decided` | Ereignis | 1 | `apps.work` | intern | Über einen TOP-Vorschlag entschieden |
| `work.factionagendaitem.propose` | Befehl | 1 | `apps.work` | nichtoeffentlich | TOP vorschlagen |
| `work.factionagendaitem.proposed` | Ereignis | 1 | `apps.work` | intern | TOP für eine Fraktionssitzung vorgeschlagen |
| `work.factionagendaitem.record_decision` | Befehl | 1 | `apps.work` | nichtoeffentlich | Abstimmung erfassen |
| `work.factionagendaitem.reject` | Befehl | 1 | `apps.work` | nichtoeffentlich | Vorschlag ablehnen |
| `work.factionagendaitem.remove_link` | Befehl | 1 | `apps.work` | nichtoeffentlich | Verweis am TOP entfernen |
| `work.factionagendaitem.toggle_task` | Befehl | 1 | `apps.work` | intern | Aufgabe aus dem TOP abhaken oder wieder öffnen |
| `work.factionagendaitem.unlink_motion` | Befehl | 1 | `apps.work` | nichtoeffentlich | Verknüpfung mit einem Dokument lösen |
| `work.factionagendaitem.unlink_paper` | Befehl | 1 | `apps.work` | nichtoeffentlich | Verknüpfung mit einer RIS-Vorlage lösen |
| `work.factionagendaitem.update` | Befehl | 1 | `apps.work` | nichtoeffentlich | TOP ändern |
| `work.factionagendaitem.update_notes` | Befehl | 1 | `apps.work` | nichtoeffentlich | Notizen eines TOPs speichern |
| `work.factionagendaitemattachment.create` | Befehl | 1 | `apps.work` | nichtoeffentlich | Anlage an den TOP hängen |
| `work.factionagendaitemattachment.delete` | Befehl | 1 | `apps.work` | nichtoeffentlich | Anlage vom TOP entfernen |
| `work.factionattendance.add` | Befehl | 1 | `apps.work` | personenbezogen | Teilnahme hinzufügen |
| `work.factionattendance.change_participation` | Befehl | 1 | `apps.work` | personenbezogen | Teilnahmeart ändern |
| `work.factionattendance.check_in` | Befehl | 1 | `apps.work` | personenbezogen | Anwesenheit eintragen |
| `work.factionattendance.check_out` | Befehl | 1 | `apps.work` | personenbezogen | Gehen eintragen |
| `work.factionattendance.record` | Befehl | 1 | `apps.work` | personenbezogen | Anwesenheit in der laufenden Sitzung erfassen |
| `work.factionattendance.respond` | Befehl | 1 | `apps.work` | personenbezogen | Zur Fraktionssitzung zu- oder absagen |
| `work.factionmeeting.accept_proposals` | Befehl | 1 | `apps.work` | nichtoeffentlich | Mehrere Vorschläge aufnehmen |
| `work.factionmeeting.acknowledge_agenda_change` | Befehl | 1 | `apps.work` | intern | Änderung der Tagesordnung ohne E-Mail übernehmen |
| `work.factionmeeting.approve_protocol` | Befehl | 1 | `apps.work` | intern | Protokoll einer Fraktionssitzung genehmigen |
| `work.factionmeeting.assign_roles` | Befehl | 1 | `apps.work` | personenbezogen | Sitzungsleitung und Schriftführung festlegen |
| `work.factionmeeting.cancel` | Befehl | 1 | `apps.work` | intern | Fraktionssitzung absagen |
| `work.factionmeeting.change_status` | Befehl | 1 | `apps.work` | intern | Status einer Fraktionssitzung ändern |
| `work.factionmeeting.confirm_attendance` | Befehl | 1 | `apps.work` | personenbezogen | Teilnahmen final bestätigen |
| `work.factionmeeting.create` | Befehl | 1 | `apps.work` | intern | Fraktionssitzung anlegen |
| `work.factionmeeting.delete` | Befehl | 1 | `apps.work` | intern | Fraktionssitzung löschen |
| `work.factionmeeting.end` | Befehl | 1 | `apps.work` | intern | Fraktionssitzung beenden |
| `work.factionmeeting.import_internal_items` | Befehl | 1 | `apps.work` | nichtoeffentlich | Vorschläge einer nichtöffentlichen Unterlage als TOPs übernehmen |
| `work.factionmeeting.import_ris_items` | Befehl | 1 | `apps.work` | nichtoeffentlich | Vorlagen in die Tagesordnung importieren |
| `work.factionmeeting.invite` | Befehl | 1 | `apps.work` | intern | Zur Fraktionssitzung einladen |
| `work.factionmeeting.invited` | Ereignis | 1 | `apps.work` | intern | Einladung zur Fraktionssitzung versendet |
| `work.factionmeeting.protocol_approved` | Ereignis | 1 | `apps.work` | intern | Protokoll einer Fraktionssitzung genehmigt |
| `work.factionmeeting.reject_proposals` | Befehl | 1 | `apps.work` | nichtoeffentlich | Mehrere Vorschläge ablehnen |
| `work.factionmeeting.release_invitations` | Befehl | 1 | `apps.work` | intern | Einladungsversand freigeben |
| `work.factionmeeting.remind_open` | Befehl | 1 | `apps.work` | intern | Eingeladene ohne Rückmeldung erinnern |
| `work.factionmeeting.rescheduled` | Ereignis | 1 | `apps.work` | intern | Eingeladene Fraktionssitzung durch die Reihe geändert |
| `work.factionmeeting.rsvp_reminded` | Ereignis | 1 | `apps.work` | intern | Eingeladene ohne Rückmeldung erinnert |
| `work.factionmeeting.start` | Befehl | 1 | `apps.work` | intern | Fraktionssitzung beginnen |
| `work.factionmeeting.undo_start` | Befehl | 1 | `apps.work` | intern | Start einer Fraktionssitzung zurücknehmen |
| `work.factionmeeting.update` | Befehl | 1 | `apps.work` | intern | Angaben einer Fraktionssitzung ändern |
| `work.factionmeeting.upload_internal_document` | Befehl | 1 | `apps.work` | nichtoeffentlich | Nichtöffentliche Unterlage einlesen |
| `work.factionmeetingexception.create` | Befehl | 1 | `apps.work` | intern | Ausnahmezeitraum eintragen |
| `work.factionmeetingexception.delete` | Befehl | 1 | `apps.work` | intern | Ausnahme entfernen |
| `work.factionmeetingschedule.configure_automation` | Befehl | 1 | `apps.work` | intern | Automatik der Sitzungsreihe einstellen |
| `work.factionmeetingschedule.create` | Befehl | 1 | `apps.work` | intern | Sitzungsreihe anlegen |
| `work.factionmeetingschedule.delete` | Befehl | 1 | `apps.work` | intern | Sitzungsreihe löschen |
| `work.factionmeetingschedule.restore_date` | Befehl | 1 | `apps.work` | intern | Gelöschten Termin wiederherstellen |
| `work.factionmeetingschedule.toggle` | Befehl | 1 | `apps.work` | intern | Sitzungsreihe pausieren oder fortsetzen |
| `work.factionmeetingschedule.update` | Befehl | 1 | `apps.work` | intern | Sitzungsreihe bearbeiten |
| `work.factionprotocolentry.create` | Befehl | 1 | `apps.work` | nichtoeffentlich | Protokolleintrag erfassen |
| `work.factionprotocolentry.create_task` | Befehl | 1 | `apps.work` | nichtoeffentlich | Aufgabe aus einem Protokolleintrag anlegen |
| `work.factionprotocolentry.delete` | Befehl | 1 | `apps.work` | nichtoeffentlich | Protokolleintrag löschen |
| `work.factionprotocolentry.update` | Befehl | 1 | `apps.work` | nichtoeffentlich | Protokolleintrag ändern |
| `work.factionstandardagendaitem.apply_suggestion` | Befehl | 1 | `apps.work` | intern | Übliche Standard-Tagesordnung übernehmen |
| `work.factionstandardagendaitem.create` | Befehl | 1 | `apps.work` | nichtoeffentlich | Standard-TOP anlegen |
| `work.factionstandardagendaitem.delete` | Befehl | 1 | `apps.work` | intern | Standard-TOP entfernen |
| `work.factionstandardagendaitem.move` | Befehl | 1 | `apps.work` | intern | Standard-TOP verschieben |
| `work.factionsuspensionrule.create` | Befehl | 1 | `apps.work` | intern | Ausfallregel anlegen |
| `work.factionsuspensionrule.delete` | Befehl | 1 | `apps.work` | intern | Ausfallregel entfernen |
| `work.file_annotation.create` | Befehl | 1 | `apps.work` | nichtoeffentlich | Anmerkung an einer Datei |
| `work.file_annotation.delete` | Befehl | 1 | `apps.work` | nichtoeffentlich | Anmerkung an einer Datei löschen |
| `work.folder.create` | Befehl | 1 | `apps.work` | intern | Ordner anlegen |
| `work.folder.delete` | Befehl | 1 | `apps.work` | intern | Ordner löschen |
| `work.folder.set_ki_source` | Befehl | 1 | `apps.work` | intern | Ordner als Quelle für Entwürfe freigeben |
| `work.folder.update` | Befehl | 1 | `apps.work` | intern | Ordner ändern |
| `work.foldershare.delete` | Befehl | 1 | `apps.work` | intern | Ordner-Freigabe entziehen |
| `work.foldershare.save` | Befehl | 1 | `apps.work` | intern | Ordner für einen Gast freigeben |
| `work.foldershare.update` | Befehl | 1 | `apps.work` | intern | Ordner-Freigabe ändern |
| `work.full_export.create` | Befehl | 1 | `apps.work` | personenbezogen | Gesamtexport anstoßen |
| `work.full_export.delete` | Befehl | 1 | `apps.work` | personenbezogen | Gesamtexport löschen |
| `work.guest.invite` | Befehl | 1 | `apps.work` | personenbezogen | Gast einladen |
| `work.guest.resend_access` | Befehl | 1 | `apps.work` | personenbezogen | Zugang eines Gastes erneut senden |
| `work.hint.postpone` | Befehl | 1 | `apps.work` | intern | Hinweis zurückstellen |
| `work.inquiry.dismiss` | Befehl | 1 | `apps.work` | intern | Weitergeleitete Anfrage verwerfen |
| `work.inquiryinbox.update` | Befehl | 1 | `apps.work` | intern | Eingang für Anfragen einstellen |
| `work.invitation.accept` | Befehl | 1 | `apps.work` | personenbezogen | Einladung annehmen |
| `work.invitation.cancel` | Befehl | 1 | `apps.work` | personenbezogen | Einladung zurückziehen |
| `work.invitation.create` | Befehl | 1 | `apps.work` | personenbezogen | Mitglied einladen |
| `work.invitation.resend` | Befehl | 1 | `apps.work` | personenbezogen | Einladung erneut senden |
| `work.letterhead.create` | Befehl | 1 | `apps.work` | intern | Briefkopf anlegen |
| `work.letterhead.delete` | Befehl | 1 | `apps.work` | intern | Briefkopf löschen |
| `work.letterhead.update` | Befehl | 1 | `apps.work` | intern | Briefkopf ändern |
| `work.meeting_preparation.complete` | Befehl | 1 | `apps.work` | nichtoeffentlich | Vorbereitung abschließen |
| `work.meeting_preparation.reopen` | Befehl | 1 | `apps.work` | nichtoeffentlich | Vorbereitung wieder öffnen |
| `work.meeting_preparation.update_notes` | Befehl | 1 | `apps.work` | nichtoeffentlich | Sitzungsnotizen speichern |
| `work.membership.apply_committee_suggestions` | Befehl | 1 | `apps.work` | personenbezogen | Gremien aus dem RIS übernehmen |
| `work.membership.approve_registration` | Befehl | 1 | `apps.work` | personenbezogen | Registrierungsanfrage freischalten |
| `work.membership.assign_committees` | Befehl | 1 | `apps.work` | personenbezogen | Gremien eines Mitglieds zuordnen |
| `work.membership.assign_roles` | Befehl | 1 | `apps.work` | personenbezogen | Rollen eines Mitglieds zuordnen |
| `work.membership.assign_topics` | Befehl | 1 | `apps.work` | personenbezogen | Fachgebiete eines Mitglieds zuordnen |
| `work.membership.cancel_deletion` | Befehl | 1 | `apps.work` | personenbezogen | Geplante Löschung zurücknehmen |
| `work.membership.deactivate` | Befehl | 1 | `apps.work` | personenbezogen | Mitglied deaktivieren |
| `work.membership.joined` | Ereignis | 1 | `apps.work` | intern | Mitglied einer Organisation beigetreten |
| `work.membership.leave` | Befehl | 1 | `apps.work` | personenbezogen | Organisation verlassen |
| `work.membership.link_person` | Befehl | 1 | `apps.work` | personenbezogen | Mitglied mit RIS-Person verknüpfen |
| `work.membership.reactivate` | Befehl | 1 | `apps.work` | personenbezogen | Mitglied reaktivieren |
| `work.membership.reject_registration` | Befehl | 1 | `apps.work` | personenbezogen | Registrierungsanfrage ablehnen |
| `work.membership.remove` | Befehl | 1 | `apps.work` | personenbezogen | Mitglied entfernen |
| `work.membership.schedule_deletion` | Befehl | 1 | `apps.work` | personenbezogen | Mitglied auf „Nur Lesen“ setzen |
| `work.membership.unlink_person` | Befehl | 1 | `apps.work` | personenbezogen | Verknüpfung mit der RIS-Person entfernen |
| `work.membership.update_permissions` | Befehl | 1 | `apps.work` | personenbezogen | Einzelrechte eines Mitglieds ändern |
| `work.membership.update_sworn_in` | Befehl | 1 | `apps.work` | personenbezogen | Vereidigung vermerken |
| `work.news.mark_seen` | Befehl | 1 | `apps.work` | intern | Neuigkeiten als gesehen merken |
| `work.notification.mark_all_seen` | Befehl | 1 | `apps.work` | intern | Alle Benachrichtigungen als gelesen markieren |
| `work.notification.mark_seen` | Befehl | 1 | `apps.work` | intern | Benachrichtigung als gelesen markieren |
| `work.notification_preference.update` | Befehl | 1 | `apps.work` | personenbezogen | Benachrichtigungen einstellen |
| `work.organization.assign_parties` | Befehl | 1 | `apps.work` | intern | Parteizugehörigkeit festlegen |
| `work.organization.configure_encryption` | Befehl | 1 | `apps.work` | intern | Ende-zu-Ende-Verschlüsselung einstellen |
| `work.organization.configure_faction_meetings` | Befehl | 1 | `apps.work` | intern | Fraktionssitzungen einstellen |
| `work.organization.configure_registration` | Befehl | 1 | `apps.work` | intern | Selbstregistrierung einstellen |
| `work.organization.rename_coalition` | Befehl | 1 | `apps.work` | intern | Koalition benennen |
| `work.organization.send_test_mail` | Befehl | 1 | `apps.work` | intern | Testmail senden |
| `work.organization.transfer_ownership` | Befehl | 1 | `apps.work` | personenbezogen | Eigentümerschaft übertragen |
| `work.organization.update` | Befehl | 1 | `apps.work` | intern | Stammdaten der Organisation ändern |
| `work.organization.update_contact` | Befehl | 1 | `apps.work` | intern | Kontaktdaten der Organisation ändern |
| `work.organization.update_discoverability` | Befehl | 1 | `apps.work` | intern | Auffindbarkeit in der Partei ändern |
| `work.organization.update_mail_delivery` | Befehl | 1 | `apps.work` | personenbezogen | E-Mail-Versand einstellen |
| `work.organization.update_security` | Befehl | 1 | `apps.work` | intern | Anmeldesicherheit ändern |
| `work.organization.update_trash_retention` | Befehl | 1 | `apps.work` | intern | Papierkorb automatisch leeren |
| `work.organization_share.create` | Befehl | 1 | `apps.work` | intern, personenbezogen | Mit einer anderen Organisation teilen |
| `work.organization_share.decline` | Befehl | 1 | `apps.work` | intern | Eingehende Freigabe entfernen |
| `work.organization_share.revoke` | Befehl | 1 | `apps.work` | intern | Freigabe an eine Organisation entziehen |
| `work.paper_comment.create` | Befehl | 1 | `apps.work` | nichtoeffentlich | Vorlage kommentieren |
| `work.paper_comment.delete` | Befehl | 1 | `apps.work` | nichtoeffentlich | Kommentar zu einer Vorlage löschen |
| `work.profile.follow_committees` | Befehl | 1 | `apps.work` | personenbezogen | Meine Gremien festlegen |
| `work.profile.remove_avatar` | Befehl | 1 | `apps.work` | personenbezogen | Profilbild entfernen |
| `work.profile.update` | Befehl | 1 | `apps.work` | personenbezogen | Profil ändern |
| `work.profile.update_expertise` | Befehl | 1 | `apps.work` | personenbezogen | Eigene Fachgebiete festlegen |
| `work.profile.update_visibility` | Befehl | 1 | `apps.work` | personenbezogen | Sichtbarkeit im Team ändern |
| `work.public_api_access.regenerate_token` | Befehl | 1 | `apps.work` | intern | Token der Fraktions-API erneuern |
| `work.public_api_access.update` | Befehl | 1 | `apps.work` | intern | Öffentliche Fraktions-API einstellen |
| `work.push_device.register` | Befehl | 1 | `apps.work` | personenbezogen | Gerät für Push-Mitteilungen einrichten |
| `work.push_device.remove` | Befehl | 1 | `apps.work` | personenbezogen | Gerät für Push-Mitteilungen entfernen |
| `work.push_device.test` | Befehl | 1 | `apps.work` | personenbezogen | Probemitteilung schicken |
| `work.push_device.update` | Befehl | 1 | `apps.work` | personenbezogen | Gerät für Push-Mitteilungen ändern |
| `work.revision.restore` | Befehl | 1 | `apps.work` | intern | Frühere Fassung wiederherstellen |
| `work.risreassignment.revert` | Befehl | 1 | `apps.work` | intern | Übernahme aus dem Ratsinformationssystem zurücknehmen |
| `work.role.create` | Befehl | 1 | `apps.work` | intern | Rolle anlegen |
| `work.role.delete` | Befehl | 1 | `apps.work` | intern | Rolle löschen |
| `work.role.reset_to_default` | Befehl | 1 | `apps.work` | intern | Rolle auf den Standard zurücksetzen |
| `work.role.restore_defaults` | Befehl | 1 | `apps.work` | intern | Fehlende Standardrollen anlegen |
| `work.role.update` | Befehl | 1 | `apps.work` | intern | Rolle ändern |
| `work.share.delete` | Befehl | 1 | `apps.work` | intern | Freigabe entziehen |
| `work.share.update` | Befehl | 1 | `apps.work` | intern | Freigabe ändern |
| `work.submission_connection.connect` | Befehl | 1 | `apps.work` | intern | Mit der Verwaltung verbinden |
| `work.submission_connection.disconnect` | Befehl | 1 | `apps.work` | intern | Verbindung zur Verwaltung trennen |
| `work.supplementary_document.add_link` | Befehl | 1 | `apps.work` | nichtoeffentlich | Verweis zu einem TOP ergänzen |
| `work.supplementary_document.delete` | Befehl | 1 | `apps.work` | nichtoeffentlich | Anlage zu einem TOP entfernen |
| `work.supplementary_document.upload` | Befehl | 1 | `apps.work` | nichtoeffentlich | Datei zu einem TOP hochladen |
| `work.support_ticket.close` | Befehl | 1 | `apps.work` | intern | Support-Ticket schließen |
| `work.support_ticket.create` | Befehl | 1 | `apps.work` | intern | Support-Ticket anlegen |
| `work.support_ticket.reopen` | Befehl | 1 | `apps.work` | intern | Support-Ticket wieder öffnen |
| `work.support_ticket.replied` | Ereignis | 1 | `apps.work` | intern | Support hat auf ein Ticket geantwortet |
| `work.support_ticket.reply` | Befehl | 1 | `apps.work` | intern | Auf ein Support-Ticket antworten |
| `work.support_ticket.status_changed` | Ereignis | 1 | `apps.work` | intern | Status eines Support-Tickets geändert |
| `work.task.add_encrypted_comment` | Befehl | 1 | `apps.work` | intern | Aufgabe verschlüsselt kommentieren |
| `work.task.assigned` | Ereignis | 1 | `apps.work` | intern | Aufgabe zugewiesen |
| `work.task.change_status` | Befehl | 1 | `apps.work` | intern | Status einer Aufgabe ändern |
| `work.task.comment` | Befehl | 1 | `apps.work` | intern | Aufgabe kommentieren |
| `work.task.commented` | Ereignis | 1 | `apps.work` | intern | Aufgabe kommentiert |
| `work.task.completed` | Ereignis | 1 | `apps.work` | intern | Aufgabe erledigt |
| `work.task.create` | Befehl | 1 | `apps.work` | intern | Aufgabe anlegen |
| `work.task.create_from_agenda_item` | Befehl | 1 | `apps.work` | nichtoeffentlich | Aufgabe aus einem TOP anlegen |
| `work.task.delete` | Befehl | 1 | `apps.work` | intern | Aufgabe löschen |
| `work.task.import` | Befehl | 1 | `apps.work` | intern | Aufgaben aus einer Datei übernehmen |
| `work.task.import_from_protocol` | Befehl | 1 | `apps.work` | intern | Aufgaben aus Protokolleinträgen übernehmen |
| `work.task.move` | Befehl | 1 | `apps.work` | intern | Aufgabe verschieben |
| `work.task.share` | Befehl | 1 | `apps.work` | intern | Aufgabe teilen |
| `work.task.toggle_completion` | Befehl | 1 | `apps.work` | intern | Aufgabe erledigen oder wieder öffnen |
| `work.task.toggle_label` | Befehl | 1 | `apps.work` | intern | Label an einer Aufgabe umschalten |
| `work.task.update` | Befehl | 1 | `apps.work` | intern | Aufgabe ändern |
| `work.task_attachment.create` | Befehl | 1 | `apps.work` | intern | Anhang an eine Aufgabe hängen |
| `work.task_attachment.delete` | Befehl | 1 | `apps.work` | intern | Anhang einer Aufgabe entfernen |
| `work.task_checklist_item.create` | Befehl | 1 | `apps.work` | intern | Punkt der Checkliste anlegen |
| `work.task_checklist_item.delete` | Befehl | 1 | `apps.work` | intern | Punkt der Checkliste löschen |
| `work.task_checklist_item.reorder` | Befehl | 1 | `apps.work` | intern | Checkliste ordnen |
| `work.task_checklist_item.toggle` | Befehl | 1 | `apps.work` | intern | Punkt der Checkliste abhaken |
| `work.task_label.create` | Befehl | 1 | `apps.work` | intern | Label anlegen |
| `work.task_label.delete` | Befehl | 1 | `apps.work` | intern | Label löschen |
| `work.template.create` | Befehl | 1 | `apps.work` | intern | Vorlage anlegen |
| `work.template.create_from_document` | Befehl | 1 | `apps.work` | intern | Vorlage aus einem Dokument anlegen |
| `work.template.delete` | Befehl | 1 | `apps.work` | intern | Vorlage löschen |
| `work.template.update` | Befehl | 1 | `apps.work` | intern | Vorlage ändern |
| `work.topic.create` | Befehl | 1 | `apps.work` | intern | Thema anlegen |
| `work.topic.delete` | Befehl | 1 | `apps.work` | intern | Thema löschen |
| `work.topic.update` | Befehl | 1 | `apps.work` | intern | Thema ändern |
| `work.trash.empty` | Befehl | 1 | `apps.work` | intern | Papierkorb leeren |
| `work.website.check` | Befehl | 1 | `apps.work` | intern | Website-Verbindung prüfen |
| `work.website.connect` | Befehl | 1 | `apps.work` | intern | Website verbinden |
| `work.website.disconnect` | Befehl | 1 | `apps.work` | intern | Website trennen |

## Ereignishülle v1

**Ereignishülle.** Hülle jedes Ereignisses im Journal (docs/adr/20260929-ereignistechnik-postgres.md). Die Nutzlast prüft das Schema des Ereignistyps in der angegebenen Version. Die Hülle enthält nur Kennungen: keine Namen, Mailadressen oder Inhalte.

Schema: [`envelope/v1.json`](../mandari/hub/contracts/envelope/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `event_id` | ja | Zeichenkette (uuid, Muster `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`) | Eindeutige Kennung des Ereignisses; Empfänger erkennen damit Doppelzustellungen. |
| `type` | ja | Zeichenkette (Muster `^[a-z][a-z0-9]*(?:_[a-z0-9]+)*(?:\.[a-z][a-z0-9]*(?:_[a-z0-9]+)*){1,2}$`, höchstens 100 Zeichen) | Ereignistyp &lt;bereich&gt;.&lt;objekt&gt;.&lt;ereignis&gt;, z. B. ris.paper.released. |
| `version` | ja | Ganzzahl (1 bis 32767) | Schemaversion der Nutzlast (steht nie im Typnamen). |
| `aggregate_type` | ja | Zeichenkette (Muster `^[A-Z][A-Za-z0-9]*$`, höchstens 64 Zeichen) | Kanonischer Objekttyp, z. B. Paper. |
| `aggregate_id` | ja | Zeichenkette (uuid, Muster `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`) | Kanonische Kennung des Objekts. |
| `tenant_ref` | ja | Zeichenkette (Muster `^(session\|org\|source):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`) | Mandant: session:&lt;uuid&gt;, org:&lt;uuid&gt; oder source:&lt;uuid&gt;. |
| `body_id` | nein | Zeichenkette (uuid, Muster `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`) oder null | Kommune (kanonische Kennung), falls das Ereignis einer Kommune zugeordnet ist. |
| `visibility` | ja | Code: `oeffentlich`, `nichtoeffentlich`, `intern`, `personenbezogen` | Sichtbarkeit; der öffentliche Feed, das Bürgerportal und die Suche filtern auf oeffentlich. |
| `operation` | ja | Code: `upsert`, `delete`, `redact` | Operation im Änderungsfeed. |
| `occurred_at` | ja | Zeichenkette (date-time, Muster `^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?(Z\|[+-][0-9]{2}:[0-9]{2})$`) | Zeitpunkt des fachlichen Geschehens, mit Zeitzone (RFC 3339). |
| `actor_ref` | nein | Zeichenkette (Muster `^(user:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\|system:[a-z][a-z0-9_.-]{0,63})$`) oder null | Auslöser als Kennung: user:&lt;uuid&gt; oder system:&lt;auftrag&gt;, nie ein Name. |
| `correlation_id` | ja | Zeichenkette (uuid, Muster `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`) | Kennung des Gesamtvorgangs (Anfrage, Auftrag), über alle Folgeereignisse gleich. |
| `causation_id` | nein | Zeichenkette (uuid, Muster `^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`) oder null | event_id des auslösenden Ereignisses, falls es eines gibt. |
| `payload` | ja | Objekt | Nutzlast nach dem Schema des Typs: nur Kennungen und Namen geänderter Felder. |

## Ereignisse

### attendance.response_recorded v1

**Zu- oder Absage erfasst.** Eine geladene Person hat zu- oder abgesagt, über den Rückmeldelink, das Portal oder den Sitzungsdienst. Aggregat: Meeting. Der Grund einer Absage steht nie im Ereignis.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`attendance.response_recorded/v1.json`](../mandari/hub/contracts/schemas/attendance.response_recorded/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Sitzung. |
| `person` | ja, Person | Zeichenkette (uuid) | Geladene Person. |
| `response` | ja | Code: `confirmed`, `declined` | confirmed (Zusage) oder declined (Absage). |
| `substitute_requested` | nein | Wahrheitswert | Bei einer Absage: Vertretung erbeten. |
| `source` | nein | Code: `link`, `portal`, `staff` | Weg der Rückmeldung. |
| `attendance` | nein | Zeichenkette (uuid) | Kennung des Anwesenheitseintrags. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "response": "confirmed",
  "source": "link"
}
```

Beispiel 2:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "response": "declined",
  "substitute_requested": true,
  "attendance": "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e"
}
```

### core.membership.changed v1

**Mitgliedschaft geändert.** Eine Mitgliedschaft in einer Organisation wurde angelegt, geändert (Rollen, Rechte), deaktiviert, reaktiviert oder beendet. Aggregat: Membership.

- Art: Ereignis
- Eigentümer: `apps.tenants`
- Sichtbarkeit: personenbezogen
- Schema: [`core.membership.changed/v1.json`](../mandari/hub/contracts/schemas/core.membership.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft. |
| `organization` | ja | Zeichenkette (uuid) | Organisation. |
| `user` | ja, Person | Zeichenkette (uuid) | Konto der Person. |
| `change` | ja | Code: `added`, `roles_changed`, `permissions_changed`, `deactivated`, `reactivated`, `removed` | added, roles_changed, permissions_changed, deactivated, reactivated, removed. |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder der Mitgliedschaft. |

Beispiel 1:

```json
{
  "membership": "abcdef01-2345-4678-9abc-def012345678",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "user": "01234567-89ab-4cde-8f01-23456789abcd",
  "change": "added"
}
```

Beispiel 2:

```json
{
  "membership": "abcdef01-2345-4678-9abc-def012345678",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "user": "01234567-89ab-4cde-8f01-23456789abcd",
  "change": "roles_changed",
  "changed": [
    "roles"
  ]
}
```

### core.user.registered v1

**Konto angelegt oder bestätigt.** Ein Konto wurde angelegt oder seine E-Mail-Adresse bestätigt. Aggregat: User.

- Art: Ereignis
- Eigentümer: `apps.accounts`
- Sichtbarkeit: personenbezogen
- Schema: [`core.user.registered/v1.json`](../mandari/hub/contracts/schemas/core.user.registered/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `user` | ja, Person | Zeichenkette (uuid) | Kennung des Kontos. |
| `step` | ja | Code: `created`, `confirmed` | created (angelegt) oder confirmed (bestätigt). |
| `via` | nein | Code: `invitation`, `self_registration`, `admin` | Weg: invitation (Einladung), self_registration (Selbstregistrierung), admin. |
| `organization` | nein | Zeichenkette (uuid) | Organisation, über die das Konto entstand. |

Beispiel 1:

```json
{
  "user": "01234567-89ab-4cde-8f01-23456789abcd",
  "step": "created",
  "via": "invitation",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

Beispiel 2:

```json
{
  "user": "01234567-89ab-4cde-8f01-23456789abcd",
  "step": "confirmed"
}
```

### portal.decision.implementation_changed v1

**Umsetzungsstand eines Beschlusses geändert.** Status oder öffentliche Statusmeldung eines veröffentlichten Beschlusses haben sich geändert; alle bestätigten Abos werden mit dem Stand beim Versand informiert. Aggregat: AgendaItem (Tagesordnungspunkt in Session). Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.decision.implementation_changed/v1.json`](../mandari/hub/contracts/schemas/portal.decision.implementation_changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts mit dem Beschluss (Session). |
| `status_changed` | ja | Wahrheitswert | true, wenn sich der Status geändert hat; false, wenn nur die öffentliche Statusmeldung. |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "agenda_item": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a",
  "status_changed": true
}
```

Beispiel 2:

```json
{
  "agenda_item": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a",
  "status_changed": false,
  "sent_in_request": true
}
```

### portal.decision_subscription.confirmation_requested v1

**Bestätigung eines Beschluss-Abos angefordert.** Ein Abo zum Umsetzungsstand eines Beschlusses wurde angelegt oder erneut angefragt und wartet auf die Bestätigung aus dem Postfach (Double-Opt-in). Aggregat: DecisionSubscription. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.decision_subscription.confirmation_requested/v1.json`](../mandari/hub/contracts/schemas/portal.decision_subscription.confirmation_requested/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `decision_subscription` | ja | Zeichenkette (uuid) | Kennung des Beschluss-Abos (DecisionSubscription). |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "decision_subscription": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

### portal.paper_subscription.confirmation_requested v1

**Bestätigung eines Vorgangs-Abos angefordert.** Eine E-Mail bei Neuem zu einem Vorgang wurde im Bürgerportal angefragt und wartet auf die Bestätigung aus dem Postfach (Double-Opt-in). Aggregat: VorgangAbo. Nur Kennungen, nie Adressen; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #2025).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.paper_subscription.confirmation_requested/v1.json`](../mandari/hub/contracts/schemas/portal.paper_subscription.confirmation_requested/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper_subscription` | ja | Zeichenkette (uuid) | Kennung des Abos (VorgangAbo). |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "paper_subscription": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

### portal.question.answer_published v1

**Antwort auf Ratsfrage freigeschaltet.** Die Moderation hat die Antwort auf eine Ratsfrage freigeschaltet; die fragende Person wird informiert. Aggregat: PublicQuestion. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.question.answer_published/v1.json`](../mandari/hub/contracts/schemas/portal.question.answer_published/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `question` | ja | Zeichenkette (uuid) | Kennung der Ratsfrage (PublicQuestion). |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "question": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

### portal.question.answered v1

**Ratsfrage beantwortet.** Das Ratsmitglied hat eine Ratsfrage beantwortet; die Antwort wartet auf die Moderation, die einen Hinweis bekommt. Aggregat: PublicQuestion. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.question.answered/v1.json`](../mandari/hub/contracts/schemas/portal.question.answered/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `question` | ja | Zeichenkette (uuid) | Kennung der Ratsfrage (PublicQuestion). |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "question": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

### portal.question.published v1

**Ratsfrage freigeschaltet.** Die Moderation hat eine Ratsfrage freigeschaltet; das Ratsmitglied und die fragende Person werden informiert. Aggregat: PublicQuestion. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.question.published/v1.json`](../mandari/hub/contracts/schemas/portal.question.published/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `question` | ja | Zeichenkette (uuid) | Kennung der Ratsfrage (PublicQuestion). |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "question": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

### portal.question.reminder_requested v1

**Erinnerung an Ratsfrage angefordert.** Die Moderation hat das Ratsmitglied an eine unbeantwortete Ratsfrage erinnern lassen (Admin); den Zeitpunkt vermerkt der Versand. Ging seit dem Anfordern schon eine Erinnerung raus (täglicher Lauf), entfällt diese. Aggregat: PublicQuestion. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.question.reminder_requested/v1.json`](../mandari/hub/contracts/schemas/portal.question.reminder_requested/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `question` | ja | Zeichenkette (uuid) | Kennung der Ratsfrage (PublicQuestion). |
| `reminder_sent_at` | nein | Zeichenkette (date-time) | Zeitpunkt der letzten Erinnerung beim Anfordern (ISO 8601); fehlt, wenn es noch keine gab. |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "question": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

Beispiel 2:

```json
{
  "question": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a",
  "reminder_sent_at": "2026-12-01T09:30:00+00:00"
}
```

### portal.question.submitted v1

**Ratsfrage eingereicht.** Eine Ratsfrage wurde im Bürgerportal eingereicht und wartet auf die Bestätigung aus dem Postfach der fragenden Person; die Mail mit dem Bestätigungslink geht aus dem Abonnement. Aggregat: PublicQuestion. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.question.submitted/v1.json`](../mandari/hub/contracts/schemas/portal.question.submitted/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `question` | ja | Zeichenkette (uuid) | Kennung der Ratsfrage (PublicQuestion). |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "question": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

### portal.question.verified v1

**Ratsfrage bestätigt.** Die fragende Person hat ihre Ratsfrage bestätigt; sie wartet auf die Moderation, die einen Hinweis bekommt. Aggregat: PublicQuestion. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.question.verified/v1.json`](../mandari/hub/contracts/schemas/portal.question.verified/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `question` | ja | Zeichenkette (uuid) | Kennung der Ratsfrage (PublicQuestion). |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "question": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

### portal.subscriber.confirmation_requested v1

**Bestätigung eines Insight-Abos angefordert.** Ein Abo der Benachrichtigungen des Bürgerportals wurde angelegt oder erneut angefragt und wartet auf die Bestätigung aus dem Postfach (Double-Opt-in). Aggregat: InsightSubscriber. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement insight.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.portal`
- Sichtbarkeit: intern
- Schema: [`portal.subscriber.confirmation_requested/v1.json`](../mandari/hub/contracts/schemas/portal.subscriber.confirmation_requested/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `subscriber` | ja | Zeichenkette (uuid) | Kennung des Abos (InsightSubscriber). |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "subscriber": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

### ris.agendaitem.changed v1

**Tagesordnung geändert.** Ein Tagesordnungspunkt wurde angelegt, geändert, abgesetzt, verschoben oder gelöscht. Aggregat: AgendaItem. Die Kennung des Punkts bleibt über Neuveröffentlichungen gleich. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.agendaitem.changed/v1.json`](../mandari/hub/contracts/schemas/ris.agendaitem.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kanonische Kennung des Tagesordnungspunkts. |
| `meeting` | ja | Zeichenkette (uuid) | Sitzung, zu der der Punkt (jetzt) gehört. |
| `change` | ja | Code: `added`, `changed`, `withdrawn`, `moved`, `deleted` | Art der Änderung: added (neu), changed (geändert), withdrawn (abgesetzt), moved (in eine andere Sitzung verschoben), deleted (gelöscht). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. name, number). |
| `previous_meeting` | nein | Zeichenkette (uuid) | Sitzung vor dem Verschieben (bei change moved). |
| `paper` | nein | Zeichenkette (uuid) | Vorlage, die unter dem Punkt beraten wird. |

Beispiel 1:

```json
{
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "change": "added",
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c"
}
```

Beispiel 2:

```json
{
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "meeting": "8d0f7780-8536-51ef-a55c-f18fd2fa1bf8",
  "change": "moved",
  "previous_meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7"
}
```

Beispiel 3:

```json
{
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "change": "changed",
  "changed": [
    "name",
    "number"
  ]
}
```

### ris.body.changed v1

**Kommune geändert.** Eine Kommune (OParl-Body) wurde in ihrer Quelle neu erkannt (added) oder geändert (changed), etwa Name, Webseite oder Wahlperioden. Aggregat: Body. Ob die Kommune im Bürgerportal veröffentlicht ist, meldet ris.source.published; die Rücknahme meldet ris.object.depublished. Aus mandari Session ist das Ereignis nichtoeffentlich, solange deren Schnittstelle nicht freigeschaltet ist. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.body.changed/v1.json`](../mandari/hub/contracts/schemas/ris.body.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `body` | ja | Zeichenkette (uuid) | Kanonische Kennung der Kommune. |
| `change` | ja | Code: `added`, `changed` | Art der Änderung: added (neu erkannt oder nach einer Rücknahme wieder geliefert), changed (geändert). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. name, website, legislativeTerm); bei change changed. |

Beispiel 1:

```json
{
  "body": "7e8f9a0b-1c2d-5e3f-8a4b-5c6d7e8f9a0b",
  "change": "added"
}
```

Beispiel 2:

```json
{
  "body": "7e8f9a0b-1c2d-5e3f-8a4b-5c6d7e8f9a0b",
  "change": "changed",
  "changed": [
    "legislativeTerm",
    "website"
  ]
}
```

### ris.broadcast.agenda_item_started v1

**Tagesordnungspunkt in der Übertragung begonnen.** Laut Einblendung der Kommune (TOP-Nummer mit Titelprüfung, zweimal gleich zugeordnet) bzw. von Hand beginnt in der Übertragung ein Tagesordnungspunkt (hub.live, Issue #915, #47). Aggregat: Broadcast. Fehlt agenda_item, ließ sich die gelesene Angabe keinem Tagesordnungspunkt der Sitzung zuordnen. Aus dem Sitzungscockpit von mandari Session kommt der Aufruf eines öffentlichen Tagesordnungspunkts mit origin sitzungsleitung (Issue #1592): Übertragung ist dann der Ablauf der Sitzung im Cockpit, Abschnitt der einzelne Aufruf.

- Art: Ereignis
- Eigentümer: `hub.live`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.broadcast.agenda_item_started/v1.json`](../mandari/hub/contracts/schemas/ris.broadcast.agenda_item_started/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `broadcast` | ja | Zeichenkette (uuid) | Kennung der Übertragung. |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `section` | ja | Zeichenkette (uuid) | Kennung des Abschnitts der Übertragung. |
| `agenda_item` | nein | Zeichenkette (uuid) | Kanonische Kennung des zugeordneten Tagesordnungspunkts. |
| `number` | ja | Zeichenkette (Muster `^[0-9]{1,3}(?:[.][0-9]{1,3}){0,3}$`) | TOP-Nummer in Normalform, z. B. 5 oder 1.1: die des zugeordneten Tagesordnungspunkts, ohne Zuordnung die gelesene. |
| `origin` | ja | Code: `einblendung`, `hand`, `sitzungsleitung` | Herkunft: einblendung (Texterkennung), hand (Verwaltung) oder sitzungsleitung (Aufruf im Sitzungscockpit). |

Beispiel 1:

```json
{
  "broadcast": "0b6f7a2e-3c1d-4e5f-8a9b-1c2d3e4f5a6b",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "section": "1d2e3f4a-5b6c-4d7e-8f9a-0b1c2d3e4f5a",
  "agenda_item": "9a8b7c6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
  "number": "5.1",
  "origin": "einblendung"
}
```

Beispiel 2:

```json
{
  "broadcast": "0b6f7a2e-3c1d-4e5f-8a9b-1c2d3e4f5a6b",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "section": "1d2e3f4a-5b6c-4d7e-8f9a-0b1c2d3e4f5a",
  "number": "12",
  "origin": "einblendung"
}
```

Beispiel 3:

```json
{
  "broadcast": "4e5f6a7b-8c9d-5e0f-a1b2-c3d4e5f6a7b8",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "section": "2a3b4c5d-6e7f-4a8b-9c0d-1e2f3a4b5c6d",
  "agenda_item": "9a8b7c6d-5e4f-4a3b-2c1d-0e9f8a7b6c5d",
  "number": "7",
  "origin": "sitzungsleitung"
}
```

### ris.broadcast.ended v1

**Live-Übertragung beendet.** Die Übertragung einer Sitzung ist beendet (hub.live, Issue #915). Aggregat: Broadcast. reason nennt, woran das Ende erkannt wurde.

- Art: Ereignis
- Eigentümer: `hub.live`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.broadcast.ended/v1.json`](../mandari/hub/contracts/schemas/ris.broadcast.ended/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `broadcast` | ja | Zeichenkette (uuid) | Kennung der Übertragung. |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `reason` | ja | Code: `anbieter`, `ohne_signal`, `zeitfenster`, `hand` | anbieter (Anbieter meldet das Ende), ohne_signal (länger kein Stream), zeitfenster (Ende des Zeitfensters) oder hand (Verwaltung). |

Beispiel 1:

```json
{
  "broadcast": "0b6f7a2e-3c1d-4e5f-8a9b-1c2d3e4f5a6b",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "reason": "anbieter"
}
```

### ris.broadcast.paused v1

**Pause im Ablauf der Sitzung begonnen.** Im Ablauf der Sitzung beginnt ein Teil, den externe Dienste nicht verarbeiten dürfen: Unterbrechung, nichtöffentlicher Teil oder Einwohnerfragestunde (Sitzungscockpit von mandari Session, Issue #1592). Aggregat: Broadcast. Pausen überlappen nie; eine Pause endet mit ris.broadcast.resumed. Den nichtöffentlichen Tagesordnungspunkt nennt das Ereignis nicht.

- Art: Ereignis
- Eigentümer: `hub.live`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.broadcast.paused/v1.json`](../mandari/hub/contracts/schemas/ris.broadcast.paused/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `broadcast` | ja | Zeichenkette (uuid) | Kennung des Ablaufs (Übertragung bzw. Sitzung im Cockpit). |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `reason` | ja | Code: `unterbrechung`, `nichtoeffentlich`, `einwohnerfragestunde` | Grund der Pause: unterbrechung (Sitzung unterbrochen), nichtoeffentlich (nichtöffentlicher Teil), einwohnerfragestunde (Einwohnerfragestunde). |

Beispiel 1:

```json
{
  "broadcast": "0b6f7a2e-3c1d-4e5f-8a9b-1c2d3e4f5a6b",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "reason": "nichtoeffentlich"
}
```

### ris.broadcast.resumed v1

**Pause im Ablauf der Sitzung beendet.** Die Pause im Ablauf der Sitzung ist beendet: Die Sitzung ist nicht unterbrochen, und ein öffentlicher Tagesordnungspunkt ist aufgerufen (Sitzungscockpit von mandari Session, Issue #1592). Aggregat: Broadcast. Das Ende eines geschützten Tagesordnungspunkts allein beendet die Pause nicht.

- Art: Ereignis
- Eigentümer: `hub.live`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.broadcast.resumed/v1.json`](../mandari/hub/contracts/schemas/ris.broadcast.resumed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `broadcast` | ja | Zeichenkette (uuid) | Kennung des Ablaufs (Übertragung bzw. Sitzung im Cockpit). |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `reason` | ja | Code: `unterbrechung`, `nichtoeffentlich`, `einwohnerfragestunde` | Grund der beendeten Pause: unterbrechung (Sitzung unterbrochen), nichtoeffentlich (nichtöffentlicher Teil), einwohnerfragestunde (Einwohnerfragestunde). |

Beispiel 1:

```json
{
  "broadcast": "0b6f7a2e-3c1d-4e5f-8a9b-1c2d3e4f5a6b",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "reason": "nichtoeffentlich"
}
```

### ris.broadcast.speaker_changed v1

**Wortmeldung in der Übertragung.** Laut Einblendung der Kommune (zweimal gleich gelesen) ist eine andere Person am Wort (hub.live, Issue #915). Aggregat: Broadcast. Ohne Ende und ohne Dauer: Redezeiten werden nicht erfasst. Gelesenen Namen, Fraktion und Funktion liest ein berechtigter Empfänger über hub.live.selectors.

- Art: Ereignis
- Eigentümer: `hub.live`
- Sichtbarkeit: intern
- Schema: [`ris.broadcast.speaker_changed/v1.json`](../mandari/hub/contracts/schemas/ris.broadcast.speaker_changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `broadcast` | ja | Zeichenkette (uuid) | Kennung der Übertragung. |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `speech` | ja | Zeichenkette (uuid) | Kennung der Wortmeldung. |
| `section` | nein | Zeichenkette (uuid) | Kennung des laufenden Abschnitts der Übertragung. |
| `person` | nein | Zeichenkette (uuid) | Kanonische Kennung der zugeordneten Person (fehlt ohne Zuordnung). |
| `assignment` | ja | Code: `eindeutig`, `unsicher`, `keine` | Zuordnung der Person: eindeutig, unsicher oder keine. |

Beispiel 1:

```json
{
  "broadcast": "0b6f7a2e-3c1d-4e5f-8a9b-1c2d3e4f5a6b",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "speech": "2e3f4a5b-6c7d-4e8f-9a0b-1c2d3e4f5a6b",
  "section": "1d2e3f4a-5b6c-4d7e-8f9a-0b1c2d3e4f5a",
  "person": "3f4a5b6c-7d8e-4f9a-0b1c-2d3e4f5a6b7c",
  "assignment": "eindeutig"
}
```

Beispiel 2:

```json
{
  "broadcast": "0b6f7a2e-3c1d-4e5f-8a9b-1c2d3e4f5a6b",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "speech": "2e3f4a5b-6c7d-4e8f-9a0b-1c2d3e4f5a6b",
  "assignment": "keine"
}
```

### ris.broadcast.started v1

**Live-Übertragung begonnen.** Der Streaming-Anbieter meldet, dass die Übertragung einer Sitzung läuft (hub.live, Issue #915). Aggregat: Broadcast (eigener Typ, damit weder Änderungsfeed noch Suchindex reagieren). Die Nutzlast enthält nur Kennungen und Codes; den Stand liest der Empfänger über hub.live.selectors.

- Art: Ereignis
- Eigentümer: `hub.live`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.broadcast.started/v1.json`](../mandari/hub/contracts/schemas/ris.broadcast.started/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `broadcast` | ja | Zeichenkette (uuid) | Kennung der Übertragung. |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `organization` | nein | Zeichenkette (uuid) | Kanonische Kennung des Gremiums. |

Beispiel 1:

```json
{
  "broadcast": "0b6f7a2e-3c1d-4e5f-8a9b-1c2d3e4f5a6b",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "organization": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c"
}
```

### ris.consultation.changed v1

**Beratungsfolge geändert.** Eine Station der Beratungsfolge einer Vorlage wurde angelegt, terminiert, weitergeleitet, geändert oder entfernt. Aggregat: Consultation. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.consultation.changed/v1.json`](../mandari/hub/contracts/schemas/ris.consultation.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `consultation` | ja | Zeichenkette (uuid) | Kanonische Kennung der Beratung. |
| `paper` | ja | Zeichenkette (uuid) | Vorlage, zu der die Beratung gehört. |
| `change` | ja | Code: `added`, `scheduled`, `forwarded`, `changed`, `removed` | Art der Änderung: added (angelegt), scheduled (einer Sitzung zugeordnet), forwarded (an ein weiteres Gremium weitergeleitet), changed (geändert), removed (entfernt). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. role, authoritative). |
| `organization` | nein | Zeichenkette (uuid) | Beratendes Gremium. |
| `meeting` | nein | Zeichenkette (uuid) | Sitzung, in der beraten wird. |
| `agenda_item` | nein | Zeichenkette (uuid) | Tagesordnungspunkt der Beratung. |

Beispiel 1:

```json
{
  "consultation": "c3d4e5f6-a7b8-5c9d-8e0f-1a2b3c4d5e6f",
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c",
  "change": "added",
  "organization": "1b4e28ba-2fa1-51d2-883f-0016d3cca427"
}
```

Beispiel 2:

```json
{
  "consultation": "c3d4e5f6-a7b8-5c9d-8e0f-1a2b3c4d5e6f",
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c",
  "change": "scheduled",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f"
}
```

### ris.file.changed v1

**Anlage geändert.** Eine Datei (Anlage) wurde hinzugefügt, ersetzt, umbenannt oder entfernt, oder Angaben, die mandari zur Datei ergänzt, haben sich geändert (enriched). Aggregat: File. Die Zugehörigkeit nennt, woran die Datei hängt; bei neuer Zugehörigkeit nennen previous_paper, previous_meeting und previous_agenda_item, woran sie nicht mehr hängt. Ein Ereignis enriched nennt nur die Datei. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.file.changed/v1.json`](../mandari/hub/contracts/schemas/ris.file.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file` | ja | Zeichenkette (uuid) | Kanonische Kennung der Datei. |
| `change` | ja | Code: `added`, `replaced`, `renamed`, `removed`, `enriched` | Art der Änderung: added, replaced (neue Fassung), renamed, removed, enriched (von mandari ergänzte Angaben der Ausgabe: erkannter Text, Seitenzahl, Prüfsumme, Sperre des Inhalts; Issue #1229). |
| `paper` | nein | Zeichenkette (uuid) | Vorlage, an der die Datei hängt. |
| `meeting` | nein | Zeichenkette (uuid) | Sitzung, an der die Datei hängt. |
| `agenda_item` | nein | Zeichenkette (uuid) | Tagesordnungspunkt, an dem die Datei hängt. |
| `previous_paper` | nein | Zeichenkette (uuid) | Vorlage, an der die Datei vor der Änderung hing und jetzt nicht mehr (neue Zugehörigkeit); optional. Der Änderungsfeed nennt damit auch sie. |
| `previous_meeting` | nein | Zeichenkette (uuid) | Sitzung, an der die Datei vor der Änderung hing und jetzt nicht mehr; optional. |
| `previous_agenda_item` | nein | Zeichenkette (uuid) | Tagesordnungspunkt, an dem die Datei vor der Änderung hing und jetzt nicht mehr; optional. |

Beispiel 1:

```json
{
  "file": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b",
  "change": "added",
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c"
}
```

Beispiel 2:

```json
{
  "file": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b",
  "change": "removed",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7"
}
```

Beispiel 3:

```json
{
  "file": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b",
  "change": "added",
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "previous_agenda_item": "3e4f5a6b-7c8d-5e9f-8a0b-1c2d3e4f5a6b"
}
```

Beispiel 4:

```json
{
  "file": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b",
  "change": "enriched"
}
```

### ris.file.text_extracted v1

**Text einer Anlage erkannt.** Der Text einer Datei wurde extrahiert (Anreicherung). Es schreiben der OCR-Worker des Ingestors und der Auftrag file.extract_text der Anwendung, je nach TEXT_EXTRACTION_RUNNER, mit denselben Regeln. Aggregat: File. Den Text liest der Empfänger aus dem RIS-Bestand.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: intern
- Schema: [`ris.file.text_extracted/v1.json`](../mandari/hub/contracts/schemas/ris.file.text_extracted/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file` | ja | Zeichenkette (uuid) | Kanonische Kennung der Datei. |
| `method` | ja | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Verfahren der Erkennung als Code, z. B. pypdf, tesseract, mistral. |
| `characters` | nein | Ganzzahl (0 bis …) | Länge des erkannten Texts in Zeichen. |
| `sha256` | nein | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 des abgelegten Inhalts, aus dem der Text erkannt wurde (Issue #919, optional; nur der Auftrag file.extract_text meldet ihn). Kein Inhalt und keine Adresse der Quelle. |

Beispiel 1:

```json
{
  "file": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b",
  "method": "pypdf",
  "characters": 18342
}
```

Beispiel 2:

```json
{
  "file": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b",
  "method": "tesseract",
  "characters": 2048,
  "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
}
```

Beispiel 3:

```json
{
  "file": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b",
  "method": "tesseract"
}
```

### ris.legislativeterm.changed v1

**Wahlperiode geändert.** Eine Wahlperiode einer Kommune wurde neu erkannt (added) oder geändert (changed), etwa Name oder Zeitraum. Aggregat: LegislativeTerm. Die Rücknahme meldet ris.object.depublished. Aus mandari Session ist das Ereignis nichtoeffentlich, solange deren Schnittstelle nicht freigeschaltet ist. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.legislativeterm.changed/v1.json`](../mandari/hub/contracts/schemas/ris.legislativeterm.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `legislative_term` | ja | Zeichenkette (uuid) | Kanonische Kennung der Wahlperiode. |
| `change` | ja | Code: `added`, `changed` | Art der Änderung: added (neu erkannt oder nach einer Rücknahme wieder geliefert), changed (geändert). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. name, startDate, endDate); bei change changed. |

Beispiel 1:

```json
{
  "legislative_term": "2c3d4e5f-6a7b-5c8d-9e0f-1a2b3c4d5e6f",
  "change": "added"
}
```

Beispiel 2:

```json
{
  "legislative_term": "2c3d4e5f-6a7b-5c8d-9e0f-1a2b3c4d5e6f",
  "change": "changed",
  "changed": [
    "endDate"
  ]
}
```

### ris.location.changed v1

**Ort geändert.** Ein Ort wurde neu erkannt (added) oder geändert (changed), etwa Beschreibung, Anschrift oder Geodaten. Aggregat: Location. Die Rücknahme meldet ris.object.depublished. Ob ein Ort einer Vorlage oder Sitzung zugeordnet ist, meldet deren Ereignis (Feld location). Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.location.changed/v1.json`](../mandari/hub/contracts/schemas/ris.location.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `location` | ja | Zeichenkette (uuid) | Kanonische Kennung des Orts. |
| `change` | ja | Code: `added`, `changed` | Art der Änderung: added (neu erkannt oder nach einer Rücknahme wieder geliefert), changed (geändert). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. description, streetAddress, geojson); bei change changed. |

Beispiel 1:

```json
{
  "location": "4b5c6d7e-8f9a-5b0c-9d1e-2f3a4b5c6d7e",
  "change": "added"
}
```

Beispiel 2:

```json
{
  "location": "4b5c6d7e-8f9a-5b0c-9d1e-2f3a4b5c6d7e",
  "change": "changed",
  "changed": [
    "geojson",
    "streetAddress"
  ]
}
```

### ris.meeting.changed v1

**Sitzung geändert.** Eine Sitzung wurde geändert, verlegt oder abgesagt. Aggregat: Meeting. changed nennt die geänderten Felder; cancelled zeigt eine Absage direkt an. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.meeting.changed/v1.json`](../mandari/hub/contracts/schemas/ris.meeting.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `changed` | ja | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. start, location). |
| `cancelled` | nein | Wahrheitswert | Die Sitzung ist nach der Änderung abgesagt. |
| `organizations` | nein | Liste aus Zeichenkette (uuid) (0 bis 50 Einträge) | Gremien, die die Sitzung abhalten (kanonische Kennungen). |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "changed": [
    "start",
    "location"
  ]
}
```

Beispiel 2:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "changed": [
    "cancelled"
  ],
  "cancelled": true,
  "organizations": [
    "1b4e28ba-2fa1-51d2-883f-0016d3cca427"
  ]
}
```

### ris.meeting.invited v1

**Ladung versendet.** Zu einer Sitzung wurde eine Ladung versandt: Erstladung, Nachtrag oder Vertretungsanfrage. Aggregat: Meeting. Empfänger und Anschreiben liest nur, wer dazu berechtigt ist, beim Eigentümer. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`ris.meeting.invited/v1.json`](../mandari/hub/contracts/schemas/ris.meeting.invited/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `dispatch` | ja | Zeichenkette (uuid) | Kennung des Versandvorgangs. |
| `dispatch_type` | ja | Code: `invitation`, `supplementary`, `substitution` | Art des Versands: invitation (Ladung), supplementary (Nachtrag), substitution (Vertretungsanfrage). |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "dispatch": "d4c3b2a1-9f8e-4d7c-a6b5-4e3d2c1b0a9f",
  "dispatch_type": "invitation"
}
```

Beispiel 2:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "dispatch": "d4c3b2a1-9f8e-4d7c-a6b5-4e3d2c1b0a9f",
  "dispatch_type": "supplementary"
}
```

### ris.meeting.scheduled v1

**Sitzung angesetzt.** Eine Sitzung wurde angesetzt: in Session terminiert oder beim Abgleich eines fremden RIS neu erkannt. Aggregat: Meeting. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.meeting.scheduled/v1.json`](../mandari/hub/contracts/schemas/ris.meeting.scheduled/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `organizations` | nein | Liste aus Zeichenkette (uuid) (0 bis 50 Einträge) | Gremien, die die Sitzung abhalten (kanonische Kennungen). |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "organizations": [
    "1b4e28ba-2fa1-51d2-883f-0016d3cca427"
  ]
}
```

Beispiel 2:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7"
}
```

### ris.membership.changed v1

**Mitgliedschaft geändert.** Eine Mitgliedschaft einer Person in einem Gremium wurde neu erkannt (added) oder geändert (changed), etwa Rolle, Stimmrecht oder Zeitraum. Aggregat: Membership. Die Rücknahme meldet ris.object.depublished. Aus mandari Session ist das Ereignis nichtoeffentlich, solange deren Schnittstelle nicht freigeschaltet ist. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.membership.changed/v1.json`](../mandari/hub/contracts/schemas/ris.membership.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kanonische Kennung der Mitgliedschaft. |
| `change` | ja | Code: `added`, `changed` | Art der Änderung: added (neu erkannt oder nach einer Rücknahme wieder geliefert), changed (geändert). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. role, votingRight, endDate); bei change changed. |
| `person` | nein | Zeichenkette (uuid) | Person, die Mitglied ist. |
| `organization` | nein | Zeichenkette (uuid) | Gremium, in dem die Person Mitglied ist. |

Beispiel 1:

```json
{
  "membership": "6a1c9e2f-3b4d-5e6f-8a7b-9c0d1e2f3a4b",
  "change": "added",
  "person": "1d2e3f4a-5b6c-5d7e-8f9a-0b1c2d3e4f5a",
  "organization": "3f2b8c1d-6e4a-5b7c-9d8e-1a2b3c4d5e6f"
}
```

Beispiel 2:

```json
{
  "membership": "6a1c9e2f-3b4d-5e6f-8a7b-9c0d1e2f3a4b",
  "change": "changed",
  "changed": [
    "endDate",
    "role"
  ],
  "person": "1d2e3f4a-5b6c-5d7e-8f9a-0b1c2d3e4f5a",
  "organization": "3f2b8c1d-6e4a-5b7c-9d8e-1a2b3c4d5e6f"
}
```

### ris.object.depublished v1

**Objekt zurückgenommen.** Ein Objekt des RIS-Bestands ist nicht mehr öffentlich: in der Quelle gelöscht, zurückgenommen, nichtöffentlich geworden oder aus Datenschutzgründen entfernt. Aggregat: das betroffene Objekt. Die Hülle trägt operation delete, beim Grund datenschutz redact (docs/adr/20260929-aenderungsfeed-format.md). War das Objekt in ein anderes eingebettet, kann die Nutzlast dieses nennen (meeting, paper, agenda_item, person).

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.object.depublished/v1.json`](../mandari/hub/contracts/schemas/ris.object.depublished/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `object_type` | ja | Code: `Body`, `Organization`, `Person`, `Membership`, `LegislativeTerm`, `Meeting`, `AgendaItem`, `Paper`, `Consultation`, `File`, `Location`, `Voting` | Kanonischer Typ des Objekts. |
| `object` | ja | Zeichenkette (uuid) | Kanonische Kennung des Objekts. |
| `reason` | ja | Code: `quelle_geloescht`, `zurueckgenommen`, `nichtoeffentlich`, `datenschutz` | Grund: quelle_geloescht, zurueckgenommen, nichtoeffentlich, datenschutz. |
| `meeting` | nein | Zeichenkette (uuid) | Sitzung, in die das Objekt eingebettet war (Tagesordnungspunkt, Datei), wenn sie öffentlich war; optional. Der Änderungsfeed nennt damit auch sie, wenn das Objekt nicht mehr besteht. |
| `paper` | nein | Zeichenkette (uuid) | Vorlage, in die das Objekt eingebettet war (Beratung, Datei), wenn sie öffentlich war; optional. |
| `agenda_item` | nein | Zeichenkette (uuid) | Tagesordnungspunkt, in den das Objekt eingebettet war (Datei, Abstimmung), wenn er öffentlich war; optional. |
| `person` | nein | Zeichenkette (uuid) | Person, in die das Objekt eingebettet war (Mitgliedschaft); optional. |

Beispiel 1:

```json
{
  "object_type": "Paper",
  "object": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c",
  "reason": "nichtoeffentlich"
}
```

Beispiel 2:

```json
{
  "object_type": "File",
  "object": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b",
  "reason": "datenschutz"
}
```

Beispiel 3:

```json
{
  "object_type": "AgendaItem",
  "object": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "reason": "quelle_geloescht",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7"
}
```

### ris.organization.changed v1

**Gremium geändert.** Ein Gremium wurde neu erkannt (added) oder geändert (changed), etwa Name, Art oder Zeitraum. Aggregat: Organization. Die Rücknahme meldet ris.object.depublished. Aus mandari Session ist das Ereignis nichtoeffentlich, solange deren Schnittstelle nicht freigeschaltet ist. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.organization.changed/v1.json`](../mandari/hub/contracts/schemas/ris.organization.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `organization` | ja | Zeichenkette (uuid) | Kanonische Kennung des Gremiums. |
| `change` | ja | Code: `added`, `changed` | Art der Änderung: added (neu erkannt oder nach einer Rücknahme wieder geliefert), changed (geändert). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. name, organizationType); bei change changed. |

Beispiel 1:

```json
{
  "organization": "3f2b8c1d-6e4a-5b7c-9d8e-1a2b3c4d5e6f",
  "change": "added"
}
```

Beispiel 2:

```json
{
  "organization": "3f2b8c1d-6e4a-5b7c-9d8e-1a2b3c4d5e6f",
  "change": "changed",
  "changed": [
    "name",
    "shortName"
  ]
}
```

### ris.paper.changed v1

**Vorlage geändert.** Eine Vorlage wurde geändert: Inhalt, Fassung oder Kennzeichen. Aggregat: Paper. changed nennt die geänderten Felder. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.paper.changed/v1.json`](../mandari/hub/contracts/schemas/ris.paper.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kanonische Kennung der Vorlage. |
| `changed` | ja | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. name, paperType). |

Beispiel 1:

```json
{
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c",
  "changed": [
    "name",
    "paperType"
  ]
}
```

### ris.paper.created v1

**Vorlage angelegt.** Eine Vorlage wurde angelegt, auch aus einem eingereichten Antrag. Aggregat: Paper. Noch nicht veröffentlicht; die Veröffentlichung meldet ris.paper.released. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`ris.paper.created/v1.json`](../mandari/hub/contracts/schemas/ris.paper.created/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kanonische Kennung der Vorlage. |
| `submission` | nein | Zeichenkette (uuid) | Eingereichter Antrag, aus dem die Vorlage entstanden ist. |

Beispiel 1:

```json
{
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c"
}
```

Beispiel 2:

```json
{
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c",
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f"
}
```

### ris.paper.located v1

**Verortung einer Vorlage geändert.** Die Orte, die mandari einer Vorlage zuordnet (Straßenverzeichnis, Umringe, KI-Prüfung, Korrektur im Admin), haben sich geändert (Anreicherung, Issue #940). Aggregat: Paper. Gemeldet nur für Kommunen mit Stadtteilflächen: Der Suchindex leitet daraus in der Abbildung 3 die Stadtteile einer Vorlage ab (Feld orte). Die Orte gibt die Schnittstelle nicht aus; die Nutzlast nennt nur die Vorlage, die Orte liest der Empfänger aus dem RIS-Bestand.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: intern
- Schema: [`ris.paper.located/v1.json`](../mandari/hub/contracts/schemas/ris.paper.located/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kanonische Kennung der Vorlage. |

Beispiel 1:

```json
{
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c"
}
```

### ris.paper.released v1

**Vorlage freigegeben.** Eine Vorlage wurde freigegeben bzw. veröffentlicht, in Session oder in einem fremden RIS. Aggregat: Paper. Das Ereignis kann öffentlich sein und nennt deshalb nicht die Einreichung, aus der die Vorlage entstanden ist; diesen Bezug meldet ris.paper.created. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.paper.released/v1.json`](../mandari/hub/contracts/schemas/ris.paper.released/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kanonische Kennung der Vorlage. |

Beispiel 1:

```json
{
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c"
}
```

### ris.person.changed v1

**Person geändert.** Eine Person wurde neu erkannt (added) oder geändert (changed), etwa Name, Titel oder Mitgliedschaften. Aggregat: Person. Die Rücknahme meldet ris.object.depublished. Aus mandari Session ist das Ereignis nichtoeffentlich, solange deren Schnittstelle nicht freigeschaltet ist. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.person.changed/v1.json`](../mandari/hub/contracts/schemas/ris.person.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kanonische Kennung der Person. |
| `change` | ja | Code: `added`, `changed` | Art der Änderung: added (neu erkannt oder nach einer Rücknahme wieder geliefert), changed (geändert). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Felder im kanonischen Modell (Namen wie in OParl, z. B. familyName, membership); bei change changed. |

Beispiel 1:

```json
{
  "person": "6d1e2f3a-4b5c-5d6e-8f7a-9b0c1d2e3f4a",
  "change": "added"
}
```

Beispiel 2:

```json
{
  "person": "6d1e2f3a-4b5c-5d6e-8f7a-9b0c1d2e3f4a",
  "change": "changed",
  "changed": [
    "familyName",
    "membership"
  ]
}
```

### ris.person.faction_assigned v1

**Fraktion einer Person zugeordnet.** Einer Person wurde in ihrer Körperschaft eine Fraktion zugeordnet, die das RIS nicht über OParl liefert, oder eine solche Zuordnung hat sich geändert (Zeitraum, Gremium, Ablehnung). Quelle ist die Einblendung einer Live-Übertragung, die Pflege von Hand oder OParl. Gemeldet wird nur, was bestätigt ist oder war; Vorschläge bleiben intern. Aggregat: Person. Die Nutzlast enthält nur Kennungen, Codes und Daten; Bezeichnung und Partei liest der Empfänger aus dem RIS-Bestand.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.person.faction_assigned/v1.json`](../mandari/hub/contracts/schemas/ris.person.faction_assigned/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `assignment` | ja | Zeichenkette (uuid) | Kennung der Fraktionszuordnung. |
| `person` | ja | Zeichenkette (uuid) | Kanonische Kennung der Person. |
| `source` | ja | Code: `einblendung`, `hand`, `oparl` | Quelle der Zuordnung: einblendung (Einblendung einer Live-Übertragung), hand (von Hand gepflegt), oparl (aus dem RIS). |
| `status` | ja | Code: `bestaetigt`, `abgelehnt` | Stand der Zuordnung: bestaetigt (gilt im angegebenen Zeitraum) oder abgelehnt (gilt nicht mehr, war falsch zugeordnet). |
| `organization` | nein | Zeichenkette (uuid) | Kanonische Kennung der Fraktion als Gremium im RIS, falls es sie dort gibt. |
| `valid_from` | nein | Zeichenkette (date) | Beginn der Zuordnung. |
| `valid_until` | nein | Zeichenkette (date) | Ende der Zuordnung; fehlt, solange sie läuft. |

Beispiel 1:

```json
{
  "assignment": "0b6f3c2a-1d4e-4f5a-9b8c-7d6e5f4a3b2c",
  "person": "6d1e2f3a-4b5c-5d6e-8f7a-9b0c1d2e3f4a",
  "source": "einblendung",
  "status": "bestaetigt",
  "valid_from": "2026-10-07"
}
```

Beispiel 2:

```json
{
  "assignment": "0b6f3c2a-1d4e-4f5a-9b8c-7d6e5f4a3b2c",
  "person": "6d1e2f3a-4b5c-5d6e-8f7a-9b0c1d2e3f4a",
  "source": "hand",
  "status": "bestaetigt",
  "organization": "3f2b8c1d-6e4a-5b7c-9d8e-1a2b3c4d5e6f",
  "valid_from": "2025-11-01",
  "valid_until": "2026-09-30"
}
```

### ris.protocol.approved v1

**Niederschrift genehmigt.** Die Niederschrift einer Sitzung wurde genehmigt (Erweiterung des kanonischen Modells). Aggregat: Meeting. Veröffentlicht wird sie mit ris.protocol.published. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`ris.protocol.approved/v1.json`](../mandari/hub/contracts/schemas/ris.protocol.approved/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `protocol` | ja | Zeichenkette (uuid) | Kennung der Niederschrift. |
| `meeting` | ja | Zeichenkette (uuid) | Sitzung, deren Niederschrift genehmigt wurde. |
| `mode` | nein | Code: `follow_up`, `direct` | Genehmigungsweg: follow_up (in der Folgesitzung), direct (ohne Genehmigungsschritt). |
| `approved_in` | nein | Zeichenkette (uuid) | Sitzung, in der genehmigt wurde (bei mode follow_up). |

Beispiel 1:

```json
{
  "protocol": "2c3d4e5f-6a7b-5c8d-9e0f-a1b2c3d4e5f6",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "mode": "follow_up",
  "approved_in": "8d0f7780-8536-51ef-a55c-f18fd2fa1bf8"
}
```

### ris.protocol.draft_accepted v1

**Vorschlag für die Niederschrift übernommen.** Die Protokollführung hat einen Vorschlag des Protokolldienstes in den Tagesordnungspunkt übernommen (Befehl session.minutes_draft.accept, Issue #1592). Was davon übernommen wurde, liest ein Berechtigter in der Niederschrift. Aggregat: Protocol (die Niederschrift der Sitzung, Kennung aus der Adresse der Sitzung mit dem Zusatz protocol). intern bei öffentlichen Tagesordnungspunkten öffentlicher Sitzungen, sonst nichtoeffentlich. Die Nutzlast enthält nur Kennungen; Texte des Vorschlags stehen nie darin.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: intern, nichtoeffentlich
- Schema: [`ris.protocol.draft_accepted/v1.json`](../mandari/hub/contracts/schemas/ris.protocol.draft_accepted/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `proposal` | ja | Zeichenkette (uuid) | Kennung des Vorschlags in Session (Feld proposal der Befehle session.minutes_draft.accept und session.minutes_draft.reject). |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `agenda_item` | ja | Zeichenkette (uuid) | Kanonische Kennung des Tagesordnungspunkts. |
| `source_document` | ja | Zeichenkette (uuid) | Kennung des Dokuments beim Protokolldienst. |
| `revision` | ja | Ganzzahl (1 bis 100000) | Fassung des Dokuments beim Protokolldienst. |

Beispiel 1:

```json
{
  "proposal": "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "source_document": "0b8f4c1e-2d3a-4e5f-9a6b-7c8d9e0f1a2b",
  "revision": 2
}
```

### ris.protocol.draft_proposed v1

**Entwurf der Niederschrift vorgeschlagen.** Ein angebundener Protokolldienst hat für einen Tagesordnungspunkt einen Entwurf der Niederschrift als Vorschlag übergeben (Befehl session.minutes_draft.propose, Issue #1592). Eine neuere Fassung ersetzt offene Vorschläge desselben Tagesordnungspunkts; einen eigenen Hinweis dafür gibt es nicht. Aggregat: Protocol (die Niederschrift der Sitzung, Kennung aus der Adresse der Sitzung mit dem Zusatz protocol). intern bei öffentlichen Tagesordnungspunkten öffentlicher Sitzungen, sonst nichtoeffentlich. Die Nutzlast enthält nur Kennungen; Texte des Vorschlags stehen nie darin.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: intern, nichtoeffentlich
- Schema: [`ris.protocol.draft_proposed/v1.json`](../mandari/hub/contracts/schemas/ris.protocol.draft_proposed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `proposal` | ja | Zeichenkette (uuid) | Kennung des Vorschlags in Session (Feld proposal der Befehle session.minutes_draft.accept und session.minutes_draft.reject). |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `agenda_item` | ja | Zeichenkette (uuid) | Kanonische Kennung des Tagesordnungspunkts. |
| `source_document` | ja | Zeichenkette (uuid) | Kennung des Dokuments beim Protokolldienst. |
| `revision` | ja | Ganzzahl (1 bis 100000) | Fassung des Dokuments beim Protokolldienst. |

Beispiel 1:

```json
{
  "proposal": "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "source_document": "0b8f4c1e-2d3a-4e5f-9a6b-7c8d9e0f1a2b",
  "revision": 2
}
```

### ris.protocol.draft_rejected v1

**Vorschlag für die Niederschrift verworfen.** Die Protokollführung hat einen Vorschlag des Protokolldienstes verworfen; die Niederschrift bleibt unverändert (Befehl session.minutes_draft.reject, Issue #1592). Aggregat: Protocol (die Niederschrift der Sitzung, Kennung aus der Adresse der Sitzung mit dem Zusatz protocol). intern bei öffentlichen Tagesordnungspunkten öffentlicher Sitzungen, sonst nichtoeffentlich. Die Nutzlast enthält nur Kennungen; Texte des Vorschlags stehen nie darin.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: intern, nichtoeffentlich
- Schema: [`ris.protocol.draft_rejected/v1.json`](../mandari/hub/contracts/schemas/ris.protocol.draft_rejected/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `proposal` | ja | Zeichenkette (uuid) | Kennung des Vorschlags in Session (Feld proposal der Befehle session.minutes_draft.accept und session.minutes_draft.reject). |
| `meeting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Sitzung. |
| `agenda_item` | ja | Zeichenkette (uuid) | Kanonische Kennung des Tagesordnungspunkts. |
| `source_document` | ja | Zeichenkette (uuid) | Kennung des Dokuments beim Protokolldienst. |
| `revision` | ja | Ganzzahl (1 bis 100000) | Fassung des Dokuments beim Protokolldienst. |

Beispiel 1:

```json
{
  "proposal": "3f2b1c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "source_document": "0b8f4c1e-2d3a-4e5f-9a6b-7c8d9e0f1a2b",
  "revision": 2
}
```

### ris.protocol.published v1

**Niederschrift veröffentlicht.** Die Niederschrift einer Sitzung wurde veröffentlicht, erneuert oder berichtigt. Aggregat: Meeting. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.protocol.published/v1.json`](../mandari/hub/contracts/schemas/ris.protocol.published/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `protocol` | ja | Zeichenkette (uuid) | Kennung der Niederschrift. |
| `meeting` | ja | Zeichenkette (uuid) | Sitzung der Niederschrift. |
| `change` | ja | Code: `published`, `renewed`, `corrected` | published (erstmals), renewed (neu erzeugt), corrected (berichtigt). |
| `file` | nein | Zeichenkette (uuid) | Veröffentlichte Datei der Niederschrift. |

Beispiel 1:

```json
{
  "protocol": "2c3d4e5f-6a7b-5c8d-9e0f-a1b2c3d4e5f6",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "change": "published",
  "file": "f1e2d3c4-b5a6-5978-8a9b-0c1d2e3f4a5b"
}
```

### ris.resolution.adopted v1

**Beschluss gefasst.** Zu einem Tagesordnungspunkt wurde ein Beschluss gefasst oder die Beschlussnummer vergeben (Erweiterung des kanonischen Modells). Aggregat: AgendaItem. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.resolution.adopted/v1.json`](../mandari/hub/contracts/schemas/ris.resolution.adopted/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Tagesordnungspunkt mit dem Beschluss. |
| `result` | ja | Code: `approved`, `rejected`, `deferred`, `withdrawn`, `noted` | Ergebnis: approved (angenommen), rejected (abgelehnt), deferred (vertagt), withdrawn (zurückgezogen), noted (zur Kenntnis genommen). |
| `changed` | nein | Liste aus Zeichenkette (Muster `^[a-z][A-Za-z0-9_]{0,63}$`) (1 bis 64 Einträge) | Geänderte Beschlussfelder, z. B. resolutionNumber. |
| `meeting` | nein | Zeichenkette (uuid) | Sitzung des Beschlusses. |
| `paper` | nein | Zeichenkette (uuid) | Vorlage, über die beschlossen wurde. |
| `consultation` | nein | Zeichenkette (uuid) | Beratung, in der beschlossen wurde. |

Beispiel 1:

```json
{
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "result": "approved",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c",
  "consultation": "c3d4e5f6-a7b8-5c9d-8e0f-1a2b3c4d5e6f"
}
```

Beispiel 2:

```json
{
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "result": "approved",
  "changed": [
    "resolutionNumber"
  ]
}
```

### ris.resolution.implementation_changed v1

**Umsetzungsstand geändert.** Der Umsetzungsstand eines Beschlusses (Beschlusskontrolle) hat sich geändert. Aggregat: AgendaItem. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.resolution.implementation_changed/v1.json`](../mandari/hub/contracts/schemas/ris.resolution.implementation_changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Tagesordnungspunkt mit dem Beschluss. |
| `status` | ja | Code: `open`, `in_progress`, `done`, `deferred` | Umsetzungsstand: open, in_progress, done, deferred (zurückgestellt). |
| `previous_status` | nein | Code: `open`, `in_progress`, `done`, `deferred` | Umsetzungsstand vor der Änderung. |
| `paper` | nein | Zeichenkette (uuid) | Vorlage des Beschlusses. |

Beispiel 1:

```json
{
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "status": "done",
  "previous_status": "in_progress",
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c"
}
```

### ris.source.published v1

**Kommune im Bürgerportal veröffentlicht.** Eine Kommune wurde im Bürgerportal veröffentlicht oder ihre Veröffentlichung beendet. Aggregat: Body. end_mode sagt bei beendeter Veröffentlichung, was mit dem Bestand geschieht.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: oeffentlich
- Schema: [`ris.source.published/v1.json`](../mandari/hub/contracts/schemas/ris.source.published/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `body` | ja | Zeichenkette (uuid) | Kanonische Kennung der Kommune. |
| `published` | ja | Wahrheitswert | true: veröffentlicht, false: Veröffentlichung beendet. |
| `end_mode` | nein | Code: `paused`, `archived`, `withdrawn` | Bei beendeter Veröffentlichung: paused (vorübergehend), archived (als Archiv), withdrawn (dauerhaft zurückgenommen). |

Beispiel 1:

```json
{
  "body": "4d5e6f70-8192-5a3b-8c4d-5e6f708192a3",
  "published": true
}
```

Beispiel 2:

```json
{
  "body": "4d5e6f70-8192-5a3b-8c4d-5e6f708192a3",
  "published": false,
  "end_mode": "archived"
}
```

### ris.voting.recorded v1

**Abstimmung erfasst.** Zu einem Tagesordnungspunkt wurde eine Abstimmung erfasst (Erweiterung des kanonischen Modells). Aggregat: Voting. Stimmen einzelner Personen stehen nie im Ereignis. Die Nutzlast enthält nur Kennungen, Codes und Feldnamen; Inhalte liest der Empfänger über die Lese-Fassade des RIS-Bestands.

- Art: Ereignis
- Eigentümer: `hub.ris`
- Sichtbarkeit: nichtoeffentlich, oeffentlich
- Schema: [`ris.voting.recorded/v1.json`](../mandari/hub/contracts/schemas/ris.voting.recorded/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `voting` | ja | Zeichenkette (uuid) | Kanonische Kennung der Abstimmung. |
| `agenda_item` | ja | Zeichenkette (uuid) | Tagesordnungspunkt, zu dem abgestimmt wurde. |
| `meeting` | nein | Zeichenkette (uuid) | Sitzung der Abstimmung. |
| `paper` | nein | Zeichenkette (uuid) | Vorlage, über die abgestimmt wurde. |
| `method` | nein | Code: `summary`, `open`, `roll_call`, `secret` | Abstimmungsart: summary (nur Summen), open (offen, einzeln erfasst), roll_call (namentlich), secret (geheim). |
| `result` | nein | Code: `approved`, `rejected`, `deferred`, `withdrawn`, `noted` | Ergebnis der Abstimmung. |

Beispiel 1:

```json
{
  "voting": "0a1b2c3d-4e5f-5a6b-9c7d-8e9f0a1b2c3d",
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "method": "summary",
  "result": "approved"
}
```

Beispiel 2:

```json
{
  "voting": "0a1b2c3d-4e5f-5a6b-9c7d-8e9f0a1b2c3d",
  "agenda_item": "9a6f2c3e-5b1d-5c7a-8e2f-3d4c5b6a7e8f"
}
```

### session.allowance.approved v1

**Entschädigungsposten genehmigt.** Ein Entschädigungsposten (Sitzungsgeld, Fahrtkosten, Verdienstausfall, Auslage …) oder eine Monatspauschale wurde genehmigt. Aggregat: Allowance. Beträge und Bankdaten stehen nie im Ereignis.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance.approved/v1.json`](../mandari/hub/contracts/schemas/session.allowance.approved/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `allowance` | ja | Zeichenkette (uuid) | Kennung der Abrechnungsposition. |
| `person` | ja, Person | Zeichenkette (uuid) | Empfangende Person. |
| `kind` | ja | Code: `meeting`, `monthly`, `faction_meeting`, `expense` | Anlass: meeting (Gremiensitzung), faction_meeting (Fraktionssitzung), expense (Posten ohne Sitzung, etwa eine Auslage) oder monthly (Monatspauschale). |
| `meeting` | nein | Zeichenkette (uuid) | Sitzung (bei kind meeting). |
| `faction_meeting` | nein | Zeichenkette (uuid) | Fraktionssitzung (bei kind faction_meeting). |
| `position_kind` | nein | Code: `sitzungsgeld`, `wegepauschale`, `fahrtkosten_km`, `fahrtkosten_beleg`, `verdienstausfall_regel`, `verdienstausfall_nachweis`, `verdienstausfall_selbststaendig`, `arbeitgeber_erstattung`, `haushaltsfuehrung`, `betreuung`, `auslage` | Art des Postens (nicht bei Monatspauschalen). |

Beispiel 1:

```json
{
  "allowance": "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d",
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "kind": "meeting",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "position_kind": "sitzungsgeld"
}
```

Beispiel 2:

```json
{
  "allowance": "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d",
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "kind": "monthly"
}
```

Beispiel 3:

```json
{
  "allowance": "b1c2d3e4-f5a6-4b7c-8d9e-0f1a2b3c4d5e",
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "kind": "faction_meeting",
  "faction_meeting": "3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f",
  "position_kind": "sitzungsgeld"
}
```

### session.grant.changed v1

**Rollenzuweisung geändert.** Eine Rollenzuweisung in Session wurde vergeben, ist abgelaufen oder wurde aufgehoben (ADR „Rechte mit Geltungsbereich“, Issue #775). Ein Ereignis je Zuweisung, nicht je Recht; auch für die Zuweisungen, die die Rollen eines Zugangs spiegeln. Ob ein Recht wirkt, hängt zusätzlich vom Zugang ab (deaktiviert, gelöscht): Diese Änderungen meldet das Ereignis nicht. Nur Kennungen und Codes. Aggregat: RoleAssignment.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.grant.changed/v1.json`](../mandari/hub/contracts/schemas/session.grant.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `assignment` | ja | Zeichenkette (uuid) | Kennung der Zuweisung. |
| `user` | ja, Person | Zeichenkette (uuid) | Konto der Person (User). |
| `session_user` | ja, Person | Zeichenkette (uuid) | Zugang der Person im Session-Mandanten (SessionUser). |
| `role` | ja | Zeichenkette (uuid) | Kennung der Rolle. |
| `scope_type` | ja | Code: `mandant`, `koerperschaft`, `gremium`, `amt` | Art des Geltungsbereichs: mandant (ganzer Mandant), koerperschaft, gremium oder amt. |
| `scope_id` | nein | Zeichenkette (uuid) | Kennung des Geltungsbereichs; fehlt beim ganzen Mandanten. |
| `source` | ja | Code: `manuell`, `mandat`, `stelle`, `vertretung`, `migration` | Quelle der Zuweisung: manuell, mandat, stelle, vertretung, migration. |
| `change` | ja | Code: `granted`, `expired`, `revoked` | granted (vergeben; ab wann sie wirkt, sagt valid_from), expired (abgelaufen), revoked (aufgehoben). |
| `valid_from` | nein | Zeichenkette (date) | Beginn der Gültigkeit (einschließlich); fehlt bei sofortiger Wirkung. |
| `valid_until` | nein | Zeichenkette (date) | Ende der Gültigkeit (einschließlich); fehlt bei unbefristeten Zuweisungen. |

Beispiel 1:

```json
{
  "assignment": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a",
  "user": "01234567-89ab-4cde-8f01-23456789abcd",
  "session_user": "fedcba98-7654-4321-8fed-cba987654321",
  "role": "89abcdef-0123-4567-89ab-cdef01234567",
  "scope_type": "mandant",
  "source": "manuell",
  "change": "granted"
}
```

Beispiel 2:

```json
{
  "assignment": "6c2e8b4f-3d5a-4f9b-8c7e-1a2b3c4d5e6f",
  "user": "01234567-89ab-4cde-8f01-23456789abcd",
  "session_user": "fedcba98-7654-4321-8fed-cba987654321",
  "role": "89abcdef-0123-4567-89ab-cdef01234567",
  "scope_type": "amt",
  "scope_id": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "source": "manuell",
  "change": "revoked",
  "valid_until": "2027-03-31"
}
```

### session.mandate.changed v1

**Recht aus dem Mandat geändert.** Die Leserechte aus einer Besetzung oder einer zugewiesenen Einsicht haben begonnen, sich geändert oder sind zu Ende (Issue #761). Ein Ereignis je Besetzung bzw. je Gremium einer zugewiesenen Einsicht, nur für Personen mit Mandatskonto. Es gewährt nichts: Was die Person sieht, entscheidet die zentrale Sicht des Sitzungsdienstes bei jedem Abruf aus der Besetzung. Nur Kennungen, Codes und Daten. Aggregat: MandateGrant.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.mandate.changed/v1.json`](../mandari/hub/contracts/schemas/session.mandate.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `grant` | ja | Zeichenkette (uuid) | Kennung des Nachweises. |
| `user` | nein, Person | Zeichenkette (uuid) | Mandatskonto der Person (User); fehlt, wenn das Konto inzwischen gelöscht ist. |
| `person` | ja, Person | Zeichenkette (uuid) | Person im Session-Mandanten (SessionPerson). |
| `organization` | nein | Zeichenkette (uuid) | Kennung des Gremiums; fehlt, wenn das Gremium inzwischen gelöscht ist. |
| `source` | ja | Code: `mandat`, `zuweisung` | mandat (Besetzung) oder zuweisung (ausdrücklich zugewiesene, befristete Einsicht). |
| `role` | nein | Code: `member`, `chair`, `deputy_chair`, `expert_citizen`, `advisor`, `hvb`, `hvb_deputy`, `basic_mandate`, `co_opted`, `local_mayor`, `municipal_director` | Funktion der Besetzung als Code; fehlt bei einer zugewiesenen Einsicht. |
| `change` | ja | Code: `granted`, `changed`, `expired`, `revoked` | granted (begonnen), changed (Funktion oder Ende geändert), expired (Ende erreicht), revoked (aus anderem Grund beendet, etwa Verknüpfung gelöst oder Einsicht aufgehoben). |
| `valid_from` | nein | Zeichenkette (date) | Beginn der Besetzung bzw. Einsicht (einschließlich); fehlt ohne Angabe und beim Ende. |
| `valid_until` | nein | Zeichenkette (date) | Ende (einschließlich); fehlt ohne geplantes Ende. |

Beispiel 1:

```json
{
  "grant": "2f4e6a8c-1b3d-4c5e-9f7a-0b1c2d3e4f5a",
  "user": "01234567-89ab-4cde-8f01-23456789abcd",
  "person": "8c7b6a59-4d3e-4f2a-9b1c-0d9e8f7a6b5c",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "source": "mandat",
  "role": "member",
  "change": "granted",
  "valid_from": "2026-11-01",
  "valid_until": "2031-10-31"
}
```

Beispiel 2:

```json
{
  "grant": "7d6c5b4a-3f2e-4d1c-8b0a-9f8e7d6c5b4a",
  "person": "8c7b6a59-4d3e-4f2a-9b1c-0d9e8f7a6b5c",
  "source": "zuweisung",
  "change": "revoked"
}
```

### session.paper.rejected v1

**Vorlage zurückgewiesen.** Eine Vorlage wurde im Freigabelauf oder an einer Mitzeichnungsstation zurückgewiesen; die erstellende Person und ihre Vertretung werden informiert. Die Anmerkung steht an der Vorlage bzw. an der Station. Aggregat: Paper. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement session.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.paper.rejected/v1.json`](../mandari/hub/contracts/schemas/session.paper.rejected/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `cosignature` | nein | Zeichenkette (uuid) | Mitzeichnungsstation, an der zurückgewiesen wurde; fehlt im Freigabelauf. |
| `department` | nein | Zeichenkette (uuid) | Amt der Mitzeichnungsstation; nennt die Stelle in der Mail, falls die Station beim Versand schon neu aufgebaut ist. Fehlt im Freigabelauf. |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "paper": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

Beispiel 2:

```json
{
  "paper": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a",
  "cosignature": "6c2e8b4f-3d5a-4f9b-8c7e-1a2b3c4d5e6f",
  "department": "7d3f9c5a-4e6b-4a0c-9d8f-2b3c4d5e6f7a"
}
```

### session.paper.submitted v1

**Vorlage zur Freigabe vorgelegt.** Eine Vorlage ist im Freigabelauf zur Prüfung vorgelegt; die Freigabeberechtigten und ihre Vertretungen werden informiert. Auslöser: actor_ref der Hülle. Aggregat: Paper. Nur Kennungen, nie Namen, Adressen oder Texte; die Mail liest sie beim Versand (Abonnement session.benachrichtigung, Issue #529).

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.paper.submitted/v1.json`](../mandari/hub/contracts/schemas/session.paper.submitted/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `sent_in_request` | nein | Konstante `true` | Nur im Schattenbetrieb: Die Anfrage hat die Mail selbst versendet; das Abonnement vergleicht nur und versendet nichts. |

Beispiel 1:

```json
{
  "paper": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a"
}
```

Beispiel 2:

```json
{
  "paper": "5b1d7a3e-2c4f-4e8a-9b6d-0f1e2d3c4b5a",
  "sent_in_request": true
}
```

### session.payment.exported v1

**Zahlungsdatei erzeugt.** Für genehmigte Positionen wurde eine Zahlungsdatei (SEPA) erzeugt. Aggregat: Export. Beträge, Namen und Bankdaten stehen nie im Ereignis.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment.exported/v1.json`](../mandari/hub/contracts/schemas/session.payment.exported/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `reference` | ja | Zeichenkette (Muster `^SG-[0-9]{4}-[0-9]{4,6}$`) | Export-Referenz, z. B. SG-2026-0003. |
| `kind` | ja | Code: `sitzungsgeld`, `pauschale` | sitzungsgeld oder pauschale. |
| `allowances` | ja | Liste aus Zeichenkette (uuid) (0 bis 10000 Einträge) | Exportierte Abrechnungspositionen. |

Beispiel 1:

```json
{
  "reference": "SG-2026-0003",
  "kind": "sitzungsgeld",
  "allowances": [
    "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d",
    "b0c9d8e7-f6a5-4b4c-8d3e-2f1a0b9c8d7e"
  ]
}
```

### session.payment.ordered v1

**Zahlungsauftrag an das Finanzverfahren.** Die Verwaltung hat genehmigte Posten einer Person an das Finanzverfahren übergeben. Aggregat: PaymentOrder. Den Inhalt (Kreditornummer, Beträge je Postenart) liest der Adapter mit der Abfrage session.payment_order.export; Namen, Beträge und Bankdaten stehen nie im Ereignis.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment.ordered/v1.json`](../mandari/hub/contracts/schemas/session.payment.ordered/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `payment_order` | ja | Zeichenkette (uuid) | Kennung des Zahlungsauftrags. |
| `reference` | ja | Zeichenkette (Muster `^SG-[0-9]{4}-[0-9]{4,8}$`) | Referenz im Beleg, z. B. SG-2026-0004. |

Beispiel 1:

```json
{
  "payment_order": "4c5d6e7f-8a9b-4c0d-9e1f-2a3b4c5d6e7f",
  "reference": "SG-2026-0004"
}
```

### session.record.transfer_requested v1

**Übergabe an das DMS angefordert.** Dokumente einer Akte sind abgeschlossen (oder von Hand übergeben) und gehen an das DMS; ab da sind sie in mandari schreibgeschützt. Aggregat: RecordTransfer. Der Ausgangsadapter des Zielsystems liest Akte und Dokumente mit den Abfragen session.record_transfer.export und session.record_transfer.file und meldet über session.record.confirm_transfer bzw. session.record.reject zurück. Titel, Namen und Inhalte stehen nie im Ereignis. Entsteht unabhängig vom Schalter der Session-Ereignisse.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.record.transfer_requested/v1.json`](../mandari/hub/contracts/schemas/session.record.transfer_requested/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `transfer` | ja | Zeichenkette (uuid) | Kennung der Übergabe. |
| `record` | ja | Zeichenkette (uuid) | Kennung der Akte. |
| `target` | ja | Code: `cmis`, `xdomea`, `datei` | Zielsystem aus den Einstellungen der Ablage. |

Beispiel 1:

```json
{
  "transfer": "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b",
  "record": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
  "target": "xdomea"
}
```

### session.role.changed v1

**Rolle geändert.** Eine Rolle in Session wurde angelegt, in ihren Rechten geändert, deaktiviert, reaktiviert oder gelöscht (ADR „Rechte mit Geltungsbereich“, Issue #775). Wer die Rolle hat, meldet session.grant.changed. Nur Kennungen und Codes, kein Rollenname. Aggregat: Role.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.role.changed/v1.json`](../mandari/hub/contracts/schemas/session.role.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `role` | ja | Zeichenkette (uuid) | Kennung der Rolle. |
| `change` | ja | Code: `created`, `changed`, `deactivated`, `reactivated`, `deleted` | created (angelegt), changed (Rechte geändert), deactivated (deaktiviert), reactivated (reaktiviert), deleted (gelöscht). |
| `admin` | ja | Wahrheitswert | Hat die Rolle nach der Änderung die Administrator-Vollmacht (alle Rechte außer den Kontrollrechten)? |
| `granted` | ja | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Neu erteilte Rechte des Katalogs; bei reactivated alle wieder wirksamen. |
| `revoked` | ja | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Entzogene Rechte des Katalogs; bei deactivated und deleted alle bisherigen. |

Beispiel 1:

```json
{
  "role": "89abcdef-0123-4567-89ab-cdef01234567",
  "change": "created",
  "admin": false,
  "granted": [
    "sitzung.laden",
    "sitzung.sehen"
  ],
  "revoked": []
}
```

Beispiel 2:

```json
{
  "role": "89abcdef-0123-4567-89ab-cdef01234567",
  "change": "changed",
  "admin": false,
  "granted": [],
  "revoked": [
    "sitzung.laden"
  ]
}
```

### submission.progress_changed v1

**Bearbeitung einer Einreichung fortgeschritten.** Im Geschäftsgang einer Einreichung hat sich etwas geändert: Federführung, Stationen der beteiligten Ämter, Zwischenstand, Termin, Antwort oder eine verstrichene Frist. Nur Kennungen, Codes und Daten, nie Texte oder Personen; den Stand liefert der Rückmeldestand der Einreichung. Aggregat: Submission.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`submission.progress_changed/v1.json`](../mandari/hub/contracts/schemas/submission.progress_changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `submission` | ja | Zeichenkette (uuid) | Kennung der Einreichung. |
| `change` | ja | Code: `assigned`, `station_requested`, `station_completed`, `station_cancelled`, `progress_reported`, `expected_changed`, `answered`, `overdue` | Was sich geändert hat: Bearbeitung (assigned: Federführung, einreichendes Gremium oder Frist), Stellungnahme angefordert, abgegeben oder zurückgezogen, Zwischenstand, voraussichtlicher Termin, Antwort oder Frist verstrichen. |
| `status` | ja | Code: `submitted`, `received`, `in_review`, `accepted`, `rejected`, `converted`, `answered`, `withdrawn` | Bearbeitungsstand nach der Änderung. |
| `submitting_organization` | nein | Zeichenkette (uuid) | Einreichende Organisation. |
| `lead_department` | nein | Zeichenkette (uuid) | Federführendes Amt. |
| `current_departments` | nein | Liste aus Zeichenkette (uuid) | Ämter, bei denen der Vorgang gerade liegt. |
| `waiting_reason` | nein | Code: `department`, `external`, `site_visit`, `budget`, `legal`, `coordination`, `other` | Wartegrund des geltenden Zwischenstands: Beteiligung eines weiteren Amts (department), Antwort einer externen Stelle (external), Prüfung vor Ort (site_visit), Haushalt und Finanzierung (budget), Rechtsprüfung (legal), Abstimmung im Dezernat (coordination) oder Sonstiges (other). |
| `response_due` | nein | Zeichenkette (date) | Antwortfrist. |
| `expected_on` | nein | Zeichenkette (date) | Voraussichtlicher Tag der Antwort. |
| `completed_on` | nein | Zeichenkette (date) | Tag, an dem die Bearbeitung endete. |

Beispiel 1:

```json
{
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
  "change": "station_requested",
  "status": "in_review",
  "lead_department": "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "current_departments": [
    "2c3d4e5f-6a7b-4c8d-9e0f-1a2b3c4d5e6f"
  ],
  "response_due": "2027-03-10"
}
```

Beispiel 2:

```json
{
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
  "change": "answered",
  "status": "answered",
  "lead_department": "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "response_due": "2027-03-10",
  "completed_on": "2027-02-24"
}
```

### submission.received v1

**Einreichung eingegangen.** Ein Antrag oder eine Anfrage ist bei der Verwaltung eingegangen, egal über welchen Weg (Befehl submission.submit). Aggregat: Submission. Inhalte und Einreichende liest nur, wer berechtigt ist, beim Eigentümer.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`submission.received/v1.json`](../mandari/hub/contracts/schemas/submission.received/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `submission` | ja | Zeichenkette (uuid) | Kennung der Einreichung. |
| `application_type` | ja | Code: `motion`, `inquiry`, `resolution`, `urgent`, `amendment`, `other` | Art der Einreichung. |
| `submitting_organization` | nein | Zeichenkette (uuid) | Einreichende Organisation (Fraktion, Gruppe). |
| `target_organization` | nein | Zeichenkette (uuid) | Zuständiges Gremium, falls angegeben. |
| `content_hash` | nein | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 (hexadezimal) über den Inhalt der Einreichung, wie in der Quittung. |

Beispiel 1:

```json
{
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
  "application_type": "motion",
  "submitting_organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "target_organization": "1b4e28ba-2fa1-51d2-883f-0016d3cca427",
  "content_hash": "3a7bd3e2360a3d29eea436fcfb7e44c735d117c42d1c1835420b6b9942dd4f1b"
}
```

Beispiel 2:

```json
{
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
  "application_type": "inquiry"
}
```

### submission.status_changed v1

**Bearbeitungsstand einer Einreichung geändert.** Der Bearbeitungsstand einer Einreichung hat sich geändert (in Prüfung, angenommen, zur Vorlage gemacht, beantwortet, zurückgewiesen, zurückgezogen). Aggregat: Submission.

- Art: Ereignis
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`submission.status_changed/v1.json`](../mandari/hub/contracts/schemas/submission.status_changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `submission` | ja | Zeichenkette (uuid) | Kennung der Einreichung. |
| `status` | ja | Code: `submitted`, `received`, `in_review`, `accepted`, `rejected`, `converted`, `answered`, `withdrawn` | Neuer Bearbeitungsstand. |
| `previous_status` | nein | Code: `submitted`, `received`, `in_review`, `accepted`, `rejected`, `converted`, `answered`, `withdrawn` | Bearbeitungsstand vor der Änderung. |
| `paper` | nein | Zeichenkette (uuid) | Vorlage, die aus der Einreichung entstanden ist (bei status converted). |
| `submitting_organization` | nein | Zeichenkette (uuid) | Einreichende Organisation. |

Beispiel 1:

```json
{
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
  "status": "in_review",
  "previous_status": "received",
  "submitting_organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

Beispiel 2:

```json
{
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
  "status": "converted",
  "previous_status": "accepted",
  "paper": "5b2d7c1e-8f3a-5e9b-a4c6-1d2e3f4a5b6c"
}
```

### work.content.changed v1

**Inhalt einer Organisation geändert.** Ein durchsuchbarer Inhalt einer Organisation in Work wurde angelegt, geändert (Operation upsert) oder gelöscht (Operation delete): Dokument, Datei, Aufgabe, Kommentar, Notiz, Position, interne Sitzung mit Tagesordnung, Protokoll und Beschlüssen, Termin. Auslöser für den verschlüsselten Suchindex der Organisation (Issue #1698); der Abnehmer liest den Inhalt selbst nach. Aggregat: das Objekt (z. B. Document, Task).

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.content.changed/v1.json`](../mandari/hub/contracts/schemas/work.content.changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `organization` | ja | Zeichenkette (uuid) | Organisation, der der Inhalt gehört. |
| `kind` | ja | Code: `dokument`, `datei`, `dokument_kommentar`, `aufgabe`, `aufgabe_kommentar`, `vorlagen_kommentar`, `vorbereitung`, `top_notiz`, `private_notiz`, `redebeitrag`, `position`, `fraktionssitzung`, `fraktions_top`, `protokoll`, `beschluss`, `termin`, `terminumfrage` | Art des Inhalts im Suchindex. |
| `object` | ja | Zeichenkette (uuid) | Kennung des Objekts. |

Beispiel 1:

```json
{
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "kind": "aufgabe",
  "object": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### work.document.approval_decided v1

**Freigabe eines Dokuments entschieden.** Eine angefragte Freigabe für ein Dokument in Work wurde erteilt oder abgelehnt. Aggregat: Document.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.approval_decided/v1.json`](../mandari/hub/contracts/schemas/work.document.approval_decided/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, der das Dokument gehört. |
| `approval` | ja | Zeichenkette (uuid) | Kennung der entschiedenen Freigabe. |
| `approved` | ja | Wahrheitswert | Die Freigabe wurde erteilt (sonst abgelehnt). |

Beispiel 1:

```json
{
  "document": "0f9e8d7c-6b5a-4938-a7b6-c5d4e3f2a1b0",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "approval": "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "approved": true
}
```

### work.document.approval_requested v1

**Freigabe eines Dokuments angefragt.** Für ein Dokument in Work wurde die Freigabe einer Mitgliedschaft angefragt. Aggregat: Document.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.approval_requested/v1.json`](../mandari/hub/contracts/schemas/work.document.approval_requested/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, der das Dokument gehört. |
| `approval` | ja | Zeichenkette (uuid) | Kennung der angefragten Freigabe; sie nennt die angefragte Mitgliedschaft und die Art der Freigabe. |

Beispiel 1:

```json
{
  "document": "0f9e8d7c-6b5a-4938-a7b6-c5d4e3f2a1b0",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "approval": "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e"
}
```

### work.document.assigned v1

**Federführung eines Dokuments übertragen.** Einer Mitgliedschaft wurde die Federführung für ein Dokument in Work übertragen. Aggregat: Document.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.assigned/v1.json`](../mandari/hub/contracts/schemas/work.document.assigned/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, der das Dokument gehört. |
| `responsible` | ja | Zeichenkette (uuid) | Mitgliedschaft, die jetzt die Federführung hat. |

Beispiel 1:

```json
{
  "document": "0f9e8d7c-6b5a-4938-a7b6-c5d4e3f2a1b0",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "responsible": "abcdef01-2345-4678-9abc-def012345678"
}
```

### work.document.commented v1

**Dokument kommentiert.** Zu einem Dokument (Antrag, Anfrage …) in Work wurde ein Kommentar oder Änderungsvorschlag geschrieben. Aggregat: Document.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.commented/v1.json`](../mandari/hub/contracts/schemas/work.document.commented/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, der das Dokument gehört. |
| `comment` | ja | Zeichenkette (uuid) | Kennung des Kommentars. |

Beispiel 1:

```json
{
  "document": "0f9e8d7c-6b5a-4938-a7b6-c5d4e3f2a1b0",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "comment": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### work.document.shared v1

**Dokument für eine Person freigegeben.** Ein Dokument in Work wurde für eine Mitgliedschaft oder einen Gastzugang freigegeben, oder die Stufe einer solchen Freigabe hat sich geändert. Aggregat: Document.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.shared/v1.json`](../mandari/hub/contracts/schemas/work.document.shared/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, der das Dokument gehört. |
| `member` | ja | Zeichenkette (uuid) | Mitgliedschaft bzw. Gastzugang, für die das Dokument freigegeben wurde. |
| `level` | ja | Code: `view`, `comment`, `edit` | Stufe der Freigabe: Lesen, Kommentieren oder Bearbeiten. |

Beispiel 1:

```json
{
  "document": "0f9e8d7c-6b5a-4938-a7b6-c5d4e3f2a1b0",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "member": "abcdef01-2345-4678-9abc-def012345678",
  "level": "comment"
}
```

### work.document.status_changed v1

**Dokumentstatus in Work geändert.** Der Status eines Dokuments (Antrag, Anfrage …) in Work hat sich geändert. Aggregat: Document.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.status_changed/v1.json`](../mandari/hub/contracts/schemas/work.document.status_changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, der das Dokument gehört. |
| `status` | ja | Code: `draft`, `review`, `approved`, `submitted`, `completed`, `rejected`, `archived`, `deleted`, `internal_review`, `external_review`, `at_admin`, `on_agenda`, `adopted`, `withdrawn` | Neuer Status. |
| `previous_status` | nein | Code: `draft`, `review`, `approved`, `submitted`, `completed`, `rejected`, `archived`, `deleted`, `internal_review`, `external_review`, `at_admin`, `on_agenda`, `adopted`, `withdrawn` | Status vor der Änderung. |

Beispiel 1:

```json
{
  "document": "0f9e8d7c-6b5a-4938-a7b6-c5d4e3f2a1b0",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "status": "at_admin",
  "previous_status": "submitted"
}
```

### work.factionagendaitem.proposal_decided v1

**Über einen TOP-Vorschlag entschieden.** Ein TOP-Vorschlag ist angenommen oder abgelehnt; die vorschlagende Person und die übrigen Genehmigenden erfahren es. Aggregat: FactionAgendaItem.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionagendaitem.proposal_decided/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.proposal_decided/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des TOPs. |
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Sitzung. |
| `accepted` | ja | Wahrheitswert | Angenommen (sonst abgelehnt). |

Beispiel 1:

```json
{
  "agenda_item": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d",
  "faction_meeting": "12345678-9abc-4def-8123-456789abcdef",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "accepted": true
}
```

### work.factionagendaitem.proposed v1

**TOP für eine Fraktionssitzung vorgeschlagen.** Ein Mitglied hat einen TOP vorgeschlagen; wer über Vorschläge entscheidet, erfährt es. Aggregat: FactionAgendaItem.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionagendaitem.proposed/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.proposed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des vorgeschlagenen TOPs. |
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Sitzung. |

Beispiel 1:

```json
{
  "agenda_item": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d",
  "faction_meeting": "12345678-9abc-4def-8123-456789abcdef",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### work.factionmeeting.invited v1

**Einladung zur Fraktionssitzung versendet.** Zu einer Fraktionssitzung wurde eingeladen oder die Einladung aktualisiert. Aggregat: FactionMeeting.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.invited/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.invited/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Sitzung. |
| `update` | nein | Wahrheitswert | Aktualisierte Einladung zu einer bereits eingeladenen Sitzung. |

Beispiel 1:

```json
{
  "faction_meeting": "12345678-9abc-4def-8123-456789abcdef",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

Beispiel 2:

```json
{
  "faction_meeting": "12345678-9abc-4def-8123-456789abcdef",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "update": true
}
```

### work.factionmeeting.protocol_approved v1

**Protokoll einer Fraktionssitzung genehmigt.** Das Protokoll einer Fraktionssitzung ist genehmigt, direkt oder über den Genehmigungs-TOP einer späteren Sitzung. Aggregat: FactionMeeting.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.protocol_approved/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.protocol_approved/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Sitzung. |

Beispiel 1:

```json
{
  "faction_meeting": "12345678-9abc-4def-8123-456789abcdef",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### work.factionmeeting.rescheduled v1

**Eingeladene Fraktionssitzung durch die Reihe geändert.** Die Sitzungsreihe hat Termin, Beginn, Ende, Ort, Videolink oder Titel einer schon eingeladenen Sitzung geändert; die Eingeladenen erfahren es. Aggregat: FactionMeeting.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.rescheduled/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.rescheduled/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Sitzung. |
| `schedule` | ja | Zeichenkette (uuid) | Sitzungsreihe, deren Änderung die Sitzung betrifft. |
| `before` | ja | Zeichenkette (date-time) | Bisheriger Beginn der Sitzung. |
| `changes` | ja | Liste aus Code: `termin`, `beginn`, `ende`, `ort`, `videolink`, `titel` | Was sich geändert hat: anderer Tag (termin), Beginn, Ende, Ort, Videolink, Titel. |
| `date_changed` | nein | Wahrheitswert | Tag oder Uhrzeit haben sich geändert (die Nachricht bittet, die Zu- oder Absage zu prüfen). Darum bittet der Empfänger auch ohne dieses Feld, wenn changes termin oder beginn enthält; ein anderes Ende allein reicht nicht. |

Beispiel 1:

```json
{
  "faction_meeting": "12345678-9abc-4def-8123-456789abcdef",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "schedule": "7d8e9f0a-1b2c-4d3e-8f4a-5b6c7d8e9f0a",
  "before": "2026-12-10T18:00:00+01:00",
  "changes": [
    "beginn",
    "ort"
  ],
  "date_changed": true
}
```

### work.factionmeeting.rsvp_reminded v1

**Eingeladene ohne Rückmeldung erinnert.** „Offene erinnern“: Alle Eingeladenen einer Fraktionssitzung ohne Zu- oder Absage sollen eine Erinnerung bekommen. Aggregat: FactionMeeting.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.rsvp_reminded/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.rsvp_reminded/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Sitzung. |

Beispiel 1:

```json
{
  "faction_meeting": "12345678-9abc-4def-8123-456789abcdef",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### work.membership.joined v1

**Mitglied einer Organisation beigetreten.** Eine Mitgliedschaft in Work ist neu aktiv: freigeschaltete Registrierungsanfrage oder Selbstregistrierung mit sofortigem Zugang. Aggregat: Membership.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.membership.joined/v1.json`](../mandari/hub/contracts/schemas/work.membership.joined/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der neuen Mitgliedschaft. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, der die Person beigetreten ist. |
| `inviter` | nein | Zeichenkette (uuid) | Mitgliedschaft, die die Anfrage freigeschaltet hat; fehlt bei der Selbstregistrierung. |

Beispiel 1:

```json
{
  "membership": "abcdef01-2345-4678-9abc-def012345678",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "inviter": "0f9e8d7c-6b5a-4938-a7b6-c5d4e3f2a1b0"
}
```

### work.support_ticket.replied v1

**Support hat auf ein Ticket geantwortet.** Der Support hat auf ein Support-Ticket geantwortet (keine interne Notiz). Aggregat: SupportTicket.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.support_ticket.replied/v1.json`](../mandari/hub/contracts/schemas/work.support_ticket.replied/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `ticket` | ja | Zeichenkette (uuid) | Kennung des Tickets. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, zu der das Ticket gehört. |
| `message` | ja | Zeichenkette (uuid) | Kennung der Antwort. |

Beispiel 1:

```json
{
  "ticket": "5d6e7f80-91a2-4b3c-8d4e-5f6a7b8c9d0e",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "message": "6e7f8091-a2b3-4c4d-9e5f-6a7b8c9d0e1f"
}
```

### work.support_ticket.status_changed v1

**Status eines Support-Tickets geändert.** Der Status eines Support-Tickets einer Organisation hat sich geändert, durch die Person, die es angelegt hat, oder durch den Support. Aggregat: SupportTicket.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.support_ticket.status_changed/v1.json`](../mandari/hub/contracts/schemas/work.support_ticket.status_changed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `ticket` | ja | Zeichenkette (uuid) | Kennung des Tickets. |
| `organization` | ja | Zeichenkette (uuid) | Organisation, zu der das Ticket gehört. |
| `old_status` | ja | Code: `open`, `in_progress`, `waiting`, `escalated`, `on_hold`, `resolved`, `closed` | Status vor der Änderung. |
| `new_status` | ja | Code: `open`, `in_progress`, `waiting`, `escalated`, `on_hold`, `resolved`, `closed` | Status nach der Änderung. |

Beispiel 1:

```json
{
  "ticket": "5d6e7f80-91a2-4b3c-8d4e-5f6a7b8c9d0e",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "old_status": "open",
  "new_status": "resolved"
}
```

### work.task.assigned v1

**Aufgabe zugewiesen.** Eine Aufgabe wurde angelegt oder einer Mitgliedschaft zugewiesen. Aggregat: Task.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.assigned/v1.json`](../mandari/hub/contracts/schemas/work.task.assigned/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Aufgabe. |
| `assignee` | nein | Zeichenkette (uuid) | Mitgliedschaft, der die Aufgabe jetzt zugewiesen ist. |
| `created` | nein | Wahrheitswert | Die Aufgabe wurde mit dieser Zuweisung angelegt. |

Beispiel 1:

```json
{
  "task": "fedcba98-7654-4321-8fed-cba987654321",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "assignee": "abcdef01-2345-4678-9abc-def012345678",
  "created": true
}
```

### work.task.commented v1

**Aufgabe kommentiert.** Zu einer Aufgabe wurde ein Kommentar geschrieben. Aggregat: Task.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.commented/v1.json`](../mandari/hub/contracts/schemas/work.task.commented/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Aufgabe. |
| `comment` | ja | Zeichenkette (uuid) | Kennung des Kommentars (Eintrag im Verlauf der Aufgabe). |

Beispiel 1:

```json
{
  "task": "fedcba98-7654-4321-8fed-cba987654321",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "comment": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### work.task.completed v1

**Aufgabe erledigt.** Eine Aufgabe wurde als erledigt markiert. Aggregat: Task.

- Art: Ereignis
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.completed/v1.json`](../mandari/hub/contracts/schemas/work.task.completed/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `organization` | ja | Zeichenkette (uuid) | Organisation der Aufgabe. |

Beispiel 1:

```json
{
  "task": "fedcba98-7654-4321-8fed-cba987654321",
  "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```


## Befehle

### attendance.respond v1

**Zu- oder Absage zur Sitzung.** Eine geladene Person sagt zu oder ab, optional mit Vertretungswunsch. Derselbe Befehl auf allen Wegen der Person: source portal (Standard) die angemeldete Person für sich selbst (mandari Work, Profil Einreichung, Schnittstelle), source link mit dem Token des persönlichen Rückmeldelinks. Einträge des Sitzungsdienstes laufen über session.invitation.record_response; source staff ergibt 422. Rückmeldungen sind bis Sitzungsbeginn möglich, nie bei abgesagten Sitzungen (409). Eine Zusage enthält weder Grund noch Vertretung; sie entlastet eine schon angefragte Stellvertretung, eine Absage mit Vertretungswunsch fragt die hinterlegte Stellvertretung an. Die Quittung nennt die benachrichtigten Personen (benachrichtigt) und die Zahl der Anfragen per Brief (per_brief). Handler: apps.session. Der Grund einer Absage ist Inhalt (x-content): Der Eigentümer speichert ihn verschlüsselt und zeigt ihn nur dem Sitzungsdienst.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`attendance.respond/v1.json`](../mandari/hub/contracts/schemas/attendance.respond/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Sitzung. |
| `person` | ja | Zeichenkette (uuid) | Geladene Person. |
| `response` | ja | Code: `confirmed`, `declined` | confirmed (Zusage) oder declined (Absage). |
| `substitute_requested` | nein | Wahrheitswert | Bei einer Absage: Vertretung erbeten. |
| `source` | nein | Code: `link`, `portal`, `staff` | Weg der Rückmeldung. |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Grund der Absage. |
| `token` | nein | Zeichenkette (Muster `^[A-Za-z0-9._:-]{1,255}$`) | Nur mit source link: das Token des persönlichen Rückmeldelinks aus der Ladung; es berechtigt statt einer Anmeldung. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "response": "confirmed",
  "source": "portal"
}
```

Beispiel 2:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "response": "declined",
  "substitute_requested": true,
  "source": "link",
  "reason": "Dienstreise"
}
```

Beispiel 3:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "response": "confirmed",
  "source": "link",
  "token": "0f1e2d3c4b5a69788796a5b4c3d2e1f0.7c9e6679742550de944be07fc1f90ae7.Abc123:1t2u3v:Sig_nat-ure"
}
```

### invitation.acknowledge v1

**Empfang einer Ladung bestätigen.** Eine geladene Person bestätigt den Empfang einer Ladung; bloßes Öffnen zählt nicht. Derselbe Befehl auf allen Wegen der Person: source portal (Standard) die angemeldete Person für alle zugestellten Versände der Sitzung, source link mit dem Token des persönlichen Rückmeldelinks für genau diesen Empfänger (die Quittung nennt in bestaetigt, ob er neu bestätigt wurde). Einträge des Sitzungsdienstes laufen über session.invitation.acknowledge; source staff ergibt 422. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`invitation.acknowledge/v1.json`](../mandari/hub/contracts/schemas/invitation.acknowledge/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `recipient` | ja | Zeichenkette (uuid) | Kennung des Ladungsempfängers (aus dem Versand). |
| `meeting` | nein | Zeichenkette (uuid) | Sitzung der Ladung. |
| `source` | nein | Code: `link`, `portal`, `staff` | Weg der Bestätigung. |
| `token` | nein | Zeichenkette (Muster `^[A-Za-z0-9._:-]{1,255}$`) | Nur mit source link: das Token des persönlichen Rückmeldelinks aus der Ladung; es berechtigt statt einer Anmeldung. |

Beispiel 1:

```json
{
  "recipient": "e5f6a7b8-c9d0-4e1f-a2b3-c4d5e6f7a8b9",
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "source": "link"
}
```

Beispiel 2:

```json
{
  "recipient": "e5f6a7b8-c9d0-4e1f-a2b3-c4d5e6f7a8b9"
}
```

### session.agendaitem.call v1

**Tagesordnungspunkt aufrufen.** Füllt den Beginn des Punkts und beendet den laufenden; der erste Aufruf eröffnet die Sitzung, ein erneuter behält den Beginn. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.call/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.call/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a"
}
```

### session.agendaitem.call_next v1

**Nächsten Tagesordnungspunkt aufrufen.** Ruft den nächsten offenen, nicht abgesetzten Punkt auf, den die Person sehen darf. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.call_next/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.call_next/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

### session.agendaitem.cancel_vote v1

**Abstimmung abbrechen.** Bricht die offene Abstimmung ohne Ergebnis ab. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.cancel_vote/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.cancel_vote/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a"
}
```

### session.agendaitem.close_vote v1

**Abstimmung schließen.** Stellt das Ergebnis fest. Bei Einzelstimmen zählen deren Summen nach der gemeinsamen Regel; sonst die genannten Summen, geprüft gegen die stimmberechtigten Anwesenden und die Ergebnisregel des Landesprofils. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.close_vote/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.close_vote/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `vote_result` | nein | Code: `approved`, `rejected` | approved (angenommen) oder rejected (abgelehnt). |
| `votes_yes` | nein | Ganzzahl (0 bis 9999) | Zahl der Ja-Stimmen (ohne Einzelstimmen). |
| `votes_no` | nein | Ganzzahl (0 bis 9999) | Zahl der Nein-Stimmen (ohne Einzelstimmen). |
| `votes_abstain` | nein | Ganzzahl (0 bis 9999) | Zahl der Enthaltungen (ohne Einzelstimmen). |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a",
  "vote_result": "approved",
  "votes_yes": 12,
  "votes_no": 3,
  "votes_abstain": 1
}
```

### session.agendaitem.create v1

**Tagesordnungspunkt anlegen.** Die Verwaltung ergänzt die Tagesordnung um einen Punkt. Er kommt hinter die regulären Punkte seines Teils, vor die Ende-TOPs wie „Verschiedenes“; nach Versand der Ladung gilt er als Nachtrag. Die Nummern vergibt die Tagesordnung neu. Unterpunkte teilen die Öffentlichkeit ihres TOP, eine nichtöffentliche Vorlage oder eine geheimhaltungspflichtige Angelegenheit steht nie auf einem öffentlichen TOP, und nur freigegebene Vorlagen kommen auf die Tagesordnung. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; errors nennt die Felder. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nach genehmigter Niederschrift 409. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.create/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `name` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff des Tagesordnungspunkts. |
| `is_public` | nein | Wahrheitswert | Öffentlicher Teil der Tagesordnung. |
| `is_confidential` | nein | Wahrheitswert | Vertraulich: Den TOP sieht nur der benannte Kreis, zuerst die Person, die ihn anlegt. Ohne is_public nichtöffentlich, mit is_public true 422. Mit vertraulicher Vorlage oder unter einem vertraulichen TOP immer vertraulich. |
| `paper` | nein | Zeichenkette oder null (uuid) | Kennung einer freigegebenen Vorlage; null ohne Vorlage. |
| `parent` | nein | Zeichenkette oder null (uuid) | Kennung des TOP, unter dem der Punkt steht; null für einen eigenen TOP. |
| `requires_secrecy` | nein | Wahrheitswert | Geheimhaltungspflichtige Angelegenheit; nie öffentlich. |
| `kind` | nein | Code: ``, `residents_questions` | Leer für einen gewöhnlichen TOP, residents_questions für die Einwohnerfragestunde. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "name": "Bebauungsplan Nr. 12",
  "is_public": true,
  "paper": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968"
}
```

Beispiel 2:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "name": "Grundstücksangelegenheit",
  "is_public": false,
  "requires_secrecy": true
}
```

### session.agendaitem.defer v1

**Tagesordnungspunkt vertagen.** Stellt das Ergebnis „Vertagt“ fest; ein aufgerufener Punkt endet. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.defer/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.defer/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a"
}
```

### session.agendaitem.delete v1

**Tagesordnungspunkt löschen.** Die Verwaltung löscht einen versehentlich angelegten Punkt samt Unterpunkten; die übrigen Punkte werden neu nummeriert. Sonst besser absetzen. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nach genehmigter Niederschrift 409. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.delete/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |

Beispiel 1:

```json
{
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a"
}
```

### session.agendaitem.end v1

**Tagesordnungspunkt beenden.** Füllt das Ende des aufgerufenen Punkts. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.end/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.end/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a"
}
```

### session.agendaitem.move v1

**Tagesordnungspunkt verschieben.** Der Punkt tauscht den Platz mit dem vorigen bzw. nächsten Punkt desselben Teils und derselben Ebene; am Rand bleibt alles, wie es ist. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nach genehmigter Niederschrift 409. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.move/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.move/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `direction` | ja | Code: `up`, `down` | up (nach oben) oder down (nach unten). |

Beispiel 1:

```json
{
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a",
  "direction": "up"
}
```

### session.agendaitem.open_vote v1

**Abstimmung öffnen.** Öffnet die Abstimmung zum aufgerufenen Punkt mit Abstimmungsart; geheime Abstimmungen mit Zugeschalteten sperrt das Landesprofil. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.open_vote/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.open_vote/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `voting_method` | nein | Code: `summary`, `open`, `roll_call`, `secret` | summary (nur Summen), open (offen, einzeln), roll_call (namentlich) oder secret (geheim). |
| `is_election` | nein | Wahrheitswert | Wahl statt Abstimmung. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a",
  "voting_method": "summary"
}
```

### session.agendaitem.reorder v1

**Tagesordnung neu ordnen.** Neue Reihenfolge der Punkte einer Sitzung, etwa nach Ziehen und Ablegen. Unbekannte Kennungen zählen nicht; nicht genannte Punkte folgen in ihrer bisherigen Reihenfolge. Die Nummern vergibt die Tagesordnung neu. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nach genehmigter Niederschrift 409. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.reorder/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.reorder/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `order` | ja | Liste aus Zeichenkette (uuid) (0 bis 1000 Einträge) | Kennungen der Tagesordnungspunkte in der neuen Reihenfolge. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "order": [
    "6c5e1f4a-7b8d-4e9f-8a1b-2c3d4e5f6a7b",
    "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a"
  ]
}
```

### session.agendaitem.restore v1

**Absetzung eines Tagesordnungspunkts aufheben.** Die Verwaltung nimmt einen abgesetzten Punkt wieder auf; der Absetzungsgrund entfällt. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nach genehmigter Niederschrift 409. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.restore/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.restore/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |

Beispiel 1:

```json
{
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a"
}
```

### session.agendaitem.update v1

**Tagesordnungspunkt ändern.** Die Verwaltung ändert Betreff, Öffentlichkeit, Vorlage, Unterpunkt-Zuordnung, Geheimhaltung oder Art eines Punkts; nur die genannten Felder ändern sich. Ein Wechsel der Öffentlichkeit reiht den Punkt im anderen Teil ein und nimmt die Unterpunkte mit. Unterpunkte teilen die Öffentlichkeit ihres TOP, eine nichtöffentliche Vorlage oder eine geheimhaltungspflichtige Angelegenheit steht nie auf einem öffentlichen TOP, und nur freigegebene Vorlagen kommen auf die Tagesordnung. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; errors nennt die Felder. Nach genehmigter Niederschrift ist nur noch die Rücknahme auf nichtöffentlich möglich, sonst 409. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.update/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff des Tagesordnungspunkts. |
| `is_public` | nein | Wahrheitswert | Öffentlicher Teil der Tagesordnung. |
| `is_confidential` | nein | Wahrheitswert | Vertraulich: Den TOP sieht nur der benannte Kreis (session.confidential_access.save). Vertraulich ist nie öffentlich (422). Solange Vorlage oder Oberpunkt vertraulich sind, bleibt es auch der TOP. |
| `paper` | nein | Zeichenkette oder null (uuid) | Kennung einer freigegebenen Vorlage; null ohne Vorlage. |
| `parent` | nein | Zeichenkette oder null (uuid) | Kennung des TOP, unter dem der Punkt steht; null für einen eigenen TOP. |
| `requires_secrecy` | nein | Wahrheitswert | Geheimhaltungspflichtige Angelegenheit; nie öffentlich. |
| `kind` | nein | Code: ``, `residents_questions` | Leer für einen gewöhnlichen TOP, residents_questions für die Einwohnerfragestunde. |

Beispiel 1:

```json
{
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a",
  "name": "Bebauungsplan Nr. 12 (geändert)"
}
```

Beispiel 2:

```json
{
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a",
  "is_public": false
}
```

### session.agendaitem.withdraw v1

**Tagesordnungspunkt absetzen.** Die Verwaltung setzt einen Punkt ab; er bleibt dokumentiert. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nach genehmigter Niederschrift 409. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.agendaitem.withdraw/v1.json`](../mandari/hub/contracts/schemas/session.agendaitem.withdraw/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agendaitem` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Grund der Absetzung. |

Beispiel 1:

```json
{
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a",
  "reason": "Beratungsbedarf in der Fraktion"
}
```

Beispiel 2:

```json
{
  "agendaitem": "5b4d0e3f-6a7c-4d8e-9f0a-1b2c3d4e5f6a"
}
```

### session.allowance.add v1

**Entschädigungsposten anlegen.** Die Verwaltung legt einen Posten von Hand an, etwa eine Fahrkarte, Kinderbetreuung oder eine Auslage, zu einer Sitzung (Anwesenheit der Person), einer Fraktionssitzung (Teilnahme) oder nur zu einem Tag. Betrag direkt oder als Menge mal Satz; ein Höchstbetrag der Regel gilt. Braucht die Art einen Nachweis, ist er „fehlt“, bis er vorliegt. Posten schon vorhanden: 409 posten-vorhanden. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance.add/v1.json`](../mandari/hub/contracts/schemas/session.allowance.add/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person. |
| `kind` | ja | Code: `sitzungsgeld`, `wegepauschale`, `fahrtkosten_km`, `fahrtkosten_beleg`, `verdienstausfall_regel`, `verdienstausfall_nachweis`, `verdienstausfall_selbststaendig`, `arbeitgeber_erstattung`, `haushaltsfuehrung`, `betreuung`, `auslage` | Art des Postens. |
| `meeting` | nein | Zeichenkette (uuid) | Gremiensitzung, an der die Person teilgenommen hat. |
| `faction_meeting` | nein | Zeichenkette (uuid) | Fraktionssitzung, an der die Person teilgenommen hat. |
| `datum` | nein | Zeichenkette (date) | Tag des Postens ohne Sitzung. |
| `betrag` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Euro, etwa 7,40. |
| `menge` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Kilometer oder Stunden. |
| `einzelsatz` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Euro je Kilometer oder Stunde. |
| `beschreibung` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Etwa „Fahrkarte VRR, Hin- und Rückfahrt“. |
| `nachweis_liegt_vor` | nein | Wahrheitswert | Beleg oder Bescheinigung liegt der Verwaltung schon vor. |

Beispiel 1:

```json
{
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "kind": "fahrtkosten_beleg",
  "meeting": "6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c",
  "betrag": "7,40",
  "beschreibung": "Fahrkarte VRR",
  "nachweis_liegt_vor": true
}
```

### session.allowance.approve v1

**Sitzungsgeld genehmigen.** Die Verwaltung genehmigt die ausstehenden Positionen eines Zeitraums. Vorher werden offene Positionen ohne Grundlage storniert. Mit Vier-Augen-Prinzip (je Mandant schaltbar) bleiben Positionen ausstehend, die die Person selbst erzeugt oder deren Empfängerkonto sie geändert hat; die Quittung nennt genehmigte, so gesperrte und stornierte Positionen. Je genehmigter Position entsteht das Ereignis session.allowance.approved. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance.approve/v1.json`](../mandari/hub/contracts/schemas/session.allowance.approve/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `period_start` | ja | Zeichenkette (date) | Erster Tag des Zeitraums (Tag der Sitzung). |
| `period_end` | ja | Zeichenkette (date) | Letzter Tag des Zeitraums, nicht vor dem ersten. |
| `organization` | nein | Zeichenkette (uuid) | Kennung des Gremiums; ohne Angabe alle Gremien. |

Beispiel 1:

```json
{
  "period_start": "2026-11-01",
  "period_end": "2026-11-30"
}
```

### session.allowance.cancel v1

**Sitzungsgeld-Position stornieren.** Die Verwaltung storniert eine Position von Hand, etwa bei Verzicht oder Doppelerfassung. Nur ausstehende oder genehmigte, noch nicht exportierte Positionen, sonst 409; eine von Hand stornierte Position lebt im nächsten Abrechnungslauf nicht wieder auf. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance.cancel/v1.json`](../mandari/hub/contracts/schemas/session.allowance.cancel/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `allowance` | ja | Zeichenkette (uuid) | Kennung der Sitzungsgeld-Position. |

Beispiel 1:

```json
{
  "allowance": "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d"
}
```

### session.allowance.export_csv v1

**CSV-Datei Sitzungsgeld abrufen.** Hält den Abruf der CSV-Datei fürs Finanzverfahren (Positionen eines Zeitraums mit Bankdaten) im Prüfprotokoll fest. Stornierte Positionen nur mit dem Filter status cancelled, offene ohne Grundlage nie. Die Quittung nennt die Zahl der Positionen; die Datei liefert die Oberfläche. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance.export_csv/v1.json`](../mandari/hub/contracts/schemas/session.allowance.export_csv/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `period_start` | ja | Zeichenkette (date) | Erster Tag des Zeitraums (Tag der Sitzung). |
| `period_end` | ja | Zeichenkette (date) | Letzter Tag des Zeitraums, nicht vor dem ersten. |
| `organization` | nein | Zeichenkette (uuid) | Kennung des Gremiums; ohne Angabe alle Gremien. |
| `status` | nein | Code: `pending`, `approved`, `paid`, `cancelled` | Nur Positionen in diesem Status; ohne Angabe alle außer stornierten. |

Beispiel 1:

```json
{
  "period_start": "2026-11-01",
  "period_end": "2026-11-30",
  "status": "approved"
}
```

### session.allowance.export_sepa v1

**SEPA-Datei Sitzungsgeld erzeugen.** Die Verwaltung exportiert die genehmigten, noch nicht exportierten Positionen eines Zeitraums als Überweisungen (SEPA pain.001, je Person eine). Vorher werden offene Positionen ohne Grundlage storniert. Die Positionen von Personen mit IBAN erhalten unter Sperre eine fortlaufende Referenz (SG-Jahr-Nummer) und gelten als übergeben; ausgezahlt sind sie nach session.payment.import_statement oder session.payment.confirm. Die übrigen bleiben genehmigt. Die Quittung nennt Referenz, Überweisungen, Positionen, Summe und die Kennungen der Personen ohne IBAN; ohne Export ist die Referenz leer. Die Datei liefert die Oberfläche aus den gekennzeichneten Positionen. Ohne gültiges Auftraggeberkonto der Kommune: 409. Je Export entsteht das Ereignis session.payment.exported. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance.export_sepa/v1.json`](../mandari/hub/contracts/schemas/session.allowance.export_sepa/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `period_start` | ja | Zeichenkette (date) | Erster Tag des Zeitraums (Tag der Sitzung). |
| `period_end` | ja | Zeichenkette (date) | Letzter Tag des Zeitraums, nicht vor dem ersten. |
| `organization` | nein | Zeichenkette (uuid) | Kennung des Gremiums; ohne Angabe alle Gremien. |

Beispiel 1:

```json
{
  "period_start": "2026-11-01",
  "period_end": "2026-11-30",
  "organization": "6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c"
}
```

### session.allowance.export_year_csv v1

**Jahresübersicht Sitzungsgeld abrufen.** Hält den Abruf der Jahresübersicht je Person als CSV-Datei (Grundlage der Steuerbescheinigung) im Prüfprotokoll fest. Die Datei liefert die Oberfläche. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance.export_year_csv/v1.json`](../mandari/hub/contracts/schemas/session.allowance.export_year_csv/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `year` | ja | Ganzzahl (2000 bis 2100) | Jahr der Übersicht. |

Beispiel 1:

```json
{
  "year": 2026
}
```

### session.allowance.generate v1

**Abrechnungslauf Sitzungsgeld.** Die Verwaltung erzeugt für einen Zeitraum je anrechenbarer Anwesenheit eine Sitzungsgeld-Position nach den Sätzen des Gremiums; vorhandene bleiben unverändert. Offene Positionen ohne Grundlage (Sitzung abgesagt, Anwesenheit korrigiert) werden storniert und leben als ausstehend wieder auf, wenn die Grundlage zurückkehrt. Die Quittung nennt die Zahlen des Laufs und die Summe. Endet der Zeitraum vor seinem Beginn: 422 unzulaessig. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance.generate/v1.json`](../mandari/hub/contracts/schemas/session.allowance.generate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `period_start` | ja | Zeichenkette (date) | Erster Tag des Zeitraums (Tag der Sitzung). |
| `period_end` | ja | Zeichenkette (date) | Letzter Tag des Zeitraums, nicht vor dem ersten. |
| `organization` | nein | Zeichenkette (uuid) | Kennung des Gremiums; ohne Angabe alle Gremien. |

Beispiel 1:

```json
{
  "period_start": "2026-11-01",
  "period_end": "2026-11-30",
  "organization": "6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c"
}
```

### session.allowance.transfer v1

**Entschädigung an das Finanzverfahren übergeben.** Die Verwaltung übergibt die genehmigten, noch nicht exportierten Posten eines Zeitraums an das angebundene Finanzverfahren. Vorher werden offene Posten ohne Grundlage storniert. Je Person entsteht unter Sperre ein Zahlungsauftrag mit fortlaufender Referenz (SG-Jahr-Nummer) und das Ereignis session.payment.ordered; der Adapter der Datendrehscheibe bucht ihn als Kreditorenbeleg. Posten an den Arbeitgeber gehen weiter über die SEPA-Datei; Personen ohne Kreditornummer oder mit gerade nicht lesbarem Profil bleiben offen. Die Quittung nennt Aufträge, Posten, Summe und die Kennungen dieser Personen. Ohne eingeschaltete Anbindung: 409. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance.transfer/v1.json`](../mandari/hub/contracts/schemas/session.allowance.transfer/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `period_start` | ja | Zeichenkette (date) | Erster Tag des Zeitraums (Tag des Anlasses). |
| `period_end` | ja | Zeichenkette (date) | Letzter Tag des Zeitraums, nicht vor dem ersten. |
| `organization` | nein | Zeichenkette (uuid) | Kennung des Gremiums; ohne Angabe alle Gremien. |

Beispiel 1:

```json
{
  "period_start": "2026-11-01",
  "period_end": "2026-11-30"
}
```

### session.allowance.update v1

**Entschädigungsposten ändern.** Die Verwaltung ändert einen ausstehenden Posten: Betrag, Menge, Satz, Beschreibung oder Nachweis. Wer Betrag, Menge oder Satz ändert, genehmigt den Posten danach nicht selbst. Genehmigte, exportierte oder ausgezahlte Posten: 409 nicht-aenderbar. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance.update/v1.json`](../mandari/hub/contracts/schemas/session.allowance.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `allowance` | ja | Zeichenkette (uuid) | Kennung des Postens. |
| `betrag` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Euro. |
| `menge` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Kilometer oder Stunden. |
| `einzelsatz` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Euro je Kilometer oder Stunde. |
| `beschreibung` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Kurze Beschreibung. |
| `nachweis` | nein | Code: ``, `fehlt`, `liegt_vor` | liegt_vor, fehlt oder leer (nicht nötig). |

Beispiel 1:

```json
{
  "allowance": "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d",
  "nachweis": "liegt_vor"
}
```

### session.allowance_claim.accept v1

**Angabe zur Entschädigung übernehmen.** Die Verwaltung übernimmt die Angabe einer mandatstragenden Person: Es entsteht ein ausstehender Posten, oder der offene Posten desselben Anlasses bekommt Menge, Betrag und Nachweis. Ohne eigene Angaben rechnet Session nach der Regel am Tag des Anlasses. Wer übernimmt, genehmigt den Posten nicht selbst (Vier-Augen-Prinzip). Schon entschieden: 409 schon-entschieden; der Posten des Anlasses ist nicht mehr offen: 409 posten-nicht-offen; Fraktionssitzung nicht anerkannt: 409 nicht-anerkannt. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance_claim.accept/v1.json`](../mandari/hub/contracts/schemas/session.allowance_claim.accept/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `claim` | ja | Zeichenkette (uuid) | Kennung der Angabe. |
| `kind` | nein | Code: `verdienstausfall_regel`, `verdienstausfall_nachweis`, `verdienstausfall_selbststaendig`, `arbeitgeber_erstattung` | Nur beim Verdienstausfall: Art des Postens; ohne Angabe nach dem Entschädigungsprofil. |
| `menge` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Anerkannte Kilometer oder Stunden, wenn sie von der Angabe abweichen. |
| `betrag` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Anerkannter Betrag in Euro; ohne Angabe nach der Regel. |
| `anmerkung` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Hinweis für die Person, etwa zu einer Abweichung. |

Beispiel 1:

```json
{
  "claim": "b7c1d2e3-f4a5-4b6c-8d7e-9f0a1b2c3d4e"
}
```

Beispiel 2:

```json
{
  "claim": "b7c1d2e3-f4a5-4b6c-8d7e-9f0a1b2c3d4e",
  "menge": "18",
  "anmerkung": "Kürzeste Strecke laut Routenplaner."
}
```

### session.allowance_claim.reject v1

**Angabe zur Entschädigung ablehnen.** Die Verwaltung lehnt die Angabe einer mandatstragenden Person ab; die Person liest die Begründung. Schon entschieden: 409 schon-entschieden. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance_claim.reject/v1.json`](../mandari/hub/contracts/schemas/session.allowance_claim.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `claim` | ja | Zeichenkette (uuid) | Kennung der Angabe. |
| `anmerkung` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Warum die Angabe nicht übernommen wird. |

Beispiel 1:

```json
{
  "claim": "b7c1d2e3-f4a5-4b6c-8d7e-9f0a1b2c3d4e",
  "anmerkung": "Der Beleg ist nicht lesbar."
}
```

### session.allowance_claim.submit v1

**Angabe zur Entschädigung einreichen.** Eine mandatstragende Person reicht Kilometer, Stunden oder einen Beleg ein, zu einer Sitzung, an der sie teilgenommen hat, zu einer Fraktionssitzung oder zu einem anderen Tag. Möglich sind die Arten, für die die Verwaltung eine Entschädigungsregel hat, bis zu ein Jahr zurück. Die Verwaltung übernimmt die Angabe als Posten oder lehnt sie mit Begründung ab. Zu Anlass und Art liegt schon eine offene Angabe vor: 409 schon-eingereicht. Berechtigt ist nur das Konto, das mit der Person verknüpft ist, sonst 403. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance_claim.submit/v1.json`](../mandari/hub/contracts/schemas/session.allowance_claim.submit/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `art` | ja | Code: `fahrtkosten_km`, `fahrtkosten_beleg`, `verdienstausfall`, `haushaltsfuehrung`, `betreuung`, `auslage` | Kilometer (fahrtkosten_km), Stunden (verdienstausfall, haushaltsfuehrung) oder Betrag mit Beleg (fahrtkosten_beleg, betreuung, auslage). |
| `meeting` | nein | Zeichenkette (uuid) | Gremiensitzung, an der die Person teilgenommen hat. |
| `faction_meeting` | nein | Zeichenkette (uuid) | Fraktionssitzung, an der die Person teilgenommen hat. |
| `datum` | nein | Zeichenkette (date) | Tag ohne Sitzung; dann mit Beschreibung. |
| `menge` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Kilometer hin und zurück oder Stunden, etwa 24 oder 3,5. |
| `betrag` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Euro laut Beleg, etwa 7,40. |
| `beschreibung` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Worum es geht, etwa „Fahrkarte hin und zurück“. Nötig bei Auslagen und Tagen ohne Sitzung. |
| `upload` | nein, Inhalt | Objekt | Name, Größe in Bytes und SHA-256 (hexadezimal) der Datei. Die Datei selbst geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data. PDF, PNG oder JPEG bis 10 MB. Nötig, wenn die Art einen Betrag verlangt. |
| `upload.name` | ja | Zeichenkette (höchstens 255 Zeichen) |  |
| `upload.size` | ja | Ganzzahl (0 bis …) |  |
| `upload.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |

Beispiel 1:

```json
{
  "art": "fahrtkosten_km",
  "meeting": "6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c",
  "menge": "24"
}
```

Beispiel 2:

```json
{
  "art": "auslage",
  "datum": "2026-12-03",
  "betrag": "18,90",
  "beschreibung": "Kopien für die Bürgersprechstunde",
  "upload": {
    "name": "quittung.pdf",
    "size": 48213,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
  }
}
```

### session.allowance_claim.withdraw v1

**Angabe zur Entschädigung zurückziehen.** Die Person zieht eine eigene Angabe zurück, über die noch nicht entschieden ist. Angabe und Beleg werden gelöscht. Schon entschieden: 409 schon-entschieden. Berechtigt ist nur das Konto, das mit der Person verknüpft ist, sonst 403. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance_claim.withdraw/v1.json`](../mandari/hub/contracts/schemas/session.allowance_claim.withdraw/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `claim` | ja | Zeichenkette (uuid) | Kennung der Angabe. |

Beispiel 1:

```json
{
  "claim": "b7c1d2e3-f4a5-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### session.allowance_profile.save v1

**Entschädigungsprofil speichern.** Die Verwaltung pflegt die Angaben einer Person für ihre Entschädigung; nur übergebene Felder ändern sich. Alle Angaben liegen mit dem Schlüssel der Person verschlüsselt. Ändert sich das Konto des Arbeitgebers, verfallen Genehmigungen offener Posten an ihn. Nur die Person selbst sendet den Befehl, keine Anwendung. Ungültige IBAN oder BIC: 422 unzulaessig. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.allowance_profile.save/v1.json`](../mandari/hub/contracts/schemas/session.allowance_profile.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person. |
| `personengruppe` | nein | Code: ``, `ratsmitglied`, `sachkundig_buerger`, `sachkundig_einwohner`, `bezirksvertretung`, `hinzugewaehlt`, `beirat`, `sonstige` | Festgelegte Personengruppe; leer, um sie aus den Mitgliedschaften abzuleiten. |
| `kreditornummer` | nein, Inhalt | Zeichenkette (höchstens 40 Zeichen) | Nummer der Person im Finanzverfahren. |
| `verdienstausfall` | nein | Code: ``, `regel`, `nachweis`, `selbststaendig`, `arbeitgeber` | regel (Regelsatz ohne Nachweis), nachweis (eigener Satz mit Nachweis), selbststaendig (Pauschale je Stunde), arbeitgeber (Erstattung an den Arbeitgeber) oder leer. |
| `stundensatz` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Nachgewiesener Verdienstausfall bzw. Satz des Arbeitgebers je Stunde in Euro. |
| `nachweis_gueltig_bis` | nein | Zeichenkette oder null (date) | Letzter Tag, für den Bescheinigung oder Erklärung gelten; leer ohne Nachweis. |
| `haushaltsfuehrung` | nein | Wahrheitswert | Die Person führt einen Haushalt (Entschädigung nach Satzung). |
| `arbeitgeber_name` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name des Arbeitgebers als Zahlungsempfänger. |
| `arbeitgeber_iban` | nein, Inhalt | Zeichenkette (höchstens 42 Zeichen) | Mit Prüfziffer. |
| `arbeitgeber_bic` | nein, Inhalt | Zeichenkette (höchstens 11 Zeichen) | 8 oder 11 Zeichen. |
| `entfernung_km` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Kilometer zum Sitzungsort, einfache Strecke. |
| `verkehrsmittel` | nein | Code: ``, `kfz`, `oepnv`, `fahrrad` | kfz, oepnv, fahrrad oder leer. |

Beispiel 1:

```json
{
  "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968",
  "personengruppe": "sachkundig_buerger",
  "verdienstausfall": "regel",
  "entfernung_km": "12,5",
  "verkehrsmittel": "kfz"
}
```

### session.allowance_rate.delete v1

**Entschädigungssatz löschen.** Die Verwaltung löscht einen Satz; danach gilt der Standardsatz des Gremiums. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance_rate.delete/v1.json`](../mandari/hub/contracts/schemas/session.allowance_rate.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `allowance_rate` | ja | Zeichenkette (uuid) | Kennung des Entschädigungssatzes. |

Beispiel 1:

```json
{
  "allowance_rate": "1b2c3d4e-5f6a-4b7c-9d8e-0f1a2b3c4d5e"
}
```

### session.allowance_rate.save v1

**Entschädigungssatz setzen.** Die Verwaltung legt den Satz für ein Gremium und eine Funktion fest (0,00 bis 999.999,99 €); ein vorhandener Satz ändert sich. Ungültige Beträge, Konten oder doppelte Namen ergeben 422 unzulaessig mit einem ganzen Satz in detail. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance_rate.save/v1.json`](../mandari/hub/contracts/schemas/session.allowance_rate.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `organization` | ja | Zeichenkette (uuid) | Kennung des Gremiums. |
| `role` | nein | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Funktion, für die der Satz gilt, etwa member oder chair. |
| `amount` | ja | Zeichenkette (höchstens 20 Zeichen) | Betrag in Euro wie auf der Seite, etwa 12,50 oder 12.50; höchstens zwei Nachkommastellen. |

Beispiel 1:

```json
{
  "organization": "6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c",
  "role": "member",
  "amount": "25,00"
}
```

### session.allowance_rule.delete v1

**Entschädigungsregel löschen.** Die Verwaltung löscht eine Regel, nach der noch nicht abgerechnet wurde; sonst 409 regel-in-gebrauch (dann „gültig bis“ setzen). Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance_rule.delete/v1.json`](../mandari/hub/contracts/schemas/session.allowance_rule.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `rule` | ja | Zeichenkette (uuid) | Kennung der Regel. |

Beispiel 1:

```json
{
  "rule": "6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c"
}
```

### session.allowance_rule.save v1

**Entschädigungsregel speichern.** Die Verwaltung legt eine Regel nach Hauptsatzung und Landesrecht an oder ändert sie: Postenart, Betrag oder Satz, für wen und welchen Anlass sie gilt, Grenzen, Nachweis, Steuer und Gültigkeit. Gelten mehrere Regeln, zählt die genaueste. Wurde nach der Regel schon abgerechnet, ist nur noch „gültig bis“ änderbar (sonst 409 regel-in-gebrauch). Ungültige Angaben ergeben 422 unzulaessig. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.allowance_rule.save/v1.json`](../mandari/hub/contracts/schemas/session.allowance_rule.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `rule` | nein | Zeichenkette (uuid) | Kennung einer vorhandenen Regel zum Ändern; ohne Angabe entsteht eine neue. |
| `art` | ja | Code: `sitzungsgeld`, `wegepauschale`, `fahrtkosten_km`, `fahrtkosten_beleg`, `verdienstausfall_regel`, `verdienstausfall_nachweis`, `verdienstausfall_selbststaendig`, `arbeitgeber_erstattung`, `haushaltsfuehrung`, `betreuung`, `auslage` | Art der Posten, für die die Regel gilt. |
| `personengruppe` | nein | Code: ``, `ratsmitglied`, `sachkundig_buerger`, `sachkundig_einwohner`, `bezirksvertretung`, `hinzugewaehlt`, `beirat`, `sonstige` | Nur für diese Personengruppe; leer für alle. |
| `anlass` | nein | Code: ``, `gremium`, `fraktion` | gremium (Gremiensitzung), fraktion (Fraktionssitzung) oder leer für beide. |
| `gremiumsart` | nein | Code: ``, `committee`, `council`, `local_council`, `faction`, `group`, `advisory`, `youth_council`, `commission`, `department`, `other` | Nur für Sitzungen dieser Gremiumsart; leer für alle. |
| `organization` | nein | Zeichenkette (uuid) | Nur für Sitzungen dieses Gremiums bzw. dieser Fraktion. |
| `betrag` | ja | Zeichenkette (höchstens 20 Zeichen) | Euro je Sitzung, je Kilometer oder je Stunde, je nach Postenart, etwa 25,00; bei Verdienstausfall nach eigenem Satz der Höchstsatz je Stunde. |
| `hoechstbetrag` | nein | Zeichenkette (höchstens 20 Zeichen) | Euro; leer ohne Grenze. |
| `hoechststunden_tag` | nein | Zeichenkette (höchstens 20 Zeichen) | Für Posten mit Stunden, über alle Sitzungen eines Tages; leer ohne Grenze. |
| `zuschlag_stunden` | nein | Zeichenkette (höchstens 20 Zeichen) | Stunden, die zur Dauer der Sitzung hinzukommen, etwa 1,0. |
| `zeitfenster_von` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, ab der Stunden zählen, etwa 08:00. |
| `zeitfenster_bis` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, bis zu der Stunden zählen, etwa 19:00. |
| `nur_werktags` | nein | Wahrheitswert | Stunden nur montags bis freitags. |
| `hoechstzahl_tag` | nein | Ganzzahl (1 bis 366) | Posten dieser Art je Person und Tag. |
| `hoechstzahl_jahr` | nein | Ganzzahl (1 bis 366) | Posten dieser Art je Person und Jahr, etwa für Fraktionssitzungen. |
| `nachweis` | nein | Code: `keiner`, `angabe`, `beleg`, `bescheinigung`, `erklaerung` | Was die Person vorlegen muss; ohne Nachweis wird ein Posten nicht genehmigt. |
| `steuer` | nein | Code: `aufwand`, `steuerfrei`, `steuerpflichtig`, `arbeitgeber` | Steuerliche Einordnung für Jahresübersicht und Finanzverfahren. |
| `gueltig_ab` | ja | Zeichenkette (date) | Erster Tag, an dem die Regel gilt. |
| `gueltig_bis` | nein | Zeichenkette (date) | Letzter Tag; leer ohne Ende. |

Beispiel 1:

```json
{
  "art": "sitzungsgeld",
  "personengruppe": "sachkundig_buerger",
  "anlass": "fraktion",
  "betrag": "25,00",
  "hoechstzahl_jahr": 20,
  "steuer": "aufwand",
  "gueltig_ab": "2027-01-01"
}
```

Beispiel 2:

```json
{
  "art": "verdienstausfall_regel",
  "betrag": "11,00",
  "zuschlag_stunden": "1,0",
  "zeitfenster_von": "08:00",
  "zeitfenster_bis": "19:00",
  "nur_werktags": true,
  "hoechststunden_tag": "8",
  "steuer": "steuerpflichtig",
  "gueltig_ab": "2027-01-01"
}
```

### session.api_token.create v1

**Einreichungs-Zugang anlegen.** Die Verwaltung stellt einer Fraktion einen Zugang aus, mit dem sie Anträge einreicht und auf Wunsch öffentliche Sitzungen und Vorlagen liest. Das Token erzeugt der Aufrufer (64 hexadezimale Zeichen aus einem sicheren Zufallsgenerator) und gibt es der Fraktion; gespeichert wird nur sein SHA-256-Hash, die Quittung nennt es nie. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.api_token.create/v1.json`](../mandari/hub/contracts/schemas/session.api_token.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 100 Zeichen) | Name des Zugangs, z. B. der Name der Fraktion. |
| `description` | nein | Zeichenkette (höchstens 2000 Zeichen) | Wofür der Zugang gedacht ist. |
| `can_read_meetings` | nein | Wahrheitswert | Der Zugang liest öffentliche Sitzungsdaten, nie Nichtöffentliches. |
| `can_read_papers` | nein | Wahrheitswert | Der Zugang liest öffentliche Vorlagen, nie Nichtöffentliches. |
| `expires_on` | nein | Zeichenkette (date) | Letzter Tag, an dem der Zugang gilt (bis 23:59 Uhr); ohne Angabe ohne Ablauf. |
| `token` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | Das Token des Zugangs, 64 hexadezimale Zeichen in Kleinbuchstaben. |

Beispiel 1:

```json
{
  "name": "Fraktion Beispiel",
  "can_read_meetings": true,
  "can_read_papers": false,
  "expires_on": "2027-12-31",
  "token": "4f8c2a9e1b7d3f6a0c5e8b2d9f1a4c7e3b6d0f9a2c5e8b1d4f7a0c3e6b9d2f5a"
}
```

### session.api_token.renew v1

**Einreichungs-Zugang erneuern.** Die Verwaltung erneuert einen Einreichungs-Zugang: Derselbe Zugang bekommt ein neues Token, das bisherige gilt sofort nicht mehr. Einreichungen, die mit dem Zugang eingingen, bleiben ihm zugeordnet; die Fraktion liest ihren Rückmeldestand nach dem Wechsel weiter, auch aus einer anderen mandari-Installation (Issue #542). Das Token erzeugt der Aufrufer (64 hexadezimale Zeichen aus einem sicheren Zufallsgenerator); gespeichert wird nur sein SHA-256-Hash, die Quittung nennt es nie. Ein zurückgezogener Zugang lässt sich nicht erneuern (409). Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.api_token.renew/v1.json`](../mandari/hub/contracts/schemas/session.api_token.renew/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `api_token` | ja | Zeichenkette (uuid) | Kennung des Zugangs. |
| `token` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | Das neue Token des Zugangs, 64 hexadezimale Zeichen in Kleinbuchstaben. |

Beispiel 1:

```json
{
  "api_token": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d",
  "token": "4f8c2a9e1b7d3f6a0c5e8b2d9f1a4c7e3b6d0f9a2c5e8b1d4f7a0c3e6b9d2f5a"
}
```

### session.api_token.revoke v1

**Einreichungs-Zugang zurückziehen.** Die Verwaltung zieht einen Einreichungs-Zugang zurück; Einreichungen damit sind danach nicht mehr möglich. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.api_token.revoke/v1.json`](../mandari/hub/contracts/schemas/session.api_token.revoke/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `api_token` | ja | Zeichenkette (uuid) | Kennung des Zugangs. |

Beispiel 1:

```json
{
  "api_token": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### session.application.answer v1

**Antrag beantworten.** Die Verwaltung erteilt die Antwort auf einen Antrag oder eine Anfrage, als Text, als Dokument oder beides. Damit ist die Bearbeitung beendet: Der Status ist „Beantwortet“, offene Anforderungen und der Zwischenstand enden. Eine erteilte Antwort lässt sich mit demselben Befehl berichtigen; ein neues Dokument wird eine neue Fassung. Nicht möglich nach Umwandlung, Ablehnung oder Rücknahme (409). Steuern darf, wer das Recht „Anträge bearbeiten“ hat oder dem federführenden Amt zugeordnet ist; Vertretungen im Umfang „Arbeitsvorrat“ zählen mit. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Antrags ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.application.answer/v1.json`](../mandari/hub/contracts/schemas/session.application.answer/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Zeichenkette (uuid) | Kennung des Antrags. |
| `text` | nein, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Text der Antwort; die Einreichenden sehen ihn. |
| `answered_on` | nein | Zeichenkette (date) | Tag der Antwort zwischen Eingang und heute; ohne Angabe heute. |
| `upload` | nein, Inhalt | Objekt | Name, Größe in Bytes und SHA-256 (hexadezimal) der Datei. Die Datei selbst geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ohne Datei 422. Geprüft werden Größe und Hash, Dateityp, Höchstgröße und Virenscan. |
| `upload.name` | ja | Zeichenkette (höchstens 255 Zeichen) |  |
| `upload.size` | ja | Ganzzahl (0 bis …) |  |
| `upload.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |

Beispiel 1:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "text": "Die Beleuchtung wird im zweiten Quartal erneuert.",
  "answered_on": "2027-02-24"
}
```

Beispiel 2:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "upload": {
    "name": "Antwort_A-2027-0012.pdf",
    "size": 48213,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
  }
}
```

### session.application.convert v1

**Antrag in eine Vorlage umwandeln.** Die Verwaltung wandelt einen Antrag oder eine Anfrage in eine Vorlage um. Die Vorlage entsteht öffentlich im Entwurf und durchläuft Mitzeichnung, Prüfung und Freigabe; ihre Nummer vergibt der Nummernkreis. Sie übernimmt Begründung, Beschlussvorschlag und finanzielle Auswirkungen, die Anhänge des Antrags hängen nichtöffentlich an ihr. Der Antrag wechselt auf „In Vorlage umgewandelt“. Die Quittung nennt die Kennung der Vorlage; ein schon umgewandelter Antrag liefert seine Vorlage mit angelegt false. Abgelehnte und zurückgezogene Anträge werden nicht umgewandelt, und ohne Nummer aus dem Nummernkreis entsteht keine Vorlage (409). Ein federführendes Gremium, das es im Mandanten nicht gibt, ergibt 422 mit der Art unzulaessig. Rechte im Mandanten: Anträge bearbeiten und Vorlagen anlegen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.application.convert/v1.json`](../mandari/hub/contracts/schemas/session.application.convert/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Zeichenkette (uuid) | Kennung des Antrags (aus der Quittung von submission.submit). |
| `name` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Titel der neuen Vorlage; ohne Angabe der Titel des Antrags. |
| `paper_type` | nein | Code: `proposal`, `report`, `motion`, `inquiry`, `major_inquiry`, `answer`, `recommendation`, `amendment`, `resolution`, `bylaw`, `budget`, `other` | Vorlagenart, sie bestimmt den Nummernkreis; ohne Angabe nach der Antragsart (Anfrage, Änderungsantrag, Resolution, sonst Antrag). |
| `main_organization` | nein | Zeichenkette (uuid) | Kennung eines Gremiums des Mandanten, das die Vorlage federführend berät. |

Beispiel 1:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d"
}
```

Beispiel 2:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "name": "Sitzbänke in der Innenstadt",
  "paper_type": "motion",
  "main_organization": "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e"
}
```

### session.application.process v1

**Antrag bearbeiten.** Die Verwaltung bearbeitet einen eingereichten Antrag oder eine Anfrage: Status, zuständiges Gremium, federführendes Amt, Antwortfrist und interne Bearbeitungsnotizen. Nur die genannten Felder ändern sich; target_organization mit null hebt die Zuordnung auf. „In Vorlage umgewandelt“ setzt nur die Umwandlung (session.application.convert), und ein umgewandelter Antrag bleibt dabei, solange seine Vorlage besteht; „Beantwortet“ setzt nur die Antwort (session.application.answer); sonst kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Mit dem Status „Eingegangen“ hält Session Eingangszeit und bearbeitende Person fest; ein federführendes Amt nimmt einen eingereichten Antrag zugleich an und bekommt eine E-Mail. Die einreichende Organisation erfährt Statuswechsel, nie die Bearbeitungsnotizen. Recht im Mandanten: Anträge bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.application.process/v1.json`](../mandari/hub/contracts/schemas/session.application.process/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Zeichenkette (uuid) | Kennung des Antrags (aus der Quittung von submission.submit). |
| `status` | nein | Code: `submitted`, `received`, `in_review`, `accepted`, `rejected`, `converted`, `answered`, `withdrawn` | Bearbeitungsstand: submitted (eingereicht), received (eingegangen), in_review (in Prüfung), accepted (angenommen), rejected (abgelehnt), converted (in Vorlage umgewandelt, nur durch die Umwandlung), answered (beantwortet, nur durch die Antwort) oder withdrawn (zurückgezogen). |
| `target_organization` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Gremiums des Mandanten; null hebt die Zuordnung auf. |
| `processing_notes` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Interne Notizen der Verwaltung zur Bearbeitung; leer löscht sie. Die einreichende Organisation sieht sie nie. |
| `lead_department` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Amts des Mandanten; null hebt die Federführung auf. |
| `origin_organization` | nein | Zeichenkette oder null (uuid) | Kennung des Gremiums, von dem der Antrag kommt (etwa ein Ortsrat); null hebt die Angabe auf. Eine Antwortfrist aus einer Regel richtet sich danach neu. |
| `response_due` | nein | Zeichenkette oder null (date) | Abweichende Antwortfrist für diesen Antrag; null setzt die Frist nach den Regeln des Mandanten. |
| `expected_on` | nein | Zeichenkette oder null (date) | Voraussichtlicher Tag der Antwort, frühestens heute; null nimmt ihn zurück. |

Beispiel 1:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "status": "received"
}
```

Beispiel 2:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "status": "in_review",
  "target_organization": "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "processing_notes": "Rücksprache mit dem Fachamt."
}
```

Beispiel 3:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "target_organization": null
}
```

Beispiel 4:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "lead_department": "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "response_due": "2027-03-10"
}
```

### session.application_progress.delete v1

**Zwischenstand zurücknehmen.** Eine Meldung zum Bearbeitungsstand wird gelöscht, etwa wenn sie versehentlich Internes nennt. War sie die geltende, gilt wieder die davor. Steuern darf, wer das Recht „Anträge bearbeiten“ hat oder dem federführenden Amt zugeordnet ist; Vertretungen im Umfang „Arbeitsvorrat“ zählen mit. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.application_progress.delete/v1.json`](../mandari/hub/contracts/schemas/session.application_progress.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `progress` | ja | Zeichenkette (uuid) | Kennung der Meldung (aus der Quittung von session.application_progress.report). |

Beispiel 1:

```json
{
  "progress": "3d4e5f6a-7b8c-4d9e-8f1a-2b3c4d5e6f7a"
}
```

### session.application_progress.report v1

**Zwischenstand melden.** Zwischenstand eines Antrags für die Einreichenden: eine kurze Meldung und der Grund, warum der Vorgang wartet. Die jüngste Meldung gilt, frühere bleiben im Verlauf. Melden darf, wer den Vorgang steuert, und jedes Amt, das gerade an der Reihe ist; den voraussichtlichen Termin setzt nur, wer steuert. Steuern darf, wer das Recht „Anträge bearbeiten“ hat oder dem federführenden Amt zugeordnet ist; Vertretungen im Umfang „Arbeitsvorrat“ zählen mit. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Antrags ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.application_progress.report/v1.json`](../mandari/hub/contracts/schemas/session.application_progress.report/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Zeichenkette (uuid) | Kennung des Antrags. |
| `message` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Was gerade geklärt wird und wie es weitergeht. Die Einreichenden dürfen den Text sehen; keine Namen von Beschäftigten. |
| `waiting_reason` | nein | Code: `department`, `external`, `site_visit`, `budget`, `legal`, `coordination`, `other` | Warum der Vorgang wartet: Beteiligung eines weiteren Amts (department), Antwort einer externen Stelle (external), Prüfung vor Ort (site_visit), Haushalt und Finanzierung (budget), Rechtsprüfung (legal), Abstimmung im Dezernat (coordination) oder Sonstiges (other). |
| `expected_on` | nein | Zeichenkette oder null (date) | Voraussichtlicher Tag der Antwort, frühestens heute; null nimmt ihn zurück. Ohne Angabe bleibt er, wie er ist. |

Beispiel 1:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "message": "Das Tiefbauamt prüft die Verkehrszählung aus dem Herbst.",
  "waiting_reason": "site_visit",
  "expected_on": "2027-03-05"
}
```

Beispiel 2:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "expected_on": null
}
```

### session.application_station.cancel v1

**Anforderung zurückziehen.** Eine offene Anforderung einer Stellungnahme wird zurückgezogen; danach ist die nächste Station an der Reihe. Steuern darf, wer das Recht „Anträge bearbeiten“ hat oder dem federführenden Amt zugeordnet ist; Vertretungen im Umfang „Arbeitsvorrat“ zählen mit. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Antrags ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.application_station.cancel/v1.json`](../mandari/hub/contracts/schemas/session.application_station.cancel/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `station` | ja | Zeichenkette (uuid) | Kennung der offenen Station. |

Beispiel 1:

```json
{
  "station": "3d4e5f6a-7b8c-4d9e-8f1a-2b3c4d5e6f7a"
}
```

### session.application_station.complete v1

**Stellungnahme abgeben.** Ein beteiligtes Amt gibt seine Stellungnahme ab: opinion ist intern, result ist der Satz, den die Einreichenden sehen dürfen. Danach ist die nächste Station an der Reihe. Zuständig ist, wer dem Amt der Station zugeordnet ist (auch in Vertretung), dazu wer den Vorgang steuert. Steuern darf, wer das Recht „Anträge bearbeiten“ hat oder dem federführenden Amt zugeordnet ist; Vertretungen im Umfang „Arbeitsvorrat“ zählen mit. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Antrags ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.application_station.complete/v1.json`](../mandari/hub/contracts/schemas/session.application_station.complete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `station` | ja | Zeichenkette (uuid) | Kennung der Station (aus der Quittung von session.application_station.request). |
| `opinion` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Nur für die Verwaltung; die einreichende Organisation sieht sie nie. |
| `result` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Kurzes Ergebnis, das die Einreichenden sehen dürfen, ohne Namen von Beschäftigten. |

Beispiel 1:

```json
{
  "station": "3d4e5f6a-7b8c-4d9e-8f1a-2b3c4d5e6f7a",
  "opinion": "Mittel stehen im Produkt 541 bereit, Deckung über die Unterhaltung.",
  "result": "Die Finanzierung ist im laufenden Haushalt möglich."
}
```

### session.application_station.request v1

**Stellungnahme anfordern.** Ein oder mehrere Ämter werden an einem Antrag beteiligt; sie arbeiten gleichzeitig. Ohne after_open sind sie sofort an der Reihe, mit after_open erst, wenn alle offenen Stationen erledigt sind. Die Ämter bekommen eine E-Mail, sobald sie an der Reihe sind. Ein eingegangener Antrag steht danach auf „In Prüfung“. Steuern darf, wer das Recht „Anträge bearbeiten“ hat oder dem federführenden Amt zugeordnet ist; Vertretungen im Umfang „Arbeitsvorrat“ zählen mit. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Antrags ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.application_station.request/v1.json`](../mandari/hub/contracts/schemas/session.application_station.request/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Zeichenkette (uuid) | Kennung des Antrags. |
| `departments` | ja | Liste aus Zeichenkette (uuid) (1 bis 20 Einträge) | Kennungen aktiver Ämter des Mandanten, nicht das federführende. |
| `after_open` | nein | Wahrheitswert | Die Ämter warten, bis alle offenen Stationen erledigt sind. |
| `question` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Interne Frage oder Auftrag; die einreichende Organisation sieht sie nie. |
| `due_on` | nein | Zeichenkette oder null (date) | Interne Frist, frühestens heute. |

Beispiel 1:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "departments": [
    "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
    "2c3d4e5f-6a7b-4c8d-9e0f-1a2b3c4d5e6f"
  ],
  "question": "Reichen die Haushaltsmittel im laufenden Jahr?",
  "due_on": "2027-02-12"
}
```

Beispiel 2:

```json
{
  "application": "6a7b8c9d-0e1f-4a2b-9c3d-4e5f6a7b8c9d",
  "departments": [
    "1b2c3d4e-5f6a-4b7c-8d9e-0f1a2b3c4d5e"
  ],
  "after_open": true
}
```

### session.attendance.add v1

**Person zur Anwesenheit ergänzen.** Gast oder Verwaltung kommt anwesend und ohne Stimmrecht auf die Liste; in digitalen Sitzungen zugeschaltet. Steht die Person schon darauf, ändert sich nichts (neu: false). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht; nach genehmigter Niederschrift 409. Recht im Mandanten: Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance.add/v1.json`](../mandari/hub/contracts/schemas/session.attendance.add/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `person` | ja | Zeichenkette (uuid) | Kennung einer aktiven Person im Mandanten. |
| `role` | nein | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Funktion in der Sitzung, etwa guest oder administration. |

Beispiel 1:

```json
{
  "meeting": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "person": "6c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f",
  "role": "guest"
}
```

### session.attendance.change v1

**Anwesenheit wechseln.** Anwesenheitswechsel mit der Uhrzeit des Cockpits: present (anwesend), arrive (kommt verspätet), leave (geht vorzeitig), return (kommt zurück, die Abwesenheit steht als Zeitraum im Teilnahmevermerk) oder absent (abwesend). Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance.change/v1.json`](../mandari/hub/contracts/schemas/session.attendance.change/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `attendance` | ja | Zeichenkette (uuid) | Kennung der Zeile der Anwesenheitsliste. |
| `change` | ja | Code: `present`, `arrive`, `leave`, `return`, `absent` | present, arrive, leave, return oder absent. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "attendance": "9f8e7d6c-5b4a-4392-8a1f-2e3d4c5b6a79",
  "change": "arrive"
}
```

### session.attendance.generate v1

**Anwesenheitsliste erzeugen.** Die Liste wird aus der Besetzung zum Sitzungsdatum vorbefüllt; vorhandene Zeilen bleiben. Die Quittung nennt die Zahl der neuen Zeilen und ob es eine Besetzung gibt. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht; nach genehmigter Niederschrift 409. Recht im Mandanten: Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance.generate/v1.json`](../mandari/hub/contracts/schemas/session.attendance.generate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e"
}
```

### session.attendance.remove v1

**Anwesenheitszeile entfernen.** Eine Zeile verschwindet, etwa ein versehentlich ergänzter Gast. Hängt geprüftes oder überwiesenes Sitzungsgeld daran, 409. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht; nach genehmigter Niederschrift 409. Recht im Mandanten: Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance.remove/v1.json`](../mandari/hub/contracts/schemas/session.attendance.remove/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `attendance` | ja | Zeichenkette (uuid) | Kennung der Anwesenheitszeile. |

Beispiel 1:

```json
{
  "attendance": "4d5e6f7a-8b9c-4d0e-9f1a-2b3c4d5e6f7a"
}
```

### session.attendance.update v1

**Anwesenheit erfassen.** Der Sitzungsdienst erfasst eine Zeile der Anwesenheitsliste: Status, Teilnahmeart, Ankunft, Abgang und Notiz. Zugeschaltet nur in hybriden und digitalen Sitzungen (sonst 422 unzulaessig). Eine Zu- oder Absage hält Zeitpunkt und Herkunft Sitzungsdienst fest; eine Zusage hebt einen Vertretungswunsch samt Grund auf und entlastet eine schon angefragte Stellvertretung. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nach genehmigter Niederschrift 409. Recht im Mandanten: Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance.update/v1.json`](../mandari/hub/contracts/schemas/session.attendance.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `attendance` | ja | Zeichenkette (uuid) | Kennung der Zeile der Anwesenheitsliste. |
| `status` | nein | Code: `invited`, `confirmed`, `declined`, `present`, `absent`, `excused`, `left_early`, `joined_late` | Stand der Person in der Sitzung. |
| `participation_mode` | nein | Code: `in_person`, `remote` | in_person (vor Ort) oder remote (zugeschaltet). |
| `arrival_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Ankunft, HH:MM; null ohne Angabe. |
| `departure_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Abgang, HH:MM; null ohne Angabe. |
| `notes` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Interne Notiz zur Anwesenheit. |

Beispiel 1:

```json
{
  "attendance": "9f8e7d6c-5b4a-4392-8a1f-2e3d4c5b6a79",
  "status": "present",
  "arrival_time": "18:05"
}
```

Beispiel 2:

```json
{
  "attendance": "9f8e7d6c-5b4a-4392-8a1f-2e3d4c5b6a79",
  "status": "confirmed",
  "participation_mode": "remote",
  "arrival_time": null
}
```

### session.attendance_disruption.create v1

**Störung einer zugeschalteten Person vermerken.** Ohne Beginn ab jetzt, sonst mit Beginn und optional Ende (HH:MM). Bis zum Ende zählt die Person nicht zur Beschlussfähigkeit. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht; nach genehmigter Niederschrift 409. Recht im Mandanten: Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance_disruption.create/v1.json`](../mandari/hub/contracts/schemas/session.attendance_disruption.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `attendance` | ja | Zeichenkette (uuid) | Kennung der Anwesenheitszeile (zugeschaltet). |
| `started_at` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Beginn der Störung, HH:MM; ohne Angabe jetzt. |
| `ended_at` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Ende der Störung, HH:MM; ohne Angabe dauert sie an. |
| `cause` | nein | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Ursache der Störung als Code, etwa connection (Verbindung). |
| `note` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Kurzer Vermerk zur Störung. |

Beispiel 1:

```json
{
  "attendance": "4d5e6f7a-8b9c-4d0e-9f1a-2b3c4d5e6f7a"
}
```

Beispiel 2:

```json
{
  "attendance": "4d5e6f7a-8b9c-4d0e-9f1a-2b3c4d5e6f7a",
  "started_at": "18:10",
  "ended_at": "18:25"
}
```

### session.attendance_disruption.delete v1

**Störungsvermerk entfernen.** Der Vermerk verschwindet. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht; nach genehmigter Niederschrift 409. Recht im Mandanten: Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance_disruption.delete/v1.json`](../mandari/hub/contracts/schemas/session.attendance_disruption.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `disruption` | ja | Zeichenkette (uuid) | Kennung des Störungsvermerks. |

Beispiel 1:

```json
{
  "disruption": "8e9f0a1b-2c3d-4e4f-8a5b-6c7d8e9f0a1b"
}
```

### session.attendance_disruption.end v1

**Störung beenden.** Die Störung endet zur genannten Uhrzeit, ohne Angabe jetzt. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht; nach genehmigter Niederschrift 409. Recht im Mandanten: Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance_disruption.end/v1.json`](../mandari/hub/contracts/schemas/session.attendance_disruption.end/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `disruption` | ja | Zeichenkette (uuid) | Kennung des Störungsvermerks. |
| `ended_at` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Ende der Störung, HH:MM; ohne Angabe jetzt. |

Beispiel 1:

```json
{
  "disruption": "8e9f0a1b-2c3d-4e4f-8a5b-6c7d8e9f0a1b"
}
```

### session.attendance_disruption.report v1

**Störung einer zugeschalteten Person vermerken.** Störung ab jetzt mit Ursache, Verantwortungsbereich und internem Vermerk; bis zum Ende zählt die Person nicht zur Beschlussfähigkeit. Nur für Zugeschaltete in hybriden und digitalen Sitzungen. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance_disruption.report/v1.json`](../mandari/hub/contracts/schemas/session.attendance_disruption.report/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `attendance` | ja | Zeichenkette (uuid) | Kennung der Zeile der Anwesenheitsliste. |
| `cause` | nein | Code: `connection`, `audio`, `video`, `other` | connection, audio, video oder other; ohne Angabe connection. |
| `responsibility` | nein | Code: ``, `municipality`, `other` | municipality (Kommune) oder other (außerhalb); leer ohne Feststellung. |
| `note` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Interner Vermerk, etwa „telefonisch gemeldet“. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "attendance": "9f8e7d6c-5b4a-4392-8a1f-2e3d4c5b6a79",
  "cause": "audio",
  "note": "telefonisch gemeldet"
}
```

### session.attendance_disruption.resolve v1

**Störung beenden.** Die Störung endet jetzt. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance_disruption.resolve/v1.json`](../mandari/hub/contracts/schemas/session.attendance_disruption.resolve/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `disruption` | ja | Zeichenkette (uuid) | Kennung des Störungsvermerks. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "disruption": "8e9f0a1b-2c3d-4e4f-8a5b-6c7d8e9f0a1b"
}
```

### session.attendance_disruption.update v1

**Störungsvermerk korrigieren.** Beginn, Ende, Ursache oder Vermerk ändern; ohne Ende dauert die Störung an. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht; nach genehmigter Niederschrift 409. Recht im Mandanten: Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.attendance_disruption.update/v1.json`](../mandari/hub/contracts/schemas/session.attendance_disruption.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `disruption` | ja | Zeichenkette (uuid) | Kennung des Störungsvermerks. |
| `started_at` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Beginn der Störung, HH:MM. |
| `ended_at` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Ende der Störung, HH:MM; ohne Angabe dauert sie an. |
| `cause` | nein | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Ursache der Störung als Code, etwa connection (Verbindung). |
| `note` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Kurzer Vermerk zur Störung. |

Beispiel 1:

```json
{
  "disruption": "8e9f0a1b-2c3d-4e4f-8a5b-6c7d8e9f0a1b",
  "ended_at": "18:40"
}
```

### session.body.create v1

**Körperschaft anlegen.** Die Verwaltung legt eine weitere Körperschaft im Mandanten an, etwa eine Mitgliedsgemeinde, auf Wunsch mit einer Vorlage je Körperschaftstyp (Gremien, Geschäftsordnung und Standard-TOPs). Körperschaft und Vorlage gelten zusammen oder gar nicht; die Quittung nennt die Schritte der Vorlage in data.hinweise. Ohne Kurzkennung bildet sie sich aus Kurzname bzw. Name. Geprüft wird wie im Formular der Seite (Kurzkennung je Mandant, übergeordnete Körperschaft im Mandanten, Schlüssel); Verstöße kommen als 422 unzulaessig mit dem Satz der Seite am Feld. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.body.create/v1.json`](../mandari/hub/contracts/schemas/session.body.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 255 Zeichen) | Name der Körperschaft, etwa Gemeinde Musterdorf. |
| `short_name` | nein | Zeichenkette (höchstens 50 Zeichen) | Kurzname, etwa MD; Wert des Platzhalters {koerperschaft} in Nummernkreisen. |
| `slug` | nein | Zeichenkette (höchstens 100 Zeichen) | Kurzkennung, eindeutig im Mandanten (Buchstaben, Ziffern, Bindestrich, Unterstrich); erscheint in Filteradressen. Leer: aus Kurzname bzw. Name gebildet. |
| `body_type` | nein | Code: ``, `stadt`, `kreisfreie_stadt`, `grosse_selbstaendige_stadt`, `gemeinde`, `einheitsgemeinde`, `selbstaendige_gemeinde`, `samtgemeinde`, `mitgliedsgemeinde`, `kreis`, `region`, `bezirk`, `gemeindeverband`, `regionalverband`, `zweckverband`, `kommunale_gesellschaft`, `sonstige` | Art der Körperschaft; leer, wenn nicht angegeben. |
| `ags` | nein | Zeichenkette (höchstens 8 Zeichen) | 2, 3, 5 oder 8 Ziffern (8 für Gemeinden, 5 für Kreise); leer, wenn nicht angegeben. |
| `rgs` | nein | Zeichenkette (höchstens 12 Zeichen) | 9 oder 12 Ziffern; leer, wenn nicht angegeben. |
| `parent` | nein | Zeichenkette oder null (uuid) | Kennung der übergeordneten Körperschaft im Mandanten, etwa der Samtgemeinde einer Mitgliedsgemeinde; null, wenn keine. |
| `is_active` | nein | Wahrheitswert | Aktiv (Vorgabe) oder deaktiviert. |
| `template` | nein | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Code einer Vorlage je Körperschaftstyp aus den Vorgaben der Installation, etwa ni_mitgliedsgemeinde; fehlt er, ohne Vorlage. |

Beispiel 1:

```json
{
  "name": "Gemeinde Musterdorf",
  "short_name": "MD",
  "body_type": "mitgliedsgemeinde",
  "parent": "2a3b4c5d-6e7f-4a8b-9c0d-1e2f3a4b5c6d",
  "template": "ni_mitgliedsgemeinde"
}
```

### session.body.make_default v1

**Standardkörperschaft festlegen.** Die Verwaltung macht eine Körperschaft zur Standardkörperschaft des Mandanten (Vorgabe beim Anlegen und für ältere Daten). Sie wird dabei aktiv; die bisherige Standardkörperschaft verliert das Kennzeichen. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.body.make_default/v1.json`](../mandari/hub/contracts/schemas/session.body.make_default/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `body` | ja | Zeichenkette (uuid) | Kennung der Körperschaft. |

Beispiel 1:

```json
{
  "body": "6e7f8a9b-0c1d-4e2f-8a3b-4c5d6e7f8a9b"
}
```

### session.body.save_local_rules v1

**Ortsrecht einer Körperschaft speichern.** Die Verwaltung pflegt Hauptsatzung und Geschäftsordnung einer Körperschaft. Der Inhalt ersetzt das Ortsrecht ganz; nicht genannte Regeln gelten als nicht geregelt. Nachweise nur vollständig (Datum und Fundstelle), der Notlagenbeschluss mit Datum und Ablauf, höchstens so lange, wie das Landesrecht erlaubt. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; errors nennt die Felder. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.body.save_local_rules/v1.json`](../mandari/hub/contracts/schemas/session.body.save_local_rules/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `body` | ja | Zeichenkette (uuid) | Kennung der Körperschaft. |
| `remote_per_invitation` | nein | Wahrheitswert | Hauptsatzung: Zuschaltung je Ladung. |
| `remote_public_only` | nein | Wahrheitswert | Hauptsatzung: nur öffentlich. |
| `recording_date` | nein | Zeichenkette oder null (date) | Datum des Nachweises. |
| `recording_reference` | nein | Zeichenkette (höchstens 255 Zeichen) | Fundstelle des Nachweises. |
| `video_public_date` | nein | Zeichenkette oder null (date) | Datum des Nachweises. |
| `video_public_reference` | nein | Zeichenkette (höchstens 255 Zeichen) | Fundstelle des Nachweises. |
| `emergency_date` | nein | Zeichenkette oder null (date) | Datum des Notlagenbeschlusses. |
| `emergency_until` | nein | Zeichenkette oder null (date) | Ablauf des Notlagenbeschlusses. |
| `emergency_reference` | nein | Zeichenkette (höchstens 255 Zeichen) | Fundstelle des Notlagenbeschlusses. |
| `rules_date` | nein | Zeichenkette oder null (date) | Datum der Geschäftsordnung. |
| `rules_reference` | nein | Zeichenkette (höchstens 255 Zeichen) | Fundstelle der Geschäftsordnung. |
| `invitation_days` | nein | Ganzzahl oder null (0 bis 120) | Ganze Tage von 0 bis 120; null ohne Regelung. |
| `invitation_day_kind` | nein | Code: ``, `calendar`, `working` | calendar (Kalendertage) oder working (Arbeitstage); leer ohne Angabe. |
| `deadline_start` | nein | Code: ``, `dispatch`, `provision` | dispatch (Absendung der Ladung) oder provision (Bereitstellung im Ratsinformationssystem); leer ohne Angabe. |
| `urgent_days` | nein | Ganzzahl oder null (0 bis 120) | Ganze Tage von 0 bis 120; null ohne Regelung. |
| `urgent_notice` | nein | Zeichenkette (höchstens 500 Zeichen) | Text des Pflichthinweises. |
| `motion_days` | nein | Ganzzahl oder null (0 bis 120) | Ganze Tage von 0 bis 120; null ohne Regelung. |
| `question_days` | nein | Ganzzahl oder null (0 bis 120) | Ganze Tage von 0 bis 120; null ohne Regelung. |
| `minutes_signers` | nein | Zeichenkette (höchstens 500 Zeichen) | Wer die Niederschrift unterzeichnet. |
| `voting_methods` | nein | Zeichenkette (höchstens 500 Zeichen) | Abstimmungsarten nach der Geschäftsordnung. |
| `committees_public` | nein | Code: ``, `public`, `non_public` | public (öffentlich) oder non_public (nichtöffentlich); leer ohne Angabe. |
| `residents_questions_minutes` | nein | Ganzzahl oder null (0 bis 120) | Minuten von 0 bis 120; null ohne Regelung. |

Beispiel 1:

```json
{
  "body": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "remote_per_invitation": true,
  "rules_date": "2022-03-24",
  "rules_reference": "Amtsblatt 2022 Nr. 3",
  "invitation_days": 7,
  "invitation_day_kind": "calendar"
}
```

Beispiel 2:

```json
{
  "body": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
}
```

### session.body.update v1

**Körperschaft ändern.** Die Verwaltung ändert Angaben einer Körperschaft im Mandanten. Nur die genannten Felder ändern sich; eine leere Kurzkennung lässt die bisherige stehen (Filteradressen gelten weiter). Geprüft wird wie im Formular der Seite (Kurzkennung je Mandant, keine Kreise über die übergeordnete Körperschaft, die Standardkörperschaft bleibt aktiv); Verstöße kommen als 422 unzulaessig mit dem Satz der Seite am Feld. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.body.update/v1.json`](../mandari/hub/contracts/schemas/session.body.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `body` | ja | Zeichenkette (uuid) | Kennung der Körperschaft (aus der Quittung beim Anlegen). |
| `name` | nein | Zeichenkette (höchstens 255 Zeichen) | Name der Körperschaft, etwa Gemeinde Musterdorf. |
| `short_name` | nein | Zeichenkette (höchstens 50 Zeichen) | Kurzname, etwa MD; Wert des Platzhalters {koerperschaft} in Nummernkreisen. |
| `slug` | nein | Zeichenkette (höchstens 100 Zeichen) | Kurzkennung, eindeutig im Mandanten (Buchstaben, Ziffern, Bindestrich, Unterstrich); erscheint in Filteradressen. Leer: bleibt unverändert. |
| `body_type` | nein | Code: ``, `stadt`, `kreisfreie_stadt`, `grosse_selbstaendige_stadt`, `gemeinde`, `einheitsgemeinde`, `selbstaendige_gemeinde`, `samtgemeinde`, `mitgliedsgemeinde`, `kreis`, `region`, `bezirk`, `gemeindeverband`, `regionalverband`, `zweckverband`, `kommunale_gesellschaft`, `sonstige` | Art der Körperschaft; leer, wenn nicht angegeben. |
| `ags` | nein | Zeichenkette (höchstens 8 Zeichen) | 2, 3, 5 oder 8 Ziffern (8 für Gemeinden, 5 für Kreise); leer, wenn nicht angegeben. |
| `rgs` | nein | Zeichenkette (höchstens 12 Zeichen) | 9 oder 12 Ziffern; leer, wenn nicht angegeben. |
| `parent` | nein | Zeichenkette oder null (uuid) | Kennung der übergeordneten Körperschaft im Mandanten; null, wenn keine. |
| `is_active` | nein | Wahrheitswert | Aktiv oder deaktiviert; die Standardkörperschaft bleibt aktiv. |

Beispiel 1:

```json
{
  "body": "6e7f8a9b-0c1d-4e2f-8a3b-4c5d6e7f8a9b",
  "short_name": "MDF",
  "is_active": true
}
```

### session.circular_resolution.close v1

**Umlauf abschließen.** Der Sitzungsdienst stellt das Ergebnis eines offenen Umlaufs fest (angenommen, abgelehnt) oder bricht ihn ab. Die Quittung nennt Ergebnis und Auszählung. Recht im Mandanten: Sitzungen bearbeiten, für nichtöffentliche Umläufe dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.circular_resolution.close/v1.json`](../mandari/hub/contracts/schemas/session.circular_resolution.close/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `circular` | ja | Zeichenkette (uuid) | Kennung des Umlaufbeschlusses (aus der Quittung beim Anlegen). |
| `result` | ja | Code: `adopted`, `rejected`, `cancelled` | Angenommen, abgelehnt oder abgebrochen. |
| `result_note` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Vermerk zum Ergebnis. |

Beispiel 1:

```json
{
  "circular": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "result": "adopted"
}
```

Beispiel 2:

```json
{
  "circular": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "result": "cancelled",
  "result_note": "Vorlage zurückgezogen."
}
```

### session.circular_resolution.create v1

**Umlaufbeschluss starten.** Der Sitzungsdienst startet einen Umlaufbeschluss (schriftliches Verfahren ohne Sitzung) mit Gremium, Betreff, Beschlussvorschlag und Rückmeldefrist; diese vier sind nötig. Ein Umlauf zu einer nichtöffentlichen Vorlage ist selbst nichtöffentlich. Die Quittung nennt Kennung und Umlauf-Nummer. Verstößt der Inhalt gegen eine fachliche Regel (Angaben fehlen, Vorlage), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Sitzungen bearbeiten, für nichtöffentliche Vorlagen dazu nichtöffentliche Vorlagen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.circular_resolution.create/v1.json`](../mandari/hub/contracts/schemas/session.circular_resolution.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `organization` | nein | Zeichenkette (uuid) | Kennung eines aktiven Gremiums (keine Verwaltungseinheit). |
| `title` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff des Umlaufs. |
| `resolution_text` | ja, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Text, über den die Mitglieder abstimmen. |
| `deadline` | nein | Zeichenkette (date) | Letzter Tag für Rückläufe. |
| `paper` | nein | Zeichenkette (uuid) | Kennung einer Vorlage, auf die sich der Umlauf bezieht. |
| `is_public` | nein | Wahrheitswert | Öffentlicher Umlauf; ohne Angabe nichtöffentlich. |

Beispiel 1:

```json
{
  "organization": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "title": "Zuschuss Sportverein",
  "resolution_text": "Der Ausschuss bewilligt den Zuschuss.",
  "deadline": "2026-12-15",
  "is_public": true
}
```

### session.circular_vote.record v1

**Rücklauf erfassen.** Der Sitzungsdienst erfasst oder korrigiert den Rücklauf eines stimmberechtigten Mitglieds zu einem offenen Umlauf. Person und Stimme sind nötig, ohne Eingangsdatum gilt heute. Verstößt der Inhalt gegen eine fachliche Regel (Person ohne Stimmrecht im Gremium), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Sitzungen bearbeiten, für nichtöffentliche Umläufe dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.circular_vote.record/v1.json`](../mandari/hub/contracts/schemas/session.circular_vote.record/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `circular` | ja | Zeichenkette (uuid) | Kennung des Umlaufbeschlusses (aus der Quittung beim Anlegen). |
| `person` | nein | Zeichenkette (uuid) | Kennung der Person, stimmberechtigtes Mitglied des Gremiums. |
| `vote` | nein | Code: `yes`, `no`, `abstain` | Ja, Nein oder Enthaltung. |
| `received_at` | nein | Zeichenkette (date) | Tag, an dem der Rücklauf eingegangen ist. |

Beispiel 1:

```json
{
  "circular": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "person": "7c2e1a9b-3d4f-4e5a-9b6c-1d2e3f4a5b6c",
  "vote": "yes",
  "received_at": "2026-12-01"
}
```

### session.confidential_access.recover v1

**Zugang zu einer vertraulichen Unterlage wiederherstellen.** Kommt niemand mehr an eine vertrauliche Unterlage, nimmt die Administration eine andere Person in den Kreis auf, ohne den Inhalt selbst zu sehen. Sich selbst aufzunehmen geht nicht (422); ist die Unterlage nicht vertraulich, 409. Mit Grund im Prüfprotokoll. Vorher bestätigt sich die Person; nie eine Anwendung in ihrem Namen. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.confidential_access.recover/v1.json`](../mandari/hub/contracts/schemas/session.confidential_access.recover/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `target_type` | ja | Code: `paper`, `agenda_item`, `file` | Vorlage, Tagesordnungspunkt oder Anlage. |
| `target` | ja | Zeichenkette (uuid) | Kennung der vertraulichen Vorlage, des TOP oder der Anlage. |
| `user` | ja | Zeichenkette (uuid) | Kennung des Benutzers, der in den Kreis kommt. |
| `reason` | ja, Inhalt | Zeichenkette (höchstens 300 Zeichen) | Warum der Zugang nötig ist; steht im Prüfprotokoll. |

Beispiel 1:

```json
{
  "target_type": "paper",
  "target": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "user": "9d0e1f2a-3b4c-4d5e-8f6a-7b8c9d0e1f2a",
  "reason": "Bisherige Sachbearbeitung ausgeschieden"
}
```

### session.confidential_access.save v1

**Kreis einer vertraulichen Unterlage festlegen.** Die Verwaltung legt fest, wer eine vertrauliche Vorlage, einen vertraulichen TOP oder eine vertrauliche Anlage sehen darf: Personen, Rollen, Ämter und Gremien. Die Angaben ersetzen den bisherigen Kreis ganz; mindestens eine ist nötig (422), außer am TOP, der seiner Vorlage oder seinem Oberpunkt folgt. Nur wer die Unterlage selbst sieht (sonst 404) und bearbeiten darf; ist sie nicht vertraulich, 409. Nur die Person selbst, nie eine Anwendung in ihrem Namen. Recht im Mandanten: Vorlagen bearbeiten bzw. Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.confidential_access.save/v1.json`](../mandari/hub/contracts/schemas/session.confidential_access.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `target_type` | ja | Code: `paper`, `agenda_item`, `file` | Vorlage, Tagesordnungspunkt oder Anlage. |
| `target` | ja | Zeichenkette (uuid) | Kennung der vertraulichen Vorlage, des TOP oder der Anlage. |
| `users` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen von Benutzern des Mandanten. |
| `roles` | ja | Liste aus Zeichenkette (uuid) (0 bis 100 Einträge) | Kennungen von Rollen; es zählen Zuweisungen im ganzen Mandanten. |
| `organizations` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen von Ämtern (zugeordnete Benutzer) und Gremien (Mitglieder mit laufender Besetzung und Mandatskonto). |

Beispiel 1:

```json
{
  "target_type": "paper",
  "target": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "users": [
    "9d0e1f2a-3b4c-4d5e-8f6a-7b8c9d0e1f2a"
  ],
  "roles": [],
  "organizations": [
    "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
  ]
}
```

### session.consultation.create v1

**Beratungsstation anlegen.** Die Verwaltung hängt eine Station an das Ende der Beratungsfolge einer Vorlage, schon im Entwurf. Die Zielsitzung muss eine Sitzung des Gremiums sein. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Vorlagen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.consultation.create/v1.json`](../mandari/hub/contracts/schemas/session.consultation.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `organization` | ja | Zeichenkette (uuid) | Kennung des beratenden Gremiums. |
| `role` | nein | Code: `preliminary`, `hearing`, `decision`, `information` | Art der Beratung; ohne Angabe Vorberatung. |
| `meeting` | nein | Zeichenkette oder null (uuid) | Kennung der Sitzung, in der die Station beraten wird. |
| `authoritative` | nein | Wahrheitswert | Die Station entscheidet (OParl authoritative); Entscheidungs-Stationen immer. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "organization": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "role": "decision",
  "meeting": "c4d5e6f7-a8b9-4c0d-9e1f-2a3b4c5d6e7f"
}
```

Beispiel 2:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "organization": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.consultation.delete v1

**Beratungsstation entfernen.** Die Station verschwindet aus der Beratungsfolge, die übrigen rücken auf; ein schon angelegter TOP bleibt. Recht im Mandanten: Vorlagen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.consultation.delete/v1.json`](../mandari/hub/contracts/schemas/session.consultation.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `consultation` | ja | Zeichenkette (uuid) | Kennung der Station (aus der Quittung beim Anlegen). |

Beispiel 1:

```json
{
  "consultation": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.consultation.forward v1

**An die nächste Station weiterleiten.** Liegt das Ergebnis dieser Station vor, wird die nächste Station auf ihrer Zielsitzung terminiert. Ohne Ergebnis, ohne nächste Station, bei schon terminierter oder ohne Zielsitzung 409. Die Quittung nennt die terminierte Station, TOP und Sitzung. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.consultation.forward/v1.json`](../mandari/hub/contracts/schemas/session.consultation.forward/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `consultation` | ja | Zeichenkette (uuid) | Kennung der Station (aus der Quittung beim Anlegen). |

Beispiel 1:

```json
{
  "consultation": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.consultation.move v1

**Beratungsstation verschieben.** Die Station tauscht den Platz mit der davor bzw. danach; am Anfang bzw. Ende bleibt alles, wie es ist (moved in der Quittung ist dann falsch). Recht im Mandanten: Vorlagen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.consultation.move/v1.json`](../mandari/hub/contracts/schemas/session.consultation.move/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `consultation` | ja | Zeichenkette (uuid) | Kennung der Station (aus der Quittung beim Anlegen). |
| `direction` | ja | Code: `up`, `down` | Nach oben (früher) oder unten (später). |

Beispiel 1:

```json
{
  "consultation": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "direction": "up"
}
```

### session.consultation.schedule v1

**Beratungsstation terminieren.** Ein TOP für die Vorlage entsteht auf der Zielsitzung der Station; ohne Zielsitzung auf der genannten. Für eine vertagte Station entsteht direkt dahinter eine neue Station desselben Gremiums mit einem TOP auf der genannten anderen Sitzung; die vertagte Station bleibt mit ihrem TOP unverändert. Die Quittung nennt dann die neue Station. Nur für freigegebene Vorlagen und nicht in Sitzungen mit genehmigter Niederschrift (409). Der TOP übernimmt die Sichtbarkeit der Vorlage und gilt nach versandter Ladung als Nachtrag. Die Quittung nennt TOP und Sitzung. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.consultation.schedule/v1.json`](../mandari/hub/contracts/schemas/session.consultation.schedule/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `consultation` | ja | Zeichenkette (uuid) | Kennung der Station (aus der Quittung beim Anlegen). |
| `meeting` | nein | Zeichenkette oder null (uuid) | Für Stationen ohne Zielsitzung und für vertagte Stationen (Pflicht, eine andere Sitzung): Kennung der Sitzung des Gremiums. |

Beispiel 1:

```json
{
  "consultation": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

Beispiel 2:

```json
{
  "consultation": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "meeting": "c4d5e6f7-a8b9-4c0d-9e1f-2a3b4c5d6e7f"
}
```

### session.consultation.update v1

**Beratungsstation ändern.** Rolle, Zielsitzung, Entscheidungsbefugnis oder Ergebnis einer Station ändern; nur die genannten Felder ändern sich. Ein Ergebnis von Hand nur an Stationen ohne TOP und nur an einer freigegebenen Vorlage; die Zielsitzung bleibt, solange die Station einen TOP hat. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Vorlagen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.consultation.update/v1.json`](../mandari/hub/contracts/schemas/session.consultation.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `consultation` | ja | Zeichenkette (uuid) | Kennung der Station (aus der Quittung beim Anlegen). |
| `role` | nein | Code: `preliminary`, `hearing`, `decision`, `information` | Art der Beratung. |
| `meeting` | nein | Zeichenkette oder null (uuid) | Kennung der Zielsitzung; null entfernt sie. |
| `authoritative` | nein | Wahrheitswert | Die Station entscheidet (OParl authoritative). |
| `result` | nein | Code: `pending`, `approved`, `rejected`, `deferred`, `withdrawn`, `noted` | Ergebnis der Beratung (nur Stationen ohne TOP); pending nimmt es zurück. |
| `expected_agenda_item` | nein | Zeichenkette oder null (uuid) | Optimistische Sperre: TOP der Station, wie der Aufrufer sie gelesen hat (null: ohne TOP). Weicht der gespeicherte Stand ab, 409. |

Beispiel 1:

```json
{
  "consultation": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "meeting": "c4d5e6f7-a8b9-4c0d-9e1f-2a3b4c5d6e7f",
  "authoritative": true
}
```

Beispiel 2:

```json
{
  "consultation": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "result": "approved"
}
```

### session.cosignature.reject v1

**Mitzeichnung zurückweisen.** Wie Mitzeichnen, aber mit Kommentar (Pflicht, sonst 422): Die Vorlage geht zurück in den Entwurf, die Sachbearbeitung erhält eine E-Mail. Recht im Mandanten: Vorlagen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.cosignature.reject/v1.json`](../mandari/hub/contracts/schemas/session.cosignature.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `cosignature` | ja | Zeichenkette (uuid) | Kennung der Mitzeichnungsstation. |
| `comment` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Grund der Zurückweisung. |

Beispiel 1:

```json
{
  "cosignature": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "comment": "Die Haushaltsstelle fehlt."
}
```

### session.cosignature.sign v1

**Mitzeichnen.** Eine Station der Mitzeichnung entscheidet, wer dem Amt zugeordnet ist, ein Administrator oder eine Vertretung, der Reihe nach und nur, solange die Vorlage in Prüfung ist (sonst 403 bzw. 409). Recht im Mandanten: Vorlagen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.cosignature.sign/v1.json`](../mandari/hub/contracts/schemas/session.cosignature.sign/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `cosignature` | ja | Zeichenkette (uuid) | Kennung der Mitzeichnungsstation. |
| `comment` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Kommentar zur Mitzeichnung. |

Beispiel 1:

```json
{
  "cosignature": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

Beispiel 2:

```json
{
  "cosignature": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "comment": "Keine Einwände."
}
```

### session.cosignaturerule.create v1

**Mitzeichnungsregel anlegen.** Ein Amt zeichnet Vorlagen einer Art (leer: aller Arten) mit, auf Wunsch nur bei finanziellen Auswirkungen. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.cosignaturerule.create/v1.json`](../mandari/hub/contracts/schemas/session.cosignaturerule.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `department` | ja | Zeichenkette (uuid) | Kennung des Amts bzw. Fachbereichs. |
| `paper_type` | nein | Code: ``, `proposal`, `report`, `motion`, `inquiry`, `major_inquiry`, `answer`, `recommendation`, `amendment`, `resolution`, `bylaw`, `budget`, `other` | Vorlagenart; leer gilt für alle. |
| `order` | nein | Ganzzahl (0 bis 999) | Position in der Kette, aufsteigend; ohne Angabe 0. |
| `only_financial` | nein | Wahrheitswert | Nur Vorlagen mit finanziellen Auswirkungen. |

Beispiel 1:

```json
{
  "department": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "paper_type": "proposal",
  "order": 10,
  "only_financial": true
}
```

Beispiel 2:

```json
{
  "department": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.cosignaturerule.delete v1

**Mitzeichnungsregel löschen.** Die Regel gilt für künftige Vorlagen nicht mehr; laufende Mitzeichnungen bleiben. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.cosignaturerule.delete/v1.json`](../mandari/hub/contracts/schemas/session.cosignaturerule.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `rule` | ja | Zeichenkette (uuid) | Kennung der Mitzeichnungsregel. |

Beispiel 1:

```json
{
  "rule": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.delegation.create v1

**Vertretung eintragen.** Eine Person vertritt eine andere im Zeitraum (höchstens ein Jahr) und Umfang: Freigaben, Arbeitsvorrat, Benachrichtigungen. Keine Rechteausweitung: Freigaberechte, die man selbst nicht hat, und sich selbst als Vertretung trägt nur ein Administrator ein. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.delegation.create/v1.json`](../mandari/hub/contracts/schemas/session.delegation.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `principal` | ja | Zeichenkette (uuid) | Kennung des Zugangs der vertretenen Person. |
| `deputy` | ja | Zeichenkette (uuid) | Kennung des Zugangs der Vertretung. |
| `start_date` | ja | Zeichenkette (date) | Erster Tag der Vertretung. |
| `end_date` | ja | Zeichenkette (date) | Letzter Tag der Vertretung. |
| `scopes` | nein | Liste aus Code: `approvals`, `worklist`, `notifications` (0 bis 3 Einträge) | Umfang der Vertretung, mindestens einer. |

Beispiel 1:

```json
{
  "principal": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "deputy": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "start_date": "2026-12-01",
  "end_date": "2026-12-24",
  "scopes": [
    "approvals"
  ]
}
```

### session.delegation.revoke v1

**Vertretung aufheben.** Die Vertretung endet sofort und bleibt als Nachweis in der Übersicht; schon aufgehoben 409. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.delegation.revoke/v1.json`](../mandari/hub/contracts/schemas/session.delegation.revoke/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `delegation` | ja | Zeichenkette (uuid) | Kennung der Vertretung. |

Beispiel 1:

```json
{
  "delegation": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.department.assign v1

**Benutzer einem Amt zuordnen.** Die Person entscheidet danach die Mitzeichnungsstationen des Amts. Sich selbst oder eine gerade vertretene Person ordnet nur ein Administrator zu (sonst 403). Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.department.assign/v1.json`](../mandari/hub/contracts/schemas/session.department.assign/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `session_user` | ja | Zeichenkette (uuid) | Kennung des Zugangs im Mandanten. |
| `department` | ja | Zeichenkette (uuid) | Kennung des Amts bzw. Fachbereichs. |

Beispiel 1:

```json
{
  "session_user": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "department": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.department.unassign v1

**Zuordnung zu einem Amt entfernen.** Die Person entscheidet die Mitzeichnungsstationen des Amts nicht mehr. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.department.unassign/v1.json`](../mandari/hub/contracts/schemas/session.department.unassign/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `session_user` | ja | Zeichenkette (uuid) | Kennung des Zugangs im Mandanten. |
| `department` | ja | Zeichenkette (uuid) | Kennung des Amts bzw. Fachbereichs. |

Beispiel 1:

```json
{
  "session_user": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "department": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.device.create v1

**Endgerät aufnehmen.** Die Verwaltung nimmt ein Endgerät in den Bestand auf. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.device.create/v1.json`](../mandari/hub/contracts/schemas/session.device.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `label` | ja | Zeichenkette (höchstens 200 Zeichen) | Bezeichnung des Geräts, etwa iPad 10. Generation. |
| `serial_number` | nein | Zeichenkette (höchstens 100 Zeichen) | Seriennummer des Herstellers. |
| `inventory_number` | nein | Zeichenkette (höchstens 100 Zeichen) | Inventarnummer der Verwaltung. |
| `accessories` | nein | Zeichenkette (höchstens 300 Zeichen) | Mitgegebenes Zubehör. |

Beispiel 1:

```json
{
  "label": "iPad 10. Generation",
  "inventory_number": "IT-2026-014"
}
```

### session.device.issue v1

**Endgerät ausgeben.** Ein Gerät aus dem Bestand geht an eine Person. Nicht mögliche Übergänge ergeben 409. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.device.issue/v1.json`](../mandari/hub/contracts/schemas/session.device.issue/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Endgeräts. |
| `person` | ja | Zeichenkette (uuid) | Kennung der Person, die das Gerät erhält. |
| `note` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Vermerk für die Gerätehistorie. |

Beispiel 1:

```json
{
  "device": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",
  "person": "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b"
}
```

### session.device.repair v1

**Endgerät wieder einsatzbereit.** Ein defektes Gerät kommt zurück in den Bestand. Nicht mögliche Übergänge ergeben 409. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.device.repair/v1.json`](../mandari/hub/contracts/schemas/session.device.repair/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Endgeräts. |
| `note` | nein | Zeichenkette (höchstens 500 Zeichen) | Vermerk für die Gerätehistorie. |

Beispiel 1:

```json
{
  "device": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### session.device.report_defect v1

**Endgerät als defekt erfassen.** Ein Gerät im Bestand oder ausgegeben ist defekt. Nicht mögliche Übergänge ergeben 409. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.device.report_defect/v1.json`](../mandari/hub/contracts/schemas/session.device.report_defect/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Endgeräts. |
| `note` | nein | Zeichenkette (höchstens 500 Zeichen) | Vermerk für die Gerätehistorie. |

Beispiel 1:

```json
{
  "device": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### session.device.retire v1

**Endgerät ausmustern.** Ein Gerät wird endgültig ausgemustert. Nicht mögliche Übergänge ergeben 409. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.device.retire/v1.json`](../mandari/hub/contracts/schemas/session.device.retire/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Endgeräts. |
| `note` | nein | Zeichenkette (höchstens 500 Zeichen) | Vermerk für die Gerätehistorie. |

Beispiel 1:

```json
{
  "device": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### session.device.return v1

**Endgerät zurücknehmen.** Ein ausgegebenes Gerät kommt zurück in den Bestand. Nicht mögliche Übergänge ergeben 409. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.device.return/v1.json`](../mandari/hub/contracts/schemas/session.device.return/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Endgeräts. |
| `note` | nein | Zeichenkette (höchstens 500 Zeichen) | Vermerk für die Gerätehistorie. |

Beispiel 1:

```json
{
  "device": "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

### session.device_grant.approve v1

**Zuschuss genehmigen.** Ein offener Zuschuss wird genehmigt; mit Vier-Augen-Prinzip nicht von der Person, die ihn erfasst hat (403). Nicht mögliche Übergänge ergeben 409. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.device_grant.approve/v1.json`](../mandari/hub/contracts/schemas/session.device_grant.approve/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device_grant` | ja | Zeichenkette (uuid) | Kennung des Zuschusses. |

Beispiel 1:

```json
{
  "device_grant": "9a0b1c2d-3e4f-4a5b-9c6d-7e8f9a0b1c2d"
}
```

### session.device_grant.cancel v1

**Zuschuss stornieren.** Ein offener oder genehmigter Zuschuss wird storniert; ausgezahlte nicht. Nicht mögliche Übergänge ergeben 409. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.device_grant.cancel/v1.json`](../mandari/hub/contracts/schemas/session.device_grant.cancel/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device_grant` | ja | Zeichenkette (uuid) | Kennung des Zuschusses. |

Beispiel 1:

```json
{
  "device_grant": "9a0b1c2d-3e4f-4a5b-9c6d-7e8f9a0b1c2d"
}
```

### session.device_grant.create v1

**Endgeräte-Zuschuss erfassen.** Die Verwaltung erfasst einen Zuschuss für eine Person (0,01 bis 99.999,00 €). Die Quittung meldet unter bereits_zuschuss, ob es schon einen gibt; üblich ist einer je Wahlperiode. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.device_grant.create/v1.json`](../mandari/hub/contracts/schemas/session.device_grant.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person. |
| `amount` | ja | Zeichenkette (Muster `^[0-9][0-9.,]{0,11}$`) | Betrag in Euro wie auf der Seite, etwa 450,00. |
| `note` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Vermerk zum Zuschuss. |

Beispiel 1:

```json
{
  "person": "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b",
  "amount": "450,00"
}
```

### session.device_grant.pay v1

**Zuschuss als ausgezahlt markieren.** Ein genehmigter Zuschuss ist ausgezahlt. Nicht mögliche Übergänge ergeben 409. Recht im Mandanten: Endgeräte verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.device_grant.pay/v1.json`](../mandari/hub/contracts/schemas/session.device_grant.pay/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device_grant` | ja | Zeichenkette (uuid) | Kennung des Zuschusses. |

Beispiel 1:

```json
{
  "device_grant": "9a0b1c2d-3e4f-4a5b-9c6d-7e8f9a0b1c2d"
}
```

### session.dms_connection.check v1

**Anbindung an das DMS prüfen.** Die Verwaltung prüft die Anbindung an ihr DMS: Erreichbarkeit, Anmeldung und Lesezugriff auf den Zielordner, ohne etwas abzulegen. Die Quittung nennt einen festen Code (ok, anmeldung, ordner_fehlt, verbindung, …), nie Antworten des Systems. Ohne Zielsystem, an das mandari liefert, oder ohne gespeicherte Anbindung: 409. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.dms_connection.check/v1.json`](../mandari/hub/contracts/schemas/session.dms_connection.check/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### session.dms_connection.configure v1

**Anbindung an das DMS einrichten.** Die Verwaltung schaltet die Anbindung an ihr DMS für das gewählte Zielsystem (CMIS 1.1 Browser Binding, xdomea-Abgabe über WebDAV oder Datei mit Metadaten-XML über WebDAV) ein oder aus und hinterlegt Adresse, Zielordner, Benutzer und Kennwort, bei CMIS Repository und Adressmuster für „Im DMS öffnen“, bei xdomea den Namen der empfangenden Stelle. Ohne password bleibt das gespeicherte Kennwort stehen. Ohne ein Zielsystem, an das mandari liefert: 409. Die Adresse braucht https und einen öffentlichen Host; Hosts im Netz der Kommune gibt nur der Betrieb frei. Die Anbindung liegt verschlüsselt bei der Datendrehscheibe; die Quittung nennt nur die Namen der geänderten Angaben. Recht im Mandanten: Einstellungen verwalten, nur die Person selbst. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.dms_connection.configure/v1.json`](../mandari/hub/contracts/schemas/session.dms_connection.configure/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `enabled` | ja | Wahrheitswert | Nur eingeschaltet übergibt mandari Dokumente an das DMS. |
| `base_url` | ja | Zeichenkette (höchstens 300 Zeichen) | Bei CMIS die Adresse des Dienstdokuments (Browser Binding), sonst des WebDAV-Servers. Leer entfernt die Adresse (dann nur ausgeschaltet). |
| `folder` | nein | Zeichenkette (höchstens 300 Zeichen) | Pfad des Ordners, in den mandari ablegt (bei CMIS im Repository, sonst unter der Adresse); es muss ihn geben. Leer: die Wurzel. |
| `repository` | nein | Zeichenkette (höchstens 200 Zeichen) | Nur CMIS: Kennung des Repositorys; leer: das einzige oder erste. |
| `open_url` | nein | Zeichenkette (höchstens 500 Zeichen) | Nur CMIS: Adresse eines Dokuments im DMS mit {id} für seine Kennung, z. B. https://dms.example.org/dokument/{id}. |
| `recipient` | nein | Zeichenkette (höchstens 200 Zeichen) | Nur xdomea: Name der Stelle im Nachrichtenkopf; leer: DMS. |
| `user` | nein | Zeichenkette (höchstens 200 Zeichen) | Benutzer für die Anmeldung (Basic Auth); leer: ohne Anmeldung. |
| `password` | nein | Zeichenkette (höchstens 500 Zeichen) | Kennwort des Benutzers. Leer oder ohne Angabe bleibt das gespeicherte. |

Beispiel 1:

```json
{
  "enabled": true,
  "base_url": "https://dms.example.org/cmis/browser",
  "folder": "/Ratsinformation",
  "open_url": "https://dms.example.org/dokument/{id}",
  "user": "mandari",
  "password": "geheim"
}
```

### session.documenttemplate.delete v1

**Word-Hausvorlage entfernen.** Die eigene Word-Vorlage eines Dokuments wird entfernt; danach gilt wieder das Layout von mandari. Ohne hinterlegte Vorlage 404. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.documenttemplate.delete/v1.json`](../mandari/hub/contracts/schemas/session.documenttemplate.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `kind` | ja | Code: `invitation`, `protocol`, `resolution_extract` | Einladung, Niederschrift oder Beschlussauszug. |
| `body` | nein | Zeichenkette (uuid) | Kennung der Körperschaft, deren Gremien die Vorlage gilt; ohne Angabe die Standardkörperschaft. |

Beispiel 1:

```json
{
  "kind": "invitation"
}
```

### session.documenttemplate.save v1

**Word-Hausvorlage hinterlegen.** Eine Word-Datei (.docx) mit Platzhaltern in geschweiften Klammern wird zum Layout von Einladung, Niederschrift oder Beschlussauszug einer Körperschaft; sie ersetzt die bisherige. Unbekannte oder fehlende Platzhalter, Makros, eingebettete Dateien, verknüpfte Bilder, Kommentare und nachverfolgte Änderungen lehnt der Befehl mit 422 ab, jeder Grund als Satz in detail. Die Quittung nennt in data.warnings, wie viele empfohlene Platzhalter fehlen. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.documenttemplate.save/v1.json`](../mandari/hub/contracts/schemas/session.documenttemplate.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `kind` | ja | Code: `invitation`, `protocol`, `resolution_extract` | Einladung, Niederschrift oder Beschlussauszug. |
| `body` | nein | Zeichenkette (uuid) | Kennung der Körperschaft, deren Gremien die Vorlage gilt; ohne Angabe die Standardkörperschaft. |
| `upload` | ja, Inhalt | Objekt | Name, Größe in Bytes und SHA-256 (hexadezimal) der Datei. Die Datei selbst geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ohne Datei 422. Geprüft werden Größe und Hash, Dateityp, Höchstgröße und Virenscan. |
| `upload.name` | ja | Zeichenkette (höchstens 255 Zeichen) |  |
| `upload.size` | ja | Ganzzahl (0 bis …) |  |
| `upload.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |

Beispiel 1:

```json
{
  "kind": "invitation",
  "upload": {
    "name": "Einladung Musterstadt.docx",
    "size": 48213,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
  }
}
```

### session.faction_meeting.delete v1

**Fraktionssitzung löschen.** Die Verwaltung löscht eine Fraktionssitzung ohne Posten, etwa eine Doppelmeldung; mit Posten 409 posten-vorhanden (dann ablehnen). Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.faction_meeting.delete/v1.json`](../mandari/hub/contracts/schemas/session.faction_meeting.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "faction_meeting": "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d"
}
```

### session.faction_meeting.recognize v1

**Fraktionssitzung anerkennen.** Der Sitzungsdienst erkennt eine gemeldete Fraktionssitzung an; der nächste Abrechnungslauf legt die Posten der Teilnehmenden an. Nicht gemeldet: 409 nicht-gemeldet. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.faction_meeting.recognize/v1.json`](../mandari/hub/contracts/schemas/session.faction_meeting.recognize/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "faction_meeting": "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d"
}
```

### session.faction_meeting.reject v1

**Fraktionssitzung ablehnen.** Der Sitzungsdienst lehnt eine Fraktionssitzung mit Begründung ab; offene Posten werden storniert. Schon genehmigte, exportierte oder ausgezahlte Posten: 409 schon-abgerechnet. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.faction_meeting.reject/v1.json`](../mandari/hub/contracts/schemas/session.faction_meeting.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `anmerkung` | ja, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Warum die Sitzung nicht anerkannt wird. |

Beispiel 1:

```json
{
  "faction_meeting": "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d",
  "anmerkung": "Kontingent für 2027 erschöpft."
}
```

### session.faction_meeting.report v1

**Fraktionssitzung melden.** Eine Fraktion oder der Sitzungsdienst meldet eine Fraktionssitzung mit Teilnehmenden; sie ist dann „gemeldet“ und zählt erst nach der Anerkennung für die Entschädigung. Nur für Fraktionen und Gruppen, sonst 422 unzulaessig. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.faction_meeting.report/v1.json`](../mandari/hub/contracts/schemas/session.faction_meeting.report/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction` | ja | Zeichenkette (uuid) | Kennung der Fraktion oder Gruppe. |
| `datum` | ja | Zeichenkette (date) | Tag der Fraktionssitzung. |
| `beginn` | ja | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 18:00. |
| `ende` | ja | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 20:30; früher als der Beginn heißt: am Folgetag. |
| `art` | nein | Code: `gesamt`, `vorstand`, `arbeitskreis` | gesamt (Gesamtfraktion), vorstand oder arbeitskreis. |
| `bezeichnung` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Etwa der Name des Arbeitskreises. |
| `teilnehmende` | ja | Liste aus Objekt (0 bis 200 Einträge) | Personen mit optionaler Ankunft und optionalem Abgang; beim Ändern die vollständige Liste. |
| `teilnehmende[].person` | ja | Zeichenkette (uuid) | Kennung der Person. |
| `teilnehmende[].ankunft` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 18:15. |
| `teilnehmende[].abgang` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 20:30. |

Beispiel 1:

```json
{
  "faction": "6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c",
  "datum": "2027-01-12",
  "beginn": "18:00",
  "ende": "20:30",
  "art": "gesamt",
  "teilnehmende": [
    {
      "person": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968"
    },
    {
      "person": "3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f",
      "ankunft": "18:30"
    }
  ]
}
```

### session.faction_meeting.submit v1

**Fraktionssitzung aus Work melden.** Der Vorstand einer Fraktion meldet eine beendete Fraktionssitzung aus mandari Work an den Sitzungsdienst; sie ist dort „gemeldet“ und zählt erst nach der Anerkennung für die Entschädigung. Auslöser ist die meldende Person: Sie darf in Work Teilnahmen bestätigen, und ihre Organisation ist mit der Verwaltung verbunden (sonst 403). Den Tag und die Anwesenden nimmt Session aus der in Work bestätigten Anwesenheit; andere Konten ergeben 422. Konten, zu denen die Verwaltung keine Person führt, nennt die Quittung (ohne_zuordnung). Eine zweite Meldung derselben Sitzung ändert die erste, solange der Sitzungsdienst nicht entschieden hat, danach 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.faction_meeting.submit/v1.json`](../mandari/hub/contracts/schemas/session.faction_meeting.submit/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `submitting_organization` | ja | Zeichenkette (uuid) | Kennung der Organisation in mandari Work. |
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung in mandari Work. |
| `faction` | nein | Zeichenkette (uuid) | Kennung der Fraktion oder Gruppe bei der Verwaltung; nötig nur, wenn die gemeldeten Personen mehreren angehören. |
| `beginn` | ja | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 18:00. |
| `ende` | ja | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 20:30; früher als der Beginn heißt: am Folgetag. |
| `art` | nein | Code: `gesamt`, `vorstand`, `arbeitskreis` | gesamt (Gesamtfraktion, Standard), vorstand oder arbeitskreis. |
| `bezeichnung` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Etwa der Name des Arbeitskreises. |
| `teilnehmende` | ja | Liste aus Objekt (1 bis 200 Einträge) | Konten der Anwesenden mit optionaler Ankunft und optionalem Abgang; immer die vollständige Liste. |
| `teilnehmende[].account` | ja | Zeichenkette (uuid) | Kennung des Kontos in mandari. |
| `teilnehmende[].ankunft` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 18:15. |
| `teilnehmende[].abgang` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 20:30. |

Beispiel 1:

```json
{
  "submitting_organization": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "meeting": "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b",
  "beginn": "18:04",
  "ende": "20:12",
  "art": "gesamt",
  "teilnehmende": [
    {
      "account": "8e7d6c5b-4a39-4281-9f0e-1d2c3b4a5968"
    },
    {
      "account": "3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f",
      "abgang": "19:30"
    }
  ]
}
```

### session.faction_meeting.update v1

**Fraktionssitzung ändern.** Die Verwaltung ändert eine gemeldete Fraktionssitzung; nur übergebene Felder ändern sich, Teilnehmende als vollständige Liste. Anerkannte oder abgelehnte: 409 nicht-gemeldet. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.faction_meeting.update/v1.json`](../mandari/hub/contracts/schemas/session.faction_meeting.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `faction_meeting` | ja | Zeichenkette (uuid) | Kennung der gemeldeten Fraktionssitzung. |
| `faction` | nein | Zeichenkette (uuid) | Kennung der Fraktion oder Gruppe. |
| `datum` | nein | Zeichenkette (date) | Tag der Fraktionssitzung. |
| `beginn` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 18:00. |
| `ende` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 20:30; früher als der Beginn heißt: am Folgetag. |
| `art` | nein | Code: `gesamt`, `vorstand`, `arbeitskreis` | gesamt (Gesamtfraktion), vorstand oder arbeitskreis. |
| `bezeichnung` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Etwa der Name des Arbeitskreises. |
| `teilnehmende` | nein | Liste aus Objekt (0 bis 200 Einträge) | Personen mit optionaler Ankunft und optionalem Abgang; beim Ändern die vollständige Liste. |
| `teilnehmende[].person` | ja | Zeichenkette (uuid) | Kennung der Person. |
| `teilnehmende[].ankunft` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 18:15. |
| `teilnehmende[].abgang` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit, etwa 20:30. |

Beispiel 1:

```json
{
  "faction_meeting": "a9b8c7d6-e5f4-4a3b-9c2d-1e0f9a8b7c6d",
  "ende": "21:00"
}
```

### session.file.classify v1

**Dokument einordnen.** Metadaten eines Dokuments der Ablage: Akte (nur Dokumente, die selbst in einer Gremienakte oder einem Ordner liegen), Dokumentart, Status Entwurf oder endgültig, Aufbewahrungsfrist; nur die genannten Felder ändern sich. Liegt das Original schon im DMS oder läuft die Übergabe, ist die Kopie schreibgeschützt (409). Recht im Mandanten: das Bearbeitungsrecht des Bezugs wie bei session.file.update, für abgelegte Dokumente Vorlagen bearbeiten oder Sitzungen bearbeiten. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.file.classify/v1.json`](../mandari/hub/contracts/schemas/session.file.classify/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Anlage). |
| `record` | nein | Zeichenkette (uuid) | Gremienakte oder Ordner, in den das Dokument wandert. |
| `dokumentart` | nein | Code: ``, `vorlage`, `anlage`, `einladung`, `sitzungsmappe`, `niederschrift`, `beschlussauszug`, `satzung`, `geschaeftsordnung`, `schriftverkehr`, `sonstiges` | Art des Dokuments; leer: aus dem Bezug. |
| `ablage_status` | nein | Code: `entwurf`, `endgueltig` | Entwurf oder endgültig. |
| `aufbewahrung_jahre` | nein | Ganzzahl oder null (0 bis 200) | Aufbewahrungsfrist des Dokuments; null: nach Akte und Aktenplan. |

Beispiel 1:

```json
{
  "file": "5c1d9e2f-7a3b-4c8d-9e0f-1a2b3c4d5e6f",
  "dokumentart": "schriftverkehr",
  "ablage_status": "endgueltig"
}
```

Beispiel 2:

```json
{
  "file": "5c1d9e2f-7a3b-4c8d-9e0f-1a2b3c4d5e6f",
  "record": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
}
```

### session.file.delete v1

**Anlage löschen.** Die Anlage verschwindet; wer sie öffentlich kannte, erfährt die Rücknahme. Ab der Freigabe festgeschrieben (409). Recht im Mandanten: Bearbeitungsrecht des Elternobjekts (Vorlagen bzw. Sitzungen bearbeiten, Anträge bearbeiten). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.file.delete/v1.json`](../mandari/hub/contracts/schemas/session.file.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file` | ja | Zeichenkette (uuid) | Kennung der Anlage. |

Beispiel 1:

```json
{
  "file": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f"
}
```

### session.file.replace v1

**Anlage ersetzen.** Neue Fassung einer Anlage; die bisherige bleibt im Verlauf abrufbar. Gleicher Inhalt ändert nichts (replaced in der Quittung ist dann falsch). Ab der Freigabe festgeschrieben (409). Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Bearbeitungsrecht des Elternobjekts (Vorlagen bzw. Sitzungen bearbeiten, Anträge bearbeiten). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.file.replace/v1.json`](../mandari/hub/contracts/schemas/session.file.replace/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file` | ja | Zeichenkette (uuid) | Kennung der Anlage. |
| `upload` | ja, Inhalt | Objekt | Name, Größe in Bytes und SHA-256 (hexadezimal) der Datei. Die Datei selbst geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ohne Datei 422. Geprüft werden Größe und Hash, Dateityp, Höchstgröße und Virenscan. |
| `upload.name` | ja | Zeichenkette (höchstens 255 Zeichen) |  |
| `upload.size` | ja | Ganzzahl (0 bis …) |  |
| `upload.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |

Beispiel 1:

```json
{
  "file": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "upload": {
    "name": "Lageplan.pdf",
    "size": 51002,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
  }
}
```

### session.file.update v1

**Anlage ändern.** Name und Ö/NÖ einer Anlage; nur die genannten Felder ändern sich. Der Name gehört ab der Freigabe zum festgeschriebenen Inhalt (409), Ö/NÖ bleibt umstellbar. Recht im Mandanten: Bearbeitungsrecht des Elternobjekts (Vorlagen bzw. Sitzungen bearbeiten, Anträge bearbeiten). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.file.update/v1.json`](../mandari/hub/contracts/schemas/session.file.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file` | ja | Zeichenkette (uuid) | Kennung der Anlage. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Angezeigter Dateiname. |
| `is_public` | nein | Wahrheitswert | Öffentliche Anlage; Anhänge eines Antrags bleiben nichtöffentlich. |
| `is_confidential` | nein | Wahrheitswert | Vertraulich: Die Anlage sieht nur der benannte Kreis (session.confidential_access.save). Vertraulich ist nie öffentlich (422). |

Beispiel 1:

```json
{
  "file": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "is_public": false
}
```

Beispiel 2:

```json
{
  "file": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "name": "Lageplan (Stand Oktober).pdf"
}
```

### session.file.upload v1

**Anlage hochladen.** Eine Datei wird Anlage einer Vorlage, Sitzung oder eines TOP, mit Ö/NÖ-Kennzeichnung; Fassung 1 entsteht. Ab der Vorlage zur Freigabe ist der Inhalt einer Vorlage festgeschrieben (409). Das Recht hängt vom Ziel ab (sonst 403). Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Vorlagen bearbeiten (Vorlage) bzw. Sitzungen bearbeiten (Sitzung, TOP). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.file.upload/v1.json`](../mandari/hub/contracts/schemas/session.file.upload/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `target_type` | ja | Code: `paper`, `meeting`, `agenda_item` | Art des Ziels. |
| `target` | ja | Zeichenkette (uuid) | Kennung von Vorlage, Sitzung oder TOP. |
| `is_public` | nein | Wahrheitswert | Öffentliche Anlage; ohne Angabe nichtöffentlich. |
| `is_confidential` | nein | Wahrheitswert | Vertraulich: Die Anlage sieht nur der benannte Kreis, zuerst die Person, die sie hochlädt. Mit is_public true 422. |
| `upload` | ja, Inhalt | Objekt | Name, Größe in Bytes und SHA-256 (hexadezimal) der Datei. Die Datei selbst geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ohne Datei 422. Geprüft werden Größe und Hash, Dateityp, Höchstgröße und Virenscan. |
| `upload.name` | ja | Zeichenkette (höchstens 255 Zeichen) |  |
| `upload.size` | ja | Ganzzahl (0 bis …) |  |
| `upload.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |

Beispiel 1:

```json
{
  "target_type": "paper",
  "target": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "is_public": true,
  "upload": {
    "name": "Lageplan.pdf",
    "size": 48213,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
  }
}
```

### session.file_plan.create v1

**Eintrag im Aktenplan anlegen.** Die Verwaltung legt einen Eintrag im Aktenplan an. Das Kennzeichen ist je Mandant eindeutig (sonst 422). Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.file_plan.create/v1.json`](../mandari/hub/contracts/schemas/session.file_plan.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `kennzeichen` | ja, Inhalt | Zeichenkette (höchstens 40 Zeichen) | Kennzeichen im Aktenplan, z. B. 022.30; je Mandant eindeutig. |
| `titel` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Bezeichnung des Eintrags, z. B. Ratsangelegenheiten. |
| `aufbewahrung_jahre` | nein | Ganzzahl oder null (0 bis 200) | Aufbewahrungsfrist der Akten unter diesem Eintrag; null: keine Angabe. |
| `aussonderung` | nein | Code: `bewerten`, `archivieren`, `vernichten` | Bewertung für die Aussonderung ans Archiv. |
| `is_active` | nein | Wahrheitswert | Regeln zu inaktiven Einträgen gelten nicht. |

Beispiel 1:

```json
{
  "kennzeichen": "022.30",
  "titel": "Ratsangelegenheiten",
  "aufbewahrung_jahre": 30,
  "aussonderung": "archivieren"
}
```

### session.file_plan.delete v1

**Eintrag im Aktenplan löschen.** Die Verwaltung löscht einen Eintrag im Aktenplan samt seinen Zuordnungsregeln. Akten, die von Hand darunter standen, folgen danach wieder den Regeln. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.file_plan.delete/v1.json`](../mandari/hub/contracts/schemas/session.file_plan.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file_plan` | ja | Zeichenkette (uuid) | Kennung des Eintrags im Aktenplan. |

Beispiel 1:

```json
{
  "file_plan": "3f2a1b6c-4e5d-4f7a-9b2d-1e0c3a5b7d9f"
}
```

### session.file_plan.update v1

**Eintrag im Aktenplan ändern.** Die Verwaltung ändert einen Eintrag im Aktenplan; nur die genannten Felder ändern sich. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.file_plan.update/v1.json`](../mandari/hub/contracts/schemas/session.file_plan.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file_plan` | ja | Zeichenkette (uuid) | Kennung des Eintrags im Aktenplan. |
| `kennzeichen` | nein, Inhalt | Zeichenkette (höchstens 40 Zeichen) | Kennzeichen im Aktenplan, z. B. 022.30; je Mandant eindeutig. |
| `titel` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Bezeichnung des Eintrags, z. B. Ratsangelegenheiten. |
| `aufbewahrung_jahre` | nein | Ganzzahl oder null (0 bis 200) | Aufbewahrungsfrist der Akten unter diesem Eintrag; null: keine Angabe. |
| `aussonderung` | nein | Code: `bewerten`, `archivieren`, `vernichten` | Bewertung für die Aussonderung ans Archiv. |
| `is_active` | nein | Wahrheitswert | Regeln zu inaktiven Einträgen gelten nicht. |

Beispiel 1:

```json
{
  "file_plan": "3f2a1b6c-4e5d-4f7a-9b2d-1e0c3a5b7d9f",
  "titel": "Rat und Ausschüsse"
}
```

Beispiel 2:

```json
{
  "file_plan": "3f2a1b6c-4e5d-4f7a-9b2d-1e0c3a5b7d9f",
  "is_active": false
}
```

### session.file_plan_rule.create v1

**Zuordnungsregel anlegen.** Akten einer Art, wahlweise nur einer Vorlagenart (nur Vorgangsakten) oder eines Gremiums, stehen unter einem Eintrag des Aktenplans. Die genaueste Regel gewinnt. Eine Regel mit denselben Angaben gibt es nur einmal (sonst 422). Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.file_plan_rule.create/v1.json`](../mandari/hub/contracts/schemas/session.file_plan_rule.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file_plan` | ja | Zeichenkette (uuid) | Kennung des Eintrags im Aktenplan. |
| `aktenart` | ja | Code: `vorgang`, `sitzung`, `gremium` | Vorgangs-, Sitzungs- oder Gremienakten. |
| `paper_type` | nein | Code: ``, `proposal`, `report`, `motion`, `inquiry`, `major_inquiry`, `answer`, `recommendation`, `amendment`, `resolution`, `bylaw`, `budget`, `other` | Grundart der Vorlage; leer oder fehlend: jede. |
| `organization` | nein | Zeichenkette oder null (uuid) | Federführendes Gremium (Vorgangsakte), Gremium der Sitzung bzw. das Gremium selbst; null oder fehlend: jedes. |

Beispiel 1:

```json
{
  "file_plan": "3f2a1b6c-4e5d-4f7a-9b2d-1e0c3a5b7d9f",
  "aktenart": "vorgang",
  "paper_type": "proposal"
}
```

Beispiel 2:

```json
{
  "file_plan": "3f2a1b6c-4e5d-4f7a-9b2d-1e0c3a5b7d9f",
  "aktenart": "sitzung",
  "organization": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
}
```

### session.file_plan_rule.delete v1

**Zuordnungsregel löschen.** Die Verwaltung löscht eine Zuordnungsregel; die Akten folgen danach der nächstgenauen Regel. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.file_plan_rule.delete/v1.json`](../mandari/hub/contracts/schemas/session.file_plan_rule.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `file_plan_rule` | ja | Zeichenkette (uuid) | Kennung der Zuordnungsregel. |

Beispiel 1:

```json
{
  "file_plan_rule": "5c1d9e2f-7a3b-4c8d-9e0f-1a2b3c4d5e6f"
}
```

### session.fileblob.purge v1

**Inhalt endgültig löschen.** Datenschutz-Löschung eines gespeicherten Inhalts, auch aus gesicherten Fassungen; Prüfsumme und Größe bleiben als Nachweis, der Grund steht im Prüfprotokoll. Nicht für den aktuellen Inhalt einer Anlage und nicht für die beschlossene Fassung (409); ohne Grund 422. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.fileblob.purge/v1.json`](../mandari/hub/contracts/schemas/session.fileblob.purge/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `blob` | ja | Zeichenkette (uuid) | Kennung des gespeicherten Inhalts. |
| `reason` | ja, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Grund der Löschung (höchstens 300 Zeichen werden gespeichert). |

Beispiel 1:

```json
{
  "blob": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "reason": "Personenbezogene Daten versehentlich hochgeladen"
}
```

### session.filing_settings.save v1

**Fachregeln der Ablage speichern.** Die Verwaltung wählt das Zielsystem für abgeschlossenes Schriftgut (kein DMS, CMIS 1.1 Browser Binding, xdomea-Nachricht, Ablage als Datei mit Metadaten-XML oder Abholen über die Schnittstelle), je Dokumentart den Zeitpunkt der Übergabe und die Löschfrist der schreibgeschützten Kopie in mandari. Nur die genannten Felder ändern sich. Adresse und Zugang des DMS gehören zur Anbindung des Ausgangsadapters, nicht zu diesem Befehl. Recht im Mandanten: Einstellungen verwalten; nur die Person selbst. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.filing_settings.save/v1.json`](../mandari/hub/contracts/schemas/session.filing_settings.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `ziel` | ja | Code: ``, `cmis`, `xdomea`, `datei`, `abholen` | Leer: kein DMS, mandari bleibt führend. |
| `zeitpunkt_vorlage` | nein | Code: `freigabe`, `beschluss`, `aus` | Zeitpunkt der Übergabe. |
| `zeitpunkt_niederschrift` | nein | Code: `genehmigung`, `aus` | Zeitpunkt der Übergabe. |
| `zeitpunkt_beschluss` | nein | Code: `beschluss`, `genehmigung`, `aus` | Zeitpunkt der Übergabe. |
| `zeitpunkt_sitzung` | nein | Code: `genehmigung`, `ladung`, `aus` | Zeitpunkt der Übergabe. |
| `kopie_loeschen_monate` | nein | Ganzzahl oder null (1 bis 600) | Die schreibgeschützte Kopie in mandari wird so viele Monate nach der Übergabe gelöscht; null: nie. |

Beispiel 1:

```json
{
  "ziel": "cmis",
  "zeitpunkt_vorlage": "beschluss",
  "kopie_loeschen_monate": null
}
```

Beispiel 2:

```json
{
  "ziel": ""
}
```

### session.finance_connection.check v1

**Anbindung an das Finanzverfahren prüfen.** Die Verwaltung prüft die Anbindung an das Finanzverfahren: Erreichbarkeit, Anmeldung und Lesezugriff auf die Belegposten, ohne etwas zu buchen. Die Quittung nennt einen festen Code (ok, anmeldung, verbindung, zeitgrenze, …), nie Antworten des Systems. Ohne Anbindung: 409. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.finance_connection.check/v1.json`](../mandari/hub/contracts/schemas/session.finance_connection.check/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### session.finance_connection.configure v1

**Anbindung an das Finanzverfahren einrichten.** Die Verwaltung schaltet die Anbindung an das Finanzverfahren (SAP S/4HANA, Schnittstelle Journal Entry – Post) ein oder aus und hinterlegt Adresse, Buchungskreis, Belegart, Kontierung und den Kommunikationsbenutzer. Ohne password bleibt das gespeicherte Kennwort stehen. Einschalten geht nur mit Adresse, Buchungskreis, Sachkonto, Benutzer und Kennwort. Die Adresse braucht https und einen öffentlichen Host; Hosts im Netz der Kommune gibt nur der Betrieb frei. Die Anbindung liegt verschlüsselt bei der Datendrehscheibe; die Quittung nennt nur die Namen der geänderten Angaben. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.finance_connection.configure/v1.json`](../mandari/hub/contracts/schemas/session.finance_connection.configure/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `enabled` | ja | Wahrheitswert | Nur eingeschaltet lassen sich Posten an das Finanzverfahren übergeben. Zum Ausschalten die übrigen Angaben unverändert mitschicken: Solange eine Buchung ungeklärt oder ein gebuchter Beleg noch nicht ausgezahlt ist, lassen sich Adresse und Buchungskreis weder ändern noch leeren (422). |
| `base_url` | ja | Zeichenkette (höchstens 300 Zeichen) | Adresse des SAP-Systems, z. B. https://my000000-api.s4hana.ondemand.com. Leer entfernt die Adresse (dann nur ausgeschaltet). |
| `company_code` | nein | Zeichenkette (Muster `^[0-9A-Za-z]{0,4}$`) | Buchungskreis der Kommune, z. B. 1010. |
| `document_type` | nein | Zeichenkette (Muster `^[0-9A-Z]{0,2}$`) | Belegart der Kreditorenbelege; leer: KR. |
| `gl_account` | nein | Zeichenkette (Muster `^[0-9A-Za-z]{0,10}$`) | Sachkonto (Aufwand) für alle Postenarten ohne eigenes. |
| `cost_center` | nein | Zeichenkette (Muster `^[0-9A-Za-z]{0,10}$`) | Kostenstelle für alle Postenarten ohne eigene; leer: keine. |
| `accounts` | nein | Objekt | Abweichende Kontierung je Postenart (sitzungsgeld, fahrtkosten_km, …). |
| `user` | nein | Zeichenkette (höchstens 120 Zeichen) | Benutzer der Kommunikationsvereinbarung im SAP-System. |
| `password` | nein | Zeichenkette (höchstens 500 Zeichen) | Kennwort des Kommunikationsbenutzers. Session gibt es an die Drehscheibe weiter, die es verschlüsselt speichert und nie zurückgibt. |

Beispiel 1:

```json
{
  "enabled": true,
  "base_url": "https://sap.example.org",
  "company_code": "1010",
  "document_type": "KR",
  "gl_account": "61200000",
  "cost_center": "1000100",
  "accounts": {
    "fahrtkosten_km": {
      "gl_account": "61210000"
    }
  },
  "user": "MANDARI_COMM",
  "password": "beispiel-kennwort"
}
```

Beispiel 2:

```json
{
  "enabled": false,
  "base_url": "https://sap.example.org",
  "company_code": "1010",
  "gl_account": "61200000",
  "user": "MANDARI_COMM"
}
```

### session.four_eyes.configure v1

**Vier-Augen-Prinzip einstellen.** Die Verwaltung schaltet das Vier-Augen-Prinzip je Vorgangsart, für alle Vorgangsarten zugleich. Die Quittung nennt die geänderten Felder. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.four_eyes.configure/v1.json`](../mandari/hub/contracts/schemas/session.four_eyes.configure/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `four_eyes_papers` | ja | Code: `off`, `financial`, `always` | Freigabe von Vorlagen: nie, immer oder nur bei finanziellen Auswirkungen. |
| `four_eyes_protocols` | ja | Wahrheitswert | Genehmigung von Niederschriften und ihrer Berichtigungen. |
| `four_eyes_allowances` | ja | Wahrheitswert | Genehmigung von Sitzungsgeld und Pauschalen. |
| `four_eyes_forwardings` | ja | Wahrheitswert | Weiterleitung von Beschlüssen. |

Beispiel 1:

```json
{
  "four_eyes_papers": "always",
  "four_eyes_protocols": true,
  "four_eyes_allowances": true,
  "four_eyes_forwardings": false
}
```

### session.full_export.create v1

**Gesamtexport anstoßen.** Exportiert alle Daten des Mandanten: jeden Datensatz als JSON, alle Dateien, Niederschriften und Beschlüsse. Das Paket (ZIP nach BagIt, Format mandari-export) entsteht im Hintergrund und liegt danach sieben Tage zum Herunterladen bereit. Die Quittung nennt die Kennung des Exports und ob das Prüfprotokoll enthalten ist (includes_audit_log); das ist es nur mit dem Recht, es zu exportieren. Läuft schon einer: 409 export-laeuft. Recht im Mandanten: Administration mit Zugang zu allem Nichtöffentlichen (sonst 403). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.full_export.create/v1.json`](../mandari/hub/contracts/schemas/session.full_export.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `openpgp_key` | nein, Inhalt | Zeichenkette (höchstens 65536 Zeichen) | Schlüsselblock (BEGIN PGP PUBLIC KEY BLOCK), für den das Paket zusätzlich verschlüsselt wird. Ohne Angabe ist das Paket ein gewöhnliches ZIP. |

Beispiel 1:

```json
{}
```

### session.full_export.delete v1

**Gesamtexport löschen.** Löscht das Paket eines fertigen Gesamtexports vor Ablauf der sieben Tage; der Eintrag bleibt als Nachweis. Solange der Export läuft oder wenn das Paket schon gelöscht ist: 422. Recht im Mandanten: wie beim Anstoßen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.full_export.delete/v1.json`](../mandari/hub/contracts/schemas/session.full_export.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `full_export` | ja | Zeichenkette (uuid) | Kennung des Gesamtexports. |

Beispiel 1:

```json
{
  "full_export": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### session.housetemplate.create v1

**Hausvorlage anlegen.** Die Verwaltung legt eine Hausvorlage für Vorlagen an: Briefkopf, Ränder, Schrift, Infoblock und Gliederung. Recht im Mandanten: Einstellungen verwalten. Die Quittung nennt die Kennung der Hausvorlage. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.housetemplate.create/v1.json`](../mandari/hub/contracts/schemas/session.housetemplate.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Name der Hausvorlage in der Auswahl. |
| `is_default` | nein | Wahrheitswert | Gilt für alle Vorlagenarten ohne eigene Hausvorlage; ersetzt die bisherige Standard-Hausvorlage. |
| `show_logo` | nein | Wahrheitswert | Logo des Mandanten links im Briefkopf. |
| `sender_line` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Kleine Zeile unter dem Briefkopf; Platzhalter erlaubt. |
| `header_text` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Rechts im Briefkopf, eine Zeile je Absatz; Platzhalter erlaubt. |
| `footer_text` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Fußzeile jeder Seite, eine Zeile je Absatz; Platzhalter erlaubt. |
| `font` | nein | Zeichenkette (Muster `^[a-z0-9_-]{0,60}$`, höchstens 60 Zeichen) | Schlüssel einer Schrift des Satzes (etwa arimo oder tinos); leer: Standardschrift. |
| `font_size` | nein | Ganzzahl (8 bis 16) | Grundschrift in Punkt. |
| `margin_top` | nein | Ganzzahl (5 bis 60) | Oberer Rand der ersten Seite in mm (unter dem Briefkopf mindestens dessen Höhe). |
| `margin_right` | nein | Ganzzahl (5 bis 60) | Rechter Rand in mm. |
| `margin_bottom` | nein | Ganzzahl (5 bis 60) | Unterer Rand in mm. |
| `margin_left` | nein | Ganzzahl (5 bis 60) | Linker Rand in mm. |
| `info_fields` | nein | Liste aus Code: `vorlagenart`, `vorlagennummer`, `datum`, `federfuehrung`, `gremium`, `einreicher`, `frist`, `oeffentlichkeit`, `beratungsfolge` (0 bis 9 Einträge) | Angaben im Infoblock auf Seite 1 in ihrer Reihenfolge; beratungsfolge setzt die Tabelle unter den Betreff. null: Standard. |
| `sections` | nein | Liste aus Objekt (0 bis 20 Einträge) | Abschnitte mit Kennung, Überschrift, Pflicht und Mustertext; null: Standardgliederung. |
| `sections[].key` | ja | Zeichenkette (Muster `^[a-z][a-z_]{0,39}$`) | Kennung des Abschnitts aus Kleinbuchstaben und Unterstrich; beschlussvorschlag und finanzen haben feste Bedeutung. |
| `sections[].title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Überschrift, die im Dokument gesperrt steht. |
| `sections[].required` | nein | Wahrheitswert | Muss vor der Vorlage zur Freigabe ausgefüllt sein. |
| `sections[].template_text` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Text, mit dem ein leerer Abschnitt beginnt; Platzhalter wie {vorlagennummer} oder {gremium} zeigen den echten Wert. |

Beispiel 1:

```json
{
  "name": "Hausvorlage Stadt",
  "is_default": true,
  "sender_line": "Stadt Musterstadt · Markt 1 · 12345 Musterstadt",
  "header_text": "Der Bürgermeister\nAmt für Ratsangelegenheiten",
  "font": "arimo",
  "font_size": 11
}
```

Beispiel 2:

```json
{
  "name": "Kurzfassung",
  "sections": [
    {
      "key": "beschlussvorschlag",
      "title": "Beschlussvorschlag",
      "required": true
    },
    {
      "key": "sachverhalt",
      "title": "Sachverhalt",
      "template_text": "Die Vorlage {vorlagennummer} betrifft …"
    }
  ]
}
```

### session.housetemplate.delete v1

**Hausvorlage löschen.** Die Verwaltung löscht eine Hausvorlage; Vorlagenarten mit ihr nehmen danach die Standard-Hausvorlage. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.housetemplate.delete/v1.json`](../mandari/hub/contracts/schemas/session.housetemplate.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `housetemplate` | ja | Zeichenkette (uuid) | Kennung der Hausvorlage. |

Beispiel 1:

```json
{
  "housetemplate": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
}
```

### session.housetemplate.update v1

**Hausvorlage ändern.** Die Verwaltung ändert eine Hausvorlage; nur die genannten Felder ändern sich. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.housetemplate.update/v1.json`](../mandari/hub/contracts/schemas/session.housetemplate.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `housetemplate` | ja | Zeichenkette (uuid) | Kennung der Hausvorlage. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Name der Hausvorlage in der Auswahl. |
| `is_default` | nein | Wahrheitswert | Gilt für alle Vorlagenarten ohne eigene Hausvorlage; ersetzt die bisherige Standard-Hausvorlage. |
| `show_logo` | nein | Wahrheitswert | Logo des Mandanten links im Briefkopf. |
| `sender_line` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Kleine Zeile unter dem Briefkopf; Platzhalter erlaubt. |
| `header_text` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Rechts im Briefkopf, eine Zeile je Absatz; Platzhalter erlaubt. |
| `footer_text` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Fußzeile jeder Seite, eine Zeile je Absatz; Platzhalter erlaubt. |
| `font` | nein | Zeichenkette (Muster `^[a-z0-9_-]{0,60}$`, höchstens 60 Zeichen) | Schlüssel einer Schrift des Satzes (etwa arimo oder tinos); leer: Standardschrift. |
| `font_size` | nein | Ganzzahl (8 bis 16) | Grundschrift in Punkt. |
| `margin_top` | nein | Ganzzahl (5 bis 60) | Oberer Rand der ersten Seite in mm (unter dem Briefkopf mindestens dessen Höhe). |
| `margin_right` | nein | Ganzzahl (5 bis 60) | Rechter Rand in mm. |
| `margin_bottom` | nein | Ganzzahl (5 bis 60) | Unterer Rand in mm. |
| `margin_left` | nein | Ganzzahl (5 bis 60) | Linker Rand in mm. |
| `info_fields` | nein | Liste aus Code: `vorlagenart`, `vorlagennummer`, `datum`, `federfuehrung`, `gremium`, `einreicher`, `frist`, `oeffentlichkeit`, `beratungsfolge` (0 bis 9 Einträge) | Angaben im Infoblock auf Seite 1 in ihrer Reihenfolge; beratungsfolge setzt die Tabelle unter den Betreff. null: Standard. |
| `sections` | nein | Liste aus Objekt (0 bis 20 Einträge) | Abschnitte mit Kennung, Überschrift, Pflicht und Mustertext; null: Standardgliederung. |
| `sections[].key` | ja | Zeichenkette (Muster `^[a-z][a-z_]{0,39}$`) | Kennung des Abschnitts aus Kleinbuchstaben und Unterstrich; beschlussvorschlag und finanzen haben feste Bedeutung. |
| `sections[].title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Überschrift, die im Dokument gesperrt steht. |
| `sections[].required` | nein | Wahrheitswert | Muss vor der Vorlage zur Freigabe ausgefüllt sein. |
| `sections[].template_text` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Text, mit dem ein leerer Abschnitt beginnt; Platzhalter wie {vorlagennummer} oder {gremium} zeigen den echten Wert. |

Beispiel 1:

```json
{
  "housetemplate": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "footer_text": "Stadt Musterstadt · www.musterstadt.de"
}
```

Beispiel 2:

```json
{
  "housetemplate": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "is_default": true
}
```

### session.implementation.update v1

**Beschlusskontrolle pflegen.** Die Verwaltung pflegt Umsetzungsstand, Zuständigkeit, Frist und Vermerke eines angenommenen Beschlusses. Nur die genannten Felder ändern sich. Verstößt der Inhalt gegen eine fachliche Regel (Beschluss nicht angenommen), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Sitzungen bearbeiten, für nichtöffentliche TOPs dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.implementation.update/v1.json`](../mandari/hub/contracts/schemas/session.implementation.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des TOP in Session. |
| `status` | nein | Code: `open`, `in_progress`, `done`, `deferred` | Offen, in Umsetzung, erledigt oder zurückgestellt. |
| `recipient` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Stelle, die den Beschluss umsetzt. |
| `deadline` | nein | Zeichenkette oder null (date) | Frist der Umsetzung; null hebt sie auf. |
| `note` | nein, Inhalt | Zeichenkette (höchstens 10000 Zeichen) | Interner Vermerk zur Umsetzung. |
| `public_note` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Kurzer Stand für Bürgerinnen und Bürger. |
| `public` | nein | Wahrheitswert | Umsetzungsstand öffentlich zeigen; wirksam nur, wenn der Mandant die Veröffentlichung eingeschaltet hat. |

Beispiel 1:

```json
{
  "agenda_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "status": "in_progress",
  "recipient": "Bauamt",
  "deadline": "2027-03-31",
  "public": true
}
```

Beispiel 2:

```json
{
  "agenda_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "deadline": null
}
```

### session.implementation_tracking.save v1

**Umsetzungsstand veröffentlichen.** Die Verwaltung entscheidet, ob angenommene öffentliche Beschlüsse mit Umsetzungsstand im Bürgerportal erscheinen. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.implementation_tracking.save/v1.json`](../mandari/hub/contracts/schemas/session.implementation_tracking.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `publish` | ja | Wahrheitswert | Umsetzungsstand im Bürgerportal zeigen. |

Beispiel 1:

```json
{
  "publish": true
}
```

### session.invitation.accept v1

**Einladung annehmen.** Die eingeladene Person nimmt die Einladung an und tritt dem Mandanten mit den Rollen der Einladung bei. Ein Recht im Mandanten braucht sie dafür nicht; Nachweis ist das Token aus dem Link, die Anmeldung muss die Adresse der Einladung haben (sonst 403). Über Anwendungen nur, wenn die Rollen der Einladung den API-Zugang umfassen. Ungültig, abgelaufen, schon angenommen oder ohne Zugang der einladenden Person: 404. Die Quittung nennt die Kennung des Zugangs. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.invitation.accept/v1.json`](../mandari/hub/contracts/schemas/session.invitation.accept/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `token` | ja | Zeichenkette (Muster `^[A-Za-z0-9_-]{1,128}$`) | Token aus dem Link der Einladungsmail. |

Beispiel 1:

```json
{
  "token": "q3Zx8Lk1VbN0pR7sT2uW5yA9cE4gH6jM-oQ_iK3nB8d"
}
```

### session.invitation.acknowledge v1

**Empfang einer Ladung vermerken.** Der Sitzungsdienst vermerkt den Empfang für eine geladene Person, etwa nach einem Anruf oder Brief. Bestätigt werden alle zugestellten, noch offenen Versände der Sitzung an die Person; die Quittung nennt ihre Zahl (0: nichts offen, Briefe zuerst als versandt vermerken). Die Person muss zur Sitzung geladen sein, sonst 404; hat die Sitzung begonnen oder ist sie abgesagt: 409. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht. Rechte im Mandanten: Sitzungen bearbeiten und Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.invitation.acknowledge/v1.json`](../mandari/hub/contracts/schemas/session.invitation.acknowledge/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `person` | ja | Zeichenkette (uuid) | Kennung der geladenen Person. |

Beispiel 1:

```json
{
  "meeting": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "person": "6c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f"
}
```

### session.invitation.create v1

**Person einladen.** Die Verwaltung lädt eine Person per E-Mail mit vorbelegten Rollen in den Mandanten ein; sie tritt erst mit der Annahme bei. Keine Rechteausweitung: nur Rollen mit Rechten, die die Person selbst hat (403). Schon Mitglied oder schon eingeladen: 409. Die Quittung nennt die Kennung der Einladung und ob die Mail versendet ist. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.invitation.create/v1.json`](../mandari/hub/contracts/schemas/session.invitation.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `email` | ja, Inhalt | Zeichenkette (höchstens 254 Zeichen) | Adresse, an die die Einladung geht. |
| `roles` | nein | Liste aus Zeichenkette (uuid) (0 bis 100 Einträge) | Kennungen der Rollen, die die Person mit der Annahme erhält. |

Beispiel 1:

```json
{
  "email": "neu@example.org",
  "roles": [
    "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
  ]
}
```

### session.invitation.post_letters v1

**Briefe einer Ladung als versandt vermerken.** Die Verwaltung vermerkt die vorbereiteten Briefe eines Versands als zur Post gegeben; der Zeitpunkt steht im Ladungsnachweis. Die Quittung nennt die Zahl der vermerkten Briefe (0: keine offenen Briefe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.invitation.post_letters/v1.json`](../mandari/hub/contracts/schemas/session.invitation.post_letters/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `dispatch` | ja | Zeichenkette (uuid) | Kennung des Versands (Ladung, Nachladung oder Vertretungsanfrage). |

Beispiel 1:

```json
{
  "dispatch": "3c4d5e6f-7a8b-4c9d-8e0f-1a2b3c4d5e6f"
}
```

### session.invitation.record_response v1

**Rückmeldung zur Ladung eintragen.** Der Sitzungsdienst trägt eine Zu- oder Absage für eine geladene Person ein (Herkunft Sitzungsdienst), bei einer Absage optional mit Grund und Vertretungswunsch. Mit Vertretungswunsch erhält die hinterlegte Stellvertretung eine Vertretungsanfrage; die Quittung nennt den Stand der Anwesenheit, die per Mail benachrichtigten Personen und die Zahl der Anfragen per Brief. Der Grund wird verschlüsselt gespeichert und nur dem Sitzungsdienst gezeigt. Eine Zusage mit Grund oder Vertretungswunsch ergibt 422. Die Person muss zur Sitzung geladen sein, sonst 404; hat die Sitzung begonnen oder ist sie abgesagt: 409. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht. Rechte im Mandanten: Sitzungen bearbeiten und Anwesenheit verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.invitation.record_response/v1.json`](../mandari/hub/contracts/schemas/session.invitation.record_response/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `person` | ja | Zeichenkette (uuid) | Kennung der geladenen Person. |
| `response` | ja | Code: `confirmed`, `declined` | confirmed (Zusage) oder declined (Absage). |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Grund der Absage, nur für den Sitzungsdienst. |
| `substitute_requested` | nein | Wahrheitswert | Bei einer Absage: Die Stellvertretung soll angefragt werden. |

Beispiel 1:

```json
{
  "meeting": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "person": "6c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f",
  "response": "confirmed"
}
```

Beispiel 2:

```json
{
  "meeting": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "person": "6c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f",
  "response": "declined",
  "reason": "Dienstreise",
  "substitute_requested": true
}
```

### session.invitation.remind v1

**An die Ladung erinnern.** Die Verwaltung erinnert sofort alle, die nach Anlass und Empfängerkreis aus den Einstellungen des Mandanten zu erinnern sind, nach derselben Regel wie der tägliche Lauf. Die Quittung nennt die Zahl der versandten und der fehlgeschlagenen Erinnerungen. Hat die Sitzung begonnen, ist sie abgesagt oder sind Erinnerungen abgeschaltet: 409. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.invitation.remind/v1.json`](../mandari/hub/contracts/schemas/session.invitation.remind/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e"
}
```

### session.invitation.resend v1

**Einladung erneut senden.** Die Verwaltung sendet eine offene, noch gültige Einladung mit neuem Link erneut; die Gültigkeit läuft ab jetzt neu und die sendende Person gilt danach als einladende. Abgelaufen: 422 unzulaessig. Die Quittung nennt, ob die Mail versendet ist. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.invitation.resend/v1.json`](../mandari/hub/contracts/schemas/session.invitation.resend/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `invitation` | ja | Zeichenkette (uuid) | Kennung der Einladung. |

Beispiel 1:

```json
{
  "invitation": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### session.invitation.send v1

**Ladung versenden.** Die Verwaltung versendet die Ladung oder die Nachtrags-Tagesordnung an die Besetzung des Gremiums: E-Mail mit Tagesordnung (Ö- oder NÖ-Fassung je Empfänger), Kalendereintrag und persönlichem Rückmeldelink, Zustellweg Brief über den Serienbrief. Die Quittung nennt den Versand und die Zahl der Zustellungen je Ausgang. Abgesagte Sitzungen, eine Nachladung ohne Erstladung oder ohne Nachtrags-TOPs und Sitzungen ohne zustellbaren Empfänger ergeben 409, ein nach dem Landesprofil unzulässiges Sitzungsformat 422. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.invitation.send/v1.json`](../mandari/hub/contracts/schemas/session.invitation.send/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `dispatch_type` | nein | Code: `invitation`, `supplementary` | invitation (Ladung) oder supplementary (Nachladung mit den Nachtrags-TOPs); ohne Angabe die Ladung. |
| `subject` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff der Mails; leer oder ohne Angabe „Einladung: Sitzung am Datum“ bzw. „Nachtrag zur Einladung: …“. |
| `message` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Zusätzlicher Text der Mails; leer oder ohne Angabe der Einladungstext der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e"
}
```

Beispiel 2:

```json
{
  "meeting": "2b3c4d5e-6f7a-4b8c-9d0e-1f2a3b4c5d6e",
  "dispatch_type": "supplementary",
  "subject": "Nachtrag zur Einladung: Sitzung des Rates am 10.12.2026",
  "message": "anbei die Nachtrags-Tagesordnung."
}
```

### session.invitation.withdraw v1

**Einladung zurückziehen.** Die Verwaltung zieht eine offene Einladung zurück; ihr Link gilt danach nicht mehr. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.invitation.withdraw/v1.json`](../mandari/hub/contracts/schemas/session.invitation.withdraw/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `invitation` | ja | Zeichenkette (uuid) | Kennung der Einladung. |

Beispiel 1:

```json
{
  "invitation": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### session.legislativeterm.create v1

**Wahlperiode anlegen.** Die Verwaltung legt eine Wahlperiode an. Perioden dürfen sich nicht überschneiden. Verstößt der Inhalt gegen eine fachliche Regel (Zeitraum, Überschneidung, Landesrecht), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.legislativeterm.create/v1.json`](../mandari/hub/contracts/schemas/session.legislativeterm.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 200 Zeichen) | Name der Wahlperiode, etwa 2026–2031. |
| `number` | nein | Ganzzahl oder null (1 bis 99) | Nummer der Wahlperiode für den Platzhalter {wp} in Nummernkreisen (1 bis 99). |
| `start_date` | nein | Zeichenkette oder null (date) | Erster Tag der Wahlperiode. |
| `end_date` | nein | Zeichenkette oder null (date) | Letzter Tag der Wahlperiode. |

Beispiel 1:

```json
{
  "name": "2026–2031",
  "number": 19,
  "start_date": "2026-11-01",
  "end_date": "2031-10-31"
}
```

### session.legislativeterm.delete v1

**Wahlperiode löschen.** Die Verwaltung löscht eine Wahlperiode, der keine Sitzungen und Besetzungen zugeordnet sind (sonst 409). Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.legislativeterm.delete/v1.json`](../mandari/hub/contracts/schemas/session.legislativeterm.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `legislativeterm` | ja | Zeichenkette (uuid) | Kennung der Wahlperiode (aus der Quittung beim Anlegen). |

Beispiel 1:

```json
{
  "legislativeterm": "3d4e5f6a-7b8c-4d9e-8f0a-1b2c3d4e5f6a"
}
```

### session.legislativeterm.start v1

**Wahlperiode wechseln.** Die Verwaltung beginnt eine neue Wahlperiode: Laufende Besetzungen enden am Vortag des Beginns und werden mit gleicher Funktion übernommen (carry) oder nur beendet (fresh), ganz oder gar nicht. Die Quittung nennt die Zahl der beendeten und übernommenen Besetzungen. Verstößt der Inhalt gegen eine fachliche Regel (Zeitraum, Überschneidung, Landesrecht), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.legislativeterm.start/v1.json`](../mandari/hub/contracts/schemas/session.legislativeterm.start/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 200 Zeichen) | Name der Wahlperiode, etwa 2026–2031. |
| `number` | nein | Ganzzahl oder null (1 bis 99) | Nummer der Wahlperiode für den Platzhalter {wp} in Nummernkreisen (1 bis 99). |
| `start_date` | ja | Zeichenkette (date) | Erster Tag der neuen Wahlperiode. |
| `end_date` | nein | Zeichenkette oder null (date) | Letzter Tag der neuen Wahlperiode. |
| `mode` | nein | Code: `carry`, `fresh` | carry: übernehmen; fresh: nur beenden, die Gremien werden neu besetzt. |

Beispiel 1:

```json
{
  "name": "2031–2036",
  "number": 20,
  "start_date": "2031-11-01",
  "mode": "carry"
}
```

### session.legislativeterm.update v1

**Wahlperiode ändern.** Die Verwaltung ändert Name, Nummer oder Zeitraum einer Wahlperiode. Nur die genannten Felder ändern sich; null leert Nummer, Beginn oder Ende. Verstößt der Inhalt gegen eine fachliche Regel (Zeitraum, Überschneidung, Landesrecht), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.legislativeterm.update/v1.json`](../mandari/hub/contracts/schemas/session.legislativeterm.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `legislativeterm` | ja | Zeichenkette (uuid) | Kennung der Wahlperiode (aus der Quittung beim Anlegen). |
| `name` | nein | Zeichenkette (höchstens 200 Zeichen) | Name der Wahlperiode, etwa 2026–2031. |
| `number` | nein | Ganzzahl oder null (1 bis 99) | Nummer der Wahlperiode für den Platzhalter {wp} in Nummernkreisen (1 bis 99). |
| `start_date` | nein | Zeichenkette oder null (date) | Erster Tag der Wahlperiode. |
| `end_date` | nein | Zeichenkette oder null (date) | Letzter Tag der Wahlperiode. |

Beispiel 1:

```json
{
  "legislativeterm": "3d4e5f6a-7b8c-4d9e-8f0a-1b2c3d4e5f6a",
  "end_date": "2031-10-31"
}
```

### session.mandate_access.create v1

**Einsicht für eine Person ohne Mandat zuweisen.** Die Verwaltung weist einer Person ohne Mandat, etwa aus der Geschäftsstelle einer Fraktion, befristet Einsicht in die nichtöffentlichen Unterlagen einzelner Gremien zu (Issue #761). Nur mit dokumentierter Verpflichtung zur Verschwiegenheit vor Beginn der Einsicht und längstens fünf Jahre. Wirksam wird sie mit dem Mandatskonto der Person. Zuweisen darf nur, wer Nichtöffentliches im ganzen Mandanten selbst sieht (403). Verstößt der Inhalt gegen eine Regel, kommt 422 mit einem ganzen Satz in detail. Nur die Person selbst, mit frischer Bestätigung. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.mandate_access.create/v1.json`](../mandari/hub/contracts/schemas/session.mandate_access.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person. |
| `organizations` | ja | Liste aus Zeichenkette (uuid) (1 bis 200 Einträge) | Kennungen der Gremien, deren Unterlagen die Person sieht; keine Ämter, Fraktionen oder Gruppen. |
| `valid_from` | ja | Zeichenkette (date) | Erster Tag der Einsicht (einschließlich). |
| `valid_until` | ja | Zeichenkette (date) | Letzter Tag der Einsicht (einschließlich). |
| `obligation_date` | ja | Zeichenkette (date) | Tag der Verpflichtung, spätestens der Beginn der Einsicht und nicht in der Zukunft. |
| `obligation_evidence` | ja, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Wo die Verpflichtung dokumentiert ist. |

Beispiel 1:

```json
{
  "person": "8c7b6a59-4d3e-4f2a-9b1c-0d9e8f7a6b5c",
  "organizations": [
    "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
  ],
  "valid_from": "2027-02-01",
  "valid_until": "2027-12-31",
  "obligation_date": "2027-01-20",
  "obligation_evidence": "Niederschrift der Verpflichtung in der Fraktionsakte"
}
```

### session.mandate_access.revoke v1

**Zugewiesene Einsicht aufheben.** Die Verwaltung hebt eine zugewiesene Einsicht sofort auf; sie bleibt als Nachweis (Issue #761). Eine schon aufgehobene bleibt unverändert. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.mandate_access.revoke/v1.json`](../mandari/hub/contracts/schemas/session.mandate_access.revoke/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `access` | ja | Zeichenkette (uuid) | Kennung der zugewiesenen Einsicht. |

Beispiel 1:

```json
{
  "access": "9d8c7b6a-5f4e-4d3c-8b2a-1f0e9d8c7b6a"
}
```

### session.mandate_account.accept v1

**Einladung zum Mandatskonto annehmen.** Die eingeladene Person verknüpft ihr angemeldetes Konto mit ihrer Person im Sitzungsdienst. Ein Recht im Mandanten braucht sie dafür nicht und bekommt auch keinen Zugang zum Sitzungsdienst; Nachweis ist das Token aus dem Link, das Konto muss die Adresse der Einladung haben (sonst 403) und einen eingerichteten zweiten Faktor (sonst 409). Ungültig, abgelaufen, zurückgezogen oder schon angenommen: 404. Die Quittung nennt die Kennung der Person. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.mandate_account.accept/v1.json`](../mandari/hub/contracts/schemas/session.mandate_account.accept/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `token` | ja | Zeichenkette (Muster `^[A-Za-z0-9_-]{1,128}$`) | Token aus dem Link der Einladungsmail. |

Beispiel 1:

```json
{
  "token": "q3Zx8Lk1VbN0pR7sT2uW5yA9cE4gH6jM-oQ_iK3nB8d"
}
```

### session.mandate_account.invite v1

**Zum Mandatskonto einladen.** Die Verwaltung lädt eine oder mehrere Personen des Sitzungsdienstes per E-Mail ein, ihr Konto mit ihrer Person zu verknüpfen (Sammeleinladung). Wer schon eine offene Einladung hat, bekommt einen neuen Link mit neuer Frist. Personen mit verknüpftem Konto, ohne eigene E-Mail-Adresse oder inaktive werden übergangen; die Quittung nennt eingeladene Personen (invited), gescheiterten Versand (not_sent) und übergangene mit Grund (skipped). Lässt sich niemand einladen: 422. Recht im Mandanten: Benutzer verwalten und Nichtöffentliches selbst sehen (sonst 403). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.mandate_account.invite/v1.json`](../mandari/hub/contracts/schemas/session.mandate_account.invite/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `persons` | ja | Liste aus Zeichenkette (uuid) (1 bis 1000 Einträge) | Kennungen der Personen, die eingeladen werden. |

Beispiel 1:

```json
{
  "persons": [
    "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
  ]
}
```

### session.mandate_account.unlink v1

**Mandatskonto lösen.** Die Verwaltung löst die Verknüpfung einer Person mit ihrem Konto; das Konto bleibt bestehen, das Mandat berechtigt es danach zu nichts mehr. Ohne Verknüpfung: 409. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.mandate_account.unlink/v1.json`](../mandari/hub/contracts/schemas/session.mandate_account.unlink/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person im Sitzungsdienst. |

Beispiel 1:

```json
{
  "person": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### session.mandate_account.withdraw v1

**Einladung zum Mandatskonto zurückziehen.** Die Verwaltung zieht die offene Einladung einer Person zu ihrem Mandatskonto zurück; der Link gilt danach nicht mehr. Ohne offene Einladung: 409. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.mandate_account.withdraw/v1.json`](../mandari/hub/contracts/schemas/session.mandate_account.withdraw/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person im Sitzungsdienst. |

Beispiel 1:

```json
{
  "person": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### session.mandate_api.save v1

**Anwendungen für Mandatskonten zulassen.** Die Verwaltung legt fest, ob Mandatstragende ohne Zugang zum Sitzungsdienst ihre nichtöffentlichen Unterlagen auch über freigegebene Anwendungen abrufen, etwa über die Fraktionssoftware (Issue #761). Zulassen darf nur, wer Nichtöffentliches im ganzen Mandanten selbst sieht (403). Nur die Person selbst, mit frischer Bestätigung. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.mandate_api.save/v1.json`](../mandari/hub/contracts/schemas/session.mandate_api.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `active` | ja | Wahrheitswert | true erlaubt, false sperrt den Abruf mit einem Mandatskonto. |

Beispiel 1:

```json
{
  "active": true
}
```

### session.mandate_rules.save v1

**Rechte aus dem Mandat festlegen.** Die Verwaltung legt je Körperschaft fest, was Mandatstragende an nichtöffentlichen Unterlagen anderer Gremien sehen, mit Ausnahmen je Gremium (Issue #761). Der Inhalt ersetzt Regeln und Ausnahmen der Körperschaft ganz; was fehlt oder leer ist, folgt der Vorgabe des Landes. Vertrauliches und Mitwirkungsverbote gehen immer vor, und gelesen wird erst nach der Ladung. Festlegen darf nur, wer Nichtöffentliches im ganzen Mandanten selbst sieht (403). Nur die Person selbst, mit frischer Bestätigung. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.mandate_rules.save/v1.json`](../mandari/hub/contracts/schemas/session.mandate_rules.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `body` | ja | Zeichenkette (uuid) | Kennung der Körperschaft. |
| `committees` | nein | Code: ``, `documents`, `agenda`, `none` | Was Mitglieder der Vertretung in Ausschüssen sehen, denen sie nicht angehören: documents (Tagesordnung und Unterlagen), agenda (nur Ladung und Tagesordnung) oder none (nichts); leer gilt die Vorgabe des Landes. |
| `special_committees` | nein | Code: ``, `documents`, `agenda`, `none` | Was Mitglieder der Vertretung in Ausschüssen nach besonderen Rechtsvorschriften sehen (z. B. Jugendhilfe): documents (Tagesordnung und Unterlagen), agenda (nur Ladung und Tagesordnung) oder none (nichts); leer gilt die Vorgabe des Landes. |
| `local_councils` | nein | Code: ``, `documents`, `agenda`, `none` | Was Mitglieder der Vertretung in Ortsräten und Stadtbezirksräten sehen: documents (Tagesordnung und Unterlagen), agenda (nur Ladung und Tagesordnung) oder none (nichts); leer gilt die Vorgabe des Landes. |
| `advisory_non_public` | nein | Wahrheitswert oder null | Sehen beratende Mitglieder und Grundmandate nichtöffentliche Unterlagen ihres Gremiums; null gilt die Vorgabe. |
| `faction_chair` | nein | Wahrheitswert oder null | Sieht der Fraktionsvorsitz Gremien, in denen die Fraktion oder Gruppe vertreten ist; null gilt die Vorgabe. |
| `grace_days` | nein | Ganzzahl oder null (0 bis 365) | Wie lange Unterlagen von Sitzungen bis zum Mandatsende danach sichtbar bleiben; null gilt die Vorgabe. |
| `substitute_days` | nein | Ganzzahl oder null (0 bis 365) | Wie lange eine Vertretung die Unterlagen ihrer Sitzung danach sieht; null gilt die Vorgabe. |
| `exceptions` | nein | Liste aus Objekt (0 bis 500 Einträge) | Gremien, für die etwas anderes gilt als für die übrigen; Gremien, die fehlen, folgen den Regeln der Körperschaft. Nur Gremien dieser Körperschaft, keine Ämter, Fraktionen oder Gruppen (422). |
| `exceptions[].organization` | ja | Zeichenkette (uuid) | Kennung des Gremiums. |
| `exceptions[].access` | ja | Code: `documents`, `agenda`, `none` | documents (Tagesordnung und Unterlagen), agenda (nur Ladung und Tagesordnung) oder none (nichts). |

Beispiel 1:

```json
{
  "body": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "committees": "documents",
  "special_committees": "agenda",
  "local_councils": "",
  "advisory_non_public": null,
  "faction_chair": true,
  "grace_days": 30,
  "substitute_days": null,
  "exceptions": [
    {
      "organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
      "access": "none"
    }
  ]
}
```

Beispiel 2:

```json
{
  "body": "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
}
```

### session.meeting.apply_agenda_template v1

**Tagesordnungsvorlage übernehmen.** Die Verwaltung hängt die Punkte einer Tagesordnungsvorlage des Landesprofils an die Tagesordnung, etwa die konstituierende Sitzung. Verlangt die Vorlage eine Präsenzsitzung, wird eine noch nicht geladene Sitzung umgestellt, sonst nennt die Quittung einen Hinweis. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nach genehmigter Niederschrift 409. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meeting.apply_agenda_template/v1.json`](../mandari/hub/contracts/schemas/session.meeting.apply_agenda_template/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `template` | ja | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Schlüssel der Vorlage, etwa konstituierend_ni. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "template": "konstituierend_ni"
}
```

### session.meeting.close v1

**Sitzung schließen.** Tatsächliches Ende und Status „Abgeschlossen“; der laufende Punkt, andauernde Störungen und eine Unterbrechung enden mit. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meeting.close/v1.json`](../mandari/hub/contracts/schemas/session.meeting.close/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

### session.meeting.create v1

**Sitzung anlegen.** Die Verwaltung legt eine Sitzung an, auf Wunsch als gemeinsame Sitzung mehrerer Gremien, mit Sitzungsformat und Zugangsweg für Zugeschaltete. Die Standard-Tagesordnungspunkte des Gremiums kommen dazu. Öffentlichkeit und Sitzungsformat prüft das Landesprofil. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; errors nennt die Felder. Die Quittung nennt die Sitzung, die Zahl der übernommenen Standardpunkte und Hinweise der Formatprüfung. Recht im Mandanten: Sitzungen anlegen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meeting.create/v1.json`](../mandari/hub/contracts/schemas/session.meeting.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Bezeichnung der Sitzung, etwa „42. Sitzung des Rates“. |
| `organization` | ja | Zeichenkette (uuid) | Kennung des federführenden Gremiums (aktiv, kein Amt). |
| `joint_organizations` | nein | Liste aus Zeichenkette (uuid) (0 bis 50 Einträge) | Gemeinsame Sitzung: Kennungen weiterer Gremien derselben Körperschaft; leer für eine gewöhnliche Sitzung. |
| `start` | ja | Zeichenkette (date-time) | Beginn der Sitzung mit Zeitzone. |
| `end` | nein | Zeichenkette oder null (date-time) | Geplantes Ende der Sitzung mit Zeitzone; null ohne Ende. |
| `location` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Ort der Sitzung. |
| `room` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Raum der Sitzung. |
| `is_public` | nein | Wahrheitswert | Öffentliche Sitzung. Stets nichtöffentliche Gremien nach Landesrecht tagen nie öffentlich. |
| `date_public` | nein | Wahrheitswert | Nur bei nichtöffentlichen Sitzungen: Termin und Gremium öffentlich, ohne Inhalte. Ohne Angabe beim Anlegen die Vorgabe des Gremiums. |
| `format` | nein | Code: `presence`, `hybrid`, `digital` | Präsenz, hybrid oder digital; geprüft gegen das Landesprofil. |
| `format_reason` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Notlage und zugrunde liegender Beschluss, wo das Landesrecht sie verlangt. |
| `public_access_url` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Adresse des Livestreams bzw. der Anmeldeseite. |
| `public_access_note` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Etwa die Anmeldefrist für den geschützten Zugang. |
| `invitation_text` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text der Einladung. |
| `remote_access` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Konferenzraum und Einwahl; verschlüsselt gespeichert, nur in der Ladung an die Mitglieder. Bei Präsenzsitzungen verworfen. |

Beispiel 1:

```json
{
  "name": "42. Sitzung des Rates",
  "organization": "3f2b8c1d-4e5a-4b6c-9d7e-8f9a0b1c2d3e",
  "start": "2027-03-01T18:00:00+01:00",
  "end": "2027-03-01T21:00:00+01:00",
  "location": "Rathaus",
  "room": "Ratssaal",
  "is_public": true,
  "format": "presence"
}
```

Beispiel 2:

```json
{
  "name": "Gemeinsame Sitzung",
  "organization": "3f2b8c1d-4e5a-4b6c-9d7e-8f9a0b1c2d3e",
  "joint_organizations": [
    "4a3c9d2e-5f6b-4c7d-8e9f-0a1b2c3d4e5f"
  ],
  "start": "2027-03-08T17:00:00+01:00",
  "is_public": false,
  "date_public": true,
  "format": "hybrid",
  "remote_access": "Konferenzraum 4711"
}
```

### session.meeting.create_series v1

**Sitzungstermine einer Serie anlegen.** Jahresplanung: Die Verwaltung legt die Termine einer Serie als Entwürfe an, je Termin mit den Standard-Tagesordnungspunkten des Gremiums. Höchstens ein Jahr; ein Termin in der fehlenden Stunde der Zeitumstellung oder ein Zeitraum ohne Termin ergibt 422 unzulaessig. Die Quittung nennt das Gremium und die Zahl der Termine. Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meeting.create_series/v1.json`](../mandari/hub/contracts/schemas/session.meeting.create_series/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `organization` | ja | Zeichenkette (uuid) | Kennung des Gremiums (aktiv). |
| `rhythm` | ja | Code: `weekly`, `biweekly`, `monthly_1`, `monthly_2`, `monthly_3`, `monthly_4` | weekly, biweekly oder monthly_1 bis monthly_4 (Monatlich in der 1. bis 4. Woche). |
| `weekday` | ja | Ganzzahl (0 bis 6) | 0 Montag bis 6 Sonntag. |
| `time` | ja | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Beginn der Sitzungen, HH:MM in Ortszeit. |
| `date_from` | ja | Zeichenkette (date) | Erster Tag des Planungszeitraums. |
| `date_to` | ja | Zeichenkette (date) | Letzter Tag des Planungszeitraums, höchstens rund ein Jahr nach dem ersten. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Bezeichnung der Sitzungen; ohne Angabe „Sitzung: &lt;Gremium&gt;“. |
| `location` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Ort der Sitzungen; ohne Angabe der Sitzungsort des Gremiums. |
| `room` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Raum der Sitzungen. |
| `is_public` | nein | Wahrheitswert | Öffentliche Sitzungen; ohne Angabe nichtöffentlich. |

Beispiel 1:

```json
{
  "organization": "3f2b8c1d-4e5a-4b6c-9d7e-8f9a0b1c2d3e",
  "rhythm": "monthly_1",
  "weekday": 1,
  "time": "18:00",
  "date_from": "2027-01-01",
  "date_to": "2027-12-31",
  "name": "Sitzung des Rates",
  "is_public": true
}
```

### session.meeting.interrupt v1

**Sitzung unterbrechen.** Der laufende Punkt bleibt aufgerufen; abgestimmt wird erst danach. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meeting.interrupt/v1.json`](../mandari/hub/contracts/schemas/session.meeting.interrupt/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

### session.meeting.open v1

**Sitzung eröffnen.** Tatsächlicher Beginn und Status „Laufend“; eine geschlossene Sitzung wird fortgesetzt. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meeting.open/v1.json`](../mandari/hub/contracts/schemas/session.meeting.open/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

### session.meeting.resume v1

**Sitzung fortsetzen.** Die Unterbrechung endet. Sitzungscockpit: Sitzungsleitung und Protokollführung steuern die laufende Sitzung. Ist die Aktion im Stand der Sitzung nicht möglich (abgesagt, Niederschrift genehmigt, Abstimmung offen, Sperre nach dem Landesprofil …), kommt 409 mit dem Satz des Cockpits. Die Quittung nennt die Meldung des Cockpits (meldung, stufe). Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Nichtöffentliche Punkte nur mit dem NÖ-Recht. Recht im Mandanten: Sitzungen ansehen und Sitzungen leiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meeting.resume/v1.json`](../mandari/hub/contracts/schemas/session.meeting.resume/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7"
}
```

### session.meeting.update v1

**Sitzung ändern, verschieben oder absagen.** Die Verwaltung ändert eine Sitzung. Nur die genannten Felder ändern sich. Ein neuer Beginn verschiebt die Sitzung (Wahlperiode folgt dem Datum), cancelled oder der Status cancelled sagt sie ab. Das Sitzungsformat prüft das Landesprofil nur, wenn sich Format, Begründung, Gremien, Öffentlichkeit oder der Sitzungstag ändern. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; errors nennt die Felder. Nichtöffentliche Sitzungen nur mit dem NÖ-Recht (sonst 404). Recht im Mandanten: Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meeting.update/v1.json`](../mandari/hub/contracts/schemas/session.meeting.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Bezeichnung der Sitzung, etwa „42. Sitzung des Rates“. |
| `organization` | nein | Zeichenkette (uuid) | Kennung des federführenden Gremiums (aktiv, kein Amt). |
| `joint_organizations` | nein | Liste aus Zeichenkette (uuid) (0 bis 50 Einträge) | Gemeinsame Sitzung: Kennungen weiterer Gremien derselben Körperschaft; leer für eine gewöhnliche Sitzung. |
| `start` | nein | Zeichenkette (date-time) | Beginn der Sitzung mit Zeitzone. |
| `end` | nein | Zeichenkette oder null (date-time) | Geplantes Ende der Sitzung mit Zeitzone; null ohne Ende. |
| `location` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Ort der Sitzung. |
| `room` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Raum der Sitzung. |
| `is_public` | nein | Wahrheitswert | Öffentliche Sitzung. Stets nichtöffentliche Gremien nach Landesrecht tagen nie öffentlich. |
| `date_public` | nein | Wahrheitswert | Nur bei nichtöffentlichen Sitzungen: Termin und Gremium öffentlich, ohne Inhalte. Ohne Angabe beim Anlegen die Vorgabe des Gremiums. |
| `format` | nein | Code: `presence`, `hybrid`, `digital` | Präsenz, hybrid oder digital; geprüft gegen das Landesprofil. |
| `format_reason` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Notlage und zugrunde liegender Beschluss, wo das Landesrecht sie verlangt. |
| `public_access_url` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Adresse des Livestreams bzw. der Anmeldeseite. |
| `public_access_note` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Etwa die Anmeldefrist für den geschützten Zugang. |
| `invitation_text` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text der Einladung. |
| `remote_access` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Konferenzraum und Einwahl; verschlüsselt gespeichert, nur in der Ladung an die Mitglieder. Bei Präsenzsitzungen verworfen. |
| `meeting_state` | nein | Code: `draft`, `scheduled`, `invitation_sent`, `in_progress`, `completed`, `cancelled` | Stand der Sitzung; cancelled sagt sie ab. |
| `cancelled` | nein | Wahrheitswert | Abgesagt. Status und Häkchen gleichen sich an: Wer nur eines ändert, ändert das andere mit. |
| `cancellation_reason` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Grund der Absage. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "start": "2027-03-02T18:00:00+01:00"
}
```

Beispiel 2:

```json
{
  "meeting": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
  "cancelled": true,
  "cancellation_reason": "Beschlussunfähig"
}
```

### session.meetingpackage.request v1

**Sitzungsmappe anfordern.** Eine Fassung der Sitzungsmappe (Gesamt-PDF und ZIP) wird im Hintergrund erstellt; stimmt der Stand mit der jüngsten überein, bleibt es bei ihr (created ist dann falsch). Abrufbar nur mit den Rechten aller Bestandteile (sonst 403). Recht im Mandanten: Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.meetingpackage.request/v1.json`](../mandari/hub/contracts/schemas/session.meetingpackage.request/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung. |
| `variant` | ja | Code: `public`, `internal` | Öffentliche oder nichtöffentliche Fassung. |

Beispiel 1:

```json
{
  "meeting": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "variant": "public"
}
```

### session.membership.create v1

**Gremium besetzen.** Die Verwaltung nimmt eine Person mit Funktion, Stimmrecht und Zeitraum in ein Gremium auf. Ohne Beginn gilt der heutige Tag; die Wahlperiode folgt dem Beginn. Verstößt der Inhalt gegen eine fachliche Regel (Zeitraum, Überschneidung, Landesrecht), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Gremien verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.membership.create/v1.json`](../mandari/hub/contracts/schemas/session.membership.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `organization` | ja | Zeichenkette (uuid) | Kennung des Gremiums. |
| `person` | ja | Zeichenkette (uuid) | Kennung der Person im Mandanten. |
| `role` | nein | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Code der Funktion im Gremium, etwa member, chair, deputy_chair, expert_citizen, advisor, guest. |
| `has_voting_rights` | nein | Wahrheitswert | Stimmberechtigt. Funktionen ohne Stimmrecht nach dem Gesetz (Grundmandat, hinzugewählt) haben es nie. |
| `substitute_for` | nein | Zeichenkette (uuid) | Kennung der Person, die vertreten wird. |
| `start_date` | nein | Zeichenkette (date) | Erster Tag der Besetzung. |
| `end_date` | nein | Zeichenkette (date) | Letzter Tag der Besetzung; ohne Angabe offen. |

Beispiel 1:

```json
{
  "organization": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "person": "7c8d9e0f-1a2b-4c3d-8e4f-5a6b7c8d9e0f",
  "role": "member",
  "has_voting_rights": true,
  "start_date": "2026-11-01"
}
```

### session.membership.end v1

**Besetzung beenden.** Die Verwaltung beendet eine Besetzung (Ausscheiden). Das Ende ist der letzte Tag; ohne Angabe der heutige. Verstößt der Inhalt gegen eine fachliche Regel (Zeitraum, Überschneidung, Landesrecht), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Gremien verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.membership.end/v1.json`](../mandari/hub/contracts/schemas/session.membership.end/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Besetzung (aus der Quittung beim Anlegen). |
| `end_date` | nein | Zeichenkette (date) | Letzter Tag der Besetzung. |
| `recalled` | nein | Wahrheitswert | Ende durch Abberufung (Sperrvermerk, § 71 Abs. 8 NKomVG). Gilt nur für den Vorsitz eines Ausschusses. |

Beispiel 1:

```json
{
  "membership": "9e0f1a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b",
  "end_date": "2026-11-30"
}
```

### session.membership.replace v1

**Nachrücken.** Eine Person rückt für eine ausscheidende nach: Die bisherige Besetzung endet am Vortag des Wechsels, die neue beginnt am Wechsel mit gleicher Funktion und gleichem Stimmrecht, beides zusammen oder gar nicht. Verstößt der Inhalt gegen eine fachliche Regel (Zeitraum, Überschneidung, Landesrecht), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Gremien verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.membership.replace/v1.json`](../mandari/hub/contracts/schemas/session.membership.replace/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Besetzung (aus der Quittung beim Anlegen). |
| `successor` | ja | Zeichenkette (uuid) | Kennung der nachrückenden Person im Mandanten. |
| `change_date` | nein | Zeichenkette (date) | Erster Tag der nachrückenden Person; ohne Angabe der heutige. |

Beispiel 1:

```json
{
  "membership": "9e0f1a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b",
  "successor": "2a3b4c5d-6e7f-4a8b-9c0d-1e2f3a4b5c6d",
  "change_date": "2026-12-01"
}
```

### session.membership.update v1

**Besetzung ändern.** Die Verwaltung ändert Funktion, Stimmrecht, Vertretung oder Zeitraum einer Besetzung. Nur die genannten Felder ändern sich; end_date und substitute_for mit null heben Ende bzw. Vertretung auf. Verstößt der Inhalt gegen eine fachliche Regel (Zeitraum, Überschneidung, Landesrecht), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Gremien verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.membership.update/v1.json`](../mandari/hub/contracts/schemas/session.membership.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Besetzung (aus der Quittung beim Anlegen). |
| `role` | nein | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Code der Funktion im Gremium, etwa member, chair, deputy_chair, expert_citizen, advisor, guest. |
| `has_voting_rights` | nein | Wahrheitswert | Stimmberechtigt. Funktionen ohne Stimmrecht nach dem Gesetz (Grundmandat, hinzugewählt) haben es nie. |
| `substitute_for` | nein | Zeichenkette oder null (uuid) | Kennung der vertretenen Person; null hebt die Vertretung auf. |
| `start_date` | nein | Zeichenkette (date) | Erster Tag der Besetzung. |
| `end_date` | nein | Zeichenkette oder null (date) | Letzter Tag der Besetzung; null hebt das Ende auf. |
| `recalled` | nein | Wahrheitswert | Ende durch Abberufung (Sperrvermerk, § 71 Abs. 8 NKomVG). Gilt nur für den Vorsitz eines Ausschusses. |

Beispiel 1:

```json
{
  "membership": "9e0f1a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b",
  "role": "chair"
}
```

Beispiel 2:

```json
{
  "membership": "9e0f1a2b-3c4d-4e5f-8a6b-7c8d9e0f1a2b",
  "end_date": null
}
```

### session.minutes_draft.accept v1

**Vorschlag des Protokolldienstes übernehmen.** Die Protokollführung übernimmt einen offenen Vorschlag des Protokolldienstes in den TOP: Entwurf als Protokolltext, Beschlusstext und, solange keins festgestellt ist, das Abstimmungsergebnis. Nur bei einer Niederschrift im Entwurf oder in der Prüfung. Die Quittung nennt Hinweise, etwa wenn das Ergebnis nicht übernommen wurde. Recht im Mandanten: Niederschriften bearbeiten, für nichtöffentliche TOPs dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.minutes_draft.accept/v1.json`](../mandari/hub/contracts/schemas/session.minutes_draft.accept/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `proposal` | ja | Zeichenkette (uuid) | Kennung des Vorschlags (Seite der Niederschrift; Liste der offenen Vorschläge je TOP). |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "proposal": "9b2d1e0c-3a5b-4d7f-8c6e-2f4a6b8d0e1c"
}
```

### session.minutes_draft.propose v1

**Entwurf der Niederschrift vorschlagen.** Ein angebundener Protokolldienst übergibt nach der Freigabe je TOP Entwurf des Protokolltexts, Beschlusstext und Abstimmungsergebnis als Vorschlag; die Protokollführung übernimmt ihn in Session oder verwirft ihn. Eine neuere Fassung ersetzt offene Vorschläge desselben TOP. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.minutes_draft.propose/v1.json`](../mandari/hub/contracts/schemas/session.minutes_draft.propose/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `source_document` | ja | Zeichenkette (uuid) | Kennung des Dokuments beim Protokolldienst. |
| `revision` | ja | Ganzzahl (1 bis 100000) | Fassung des Dokuments beim Protokolldienst. |
| `released_at` | nein | Zeichenkette (date-time) | Zeitpunkt der Freigabe beim Protokolldienst. |
| `items` | ja | Liste aus Objekt (1 bis 300 Einträge) | Vorschläge je TOP. |
| `items[].agenda_item` | ja | Zeichenkette (uuid) | Kennung des TOP in Session. |
| `items[].draft_text` | nein, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Entwurf des Protokolltexts (Beratungsverlauf). |
| `items[].resolution_text` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Entwurf des Beschlusstexts. |
| `items[].vote` | nein | Objekt | Abstimmungsergebnis: nur Summen und Ergebnis, nie Einzelstimmen. |
| `items[].vote.yes` | nein | Ganzzahl (0 bis 9999) | Ja-Stimmen. |
| `items[].vote.no` | nein | Ganzzahl (0 bis 9999) | Nein-Stimmen. |
| `items[].vote.abstain` | nein | Ganzzahl (0 bis 9999) | Enthaltungen. |
| `items[].vote.unanimous` | nein | Wahrheitswert | Einstimmig. |
| `items[].vote.outcome` | nein | Code: `adopted`, `adopted_amended`, `rejected`, `noted`, `postponed`, `referred`, `withdrawn` | Ergebnis beim Protokolldienst. |

Beispiel 1:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "source_document": "0b8f4c1e-2d3a-4e5f-9a6b-7c8d9e0f1a2b",
  "revision": 2,
  "released_at": "2026-11-24T10:15:00+01:00",
  "items": [
    {
      "agenda_item": "3f2a1b4c-5d6e-4f70-8a9b-0c1d2e3f4a5b",
      "draft_text": "Die Verwaltung erläutert die Vorlage. Herr A. beantragt eine Ergänzung.",
      "resolution_text": "Der Rat beschließt die Vorlage mit der Ergänzung.",
      "vote": {
        "yes": 21,
        "no": 3,
        "abstain": 1,
        "unanimous": false,
        "outcome": "adopted_amended"
      }
    }
  ]
}
```

Beispiel 2:

```json
{
  "meeting": "7c9e6679-7425-50de-944b-e07fc1f90ae7",
  "source_document": "0b8f4c1e-2d3a-4e5f-9a6b-7c8d9e0f1a2b",
  "revision": 1,
  "items": [
    {
      "agenda_item": "3f2a1b4c-5d6e-4f70-8a9b-0c1d2e3f4a5b",
      "draft_text": "Kenntnisnahme ohne Aussprache."
    }
  ]
}
```

### session.minutes_draft.reject v1

**Vorschlag des Protokolldienstes verwerfen.** Die Protokollführung verwirft einen offenen Vorschlag des Protokolldienstes; die Niederschrift bleibt unverändert. Nur bei einer Niederschrift im Entwurf oder in der Prüfung. Recht im Mandanten: Niederschriften bearbeiten, für nichtöffentliche TOPs dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.minutes_draft.reject/v1.json`](../mandari/hub/contracts/schemas/session.minutes_draft.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `proposal` | ja | Zeichenkette (uuid) | Kennung des Vorschlags (Seite der Niederschrift; Liste der offenen Vorschläge je TOP). |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "proposal": "9b2d1e0c-3a5b-4d7f-8c6e-2f4a6b8d0e1c"
}
```

### session.monthly_allowance.approve v1

**Monatspauschalen genehmigen.** Die Verwaltung genehmigt die ausstehenden Posten eines Monats. Mit Vier-Augen-Prinzip (je Mandant schaltbar) bleiben Posten ausstehend, die die Person selbst erzeugt oder deren Empfängerkonto sie geändert hat; die Quittung nennt genehmigte und so gesperrte Posten. Je genehmigtem Posten entsteht das Ereignis session.allowance.approved. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.monthly_allowance.approve/v1.json`](../mandari/hub/contracts/schemas/session.monthly_allowance.approve/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `year` | ja | Ganzzahl (2000 bis 2100) | Jahr des Abrechnungsmonats. |
| `month` | ja | Ganzzahl (1 bis 12) | Abrechnungsmonat, 1 bis 12. |

Beispiel 1:

```json
{
  "year": 2026,
  "month": 11
}
```

### session.monthly_allowance.cancel v1

**Monatspauschale stornieren.** Die Verwaltung storniert einen Posten von Hand, etwa bei Verzicht oder nachträglich beendeter Funktion. Nur ausstehende oder genehmigte, noch nicht exportierte Posten, sonst 409; der Monatslauf legt ihn nicht neu an. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.monthly_allowance.cancel/v1.json`](../mandari/hub/contracts/schemas/session.monthly_allowance.cancel/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `monthly_allowance` | ja | Zeichenkette (uuid) | Kennung des Postens einer Monatspauschale. |

Beispiel 1:

```json
{
  "monthly_allowance": "b0c9d8e7-f6a5-4b4c-8d3e-2f1a0b9c8d7e"
}
```

### session.monthly_allowance.export_csv v1

**CSV-Datei Monatspauschalen abrufen.** Hält den Abruf der CSV-Datei der Posten eines Monats (ohne stornierte, mit Bankdaten) im Prüfprotokoll fest. Die Quittung nennt die Zahl der Posten; ohne Posten gibt es keine Datei und keinen Eintrag. Die Datei liefert die Oberfläche. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.monthly_allowance.export_csv/v1.json`](../mandari/hub/contracts/schemas/session.monthly_allowance.export_csv/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `year` | ja | Ganzzahl (2000 bis 2100) | Jahr des Abrechnungsmonats. |
| `month` | ja | Ganzzahl (1 bis 12) | Abrechnungsmonat, 1 bis 12. |

Beispiel 1:

```json
{
  "year": 2026,
  "month": 11
}
```

### session.monthly_allowance.export_sepa v1

**SEPA-Datei Monatspauschalen erzeugen.** Die Verwaltung exportiert die genehmigten, noch nicht exportierten Posten eines Monats als Überweisungen (SEPA pain.001, Verwendungszweck Monatspauschale). Die Posten von Personen mit IBAN erhalten unter Sperre eine Referenz aus dem gemeinsamen Zähler mit dem Sitzungsgeld und gelten als übergeben; ausgezahlt sind sie nach session.payment.import_statement oder session.payment.confirm. Die übrigen bleiben genehmigt. Die Quittung nennt Referenz, Überweisungen, Posten, Summe und die Kennungen der Personen ohne IBAN; ohne Export ist die Referenz leer. Die Datei liefert die Oberfläche. Ohne gültiges Auftraggeberkonto der Kommune: 409. Je Export entsteht das Ereignis session.payment.exported. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.monthly_allowance.export_sepa/v1.json`](../mandari/hub/contracts/schemas/session.monthly_allowance.export_sepa/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `year` | ja | Ganzzahl (2000 bis 2100) | Jahr des Abrechnungsmonats. |
| `month` | ja | Ganzzahl (1 bis 12) | Abrechnungsmonat, 1 bis 12. |

Beispiel 1:

```json
{
  "year": 2026,
  "month": 11
}
```

### session.monthly_allowance.generate v1

**Monatslauf Pauschalen.** Die Verwaltung erzeugt für einen Abrechnungsmonat je aktiver Zuordnung einer aktiven Pauschale einen Posten mit dem Betrag der Pauschale; vorhandene Posten bleiben unverändert. Die Quittung nennt neue und vorhandene Posten. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.monthly_allowance.generate/v1.json`](../mandari/hub/contracts/schemas/session.monthly_allowance.generate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `year` | ja | Ganzzahl (2000 bis 2100) | Jahr des Abrechnungsmonats. |
| `month` | ja | Ganzzahl (1 bis 12) | Abrechnungsmonat, 1 bis 12. |

Beispiel 1:

```json
{
  "year": 2026,
  "month": 11
}
```

### session.monthly_rate.assign v1

**Monatspauschale zuordnen.** Die Verwaltung ordnet einer Person eine Pauschale zu, optional mit Zeitraum; eine vorhandene Zuordnung derselben Pauschale ändert ihren Zeitraum. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.monthly_rate.assign/v1.json`](../mandari/hub/contracts/schemas/session.monthly_rate.assign/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person im Mandanten. |
| `monthly_rate` | ja | Zeichenkette (uuid) | Kennung der Monatspauschale. |
| `start_date` | nein | Zeichenkette oder null (date) | Erster Monat der Zuordnung; ohne Angabe offen. |
| `end_date` | nein | Zeichenkette oder null (date) | Letzter Monat der Zuordnung; ohne Angabe offen. |

Beispiel 1:

```json
{
  "person": "8c9d0e1f-2a3b-4c4d-8e5f-6a7b8c9d0e1f",
  "monthly_rate": "1b2c3d4e-5f6a-4b7c-9d8e-0f1a2b3c4d5e",
  "start_date": "2026-11-01"
}
```

### session.monthly_rate.create v1

**Monatspauschale anlegen.** Die Verwaltung legt eine Pauschale im Katalog an (0,00 bis 99.999,00 €); eine zweite aktive mit demselben Namen entsteht nicht. Ungültige Beträge, Konten oder doppelte Namen ergeben 422 unzulaessig mit einem ganzen Satz in detail. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.monthly_rate.create/v1.json`](../mandari/hub/contracts/schemas/session.monthly_rate.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 200 Zeichen) | Bezeichnung der Pauschale. |
| `amount` | ja | Zeichenkette (höchstens 20 Zeichen) | Betrag in Euro wie auf der Seite, etwa 12,50 oder 12.50; höchstens zwei Nachkommastellen. |
| `legal_basis` | nein | Zeichenkette (höchstens 200 Zeichen) | Rechtsgrundlage, etwa die Entschädigungssatzung. |

Beispiel 1:

```json
{
  "name": "Fraktionsvorsitz",
  "amount": "150,00",
  "legal_basis": "§ 3 Entschädigungssatzung"
}
```

### session.monthly_rate.delete v1

**Monatspauschale löschen.** Die Verwaltung löscht eine Pauschale, solange nichts abgerechnet ist; sonst 409 (deaktivieren). Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.monthly_rate.delete/v1.json`](../mandari/hub/contracts/schemas/session.monthly_rate.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `monthly_rate` | ja | Zeichenkette (uuid) | Kennung der Monatspauschale. |

Beispiel 1:

```json
{
  "monthly_rate": "1b2c3d4e-5f6a-4b7c-9d8e-0f1a2b3c4d5e"
}
```

### session.monthly_rate.unassign v1

**Zuordnung einer Monatspauschale entfernen.** Die Verwaltung entfernt eine Zuordnung; bereits abgerechnete Monate bleiben bestehen. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.monthly_rate.unassign/v1.json`](../mandari/hub/contracts/schemas/session.monthly_rate.unassign/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `assignment` | ja | Zeichenkette (uuid) | Kennung der Zuordnung. |

Beispiel 1:

```json
{
  "assignment": "6f7a8b9c-0d1e-4f2a-8b3c-4d5e6f7a8b9c"
}
```

### session.monthly_rate.update v1

**Monatspauschale ändern.** Die Verwaltung ändert Bezeichnung, Betrag, Rechtsgrundlage oder ob die Pauschale aktiv ist; nur die genannten Felder. Bereits erzeugte Posten behalten ihren Betrag. Ungültige Beträge, Konten oder doppelte Namen ergeben 422 unzulaessig mit einem ganzen Satz in detail. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.monthly_rate.update/v1.json`](../mandari/hub/contracts/schemas/session.monthly_rate.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `monthly_rate` | ja | Zeichenkette (uuid) | Kennung der Monatspauschale. |
| `name` | nein | Zeichenkette (höchstens 200 Zeichen) | Bezeichnung der Pauschale. |
| `amount` | nein | Zeichenkette (höchstens 20 Zeichen) | Betrag in Euro wie auf der Seite, etwa 12,50 oder 12.50; höchstens zwei Nachkommastellen. |
| `legal_basis` | nein | Zeichenkette (höchstens 200 Zeichen) | Rechtsgrundlage, etwa die Entschädigungssatzung. |
| `is_active` | nein | Wahrheitswert | Nur aktive Pauschalen werden abgerechnet. |

Beispiel 1:

```json
{
  "monthly_rate": "1b2c3d4e-5f6a-4b7c-9d8e-0f1a2b3c4d5e",
  "amount": "155,00"
}
```

Beispiel 2:

```json
{
  "monthly_rate": "1b2c3d4e-5f6a-4b7c-9d8e-0f1a2b3c4d5e",
  "is_active": false
}
```

### session.numbering_preset.apply v1

**Voreinstellung für Nummernkreise übernehmen.** Verbreitete Praxis übernehmen: passende Kreise werden reaktiviert und behalten ihre Zählerstände, alle anderen deaktiviert, nie gelöscht. Kreise einzelner Körperschaften bleiben unberührt. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.numbering_preset.apply/v1.json`](../mandari/hub/contracts/schemas/session.numbering_preset.apply/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `preset` | ja | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) | Code der Voreinstellung, etwa standard, stadtstaat_bezirk oder gemeinde; unbekannt 422. |

Beispiel 1:

```json
{
  "preset": "standard"
}
```

Beispiel 2:

```json
{
  "preset": "gemeinde"
}
```

### session.numberrange.advance v1

**Nächste Nummer setzen.** Nächste laufende Nummer im aktuellen Zählerbereich, nur aufwärts, etwa beim Umstieg aus einem Altsystem. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.numberrange.advance/v1.json`](../mandari/hub/contracts/schemas/session.numberrange.advance/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `range` | ja | Zeichenkette (uuid) | Kennung des Nummernkreises. |
| `next_number` | ja | Ganzzahl (… bis 999999999) | Nächste laufende Nummer, mindestens 1. |

Beispiel 1:

```json
{
  "range": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "next_number": 2615
}
```

### session.numberrange.create v1

**Nummernkreis anlegen.** Die Verwaltung legt einen Nummernkreis an. Das Muster muss zum Zählerbereich passen. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.numberrange.create/v1.json`](../mandari/hub/contracts/schemas/session.numberrange.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 100 Zeichen) | Name des Nummernkreises, etwa Drucksachen. |
| `prefix` | nein | Zeichenkette (höchstens 20 Zeichen) | Wert des Platzhalters {prefix}. |
| `pattern` | ja | Zeichenkette (höchstens 100 Zeichen) | Muster der Nummer mit genau einmal {lfd} bzw. {lfd:4}; dazu {jahr}, {jj}, {wp}, {prefix}, {gremium}, {amt}, {koerperschaft}. |
| `reset` | ja | Code: `yearly`, `term`, `never` | Zähler je Jahr, je Wahlperiode oder fortlaufend. |
| `sub_pattern` | nein | Zeichenkette (höchstens 60 Zeichen) | Muster mit genau einmal {parent} und {sub} bzw. {sub:2}. |
| `assign_on` | nein | Code: `create`, `release` | Beim Speichern oder bei der Freigabe. |
| `paper_types` | nein | Liste aus Code: `proposal`, `report`, `motion`, `inquiry`, `major_inquiry`, `answer`, `recommendation`, `amendment`, `resolution`, `bylaw`, `budget`, `other` (0 bis 12 Einträge) | Vorlagenarten dieses Kreises; leer: alle ohne eigenen Kreis. |
| `is_active` | nein | Wahrheitswert | Nur aktive Kreise vergeben Nummern. |
| `body` | nein | Zeichenkette oder null (uuid) | Kennung der Körperschaft; null: alle Körperschaften. |

Beispiel 1:

```json
{
  "name": "Drucksachen",
  "pattern": "{jj}-{lfd:4}",
  "reset": "term",
  "assign_on": "create",
  "paper_types": [
    "proposal",
    "report"
  ],
  "is_active": true
}
```

### session.numberrange.update v1

**Nummernkreis ändern.** Nur die genannten Felder ändern sich. Hat der Kreis schon Nummern vergeben, bleiben Muster, Zählerbereich und Körperschaft (409). Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.numberrange.update/v1.json`](../mandari/hub/contracts/schemas/session.numberrange.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `range` | ja | Zeichenkette (uuid) | Kennung des Nummernkreises. |
| `name` | nein | Zeichenkette (höchstens 100 Zeichen) | Name des Nummernkreises, etwa Drucksachen. |
| `prefix` | nein | Zeichenkette (höchstens 20 Zeichen) | Wert des Platzhalters {prefix}. |
| `pattern` | nein | Zeichenkette (höchstens 100 Zeichen) | Muster der Nummer mit genau einmal {lfd} bzw. {lfd:4}; dazu {jahr}, {jj}, {wp}, {prefix}, {gremium}, {amt}, {koerperschaft}. |
| `reset` | nein | Code: `yearly`, `term`, `never` | Zähler je Jahr, je Wahlperiode oder fortlaufend. |
| `sub_pattern` | nein | Zeichenkette (höchstens 60 Zeichen) | Muster mit genau einmal {parent} und {sub} bzw. {sub:2}. |
| `assign_on` | nein | Code: `create`, `release` | Beim Speichern oder bei der Freigabe. |
| `paper_types` | nein | Liste aus Code: `proposal`, `report`, `motion`, `inquiry`, `major_inquiry`, `answer`, `recommendation`, `amendment`, `resolution`, `bylaw`, `budget`, `other` (0 bis 12 Einträge) | Vorlagenarten dieses Kreises; leer: alle ohne eigenen Kreis. |
| `is_active` | nein | Wahrheitswert | Nur aktive Kreise vergeben Nummern. |
| `body` | nein | Zeichenkette oder null (uuid) | Kennung der Körperschaft; null: alle Körperschaften. |

Beispiel 1:

```json
{
  "range": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "assign_on": "release"
}
```

Beispiel 2:

```json
{
  "range": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "is_active": false
}
```

### session.oparl_access.save v1

**OParl-Schnittstelle freischalten oder sperren.** Die Verwaltung schaltet die OParl-Schnittstelle des Mandanten frei (öffentliche Daten sind ab sofort abrufbar) oder nimmt die Freischaltung zurück (die Schnittstelle antwortet wieder mit 404). Zurücknehmen geht nur, solange der Mandant nicht im Bürgerportal veröffentlicht, sonst 409. Die Quittung nennt den Stand (freigeschaltet, gesperrt oder unveraendert). Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.oparl_access.save/v1.json`](../mandari/hub/contracts/schemas/session.oparl_access.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `public` | ja | Wahrheitswert | true schaltet die Schnittstelle frei, false nimmt die Freischaltung zurück. |

Beispiel 1:

```json
{
  "public": true
}
```

Beispiel 2:

```json
{
  "public": false
}
```

### session.oparl_license.save v1

**Lizenz der offenen Daten festlegen.** Die Verwaltung legt die Lizenz der offenen Daten fest (OParl license an System und Körperschaft). Zur Auswahl stehen Datenlizenz Deutschland Zero 2.0 und Namensnennung 2.0, CC0 1.0 und CC BY 4.0, jeweils als Adresse der Lizenz; leer heißt keine Angabe. Eine andere Lizenz ergibt 422 unzulaessig. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.oparl_license.save/v1.json`](../mandari/hub/contracts/schemas/session.oparl_license.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `license` | ja | Zeichenkette (höchstens 200 Zeichen) | Adresse der Lizenz, z. B. https://www.govdata.de/dl-de/zero-2-0; leer für keine Angabe. |

Beispiel 1:

```json
{
  "license": "https://www.govdata.de/dl-de/zero-2-0"
}
```

Beispiel 2:

```json
{
  "license": ""
}
```

### session.organization.create v1

**Gremium anlegen.** Die Verwaltung legt ein Gremium an: Rat, Ausschuss, Ortsrat, Beirat, Fraktion oder Amt. Ohne Angabe gelten die Vorgaben des Modells. Geprüft wird wie im Formular der Seite (Sitzungsgeld nicht negativ, Ende nicht vor dem Beginn, kein Kreis über das übergeordnete Gremium, übergeordnetes Gremium in derselben Körperschaft); Verstöße kommen als 422 unzulaessig mit dem Satz der Seite am Feld. Erzeugt ris.organization.changed. Recht im Mandanten: Gremien verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.organization.create/v1.json`](../mandari/hub/contracts/schemas/session.organization.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `body` | nein | Zeichenkette oder null (uuid) | Kennung der Körperschaft im Mandanten. Wirkt erst, wenn der Mandant mehr als eine aktive Körperschaft führt; ohne Angabe beim Anlegen gilt die Standardkörperschaft. Ämter gehören immer zur Standardkörperschaft, und hängen Sitzungen oder Vorlagen am Gremium, bleibt seine Körperschaft fest. |
| `name` | ja | Zeichenkette (höchstens 500 Zeichen) | Name des Gremiums, etwa Ausschuss für Stadtentwicklung. |
| `short_name` | nein | Zeichenkette (höchstens 100 Zeichen) | Kurzname, etwa StEA; leer, wenn keiner. |
| `organization_type` | nein | Code: `committee`, `council`, `local_council`, `faction`, `group`, `advisory`, `youth_council`, `commission`, `department`, `other` | Art des Gremiums (Vorgabe: committee, Ausschuss). |
| `committee_kind` | nein | Code: ``, `main`, `finance`, `audit`, `special`, `ordinary` | Für Sitzungsformate: main (Hauptausschuss), finance, audit, special (nach besonderen Rechtsvorschriften), ordinary (keine besondere Art); leer: nicht eingeordnet. |
| `remote_local_rule` | nein | Code: ``, `excluded` | Abweichung der Hauptsatzung: excluded (keine Zuschaltung); leer: wie im Landesprofil. |
| `publicity` | nein | Code: ``, `public`, `non_public` | Vorgabe für neue Sitzungen: public, non_public; leer: nach Landesrecht und Geschäftsordnung. |
| `publish_dates` | nein | Wahrheitswert | Datum, Uhrzeit und Gremium erscheinen in der OParl-Schnittstelle und im Bürgerportal, ohne Tagesordnung, Ort und Unterlagen. |
| `parent` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Gremiums im Mandanten, nicht das Gremium selbst oder eines seiner Untergremien; null, wenn keines. |
| `meeting_frequency` | nein | Zeichenkette (höchstens 100 Zeichen) | Etwa monatlich, 6-wöchentlich, nach Bedarf. |
| `invitation_period_days` | nein | Ganzzahl (0 bis 2147483647) | Frist zwischen Ladung und Sitzung nach der Geschäftsordnung (Vorgabe: 7). |
| `target_member_count` | nein | Ganzzahl oder null (0 bis 2147483647) | Sollzahl der Mitglieder; null, wenn nicht festgelegt. |
| `default_meeting_location` | nein | Zeichenkette (höchstens 255 Zeichen) | Ort, den neue Sitzungen vorbelegt bekommen. |
| `default_meeting_start_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit HH:MM, die neue Sitzungen vorbelegt bekommen; null, wenn keine. |
| `allowance_amount` | nein | Zeichenkette (höchstens 12 Zeichen) | Sitzungsgeld in Euro je Sitzung mit Punkt als Dezimaltrennzeichen, etwa 25.00; nie negativ (Vorgabe: 0.00). |
| `start_date` | nein | Zeichenkette oder null (date) | Erster Tag des Gremiums; null, wenn nicht angegeben. |
| `end_date` | nein | Zeichenkette oder null (date) | Letzter Tag des Gremiums, nicht vor dem Startdatum; null, wenn nicht angegeben. |
| `is_active` | nein | Wahrheitswert | Aktiv (Vorgabe) oder deaktiviert. |

Beispiel 1:

```json
{
  "name": "Ausschuss für Stadtentwicklung",
  "short_name": "StEA",
  "organization_type": "committee",
  "committee_kind": "ordinary",
  "invitation_period_days": 7,
  "default_meeting_start_time": "17:00",
  "allowance_amount": "25.00"
}
```

### session.organization.set_active v1

**Gremium aktivieren oder deaktivieren.** Die Verwaltung deaktiviert ein Gremium statt es zu löschen (die Historie bleibt) oder aktiviert es wieder. Recht im Mandanten: Gremien verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.organization.set_active/v1.json`](../mandari/hub/contracts/schemas/session.organization.set_active/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `organization` | ja | Zeichenkette (uuid) | Kennung des Gremiums. |
| `active` | ja | Wahrheitswert | Aktiv (true) oder deaktiviert (false). |

Beispiel 1:

```json
{
  "organization": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "active": false
}
```

### session.organization.update v1

**Gremium ändern.** Die Verwaltung ändert Angaben eines Gremiums, auch Sitzungsturnus, Ladungsfrist und Mitgliederzahl. Nur die genannten Felder ändern sich. Geprüft wird wie im Formular der Seite (Sitzungsgeld nicht negativ, Ende nicht vor dem Beginn, kein Kreis über das übergeordnete Gremium, übergeordnetes Gremium in derselben Körperschaft); Verstöße kommen als 422 unzulaessig mit dem Satz der Seite am Feld. Erzeugt ris.organization.changed. Recht im Mandanten: Gremien verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.organization.update/v1.json`](../mandari/hub/contracts/schemas/session.organization.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `organization` | ja | Zeichenkette (uuid) | Kennung des Gremiums (aus der Quittung beim Anlegen). |
| `body` | nein | Zeichenkette oder null (uuid) | Kennung der Körperschaft im Mandanten. Wirkt erst, wenn der Mandant mehr als eine aktive Körperschaft führt; ohne Angabe beim Anlegen gilt die Standardkörperschaft. Ämter gehören immer zur Standardkörperschaft, und hängen Sitzungen oder Vorlagen am Gremium, bleibt seine Körperschaft fest. |
| `name` | nein | Zeichenkette (höchstens 500 Zeichen) | Name des Gremiums, etwa Ausschuss für Stadtentwicklung. |
| `short_name` | nein | Zeichenkette (höchstens 100 Zeichen) | Kurzname, etwa StEA; leer, wenn keiner. |
| `organization_type` | nein | Code: `committee`, `council`, `local_council`, `faction`, `group`, `advisory`, `youth_council`, `commission`, `department`, `other` | Art des Gremiums (Vorgabe: committee, Ausschuss). |
| `committee_kind` | nein | Code: ``, `main`, `finance`, `audit`, `special`, `ordinary` | Für Sitzungsformate: main (Hauptausschuss), finance, audit, special (nach besonderen Rechtsvorschriften), ordinary (keine besondere Art); leer: nicht eingeordnet. |
| `remote_local_rule` | nein | Code: ``, `excluded` | Abweichung der Hauptsatzung: excluded (keine Zuschaltung); leer: wie im Landesprofil. |
| `publicity` | nein | Code: ``, `public`, `non_public` | Vorgabe für neue Sitzungen: public, non_public; leer: nach Landesrecht und Geschäftsordnung. |
| `publish_dates` | nein | Wahrheitswert | Datum, Uhrzeit und Gremium erscheinen in der OParl-Schnittstelle und im Bürgerportal, ohne Tagesordnung, Ort und Unterlagen. |
| `parent` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Gremiums im Mandanten, nicht das Gremium selbst oder eines seiner Untergremien; null, wenn keines. |
| `meeting_frequency` | nein | Zeichenkette (höchstens 100 Zeichen) | Etwa monatlich, 6-wöchentlich, nach Bedarf. |
| `invitation_period_days` | nein | Ganzzahl (0 bis 2147483647) | Frist zwischen Ladung und Sitzung nach der Geschäftsordnung (Vorgabe: 7). |
| `target_member_count` | nein | Ganzzahl oder null (0 bis 2147483647) | Sollzahl der Mitglieder; null, wenn nicht festgelegt. |
| `default_meeting_location` | nein | Zeichenkette (höchstens 255 Zeichen) | Ort, den neue Sitzungen vorbelegt bekommen. |
| `default_meeting_start_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit HH:MM, die neue Sitzungen vorbelegt bekommen; null, wenn keine. |
| `allowance_amount` | nein | Zeichenkette (höchstens 12 Zeichen) | Sitzungsgeld in Euro je Sitzung mit Punkt als Dezimaltrennzeichen, etwa 25.00; nie negativ (Vorgabe: 0.00). |
| `start_date` | nein | Zeichenkette oder null (date) | Erster Tag des Gremiums; null, wenn nicht angegeben. |
| `end_date` | nein | Zeichenkette oder null (date) | Letzter Tag des Gremiums, nicht vor dem Startdatum; null, wenn nicht angegeben. |
| `is_active` | nein | Wahrheitswert | Aktiv (Vorgabe) oder deaktiviert. |

Beispiel 1:

```json
{
  "organization": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "invitation_period_days": 14,
  "target_member_count": 15
}
```

### session.paper.approve v1

**Vorlage freigeben.** Eine Vorlage in Prüfung wird freigegeben, erst nach vollständiger Mitzeichnung (sonst 409). Es gelten das Vier-Augen-Prinzip und Vertretungen (Verstoß 403); die Freigabe vergibt ggf. die Nummer und veröffentlicht eine öffentliche Vorlage. Die Quittung nennt die vertretene Person, wenn in Vertretung freigegeben wurde. Recht im Mandanten: Vorlagen freigeben. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paper.approve/v1.json`](../mandari/hub/contracts/schemas/session.paper.approve/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d"
}
```

### session.paper.create v1

**Vorlage anlegen.** Die Verwaltung legt eine Vorlage im Entwurf an; die Nummer vergibt der Nummernkreis beim Speichern oder bei der Freigabe. Federführendes Gremium und Körperschaft müssen zusammenpassen. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Die Quittung nennt die Kennung der Vorlage. Recht im Mandanten: Vorlagen erstellen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paper.create/v1.json`](../mandari/hub/contracts/schemas/session.paper.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `body` | nein | Zeichenkette oder null (uuid) | Kennung der Körperschaft (Issue #756); null folgt dem federführenden Gremium. Fest, sobald die Vorlage ihre Nummer hat. |
| `reference` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Nummer von Hand für Altbestände aus einem Vorsystem; nur vor der Vergabe und nur mit dem Recht Einstellungen verwalten. Leer: Die Nummer vergibt der Nummernkreis. |
| `name` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff der Vorlage. |
| `paper_type` | nein | Code: `proposal`, `report`, `motion`, `inquiry`, `major_inquiry`, `answer`, `recommendation`, `amendment`, `resolution`, `bylaw`, `budget`, `other` | Art der Vorlage; ohne Angabe Beschlussvorlage. |
| `kind` | nein | Zeichenkette oder null (uuid) | Kennung einer Vorlagenart des Mandanten (Issue #150); setzt auch die Grundart. Leer: erste aktive Art zur Grundart. |
| `main_text` | nein, Inhalt | Zeichenkette (höchstens 1000000 Zeichen) | Sachverhalt bzw. Begründung (HTML aus dem Editor). |
| `resolution_text` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Beschlussvorschlag (HTML aus dem Editor). |
| `is_public` | nein | Wahrheitswert | Öffentliche Vorlage; nichtöffentlich nur, wenn kein öffentlicher TOP sie zeigt. |
| `is_confidential` | nein | Wahrheitswert | Vertraulich: Die Vorlage sieht nur der benannte Kreis, zuerst die Person, die sie anlegt. Ohne is_public nichtöffentlich, mit is_public true 422. |
| `date` | nein | Zeichenkette oder null (date) | Datum der Vorlage. |
| `deadline` | nein | Zeichenkette oder null (date) | Frist der Vorlage. |
| `main_organization` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Gremiums. |
| `local_councils` | nein | Liste aus Zeichenkette (uuid) (0 bis 200 Einträge) | Kennungen der Ortsräte (auch Ortschaften mit Ortsvorsteherin oder Ortsvorsteher), deren Angelegenheiten die Vorlage betrifft. Deren Mandatstragende sehen sie, sobald sie auf einer versandten Tagesordnung steht, auch nichtöffentlich, nie vertraulich (Issue #761). Die Liste ersetzt die bisherige. |
| `lead_department` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Amts bzw. Fachbereichs. |
| `has_financial_impact` | nein | Wahrheitswert oder null | Hat die Vorlage finanzielle Auswirkungen? Pflichtangabe vor der Vorlage zur Freigabe; null: noch nicht erfasst. |
| `financial_impact_note` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Höhe, Haushaltsstelle, Deckung. |
| `originator_organization` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Gremiums. |
| `originator_person` | nein | Zeichenkette oder null (uuid) | Kennung einer aktiven Person. |

Beispiel 1:

```json
{
  "name": "Radweg an der Hauptstraße",
  "paper_type": "proposal",
  "main_text": "<p>Die Verwaltung schlägt vor …</p>",
  "resolution_text": "<p>Der Rat beschließt …</p>",
  "is_public": true,
  "date": "2026-11-30",
  "main_organization": "3f6c2a1e-8b4d-4c7a-9e2f-1a5b7c9d0e3f",
  "has_financial_impact": false
}
```

Beispiel 2:

```json
{
  "name": "Anfrage zur Schulwegsicherung",
  "paper_type": "inquiry"
}
```

### session.paper.derive v1

**Unternummer anlegen.** Die Verwaltung legt zu einer Vorlage mit Nummer eine Ergänzung, Neufassung, einen Änderungsantrag, eine Antwort oder eine Beschlussempfehlung an; sie bekommt sofort die Unternummer (etwa 22-0593.1). Ohne Nummer der Bezugsvorlage 409. Die Quittung nennt die Kennung der neuen Vorlage. Recht im Mandanten: Vorlagen erstellen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paper.derive/v1.json`](../mandari/hub/contracts/schemas/session.paper.derive/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Bezugsvorlage. |
| `relation_type` | ja | Code: `supplement`, `revision`, `amendment`, `answer`, `recommendation` | Ergänzung, Neufassung, Änderungsantrag, Antwort oder Empfehlung. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "relation_type": "supplement"
}
```

### session.paper.reject v1

**Vorlage zurückweisen.** Eine Vorlage in Prüfung geht mit Anmerkungen zurück in den Entwurf; die erstellende Person erhält eine E-Mail. Vertretungen gelten wie bei der Freigabe. Recht im Mandanten: Vorlagen freigeben. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paper.reject/v1.json`](../mandari/hub/contracts/schemas/session.paper.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `comment` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Anmerkung zur Zurückweisung; steht in der E-Mail und im Prüfprotokoll. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "comment": "Bitte die Kostenschätzung ergänzen."
}
```

Beispiel 2:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d"
}
```

### session.paper.save_content v1

**Dokument einer Vorlage speichern.** Die Verwaltung speichert das Dokument einer Vorlage aus dem Vorlageneditor: Abschnitte der Hausvorlage als HTML. Der Server bereinigt es über die Positivliste des Editors, setzt es in der Gliederung der Vorlagenart neu zusammen und leitet Sachverhalt, Beschlussvorschlag und Erläuterung der finanziellen Auswirkungen als Klartext daraus ab. Ab der Vorlage zur Freigabe ist der Inhalt festgeschrieben (409). Nennt der Editor den Stand, auf dem seine Änderung aufbaut, und hat inzwischen jemand anderes gespeichert, lehnt der Server ebenfalls ab (409), statt die fremde Änderung zu überschreiben. Recht im Mandanten: Vorlagen bearbeiten. Die Quittung nennt die Vorlage und leere Pflichtabschnitte. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paper.save_content/v1.json`](../mandari/hub/contracts/schemas/session.paper.save_content/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `content_html` | ja, Inhalt | Zeichenkette (höchstens 5000000 Zeichen) | Abschnitte als &lt;section data-abschnitt="…"&gt; mit gesperrter Überschrift &lt;h2 data-abschnitt-titel&gt; und Inhalt aus dem Editor; Platzhalter als &lt;span data-platzhalter="…"&gt;. |
| `stand` | nein | Zeichenkette (Muster `^[0-9a-f]{16}$`) | Prüfwert des Dokuments, auf dem die Änderung aufbaut, wie ihn der Editor beim Öffnen und nach jedem Speichern erhält. Ohne Angabe speichert der Server ohne diese Prüfung. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "content_html": "<section data-abschnitt=\"beschlussvorschlag\"><h2 data-abschnitt-titel=\"\">Beschlussvorschlag</h2><p>Der Rat beschließt die Sanierung.</p></section><section data-abschnitt=\"sachverhalt\"><h2 data-abschnitt-titel=\"\">Sachverhalt</h2><p>Die Vorlage <span data-platzhalter=\"vorlagennummer\">V/0001/2027</span> …</p></section>",
  "stand": "3f9a0c1e7b2d4a68"
}
```

### session.paper.submit v1

**Vorlage zur Freigabe vorlegen.** Ein Entwurf geht in die Prüfung; die Mitzeichnungskette entsteht aus den Regeln des Mandanten, und alle Freigabeberechtigten erhalten eine E-Mail. Vorher muss feststehen, ob die Vorlage finanzielle Auswirkungen hat (sonst 409). Die Quittung nennt die Zahl der Mitzeichnungen. Recht im Mandanten: Vorlagen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paper.submit/v1.json`](../mandari/hub/contracts/schemas/session.paper.submit/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d"
}
```

### session.paper.update v1

**Vorlage ändern.** Die Verwaltung ändert eine Vorlage; nur die genannten Felder ändern sich. Ab der Vorlage zur Freigabe ist der Inhalt (Betreff, Art, Texte, finanzielle Auswirkungen) festgeschrieben. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Recht im Mandanten: Vorlagen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paper.update/v1.json`](../mandari/hub/contracts/schemas/session.paper.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `body` | nein | Zeichenkette oder null (uuid) | Kennung der Körperschaft (Issue #756); null folgt dem federführenden Gremium. Fest, sobald die Vorlage ihre Nummer hat. |
| `reference` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Nummer von Hand für Altbestände aus einem Vorsystem; nur vor der Vergabe und nur mit dem Recht Einstellungen verwalten. Leer: Die Nummer vergibt der Nummernkreis. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff der Vorlage. |
| `paper_type` | nein | Code: `proposal`, `report`, `motion`, `inquiry`, `major_inquiry`, `answer`, `recommendation`, `amendment`, `resolution`, `bylaw`, `budget`, `other` | Art der Vorlage; ohne Angabe Beschlussvorlage. |
| `kind` | nein | Zeichenkette oder null (uuid) | Kennung einer Vorlagenart des Mandanten (Issue #150); setzt auch die Grundart. Leer: erste aktive Art zur Grundart. |
| `main_text` | nein, Inhalt | Zeichenkette (höchstens 1000000 Zeichen) | Sachverhalt bzw. Begründung (HTML aus dem Editor). |
| `resolution_text` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Beschlussvorschlag (HTML aus dem Editor). |
| `is_public` | nein | Wahrheitswert | Öffentliche Vorlage; nichtöffentlich nur, wenn kein öffentlicher TOP sie zeigt. |
| `is_confidential` | nein | Wahrheitswert | Vertraulich: Die Vorlage und ihre TOPs sieht nur der benannte Kreis (session.confidential_access.save). Vertraulich ist nie öffentlich (422). Wird die Stufe aufgehoben, bleiben Fassungen aus der vertraulichen Zeit dem Kreis vorbehalten. |
| `date` | nein | Zeichenkette oder null (date) | Datum der Vorlage. |
| `deadline` | nein | Zeichenkette oder null (date) | Frist der Vorlage. |
| `main_organization` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Gremiums. |
| `local_councils` | nein | Liste aus Zeichenkette (uuid) (0 bis 200 Einträge) | Kennungen der Ortsräte (auch Ortschaften mit Ortsvorsteherin oder Ortsvorsteher), deren Angelegenheiten die Vorlage betrifft. Deren Mandatstragende sehen sie, sobald sie auf einer versandten Tagesordnung steht, auch nichtöffentlich, nie vertraulich (Issue #761). Die Liste ersetzt die bisherige. |
| `lead_department` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Amts bzw. Fachbereichs. |
| `has_financial_impact` | nein | Wahrheitswert oder null | Hat die Vorlage finanzielle Auswirkungen? Pflichtangabe vor der Vorlage zur Freigabe; null: noch nicht erfasst. |
| `financial_impact_note` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Höhe, Haushaltsstelle, Deckung. |
| `originator_organization` | nein | Zeichenkette oder null (uuid) | Kennung eines aktiven Gremiums. |
| `originator_person` | nein | Zeichenkette oder null (uuid) | Kennung einer aktiven Person. |
| `status` | nein | Code: `draft`, `review`, `approved`, `scheduled`, `completed`, `withdrawn` | Neuer Status. Der Status wechselt über den Freigabelauf; hier nur Abschluss und Rücknahme einer freigegebenen Vorlage und die Rückkehr einer zurückgezogenen in den Entwurf. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "deadline": "2026-12-15"
}
```

Beispiel 2:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "status": "completed"
}
```

### session.paperkind.create v1

**Vorlagenart anlegen.** Die Verwaltung legt eine Vorlagenart zu einer Grundart an, mit Kürzel, Bezeichnung, Nummernkreis, Hausvorlage, Abschnitten, Pflichtabschnitten und -angaben und Standard-Beratungsfolge. Die Grundart bleibt danach fest. Recht im Mandanten: Einstellungen verwalten. Die Quittung nennt die Kennung der Art. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.paperkind.create/v1.json`](../mandari/hub/contracts/schemas/session.paperkind.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper_type` | ja | Code: `proposal`, `report`, `motion`, `inquiry`, `major_inquiry`, `answer`, `recommendation`, `amendment`, `resolution`, `bylaw`, `budget`, `other` | Feste Grundart, die als Schlüssel an der Vorlage und in OParl steht. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Bezeichnung der Art, z. B. Ergänzungsvorlage; leer: Bezeichnung der Grundart. |
| `short_name` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Kürzel der Art, z. B. BV; leer: Kürzel der Grundart. |
| `number_range` | nein | Zeichenkette oder null (uuid) | Kennung eines Nummernkreises des Mandanten; leer: Nummernkreis nach Grundart und Körperschaft. |
| `house_template` | nein | Zeichenkette oder null (uuid) | Kennung einer Hausvorlage des Mandanten; leer: Standard-Hausvorlage. |
| `sections` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z_]{0,39}$`) (0 bis 20 Einträge) | Kennungen der Abschnitte des Dokuments in ihrer Reihenfolge (aus der Gliederung der Hausvorlage); null: Vorgabe der Grundart. |
| `required_sections` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z_]{0,39}$`) (0 bis 20 Einträge) | Abschnitte, die vor der Vorlage zur Freigabe ausgefüllt sein müssen (zusätzlich zu den Pflichtabschnitten der Hausvorlage); null: keine weiteren. |
| `required_fields` | nein | Liste aus Code: `date`, `deadline`, `main_organization`, `lead_department`, `originator_organization`, `has_financial_impact` (0 bis 6 Einträge) | Angaben, die vor der Vorlage zur Freigabe gesetzt sein müssen; null: keine. |
| `consultations` | nein | Liste aus Objekt (0 bis 12 Einträge) | Stationen, die eine neue Vorlage dieser Art bekommt: Gremium und Rolle; null: keine. |
| `consultations[].organization` | ja | Zeichenkette (uuid) | Kennung eines Gremiums des Mandanten. |
| `consultations[].role` | nein | Code: `preliminary`, `hearing`, `decision`, `information` | Vorberatung, Anhörung, Entscheidung oder Kenntnisnahme; ohne Angabe Vorberatung. |
| `order` | nein | Ganzzahl (0 bis 999) | Position in der Auswahl, aufsteigend. |
| `is_active` | nein | Wahrheitswert | Nur aktive Arten stehen beim Anlegen einer Vorlage zur Wahl. |

Beispiel 1:

```json
{
  "paper_type": "proposal",
  "name": "Ergänzungsvorlage",
  "short_name": "EV",
  "sections": [
    "beschlussvorschlag",
    "sachverhalt"
  ],
  "required_fields": [
    "lead_department"
  ]
}
```

Beispiel 2:

```json
{
  "paper_type": "motion",
  "consultations": [
    {
      "organization": "3c2b1a09-8f7e-4d6c-9b5a-4e3d2c1b0a9f",
      "role": "decision"
    }
  ]
}
```

### session.paperkind.update v1

**Vorlagenart ändern.** Die Verwaltung ändert eine Vorlagenart; nur die genannten Felder ändern sich, die Grundart bleibt. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.paperkind.update/v1.json`](../mandari/hub/contracts/schemas/session.paperkind.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paperkind` | ja | Zeichenkette (uuid) | Kennung der Vorlagenart. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Bezeichnung der Art, z. B. Ergänzungsvorlage; leer: Bezeichnung der Grundart. |
| `short_name` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Kürzel der Art, z. B. BV; leer: Kürzel der Grundart. |
| `number_range` | nein | Zeichenkette oder null (uuid) | Kennung eines Nummernkreises des Mandanten; leer: Nummernkreis nach Grundart und Körperschaft. |
| `house_template` | nein | Zeichenkette oder null (uuid) | Kennung einer Hausvorlage des Mandanten; leer: Standard-Hausvorlage. |
| `sections` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z_]{0,39}$`) (0 bis 20 Einträge) | Kennungen der Abschnitte des Dokuments in ihrer Reihenfolge (aus der Gliederung der Hausvorlage); null: Vorgabe der Grundart. |
| `required_sections` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z_]{0,39}$`) (0 bis 20 Einträge) | Abschnitte, die vor der Vorlage zur Freigabe ausgefüllt sein müssen (zusätzlich zu den Pflichtabschnitten der Hausvorlage); null: keine weiteren. |
| `required_fields` | nein | Liste aus Code: `date`, `deadline`, `main_organization`, `lead_department`, `originator_organization`, `has_financial_impact` (0 bis 6 Einträge) | Angaben, die vor der Vorlage zur Freigabe gesetzt sein müssen; null: keine. |
| `consultations` | nein | Liste aus Objekt (0 bis 12 Einträge) | Stationen, die eine neue Vorlage dieser Art bekommt: Gremium und Rolle; null: keine. |
| `consultations[].organization` | ja | Zeichenkette (uuid) | Kennung eines Gremiums des Mandanten. |
| `consultations[].role` | nein | Code: `preliminary`, `hearing`, `decision`, `information` | Vorberatung, Anhörung, Entscheidung oder Kenntnisnahme; ohne Angabe Vorberatung. |
| `order` | nein | Ganzzahl (0 bis 999) | Position in der Auswahl, aufsteigend. |
| `is_active` | nein | Wahrheitswert | Nur aktive Arten stehen beim Anlegen einer Vorlage zur Wahl. |

Beispiel 1:

```json
{
  "paperkind": "5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b1a",
  "short_name": "BV",
  "required_sections": [
    "begruendung"
  ]
}
```

Beispiel 2:

```json
{
  "paperkind": "5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b1a",
  "is_active": false
}
```

### session.paperversion.create v1

**Fassung sichern.** Den aktuellen Stand einer Vorlage (Texte, Angaben, Anlagen) von Hand als Fassung festhalten. Die Quittung nennt Kennung und Nummer der Fassung. Recht im Mandanten: Vorlagen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paperversion.create/v1.json`](../mandari/hub/contracts/schemas/session.paperversion.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `note` | nein, Inhalt | Zeichenkette (höchstens 300 Zeichen) | Bemerkung zur Fassung. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "note": "Stand nach der Abstimmung mit dem Fachamt"
}
```

Beispiel 2:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d"
}
```

### session.paperversion.restore v1

**Fassung wiederherstellen.** Eine Fassung wird als neue Fassung wiederhergestellt, nur im Entwurf (sonst 409); die Historie bleibt. Gelöschte Anlagen entstehen nichtöffentlich neu, später hinzugefügte bleiben. Die Quittung nennt die neue Fassung und Hinweise nur mit Art und Kennungen (angabe_fehlt, inhalt_fehlt, wieder_angelegt, behalten). Recht im Mandanten: Vorlagen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.paperversion.restore/v1.json`](../mandari/hub/contracts/schemas/session.paperversion.restore/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `number` | ja | Ganzzahl (1 bis 1000000) | Nummer der Fassung, die wiederhergestellt wird. |

Beispiel 1:

```json
{
  "paper": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
  "number": 3
}
```

### session.payment.confirm v1

**SEPA-Datei als ausgezahlt bestätigen.** Die Kasse bestätigt von Hand, dass die Überweisungen einer SEPA-Datei ausgeführt sind, etwa ohne elektronischen Kontoauszug. Alle noch offenen Überweisungen der Datei und ihre Posten gelten danach als ausgezahlt; Rückläufer bleiben Rückläufer. Unbekannte Referenz: 404, nichts mehr offen: 409. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.payment.confirm/v1.json`](../mandari/hub/contracts/schemas/session.payment.confirm/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `reference` | ja | Zeichenkette (Muster `^SG-[0-9]{4}-[0-9]{4,8}$`) | Referenz der SEPA-Datei, z. B. SG-2026-0004. |
| `paid_on` | ja | Zeichenkette (date) | Tag der Ausführung, nicht in der Zukunft. |

Beispiel 1:

```json
{
  "reference": "SG-2026-0004",
  "paid_on": "2026-12-03"
}
```

### session.payment.import_statement v1

**Kontoauszug zu SEPA-Dateien übernehmen.** Die Kasse übernimmt die Buchungen eines Kontoauszugs (camt.053) zu den SEPA-Dateien von Sitzungsgeld und Monatspauschalen. Eine Belastung bestätigt die Überweisung als ausgezahlt, eine Gutschrift setzt sie und ihre Posten auf Rückläufer. Je Buchung steht entweder die Kennung der Überweisung (end_to_end_id) oder, wenn die Bank die Datei in einer Summe bucht, deren Referenz (reference). Der Betrag muss passen, sonst ändert sich nichts und die Quittung nennt die Kennung unter abweichend; unbekannte Kennungen stehen unter unbekannt. Wiederholt ändert der Befehl nichts. Es gehören nur Buchungen zu eigenen Dateien hinein, keine Namen und keine Bankverbindungen; der Kontoauszug selbst wird nicht gespeichert. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment.import_statement/v1.json`](../mandari/hub/contracts/schemas/session.payment.import_statement/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `bookings` | ja | Liste aus Objekt (1 bis 10000 Einträge) | Buchungen zu den eigenen Dateien, in beliebiger Reihenfolge. |
| `bookings[].booked_on` | ja | Zeichenkette (date) | Tag der Buchung auf dem Konto der Kommune. |
| `bookings[].amount` | ja | Zeichenkette (Muster `^[0-9]{1,10}[.][0-9]{2}$`) | Gebuchter Betrag in Euro, immer positiv. |
| `bookings[].direction` | ja | Code: `debit`, `credit` | debit: Belastung, die Zahlung ist ausgeführt; credit: Gutschrift, die Zahlung kam zurück. |
| `bookings[].end_to_end_id` | nein | Zeichenkette (Muster `^SG-[0-9]{4}-[0-9]{4,8}-[0-9]{4,8}$`) | Kennung der Überweisung aus der SEPA-Datei, z. B. SG-2026-0004-0001. |
| `bookings[].reference` | nein | Zeichenkette (Muster `^SG-[0-9]{4}-[0-9]{4,8}$`) | Referenz der SEPA-Datei, z. B. SG-2026-0004. |
| `bookings[].code` | nein | Code: `konto_aufgeloest`, `konto_ungueltig`, `konto_gesperrt`, `empfaenger_verstorben`, `sonstiger_grund` | Grund des Rückläufers nach den Rückgabegründen im SEPA-Verfahren; ohne Angabe sonstiger_grund. |

Beispiel 1:

```json
{
  "bookings": [
    {
      "booked_on": "2026-12-03",
      "amount": "75.00",
      "direction": "debit",
      "end_to_end_id": "SG-2026-0004-0001"
    },
    {
      "booked_on": "2026-12-07",
      "amount": "75.00",
      "direction": "credit",
      "end_to_end_id": "SG-2026-0004-0001",
      "code": "konto_aufgeloest"
    }
  ]
}
```

### session.payment.reissue v1

**Rückläufer noch einmal auszahlen.** Gibt die Posten eines Rückläufers ohne neues Konto noch einmal in die Genehmigung, etwa nach einem Irrtum der Bank. Sie verlieren ihre Referenz und kommen nach der Genehmigung in die nächste SEPA-Datei. Mit Vier-Augen-Prinzip genehmigt nicht, wer den Befehl sendet. Ohne offene Rückläufer: 409. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment.reissue/v1.json`](../mandari/hub/contracts/schemas/session.payment.reissue/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `transfer` | ja | Zeichenkette (uuid) | Kennung der Überweisung. |

Beispiel 1:

```json
{
  "transfer": "5d6e7f8a-9b0c-4d1e-8f2a-3b4c5d6e7f8a"
}
```

### session.payment.report_return v1

**Rückläufer einer Überweisung erfassen.** Eine Überweisung aus einer SEPA-Datei kam zurück: Sie und ihre Posten stehen auf Rückläufer. Ändert die Verwaltung danach das Konto der Person, gehen die Posten zurück in die Genehmigung; ohne neues Konto geht das mit session.payment.reissue. Schon erfasst: 409. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment.report_return/v1.json`](../mandari/hub/contracts/schemas/session.payment.report_return/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `transfer` | ja | Zeichenkette (uuid) | Kennung der Überweisung. |
| `returned_on` | ja | Zeichenkette (date) | Tag der Gutschrift, nicht in der Zukunft. |
| `code` | ja | Code: `konto_aufgeloest`, `konto_ungueltig`, `konto_gesperrt`, `empfaenger_verstorben`, `sonstiger_grund` | Grund nach den Rückgabegründen im SEPA-Verfahren (Liste: apps.session.models.RUECKLAEUFERCODES). |

Beispiel 1:

```json
{
  "transfer": "5d6e7f8a-9b0c-4d1e-8f2a-3b4c5d6e7f8a",
  "returned_on": "2026-12-07",
  "code": "konto_aufgeloest"
}
```

### session.payment_order.confirm_payment v1

**Zahlungsauftrag ausgezahlt.** Das Finanzverfahren hat den Beleg ausgeglichen (Zahlung ausgeführt): Der Auftrag und seine Posten stehen auf ausgezahlt. Wiederholt ändert sie nichts; passt sie nicht zum Stand des Auftrags, 409. Auslöser ist der Adapter der Datendrehscheibe (system:adapter.finanzverfahren.sap_s4) oder eine Anwendung mit dem Recht Sitzungsgeld verwalten, etwa die Integrationsplattform der Kommune. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment_order.confirm_payment/v1.json`](../mandari/hub/contracts/schemas/session.payment_order.confirm_payment/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `payment_order` | ja | Zeichenkette (uuid) | Kennung des Zahlungsauftrags (aus session.payment.ordered). |
| `paid_on` | ja | Zeichenkette (date) | Tag des Ausgleichs. |

Beispiel 1:

```json
{
  "payment_order": "4c5d6e7f-8a9b-4c0d-9e1f-2a3b4c5d6e7f",
  "paid_on": "2026-12-15"
}
```

### session.payment_order.confirm_transfer v1

**Zahlungsauftrag gebucht.** Das Finanzverfahren hat den Zahlungsauftrag als Beleg gebucht: Der Auftrag und seine Posten stehen auf übergeben, mit Belegnummer. Wiederholt ändert sie nichts; passt sie nicht zum Stand des Auftrags, 409. Auslöser ist der Adapter der Datendrehscheibe (system:adapter.finanzverfahren.sap_s4) oder eine Anwendung mit dem Recht Sitzungsgeld verwalten, etwa die Integrationsplattform der Kommune. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment_order.confirm_transfer/v1.json`](../mandari/hub/contracts/schemas/session.payment_order.confirm_transfer/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `payment_order` | ja | Zeichenkette (uuid) | Kennung des Zahlungsauftrags (aus session.payment.ordered). |
| `document` | ja | Zeichenkette (Muster `^[0-9A-Za-z][0-9A-Za-z/_.-]{0,39}$`) | Beleg im Finanzverfahren, z. B. Buchungskreis/Jahr/Beleg. |

Beispiel 1:

```json
{
  "payment_order": "4c5d6e7f-8a9b-4c0d-9e1f-2a3b4c5d6e7f",
  "document": "1010/2026/5100000123"
}
```

### session.payment_order.reject v1

**Zahlungsauftrag abgelehnt.** Das Finanzverfahren hat den Beleg abgelehnt (etwa Kreditor unbekannt oder Kontierung fehlt): Der Auftrag steht auf abgelehnt, seine Posten sind wieder genehmigt und offen, für eine neue Übergabe oder die SEPA-Datei. Wiederholt ändert sie nichts; passt sie nicht zum Stand des Auftrags, 409. Auslöser ist der Adapter der Datendrehscheibe (system:adapter.finanzverfahren.sap_s4) oder eine Anwendung mit dem Recht Sitzungsgeld verwalten, etwa die Integrationsplattform der Kommune. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment_order.reject/v1.json`](../mandari/hub/contracts/schemas/session.payment_order.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `payment_order` | ja | Zeichenkette (uuid) | Kennung des Zahlungsauftrags (aus session.payment.ordered). |
| `code` | ja | Code: `kreditor_unbekannt`, `kreditor_gesperrt`, `kontierung_fehlt`, `sap_abgelehnt`, `ausgeschaltet`, `anmeldung`, `abgelehnt`, `nur_https` | Fester Code ohne Inhalte, z. B. kreditor_unbekannt (Liste: apps.session.models.ABLEHNUNGSCODES). Nur endgültige Gründe: Ein unklarer Ausgang (Antwort nicht lesbar, nicht erreichbar, Zeitgrenze) ist keine Ablehnung, weil der Beleg entstanden sein kann. |

Beispiel 1:

```json
{
  "payment_order": "4c5d6e7f-8a9b-4c0d-9e1f-2a3b4c5d6e7f",
  "code": "kreditor_unbekannt"
}
```

### session.payment_order.report_return v1

**Rückläufer zum Zahlungsauftrag.** Die Zahlung kam zurück (Rückläufer): Der Auftrag und seine Posten stehen auf Rückläufer. Ändert die Verwaltung danach das Konto, gehen die Posten zurück in die Genehmigung. Wiederholt ändert sie nichts; passt sie nicht zum Stand des Auftrags, 409. Auslöser ist der Adapter der Datendrehscheibe (system:adapter.finanzverfahren.sap_s4) oder eine Anwendung mit dem Recht Sitzungsgeld verwalten, etwa die Integrationsplattform der Kommune. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.payment_order.report_return/v1.json`](../mandari/hub/contracts/schemas/session.payment_order.report_return/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `payment_order` | ja | Zeichenkette (uuid) | Kennung des Zahlungsauftrags (aus session.payment.ordered). |
| `code` | ja | Code: `konto_aufgeloest`, `konto_ungueltig`, `konto_gesperrt`, `empfaenger_verstorben`, `sonstiger_grund` | Fester Code ohne Inhalte nach den Rückgabegründen im SEPA-Verfahren, z. B. konto_aufgeloest (Liste: apps.session.models.RUECKLAEUFERCODES). |

Beispiel 1:

```json
{
  "payment_order": "4c5d6e7f-8a9b-4c0d-9e1f-2a3b4c5d6e7f",
  "code": "konto_aufgeloest"
}
```

### session.person.create v1

**Person anlegen.** Die Verwaltung legt eine Person an (Mandatsträger:in, sachkundige Bürger:in, Gast). Geprüft wird wie im Formular der Seite; Verstöße kommen als 422 unzulaessig mit dem Satz der Seite am Feld. Telefon, Adresse und Bankdaten liegen verschlüsselt. Erzeugt ris.person.changed. Recht im Mandanten: Gremien und Personen verwalten; Bankdaten nur mit „Sitzungsgeld verwalten“ (sonst 403, wenn der Inhalt sie nennt). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.person.create/v1.json`](../mandari/hub/contracts/schemas/session.person.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `title` | nein, Inhalt | Zeichenkette (höchstens 50 Zeichen) | Akademischer Titel, etwa Dr. |
| `form_of_address` | nein, Inhalt | Zeichenkette (höchstens 50 Zeichen) | Anrede, etwa Frau oder Herr. |
| `given_name` | ja, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Vorname. |
| `family_name` | ja, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Nachname. |
| `email` | nein, Inhalt | Zeichenkette (höchstens 254 Zeichen) | E-Mail-Adresse für Ladungen; leer, wenn keine. |
| `contact_publish` | nein | Wahrheitswert | Die E-Mail erscheint in der OParl-Schnittstelle; dann sind Datum und Nachweis der Einwilligung Pflicht. |
| `contact_consent_date` | nein | Zeichenkette oder null (date) | Datum der Einwilligung, nicht in der Zukunft. |
| `contact_consent_evidence` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Wo die Einwilligung zur Veröffentlichung der E-Mail nachgewiesen ist. |
| `delivery_channel` | nein | Code: `email`, `portal`, `letter` | Weg für Ladungen: E-Mail, Portal in mandari Work oder Brief. |
| `recording_objection` | nein | Wahrheitswert | Widerspruch gegen Bild- und Tonaufnahmen. |
| `recording_objection_date` | nein | Zeichenkette oder null (date) | Datum des Widerspruchs, nicht in der Zukunft. |
| `adult_from` | nein | Zeichenkette oder null (date) | Tag der Volljährigkeit, wenn sie noch bevorsteht (Ämter erst ab 18). |
| `is_active` | nein | Wahrheitswert | Aktive Personen erscheinen in Auswahllisten. |
| `start_date` | nein | Zeichenkette oder null (date) | Beginn des Mandats. |
| `end_date` | nein | Zeichenkette oder null (date) | Ende des Mandats, nicht vor dem Beginn. |
| `phone` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Telefonnummer; gespeichert verschlüsselt. |
| `address` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Postanschrift; gespeichert verschlüsselt. |
| `bank_account_holder` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Kontoinhaber/in für das Sitzungsgeld; verschlüsselt. |
| `bank_iban` | nein, Inhalt | Zeichenkette (höchstens 42 Zeichen) | IBAN für das Sitzungsgeld, Leerzeichen erlaubt; geprüft mit Prüfziffer. |
| `bank_bic` | nein, Inhalt | Zeichenkette (höchstens 15 Zeichen) | BIC mit 8 oder 11 Zeichen; leer, wenn keine. |

Beispiel 1:

```json
{
  "given_name": "Erika",
  "family_name": "Mustermann",
  "email": "erika@example.org"
}
```

Beispiel 2:

```json
{
  "given_name": "Max",
  "family_name": "Muster",
  "delivery_channel": "letter",
  "start_date": "2025-11-01",
  "phone": "0251 123456"
}
```

### session.person.deactivate v1

**Person deaktivieren.** Die Verwaltung deaktiviert eine Person statt sie zu löschen; Historie und Mitgliedschaften bleiben. Recht im Mandanten: Gremien und Personen verwalten; Bankdaten nur mit „Sitzungsgeld verwalten“ (sonst 403, wenn der Inhalt sie nennt). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.person.deactivate/v1.json`](../mandari/hub/contracts/schemas/session.person.deactivate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person (aus der Quittung beim Anlegen). |

Beispiel 1:

```json
{
  "person": "4b6d8f0a-2c4e-4a6b-8d0f-1a3c5e7b9d2f"
}
```

### session.person.reactivate v1

**Person reaktivieren.** Die Verwaltung reaktiviert eine deaktivierte Person. Recht im Mandanten: Gremien und Personen verwalten; Bankdaten nur mit „Sitzungsgeld verwalten“ (sonst 403, wenn der Inhalt sie nennt). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.person.reactivate/v1.json`](../mandari/hub/contracts/schemas/session.person.reactivate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person (aus der Quittung beim Anlegen). |

Beispiel 1:

```json
{
  "person": "4b6d8f0a-2c4e-4a6b-8d0f-1a3c5e7b9d2f"
}
```

### session.person.update v1

**Person ändern.** Die Verwaltung ändert Angaben einer Person; nur die genannten Felder ändern sich. Geprüft wird wie im Formular der Seite; Verstöße kommen als 422 unzulaessig mit dem Satz der Seite am Feld. Ändert sich das Empfängerkonto, stehen genehmigte Auszahlungen wieder auf „Ausstehend“ (die Quittung nennt ihre Zahl in data.reset_approvals). Erzeugt ris.person.changed nur mit Feldern der Schnittstelle, nie mit Kontakt- oder Bankdaten. Recht im Mandanten: Gremien und Personen verwalten; Bankdaten nur mit „Sitzungsgeld verwalten“ (sonst 403, wenn der Inhalt sie nennt). Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.person.update/v1.json`](../mandari/hub/contracts/schemas/session.person.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `person` | ja | Zeichenkette (uuid) | Kennung der Person (aus der Quittung beim Anlegen). |
| `title` | nein, Inhalt | Zeichenkette (höchstens 50 Zeichen) | Akademischer Titel, etwa Dr. |
| `form_of_address` | nein, Inhalt | Zeichenkette (höchstens 50 Zeichen) | Anrede, etwa Frau oder Herr. |
| `given_name` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Vorname. |
| `family_name` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Nachname. |
| `email` | nein, Inhalt | Zeichenkette (höchstens 254 Zeichen) | E-Mail-Adresse für Ladungen; leer, wenn keine. |
| `contact_publish` | nein | Wahrheitswert | Die E-Mail erscheint in der OParl-Schnittstelle; dann sind Datum und Nachweis der Einwilligung Pflicht. |
| `contact_consent_date` | nein | Zeichenkette oder null (date) | Datum der Einwilligung, nicht in der Zukunft. |
| `contact_consent_evidence` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Wo die Einwilligung zur Veröffentlichung der E-Mail nachgewiesen ist. |
| `delivery_channel` | nein | Code: `email`, `portal`, `letter` | Weg für Ladungen: E-Mail, Portal in mandari Work oder Brief. |
| `recording_objection` | nein | Wahrheitswert | Widerspruch gegen Bild- und Tonaufnahmen. |
| `recording_objection_date` | nein | Zeichenkette oder null (date) | Datum des Widerspruchs, nicht in der Zukunft. |
| `adult_from` | nein | Zeichenkette oder null (date) | Tag der Volljährigkeit, wenn sie noch bevorsteht (Ämter erst ab 18). |
| `is_active` | nein | Wahrheitswert | Aktive Personen erscheinen in Auswahllisten. |
| `start_date` | nein | Zeichenkette oder null (date) | Beginn des Mandats. |
| `end_date` | nein | Zeichenkette oder null (date) | Ende des Mandats, nicht vor dem Beginn. |
| `phone` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Telefonnummer; gespeichert verschlüsselt. |
| `address` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Postanschrift; gespeichert verschlüsselt. |
| `bank_account_holder` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Kontoinhaber/in für das Sitzungsgeld; verschlüsselt. |
| `bank_iban` | nein, Inhalt | Zeichenkette (höchstens 42 Zeichen) | IBAN für das Sitzungsgeld, Leerzeichen erlaubt; geprüft mit Prüfziffer. |
| `bank_bic` | nein, Inhalt | Zeichenkette (höchstens 15 Zeichen) | BIC mit 8 oder 11 Zeichen; leer, wenn keine. |

Beispiel 1:

```json
{
  "person": "4b6d8f0a-2c4e-4a6b-8d0f-1a3c5e7b9d2f",
  "email": "erika.neu@example.org"
}
```

Beispiel 2:

```json
{
  "person": "4b6d8f0a-2c4e-4a6b-8d0f-1a3c5e7b9d2f",
  "end_date": "2026-10-31",
  "is_active": false
}
```

### session.portal_publication.save v1

**Veröffentlichung im Bürgerportal einstellen.** Die Verwaltung veröffentlicht die öffentlichen Daten des Mandanten im Bürgerportal (published) oder beendet die Veröffentlichung und wählt, was mit dem Bestand geschieht: vorübergehend abschalten (paused), als Archiv behalten (archived) oder dauerhaft zurücknehmen (withdrawn). Das Bürgerportal liest die OParl-Schnittstelle: Veröffentlichen ohne deren Freischaltung ergibt 409. Die Quittung nennt den Stand (veroeffentlicht, beendet oder unveraendert) und die Zahl der betroffenen Einträge. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.portal_publication.save/v1.json`](../mandari/hub/contracts/schemas/session.portal_publication.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `mode` | ja | Code: `published`, `paused`, `archived`, `withdrawn` | Veröffentlicht oder eine der drei Möglichkeiten, die Veröffentlichung zu beenden. |

Beispiel 1:

```json
{
  "mode": "published"
}
```

Beispiel 2:

```json
{
  "mode": "archived"
}
```

### session.privacy_purge.run v1

**Löschlauf starten.** Die Verwaltung startet den Anonymisierungs- und Löschlauf nach den eingestellten Fristen, mit dry_run nur als Probelauf ohne Änderungen. Je Aufruf begrenzt; den Rest übernimmt der nächste Lauf. Die Quittung nennt nur Zahlen und die übersprungenen Datenarten. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.privacy_purge.run/v1.json`](../mandari/hub/contracts/schemas/session.privacy_purge.run/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `dry_run` | ja | Wahrheitswert | Nur zählen, was der Lauf ändern würde (true), oder löschen (false). |

Beispiel 1:

```json
{
  "dry_run": true
}
```

Beispiel 2:

```json
{
  "dry_run": false
}
```

### session.privacy_settings.save v1

**Datenschutz-Einstellungen speichern.** Die Verwaltung legt die Aufbewahrungsfristen in Jahren je Datenart fest (0 schaltet die Löschung ab), den Text der öffentlichen Hinweisseite und ob Lesezugriffe auf Nichtöffentliches protokolliert werden. Ohne notice bleibt der bisherige Text. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.privacy_settings.save/v1.json`](../mandari/hub/contracts/schemas/session.privacy_settings.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `persons_years` | ja | Ganzzahl (0 bis 100) | Jahre nach dem Mandatsende, nach denen Kontakt- und Bankdaten entfernt werden. |
| `audit_years` | ja | Ganzzahl (0 bis 100) | Jahre, nach denen Einträge des Prüfprotokolls archiviert werden. |
| `archive_years` | ja | Ganzzahl (0 bis 100) | Jahre, nach denen Archivpakete des Prüfprotokolls gelöscht werden. |
| `np_content_years` | ja | Ganzzahl (0 bis 100) | Jahre nach der Sitzung, nach denen nichtöffentliche Protokollteile und interne Notizen geleert werden. |
| `notice` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text der öffentlichen Seite „Datenschutz im RIS“; leer für den Standardtext. |
| `read_logging` | ja | Wahrheitswert | Lesezugriffe auf nichtöffentliche Inhalte im Prüfprotokoll festhalten. |

Beispiel 1:

```json
{
  "persons_years": 10,
  "audit_years": 10,
  "archive_years": 30,
  "np_content_years": 0,
  "read_logging": true,
  "notice": "Personenbezogene Angaben werden nach dem Mandatsende gelöscht."
}
```

Beispiel 2:

```json
{
  "persons_years": 0,
  "audit_years": 0,
  "archive_years": 0,
  "np_content_years": 0,
  "read_logging": false
}
```

### session.processing_feedback.save v1

**Rückmeldung zur Bearbeitung festlegen.** Legt fest, was Einreichende von der Bearbeitung ihrer Anträge und Anfragen sehen, bis die Verwaltung antwortet. Gilt sofort, auch für laufende Anträge. Die Antwort sehen sie immer; Personen, Fragen an die Ämter und interne Stellungnahmen nie. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.processing_feedback.save/v1.json`](../mandari/hub/contracts/schemas/session.processing_feedback.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `scope` | ja | Code: `full`, `progress`, `status` | Beteiligte Ämter, Zwischenstand und Termine (full), Zwischenstand und Termine ohne Ämter (progress) oder nur der Status (status). |

Beispiel 1:

```json
{
  "scope": "progress"
}
```

### session.processing_statistics.publish v1

**Zahlen zu Anträgen veröffentlichen.** Zeigt im Bürgerportal Kennzahlen zu Anträgen und Anfragen oder nimmt sie zurück: Eingänge, offene Vorgänge, Bearbeitungsdauer, Fristen und Wartegründe. Nichtöffentliche Vorgänge zählen nicht mit, Personen und Betreffe stehen nie da. Gilt sofort. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.processing_statistics.publish/v1.json`](../mandari/hub/contracts/schemas/session.processing_statistics.publish/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `publish` | ja | Wahrheitswert | true zeigt die Zahlen im Bürgerportal, false nimmt sie zurück. |

Beispiel 1:

```json
{
  "publish": true
}
```

### session.protocol.approve v1

**Niederschrift genehmigen.** Eine Niederschrift in der Prüfung wird genehmigt, mit Genehmigungsvermerk und TOP bzw. Folgesitzung, in der sie genehmigt wurde. Danach sind Ergebnisse, Stimmen und Texte schreibgeschützt. Mandanten ohne Genehmigungsschritt veröffentlichen direkt. Mit Vier-Augen-Prinzip genehmigt nicht, wer die Niederschrift erstellt oder zuletzt bearbeitet hat. Recht im Mandanten: Niederschriften genehmigen, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol.approve/v1.json`](../mandari/hub/contracts/schemas/session.protocol.approve/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `approval_item` | nein | Zeichenkette (uuid) | TOP „Genehmigung der Niederschrift“ einer Folgesitzung. |
| `approval_meeting` | nein | Zeichenkette (uuid) | Folgesitzung des Gremiums, falls kein TOP gewählt ist. |
| `approval_note` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Vermerk; ohne Angabe aus der Folgesitzung gebildet. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "approval_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e"
}
```

### session.protocol.create v1

**Niederschrift anlegen.** Die Protokollführung legt die Niederschrift einer Sitzung an, vorbefüllt aus den Sitzungsdaten. Gibt es schon eine, bleibt sie unverändert; die Quittung sagt, ob sie neu ist. Recht im Mandanten: Niederschriften anlegen, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol.create/v1.json`](../mandari/hub/contracts/schemas/session.protocol.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f"
}
```

### session.protocol.publish v1

**Niederschrift veröffentlichen.** Eine genehmigte Niederschrift wird veröffentlicht; die öffentliche Fassung erscheint über OParl und im Bürgerportal. Mandanten ohne Genehmigungsschritt veröffentlichen aus der Prüfung, dann gilt das Vier-Augen-Prinzip. Die Quittung sagt, ob eine öffentliche Fassung entstanden ist. Recht im Mandanten: Niederschriften genehmigen, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol.publish/v1.json`](../mandari/hub/contracts/schemas/session.protocol.publish/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f"
}
```

### session.protocol.reject v1

**Niederschrift zurückweisen.** Eine Niederschrift in der Prüfung geht mit Anmerkungen zurück in den Entwurf; die Anmerkung steht im Prüfprotokoll. Recht im Mandanten: Niederschriften genehmigen, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol.reject/v1.json`](../mandari/hub/contracts/schemas/session.protocol.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `comment` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Anmerkung zur Zurückweisung. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "comment": "Bitte TOP 3 ergänzen."
}
```

### session.protocol.submit v1

**Niederschrift zur Prüfung geben.** Die Protokollführung gibt eine Niederschrift im Entwurf zur Prüfung. Recht im Mandanten: Niederschriften bearbeiten, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol.submit/v1.json`](../mandari/hub/contracts/schemas/session.protocol.submit/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f"
}
```

### session.protocol.unpublish v1

**Veröffentlichung der Niederschrift zurücknehmen.** Die öffentliche Fassung einer veröffentlichten Niederschrift wird aus OParl und Bürgerportal entfernt; die Niederschrift bleibt genehmigt und gesperrt. Recht im Mandanten: Niederschriften genehmigen, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol.unpublish/v1.json`](../mandari/hub/contracts/schemas/session.protocol.unpublish/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f"
}
```

### session.protocol.update v1

**Niederschrift bearbeiten.** Die Protokollführung bearbeitet eine Niederschrift im Entwurf oder in der Prüfung: allgemeiner Teil, Unterschriften und je TOP Protokolltext, Beschlusstext, Ergebnis und Summen. Nur die genannten Felder ändern sich. Ein Ergebnis, das dem Landesprofil widerspricht, und Summen über der Zahl der stimmberechtigten Anwesenden übernimmt der Befehl nicht, die Texte schon; die Quittung nennt dann Meldungen. TOPs, die es in der Sitzung nicht gibt oder die die Person nicht sehen darf, nennt die Quittung unter nicht_gespeichert; die übrigen Änderungen gelten. Nichtöffentliche Texte nur mit dem Recht, nichtöffentliche Sitzungen zu sehen. Recht im Mandanten: Niederschriften bearbeiten, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol.update/v1.json`](../mandari/hub/contracts/schemas/session.protocol.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `content` | nein, Inhalt | Zeichenkette (höchstens 500000 Zeichen) | Allgemeiner Teil der Niederschrift (öffentlich). |
| `content_np` | nein, Inhalt | Zeichenkette (höchstens 500000 Zeichen) | Nichtöffentlicher allgemeiner Teil. |
| `chair_name` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Name für die Unterschrift des Vorsitzes. |
| `recorder_name` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Name für die Unterschrift der Protokollführung. |
| `items` | nein | Liste aus Objekt (0 bis 1000 Einträge) | Protokolltexte und Beschlussergebnisse je TOP. |
| `items[].agenda_item` | ja | Zeichenkette (uuid) | Kennung des TOP in Session. |
| `items[].protocol_note` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Protokolltext des TOP (Beratungsverlauf). |
| `items[].protocol_note_np` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Nichtöffentlicher Protokolltext des TOP. |
| `items[].resolution_text` | nein, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Beschlusstext des TOP. |
| `items[].vote_result` | nein | Code: `pending`, `approved`, `rejected`, `deferred`, `withdrawn`, `noted` | Festgestelltes Ergebnis. |
| `items[].votes_yes` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung. |
| `items[].votes_no` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung. |
| `items[].votes_abstain` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "content": "Die Beschlussfähigkeit wurde festgestellt.",
  "chair_name": "Erika Muster",
  "items": [
    {
      "agenda_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
      "protocol_note": "Der Ausschuss berät die Vorlage.",
      "vote_result": "approved",
      "votes_yes": 9,
      "votes_no": 2
    }
  ]
}
```

### session.protocol_approval.configure v1

**Genehmigungsweg der Niederschrift einstellen.** Genehmigung der Niederschrift in der Folgesitzung oder direkte Veröffentlichung ohne Genehmigungsschritt. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.protocol_approval.configure/v1.json`](../mandari/hub/contracts/schemas/session.protocol_approval.configure/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `protocol_approval_mode` | ja | Code: `follow_up`, `direct` | Weg der Niederschrift. |

Beispiel 1:

```json
{
  "protocol_approval_mode": "follow_up"
}
```

### session.protocol_correction.confirm v1

**Berichtigung bestätigen.** Eine zweite Person bestätigt eine beantragte Berichtigung (Vier-Augen-Prinzip); sie wird wirksam, wenn sich der Stand seit dem Antrag nicht geändert hat. Recht im Mandanten: Niederschriften genehmigen, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol_correction.confirm/v1.json`](../mandari/hub/contracts/schemas/session.protocol_correction.confirm/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `correction` | ja | Zeichenkette (uuid) | Kennung der Berichtigung (aus der Quittung beim Antrag). |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "correction": "5c6d7e8f-9a0b-4c1d-8e2f-3a4b5c6d7e8f"
}
```

### session.protocol_correction.propose v1

**Berichtigung der Niederschrift beantragen.** Nach der Genehmigung ändert sich eine Niederschrift nur über eine Berichtigung mit Grund: am allgemeinen Teil, am nichtöffentlichen allgemeinen Teil oder an einem TOP (Ergebnis, Summen, Einzelstimmen, Texte). Ohne Vier-Augen-Prinzip ist sie sofort wirksam, sonst nach der Bestätigung durch eine zweite Person. Die Quittung nennt Kennung, Wirksamkeit und Hinweise. Verstößt der Inhalt gegen eine fachliche Regel (Grund fehlt, keine Änderung, Stimmrecht), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Niederschriften genehmigen, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol_correction.propose/v1.json`](../mandari/hub/contracts/schemas/session.protocol_correction.propose/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `target` | ja | Code: `item`, `general`, `general_np` | TOP (item), allgemeiner Teil (general) oder nichtöffentlicher allgemeiner Teil (general_np). |
| `agenda_item` | nein | Zeichenkette (uuid) | Kennung des TOP, wenn der Gegenstand ein TOP ist. |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Grund der Berichtigung. |
| `values` | nein | Objekt | Neue Werte des Gegenstands; nur geänderte Felder zählen. |
| `values.vote_result` | nein | Code: `pending`, `approved`, `rejected`, `deferred`, `withdrawn`, `noted` | Festgestelltes Ergebnis. |
| `values.votes_yes` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung. |
| `values.votes_no` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung. |
| `values.votes_abstain` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung. |
| `values.resolution_text` | nein, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Beschlusstext des TOP. |
| `values.protocol_note` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Protokolltext des TOP. |
| `values.resolution_text_np` | nein, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Nichtöffentlicher Beschlusstext des TOP. |
| `values.protocol_note_np` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Nichtöffentlicher Protokolltext des TOP. |
| `values.content` | nein, Inhalt | Zeichenkette (höchstens 500000 Zeichen) | Allgemeiner Teil der Niederschrift. |
| `values.chair_name` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Name für die Unterschrift des Vorsitzes. |
| `values.recorder_name` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Name für die Unterschrift der Protokollführung. |
| `values.content_np` | nein, Inhalt | Zeichenkette (höchstens 500000 Zeichen) | Nichtöffentlicher allgemeiner Teil. |
| `votes` | nein | Liste aus Objekt (0 bis 1000 Einträge) | Stimmen je Person der Anwesenheitsliste; eine leere Stimme entfernt die gespeicherte. Personen ohne Eintrag in der Anwesenheitsliste bleiben unberücksichtigt. |
| `votes[].person` | ja | Zeichenkette (uuid) | Kennung der Person in Session. |
| `votes[].vote` | ja | Code: `yes`, `no`, `abstain`, `excluded`, `not_participating`, `` | Ja, Nein, Enthaltung, befangen (Mitwirkungsverbot), nicht teilgenommen oder leer (entfernen). |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "target": "item",
  "agenda_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "reason": "Zählfehler bei der Abstimmung.",
  "values": {
    "votes_yes": 10,
    "votes_no": 1
  }
}
```

Beispiel 2:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "target": "general",
  "reason": "Name der Protokollführung falsch geschrieben.",
  "values": {
    "recorder_name": "Max Mustermann"
  }
}
```

### session.protocol_correction.reject v1

**Berichtigung ablehnen.** Eine beantragte Berichtigung wird abgelehnt, auch von der antragstellenden Person (Rückzug). Recht im Mandanten: Niederschriften genehmigen, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.protocol_correction.reject/v1.json`](../mandari/hub/contracts/schemas/session.protocol_correction.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |
| `correction` | ja | Zeichenkette (uuid) | Kennung der Berichtigung (aus der Quittung beim Antrag). |
| `note` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Vermerk zur Ablehnung. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f",
  "correction": "5c6d7e8f-9a0b-4c1d-8e2f-3a4b5c6d7e8f",
  "note": "Der Stand war schon richtig."
}
```

### session.protocol_service.configure v1

**Anbindung an einen Protokolldienst einrichten.** Die Verwaltung schaltet die Anbindung an einen Protokolldienst ein oder aus und hinterlegt Adresse und API-Schlüssel des Dienstes. Ohne api_key bleibt der gespeicherte Schlüssel stehen. Einschalten geht nur mit Adresse und Schlüssel. Die Adresse braucht https und einen öffentlichen Host; Hosts im eigenen Netz gibt nur der Betrieb frei. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.protocol_service.configure/v1.json`](../mandari/hub/contracts/schemas/session.protocol_service.configure/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `enabled` | ja | Wahrheitswert | Nur eingeschaltet meldet Session dem Dienst Sitzungen und nimmt Entwürfe an. |
| `base_url` | ja | Zeichenkette (höchstens 300 Zeichen) | Adresse des Protokolldienstes, z. B. https://protokoll.example.org. Leer entfernt die Adresse (dann nur ausgeschaltet). |
| `api_key` | nein | Zeichenkette (höchstens 500 Zeichen) | API-Schlüssel des Protokolldienstes. Session speichert ihn verschlüsselt und gibt ihn nie zurück. |

Beispiel 1:

```json
{
  "enabled": true,
  "base_url": "https://protokoll.example.org",
  "api_key": "beispiel-schluessel"
}
```

Beispiel 2:

```json
{
  "enabled": false,
  "base_url": "https://protokoll.example.org"
}
```

### session.record.confirm_transfer v1

**Übergabe an das DMS bestätigt.** Das DMS hat die Dokumente einer Übergabe übernommen: Das Original liegt ab da im DMS unter der genannten Kennung, mandari behält eine schreibgeschützte Kopie mit dem Weg „Im DMS öffnen“ (nur https). Jedes Dokument der Übergabe braucht seine Kennung (sonst 422). Wiederholt ändert sie nichts; nach einer Ablehnung: 409. Auslöser ist der Adapter der Datendrehscheibe (system:adapter.dms.cmis, …xdomea, …datei) oder, wenn das DMS selbst abholt, eine Anwendung mit dem Recht Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.record.confirm_transfer/v1.json`](../mandari/hub/contracts/schemas/session.record.confirm_transfer/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `transfer` | ja | Zeichenkette (uuid) | Kennung der Übergabe (aus session.record.transfer_requested bzw. der Akte in der Schnittstelle der Ablage). |
| `record_id` | nein | Zeichenkette (höchstens 300 Zeichen) | Kennung der E-Akte bzw. des Ordners im DMS, falls es eine nennt. |
| `documents` | ja | Liste aus Objekt (0 bis 1000 Einträge) | Je Dokument der Übergabe seine Kennung im DMS. |
| `documents[].file` | ja | Zeichenkette (uuid) | Kennung des Dokuments in mandari. |
| `documents[].id` | ja | Zeichenkette (höchstens 300 Zeichen) |  |
| `documents[].url` | nein | Zeichenkette (höchstens 1000 Zeichen) | Adresse des Dokuments im DMS (nur https wird als Verweis gezeigt). |

Beispiel 1:

```json
{
  "transfer": "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b",
  "record_id": "workspace://SpacesStore/2b8e1f",
  "documents": [
    {
      "file": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
      "id": "workspace://SpacesStore/7c9d0e",
      "url": "https://dms.example.org/dokument/7c9d0e"
    }
  ]
}
```

### session.record.create v1

**Ordner in der Ablage anlegen.** Die Verwaltung legt einen freien Ordner an (Satzungen, Geschäftsordnung, Schriftverkehr). Vorgangs-, Sitzungs- und Gremienakten entstehen automatisch. Recht im Mandanten: Vorlagen bearbeiten oder Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.record.create/v1.json`](../mandari/hub/contracts/schemas/session.record.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `titel` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel des Ordners. |
| `aufbewahrung_jahre` | nein | Ganzzahl oder null (0 bis 200) | Aufbewahrungsfrist der Dokumente im Ordner; null: nach Aktenplan. |

Beispiel 1:

```json
{
  "titel": "Satzungen",
  "aufbewahrung_jahre": 30
}
```

### session.record.delete v1

**Ordner löschen.** Die Verwaltung löscht einen leeren Ordner. Vorgangs-, Sitzungs- und Gremienakten gehören zu ihrem Objekt; ein Ordner mit Dokumenten bleibt (409). Recht im Mandanten: Vorlagen bearbeiten oder Sitzungen bearbeiten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.record.delete/v1.json`](../mandari/hub/contracts/schemas/session.record.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `record` | ja | Zeichenkette (uuid) | Kennung des Ordners. |

Beispiel 1:

```json
{
  "record": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
}
```

### session.record.reject v1

**Übergabe an das DMS abgelehnt.** Das DMS hat eine Übergabe nicht angenommen (etwa Anmeldung abgelehnt, Zielordner fehlt): Die Dokumente führt wieder mandari, sie lassen sich erneut übergeben (session.record.transfer). Wiederholt ändert sie nichts; nach einer Bestätigung: 409. Auslöser ist der Adapter der Datendrehscheibe (system:adapter.dms.cmis, …xdomea, …datei) oder, wenn das DMS selbst abholt, eine Anwendung mit dem Recht Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.record.reject/v1.json`](../mandari/hub/contracts/schemas/session.record.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `transfer` | ja | Zeichenkette (uuid) | Kennung der Übergabe. |
| `code` | ja | Zeichenkette (Muster `^[a-z][a-z0-9_]{0,39}$`) | Fester Code ohne Inhalte, z. B. anmeldung oder ordner_fehlt. Einen Code, den Session nicht kennt, speichert es als sonstiges. |

Beispiel 1:

```json
{
  "transfer": "5e6f7a8b-9c0d-4e1f-8a2b-3c4d5e6f7a8b",
  "code": "ordner_fehlt"
}
```

### session.record.transfer v1

**Akte an das DMS übergeben.** Die Verwaltung übergibt alle Dokumente einer Akte, die noch nicht im DMS liegen, an das angebundene DMS, etwa nach einer Ablehnung oder für eine Akte, die vor der Anbindung abgeschlossen war. Fehlende eingefrorene Dokumente abgeschlossener Schritte (Niederschrift, Einladung, Beschlussauszüge) entstehen vorher. Ab da sind die Dokumente schreibgeschützt. Ohne DMS, ohne eingeschaltete Anbindung oder ohne offene Dokumente: 409. Recht im Mandanten: Vorlagen bearbeiten (Vorgangsakte), Sitzungen bearbeiten (Sitzungsakte) bzw. eines der beiden. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.record.transfer/v1.json`](../mandari/hub/contracts/schemas/session.record.transfer/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `record` | ja | Zeichenkette (uuid) | Kennung der Akte. |

Beispiel 1:

```json
{
  "record": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
}
```

### session.record.update v1

**Akte ändern.** Titel (nur Ordner), Eintrag im Aktenplan von Hand (null: wieder nach den Zuordnungsregeln) und Aufbewahrungsfrist einer Akte; nur die genannten Felder ändern sich. Nur Akten, die die Person sehen darf (sonst 404). Recht im Mandanten: Vorlagen bearbeiten (Vorgangsakte), Sitzungen bearbeiten (Sitzungsakte) bzw. eines davon (Gremienakte, Ordner). Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.record.update/v1.json`](../mandari/hub/contracts/schemas/session.record.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `record` | ja | Zeichenkette (uuid) | Kennung der Akte. |
| `titel` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Neuer Titel, nur für Ordner. |
| `file_plan` | nein | Zeichenkette oder null (uuid) | Zuordnung von Hand; null: nach den Zuordnungsregeln. |
| `aufbewahrung_jahre` | nein | Ganzzahl oder null (0 bis 200) | Aufbewahrungsfrist der Akte; null: nach Aktenplan. |

Beispiel 1:

```json
{
  "record": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
  "file_plan": "3f2a1b6c-4e5d-4f7a-9b2d-1e0c3a5b7d9f"
}
```

Beispiel 2:

```json
{
  "record": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
  "aufbewahrung_jahre": null
}
```

### session.record.upload v1

**Dokument in der Ablage ablegen.** Eine Datei wird Dokument einer Gremienakte oder eines Ordners, mit Dokumentart und Vertraulichkeit (ohne Angabe nichtöffentlich); Fassung 1 entsteht. Vorgangs- und Sitzungsakten enthalten die Anlagen ihrer Vorlage bzw. Sitzung (session.file.upload). Recht im Mandanten: Vorlagen bearbeiten oder Sitzungen bearbeiten. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; Konflikte mit dem Stand des Objekts ergeben 409. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.record.upload/v1.json`](../mandari/hub/contracts/schemas/session.record.upload/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `record` | ja | Zeichenkette (uuid) | Kennung der Gremienakte oder des Ordners. |
| `dokumentart` | nein | Code: ``, `vorlage`, `anlage`, `einladung`, `sitzungsmappe`, `niederschrift`, `beschlussauszug`, `satzung`, `geschaeftsordnung`, `schriftverkehr`, `sonstiges` | Art des Dokuments; leer: sonstiges. |
| `vertraulichkeit` | nein | Code: `oeffentlich`, `nichtoeffentlich` | oeffentlich oder nichtoeffentlich; ohne Angabe nichtoeffentlich. Dokumente der Ablage erscheinen nie in der OParl-Schnittstelle. |
| `upload` | ja, Inhalt | Objekt | Name, Größe in Bytes und SHA-256 (hexadezimal) der Datei. Die Datei selbst geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ohne Datei 422. Geprüft werden Größe und Hash, Dateityp, Höchstgröße und Virenscan. |
| `upload.name` | ja | Zeichenkette (höchstens 255 Zeichen) |  |
| `upload.size` | ja | Ganzzahl (0 bis …) |  |
| `upload.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |

Beispiel 1:

```json
{
  "record": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
  "dokumentart": "satzung",
  "vertraulichkeit": "oeffentlich",
  "upload": {
    "name": "Hauptsatzung.pdf",
    "size": 48213,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
  }
}
```

### session.reference_label.save v1

**Bezeichnung der Nummer speichern.** Wie die Nummer einer Vorlage heißt, etwa Drucksache oder Vorlagen-Nr. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.reference_label.save/v1.json`](../mandari/hub/contracts/schemas/session.reference_label.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `reference_label` | ja | Zeichenkette (höchstens 40 Zeichen) | Bezeichnung der Nummer. |

Beispiel 1:

```json
{
  "reference_label": "Drucksache"
}
```

### session.reminder_settings.save v1

**Erinnerungen einstellen.** Die Verwaltung stellt die Fristen-Erinnerungen ein (Ladungs-, Vorlagen-, Wiedervorlage- und Antwortfrist) und die Erinnerung an fehlende Rückmeldungen zur Ladung mit Anlass, Empfängerkreis und bis zu drei Zeitpunkten. Ohne rsvp_days bleiben die bisherigen Zeitpunkte. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.reminder_settings.save/v1.json`](../mandari/hub/contracts/schemas/session.reminder_settings.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `invitation_enabled` | ja | Wahrheitswert | Erinnerung zur Ladungsfrist eingeschaltet. |
| `invitation_days_before` | ja | Ganzzahl (0 bis 60) | Tage vor der Frist, an denen zur Ladungsfrist erinnert wird (0 bis 60). |
| `paper_enabled` | ja | Wahrheitswert | Erinnerung zur Vorlagenfrist eingeschaltet. |
| `paper_days_before` | ja | Ganzzahl (0 bis 60) | Tage vor der Frist, an denen zur Vorlagenfrist erinnert wird (0 bis 60). |
| `resolution_enabled` | ja | Wahrheitswert | Erinnerung zur Wiedervorlage eingeschaltet. |
| `resolution_days_before` | ja | Ganzzahl (0 bis 60) | Tage vor der Frist, an denen zur Wiedervorlage erinnert wird (0 bis 60). |
| `rsvp_enabled` | ja | Wahrheitswert | Erinnerung an fehlende Rückmeldungen zur Ladung eingeschaltet. |
| `rsvp_reason` | ja | Code: `response`, `acknowledgement`, `both` | Wann erinnert wird: Zu- oder Absage fehlt (response), Empfangsbestätigung fehlt (acknowledgement) oder eines von beiden (both). |
| `rsvp_audience` | ja | Code: `all`, `members`, `voting` | Wer erinnert wird: alle Geladenen (all), Mitglieder der Gremien ohne Gäste (members) oder nur stimmberechtigte Mitglieder und ihre Vertretungen (voting). |
| `rsvp_days` | nein | Liste aus Ganzzahl (0 bis 60) (1 bis 3 Einträge) | Tage vor der Sitzung, an denen erinnert wird (0 bis 60, höchstens drei). |
| `application_enabled` | nein | Wahrheitswert | Erinnerung zur Antwortfrist von Anträgen und zu Stellungnahmen eingeschaltet; ohne Angabe wie bisher. |
| `application_days_before` | nein | Ganzzahl (0 bis 60) | Tage vor der Frist, an denen zu Anträgen und Stellungnahmen erinnert wird (0 bis 60). |

Beispiel 1:

```json
{
  "invitation_enabled": true,
  "invitation_days_before": 3,
  "paper_enabled": true,
  "paper_days_before": 3,
  "resolution_enabled": true,
  "resolution_days_before": 7,
  "rsvp_enabled": true,
  "rsvp_reason": "both",
  "rsvp_audience": "voting",
  "rsvp_days": [
    7,
    2
  ]
}
```

Beispiel 2:

```json
{
  "invitation_enabled": true,
  "invitation_days_before": 3,
  "paper_enabled": false,
  "paper_days_before": 3,
  "resolution_enabled": true,
  "resolution_days_before": 7,
  "rsvp_enabled": false,
  "rsvp_reason": "response",
  "rsvp_audience": "all"
}
```

### session.resolution_forwarding.create v1

**Übergabe eines Beschlussauszugs dokumentieren.** Der Sitzungsdienst vermerkt, an welche Stelle der Beschlussauszug eines TOP auf welchem Weg übergeben wurde. Die zuständige Stelle ist nötig. Mit Vier-Augen-Prinzip übergibt nicht, wer die Niederschrift erstellt oder zuletzt bearbeitet hat. Verstößt der Inhalt gegen eine fachliche Regel (zuständige Stelle fehlt), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Sitzungen bearbeiten, für nichtöffentliche TOPs dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.resolution_forwarding.create/v1.json`](../mandari/hub/contracts/schemas/session.resolution_forwarding.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des TOP in Session. |
| `recipient` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Stelle, die den Beschlussauszug erhält, etwa Bauamt. |
| `method` | nein | Code: `email`, `internal`, `mail`, `handover` | E-Mail, interner Geschäftsgang, Postweg oder persönliche Übergabe; ohne Angabe intern. |
| `note` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Vermerk zur Übergabe. |

Beispiel 1:

```json
{
  "agenda_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "recipient": "Bauamt",
  "method": "email"
}
```

### session.resolution_number.assign v1

**Beschlussnummern vergeben.** Sammel-Ausfertigung einer Sitzung: Alle gefassten Beschlüsse ohne Nummer erhalten ihre Beschlussnummer. Die Quittung nennt die Zahl der neu vergebenen Nummern. Recht im Mandanten: Sitzungen bearbeiten, für nichtöffentliche Sitzungen dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.resolution_number.assign/v1.json`](../mandari/hub/contracts/schemas/session.resolution_number.assign/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung in Session. |

Beispiel 1:

```json
{
  "meeting": "3f6c2b1a-8d4e-4c7f-9a2b-5e1d0c3b7a9f"
}
```

### session.response_period.delete v1

**Antwortfrist löschen.** Eine Antwortfrist wird gelöscht. Fristen laufender Anträge bleiben stehen. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.response_period.delete/v1.json`](../mandari/hub/contracts/schemas/session.response_period.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `period` | ja | Zeichenkette (uuid) | Kennung der Antwortfrist. |

Beispiel 1:

```json
{
  "period": "3d4e5f6a-7b8c-4d9e-8f1a-2b3c4d5e6f7a"
}
```

### session.response_period.save v1

**Antwortfrist festlegen.** Frist, in der die Verwaltung Anträge und Anfragen beantwortet, je Art und Typ des einreichenden Gremiums. Leere Angaben gelten für alle; es gilt die genaueste Regel, die Art vor dem Gremium. Eine Regel mit derselben Kombination wird ersetzt. Die Frist zählt ab dem Tag nach dem Eingang und gilt für neue Einreichungen; Fristen laufender Anträge bleiben. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.response_period.save/v1.json`](../mandari/hub/contracts/schemas/session.response_period.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application_type` | nein | Code: ``, `motion`, `inquiry`, `resolution`, `urgent`, `amendment`, `other` | Antrag (motion), Anfrage (inquiry), Resolution, Dringlichkeitsantrag (urgent), Änderungsantrag (amendment) oder Sonstiges (other); leer für alle. |
| `organization_type` | nein | Code: ``, `committee`, `council`, `local_council`, `faction`, `group`, `advisory`, `youth_council`, `commission`, `other` | Typ des einreichenden Gremiums, etwa Ortsrat (local_council) oder Fraktion (faction); leer für alle. |
| `amount` | ja | Ganzzahl (1 bis 365) | Anzahl der Tage, Wochen oder Monate. |
| `unit` | ja | Code: `days`, `weeks`, `months` | Tage (days), Wochen (weeks) oder Monate (months). |
| `source` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Woraus die Frist folgt, etwa der Paragraf der Geschäftsordnung. |

Beispiel 1:

```json
{
  "application_type": "inquiry",
  "organization_type": "local_council",
  "amount": 6,
  "unit": "weeks",
  "source": "§ 14 Abs. 2 Geschäftsordnung"
}
```

Beispiel 2:

```json
{
  "amount": 3,
  "unit": "months"
}
```

### session.role.create v1

**Rolle anlegen.** Die Verwaltung legt eine Rolle mit Rechten an. Keine Rechteausweitung: Administrator-Rollen nur durch Administratoren, sonst nur Rechte, die die Person selbst hat (403). Die letzte Admin-Rolle wird nicht entmachtet (409). Recht im Mandanten: Rollen verwalten und zuweisen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.role.create/v1.json`](../mandari/hub/contracts/schemas/session.role.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 100 Zeichen) | Name der Rolle, je Mandant eindeutig. |
| `description` | nein | Zeichenkette (höchstens 2000 Zeichen) | Wofür die Rolle gedacht ist. |
| `is_admin` | nein | Wahrheitswert | Administrator-Vollmacht (alle Rechte außer den Kontrollrechten). |
| `permissions` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) (0 bis 100 Einträge) | Bisherige Sammelrechte, etwa view_meetings, edit_protocols, manage_users; ersetzt die bisherigen Rechte ganz. Ein neu genanntes gibt alle seine Einzelrechte, bei einem schon vergebenen bleibt deren Auswahl. Nicht zusammen mit rights. |
| `rights` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Kennungen des Rechtekatalogs aus Objektart und Aktion, etwa sitzung.laden, vorlage.freigeben; ersetzt die bisherigen Rechte ganz. Nicht zusammen mit permissions. |

Beispiel 1:

```json
{
  "name": "Sitzungsdienst",
  "permissions": [
    "view_meetings",
    "create_meetings",
    "edit_meetings"
  ]
}
```

Beispiel 2:

```json
{
  "name": "Ladung",
  "rights": [
    "sitzung.sehen",
    "sitzung.laden"
  ]
}
```

### session.role.delete v1

**Rolle löschen.** Die Verwaltung löscht eine Rolle. Nicht möglich für Standardrollen, die letzte Admin-Rolle und Rollen mit zugewiesenen Personen (409); Rollen mit Rechten außerhalb des eigenen Umfangs löscht nur ein Administrator (403). Eine früher zugewiesene Rolle wird deaktiviert statt gelöscht, damit der Nachweis der Zuweisungen bleibt; die Quittung nennt im status geloescht, deaktiviert oder unveraendert. Recht im Mandanten: Rollen verwalten und zuweisen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.role.delete/v1.json`](../mandari/hub/contracts/schemas/session.role.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `role` | ja | Zeichenkette (uuid) | Kennung der Rolle. |

Beispiel 1:

```json
{
  "role": "4e5f6a7b-8c9d-4e0f-9a1b-2c3d4e5f6a7b"
}
```

### session.role.update v1

**Rolle ändern.** Die Verwaltung ändert Name, Beschreibung, Administrator-Vollmacht oder Rechte einer Rolle. Nur die genannten Felder ändern sich. Keine Rechteausweitung: Administrator-Rollen nur durch Administratoren, sonst nur Rechte, die die Person selbst hat (403). Die letzte Admin-Rolle wird nicht entmachtet (409). Recht im Mandanten: Rollen verwalten und zuweisen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.role.update/v1.json`](../mandari/hub/contracts/schemas/session.role.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `role` | ja | Zeichenkette (uuid) | Kennung der Rolle. |
| `name` | nein | Zeichenkette (höchstens 100 Zeichen) | Name der Rolle, je Mandant eindeutig. |
| `description` | nein | Zeichenkette (höchstens 2000 Zeichen) | Wofür die Rolle gedacht ist. |
| `is_admin` | nein | Wahrheitswert | Administrator-Vollmacht (alle Rechte außer den Kontrollrechten). |
| `permissions` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}$`) (0 bis 100 Einträge) | Bisherige Sammelrechte, etwa view_meetings, edit_protocols, manage_users; ersetzt die bisherigen Rechte ganz. Ein neu genanntes gibt alle seine Einzelrechte, bei einem schon vergebenen bleibt deren Auswahl. Nicht zusammen mit rights. |
| `rights` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Kennungen des Rechtekatalogs aus Objektart und Aktion, etwa sitzung.laden, vorlage.freigeben; ersetzt die bisherigen Rechte ganz. Nicht zusammen mit permissions. |
| `active` | nein | Konstante `true` | Deaktivierte Rolle wieder zur Auswahl stellen; Deaktivieren geht über session.role.delete. |

Beispiel 1:

```json
{
  "role": "4e5f6a7b-8c9d-4e0f-9a1b-2c3d4e5f6a7b",
  "permissions": [
    "view_meetings"
  ]
}
```

Beispiel 2:

```json
{
  "role": "4e5f6a7b-8c9d-4e0f-9a1b-2c3d4e5f6a7b",
  "rights": [
    "sitzung.sehen",
    "sitzung.laden"
  ]
}
```

### session.role_assignment.create v1

**Rolle mit Geltungsbereich oder Frist zuweisen.** Die Verwaltung weist einer Person eine Rolle für eine Körperschaft, ein Gremium oder ein Amt (mit den Ämtern und Sachgebieten darunter) zu, wahlweise befristet (ADR „Rechte mit Geltungsbereich“, Issue #775). Nur bei eingeschaltetem Schalter „Rechte mit Geltungsbereich“ des Mandanten (sonst 409). Keine Rechteausweitung: Die Rolle muss im eigenen Umfang liegen (403); Administrator-Rollen nur mandantenweit und unbefristet über „Rollen zuweisen“ (422). Im ganzen Mandanten nur mit einem Ende; unbefristet ist das „Rollen zuweisen“ (422). Dieselbe aktive Zuweisung gibt es nur einmal (409). Der Anlass steht im Prüfprotokoll. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.role_assignment.create/v1.json`](../mandari/hub/contracts/schemas/session.role_assignment.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `user` | ja | Zeichenkette (uuid) | Kennung des Zugangs der Person im Mandanten. |
| `role` | ja | Zeichenkette (uuid) | Kennung der Rolle des Mandanten. |
| `scope_type` | ja | Code: `mandant`, `koerperschaft`, `gremium`, `amt` | koerperschaft, gremium oder amt; mandant nur mit einem Ende (valid_until). |
| `scope_id` | nein | Zeichenkette (uuid) | Kennung der Körperschaft, des Gremiums bzw. des Amts; fehlt bei mandant. |
| `valid_from` | nein | Zeichenkette (date) | Erster Tag der Gültigkeit (einschließlich); ohne Angabe sofort. |
| `valid_until` | nein | Zeichenkette (date) | Letzter Tag der Gültigkeit (einschließlich); ohne Angabe unbefristet. |
| `responsible` | nein | Wahrheitswert | Nur bei amt: Die Person zeichnet für dieses Amt mit, gibt seine Stellungnahmen ab und gehört zu seinem benannten Kreis, so lange die Zuweisung gilt. Ohne Angabe nein; dann gibt die Zuweisung nur die Rechte der Rolle. Für sich selbst oder eine gerade vertretene Person nur als Administrator (403). |
| `note` | ja | Zeichenkette (höchstens 500 Zeichen) | Anlass der Zuweisung für das Prüfprotokoll, z. B. Vertretung oder Zuständigkeit. |

Beispiel 1:

```json
{
  "user": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d",
  "role": "6b7c8d9e-0f1a-4b2c-9d3e-4f5a6b7c8d9e",
  "scope_type": "amt",
  "scope_id": "7c8d9e0f-1a2b-4c3d-8e4f-5a6b7c8d9e0f",
  "valid_until": "2027-03-31",
  "responsible": true,
  "note": "Sachbearbeitung Bauamt"
}
```

### session.role_assignment.revoke v1

**Zuweisung mit Geltungsbereich oder Frist aufheben.** Die Verwaltung hebt eine Zuweisung mit Geltungsbereich oder Frist auf; sie bleibt als Nachweis (Issue #775). Rollen ohne Geltungsbereich und Frist entzieht „Rollen zuweisen“ (409). Die Rolle muss im eigenen Umfang liegen (403). Eine schon aufgehobene Zuweisung bleibt unverändert. Der Anlass steht im Prüfprotokoll. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.role_assignment.revoke/v1.json`](../mandari/hub/contracts/schemas/session.role_assignment.revoke/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `assignment` | ja | Zeichenkette (uuid) | Kennung der Zuweisung. |
| `note` | nein | Zeichenkette (höchstens 500 Zeichen) | Anlass der Aufhebung für das Prüfprotokoll. |

Beispiel 1:

```json
{
  "assignment": "8d9e0f1a-2b3c-4d4e-9f5a-6b7c8d9e0f1a",
  "note": "Vertretung beendet"
}
```

### session.scoped_permissions.save v1

**Rechte mit Geltungsbereich ein- oder ausschalten.** Die Administration des Mandanten schaltet „Rechte mit Geltungsbereich“ ein oder aus (ADR „Rechte mit Geltungsbereich“, Issue #775). Eingeschaltet wirken Rollenzuweisungen für eine Körperschaft, ein Gremium oder ein Amt und befristete Zuweisungen; ausgeschaltet gelten nur die Rollen im ganzen Mandanten, die Zuweisungen bleiben gespeichert. Nur für Personen mit Administrator-Rolle (403). Die Änderung steht im Prüfprotokoll. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.scoped_permissions.save/v1.json`](../mandari/hub/contracts/schemas/session.scoped_permissions.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `enabled` | ja | Wahrheitswert | Rechte mit Geltungsbereich im Mandanten auswerten. |

Beispiel 1:

```json
{
  "enabled": true
}
```

### session.sepa_debtor.save v1

**Auftraggeberkonto für den SEPA-Export setzen.** Die Verwaltung hinterlegt Inhaber, IBAN (mit Prüfziffer) und BIC (ISO 9362) des Kontos, von dem Sitzungsgelder überwiesen werden. Leere Werte leeren das Feld. Das Prüfprotokoll nennt nur geänderte Felder, die IBAN gekürzt. Ungültige Beträge, Konten oder doppelte Namen ergeben 422 unzulaessig mit einem ganzen Satz in detail. Recht im Mandanten: Sitzungsgeld verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.sepa_debtor.save/v1.json`](../mandari/hub/contracts/schemas/session.sepa_debtor.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `debtor_name` | ja | Zeichenkette (höchstens 70 Zeichen) | Name des Kontoinhabers. |
| `debtor_iban` | ja | Zeichenkette (höchstens 50 Zeichen) | IBAN des Auftraggeberkontos, Leerzeichen erlaubt. |
| `debtor_bic` | ja | Zeichenkette (höchstens 15 Zeichen) | BIC mit 8 oder 11 Zeichen. |

Beispiel 1:

```json
{
  "debtor_name": "Stadtkasse Musterstadt",
  "debtor_iban": "DE89 3704 0044 0532 0130 00",
  "debtor_bic": "COBADEFFXXX"
}
```

### session.sso.configure v1

**Anmeldedienst (Single Sign-on) einrichten.** Die Verwaltung richtet die Anmeldung über den Identitätsdienst des Mandanten ein (OpenID Connect oder SAML 2.0) und schaltet sie ein oder aus. Einschalten geht nur vollständig: OpenID Connect mit Aussteller, Client-ID und Client-Secret, SAML mit Metadaten des Identitätsdienstes, dazu mindestens eine erlaubte E-Mail-Domain und eine Rolle aus einer Gruppe oder als Rolle ohne passende Gruppe. Ohne oidc_client_secret bleibt das gespeicherte; Session gibt es nie zurück. Adressen brauchen https und einen öffentlichen Host; Hosts im eigenen Netz gibt nur der Betrieb frei. Recht im Mandanten: Einstellungen verwalten; nur die Person selbst, keine Anwendung. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.sso.configure/v1.json`](../mandari/hub/contracts/schemas/session.sso.configure/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `enabled` | ja | Wahrheitswert | Eingeschaltet melden sich Personen über den Anmeldedienst an; verknüpfte Konten nur noch dort. |
| `protocol` | ja | Code: `oidc`, `saml` | oidc für OpenID Connect, saml für SAML 2.0. |
| `display_name` | nein | Zeichenkette (höchstens 100 Zeichen) | Etwa „Anmeldung der Stadtverwaltung“. |
| `oidc_issuer` | nein | Zeichenkette (höchstens 300 Zeichen) | Adresse des Ausstellers; die Discovery liegt darunter unter /.well-known/openid-configuration. |
| `oidc_client_id` | nein | Zeichenkette (höchstens 255 Zeichen) | Client-ID von mandari beim Anmeldedienst. |
| `oidc_client_secret` | nein | Zeichenkette (höchstens 1000 Zeichen) | Client-Secret von mandari beim Anmeldedienst; verschlüsselt gespeichert und nie zurückgegeben. |
| `oidc_scopes` | nein | Zeichenkette (höchstens 300 Zeichen) | Durch Leerzeichen getrennt; openid ist immer dabei. Ohne Angabe openid email profile. |
| `saml_metadata_url` | nein | Zeichenkette (höchstens 500 Zeichen) | Adresse der SAML-Metadaten des Identitätsdienstes; Session ruft sie beim Einschalten ab, wenn saml_metadata fehlt. |
| `saml_metadata` | nein | Zeichenkette (höchstens 2097152 Zeichen) | SAML-Metadaten des Identitätsdienstes; ersetzen die gespeicherten. Genau ein Identitätsdienst mit Anmeldeendpunkt und Signaturschlüssel. |
| `email_attribute` | nein | Zeichenkette (höchstens 200 Zeichen) | Claim (OIDC) bzw. Attribut (SAML) mit der E-Mail-Adresse; ohne Angabe email. |
| `groups_attribute` | nein | Zeichenkette (höchstens 200 Zeichen) | Claim bzw. Attribut mit den Gruppen; ohne Angabe groups. |
| `allowed_domains` | nein | Liste aus Zeichenkette (höchstens 253 Zeichen) (0 bis 50 Einträge) | Nur Personen mit Adressen dieser Domains erhalten beim ersten Login ein Konto oder eine Verknüpfung. |
| `create_accounts` | nein | Wahrheitswert | Ohne Angabe ja. |
| `group_roles` | nein | Liste aus Objekt (0 bis 200 Einträge) | Je Gruppe (genauer Name beim Anmeldedienst) eine Rolle dieses Mandanten. |
| `group_roles[].group` | ja | Zeichenkette (höchstens 300 Zeichen) |  |
| `group_roles[].role` | ja | Zeichenkette (uuid) |  |
| `default_role` | nein | Zeichenkette (höchstens 36 Zeichen) | Kennung einer Rolle dieses Mandanten; leer: ohne passende Gruppe kein Zugang. |
| `mfa_from_idp` | nein | Wahrheitswert | Belegt der Anmeldedienst eine Anmeldung mit mehreren Faktoren (amr mit mfa oder einer der mfa_values), entfällt der zweite Faktor von mandari für diesen Mandanten. Ohne Beleg bleibt er. |
| `mfa_values` | nein | Liste aus Zeichenkette (höchstens 300 Zeichen) (0 bis 10 Einträge) | acr-Werte (OIDC) bzw. Authentifizierungskontexte (SAML), die eine Anmeldung mit mehreren Faktoren belegen. |
| `max_session_hours` | nein | Ganzzahl (1 bis 24) | Stunden, danach meldet sich die Person neu beim Anmeldedienst an. |

Beispiel 1:

```json
{
  "enabled": true,
  "protocol": "oidc",
  "display_name": "Anmeldung der Stadtverwaltung",
  "oidc_issuer": "https://login.example.org/realms/verwaltung",
  "oidc_client_id": "mandari",
  "oidc_client_secret": "beispiel-secret",
  "allowed_domains": [
    "stadt-musterstadt.de"
  ],
  "group_roles": [
    {
      "group": "ris-sachbearbeitung",
      "role": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
    }
  ]
}
```

Beispiel 2:

```json
{
  "enabled": false,
  "protocol": "saml",
  "saml_metadata_url": "https://login.example.org/federationmetadata.xml"
}
```

### session.standard_agenda_item.create v1

**Standard-TOP anlegen.** Die Verwaltung legt einen Standard-Tagesordnungspunkt an, der in neue Tagesordnungen kommt. Ohne Angabe gilt er für alle Gremien, am Anfang, öffentlich und aktiv. Ein Betreff aus Leerzeichen oder ein unbekanntes Gremium ergibt 422. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.standard_agenda_item.create/v1.json`](../mandari/hub/contracts/schemas/session.standard_agenda_item.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff des Tagesordnungspunkts, wie er in neue Tagesordnungen übernommen wird. |
| `organization` | nein | Zeichenkette oder null (uuid) | Kennung des Gremiums, für dessen Sitzungen der Punkt gilt; null für alle Gremien. |
| `placement` | nein | Code: `start`, `end` | Am Anfang oder am Ende der Tagesordnung. |
| `order` | nein | Ganzzahl (0 bis 9999) | Reihenfolge innerhalb der Position, aufsteigend. |
| `is_public` | nein | Wahrheitswert | Öffentlicher Tagesordnungspunkt. |
| `is_active` | nein | Wahrheitswert | Nur aktive Standard-TOPs kommen in neue Tagesordnungen. |

Beispiel 1:

```json
{
  "name": "Eröffnung und Feststellung der Beschlussfähigkeit",
  "placement": "start",
  "order": 1
}
```

Beispiel 2:

```json
{
  "name": "Mitteilungen der Verwaltung",
  "organization": "2f4e6a8c-1b3d-4f5a-9c7e-8d0b2a4c6e1f",
  "placement": "end",
  "is_public": true
}
```

### session.standard_agenda_item.delete v1

**Standard-TOP löschen.** Die Verwaltung löscht einen Standard-Tagesordnungspunkt; bestehende Tagesordnungen bleiben unverändert. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.standard_agenda_item.delete/v1.json`](../mandari/hub/contracts/schemas/session.standard_agenda_item.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `standard_agenda_item` | ja | Zeichenkette (uuid) | Kennung des Standard-Tagesordnungspunkts (aus der Quittung beim Anlegen). |

Beispiel 1:

```json
{
  "standard_agenda_item": "6a1d4c2e-3b5f-4e7a-8c9d-0f1e2a3b4c5d"
}
```

### session.standard_agenda_item.update v1

**Standard-TOP ändern.** Die Verwaltung ändert einen Standard-Tagesordnungspunkt; nur die genannten Felder ändern sich. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.standard_agenda_item.update/v1.json`](../mandari/hub/contracts/schemas/session.standard_agenda_item.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `standard_agenda_item` | ja | Zeichenkette (uuid) | Kennung des Standard-Tagesordnungspunkts (aus der Quittung beim Anlegen). |
| `name` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff des Tagesordnungspunkts, wie er in neue Tagesordnungen übernommen wird. |
| `organization` | nein | Zeichenkette oder null (uuid) | Kennung des Gremiums, für dessen Sitzungen der Punkt gilt; null für alle Gremien. |
| `placement` | nein | Code: `start`, `end` | Am Anfang oder am Ende der Tagesordnung. |
| `order` | nein | Ganzzahl (0 bis 9999) | Reihenfolge innerhalb der Position, aufsteigend. |
| `is_public` | nein | Wahrheitswert | Öffentlicher Tagesordnungspunkt. |
| `is_active` | nein | Wahrheitswert | Nur aktive Standard-TOPs kommen in neue Tagesordnungen. |

Beispiel 1:

```json
{
  "standard_agenda_item": "6a1d4c2e-3b5f-4e7a-8c9d-0f1e2a3b4c5d",
  "name": "Genehmigung der Niederschrift",
  "order": 2
}
```

Beispiel 2:

```json
{
  "standard_agenda_item": "6a1d4c2e-3b5f-4e7a-8c9d-0f1e2a3b4c5d",
  "is_active": false
}
```

### session.tenant.save_meeting_formats v1

**Sitzungsformate einstellen.** Die Verwaltung wählt das Landesprofil (Kommunalverfassungsrecht für hybride und digitale Sitzungen) und weist die örtliche Rechtsgrundlage nach. Der Inhalt ersetzt diese Einstellungen ganz. Art, Datum und Fundstelle des Nachweises gelten nur zusammen. Verstößt der Inhalt gegen eine fachliche Regel, kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail; errors nennt die Felder. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.tenant.save_meeting_formats/v1.json`](../mandari/hub/contracts/schemas/session.tenant.save_meeting_formats/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `state_profile` | ja | Code: `BW`, `BY`, `BE`, `BB`, `HB`, `HH`, `HE`, `MV`, `NI`, `NW`, `RP`, `SL`, `SN`, `ST`, `SH`, `TH`, `None` | Länderkürzel; null ohne Landesprofil (nur Präsenzsitzungen). |
| `hybrid_basis_kind` | ja | Code: ``, `hauptsatzung`, `geschaeftsordnung`, `beschluss` | hauptsatzung, geschaeftsordnung oder beschluss; leer ohne Nachweis. |
| `hybrid_basis_date` | ja | Zeichenkette oder null (date) | Beschluss- oder Inkrafttretensdatum; null ohne Nachweis. |
| `hybrid_basis_reference` | ja | Zeichenkette (höchstens 255 Zeichen) | Etwa „§ 7 Hauptsatzung, Amtsblatt 2024 Nr. 5“. |
| `digital_public_registration_days` | ja | Ganzzahl oder null (0 bis 30) | Frist für die Anmeldung zum geschützten Zugang; null ohne. |

Beispiel 1:

```json
{
  "state_profile": "NI",
  "hybrid_basis_kind": "hauptsatzung",
  "hybrid_basis_date": "2024-03-01",
  "hybrid_basis_reference": "§ 7 Hauptsatzung",
  "digital_public_registration_days": null
}
```

Beispiel 2:

```json
{
  "state_profile": null,
  "hybrid_basis_kind": "",
  "hybrid_basis_date": null,
  "hybrid_basis_reference": "",
  "digital_public_registration_days": null
}
```

### session.textblock.create v1

**Textbaustein anlegen.** Die Verwaltung legt einen Textbaustein für Beschlussvorschläge und Niederschriften an. Recht im Mandanten: Einstellungen verwalten. Die Quittung nennt die Kennung des Bausteins. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.textblock.create/v1.json`](../mandari/hub/contracts/schemas/session.textblock.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel, unter dem der Baustein in der Auswahl erscheint. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text des Bausteins. Platzhalter wie {gremium}, {datum}, {sitzung} und {vorlage} ersetzt der Editor beim Einfügen. |
| `category` | nein | Code: `resolution`, `protocol`, `general` | Beschlusstext, Protokolltext oder allgemein; ohne Angabe allgemein. |
| `order` | nein | Ganzzahl (0 bis 9999) | Position in der Auswahl, aufsteigend; ohne Angabe 0. |
| `is_active` | nein | Wahrheitswert | Nur aktive Bausteine erscheinen in der Auswahl; ohne Angabe aktiv. |

Beispiel 1:

```json
{
  "title": "Einstimmig beschlossen",
  "content": "Der {gremium} beschließt einstimmig:",
  "category": "resolution",
  "order": 10,
  "is_active": true
}
```

Beispiel 2:

```json
{
  "title": "Hinweis Datenschutz",
  "content": "Die Niederschrift wird ohne personenbezogene Angaben veröffentlicht."
}
```

### session.textblock.delete v1

**Textbaustein löschen.** Die Verwaltung löscht einen Textbaustein. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.textblock.delete/v1.json`](../mandari/hub/contracts/schemas/session.textblock.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `textblock` | ja | Zeichenkette (uuid) | Kennung des Textbausteins. |

Beispiel 1:

```json
{
  "textblock": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
}
```

### session.textblock.update v1

**Textbaustein ändern.** Die Verwaltung ändert einen Textbaustein. Nur die genannten Felder ändern sich. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.textblock.update/v1.json`](../mandari/hub/contracts/schemas/session.textblock.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `textblock` | ja | Zeichenkette (uuid) | Kennung des Textbausteins (aus der Quittung beim Anlegen). |
| `title` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel, unter dem der Baustein in der Auswahl erscheint. |
| `content` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text des Bausteins. Platzhalter wie {gremium}, {datum}, {sitzung} und {vorlage} ersetzt der Editor beim Einfügen. |
| `category` | nein | Code: `resolution`, `protocol`, `general` | Beschlusstext, Protokolltext oder allgemein. |
| `order` | nein | Ganzzahl (0 bis 9999) | Position in der Auswahl, aufsteigend. |
| `is_active` | nein | Wahrheitswert | Nur aktive Bausteine erscheinen in der Auswahl. |

Beispiel 1:

```json
{
  "textblock": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
  "title": "Einstimmig beschlossen",
  "content": "Der {gremium} beschließt einstimmig:"
}
```

Beispiel 2:

```json
{
  "textblock": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
  "is_active": false
}
```

### session.two_factor_policy.save v1

**Zwei-Faktor-Pflicht einstellen.** Die Verwaltung schaltet die Zwei-Faktor-Pflicht für alle Personen des Mandanten ein oder aus. Für Administratoren und Personen mit Verwaltungsrechten gilt sie immer. Dazu die Zeit ohne Eingabe, nach der diese Personen abgemeldet werden. Recht im Mandanten: Einstellungen verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: intern
- Schema: [`session.two_factor_policy.save/v1.json`](../mandari/hub/contracts/schemas/session.two_factor_policy.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `required` | ja | Wahrheitswert | Zwei-Faktor-Authentifizierung für alle Personen des Mandanten verpflichtend. |
| `admin_idle_minutes` | nein | Code: `30`, `60`, `120`, `240`, `480`, `1440`, `10080` | Minuten ohne Eingabe, nach denen Personen mit Verwaltungsrechten abgemeldet werden. Ohne Angabe bleibt die Einstellung. |

Beispiel 1:

```json
{
  "required": true
}
```

### session.user.assign_roles v1

**Rollen zuweisen.** Die Verwaltung weist einer Person im Mandanten Rollen zu; die Liste ersetzt die bisherigen Rollen. Keine Rechteausweitung: Jede hinzugefügte oder entzogene Rolle muss im eigenen Umfang liegen (403). Der letzte Administrator bleibt Administrator (409). Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.user.assign_roles/v1.json`](../mandari/hub/contracts/schemas/session.user.assign_roles/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `user` | ja | Zeichenkette (uuid) | Kennung des Zugangs der Person im Mandanten. |
| `roles` | ja | Liste aus Zeichenkette (uuid) (0 bis 100 Einträge) | Kennungen aller Rollen, die die Person danach hat. |

Beispiel 1:

```json
{
  "user": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d",
  "roles": [
    "6b7c8d9e-0f1a-4b2c-9d3e-4f5a6b7c8d9e"
  ]
}
```

### session.user.deactivate v1

**Zugang deaktivieren.** Die Verwaltung deaktiviert den Zugang einer Person; offene Einladungen an die Person und von ihr verfallen damit. Nicht für sich selbst (422 unzulaessig), nicht für den letzten aktiven Administrator (409), Konten mit Rollen außerhalb des eigenen Umfangs nur durch einen Administrator (403). Die Quittung nennt die Kennungen der zurückgezogenen Einladungen. Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.user.deactivate/v1.json`](../mandari/hub/contracts/schemas/session.user.deactivate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `user` | ja | Zeichenkette (uuid) | Kennung des Zugangs der Person im Mandanten. |

Beispiel 1:

```json
{
  "user": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### session.user.reactivate v1

**Zugang reaktivieren.** Die Verwaltung reaktiviert einen deaktivierten Zugang mit seinen bisherigen Rollen. Konten mit Rollen außerhalb des eigenen Umfangs nur durch einen Administrator (403). Recht im Mandanten: Benutzer verwalten. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: personenbezogen
- Schema: [`session.user.reactivate/v1.json`](../mandari/hub/contracts/schemas/session.user.reactivate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `user` | ja | Zeichenkette (uuid) | Kennung des Zugangs der Person im Mandanten. |

Beispiel 1:

```json
{
  "user": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### session.voting.record v1

**Abstimmung erfassen.** Die Protokollführung erfasst die Abstimmung zu einem TOP: Art, Wahl, Ergebnis, Summen und Einzelstimmen aus der Anwesenheitsliste. Nur die genannten Angaben ändern sich. Stimmen gelten nur von stimmberechtigten Anwesenden, nach der Genehmigung der Niederschrift ändert sich nichts mehr. Ist der Vorgang in dieser Sitzung nach dem Landesprofil unzulässig, bleibt nur die Vertagung (Ergebnis deferred). Die Quittung nennt Ergebnis, Summen und Hinweise. Verstößt der Inhalt gegen eine fachliche Regel (Stimmrecht, Sperre in der Sitzung, Landesrecht, Zahl der Stimmen), kommt 422 mit der Art unzulaessig und einem ganzen Satz in detail. Recht im Mandanten: Niederschriften bearbeiten, für nichtöffentliche TOPs dazu nichtöffentliche Sitzungen sehen. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`session.voting.record/v1.json`](../mandari/hub/contracts/schemas/session.voting.record/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des TOP in Session. |
| `voting_method` | nein | Code: `summary`, `open`, `roll_call`, `secret` | Nur Summen, offen (einzeln erfasst), namentlich oder geheim. |
| `is_election` | nein | Wahrheitswert | Personalentscheidung, etwa eine Wahl in ein Gremium oder Amt. |
| `vote_result` | nein | Code: `pending`, `approved`, `rejected`, `deferred`, `withdrawn`, `noted` | Festgestelltes Ergebnis; deferred vertagt den TOP. |
| `votes_yes` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung; sonst zählen die Einzelstimmen. |
| `votes_no` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung; sonst zählen die Einzelstimmen. |
| `votes_abstain` | nein | Ganzzahl (0 bis 9999) | Nur bei Nur Summen und geheimer Abstimmung; sonst zählen die Einzelstimmen. |
| `votes` | nein | Liste aus Objekt (0 bis 1000 Einträge) | Stimmen je Person der Anwesenheitsliste; eine leere Stimme entfernt die gespeicherte. Personen ohne Eintrag in der Anwesenheitsliste bleiben unberücksichtigt. |
| `votes[].person` | ja | Zeichenkette (uuid) | Kennung der Person in Session. |
| `votes[].vote` | ja | Code: `yes`, `no`, `abstain`, `excluded`, `not_participating`, `` | Ja, Nein, Enthaltung, befangen (Mitwirkungsverbot), nicht teilgenommen oder leer (entfernen). |
| `remove_votes` | nein | Liste aus Zeichenkette (uuid) (0 bis 1000 Einträge) | Personen, deren gültige Stimme aus der Zeit vor einer Störung ausdrücklich entfernt wird. |

Beispiel 1:

```json
{
  "agenda_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "voting_method": "open",
  "vote_result": "approved",
  "votes": [
    {
      "person": "7c2e1a9b-3d4f-4e5a-9b6c-1d2e3f4a5b6c",
      "vote": "yes"
    },
    {
      "person": "8d3f2b0c-4e5a-4f6b-8c7d-2e3f4a5b6c7d",
      "vote": "abstain"
    }
  ]
}
```

Beispiel 2:

```json
{
  "agenda_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "voting_method": "secret",
  "votes_yes": 12,
  "votes_no": 3,
  "votes_abstain": 1,
  "vote_result": "approved"
}
```

Beispiel 3:

```json
{
  "agenda_item": "4b1d2c3e-5f6a-4b7c-8d9e-0f1a2b3c4d5e",
  "vote_result": "deferred"
}
```

### submission.submit v1

**Antrag einreichen.** Eine Organisation reicht einen Antrag oder eine Anfrage bei der Verwaltung ein. Handler: apps.session. Die Quittung nennt Eingangsnummer, Eingangszeit und Inhalts-Hash. Felder mit x-content sind Inhalte: Der Eigentümer speichert sie, der Befehlsweg gibt sie nie in Logs, Fehlermeldungen oder Ereignisse weiter.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`submission.submit/v1.json`](../mandari/hub/contracts/schemas/submission.submit/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application_type` | ja | Code: `motion`, `inquiry`, `resolution`, `urgent`, `amendment`, `other` | Art der Einreichung. |
| `title` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Titel. |
| `resolution_proposal` | ja, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Beschlussvorschlag. |
| `justification` | ja, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Begründung. |
| `financial_impact` | nein, Inhalt | Zeichenkette (höchstens 10000 Zeichen) | Finanzielle Auswirkungen. |
| `is_urgent` | nein | Wahrheitswert | Dringlich. |
| `urgency_reason` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Begründung der Dringlichkeit. |
| `deadline` | nein | Zeichenkette (date) | Gewünschter Beratungstermin. |
| `target_organization` | nein | Zeichenkette (uuid) | Zuständiges Gremium der Verwaltung. |
| `submitting_organization` | nein | Zeichenkette (uuid) | Einreichende Organisation. |
| `submitter` | ja, Inhalt | Objekt | Ansprechperson für Rückfragen der Verwaltung. |
| `submitter.name` | ja | Zeichenkette (höchstens 200 Zeichen) |  |
| `submitter.email` | ja | Zeichenkette (email, höchstens 254 Zeichen) |  |
| `submitter.phone` | nein | Zeichenkette (höchstens 50 Zeichen) |  |
| `co_signers` | nein, Inhalt | Liste aus Zeichenkette (höchstens 200 Zeichen) (0 bis 100 Einträge) | Mitunterzeichnende, je Eintrag ein Name. |
| `co_signers_text` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Mitunterzeichnende als Text, eine Person je Zeile, wie ihn Formulare und die Session-API annehmen; statt co_signers, nicht zusammen damit. Der Eigentümer speichert den Text unverändert (ohne Leerraum am Anfang und Ende). |
| `attachments` | nein, Inhalt | Liste aus Objekt (0 bis 100 Einträge) | Anlagen, je Eintrag Dateiname, Größe in Bytes und SHA-256 (hexadezimal) der Datei. So deckt der Inhalts-Hash der Quittung auch die Anlagen ab. Die Dateien selbst gehen als Anlagen des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; der Eigentümer prüft Größe und Hash, Dateityp und Virenprüfung und meldet nicht angenommene Anlagen in der Quittung. |
| `attachments[].name` | ja | Zeichenkette (höchstens 255 Zeichen) |  |
| `attachments[].size` | ja | Ganzzahl (0 bis …) |  |
| `attachments[].sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |
| `application_pdf` | nein | Wahrheitswert | Antragsfassung als PDF aus den übermittelten Angaben erzeugen und an den Eingang hängen (Standard: nein). |

Beispiel 1:

```json
{
  "application_type": "motion",
  "title": "Mehr Bänke im Stadtpark",
  "resolution_proposal": "Die Verwaltung wird beauftragt, zehn zusätzliche Bänke aufzustellen.",
  "justification": "Ältere Menschen finden auf den Wegen zu wenige Sitzgelegenheiten.",
  "is_urgent": false,
  "deadline": "2026-11-15",
  "target_organization": "1b4e28ba-2fa1-51d2-883f-0016d3cca427",
  "submitting_organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "submitter": {
    "name": "Erika Mustermann",
    "email": "fraktion@example.org"
  },
  "co_signers": [
    "Max Mustermann"
  ]
}
```

Beispiel 2:

```json
{
  "application_type": "inquiry",
  "title": "Zustand der Radwege",
  "resolution_proposal": "Die Verwaltung berichtet über den Zustand der Radwege.",
  "justification": "Bürgerinnen und Bürger melden Schäden.",
  "submitting_organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d",
  "submitter": {
    "name": "Erika Mustermann",
    "email": "fraktion@example.org"
  },
  "application_pdf": true,
  "attachments": [
    {
      "name": "Fotos.pdf",
      "size": 48213,
      "sha256": "3a7bd3e2360a3d29eea436fcfb7e44c735d117c42d1c1835420b6b9942dd4f1b"
    }
  ]
}
```

### submission.withdraw v1

**Einreichung zurückziehen.** Die einreichende Organisation zieht eine Einreichung zurück, solange die Verwaltung sie noch nicht zur Vorlage gemacht hat. Handler: apps.session.

- Art: Befehl
- Eigentümer: `apps.session`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`submission.withdraw/v1.json`](../mandari/hub/contracts/schemas/submission.withdraw/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `submission` | ja | Zeichenkette (uuid) | Kennung der Einreichung (aus der Quittung). |
| `submitting_organization` | nein | Zeichenkette (uuid) | Einreichende Organisation. |

Beispiel 1:

```json
{
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f",
  "submitting_organization": "3c9a1e2b-4d5f-4a6b-8c7d-9e0f1a2b3c4d"
}
```

Beispiel 2:

```json
{
  "submission": "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f"
}
```

### work.absence.cancel v1

**Abwesenheit stornieren.** Storniert eine eigene Abwesenheit; Abwesenheiten anderer sind 404. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.absence.cancel/v1.json`](../mandari/hub/contracts/schemas/work.absence.cancel/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `absence` | ja | Zeichenkette (uuid) | Kennung der Abwesenheit. |

Beispiel 1:

```json
{
  "absence": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.absence.create v1

**Abwesenheit eintragen.** Trägt eine Abwesenheit der handelnden Person ein, auf Wunsch mit Stellvertretung (ein aktives Mitglied, kein Gastzugang), Absage der Fraktionssitzungen im Zeitraum und Benachrichtigung der Stellvertretung. Von und bis sind nötig. Die Quittung nennt die Kennung der Abwesenheit. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.absence.create/v1.json`](../mandari/hub/contracts/schemas/work.absence.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `start_date` | nein | Zeichenkette (date) | Erster Tag der Abwesenheit. |
| `end_date` | nein | Zeichenkette (date) | Letzter Tag der Abwesenheit. |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Grund der Abwesenheit. |
| `deputy` | nein | Zeichenkette (uuid) | Kennung der Mitgliedschaft, die vertritt. |
| `auto_decline_meetings` | nein | Wahrheitswert | Fraktionssitzungen im Zeitraum als entschuldigt eintragen. |
| `notify_deputy` | nein | Wahrheitswert | Die Stellvertretung erhält eine Benachrichtigung. |

Beispiel 1:

```json
{
  "start_date": "2026-12-21",
  "end_date": "2027-01-06",
  "deputy": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "notify_deputy": true
}
```

### work.administration_contact.create v1

**Verwaltungskontakt anlegen.** Legt einen Kontakt in der Verwaltung an, an den Anträge ohne mandari Session per E-Mail gehen; Bezeichnung und E-Mail sind nötig. Die Quittung nennt die Kennung des Kontakts. Recht in der Organisation: Organisationseinstellungen bearbeiten. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.administration_contact.create/v1.json`](../mandari/hub/contracts/schemas/work.administration_contact.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `label` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Bezeichnung des Kontakts, etwa Ratsbüro. |
| `email` | ja, Inhalt | Zeichenkette (höchstens 254 Zeichen) | Adresse des Kontakts. |

Beispiel 1:

```json
{
  "label": "Ratsbüro",
  "email": "ratsbuero@example.org"
}
```

### work.administration_contact.delete v1

**Verwaltungskontakt entfernen.** Entfernt einen Kontakt in der Verwaltung. Recht in der Organisation: Organisationseinstellungen bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.administration_contact.delete/v1.json`](../mandari/hub/contracts/schemas/work.administration_contact.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `administration_contact` | ja | Zeichenkette (uuid) | Kennung des Kontakts. |

Beispiel 1:

```json
{
  "administration_contact": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.agenda_item_note.create v1

**Beitrag zur Diskussion eines TOPs.** Schreibt einen Beitrag in die Diskussion eines TOPs. Bei einem TOP mit Vorlage wird er ein Kommentar zur Vorlage und ist im ganzen Beratungsverlauf sichtbar, sonst bleibt er beim TOP. Ohne Text 422. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung des Beitrags und unter source, wo er liegt (paper_comment oder agenda_note). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_item_note.create/v1.json`](../mandari/hub/contracts/schemas/work.agenda_item_note.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Text des Beitrags. |
| `visibility` | nein | Code: `organization`, `consulting` | Wer den Beitrag sieht; ohne Angabe die Organisation. |
| `is_decision` | nein | Wahrheitswert | Der Beitrag gilt als Position der Fraktion. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "content": "Wir sollten den Antrag unterstützen.",
  "visibility": "organization"
}
```

### work.agenda_item_note.delete v1

**Beitrag zur Diskussion löschen.** Löscht einen eigenen Beitrag der Diskussion (Notiz am TOP oder Kommentar zur Vorlage); fremde und unbekannte Beiträge sind 404. Recht in der Organisation: Sitzungen vorbereiten. Die Quittung nennt die Kennung des Beitrags. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_item_note.delete/v1.json`](../mandari/hub/contracts/schemas/work.agenda_item_note.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `note` | ja | Zeichenkette (uuid) | Kennung des Beitrags. |

Beispiel 1:

```json
{
  "note": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.agenda_item_position.acknowledge_outcome v1

**Abweichendes Ergebnis zur Kenntnis nehmen.** Bestätigt den Hinweis, dass das Ergebnis aus dem RIS von der Position der Organisation abweicht; Position und Ergebnis bleiben. Ohne offenen Hinweis 422. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Position. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_item_position.acknowledge_outcome/v1.json`](../mandari/hub/contracts/schemas/work.agenda_item_position.acknowledge_outcome/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.agenda_item_position.adopt_previous v1

**Position aus der letzten Beratung übernehmen.** Trägt die vorgeschlagene Position aus der letzten Beratung derselben Vorlage ein, mit Begründung und Redenotizen; schon vorhandene Texte bleiben. Ohne offenen Vorschlag 422. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Position. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_item_position.adopt_previous/v1.json`](../mandari/hub/contracts/schemas/work.agenda_item_position.adopt_previous/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.agenda_item_position.dismiss_previous v1

**Position aus der letzten Beratung verwerfen.** Lehnt die vorgeschlagene Position aus der letzten Beratung derselben Vorlage ab; die Position des TOPs bleibt offen. Ohne offenen Vorschlag 422. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Position. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_item_position.dismiss_previous/v1.json`](../mandari/hub/contracts/schemas/work.agenda_item_position.dismiss_previous/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.agenda_item_position.save v1

**Position zu einem TOP speichern.** Speichert die Position der Organisation zu einem TOP (eine je Organisation und TOP); geändert werden nur die genannten Felder. Die erste inhaltliche Angabe legt die Vorbereitung der Sitzung an. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Position. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_item_position.save/v1.json`](../mandari/hub/contracts/schemas/work.agenda_item_position.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |
| `position` | nein | Code: `open`, `for`, `against`, `abstain`, `defer`, `refer`, `amended`, `info`, `other` | Position der Organisation. |
| `position_text` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Eigene Position als Freitext, nur bei der Position other (Andere); bei jeder anderen Position wird er geleert. |
| `is_final` | nein | Wahrheitswert | Die Position ist endgültig. |
| `reasoning` | nein, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Begründung der Position. |
| `outcome` | nein | Code: ``, `as_position`, `accepted`, `rejected`, `referred`, `deferred`, `noted`, `withdrawn` | Ergebnis der Beratung; leer, solange es keines gibt. Ein hier eingetragenes geht dem Ergebnis aus dem RIS vor. |
| `speaker` | nein | Zeichenkette oder null (uuid) | Kennung der Mitgliedschaft, die im Gremium redet, oder null. Die Person bekommt die Aufgabe „Rede vorbereiten“, wenn die Organisation das eingeschaltet hat. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "position": "for",
  "reasoning": "Der Radweg fehlt bisher."
}
```

### work.agenda_private_note.save v1

**Private Notiz zu einem TOP speichern.** Speichert die Notiz der Person zu einem TOP; nur sie sieht die Notiz. Eine Notiz mit Text legt die Vorbereitung der Sitzung an. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Notiz. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_private_note.save/v1.json`](../mandari/hub/contracts/schemas/work.agenda_private_note.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Text der Notiz. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "content": "Nachfragen zum Budget."
}
```

### work.agenda_speech_note.create_document v1

**Redebeitrag als Dokument anlegen.** Legt für den eigenen Redebeitrag zu einem TOP ein Dokument im Ordner „Redebeiträge“ (darunter ein Ordner je Sitzung) mit dem Dokumenttyp „Redebeitrag“ an und verknüpft es; ein bisheriger Redetext wird in das Dokument übernommen und bleibt am Redebeitrag unverändert. Ist schon ein zugängliches Dokument verknüpft, legt der Befehl nichts an. Das Dokument ist nur für die Person sichtbar, für die Organisation nur bei geteiltem Redebeitrag eines öffentlichen TOPs und mit dem Recht, Sichtbarkeiten zu ändern. Rechte in der Organisation: Sitzungen vorbereiten und Dokumente anlegen. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung des Redebeitrags, unter document die Kennung des Dokuments und unter created, ob es neu ist. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_speech_note.create_document/v1.json`](../mandari/hub/contracts/schemas/work.agenda_speech_note.create_document/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.agenda_speech_note.delete v1

**Redebeitrag zu einem TOP löschen.** Löscht den eigenen Redebeitrag zu einem TOP; gibt es keinen, bleibt es dabei. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung des TOPs und unter deleted, ob es einen gab. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_speech_note.delete/v1.json`](../mandari/hub/contracts/schemas/work.agenda_speech_note.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.agenda_speech_note.save v1

**Redebeitrag zu einem TOP speichern.** Speichert den Redebeitrag der Person zu einem TOP; geändert werden nur die genannten Felder. Der Text ist HTML des Editors und wird auf dessen Positivliste reduziert. Ein verknüpftes Dokument muss die Person öffnen dürfen (sonst 403). Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung des Redebeitrags. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.agenda_speech_note.save/v1.json`](../mandari/hub/contracts/schemas/work.agenda_speech_note.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |
| `title` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel des Redebeitrags. |
| `content` | nein, Inhalt | Zeichenkette (höchstens 1000000 Zeichen) | Text des Redebeitrags als HTML des Editors. |
| `estimated_duration` | nein | Ganzzahl (0 bis 2147483647) | Geschätzte Redezeit in Sekunden. |
| `is_shared` | nein | Wahrheitswert | Andere Mitglieder sehen den Redebeitrag. |
| `linked_document` | nein | Zeichenkette oder null (uuid) | Kennung eines Dokuments der Organisation als Redetext; null löst die Verknüpfung. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "title": "Haushaltsrede",
  "content": "<p>Sehr geehrte Damen und Herren</p>"
}
```

### work.application.create v1

**Anwendung registrieren.** Registriert eine eigene Anwendung der Organisation, die sich über mandari anmeldet und im Namen ihrer Mitglieder zugreift: Code-Ablauf mit PKCE, Zustimmung jedes Mal, Redirect-URIs nur mit https. Eine vertrauliche Anwendung braucht ein Client-Secret. Die Quittung nennt die Kennung und client_id, nie das Secret. Recht in der Organisation: Organisationseinstellungen bearbeiten. Nur die Person selbst (Oberfläche oder Browser-Sitzung), nicht eine Anwendung mit Access-Token (403); ohne eingeschalteten Anbieter 404. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.application.create/v1.json`](../mandari/hub/contracts/schemas/work.application.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 255 Zeichen) | Erscheint auf der Zustimmungsseite und unter Verbundene Anwendungen. |
| `confidential` | nein | Wahrheitswert | Anwendung auf einem Server mit Client-Secret (Vorgabe); sonst öffentlich ohne Secret. |
| `redirect_uris` | ja | Liste aus Zeichenkette (höchstens 2000 Zeichen) (0 bis 20 Einträge) | Adressen mit https; sie müssen beim Aufruf genau übereinstimmen. |
| `scopes` | ja | Liste aus Code: `openid`, `profile`, `email`, `ratsdaten:lesen`, `einreichung:schreiben`, `work:lesen`, `work:schreiben` (0 bis 7 Einträge) | Scopes, die die Anwendung erhalten darf; Nichtöffentliches nie. |
| `client_secret` | nein | Zeichenkette (Muster `^[A-Za-z0-9_-]{8,255}$`) | Neues Client-Secret, vom Aufrufer aus einem sicheren Zufallsgenerator erzeugt, mindestens 64 Zeichen; gespeichert ist nur sein Hash. |

Beispiel 1:

```json
{
  "name": "Fraktionsapp",
  "confidential": false,
  "redirect_uris": [
    "https://app.example.org/anmeldung"
  ],
  "scopes": [
    "openid",
    "work:lesen"
  ]
}
```

### work.application.delete v1

**Anwendung löschen.** Löscht eine Anwendung der Organisation mit allen ihren Zugängen. Die Quittung nennt client_id. Recht in der Organisation: Organisationseinstellungen bearbeiten. Nur die Person selbst (Oberfläche oder Browser-Sitzung), nicht eine Anwendung mit Access-Token (403); ohne eingeschalteten Anbieter 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.application.delete/v1.json`](../mandari/hub/contracts/schemas/work.application.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Ganzzahl (1 bis 2147483647) | Kennung der Anwendung der Organisation. |

Beispiel 1:

```json
{
  "application": 42
}
```

### work.application.lock v1

**Anwendung sperren.** Sperrt eine Anwendung der Organisation; alle ihre Zugänge werden widerrufen. Die Quittung nennt client_id. Recht in der Organisation: Organisationseinstellungen bearbeiten. Nur die Person selbst (Oberfläche oder Browser-Sitzung), nicht eine Anwendung mit Access-Token (403); ohne eingeschalteten Anbieter 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.application.lock/v1.json`](../mandari/hub/contracts/schemas/work.application.lock/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Ganzzahl (1 bis 2147483647) | Kennung der Anwendung der Organisation. |

Beispiel 1:

```json
{
  "application": 42
}
```

### work.application.renew_secret v1

**Neues Client-Secret setzen.** Setzt ein neues Client-Secret einer vertraulichen Anwendung der Organisation; das bisherige gilt sofort nicht mehr. Für öffentliche Anwendungen 422. Recht in der Organisation: Organisationseinstellungen bearbeiten. Nur die Person selbst (Oberfläche oder Browser-Sitzung), nicht eine Anwendung mit Access-Token (403); ohne eingeschalteten Anbieter 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.application.renew_secret/v1.json`](../mandari/hub/contracts/schemas/work.application.renew_secret/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Ganzzahl (1 bis 2147483647) | Kennung der Anwendung der Organisation. |
| `client_secret` | ja | Zeichenkette (Muster `^[A-Za-z0-9_-]{8,255}$`) | Neues Client-Secret, vom Aufrufer aus einem sicheren Zufallsgenerator erzeugt, mindestens 64 Zeichen; gespeichert ist nur sein Hash. |

Beispiel 1:

```json
{
  "application": 42,
  "client_secret": "ZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZxZx"
}
```

### work.application.unlock v1

**Anwendung entsperren.** Schaltet eine gesperrte Anwendung der Organisation wieder ein; Personen stimmen erneut zu. Die Quittung nennt client_id. Recht in der Organisation: Organisationseinstellungen bearbeiten. Nur die Person selbst (Oberfläche oder Browser-Sitzung), nicht eine Anwendung mit Access-Token (403); ohne eingeschalteten Anbieter 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.application.unlock/v1.json`](../mandari/hub/contracts/schemas/work.application.unlock/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `application` | ja | Ganzzahl (1 bis 2147483647) | Kennung der Anwendung der Organisation. |

Beispiel 1:

```json
{
  "application": 42
}
```

### work.appointment.create v1

**Termin anlegen.** Legt einen eigenen Termin im Kalender an; Eingeladene werden benachrichtigt. Recht in der Organisation: Öffentliche Sitzungen anzeigen und Termine im Kalender anlegen. Die Quittung nennt die Kennung des Termins. Geprüft wird wie im Formular der Seite; Fehler kommen als 422 mit einem Satz je Feld (Pflichtangaben, Zeitraum, Auswahl). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment.create/v1.json`](../mandari/hub/contracts/schemas/work.appointment.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel des Termins; Pflichtangabe. |
| `day` | nein | Zeichenkette oder null (date) | Erster Tag des Termins; Pflichtangabe. |
| `start_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Beginns (HH:MM), nötig außer bei ganztägigen Terminen. |
| `end_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Endes am selben Tag (HH:MM); null ohne Ende. |
| `last_day` | nein | Zeichenkette oder null (date) | Letzter Tag eines ganztägigen Termins über mehrere Tage. |
| `all_day` | nein | Wahrheitswert | Ganztägig: Nur die Tage zählen; ohne Angabe nein. |
| `location` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Ort des Termins. |
| `video_url` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Adresse der Videokonferenz. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung; sie liegt verschlüsselt. |
| `faction_meeting` | nein | Zeichenkette oder null (uuid) | Fraktionssitzung, auf die der Termin verweist; nur eine, die die Person sieht. |
| `invitees` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Mitgliedschaften der Eingeladenen; neu Eingeladene werden benachrichtigt, Abgewählte fallen weg. |
| `visibility` | nein | Code: `organization`, `meeting_type`, `private` | Alle Mitglieder, die Teilnehmenden einer Sitzungsart oder nur die Person und die Eingeladenen; ohne Angabe alle Mitglieder. |
| `meeting_type` | nein | Zeichenkette oder null (uuid) | Sitzungsart, deren Teilnehmende den Termin sehen (bei dieser Sichtbarkeit nötig). |
| `calendar_uid` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Kennung (UID) des Termins in einem Kalenderprogramm, das über CalDAV abgleicht; liegt verschlüsselt. |
| `calendar_resource` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Name der Datei des Termins beim Abgleich über CalDAV; liegt verschlüsselt. |

Beispiel 1:

```json
{
  "title": "Vorbesprechung Haushalt",
  "day": "2026-12-03",
  "start_time": "18:00",
  "end_time": "19:30",
  "location": "Fraktionsbüro",
  "invitees": [
    "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
  ]
}
```

Beispiel 2:

```json
{
  "title": "Klausur",
  "day": "2027-01-15",
  "last_day": "2027-01-16",
  "all_day": true,
  "visibility": "private"
}
```

### work.appointment.delete v1

**Termin löschen.** Löscht einen Termin samt Einladungen. Recht in der Organisation: Öffentliche Sitzungen anzeigen; ändern darf, wer den Termin angelegt hat und weiter Termine anlegen darf, oder wer alle Termine verwaltet (nicht bei privaten Terminen anderer). Ein Termin, den die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment.delete/v1.json`](../mandari/hub/contracts/schemas/work.appointment.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment` | ja | Zeichenkette (uuid) | Kennung des Termins. |

Beispiel 1:

```json
{
  "appointment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.appointment.respond v1

**Auf eine Einladung antworten.** Zusage, vielleicht oder Absage auf die eigene Einladung zu einem Termin; ohne Einladung 422 unzulaessig. Recht in der Organisation: Öffentliche Sitzungen anzeigen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment.respond/v1.json`](../mandari/hub/contracts/schemas/work.appointment.respond/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment` | ja | Zeichenkette (uuid) | Kennung des Termins. |
| `response` | ja | Code: `zugesagt`, `vielleicht`, `abgesagt` | Zusage, vielleicht oder Absage. |

Beispiel 1:

```json
{
  "appointment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "response": "zugesagt"
}
```

### work.appointment.update v1

**Termin ändern.** Ändert einen Termin; nur die genannten Felder ändern sich. Recht in der Organisation: Öffentliche Sitzungen anzeigen; ändern darf, wer den Termin angelegt hat und weiter Termine anlegen darf, oder wer alle Termine verwaltet (nicht bei privaten Terminen anderer). Ein Termin, den die Person nicht sieht, ist 404. Geprüft wird wie im Formular der Seite; Fehler kommen als 422 mit einem Satz je Feld (Pflichtangaben, Zeitraum, Auswahl). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment.update/v1.json`](../mandari/hub/contracts/schemas/work.appointment.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment` | ja | Zeichenkette (uuid) | Kennung des Termins. |
| `title` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel des Termins; Pflichtangabe. |
| `day` | nein | Zeichenkette oder null (date) | Erster Tag des Termins; Pflichtangabe. |
| `start_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Beginns (HH:MM), nötig außer bei ganztägigen Terminen. |
| `end_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Endes am selben Tag (HH:MM); null ohne Ende. |
| `last_day` | nein | Zeichenkette oder null (date) | Letzter Tag eines ganztägigen Termins über mehrere Tage. |
| `all_day` | nein | Wahrheitswert | Ganztägig: Nur die Tage zählen. |
| `location` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Ort des Termins. |
| `video_url` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Adresse der Videokonferenz. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung; sie liegt verschlüsselt. |
| `faction_meeting` | nein | Zeichenkette oder null (uuid) | Fraktionssitzung, auf die der Termin verweist; nur eine, die die Person sieht. |
| `invitees` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Mitgliedschaften der Eingeladenen; neu Eingeladene werden benachrichtigt, Abgewählte fallen weg. Ohne Angabe bleiben die Einladungen. |
| `visibility` | nein | Code: `organization`, `meeting_type`, `private` | Alle Mitglieder, die Teilnehmenden einer Sitzungsart oder nur die Person und die Eingeladenen. |
| `meeting_type` | nein | Zeichenkette oder null (uuid) | Sitzungsart, deren Teilnehmende den Termin sehen (bei dieser Sichtbarkeit nötig). |

Beispiel 1:

```json
{
  "appointment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "start_time": "18:30",
  "end_time": null
}
```

### work.appointment_poll.add_proposal v1

**Vorschlag ergänzen.** Nimmt einen weiteren Zeitpunkt in die offene Umfrage auf; die Gefragten werden benachrichtigt. Ist die Umfrage abgeschlossen, der Zeitpunkt unvollständig oder schon vorhanden oder sind es 20 Vorschläge, kommt 422 unzulaessig mit dem Grund. Recht in der Organisation: Öffentliche Sitzungen anzeigen; ändern darf, wer die Umfrage angelegt hat und weiter Termine anlegen darf, oder wer alle Termine verwaltet. Eine Umfrage, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment_poll.add_proposal/v1.json`](../mandari/hub/contracts/schemas/work.appointment_poll.add_proposal/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment_poll` | ja | Zeichenkette (uuid) | Kennung der Terminumfrage. |
| `day` | nein | Zeichenkette (date) | Tag des Vorschlags; Pflichtangabe. |
| `start_time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Beginns (HH:MM); Pflichtangabe. |
| `end_time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Endes am selben Tag (HH:MM). |

Beispiel 1:

```json
{
  "appointment_poll": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "day": "2027-01-29",
  "start_time": "10:00",
  "end_time": "16:00"
}
```

### work.appointment_poll.create v1

**Terminumfrage anlegen.** Legt eine Terminumfrage mit mindestens zwei Vorschlägen an und fragt alle Mitglieder, die Teilnehmenden einer Sitzungsart oder ausgewählte Mitglieder; wer fragt, stimmt mit ab. Die Gefragten werden benachrichtigt. Recht in der Organisation: Öffentliche Sitzungen anzeigen und Termine im Kalender anlegen. Die Quittung nennt die Kennung der Umfrage. Geprüft wird wie im Formular der Seite; Fehler kommen als 422 mit einem Satz je Feld (Pflichtangaben, Zeitraum, Auswahl). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment_poll.create/v1.json`](../mandari/hub/contracts/schemas/work.appointment_poll.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel der Umfrage; Pflichtangabe. |
| `location` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Ort des späteren Termins. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung; sie liegt verschlüsselt. |
| `answer_by` | nein | Zeichenkette oder null (date) | Frist für die Antworten. |
| `results_visibility` | nein | Code: `immer`, `nach_antwort`, `nach_frist` | Wann Gefragte und Gäste die Antworten der anderen sehen: immer, erst nach der eigenen Antwort oder erst nach der Antwortfrist; ohne Angabe immer. Bei „immer“ sehen Gäste ohne Konto die Zahl der Antworten je Vorschlag schon vor ihrer eigenen Antwort. Wer die Umfrage ändern darf, sieht sie immer. |
| `ask` | nein | Code: `alle`, `art`, `auswahl` | Alle Mitglieder, die Teilnehmenden einer Sitzungsart oder ausgewählte Mitglieder; ohne Angabe alle. |
| `meeting_type` | nein | Zeichenkette oder null (uuid) | Sitzungsart, deren Teilnehmende gefragt werden. |
| `asked` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Mitgliedschaften der Gefragten bei ausgewählten Mitgliedern. |
| `proposals` | nein | Liste aus Objekt (0 bis 20 Einträge) | Vorgeschlagene Zeitpunkte, mindestens zwei, höchstens 20. |
| `proposals[].day` | nein | Zeichenkette (date) | Tag des Vorschlags; Pflichtangabe. |
| `proposals[].start_time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Beginns (HH:MM); Pflichtangabe. |
| `proposals[].end_time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Endes am selben Tag (HH:MM). |

Beispiel 1:

```json
{
  "title": "Klausurtagung",
  "ask": "auswahl",
  "asked": [
    "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
    "c1a2b3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
  ],
  "answer_by": "2026-12-05",
  "proposals": [
    {
      "day": "2027-01-15",
      "start_time": "10:00",
      "end_time": "16:00"
    },
    {
      "day": "2027-01-22",
      "start_time": "10:00"
    }
  ]
}
```

### work.appointment_poll.decide v1

**Terminumfrage festlegen.** Legt einen Vorschlag fest und schließt die Umfrage ab: Daraus wird ein Termin der Gefragten mit ihren Antworten als Zusage oder Absage, mit outcome meeting eine interne Sitzung (Recht Fraktionssitzungen erstellen). Ist die Umfrage schon abgeschlossen oder gehört der Vorschlag nicht zu ihr, kommt 422 unzulaessig. Recht in der Organisation: Öffentliche Sitzungen anzeigen; ändern darf, wer die Umfrage angelegt hat und weiter Termine anlegen darf, oder wer alle Termine verwaltet. Eine Umfrage, die die Person nicht sieht, ist 404. Die Quittung nennt unter outcome die Art und unter appointment bzw. meeting die Kennung. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment_poll.decide/v1.json`](../mandari/hub/contracts/schemas/work.appointment_poll.decide/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment_poll` | ja | Zeichenkette (uuid) | Kennung der Terminumfrage. |
| `proposal` | ja | Zeichenkette (uuid) | Kennung des Vorschlags, der gilt. |
| `outcome` | nein | Code: `appointment`, `meeting` | Termin (appointment) oder interne Sitzung (meeting); ohne Angabe Termin. |
| `meeting_type` | nein | Zeichenkette (uuid) | Sitzungsart der internen Sitzung; ohne Angabe die Standardart der Person. |

Beispiel 1:

```json
{
  "appointment_poll": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "proposal": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
}
```

Beispiel 2:

```json
{
  "appointment_poll": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "proposal": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
  "outcome": "meeting"
}
```

### work.appointment_poll.delete v1

**Terminumfrage löschen.** Löscht eine Terminumfrage; ein daraus entstandener Termin bleibt. Recht in der Organisation: Öffentliche Sitzungen anzeigen; ändern darf, wer die Umfrage angelegt hat und weiter Termine anlegen darf, oder wer alle Termine verwaltet. Eine Umfrage, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment_poll.delete/v1.json`](../mandari/hub/contracts/schemas/work.appointment_poll.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment_poll` | ja | Zeichenkette (uuid) | Kennung der Terminumfrage. |

Beispiel 1:

```json
{
  "appointment_poll": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.appointment_poll.respond v1

**Auf eine Terminumfrage antworten.** Antworten der gefragten Person je Vorschlag: ja, wenn nötig oder nein. Ist die Umfrage abgeschlossen, die Person nicht gefragt oder nennt die Antwort keinen Vorschlag der Umfrage, kommt 422 unzulaessig. Recht in der Organisation: Öffentliche Sitzungen anzeigen. Die Quittung nennt unter saved die Zahl der Antworten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment_poll.respond/v1.json`](../mandari/hub/contracts/schemas/work.appointment_poll.respond/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment_poll` | ja | Zeichenkette (uuid) | Kennung der Terminumfrage. |
| `answers` | ja | Liste aus Objekt (0 bis 20 Einträge) | Je Vorschlag eine Antwort. |
| `answers[].proposal` | ja | Zeichenkette (uuid) | Kennung des Vorschlags. |
| `answers[].choice` | ja | Code: `ja`, `notfalls`, `nein` | Ja, wenn nötig oder nein. |

Beispiel 1:

```json
{
  "appointment_poll": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "answers": [
    {
      "proposal": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
      "choice": "ja"
    },
    {
      "proposal": "c1a2b3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d",
      "choice": "notfalls"
    }
  ]
}
```

### work.appointment_poll.revoke_link v1

**Link für Gäste einer Terminumfrage widerrufen.** Widerruft den Link für Gäste einer Terminumfrage (Issue #1489); auch die eigenen Links der Gäste gelten danach nicht mehr, ihre Antworten bleiben in der Umfrage. Die Quittung sagt unter revoked, ob es einen Link gab. Recht in der Organisation: Öffentliche Sitzungen anzeigen; ändern darf, wer die Umfrage angelegt hat und weiter Termine anlegen darf, oder wer alle Termine verwaltet. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment_poll.revoke_link/v1.json`](../mandari/hub/contracts/schemas/work.appointment_poll.revoke_link/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment_poll` | ja | Zeichenkette (uuid) | Kennung der Terminumfrage. |

Beispiel 1:

```json
{
  "appointment_poll": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.appointment_poll.share_link v1

**Link für Gäste einer Terminumfrage einschalten.** Schaltet einen Link ein, über den Gäste ohne Konto an der Terminumfrage teilnehmen (Issue #1489): Sie sehen nur diese Umfrage, nennen einen Namen und antworten je Vorschlag. Ein neuer Link ersetzt den bisherigen. Der Link ist signiert, gespeichert wird kein Token; die Seite der Umfrage zeigt ihn allen, die sie ändern dürfen. Die Quittung sagt unter renewed, ob es schon einen Link gab. Nur die Person selbst, nicht eine Anwendung in ihrem Namen. Recht in der Organisation: Öffentliche Sitzungen anzeigen; ändern darf, wer die Umfrage angelegt hat und weiter Termine anlegen darf, oder wer alle Termine verwaltet. Eine abgeschlossene Umfrage bekommt keinen Link (422). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.appointment_poll.share_link/v1.json`](../mandari/hub/contracts/schemas/work.appointment_poll.share_link/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `appointment_poll` | ja | Zeichenkette (uuid) | Kennung der Terminumfrage. |

Beispiel 1:

```json
{
  "appointment_poll": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.approval.decide v1

**Freigabe entscheiden.** Erteilt oder verweigert eine angefragte Freigabe, mit Kommentar. Entscheiden darf nur die angefragte Person, solange sie Zugriff auf das Dokument hat. Recht in der Organisation: Dokumente ansehen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.approval.decide/v1.json`](../mandari/hub/contracts/schemas/work.approval.decide/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `approval` | ja | Zeichenkette (uuid) | Kennung der Freigabe-Anfrage. |
| `decision` | ja | Code: `approve`, `reject` | Freigeben oder ablehnen. |
| `comment` | nein, Inhalt | Zeichenkette (höchstens 10000 Zeichen) | Begründung oder Hinweis. |

Beispiel 1:

```json
{
  "approval": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "decision": "approve",
  "comment": "Einverstanden."
}
```

### work.approval.request v1

**Freigabe anfragen.** Fragt bei einem Mitglied (nie einem Gast) die Freigabe eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper) an. Braucht die Person dafür erst Zugriff, ist das eine Freigabe und nur mit dem Recht zum Teilen möglich; sie erhält die Stufe Kommentieren. Nötig ist Zugriff auf das Dokument. Recht in der Organisation: Dokumente bearbeiten. Die Quittung nennt die Anfrage und ob sie neu ist (created). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.approval.request/v1.json`](../mandari/hub/contracts/schemas/work.approval.request/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `approver` | ja | Zeichenkette (uuid) | Mitgliedschaft der Person, die entscheiden soll. |
| `approval_type` | ja | Code: `chair`, `vice_chair`, `council`, `party_lead` | Rolle, in der die Person entscheidet. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "approver": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f",
  "approval_type": "chair"
}
```

### work.calendar_device.create v1

**Zugang für ein Kalenderprogramm anlegen.** Legt einen eigenen Zugang für den Abgleich über CalDAV an (Issue #1489): Benutzername ist die E-Mail-Adresse des Kontos, das Passwort ist signiert und wird nicht gespeichert; die Seite zeigt es einmal. Der Zugang erlaubt nur den Kalender der Organisation. Nur die Person selbst, nicht eine Anwendung in ihrem Namen. Recht in der Organisation: Öffentliche Sitzungen anzeigen. Die Quittung nennt die Kennung des Zugangs. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.calendar_device.create/v1.json`](../mandari/hub/contracts/schemas/work.calendar_device.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Name des Geräts oder Programms, etwa „iPhone“; liegt verschlüsselt. |

Beispiel 1:

```json
{
  "name": "iPhone"
}
```

### work.calendar_device.delete v1

**Zugang für ein Kalenderprogramm entfernen.** Entfernt einen eigenen Zugang für den Abgleich über CalDAV (Issue #1489); sein Passwort gilt sofort nicht mehr. Nur die Person selbst, nicht eine Anwendung in ihrem Namen. Ein fremder oder unbekannter Zugang ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.calendar_device.delete/v1.json`](../mandari/hub/contracts/schemas/work.calendar_device.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Zugangs. |

Beispiel 1:

```json
{
  "device": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.calendar_feed.regenerate v1

**Kalender-Feed erneuern.** Erzeugt die Adresse des persönlichen Kalender-Feeds neu; die bisherige gilt sofort nicht mehr. Das Token erzeugt der Aufrufer aus einem sicheren Zufallsgenerator (mindestens 43 Zeichen); gespeichert ist nur sein Hash, die Quittung nennt es nie, unter renewed aber, ob es schon einen Feed gab. Nur die Person selbst, nicht eine Anwendung mit Access-Token (403). Recht in der Organisation: Start ansehen, auch für Gastzugänge; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.calendar_feed.regenerate/v1.json`](../mandari/hub/contracts/schemas/work.calendar_feed.regenerate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `token` | ja | Zeichenkette (Muster `^[A-Za-z0-9_-]{8,255}$`) | Token der neuen Adresse, URL-tauglich, mindestens 43 Zeichen. |

Beispiel 1:

```json
{
  "token": "q3V9xL2mT8kR4wN6pB1sY7cF0hJ5gD2aE9uZ3iO8vXk"
}
```

### work.change_request.approve v1

**Änderungsantrag genehmigen.** Genehmigt einen offenen Antrag und wendet die Änderung an; ohne Administrator-Rolle nur, wenn das keine Rechte über die eigenen hinaus vergibt. Die antragstellende Person wird benachrichtigt. Recht in der Organisation: Start ansehen; entscheiden darf, wer Mitglieder bearbeiten oder Rollen verwalten darf (Administratoren immer), sonst 403. Offene Anträge anderer Organisationen und entschiedene sind 404. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.change_request.approve/v1.json`](../mandari/hub/contracts/schemas/work.change_request.approve/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `change_request` | ja | Zeichenkette (uuid) | Kennung des Antrags. |

Beispiel 1:

```json
{
  "change_request": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.change_request.reject v1

**Änderungsantrag ablehnen.** Lehnt einen offenen Antrag ab, auf Wunsch mit Kommentar; die antragstellende Person wird benachrichtigt. Recht in der Organisation: Start ansehen; entscheiden darf, wer Mitglieder bearbeiten oder Rollen verwalten darf (Administratoren immer), sonst 403. Offene Anträge anderer Organisationen und entschiedene sind 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.change_request.reject/v1.json`](../mandari/hub/contracts/schemas/work.change_request.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `change_request` | ja | Zeichenkette (uuid) | Kennung des Antrags. |
| `comment` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Kommentar für die antragstellende Person. |

Beispiel 1:

```json
{
  "change_request": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "comment": "Bitte zuerst im Vorstand besprechen."
}
```

### work.change_request.submit v1

**Änderungsantrag einreichen.** Beantragt andere Rollen (role_change mit roles), Gremien (committee_change mit committees) oder einzelne Rechte (permission_request mit permissions); Art und Begründung sind nötig. Die Administration wird benachrichtigt. Die Quittung nennt die Kennung des Antrags. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.change_request.submit/v1.json`](../mandari/hub/contracts/schemas/work.change_request.submit/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `request_type` | nein | Code: `role_change`, `committee_change`, `permission_request` | Art des Antrags. |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 5000 Zeichen) | Warum die Änderung nötig ist. |
| `roles` | nein | Liste aus Zeichenkette (uuid) (0 bis 100 Einträge) | Gewünschte Rollen (role_change). |
| `committees` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Gewünschte Gremien (committee_change). |
| `permissions` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Codes der gewünschten Rechte (permission_request), etwa motions.view. |

Beispiel 1:

```json
{
  "request_type": "role_change",
  "reason": "Ich übernehme die Pressearbeit.",
  "roles": [
    "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
  ]
}
```

### work.change_request.withdraw v1

**Änderungsantrag zurückziehen.** Zieht einen eigenen offenen Antrag zurück; Anträge anderer sind 404. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.change_request.withdraw/v1.json`](../mandari/hub/contracts/schemas/work.change_request.withdraw/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `change_request` | ja | Zeichenkette (uuid) | Kennung des Antrags. |

Beispiel 1:

```json
{
  "change_request": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.checklistitem.create v1

**Punkt der Checkliste anlegen.** Legt einen Punkt am Ende der Checkliste eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper) an. Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Die Quittung nennt den Punkt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.checklistitem.create/v1.json`](../mandari/hub/contracts/schemas/work.checklistitem.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `title` | ja, Inhalt | Zeichenkette (höchstens 300 Zeichen) | Text des Punkts. Leer ergibt 422 mit der Meldung „Titel ist erforderlich.“ |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Begründung prüfen"
}
```

### work.checklistitem.delete v1

**Punkt der Checkliste löschen.** Löscht einen Punkt der Checkliste eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper). Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.checklistitem.delete/v1.json`](../mandari/hub/contracts/schemas/work.checklistitem.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `item` | ja | Zeichenkette (uuid) | Kennung des Punkts. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "item": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

### work.checklistitem.toggle v1

**Punkt der Checkliste abhaken.** Hakt einen Punkt der Checkliste eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper) ab oder öffnet ihn wieder. Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Die Quittung nennt den neuen Stand (completed). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.checklistitem.toggle/v1.json`](../mandari/hub/contracts/schemas/work.checklistitem.toggle/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `item` | ja | Zeichenkette (uuid) | Kennung des Punkts. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "item": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

### work.coalition.accept v1

**Einladung in eine Koalition annehmen.** Nimmt die Einladung der eigenen Organisation in eine Koalition an (Issue #582): Ab jetzt erreichen Freigaben an die Koalition auch die eigene Organisation. Die anderen Organisationen der Koalition werden informiert. Recht in der Organisation: Dokumente teilen und Gastzugänge und Freigaben verwalten (eines allein reicht nicht); nur die Person selbst, keine Anwendung in ihrem Namen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.coalition.accept/v1.json`](../mandari/hub/contracts/schemas/work.coalition.accept/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `coalition` | ja | Zeichenkette (uuid) | Kennung der Koalition. |

Beispiel 1:

```json
{
  "coalition": "9c1d2e3f-4a5b-4c6d-8e7f-0a1b2c3d4e5f"
}
```

### work.coalition.create v1

**Koalition gründen.** Gründet eine Koalition, eine Gruppe von Organisationen, die gemeinsam Freigaben empfangen (Issue #582). Die eigene Organisation ist ihr erstes Mitglied und pflegt sie; weitere lädt jedes Mitglied ein. Recht in der Organisation: Dokumente teilen und Gastzugänge und Freigaben verwalten (eines allein reicht nicht); nur die Person selbst, keine Anwendung in ihrem Namen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.coalition.create/v1.json`](../mandari/hub/contracts/schemas/work.coalition.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 200 Zeichen) | Name der Koalition, etwa „Ampel im Rat“; verschlüsselt gespeichert. |

Beispiel 1:

```json
{
  "name": "Ampel im Rat"
}
```

### work.coalition.invite v1

**Organisation in eine Koalition einladen.** Lädt eine Organisation in eine Koalition ein, der die eigene Organisation angehört (Issue #582): aus der Suche der eigenen Partei (organization) oder über ihren Kurznamen (short_name), genau eines. Sie gehört erst nach ihrem Beitritt dazu (work.coalition.accept). Die eingeladene Organisation und alle Organisationen der Koalition werden informiert. Höchstens 20 Einladungen je Organisation in 24 Stunden. Recht in der Organisation: Dokumente teilen und Gastzugänge und Freigaben verwalten (eines allein reicht nicht); nur die Person selbst, keine Anwendung in ihrem Namen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.coalition.invite/v1.json`](../mandari/hub/contracts/schemas/work.coalition.invite/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `coalition` | ja | Zeichenkette (uuid) | Kennung der Koalition. |
| `organization` | nein | Zeichenkette (uuid) | Kennung der Organisation aus der Suche im Teilen-Dialog (nur Organisationen derselben Partei). |
| `short_name` | nein | Zeichenkette (höchstens 100 Zeichen) | Kurzname der Organisation, wie in deren Adresse /work/&lt;kurzname&gt;/. |

Beispiel 1:

```json
{
  "coalition": "9c1d2e3f-4a5b-4c6d-8e7f-0a1b2c3d4e5f",
  "short_name": "partner-fraktion"
}
```

### work.coalition.leave v1

**Aus einer Koalition austreten.** Die eigene Organisation tritt aus einer Koalition aus oder lehnt eine Einladung ab (Issue #582). Ihre Freigaben an die Koalition enden, ihr Zugriff auf die Freigaben der anderen sofort, auch in offenen Bearbeitungen. Pflegte sie die Koalition, übernimmt unter den aktiven (nicht gesperrten) Mitgliedern das, das am längsten dabei ist; gibt es kein aktives, das dienstälteste gesperrte. Ohne Mitglieder endet die Koalition. Mit action prüft der Befehl unter der Sperre, ob die Organisation noch Mitglied (leave) bzw. noch eingeladen (decline) ist, und ändert sonst nichts (422). Recht in der Organisation: Dokumente teilen und Gastzugänge und Freigaben verwalten (eines allein reicht nicht); nur die Person selbst, keine Anwendung in ihrem Namen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.coalition.leave/v1.json`](../mandari/hub/contracts/schemas/work.coalition.leave/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `coalition` | ja | Zeichenkette (uuid) | Kennung der Koalition. |
| `action` | nein | Code: `leave`, `decline` | leave: austreten, nur als Mitglied. decline: Einladung ablehnen, nur solange sie offen ist. Ohne Angabe wie bisher: austreten oder ablehnen, was gerade zutrifft. |

Beispiel 1:

```json
{
  "coalition": "9c1d2e3f-4a5b-4c6d-8e7f-0a1b2c3d4e5f"
}
```

Beispiel 2:

```json
{
  "coalition": "9c1d2e3f-4a5b-4c6d-8e7f-0a1b2c3d4e5f",
  "action": "decline"
}
```

### work.coalition.rename v1

**Koalition umbenennen.** Benennt eine Koalition um, der die eigene Organisation angehört (Issue #582). Recht in der Organisation: Dokumente teilen und Gastzugänge und Freigaben verwalten (eines allein reicht nicht); nur die Person selbst, keine Anwendung in ihrem Namen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.coalition.rename/v1.json`](../mandari/hub/contracts/schemas/work.coalition.rename/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `coalition` | ja | Zeichenkette (uuid) | Kennung der Koalition. |
| `name` | ja | Zeichenkette (höchstens 200 Zeichen) | Name der Koalition, etwa „Ampel im Rat“; verschlüsselt gespeichert. |

Beispiel 1:

```json
{
  "coalition": "9c1d2e3f-4a5b-4c6d-8e7f-0a1b2c3d4e5f",
  "name": "Ampel im Rat"
}
```

### work.comment.create v1

**Kommentar anlegen.** Legt einen Kommentar, eine Antwort oder einen Änderungsvorschlag an einem Dokument der Fraktion an. Ein Vorschlag gilt nur an einer markierten Stelle und nicht für Antworten; ohne eigenen Text beschreibt der Kommentar den Vorschlag. Kommentieren darf, wer am Dokument mindestens die Stufe Kommentieren hat, auch Gäste mit Freigabe. Autorin und bisherige Kommentierende werden benachrichtigt. Recht in der Organisation: Dokumente kommentieren (Gäste: Freigabe des Dokuments). Die Quittung nennt den Kommentar und die Marke im Text (mark). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.comment.create/v1.json`](../mandari/hub/contracts/schemas/work.comment.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `content` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text des Kommentars. |
| `parent` | nein | Zeichenkette (uuid) | Kommentar desselben Dokuments, auf den geantwortet wird. |
| `selected_text` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text der markierten Stelle (Inline-Kommentar). |
| `selection_start` | nein | Ganzzahl (0 bis 2147483647) | Position im Text. |
| `selection_end` | nein | Ganzzahl (0 bis 2147483647) | Position im Text. |
| `mark` | nein | Zeichenkette (uuid) | Kennung der Marke im Editor; ohne Angabe eine neue. |
| `suggestion` | nein, Inhalt | Zeichenkette (höchstens 10000 Zeichen) | Vorgeschlagener Ersatz für die markierte Stelle; leer streicht sie. |
| `ai_generated` | nein | Wahrheitswert | Der Vorschlag stammt vom KI-Assistenten und wird so gekennzeichnet. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "content": "Bitte die Zahlen prüfen."
}
```

Beispiel 2:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "selected_text": "zeitnah",
  "suggestion": "bis zum 31.03.2027",
  "mark": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

### work.comment.resolve v1

**Kommentar erledigen.** Markiert einen Kommentar als erledigt oder nimmt einen Änderungsvorschlag an bzw. lehnt ihn ab. Erledigen dürfen die Verfasser und wer alle Anträge bearbeiten darf; annehmen nur, wer den Text gerade bearbeiten darf. Ein schon entschiedener Vorschlag bleibt, wie er ist (already_decided in der Quittung). Recht in der Organisation: Dokumente kommentieren (Gäste: Freigabe des Dokuments). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.comment.resolve/v1.json`](../mandari/hub/contracts/schemas/work.comment.resolve/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `comment` | ja | Zeichenkette (uuid) | Kennung des Kommentars. |
| `decision` | nein | Code: `accept`, `reject` | Änderungsvorschlag annehmen oder ablehnen. |

Beispiel 1:

```json
{
  "comment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

Beispiel 2:

```json
{
  "comment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "decision": "accept"
}
```

### work.council_party.create v1

**Ratsfraktion anlegen.** Legt eine Ratsfraktion an; Name und Kurzname sind nötig, der Kurzname je Organisation eindeutig. Die Quittung nennt die Kennung der Ratsfraktion. Recht in der Organisation: Organisationseinstellungen bearbeiten. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.council_party.create/v1.json`](../mandari/hub/contracts/schemas/work.council_party.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name der Ratsfraktion. |
| `short_name` | ja, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Kurzname, je Organisation eindeutig. |
| `email` | nein, Inhalt | Zeichenkette (höchstens 254 Zeichen) | Adresse für den Antragsversand. |
| `contact_name` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name der Ansprechperson. |
| `contact_phone` | nein, Inhalt | Zeichenkette (höchstens 50 Zeichen) | Telefonnummer der Ansprechperson. |
| `color` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Farbe als Hexwert, etwa #6b7280; ein ungültiger Wert behält die bisherige bzw. die Vorgabe. |
| `is_coalition_member` | nein | Wahrheitswert | Die Fraktion gehört zur Koalition. |
| `coalition_order` | nein | Ganzzahl (-1000000 bis 1000000) | Position in der Koalition, aufsteigend. |

Beispiel 1:

```json
{
  "name": "Fraktion Grün",
  "short_name": "GRÜNE",
  "color": "#16a34a",
  "is_coalition_member": true
}
```

### work.council_party.delete v1

**Ratsfraktion löschen.** Löscht eine Ratsfraktion. Recht in der Organisation: Organisationseinstellungen bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.council_party.delete/v1.json`](../mandari/hub/contracts/schemas/work.council_party.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `council_party` | ja | Zeichenkette (uuid) | Kennung der Ratsfraktion. |

Beispiel 1:

```json
{
  "council_party": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.council_party.update v1

**Ratsfraktion ändern.** Ändert eine Ratsfraktion; nur die genannten Felder. Der Kurzname bleibt je Organisation eindeutig. Recht in der Organisation: Organisationseinstellungen bearbeiten. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.council_party.update/v1.json`](../mandari/hub/contracts/schemas/work.council_party.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `council_party` | ja | Zeichenkette (uuid) | Kennung der Ratsfraktion. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name der Ratsfraktion. |
| `short_name` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Kurzname, je Organisation eindeutig. |
| `email` | nein, Inhalt | Zeichenkette (höchstens 254 Zeichen) | Adresse für den Antragsversand. |
| `contact_name` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name der Ansprechperson. |
| `contact_phone` | nein, Inhalt | Zeichenkette (höchstens 50 Zeichen) | Telefonnummer der Ansprechperson. |
| `color` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Farbe als Hexwert, etwa #6b7280; ein ungültiger Wert behält die bisherige bzw. die Vorgabe. |
| `is_coalition_member` | nein | Wahrheitswert | Die Fraktion gehört zur Koalition. |
| `coalition_order` | nein | Ganzzahl (-1000000 bis 1000000) | Position in der Koalition, aufsteigend. |
| `is_active` | nein | Wahrheitswert | Die Fraktion sitzt im Rat. |

Beispiel 1:

```json
{
  "council_party": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "is_coalition_member": false
}
```

### work.data_export.create v1

**Datenexport anstoßen.** Stößt den Export der eigenen Daten an (Art. 15 und 20 DSGVO); während eines laufenden Exports geht es nicht. Auch im Auslauf einer Mitgliedschaft (Nur Lesen, Löschung nach 30 Tagen), dort ohne Rechte. Die Quittung nennt die Kennung des Exports. Läuft schon ein Export, kommt 409 export-laeuft mit dem Satz der Seite. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.data_export.create/v1.json`](../mandari/hub/contracts/schemas/work.data_export.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `format` | nein | Code: `json`, `pdf` | JSON (Vorgabe) oder PDF. |

Beispiel 1:

```json
{
  "format": "pdf"
}
```

### work.data_export.delete v1

**Datenexport löschen.** Löscht einen eigenen Export samt Datei; Exporte anderer sind 404. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.data_export.delete/v1.json`](../mandari/hub/contracts/schemas/work.data_export.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `data_export` | ja | Zeichenkette (uuid) | Kennung des Exports. |

Beispiel 1:

```json
{
  "data_export": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.document.assign v1

**Federführung übertragen.** Überträgt die Federführung eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper) an ein aktives Mitglied oder entfernt sie (null). Wer der Person damit erst Zugang gibt, braucht das Recht zum Teilen. Die neu zuständige Person wird benachrichtigt. Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.assign/v1.json`](../mandari/hub/contracts/schemas/work.document.assign/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `responsible` | ja | Zeichenkette oder null (uuid) | Mitgliedschaft der zuständigen Person. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "responsible": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

Beispiel 2:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "responsible": null
}
```

### work.document.assign_contributors v1

**Mitarbeit festlegen.** Legt fest, wer an einem Dokument der Fraktion mitarbeitet (ersetzt die bisherige Liste; leer entfernt alle). Wer Personen damit erst Zugang gibt, braucht das Recht zum Teilen. Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.assign_contributors/v1.json`](../mandari/hub/contracts/schemas/work.document.assign_contributors/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `contributors` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Mitgliedschaften der Mitarbeitenden. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "contributors": [
    "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f",
    "c4d5e6f7-8a9b-4c0d-8e1f-2a3b4c5d6e7f"
  ]
}
```

### work.document.assign_topics v1

**Themen zuordnen.** Ordnet einem Dokument der Fraktion Themen der Organisation zu (ersetzt die bisherigen; leer entfernt alle). Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.assign_topics/v1.json`](../mandari/hub/contracts/schemas/work.document.assign_topics/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `topics` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Themen der Organisation. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "topics": [
    "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
  ]
}
```

### work.document.change_due_date v1

**Frist ändern.** Setzt oder entfernt (null) die Frist eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper). Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.change_due_date/v1.json`](../mandari/hub/contracts/schemas/work.document.change_due_date/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `due_date` | ja | Zeichenkette oder null (date) | Tag der Frist. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "due_date": "2026-12-15"
}
```

### work.document.change_status v1

**Status eines Dokuments ändern.** Ändert den Status eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper) nach der Übergangsmatrix (Entwurf, Absprache, Freigabe, Einreichung, Ergebnis). Ein nicht vorgesehener Übergang ergibt 422. Geht der Wechsel über die Grenze, ab der der Text gesperrt ist, laden offene Editoren neu, außer dem auslösenden Fenster. Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.change_status/v1.json`](../mandari/hub/contracts/schemas/work.document.change_status/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `status` | ja | Code: `draft`, `review`, `approved`, `submitted`, `completed`, `rejected`, `archived`, `deleted`, `internal_review`, `external_review`, `at_admin`, `on_agenda`, `adopted`, `withdrawn` | Neuer Status. |
| `window` | nein | Zeichenkette (Muster `^[A-Za-z0-9-]{8,64}$`, höchstens 64 Zeichen) | Kennung des Editorfensters, das den Wechsel auslöst; es lädt selbst neu. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "status": "internal_review"
}
```

Beispiel 2:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "status": "approved",
  "window": "0f8b6c1e-2d3a-4b5c"
}
```

### work.document.create v1

**Dokument anlegen.** Legt ein Dokument der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper) als Entwurf an; die Person wird Autorin und Federführung. Ein Bezugsantrag muss für sie sichtbar sein; die Sichtbarkeit wählt nur, wer Dokumente teilen darf (sonst privat). Dokumenttyp, Vorlage und Briefpapier einer anderen Organisation bleiben unbeachtet; eine Vorlage füllt den Text vor. Die Standard-Checkliste des Dokumenttyps wird angelegt. Recht in der Organisation: Dokumente anlegen. Die Quittung nennt die Kennung des Dokuments. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.create/v1.json`](../mandari/hub/contracts/schemas/work.document.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `title` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Titel des Dokuments. Leer ergibt 422 mit der Meldung „Titel ist erforderlich.“ |
| `summary` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Öffentliche Kurzfassung. |
| `folder` | nein | Zeichenkette (uuid) | Ordner, in dem das Dokument liegt; ohne Angabe die oberste Ebene. |
| `document_type` | nein | Zeichenkette (uuid) | Dokumenttyp der Organisation. |
| `motion_type` | nein | Code: `motion`, `inquiry`, `statement`, `amendment` | Bisherige Art des Dokuments (Antrag, Anfrage, Stellungnahme, Änderungsantrag). |
| `template` | nein | Zeichenkette (uuid) | Vorlage der Organisation; ihr Briefpapier und vorausgefüllter Text gelten. |
| `letterhead` | nein | Zeichenkette (uuid) | Briefpapier der Organisation; geht dem der Vorlage vor. |
| `parent_document` | nein | Zeichenkette (uuid) | Dokument, auf das sich dieses bezieht (Änderungsantrag). |
| `visibility` | nein | Code: `private`, `shared`, `organization` | Privat, geteilt oder für die ganze Organisation. |

Beispiel 1:

```json
{
  "title": "Radweg an der Hauptstraße",
  "summary": "Kurzfassung",
  "document_type": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "folder": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

Beispiel 2:

```json
{
  "title": "Änderungsantrag zum Haushalt",
  "parent_document": "c4d5e6f7-8a9b-4c0d-8e1f-2a3b4c5d6e7f",
  "visibility": "organization",
  "motion_type": "amendment"
}
```

### work.document.create_from_inquiry v1

**Antwortentwurf als Dokument übernehmen.** Legt aus einem Antwortentwurf von „Anfrage beantworten“ ein Dokument der Person an: Brief mit Quellenverzeichnis, die Anfrage im Wortlaut auf eigener Seite und eine Checkliste mit Prüfhinweisen und offenen Punkten. Der Entwurf kommt als signiertes Paket, das „Anfrage beantworten“ für diese Person und Organisation ausstellt; es gilt einen Tag. Dasselbe Paket ein zweites Mal legt kein zweites Dokument an. Recht in der Organisation: RIS-Daten anzeigen, Anträge erstellen und Anträge anzeigen. Die Quittung nennt die Kennung des Dokuments und ob es neu angelegt ist. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.document.create_from_inquiry/v1.json`](../mandari/hub/contracts/schemas/work.document.create_from_inquiry/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `seal` | ja, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Signiertes Paket des Entwurfs, wie es das Formular „Als Dokument übernehmen“ mitschickt. Es enthält die Anfrage im Wortlaut. |

Beispiel 1:

```json
{
  "seal": "eJyrVipLzSlVslIqS8wpTVWqBQAo8wXr:1v8Qx2:Xk3cG9f0V1bLwqzT7d1sR2c4eJ8"
}
```

### work.document.import v1

**Dokumente aus PDF oder DOCX übernehmen.** Legt je Datei (PDF oder DOCX, bis 25 MB) ein neues Dokument der Fraktion an: Text mit Gliederung im Editor, die Datei als Anhang; gescannte PDFs gehen durch die Texterkennung. Die Dateien gehen als Anlagen des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; eine ungeeignete Datei ergibt 422 an ihrer Stelle. Eine Datei, die sich nicht lesen lässt, verhindert die anderen nicht: Die Quittung nennt unter files je Datei (index) das Dokument (document) oder den Fehler als Code (error: unlesbar, docx_nicht_verfuegbar), dazu einen Hinweis als Code mit Seitenzahlen (notice: teiltext, teilerkennung, schriften_ersetzt), unter documents alle neuen Dokumente. Recht in der Organisation: Anträge erstellen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.import/v1.json`](../mandari/hub/contracts/schemas/work.document.import/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `files` | ja, Inhalt | Liste aus Objekt (1 bis 100 Einträge) | Name, Größe und SHA-256 je Datei (Endung .pdf oder .docx). |
| `files[].name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung. |
| `files[].size` | ja | Ganzzahl (0 bis 1073741824) | Größe in Byte; die Grenze für die Datei prüft der Befehl wie die Seite. |
| `files[].sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei, hexadezimal und klein geschrieben. |
| `document_type` | nein | Zeichenkette (uuid) | Kennung eines Dokumenttyps der Organisation; ein fremder bleibt unbeachtet. |
| `visibility` | nein | Code: `private`, `shared`, `organization` | Sichtbarkeit der neuen Dokumente; anders als privat nur mit dem Recht zu teilen. |

Beispiel 1:

```json
{
  "files": [
    {
      "name": "antrag.pdf",
      "size": 48213,
      "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    }
  ],
  "visibility": "organization"
}
```

### work.document.link_meeting v1

**Bezugssitzung setzen.** Setzt die Sitzung im RIS, auf die sich ein Dokument der Fraktion bezieht, oder entfernt sie (null). Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.link_meeting/v1.json`](../mandari/hub/contracts/schemas/work.document.link_meeting/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `meeting` | ja | Zeichenkette oder null (uuid) | Sitzung im RIS (OParl-Meeting). |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "meeting": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

### work.document.link_parent v1

**Bezugsantrag setzen.** Setzt den Bezug eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper): ein Dokument der Organisation, das die Person sehen darf, oder eine Vorlage aus dem RIS der Kommunen der Organisation (nicht beides). Ohne Angabe entfällt der Bezug. Ein Bezug auf sich selbst oder einen eigenen Änderungsantrag ergibt 422. Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.link_parent/v1.json`](../mandari/hub/contracts/schemas/work.document.link_parent/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `parent_document` | nein | Zeichenkette oder null (uuid) | Dokument der Organisation. |
| `parent_paper` | nein | Zeichenkette oder null (uuid) | Vorlage im RIS (OParl-Paper). |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "parent_document": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

Beispiel 2:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "parent_paper": "c4d5e6f7-8a9b-4c0d-8e1f-2a3b4c5d6e7f"
}
```

Beispiel 3:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.document.move v1

**Dokument verschieben.** Verschiebt ein Dokument der Fraktion in einen Ordner (null: oberste Ebene). Aus „Nichtöffentliche Vorgänge“ heraus und hinein geht nichts; in einen für Gäste freigegebenen Ordner nur mit dem Recht zum Teilen. Abgelehnt wird mit 403 und dem Grund. Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.move/v1.json`](../mandari/hub/contracts/schemas/work.document.move/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `folder` | ja | Zeichenkette oder null (uuid) | Zielordner; null ist die oberste Ebene. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "folder": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

### work.document.move_selection v1

**Dokumente verschieben.** Verschiebt mehrere Dokumente in einen Ordner (null: oberste Ebene). Verschoben wird nur, was die Person bearbeiten darf und den Bereich „Nichtöffentliche Vorgänge“ nicht berührt, in einen für Gäste freigegebenen Ordner nur mit dem Recht zum Teilen; die Sichtbarkeit ändert sich nicht. Recht in der Organisation: Dokumente bearbeiten. Die Quittung nennt die Zahl (moved). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.move_selection/v1.json`](../mandari/hub/contracts/schemas/work.document.move_selection/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `documents` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der Dokumente. |
| `folder` | ja | Zeichenkette oder null (uuid) | Zielordner; null ist die oberste Ebene. |

Beispiel 1:

```json
{
  "documents": [
    "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
    "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
  ],
  "folder": "c4d5e6f7-8a9b-4c0d-8e1f-2a3b4c5d6e7f"
}
```

### work.document.purge v1

**Dokument endgültig löschen.** Löscht ein Dokument der Fraktion aus dem Papierkorb endgültig. Nötig sind die Stufe Bearbeiten und das Recht zum Löschen: eigene Dokumente als Autorin, andere nur mit dem Recht Anträge löschen. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.purge/v1.json`](../mandari/hub/contracts/schemas/work.document.purge/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.document.record_submission v1

**Einreichung am Dokument festhalten.** Hält eine Einreichung bei der Verwaltung am Dokument fest: Status über die definierten Übergänge auf Eingereicht, erstes Rückmeldeereignis, Eingangsbestätigung bzw. Kopie an die Person. Eingereicht wird vorher außerhalb von Work: mit dem Befehl submission.submit bei mandari Session (via session, submission ist die Kennung aus dessen Quittung; nur ein Antrag, den dieselbe Person für die Organisation über deren Verbindung eingereicht hat) oder per E-Mail aus der Seite (via email); bei einer Verwaltung in einer anderen mandari-Installation mit via entfernt, festgehalten nur durch die Person, die eben eingereicht hat, und nur, wenn die Verbindung der Organisation den Rückmeldestand des Antrags abrufen kann (sonst 404; lehnt die andere Installation den Token ab, 409; nicht erreichbar 503). Ein zweiter Aufruf zur selben Einreichung ändert nichts (recorded: false); ein anderes Dokument oder ein Status ohne Übergang ergibt 409. Recht in der Organisation: Anträge ans RIS übermitteln, dazu das Bearbeitungsrecht am Dokument. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.record_submission/v1.json`](../mandari/hub/contracts/schemas/work.document.record_submission/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `submission` | ja | Zeichenkette (uuid) | Kennung des Antrags in Session (auch in einer anderen Installation) bzw. der Einreichung per E-Mail. |
| `via` | nein | Code: `session`, `email`, `entfernt` | Weg der Einreichung; ohne Angabe session. entfernt: bei einer Verwaltung in einer anderen mandari-Installation (Issue #542). |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "submission": "8a7b6c5d-4e3f-4a1b-9c8d-7e6f5a4b3c2d",
  "via": "session"
}
```

### work.document.restore v1

**Dokument aus dem Papierkorb wiederherstellen.** Stellt ein Dokument der Fraktion aus dem Papierkorb als Entwurf wieder her. Nötig ist die Stufe Bearbeiten am Dokument. Recht in der Organisation: Dokumente bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.restore/v1.json`](../mandari/hub/contracts/schemas/work.document.restore/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.document.save v1

**Dokument speichern.** Speichert Titel, Zusammenfassung, Dokumenttyp, Briefpapier und Text eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper); geschrieben werden nur die genannten Felder. Der Text wird auf die Positivliste des Editors bereinigt; ändert er sich, entsteht eine Fassung des bisherigen Textes und offene Editoren laden neu. Mit base_content_hash lehnt der Befehl mit 409 ab, wenn inzwischen ein anderer Text gespeichert wurde (außer mit force). Mit meta_version lehnt er Titel, Dokumenttyp und Briefpapier mit 409 ab, wenn sie inzwischen an anderer Stelle gespeichert wurden; das Problem nennt den Stand des Servers. Nötig ist die Stufe Bearbeiten im Editor (mit Status-Sperre); Gäste mit Freigabe zum Bearbeiten ändern nur Titel und Text. Recht in der Organisation: Dokumente ansehen. Die Quittung nennt Fingerabdruck des Textes und Stand der Angaben. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.save/v1.json`](../mandari/hub/contracts/schemas/work.document.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `title` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Neuer Titel; leer lässt ihn, wie er ist. |
| `summary` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Öffentliche Kurzfassung. |
| `document_type` | nein | Zeichenkette oder null (uuid) | Dokumenttyp der Organisation; null entfernt ihn. |
| `letterhead` | nein | Zeichenkette oder null (uuid) | Briefpapier der Organisation oder des Dokuments; null entfernt es. |
| `content` | nein, Inhalt | Zeichenkette (höchstens 5000000 Zeichen) | Text des Dokuments als HTML des Editors. |
| `base_content_hash` | nein | Zeichenkette (höchstens 64 Zeichen) | Fingerabdruck des Textes, von dem der Editor ausgeht (aus der letzten Quittung); ein anderer Wert gilt als überholter Stand. |
| `force` | nein | Wahrheitswert | Einen inzwischen anders gespeicherten Text bewusst überschreiben. |
| `meta_version` | nein | Ganzzahl oder Zeichenkette (höchstens 32 Zeichen, 0 bis 999999999) | Stand von Titel, Dokumenttyp und Briefpapier, von dem der Editor ausgeht; eine unlesbare Angabe passt zu keinem Stand. |
| `change_summary` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Beschreibung der Fassung des bisherigen Textes; ohne Angabe „Automatische Speicherung“. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "content": "<p>Der Rat möge beschließen …</p>",
  "base_content_hash": "0123456789abcdef"
}
```

Beispiel 2:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Radweg an der Hauptstraße",
  "document_type": null,
  "meta_version": 3
}
```

### work.document.save_live v1

**Stand der Live-Bearbeitung sichern.** Sichert aus der Live-Bearbeitung im Editor (WebSocket, Issue #1590) den Zustand des gemeinsamen Editors und den Text eines Dokuments der Fraktion in Work. Anders als work.document.save ohne Konfliktprüfung (der gemeinsame Editor führt die Änderungen zusammen) und ohne Aufforderung zum Neuladen; eine Fassung des Textes entsteht höchstens alle zehn Minuten und mit final, wenn die letzte Verbindung zum Dokument schließt. Der Text wird auf die Positivliste des Editors bereinigt; ein leerer Text ändert ihn nicht. Zustand und Text sichert nur, wer in der Live-Bearbeitung die Stufe Bearbeiten hat (mit Status-Sperre), geprüft auch unter der Zeilensperre des Dokuments; für final allein genügt Zugriff auf das Dokument. Recht in der Organisation: Dokumente ansehen; Gäste mit Freigabe zum Bearbeiten. Nur von der Person selbst aus der eigenen Oberfläche, nie über das Access-Token einer Anwendung (403); Anwendungen speichern mit work.document.save. Die Quittung nennt den Fingerabdruck des gespeicherten Textes. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.save_live/v1.json`](../mandari/hub/contracts/schemas/work.document.save_live/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `state` | nein, Inhalt | Zeichenkette (höchstens 16777216 Zeichen) | Zustand des gemeinsamen Editors (Yjs, base64); wird verschlüsselt gespeichert. Optional. Höchstens so groß wie eine Nachricht der Live-Bearbeitung (16 MiB). |
| `content` | nein, Inhalt | Zeichenkette (höchstens 16777216 Zeichen) | Text des Dokuments als HTML des Editors, wie ihn der gemeinsame Editor gerade zeigt, mit eingebetteten Bildern. Optional. Höchstens so groß wie eine Nachricht der Live-Bearbeitung (16 MiB). |
| `final` | nein | Wahrheitswert | Die letzte Verbindung zum Dokument schließt: Fassung des gespeicherten Textes ohne die Wartezeit von zehn Minuten, wenn er sich seit der letzten Fassung geändert hat. Dafür genügt Zugriff auf das Dokument, auch wenn es inzwischen gesperrt ist. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "state": "AQID",
  "content": "<p>Der Rat möge beschließen …</p>"
}
```

Beispiel 2:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "final": true
}
```

### work.document.set_draft_mark v1

**Dokument als Entwurf kennzeichnen.** Kennzeichnet ein Dokument als Entwurf oder hebt die Kennzeichnung auf. Als Entwurf gekennzeichnet trägt jede Seite quer das Wasserzeichen „Entwurf“, im Editor und im PDF; der Text bleibt lesbar. Unabhängig vom Arbeitsstand des Dokuments. Recht in der Organisation: Eigene Anträge bearbeiten, dazu Bearbeitungszugriff auf das Dokument. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.set_draft_mark/v1.json`](../mandari/hub/contracts/schemas/work.document.set_draft_mark/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |
| `draft_mark` | ja | Wahrheitswert | Wasserzeichen „Entwurf“ zeigen (true) oder nicht (false). |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "draft_mark": true
}
```

### work.document.share v1

**Dokument teilen.** Ändert die Sichtbarkeit eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper) und gibt es bei „Geteilt“ oder „Organisation“ einer Person (Mitglied oder Gast der Organisation, über die Adresse) mit einer Stufe frei; ohne visibility zählt die gespeicherte Sichtbarkeit, an einem privaten Dokument bleibt die Adresse ohne Wirkung. Der Wechsel auf „Privat“ an einem Dokument mit persönlichen Gast-Freigaben braucht guest_shares (beenden oder behalten), sonst 409 mit den Namen (guests) und ohne Änderung. Nötig ist das Recht zum Teilen am Dokument (Verwaltungsrecht); Dokumente in „Nichtöffentliche Vorgänge“ lassen sich nie teilen. Recht in der Organisation: Dokumente teilen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.share/v1.json`](../mandari/hub/contracts/schemas/work.document.share/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `visibility` | nein | Code: `private`, `shared`, `organization` | Privat, geteilt oder für die ganze Organisation. |
| `guest_shares` | nein | Code: `revoke`, `keep` | Beim Wechsel auf „Privat“: persönliche Gast-Freigaben beenden oder behalten. |
| `email` | nein | Zeichenkette (höchstens 254 Zeichen) | Adresse der Person, die das Dokument erhält. Jede Schreibweise zählt; gehört sie zu keinem Mitglied und keinem Gast der Organisation, ergibt das 422 (kein-mitglied). |
| `level` | nein | Code: `view`, `comment`, `edit` | Lesen, Kommentieren oder Bearbeiten; ohne Angabe Lesen. |
| `allow_download` | nein | Wahrheitswert | Gäste dürfen exportieren und Anhänge laden; ohne Angabe bleibt der bisherige Wert (neu: erlaubt). |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "visibility": "shared",
  "email": "person@example.org",
  "level": "comment"
}
```

Beispiel 2:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "visibility": "private",
  "guest_shares": "revoke"
}
```

### work.document.trash v1

**Dokument in den Papierkorb legen.** Legt ein Dokument der Fraktion in den Papierkorb. Nötig sind die Stufe Bearbeiten im Editor und das Recht zum Löschen: eigene Dokumente als Autorin, andere nur mit dem Recht Anträge löschen; nie Gäste. Recht in der Organisation: Dokumente ansehen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document.trash/v1.json`](../mandari/hub/contracts/schemas/work.document.trash/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.document_attachment.create v1

**Anhänge an ein Dokument hängen.** Hängt Dateien an ein Dokument der Fraktion (Dokumente, Bilder und Tabellen bis 50 MB je Datei, höchstens 30 Anhänge je Dokument). Die Dateien gehen als Anlagen des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; eine ungeeignete Datei ergibt 422 an ihrer Stelle. Recht in der Organisation: Anträge bearbeiten, dazu das Bearbeitungsrecht am Dokument (auch in gesperrtem Status). Die Quittung nennt die neuen Anhänge (attachments) und die Stellen der Dateien, die über die Höchstzahl hinausgingen (over_limit). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document_attachment.create/v1.json`](../mandari/hub/contracts/schemas/work.document_attachment.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `files` | ja, Inhalt | Liste aus Objekt (1 bis 100 Einträge) | Name, Größe und SHA-256 je Datei. |
| `files[].name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung. |
| `files[].size` | ja | Ganzzahl (0 bis 1073741824) | Größe in Byte; die Grenze für die Datei prüft der Befehl wie die Seite. |
| `files[].sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei, hexadezimal und klein geschrieben. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "files": [
    {
      "name": "antrag.pdf",
      "size": 48213,
      "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    }
  ]
}
```

### work.document_attachment.delete v1

**Anhang entfernen.** Entfernt einen Anhang samt Datei. Recht in der Organisation: Anträge bearbeiten, dazu das Bearbeitungsrecht am Dokument. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document_attachment.delete/v1.json`](../mandari/hub/contracts/schemas/work.document_attachment.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document_attachment` | ja | Zeichenkette (uuid) | Kennung des Anhangs. |

Beispiel 1:

```json
{
  "document_attachment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.document_attachment.rename v1

**Anhang umbenennen.** Ändert den Anzeigenamen eines Anhangs; die Endung bleibt, sie bestimmt Typ und Auslieferung. Ein leerer Name ergibt 422. Recht in der Organisation: Anträge bearbeiten, dazu das Bearbeitungsrecht am Dokument. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.document_attachment.rename/v1.json`](../mandari/hub/contracts/schemas/work.document_attachment.rename/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document_attachment` | ja | Zeichenkette (uuid) | Kennung des Anhangs. |
| `filename` | ja, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Neuer Anzeigename; ohne Endung ergänzt der Befehl die bisherige. |

Beispiel 1:

```json
{
  "document_attachment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "filename": "Lageplan Nord"
}
```

### work.documenttype.create v1

**Dokumenttyp anlegen.** Legt einen Dokumenttyp der Organisation an (Name, Kurzname, Symbol, Farbe, Freigabe, Einreichung, Standard, Standard-Checkliste). Recht in der Organisation: Organisation bearbeiten. Die Quittung nennt den Typ. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.documenttype.create/v1.json`](../mandari/hub/contracts/schemas/work.documenttype.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 100 Zeichen) | Name des Dokumenttyps. |
| `slug` | ja | Zeichenkette (höchstens 100 Zeichen) | Kurzname, je Organisation eindeutig. |
| `description` | nein | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung des Typs. |
| `icon` | nein | Zeichenkette (höchstens 50 Zeichen) | Name des Symbols (Lucide); ohne Angabe file-text. |
| `color` | nein | Zeichenkette (höchstens 20 Zeichen) | Farbe des Typs; ohne Angabe blue. |
| `requires_approval` | nein | Wahrheitswert | Dokumente dieses Typs brauchen eine Freigabe. |
| `is_submittable` | nein | Wahrheitswert | Dokumente dieses Typs lassen sich bei der Verwaltung einreichen. |
| `is_default` | nein | Wahrheitswert | Standard-Typ der Organisation; nimmt ihn dem bisherigen. |
| `default_checklist` | nein | Liste aus Zeichenkette (höchstens 300 Zeichen) (0 bis 100 Einträge) | Punkte, die neue Dokumente dieses Typs erhalten. |

Beispiel 1:

```json
{
  "name": "Haushaltsantrag",
  "slug": "haushaltsantrag",
  "is_submittable": true,
  "default_checklist": [
    "Deckung prüfen"
  ]
}
```

### work.documenttype.delete v1

**Dokumenttyp löschen.** Löscht einen Dokumenttyp der Organisation; ein Typ, den Dokumente nutzen, bleibt (409). Recht in der Organisation: Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.documenttype.delete/v1.json`](../mandari/hub/contracts/schemas/work.documenttype.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document_type` | ja | Zeichenkette (uuid) | Kennung des Dokumenttyps. |

Beispiel 1:

```json
{
  "document_type": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.documenttype.update v1

**Dokumenttyp ändern.** Ändert einen Dokumenttyp der Organisation; nur die genannten Felder ändern sich. Recht in der Organisation: Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.documenttype.update/v1.json`](../mandari/hub/contracts/schemas/work.documenttype.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document_type` | ja | Zeichenkette (uuid) | Kennung des Dokumenttyps. |
| `name` | nein | Zeichenkette (höchstens 100 Zeichen) | Name des Dokumenttyps. |
| `slug` | nein | Zeichenkette (höchstens 100 Zeichen) | Kurzname, je Organisation eindeutig. |
| `description` | nein | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung des Typs. |
| `icon` | nein | Zeichenkette (höchstens 50 Zeichen) | Name des Symbols (Lucide); ohne Angabe file-text. |
| `color` | nein | Zeichenkette (höchstens 20 Zeichen) | Farbe des Typs; ohne Angabe blue. |
| `requires_approval` | nein | Wahrheitswert | Dokumente dieses Typs brauchen eine Freigabe. |
| `is_submittable` | nein | Wahrheitswert | Dokumente dieses Typs lassen sich bei der Verwaltung einreichen. |
| `is_default` | nein | Wahrheitswert | Standard-Typ der Organisation; nimmt ihn dem bisherigen. |
| `default_checklist` | nein | Liste aus Zeichenkette (höchstens 300 Zeichen) (0 bis 100 Einträge) | Punkte, die neue Dokumente dieses Typs erhalten. |

Beispiel 1:

```json
{
  "document_type": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "name": "Haushaltsantrag",
  "is_default": true
}
```

### work.e2e_backup.create v1

**Schlüsselsicherung anlegen (Ende-zu-Ende).** Legt eine neue Version der Schlüsselsicherung der eigenen Identität an (room_keys/version) und entfernt frühere Versionen. Die Quittung nennt unter version die neue Version. Der Browser legt Sicherungen mit der zusätzlichen Hülle an (de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2); das Verfahren ohne Hülle bleibt für Seiten mit älterem Stand erlaubt, der Browser stellt eine solche Sicherung später um. Bestehende Schlüssel ersetzt nur, wer sein Passwort mitschickt (sonst 403). Recht in der Organisation: Aufgaben anzeigen (die Gruppe der Kommentare an Aufgaben); die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben, sonst 409. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_backup.create/v1.json`](../mandari/hub/contracts/schemas/work.e2e_backup.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `algorithm` | ja | Code: `m.megolm_backup.v1.curve25519-aes-sha2`, `de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2` | Verfahren der Sicherung. Mit de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2 liegt um jede gesicherte Sitzung zusätzlich eine Hülle aus AES-256-GCM, deren Schlüssel der Browser aus der Wiederherstellungs-Passphrase ableitet. |
| `auth_data` | ja, Inhalt | Zeichenkette (höchstens 4000 Zeichen) | JSON-Text mit public_key und signatures des öffentlichen Sicherungsschlüssels. |
| `password` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Passwort des eigenen Kontos; nur nötig, wenn bestehende Schlüssel ersetzt werden. |

Beispiel 1:

```json
{
  "algorithm": "de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2",
  "auth_data": "{\"public_key\":\"hSDwCYkwp1R0i33ctD73Wg2/Og0mOBr066SpjqqbTmo\",\"signatures\":{}}"
}
```

### work.e2e_backup.discard_previous v1

**Frühere Schlüsselsicherung verwerfen (Ende-zu-Ende).** Löscht die frühere Schlüsselsicherung und den früheren Tresor, die nach einem Neueinrichten 30 Tage bleiben. Nur Eigenes der Person (aktive Mitgliedschaft genügt). Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_backup.discard_previous/v1.json`](../mandari/hub/contracts/schemas/work.e2e_backup.discard_previous/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### work.e2e_backup.store_keys v1

**Sitzungen sichern (Ende-zu-Ende).** Speichert Megolm-Sitzungen, im Browser mit dem öffentlichen Sicherungsschlüssel eingepackt, in der aktuellen Sicherung (room_keys/keys). Eine veraltete Version ergibt 409. Eine Sicherung mit zusätzlicher Hülle nimmt nur eingehüllte Sitzungen an (sonst 409). Die Quittung nennt etag, count und algorithm. Recht in der Organisation: Aufgaben anzeigen (die Gruppe der Kommentare an Aufgaben); die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben, sonst 409. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_backup.store_keys/v1.json`](../mandari/hub/contracts/schemas/work.e2e_backup.store_keys/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `version` | ja | Ganzzahl (1 bis 2147483647) | Version der Sicherung. |
| `rooms` | ja, Inhalt | Zeichenkette (höchstens 2000000 Zeichen) | JSON-Text {Raum: {"sessions": {Sitzung: eingepackte Sitzung}}}. |
| `require_envelope` | nein | Wahrheitswert | Stellt die Sicherung auf die zusätzliche Hülle um: Ab dann nimmt sie nur noch eingehüllte Sitzungen an. Liegt nach dem Aufruf noch eine Sitzung ohne Hülle vor, ergibt das 409 und nichts wird gespeichert. |

Beispiel 1:

```json
{
  "version": 1,
  "rooms": "{\"!kommentare-3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c:e2e.mandari\":{\"sessions\":{}}}"
}
```

### work.e2e_device.delete v1

**Gerät entfernen (Ende-zu-Ende).** Entfernt ein eigenes Gerät samt seinen Schlüsseln und wartenden Nachrichten; die übrigen Geräte der Gruppe wechseln danach den Gruppenschlüssel. Nur Eigenes der Person (aktive Mitgliedschaft genügt), auch bei ausgeschalteter Verschlüsselung. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_device.delete/v1.json`](../mandari/hub/contracts/schemas/work.e2e_device.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device_id` | ja | Zeichenkette (höchstens 64 Zeichen) | Kennung des Geräts (Browser-Profil), vom Gerät selbst erzeugt, etwa ABCDEFGHIJ. |

Beispiel 1:

```json
{
  "device_id": "ABCDEFGHIJ"
}
```

### work.e2e_device.upload_keys v1

**Geräteschlüssel hochladen (Ende-zu-Ende).** Lädt öffentliche Geräteschlüssel, Einmal- und Ersatzschlüssel eines Geräts der eigenen Identität hoch (Format der Matrix-Schnittstelle, keys/upload). Ein neues Gerät entsteht mit seinen Geräteschlüsseln. Die Quittung nennt unter one_time_key_counts die Zahl freier Einmalschlüssel je Algorithmus. Recht in der Organisation: Aufgaben anzeigen (die Gruppe der Kommentare an Aufgaben); die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben, sonst 409. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_device.upload_keys/v1.json`](../mandari/hub/contracts/schemas/work.e2e_device.upload_keys/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device_id` | ja | Zeichenkette (höchstens 64 Zeichen) | Kennung des Geräts (Browser-Profil), vom Gerät selbst erzeugt, etwa ABCDEFGHIJ. |
| `display_name` | nein | Zeichenkette (höchstens 100 Zeichen) | Name des Geräts für die eigene Geräteliste, etwa Firefox unter Windows. |
| `keys` | ja, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | JSON-Text mit device_keys, one_time_keys und fallback_keys (nur öffentliche Schlüssel). |

Beispiel 1:

```json
{
  "device_id": "ABCDEFGHIJ",
  "display_name": "Firefox unter Windows",
  "keys": "{\"one_time_keys\":{\"signed_curve25519:AAAAAQ\":{\"key\":\"zKbLg+NrIjpnagy+pIY6uPL4ZwEG2v+8F9lmgsnlZzs\",\"signatures\":{}}}}"
}
```

### work.e2e_identity.upload v1

**Identität hochladen (Ende-zu-Ende).** Lädt die öffentlichen Cross-Signing-Schlüssel der eigenen Identität (keys/device_signing/upload) und Signaturen der eigenen Identität an eigenen Geräten oder am Hauptschlüssel eines anderen Mitglieds der Gruppe (keys/signatures/upload) hoch. Mindestens eines der beiden Felder. Bestehende Schlüssel ersetzt nur, wer sein Passwort mitschickt (sonst 403). Recht in der Organisation: Aufgaben anzeigen (die Gruppe der Kommentare an Aufgaben); die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben, sonst 409. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_identity.upload/v1.json`](../mandari/hub/contracts/schemas/work.e2e_identity.upload/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `signing_keys` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | JSON-Text mit master_key, self_signing_key und user_signing_key. |
| `signatures` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | JSON-Text {Identität: {Gerät oder Schlüssel: signiertes Objekt}}. |
| `password` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Passwort des eigenen Kontos; nur nötig, wenn bestehende Schlüssel ersetzt werden. |

Beispiel 1:

```json
{
  "signatures": "{\"@3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c:e2e.mandari\":{\"ABCDEFGHIJ\":{\"signatures\":{}}}}"
}
```

### work.e2e_key.claim v1

**Einmalschlüssel abholen (Ende-zu-Ende).** Holt je angefragtem Gerät der Gruppe einen Einmalschlüssel (sonst den Ersatzschlüssel), um eine Olm-Sitzung zu beginnen (keys/claim). Die Quittung nennt unter one_time_keys die öffentlichen Schlüssel; eine Wiederholung mit demselben Idempotenzschlüssel erhält dieselben. Recht in der Organisation: Aufgaben anzeigen (die Gruppe der Kommentare an Aufgaben); die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben, sonst 409. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_key.claim/v1.json`](../mandari/hub/contracts/schemas/work.e2e_key.claim/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `request` | ja, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | JSON-Text {"one_time_keys": {Identität: {Gerät: "signed_curve25519"}}}. |

Beispiel 1:

```json
{
  "request": "{\"one_time_keys\":{\"@3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c:e2e.mandari\":{\"ABCDEFGHIJ\":\"signed_curve25519\"}}}"
}
```

### work.e2e_to_device.acknowledge v1

**Empfang bestätigen (Ende-zu-Ende).** Bestätigt den Empfang der Nachrichten eines eigenen Geräts bis einschließlich einer Nummer; sie entfallen auf dem Server. Die Quittung nennt unter count die Zahl entfernter Nachrichten. Nur Eigenes der Person (aktive Mitgliedschaft genügt), auch bei ausgeschalteter Verschlüsselung. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_to_device.acknowledge/v1.json`](../mandari/hub/contracts/schemas/work.e2e_to_device.acknowledge/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device_id` | ja | Zeichenkette (höchstens 64 Zeichen) | Kennung des Geräts (Browser-Profil), vom Gerät selbst erzeugt, etwa ABCDEFGHIJ. |
| `up_to` | ja | Ganzzahl (0 bis 9223372036854775807) | Höchste Nummer der verarbeiteten Nachrichten (aus der Abfrage). |

Beispiel 1:

```json
{
  "device_id": "ABCDEFGHIJ",
  "up_to": 42
}
```

### work.e2e_to_device.send v1

**Nachricht an Geräte senden (Ende-zu-Ende).** Stellt Nachrichten an Geräte der Gruppe zu (sendToDevice): Olm-Chiffrat mit Gruppenschlüsseln oder Schritte einer Verifizierung, die kein Geheimnis enthalten. Die Quittung nennt unter count die Zahl zugestellter Nachrichten. Recht in der Organisation: Aufgaben anzeigen (die Gruppe der Kommentare an Aufgaben); die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben, sonst 409. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_to_device.send/v1.json`](../mandari/hub/contracts/schemas/work.e2e_to_device.send/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `event_type` | ja | Code: `m.room.encrypted`, `m.room_key.withheld`, `m.room_key_request`, `m.secret.request`, `m.key.verification.request`, `m.key.verification.ready`, `m.key.verification.start`, `m.key.verification.accept`, `m.key.verification.key`, `m.key.verification.mac`, `m.key.verification.cancel`, `m.key.verification.done` | Art der Nachricht im Matrix-Format. |
| `messages` | ja, Inhalt | Zeichenkette (höchstens 1000000 Zeichen) | JSON-Text {Identität: {Gerät oder *: Inhalt}}. |

Beispiel 1:

```json
{
  "event_type": "m.room.encrypted",
  "messages": "{\"@3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c:e2e.mandari\":{\"ABCDEFGHIJ\":{\"algorithm\":\"m.olm.v1.curve25519-aes-sha2\",\"ciphertext\":{}}}}"
}
```

### work.e2e_vault.store v1

**Tresor speichern (Ende-zu-Ende).** Legt den im Browser verschlüsselten Tresor der eigenen Identität ab (private Cross-Signing-Schlüssel und Sicherungsschlüssel, AES-256-GCM mit einem Schlüssel aus der Wiederherstellungs-Passphrase). Der Server kennt die Passphrase nie. Bestehende Schlüssel ersetzt nur, wer sein Passwort mitschickt (sonst 403). Recht in der Organisation: Aufgaben anzeigen (die Gruppe der Kommentare an Aufgaben); die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben, sonst 409. Nur von der Person selbst, nie über das Access-Token einer Anwendung (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.e2e_vault.store/v1.json`](../mandari/hub/contracts/schemas/work.e2e_vault.store/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `vault` | ja, Inhalt | Zeichenkette (höchstens 16384 Zeichen) | JSON-Text mit v, kdf, salt, iv und ciphertext. |
| `password` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Passwort des eigenen Kontos; nur nötig, wenn bestehende Schlüssel ersetzt werden. |

Beispiel 1:

```json
{
  "vault": "{\"v\":1,\"kdf\":\"HKDF-SHA-256\",\"salt\":\"AAAAAAAAAAAAAAAAAAAAAA\",\"iv\":\"AAAAAAAAAAAAAAAA\",\"ciphertext\":\"AAAA\"}"
}
```

### work.encrypted_agenda_item_note.create v1

**Verschlüsselt zur Diskussion eines TOPs beitragen.** Beitrag zur Diskussion eines Tagesordnungspunkts, Ende-zu-Ende verschlüsselt (Megolm-Chiffrat und Kennung aus dem Browser); bei einem TOP mit Vorlage ein Kommentar zur Vorlage. Sichtbar für die Organisation. Recht in der Organisation: Sitzungen vorbereiten; die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben und die Person zur Gruppe gehören, sonst 409. Nur von der Person selbst (403 für Anwendungen). Die Quittung nennt unter source, ob der Beitrag am TOP oder an der Vorlage hängt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.encrypted_agenda_item_note.create/v1.json`](../mandari/hub/contracts/schemas/work.encrypted_agenda_item_note.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `comment` | ja | Zeichenkette (uuid) | Kennung des neuen Beitrags, im Browser erzeugt und mitverschlüsselt. |
| `ciphertext` | ja, Inhalt | Zeichenkette (höchstens 65536 Zeichen) | JSON-Text mit algorithm (m.megolm.v1.aes-sha2), ciphertext, session_id, sender_key und device_id. |
| `is_decision` | nein | Wahrheitswert | Als Position der Fraktion markieren. |
| `paper` | nein | Zeichenkette (Muster `^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})?$`, höchstens 36 Zeichen) | Kennung der Vorlage, an die der Browser den Beitrag gebunden hat (UUID; leer: Beitrag am TOP ohne Vorlage). Weicht sie von der Vorlage des TOPs ab, kommt 409, statt den Beitrag an einer Stelle zu speichern, an der ihn niemand lesen kann. |

Beispiel 1:

```json
{
  "agenda_item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "comment": "6d1e2f3a-4b5c-4d6e-8f70-81a2b3c4d5e6",
  "ciphertext": "{\"algorithm\":\"m.megolm.v1.aes-sha2\",\"ciphertext\":\"AwgAEnA\",\"session_id\":\"hOUL2nDj\"}"
}
```

### work.encrypted_comment.create v1

**Dokument verschlüsselt kommentieren.** Kommentar, Antwort oder Änderungsvorschlag an einem Dokument, Ende-zu-Ende verschlüsselt (Megolm-Chiffrat aus dem Browser, Kennung vom Browser). Ein Vorschlag bleibt lesbar, verschlüsselt ist die Notiz dazu. Recht in der Organisation: Anträge kommentieren und Zugriff mindestens zum Kommentieren; die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben und die Person zur Gruppe gehören, sonst 409. Nur von der Person selbst (403 für Anwendungen). Die Quittung nennt unter mark die Marke. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.encrypted_comment.create/v1.json`](../mandari/hub/contracts/schemas/work.encrypted_comment.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `parent` | nein | Zeichenkette (uuid) | Kommentar desselben Dokuments, auf den geantwortet wird. |
| `selected_text` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text der markierten Stelle (Inline-Kommentar). |
| `selection_start` | nein | Ganzzahl (0 bis 2147483647) | Position im Text. |
| `selection_end` | nein | Ganzzahl (0 bis 2147483647) | Position im Text. |
| `mark` | nein | Zeichenkette (uuid) | Kennung der Marke im Editor; ohne Angabe eine neue. |
| `suggestion` | nein, Inhalt | Zeichenkette (höchstens 10000 Zeichen) | Vorgeschlagener Ersatz für die markierte Stelle; leer streicht sie. |
| `ai_generated` | nein | Wahrheitswert | Der Vorschlag stammt vom KI-Assistenten und wird so gekennzeichnet. |
| `comment` | ja | Zeichenkette (uuid) | Kennung des neuen Kommentars, im Browser erzeugt und mitverschlüsselt. |
| `ciphertext` | nein, Inhalt | Zeichenkette (höchstens 65536 Zeichen) | JSON-Text mit algorithm (m.megolm.v1.aes-sha2), ciphertext, session_id, sender_key und device_id; fehlt nur bei einem Vorschlag ohne Notiz. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "comment": "6d1e2f3a-4b5c-4d6e-8f70-81a2b3c4d5e6",
  "ciphertext": "{\"algorithm\":\"m.megolm.v1.aes-sha2\",\"ciphertext\":\"AwgAEnA\",\"session_id\":\"hOUL2nDj\"}"
}
```

### work.factionagendaitem.accept v1

**Vorschlag aufnehmen.** Nimmt einen vorgeschlagenen TOP in die Tagesordnung auf, optional mit Nummer und Teil. Recht in der Organisation: Tagesordnungspunkte genehmigen. Nichtöffentliche TOPs nur für Vereidigte (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.accept/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.accept/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `meeting` | nein | Zeichenkette (uuid) | Kennung der Sitzung; mit Angabe gehört der TOP zu genau dieser Sitzung (sonst 404). |
| `number` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) | Gewünschte Nummer des TOPs. |
| `visibility` | nein | Code: `public`, `internal` | public (öffentlich) oder internal (nichtöffentlich). |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "number": "4",
  "visibility": "public"
}
```

### work.factionagendaitem.add_in_session v1

**TOP in der laufenden Sitzung ergänzen.** Trägt in der laufenden Sitzung einen TOP am Ende seines Teils oder als letzten Unterpunkt eines TOPs der obersten Ebene ein (Issue #1166), etwa nach einer geänderten Tagesordnung. Unter einem nichtöffentlichen TOP ist jeder Unterpunkt nichtöffentlich; Nichtöffentliches nur für Vereidigte (403) und nur, wenn die Art der Sitzung einen nichtöffentlichen Teil hat. Gibt es einen TOP mit gleichem Titel, lehnt der Befehl mit 409 (top-doppelt) ab, außer mit allow_duplicate (Issue #1436). Nur solange die Sitzung läuft (sonst 409) und ihr Protokoll nicht genehmigt ist: wer die Sitzung verwaltet, mit „Tagesordnungspunkte direkt erstellen“ oder als Schriftführung der Sitzung. Die Quittung nennt die Nummer. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.add_in_session/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.add_in_session/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `title` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Titel des TOPs. |
| `visibility` | nein | Code: `public`, `internal` | public (öffentlich, ohne Angabe) oder internal (nichtöffentlich). |
| `parent` | nein | Zeichenkette (uuid) | TOP der obersten Ebene, unter den der neue als Unterpunkt kommt. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Beschreibung des TOPs; höchstens 1.000 Zeichen. |
| `allow_duplicate` | nein | Wahrheitswert | Auch anlegen, wenn es einen TOP mit gleichem Titel gibt. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Geänderte Tagesordnung",
  "visibility": "public"
}
```

Beispiel 2:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Nachtrag",
  "parent": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "allow_duplicate": true
}
```

### work.factionagendaitem.add_link v1

**Verweis am TOP ergänzen.** Ergänzt einen Verweis mit Bezeichnung und http(s)-Adresse (sonst 422). Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.add_link/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.add_link/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `label` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Bezeichnung des Verweises. |
| `url` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | http(s)-Adresse des Verweises. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "label": "Stadtrat",
  "url": "https://www.example.org/rat"
}
```

### work.factionagendaitem.assign_tasks v1

**Aufgaben aus dem TOP vergeben.** Legt zum TOP eine Aufgabe je Person an, verknüpft mit Sitzung und TOP. Gruppen (Rolle, Fachgebiet, alle Mitglieder) werden in ihre Mitglieder aufgelöst, doppelt Gewählte bekommen eine Aufgabe; ohne Auswahl übernimmt die anlegende Person die Aufgabe. Bei nichtöffentlichen TOPs nur Vereidigte; enthält die Auswahl niemanden, der die Aufgabe bekommen kann, 422. Wer protokollieren darf (Ersteller:in, „vollständig verwalten“, „Protokolle erstellen“ oder „bearbeiten“ und die Schriftführung der Sitzung), während und nach der Sitzung, solange das Protokoll nicht genehmigt ist. Die Quittung nennt die Kennungen der Aufgaben. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.assign_tasks/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.assign_tasks/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `meeting` | nein | Zeichenkette (uuid) | Kennung der Sitzung; mit Angabe gehört der TOP zu genau dieser Sitzung (sonst 404). |
| `title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Was zu tun ist. |
| `due_date` | nein | Zeichenkette (date) | Fällig bis. |
| `persons` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der Mitgliedschaften, die eine Aufgabe bekommen. |
| `groups` | nein | Liste aus Zeichenkette (Muster `^(?:alle\|(?:rolle\|thema):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$`) (0 bis 200 Einträge) | Gruppen, deren Mitglieder je eine Aufgabe bekommen: alle, rolle:&lt;Kennung&gt; oder thema:&lt;Kennung&gt;. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Pressemitteilung vorbereiten",
  "due_date": "2026-12-08",
  "persons": [
    "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
  ],
  "groups": [
    "alle",
    "rolle:5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b1a"
  ]
}
```

### work.factionagendaitem.clear_decision v1

**Abstimmung entfernen.** Entfernt die erfasste Abstimmung eines TOPs. Wer protokollieren darf (Ersteller:in, „vollständig verwalten“, „Protokolle erstellen“ oder „bearbeiten“, in laufenden und beendeten Sitzungen auch die Schriftführung), solange das Protokoll nicht genehmigt ist. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.clear_decision/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.clear_decision/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionagendaitem.create v1

**TOP eintragen.** Trägt einen TOP am Ende seines Teils oder als letzten Unterpunkt ein. Wer die Tagesordnung verwaltet (Ersteller:in der Sitzung oder „vollständig verwalten“, nie nach genehmigtem Protokoll) oder mit „Tagesordnungspunkte direkt erstellen“, solange die Sitzung offen ist. Nichtöffentliche TOPs nur für Vereidigte (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.create/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `title` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Titel des TOPs. |
| `visibility` | nein | Code: `public`, `internal` | public (öffentlich) oder internal (nichtöffentlich). |
| `parent` | nein | Zeichenkette (uuid) | TOP, unter den der neue als Unterpunkt kommt. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Beschreibung des TOPs; neu höchstens 1.000 Zeichen, eine unverändert gespeicherte längere bleibt erlaubt. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Haushalt 2027",
  "visibility": "public",
  "description": "Beratung"
}
```

### work.factionagendaitem.create_task v1

**Aufgabe zum TOP anlegen.** Legt eine Aufgabe zum TOP an; bei nichtöffentlichen TOPs zuständig nur, wer sie sehen darf (422). Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.create_task/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.create_task/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel der Aufgabe. |
| `assigned_to` | nein | Zeichenkette (uuid) | Kennung der zuständigen Mitgliedschaft. |
| `due_date` | nein | Zeichenkette (date) | Fälligkeitstag. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Stellungnahme vorbereiten",
  "assigned_to": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "due_date": "2026-12-10"
}
```

### work.factionagendaitem.delete v1

**TOP löschen.** Löscht einen TOP samt Unterpunkten; verschwinden Inhalte mit, nur mit Nummer oder Titel als Bestätigung (422). Wer die Tagesordnung verwaltet (Ersteller:in der Sitzung oder „vollständig verwalten“, nie nach genehmigtem Protokoll). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.delete/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `confirmation` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Nummer oder Titel des TOPs, wie im Dialog verlangt. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "confirmation": "3"
}
```

### work.factionagendaitem.link_motion v1

**Dokument am TOP verknüpfen.** Verknüpft ein Dokument (Antrag) der Organisation, das das Mitglied sehen darf (sonst 404). Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen), in der laufenden Sitzung auch die Schriftführung (Tischvorlage). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.link_motion/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.link_motion/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `motion` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "motion": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionagendaitem.link_paper v1

**RIS-Vorlage am TOP verknüpfen.** Verknüpft eine Vorlage aus dem RIS der Kommunen der Organisation; unbekannte Vorlagen ändern nichts, die Quittung nennt dann keine Vorlage (paper). Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen), in der laufenden Sitzung auch die Schriftführung (Tischvorlage). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.link_paper/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.link_paper/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage im RIS. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "paper": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionagendaitem.move v1

**TOP verschieben.** to: an die Stelle position (ab 0), mit parent als Unterpunkt, auch in den anderen Teil (part); up/down unter den Geschwistern; in rückt unter den TOP darüber, out macht einen Unterpunkt zum eigenen TOP. Wer die Tagesordnung verwaltet (Ersteller:in der Sitzung oder „vollständig verwalten“, nie nach genehmigtem Protokoll). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.move/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.move/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `direction` | ja | Code: `to`, `up`, `down`, `in`, `out` | to, up, down, in oder out. |
| `position` | nein | Ganzzahl (0 bis 999) | Neue Stelle (ab 0) für to. |
| `parent` | nein | Zeichenkette (uuid) | Für to: TOP, unter den der TOP rückt. |
| `part` | nein | Code: `public`, `internal` | public (öffentlich) oder internal (nichtöffentlich). |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "direction": "to",
  "position": 0,
  "part": "public"
}
```

Beispiel 2:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "direction": "up"
}
```

### work.factionagendaitem.move_in_session v1

**TOP in der laufenden Sitzung verschieben.** Verschiebt einen TOP in der laufenden Sitzung (Issue #1436): up und down unter seinen Geschwistern, internal ans Ende des nichtöffentlichen Teils (Unterpunkte gehen mit, ein Unterpunkt wird dort ein eigener TOP), public zurück in den öffentlichen Teil. Nummern beider Teile werden neu vergeben; Notizen, Beschluss, Aufgaben und Unterlagen bleiben am TOP, der Genehmigungs-TOP bleibt an seiner Stelle. Nur solange die Sitzung läuft (sonst 409) und ihr Protokoll nicht genehmigt ist: wer die Tagesordnung verwaltet (Ersteller:in oder „vollständig verwalten“) oder als Schriftführung der Sitzung; Nichtöffentliches nur für Vereidigte (403). Die Quittung nennt die neue Nummer. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.move_in_session/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.move_in_session/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `direction` | ja | Code: `up`, `down`, `internal`, `public` | up (nach oben), down (nach unten), internal (in den nichtöffentlichen Teil) oder public (in den öffentlichen Teil). |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "direction": "internal"
}
```

### work.factionagendaitem.propose v1

**TOP vorschlagen.** Schlägt einen TOP zur Genehmigung vor, nur vor Sitzungsbeginn (409). Recht „Tagesordnungspunkte vorschlagen“ oder „direkt erstellen“. Nichtöffentliche TOPs nur für Vereidigte (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.propose/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.propose/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `title` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Titel des Vorschlags. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Begründung des Vorschlags, neu höchstens 1.000 Zeichen. |
| `visibility` | nein | Code: `public`, `internal` | public (öffentlich) oder internal (nichtöffentlich). |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Radverkehr",
  "description": "Antrag der AG Mobilität"
}
```

### work.factionagendaitem.record_decision v1

**Abstimmung erfassen.** Erfasst oder ändert das Abstimmungsergebnis eines TOPs; eine angenommene Abstimmung über den Genehmigungs-TOP genehmigt das Vorprotokoll. Nicht in Arten ohne Abstimmungen (422). Wer protokollieren darf (Ersteller:in, „vollständig verwalten“, „Protokolle erstellen“ oder „bearbeiten“, in laufenden und beendeten Sitzungen auch die Schriftführung), solange das Protokoll nicht genehmigt ist. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.record_decision/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.record_decision/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `meeting` | nein | Zeichenkette (uuid) | Kennung der Sitzung; mit Angabe gehört der TOP zu genau dieser Sitzung (sonst 404). |
| `votes_yes` | nein | Ganzzahl (0 bis 100000) | Ja-Stimmen. |
| `votes_no` | nein | Ganzzahl (0 bis 100000) | Nein-Stimmen. |
| `votes_abstain` | nein | Ganzzahl (0 bis 100000) | Enthaltungen. |
| `result` | nein | Code: `accepted`, `rejected`, `postponed`, `modified` | accepted, rejected, postponed oder modified. |
| `decision_text` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text des Beschlusses. |
| `notes` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Anmerkungen; ohne Angabe bleiben vorhandene. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "votes_yes": 7,
  "votes_no": 1,
  "votes_abstain": 0,
  "result": "accepted",
  "decision_text": "Die Fraktion stimmt zu."
}
```

### work.factionagendaitem.reject v1

**Vorschlag ablehnen.** Lehnt einen vorgeschlagenen TOP ab, optional mit Begründung. Recht in der Organisation: Tagesordnungspunkte genehmigen. Nichtöffentliche TOPs nur für Vereidigte (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.reject/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.reject/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `meeting` | nein | Zeichenkette (uuid) | Kennung der Sitzung; mit Angabe gehört der TOP zu genau dieser Sitzung (sonst 404). |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Begründung der Ablehnung. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "reason": "Passt besser in die nächste Sitzung"
}
```

### work.factionagendaitem.remove_link v1

**Verweis am TOP entfernen.** Entfernt den Verweis an der Stelle index (ab 0); eine Stelle außerhalb der Liste ändert nichts. Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.remove_link/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.remove_link/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `index` | ja | Ganzzahl (0 bis 999) | Stelle des Verweises (ab 0). |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "index": 0
}
```

### work.factionagendaitem.toggle_task v1

**Aufgabe aus dem TOP abhaken oder wieder öffnen.** Hakt eine Aufgabe des TOPs ab oder öffnet sie wieder (Spalte „Offen“), je nach jetzigem Stand, wie auf dem Aufgabenboard und ohne Eintrag im Verlauf. Nur Aufgaben dieses TOPs, die die Person sieht und ändern darf (erstellt, zuständig oder „Aufgaben verwalten“), sonst 403. Recht in der Organisation: Fraktionssitzungen ansehen; nichtöffentliche TOPs nur für Vereidigte. Die Quittung nennt die Erledigung danach. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionagendaitem.toggle_task/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.toggle_task/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `meeting` | nein | Zeichenkette (uuid) | Kennung der Sitzung; mit Angabe gehört der TOP zu genau dieser Sitzung (sonst 404). |
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "task": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionagendaitem.unlink_motion v1

**Verknüpfung mit einem Dokument lösen.** Löst die Verknüpfung des TOPs mit einem Dokument. Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.unlink_motion/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.unlink_motion/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `motion` | ja | Zeichenkette (uuid) | Kennung des Dokuments. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "motion": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionagendaitem.unlink_paper v1

**Verknüpfung mit einer RIS-Vorlage lösen.** Löst die Verknüpfung des TOPs mit einer Vorlage. Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.unlink_paper/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.unlink_paper/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage im RIS. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "paper": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionagendaitem.update v1

**TOP ändern.** Ändert Titel, Beschreibung und Teil der Tagesordnung; nur die genannten Felder ändern sich. Wer die Tagesordnung verwaltet (Ersteller:in der Sitzung oder „vollständig verwalten“, nie nach genehmigtem Protokoll). Nichtöffentliche TOPs nur für Vereidigte (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.update/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `meeting` | nein | Zeichenkette (uuid) | Kennung der Sitzung; mit Angabe gehört der TOP zu genau dieser Sitzung (sonst 404). |
| `title` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Titel des TOPs. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 100000 Zeichen) | Beschreibung des TOPs; neu höchstens 1.000 Zeichen, eine unverändert gespeicherte längere bleibt erlaubt. |
| `visibility` | nein | Code: `public`, `internal` | public (öffentlich) oder internal (nichtöffentlich). |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Haushalt 2027 (Entwurf)"
}
```

Beispiel 2:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "visibility": "internal"
}
```

### work.factionagendaitem.update_notes v1

**Notizen eines TOPs speichern.** Speichert die Notizen eines TOPs aus der Sitzungsansicht (Issue #874), bereinigt auf die Positivliste des Editors. base nennt den Stand beim Laden: Hat inzwischen jemand anders gespeichert, bleibt der gespeicherte Text und der Befehl lehnt mit 409 (konflikt) ab; das Problem nennt den aktuellen Stand (stand). Gleicher Text ist nie ein Konflikt. Neu erwähnte Personen werden benachrichtigt. Wer protokollieren darf (Ersteller:in, „vollständig verwalten“, „Protokolle erstellen“ oder „bearbeiten“ und die Schriftführung der Sitzung), während und nach der Sitzung, solange das Protokoll nicht genehmigt ist. Nichtöffentliche TOPs nur für Vereidigte (403). Das Live-Mitschreiben speichert mit state den Zustand des gemeinsamen Editors; maßgeblich ist dann der Stand, zu dem der gespeicherte Zustand gehört (ohne gespeicherten Zustand base). Die Quittung nennt den neuen Stand. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitem.update_notes/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitem.update_notes/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `meeting` | nein | Zeichenkette (uuid) | Kennung der Sitzung; mit Angabe gehört der TOP zu genau dieser Sitzung (sonst 404). |
| `html` | ja, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Notizen als HTML des Editors; leer löscht sie. |
| `base` | nein | Zeichenkette (Muster `^[0-9a-f]{16}$`) | Fingerabdruck der Notizen, von denen der Editor ausgeht (aus der letzten Quittung); ohne Angabe wird ohne Prüfung gespeichert. |
| `state` | nein, Inhalt | Zeichenkette (höchstens 4000000 Zeichen) | Zustand des gemeinsamen Editors beim Live-Mitschreiben (Yjs, base64), wird verschlüsselt mit den Notizen gespeichert; optional. Nur aus der eigenen Oberfläche: Über das Access-Token einer Anwendung lehnt der Befehl ihn mit 422 ab. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "html": "<p>Rückfrage an die Verwaltung</p>",
  "base": "0123456789abcdef"
}
```

### work.factionagendaitemattachment.create v1

**Anlage an den TOP hängen.** Hängt eine Datei (Dokumente bis 20 MB) an den TOP. Die Datei geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; file nennt Name, Größe und SHA-256; ohne Datei 422. Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen), in der laufenden Sitzung auch die Schriftführung (Tischvorlage). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitemattachment.create/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitemattachment.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `file` | nein | Objekt | Angaben zur Datei der Anlage. |
| `file.name` | ja, Inhalt | Zeichenkette (höchstens 255 Zeichen) |  |
| `file.size` | ja | Ganzzahl (1 bis 20971520) |  |
| `file.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "file": {
    "name": "antrag.pdf",
    "size": 48213,
    "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }
}
```

### work.factionagendaitemattachment.delete v1

**Anlage vom TOP entfernen.** Entfernt eine Anlage samt Datei; eine unbekannte Anlage ändert nichts. Wer Sitzung und Tagesordnung jetzt bearbeiten darf (verwaltet und die Sitzung ist offen). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionagendaitemattachment.delete/v1.json`](../mandari/hub/contracts/schemas/work.factionagendaitemattachment.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts. |
| `attachment` | ja | Zeichenkette (uuid) | Kennung der Anlage. |

Beispiel 1:

```json
{
  "item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "attachment": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionattendance.add v1

**Teilnahme hinzufügen.** Nimmt einen Gast oder ein Mitglied in die Teilnehmerliste auf; vor der Sitzung eingeladen, sonst anwesend. Recht in der Organisation: Fraktionssitzungen vollständig verwalten; Gäste in der laufenden Sitzung trägt auch die Schriftführung der Sitzung ein. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.factionattendance.add/v1.json`](../mandari/hub/contracts/schemas/work.factionattendance.add/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `attendee_type` | ja | Code: `guest`, `member` | guest (Gast) oder member (Mitglied). |
| `guest_name` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name des Gastes. |
| `membership` | nein | Zeichenkette (uuid) | Kennung der Mitgliedschaft (für Mitglieder). |
| `status` | nein | Code: `invited`, `confirmed`, `declined`, `tentative`, `present`, `absent`, `excused` | Status der neuen Teilnahme; ohne Angabe vor der Sitzung eingeladen, sonst anwesend. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "attendee_type": "guest",
  "guest_name": "Erika Muster"
}
```

Beispiel 2:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "attendee_type": "member",
  "membership": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionattendance.change_participation v1

**Teilnahmeart ändern.** Setzt die Teilnahmeart (vor Ort oder online); ohne Angabe ändert sich nichts, nach der Bestätigung gesperrt (403). Recht in der Organisation: Fraktionssitzungen vollständig verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.factionattendance.change_participation/v1.json`](../mandari/hub/contracts/schemas/work.factionattendance.change_participation/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `attendance` | nein | Zeichenkette (uuid) | Kennung der Teilnahme (auch von Gästen). |
| `membership` | nein | Zeichenkette (uuid) | Kennung der Mitgliedschaft, wenn die Teilnahme nicht genannt ist. |
| `participation_type` | nein | Code: `onsite`, `online` | onsite (vor Ort) oder online. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "attendance": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "participation_type": "online"
}
```

### work.factionattendance.check_in v1

**Anwesenheit eintragen.** Trägt die Person als anwesend ein, optional mit Teilnahmeart. Ohne passende Teilnahme ändert sich nichts; nach der Bestätigung gesperrt (403). Recht in der Organisation: Fraktionssitzungen vollständig verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.factionattendance.check_in/v1.json`](../mandari/hub/contracts/schemas/work.factionattendance.check_in/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `attendance` | nein | Zeichenkette (uuid) | Kennung der Teilnahme (auch von Gästen). |
| `membership` | nein | Zeichenkette (uuid) | Kennung der Mitgliedschaft, wenn die Teilnahme nicht genannt ist. |
| `participation_type` | nein | Code: `onsite`, `online` | onsite (vor Ort) oder online. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "attendance": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionattendance.check_out v1

**Gehen eintragen.** Hält fest, wann die Person die Sitzung verlassen hat. Ohne passende Teilnahme ändert sich nichts; nach der Bestätigung gesperrt (403). Recht in der Organisation: Fraktionssitzungen vollständig verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.factionattendance.check_out/v1.json`](../mandari/hub/contracts/schemas/work.factionattendance.check_out/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `attendance` | nein | Zeichenkette (uuid) | Kennung der Teilnahme (auch von Gästen). |
| `membership` | nein | Zeichenkette (uuid) | Kennung der Mitgliedschaft, wenn die Teilnahme nicht genannt ist. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "attendance": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionattendance.record v1

**Anwesenheit in der laufenden Sitzung erfassen.** Setzt Status (anwesend, abwesend, entschuldigt) und Teilnahmeart (vor Ort, online) einer Teilnahme; wer anwesend wird, bekommt die Zeit des Eintritts. Mit membership statt attendance trägt der Befehl ein aktives Mitglied der Organisation ohne Einladung ein (Issue #1436); hat es inzwischen eine Teilnahme, wird sie gesetzt. Nur während der Sitzung und vor der Bestätigung der Teilnahmen: mit „vollständig verwalten“ oder als Schriftführung der Sitzung, Mitglieder ohne Einladung nur mit „vollständig verwalten“. Unbekannte Teilnahmen oder Mitglieder und Angaben ohne Wirkung sind 422. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.factionattendance.record/v1.json`](../mandari/hub/contracts/schemas/work.factionattendance.record/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `attendance` | nein | Zeichenkette (uuid) | Kennung der Teilnahme (auch eines Gastes). |
| `membership` | nein | Zeichenkette (uuid) | Kennung der Mitgliedschaft eines Mitglieds ohne Einladung. |
| `status` | nein | Code: `present`, `absent`, `excused` | present (anwesend), absent (abwesend) oder excused (entschuldigt). |
| `participation_type` | nein | Code: `onsite`, `online` | onsite (vor Ort) oder online. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "attendance": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "status": "present",
  "participation_type": "online"
}
```

Beispiel 2:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "membership": "5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b1a",
  "status": "excused"
}
```

### work.factionattendance.respond v1

**Zur Fraktionssitzung zu- oder absagen.** Antwort auf die eigene Einladung, nur mit eingeschalteten Zu- und Absagen und vor der Bestätigung der Teilnahmen. Ohne Einladung 404. Zugang zur Fraktionssitzung (Recht „Öffentlichen Teil anzeigen“). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.factionattendance.respond/v1.json`](../mandari/hub/contracts/schemas/work.factionattendance.respond/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `status` | ja | Code: `confirmed`, `declined`, `tentative` | confirmed (Zusage), declined (Absage) oder tentative (vielleicht). |
| `response_message` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Optionale Nachricht, etwa der Grund einer Absage. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "status": "declined",
  "response_message": "Krank"
}
```

### work.factionmeeting.accept_proposals v1

**Mehrere Vorschläge aufnehmen.** Nimmt die gewählten Vorschläge einer Fraktionssitzung in der angegebenen Reihenfolge in die Tagesordnung auf, etwa Vorlagen aus dem Ratsinformationssystem. Recht in der Organisation: Tagesordnungspunkte genehmigen. Ein nichtöffentlicher Vorschlag unter ihnen braucht die Vereidigung (sonst 403). Die Quittung nennt die Zahl der entschiedenen Vorschläge (entschieden). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionmeeting.accept_proposals/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.accept_proposals/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `items` | ja | Liste aus Zeichenkette (uuid) (1 bis 500 Einträge) | Kennungen der offenen Vorschläge dieser Sitzung. Unbekannte und schon entschiedene bleiben außer Acht. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "items": [
    "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
  ]
}
```

### work.factionmeeting.acknowledge_agenda_change v1

**Änderung der Tagesordnung ohne E-Mail übernehmen.** Änderungen der Tagesordnung nach dem Versand gelten ohne Aktualisierung als erledigt, bis zur nächsten Änderung. Recht in der Organisation: Einladungen versenden. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.acknowledge_agenda_change/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.acknowledge_agenda_change/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.approve_protocol v1

**Protokoll einer Fraktionssitzung genehmigen.** Genehmigt das Protokoll einer beendeten Sitzung endgültig. Recht in der Organisation: Protokolle freigeben. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.approve_protocol/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.approve_protocol/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.assign_roles v1

**Sitzungsleitung und Schriftführung festlegen.** Legt Sitzungsleitung (chair) und Schriftführung (minute_taker) einer Fraktionssitzung fest; null entfernt die Rolle, ohne Angabe bleibt sie. Nur aktive Mitglieder der Organisation ohne Gastzugang (sonst 422). Wer die Sitzung verwaltet (Ersteller:in oder „vollständig verwalten“), solange sie geplant, eingeladen oder laufend ist. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.factionmeeting.assign_roles/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.assign_roles/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `chair` | nein | Zeichenkette oder null (uuid) | Kennung der Mitgliedschaft; null entfernt die Sitzungsleitung. |
| `minute_taker` | nein | Zeichenkette oder null (uuid) | Kennung der Mitgliedschaft; null entfernt die Schriftführung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "chair": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "minute_taker": "5d4c3b2a-1f0e-4d9c-8b7a-6f5e4d3c2b1a"
}
```

Beispiel 2:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "minute_taker": null
}
```

### work.factionmeeting.cancel v1

**Fraktionssitzung absagen.** Sagt die Sitzung ab; abgeschlossene oder schon abgesagte ergeben 409. Ersteller:in der Sitzung oder Recht „Fraktionssitzungen vollständig verwalten“, dazu Zugang zur Fraktionssitzung (Recht „Öffentlichen Teil anzeigen“). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.cancel/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.cancel/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.change_status v1

**Status einer Fraktionssitzung ändern.** Setzt den Status; „läuft“ und „abgeschlossen“ verlangen zusätzlich „Fraktionssitzung starten/beenden“. Ersteller:in der Sitzung oder Recht „Fraktionssitzungen vollständig verwalten“, dazu Zugang zur Fraktionssitzung (Recht „Öffentlichen Teil anzeigen“). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.change_status/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.change_status/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `status` | nein | Code: `draft`, `planned`, `invited`, `ongoing`, `completed`, `cancelled` | Neuer Status der Sitzung; ohne Angabe ändert sich nichts. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "status": "planned"
}
```

### work.factionmeeting.confirm_attendance v1

**Teilnahmen final bestätigen.** Bestätigt nach der Sitzung alle Teilnahmen; danach sind sie gesperrt. Vorstand und Vorsitz, dazu Zugang zur Fraktionssitzung (Recht „Öffentlichen Teil anzeigen“). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.factionmeeting.confirm_attendance/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.confirm_attendance/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.create v1

**Fraktionssitzung anlegen.** Legt eine Fraktionssitzung in der Standardart an, wie beim Planen von Hand: Teilnehmende der Art eingeladen, Genehmigungs-TOP und die Standard-Tagesordnung (Issue #872, mit standard_agenda false ohne). Ein Videolink (nur http(s)) macht die Sitzung online. Am Tag der Zeitumstellung gilt in der doppelten Stunde die erste Uhrzeit; eine Uhrzeit, die es nicht gibt, lehnt der Befehl ab (422). Recht in der Organisation: Fraktionssitzungen erstellen. Die Quittung nennt die Kennung der Sitzung. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.create/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel der Sitzung. |
| `start_date` | nein | Zeichenkette (date) | Tag des Beginns; ohne Angabe 422. |
| `start_time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit des Beginns (HH:MM), ohne Angabe 18:00. |
| `location` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Ort der Sitzung. |
| `is_virtual` | nein | Wahrheitswert | Findet die Sitzung online statt? |
| `video_link` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | http(s)-Adresse der Videokonferenz. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Beschreibung der Sitzung. |
| `status` | nein | Code: `draft`, `planned` | planned (geplant, ohne Angabe) oder draft (Entwurf). |
| `rsvp_enabled` | nein | Wahrheitswert | Können Eingeladene zu- oder absagen (Issue #871)? |
| `standard_agenda` | nein | Wahrheitswert | Standard-TOPs der Organisation übernehmen; ohne Angabe ja. |

Beispiel 1:

```json
{
  "title": "Fraktionssitzung",
  "start_date": "2026-12-08",
  "start_time": "18:30",
  "location": "Rathaus, Raum 101"
}
```

Beispiel 2:

```json
{
  "title": "Klausur",
  "start_date": "2027-01-16",
  "video_link": "https://meet.example.org/klausur",
  "status": "draft",
  "standard_agenda": false
}
```

### work.factionmeeting.delete v1

**Fraktionssitzung löschen.** Löscht die Sitzung endgültig. Verschwinden Inhalte mit, nur mit Datum oder Titel als Bestätigung (422). Recht in der Organisation: Fraktionssitzungen löschen, dazu Zugang zur Fraktionssitzung (Recht „Öffentlichen Teil anzeigen“). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.delete/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `confirmation` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Datum oder Titel der Sitzung, wie im Dialog verlangt. |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Optionaler Grund, steht im Änderungsprotokoll. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "confirmation": "12.11.2026",
  "reason": "Doppelt angelegt"
}
```

### work.factionmeeting.end v1

**Fraktionssitzung beenden.** Beendet eine laufende Sitzung und hält das Ende fest; eine Sitzung vor dem Beginn ergibt 409. Recht in der Organisation: Fraktionssitzung starten/beenden. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.end/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.end/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.import_internal_items v1

**Vorschläge einer nichtöffentlichen Unterlage als TOPs übernehmen.** Legt die gewählten Vorschläge einer eingelesenen nichtöffentlichen Unterlage als nichtöffentliche TOPs an (Issue #873), fortlaufend nach den vorhandenen nummeriert und mit der Unterlage verknüpft; die Nummer in der Unterlage steht in der Beschreibung. Schon übernommene Vorschläge entstehen kein zweites Mal. Rechte wie beim Einlesen; nur Unterlagen aus dem Ordner „Nichtöffentliche Vorgänge“, die die Person sieht (sonst 404). Ohne Auswahl 422. Die Quittung nennt die Zahl der neuen TOPs. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionmeeting.import_internal_items/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.import_internal_items/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `document` | ja | Zeichenkette (uuid) | Kennung der eingelesenen Unterlage (Dokument). |
| `items` | ja | Liste aus Objekt (0 bis 60 Einträge) | Gewählte Vorschläge mit Nummer in der Unterlage und Titel. |
| `items[].number` | nein, Inhalt | Zeichenkette (höchstens 20 Zeichen) |  |
| `items[].title` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) |  |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "document": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "items": [
    {
      "number": "N 1",
      "title": "Grundstücksangelegenheit"
    },
    {
      "title": "Personalsache"
    }
  ]
}
```

### work.factionmeeting.import_ris_items v1

**Vorlagen in die Tagesordnung importieren.** Legt gewählte Punkte von Ratssitzungen und Vorlagen ohne Punkt als TOPs an, öffentliche optional als Unterpunkte, auf Wunsch im nichtöffentlichen Teil; für gewählte Vorlagen entstehen ein Entwurf „Änderungsantrag zu …“ und die Aufgabe, ihn auszuarbeiten. Schon importierte werden übersprungen. Wer die Tagesordnung verwaltet, vor Beginn der Sitzung. Die Quittung nennt die Zahl der neuen TOPs und Änderungsanträge. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionmeeting.import_ris_items/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.import_ris_items/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `ris_meeting` | nein | Zeichenkette (uuid) | Kennung der Sitzung im RIS der Kommune. Ohne sie gelten Punkte aller Sitzungen der Kommunen der Organisation. |
| `items` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der gewählten Tagesordnungspunkte von Ratssitzungen. |
| `parent` | nein | Zeichenkette (uuid) | Öffentlicher TOP, unter den die öffentlichen Punkte kommen. |
| `papers` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen gewählter Vorlagen, die (noch) auf keiner Tagesordnung stehen; sie werden TOPs mit Bezug zur Vorlage. |
| `internal` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen aus items oder papers, deren TOP in den nichtöffentlichen Teil kommt (nur vereidigte Mitglieder, nur Sitzungsarten mit nichtöffentlichem Teil). Nichtöffentliche Punkte kommen immer dorthin. |
| `amendments` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen aus items oder papers, zu deren Vorlage ein Entwurf „Änderungsantrag zu …“ (privat, am TOP verknüpft) und die Aufgabe entstehen, ihn bis vor der Fraktionssitzung auszuarbeiten. Braucht das Recht, Dokumente anzulegen. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "ris_meeting": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "items": [
    "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
  ]
}
```

Beispiel 2:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "papers": [
    "7b2e1f40-5c3d-4e6a-9b8c-2d1e0f3a4b5c"
  ],
  "internal": [
    "7b2e1f40-5c3d-4e6a-9b8c-2d1e0f3a4b5c"
  ],
  "amendments": [
    "7b2e1f40-5c3d-4e6a-9b8c-2d1e0f3a4b5c"
  ]
}
```

### work.factionmeeting.invite v1

**Zur Fraktionssitzung einladen.** Versendet die Einladung, beim ersten Mal genau einmal; danach als Aktualisierung. Die Quittung nennt versendete und nicht versendete Einladungen. Recht in der Organisation: Einladungen versenden. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.invite/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.invite/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.reject_proposals v1

**Mehrere Vorschläge ablehnen.** Lehnt die gewählten Vorschläge einer Fraktionssitzung ab. Abgelehnte Vorlagen aus dem Ratsinformationssystem schlägt Work nicht noch einmal vor. Recht in der Organisation: Tagesordnungspunkte genehmigen. Ein nichtöffentlicher Vorschlag unter ihnen braucht die Vereidigung (sonst 403). Die Quittung nennt die Zahl der entschiedenen Vorschläge (entschieden). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionmeeting.reject_proposals/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.reject_proposals/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `items` | ja | Liste aus Zeichenkette (uuid) (1 bis 500 Einträge) | Kennungen der offenen Vorschläge dieser Sitzung. Unbekannte und schon entschiedene bleiben außer Acht. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "items": [
    "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
  ]
}
```

### work.factionmeeting.release_invitations v1

**Einladungsversand freigeben.** Gibt den Versand im Freigabe-Modus frei; schon freigegeben oder versendet ergibt 409. Vorstand und Vorsitz, dazu Zugang zur Fraktionssitzung (Recht „Öffentlichen Teil anzeigen“). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.release_invitations/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.release_invitations/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.remind_open v1

**Eingeladene ohne Rückmeldung erinnern.** Erinnert alle Eingeladenen ohne Zu- oder Absage, höchstens einmal je Sperrfrist (sonst 409). Recht in der Organisation: Einladungen versenden. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.remind_open/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.remind_open/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.start v1

**Fraktionssitzung beginnen.** Setzt eine geplante oder eingeladene Sitzung auf „läuft“ und hält den Beginn fest; andere Status bleiben. Recht in der Organisation: Fraktionssitzung starten/beenden. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.start/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.start/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.undo_start v1

**Start einer Fraktionssitzung zurücknehmen.** Setzt eine versehentlich begonnene Sitzung wieder vor den Beginn; nicht nach bestätigter Anwesenheit oder genehmigtem bzw. verschicktem Protokoll (409). Recht in der Organisation: Fraktionssitzung starten/beenden. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.undo_start/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.undo_start/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.factionmeeting.update v1

**Angaben einer Fraktionssitzung ändern.** Ändert Titel, Beschreibung, Beginn, Ende, Ort, online, Videolink, Zu- und Absagen und Status; nur die genannten Felder ändern sich. Wer die Sitzung verwaltet (Ersteller:in oder „vollständig verwalten“), solange sie offen ist; „läuft“ und „abgeschlossen“ nur mit „starten/beenden“. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeeting.update/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `title` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel der Sitzung. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Beschreibung der Sitzung. |
| `start_date` | nein | Zeichenkette (date) | Tag des Beginns. |
| `start_time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit des Beginns (HH:MM), ohne Angabe 18:00; nur mit dem Tag. |
| `end_time` | nein | Zeichenkette oder null (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Uhrzeit des Endes am Tag des Beginns (HH:MM); null heißt ohne Ende. |
| `location` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Ort der Sitzung. |
| `is_virtual` | nein | Wahrheitswert | Findet die Sitzung online statt? |
| `video_link` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | http(s)-Adresse der Videokonferenz; nur für Sitzungen online. |
| `rsvp_enabled` | nein | Wahrheitswert | Können Eingeladene zu- oder absagen (Issue #871)? |
| `status` | nein | Code: `draft`, `planned`, `invited`, `ongoing`, `completed`, `cancelled` | Neuer Status der Sitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Fraktionssitzung",
  "start_date": "2026-12-01",
  "start_time": "18:30",
  "end_time": "20:00",
  "location": "Rathaus, Raum 101",
  "is_virtual": false,
  "video_link": ""
}
```

Beispiel 2:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "rsvp_enabled": true
}
```

### work.factionmeeting.upload_internal_document v1

**Nichtöffentliche Unterlage einlesen.** Liest eine nichtöffentliche Unterlage (PDF bis 25 MB) für die Sitzung ein (Issue #873): Der Text wird erkannt, die Datei im Ordner „Nichtöffentliche Vorgänge“ abgelegt und TOPs werden vorgeschlagen; work.factionmeeting.import_internal_items übernimmt sie. Die Datei geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; file nennt Name, Größe und SHA-256. Ohne Datei oder mit einer unlesbaren Datei 422. Nur vereidigte Mitglieder mit „Dokumente anzeigen“ und „Tagesordnungspunkte genehmigen“ oder „vollständig verwalten“, in Sitzungsarten mit nichtöffentlichem Teil (sonst 403), solange die Tagesordnung offen ist (sonst 409). Die Quittung nennt die Kennung der abgelegten Unterlage und die Zahl der Vorschläge. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionmeeting.upload_internal_document/v1.json`](../mandari/hub/contracts/schemas/work.factionmeeting.upload_internal_document/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `file` | nein | Objekt | Angaben zur Datei der Unterlage. |
| `file.name` | ja, Inhalt | Zeichenkette (höchstens 255 Zeichen) |  |
| `file.size` | ja | Ganzzahl (1 bis 26214400) |  |
| `file.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) |  |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "file": {
    "name": "rat-noe.pdf",
    "size": 48213,
    "sha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  }
}
```

### work.factionmeetingexception.create v1

**Ausnahmezeitraum eintragen.** Trägt einen Zeitraum ein, in dem die Termine der Reihe ersatzlos entfallen, auch schon angelegte, noch nicht eingeladene (Zahl in data.cancelled). Für denselben ersten Tag ersetzt er den bisherigen Eintrag. Ohne Datum: 422 unzulaessig. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeetingexception.create/v1.json`](../mandari/hub/contracts/schemas/work.factionmeetingexception.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `schedule` | ja | Zeichenkette (uuid) | Kennung der Sitzungsreihe. |
| `original_date` | nein | Zeichenkette (date) | Erster Tag. |
| `end_date` | nein | Zeichenkette (date) | Letzter Tag; ohne Angabe nur der erste Tag. |
| `reason` | nein | Zeichenkette (höchstens 500 Zeichen) | Grund, etwa Ferien. |

Beispiel 1:

```json
{
  "schedule": "4a1b2c3d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "original_date": "2026-12-21",
  "end_date": "2027-01-03",
  "reason": "Ferien"
}
```

### work.factionmeetingexception.delete v1

**Ausnahme entfernen.** Entfernt eine Ausnahme der Reihen der Organisation; schon entfallene Termine bleiben abgesagt. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeetingexception.delete/v1.json`](../mandari/hub/contracts/schemas/work.factionmeetingexception.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `exception` | ja | Zeichenkette (uuid) | Kennung der Ausnahme. |

Beispiel 1:

```json
{
  "exception": "6c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f"
}
```

### work.factionmeetingschedule.configure_automation v1

**Automatik der Sitzungsreihe einstellen.** Speichert Zu- und Absagen und die automatische Einladung der Reihe. Zu- und Absagen gelten auch für die schon angelegten, noch nicht eingeladenen Termine (Zahl in data.updated). Automatische Einladung braucht Wochentag und Uhrzeit (422 unzulaessig). Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeetingschedule.configure_automation/v1.json`](../mandari/hub/contracts/schemas/work.factionmeetingschedule.configure_automation/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `schedule` | ja | Zeichenkette (uuid) | Kennung der Sitzungsreihe. |
| `rsvp_enabled` | nein | Wahrheitswert | Zu- und Absagen abfragen, auch bei den kommenden Terminen der Reihe. |
| `auto_invite` | nein | Wahrheitswert | Work lädt zu jedem Termin selbst ein. |
| `auto_invite_weekday` | nein | Ganzzahl (0 bis 6) | 0 (Montag) bis 6 (Sonntag); für die automatische Einladung Pflicht. |
| `auto_invite_time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit als HH:MM; für die automatische Einladung Pflicht. |

Beispiel 1:

```json
{
  "schedule": "4a1b2c3d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "rsvp_enabled": true,
  "auto_invite": true,
  "auto_invite_weekday": 4,
  "auto_invite_time": "10:00"
}
```

### work.factionmeetingschedule.create v1

**Sitzungsreihe anlegen.** Legt eine Sitzungsreihe an; Work erzeugt ihre Termine sofort. Name und Beginn sind Pflicht, der Videolink nur mit https:// (422 unzulaessig mit dem Satz der Seite). Unbekannte Wiederholung gilt als wöchentlich, Dauer mindestens 15 Minuten. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeetingschedule.create/v1.json`](../mandari/hub/contracts/schemas/work.factionmeetingschedule.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | nein | Zeichenkette (höchstens 200 Zeichen) | Name der Reihe, etwa „Wöchentliche Fraktionssitzung“. |
| `recurrence` | nein | Code: `weekly`, `biweekly`, `monthly`, `monthly_first`, `monthly_last` | weekly, biweekly (alle 2 Wochen), monthly, monthly_first (jeden 1. im Monat) oder monthly_last (jeden letzten im Monat). |
| `weekday` | nein | Ganzzahl (0 bis 6) | 0 (Montag) bis 6 (Sonntag). |
| `time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Beginns als HH:MM. |
| `duration_minutes` | nein | Ganzzahl (-100000 bis 100000) | Dauer in Minuten (15 bis 1440). |
| `default_location` | nein | Zeichenkette (höchstens 500 Zeichen) | Ort der Sitzungen. |
| `default_video_link` | nein | Zeichenkette (höchstens 200 Zeichen) | Adresse der Videokonferenz mit https://. |
| `rsvp_enabled` | nein | Wahrheitswert | Zu- und Absagen abfragen, auch bei den kommenden Terminen der Reihe. |
| `auto_invite` | nein | Wahrheitswert | Work lädt zu jedem Termin selbst ein. |
| `auto_invite_weekday` | nein | Ganzzahl (0 bis 6) | 0 (Montag) bis 6 (Sonntag); für die automatische Einladung Pflicht. |
| `auto_invite_time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit als HH:MM; für die automatische Einladung Pflicht. |

Beispiel 1:

```json
{
  "name": "Wöchentliche Fraktionssitzung",
  "recurrence": "weekly",
  "weekday": 1,
  "time": "18:00",
  "duration_minutes": 120,
  "default_location": "Fraktionsbüro",
  "rsvp_enabled": true
}
```

### work.factionmeetingschedule.delete v1

**Sitzungsreihe löschen.** Löscht die Reihe endgültig; bereits erzeugte Sitzungen bleiben. Nur mit dem Namen der Reihe als Bestätigung (422 unzulaessig). Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Dazu: Fraktionssitzungen löschen (sonst 403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeetingschedule.delete/v1.json`](../mandari/hub/contracts/schemas/work.factionmeetingschedule.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `schedule` | ja | Zeichenkette (uuid) | Kennung der Sitzungsreihe. |
| `confirmation` | ja | Zeichenkette (höchstens 200 Zeichen) | Name der Reihe als ausdrückliche Bestätigung. |

Beispiel 1:

```json
{
  "schedule": "4a1b2c3d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "confirmation": "Wöchentliche Fraktionssitzung"
}
```

### work.factionmeetingschedule.restore_date v1

**Gelöschten Termin wiederherstellen.** Entfernt die Ausnahme „Gelöscht“ einer Reihe und legt den Termin wieder an, wenn er noch bevorsteht und die Reihe aktiv ist. data nennt das Datum und ob der Termin wieder angelegt ist. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeetingschedule.restore_date/v1.json`](../mandari/hub/contracts/schemas/work.factionmeetingschedule.restore_date/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `exception` | ja | Zeichenkette (uuid) | Kennung der Ausnahme „Gelöscht“. |

Beispiel 1:

```json
{
  "exception": "6c7d8e9f-0a1b-4c2d-8e3f-4a5b6c7d8e9f"
}
```

### work.factionmeetingschedule.toggle v1

**Sitzungsreihe pausieren oder fortsetzen.** Pausiert eine aktive Reihe oder setzt eine pausierte fort; beim Fortsetzen legt Work die Termine ab heute sofort an. data.active nennt den neuen Stand. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeetingschedule.toggle/v1.json`](../mandari/hub/contracts/schemas/work.factionmeetingschedule.toggle/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `schedule` | ja | Zeichenkette (uuid) | Kennung der Sitzungsreihe. |

Beispiel 1:

```json
{
  "schedule": "4a1b2c3d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
}
```

### work.factionmeetingschedule.update v1

**Sitzungsreihe bearbeiten.** Ersetzt Name, Wiederholung, Wochentag, Beginn, Dauer, Ort und Videolink der Reihe; fehlende Angaben gelten als leer (Name, Wiederholung, Wochentag und Beginn sind Pflicht, sonst 422 unzulaessig). Wirkt auf künftige, noch nicht eingeladene Termine, mit include_invited auch auf eingeladene, deren Eingeladene Work informiert. Die Quittung nennt in data die Zahlen der Änderung. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionmeetingschedule.update/v1.json`](../mandari/hub/contracts/schemas/work.factionmeetingschedule.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `schedule` | ja | Zeichenkette (uuid) | Kennung der Sitzungsreihe. |
| `name` | nein | Zeichenkette (höchstens 200 Zeichen) | Name der Reihe, etwa „Wöchentliche Fraktionssitzung“. |
| `recurrence` | nein | Code: `weekly`, `biweekly`, `monthly`, `monthly_first`, `monthly_last` | weekly, biweekly (alle 2 Wochen), monthly, monthly_first (jeden 1. im Monat) oder monthly_last (jeden letzten im Monat). |
| `weekday` | nein | Ganzzahl (0 bis 6) | 0 (Montag) bis 6 (Sonntag). |
| `time` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`, höchstens 5 Zeichen) | Uhrzeit des Beginns als HH:MM. |
| `duration_minutes` | nein | Ganzzahl (-100000 bis 100000) | Dauer in Minuten (15 bis 1440). |
| `default_location` | nein | Zeichenkette (höchstens 500 Zeichen) | Ort der Sitzungen. |
| `default_video_link` | nein | Zeichenkette (höchstens 200 Zeichen) | Adresse der Videokonferenz mit https://. |
| `include_invited` | nein | Wahrheitswert | Auch Sitzungen ändern, zu denen schon eingeladen wurde. |

Beispiel 1:

```json
{
  "schedule": "4a1b2c3d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "name": "Wöchentliche Fraktionssitzung",
  "recurrence": "weekly",
  "weekday": 2,
  "time": "19:00",
  "duration_minutes": 90
}
```

### work.factionprotocolentry.create v1

**Protokolleintrag erfassen.** Erfasst einen Eintrag, optional zu einem TOP der Sitzung; nach der Genehmigung nur Nachträge (addendum). Ersteller:in der Sitzung, „vollständig verwalten“, „Protokolle erstellen“ oder „bearbeiten“. Nichtöffentliche TOPs nur für Vereidigte (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionprotocolentry.create/v1.json`](../mandari/hub/contracts/schemas/work.factionprotocolentry.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `entry_type` | nein | Code: `speech`, `decision`, `action`, `note`, `vote`, `addendum` | Art des Eintrags; ohne Angabe note, nach der Genehmigung addendum. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Text des Eintrags. |
| `agenda_item` | nein | Zeichenkette (uuid) | Kennung des TOPs dieser Sitzung. |
| `speaker` | nein | Zeichenkette (uuid) | Mitgliedschaft der sprechenden Person (Wortbeitrag). |
| `action_assignee` | nein | Zeichenkette (uuid) | Mitgliedschaft der zuständigen Person (Aufgabe). |
| `action_due_date` | nein | Zeichenkette (date) | Fälligkeitstag der Aufgabe. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "entry_type": "speech",
  "content": "Wortbeitrag zum Haushalt",
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionprotocolentry.create_task v1

**Aufgabe aus einem Protokolleintrag anlegen.** Legt aus einem Aufgaben-Eintrag eine Aufgabe an, je Eintrag einmal (sonst 409). Recht in der Organisation: Aufgaben erstellen. Nichtöffentliche TOPs nur für Vereidigte (403). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionprotocolentry.create_task/v1.json`](../mandari/hub/contracts/schemas/work.factionprotocolentry.create_task/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `entry` | ja | Zeichenkette (uuid) | Kennung des Protokolleintrags. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "entry": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionprotocolentry.delete v1

**Protokolleintrag löschen.** Löscht einen Eintrag; ein unbekannter ändert nichts. Ersteller:in der Sitzung, „vollständig verwalten“, „Protokolle erstellen“ oder „bearbeiten“ oder der eigene Eintrag, solange das Protokoll nicht genehmigt ist. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionprotocolentry.delete/v1.json`](../mandari/hub/contracts/schemas/work.factionprotocolentry.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `entry` | ja | Zeichenkette (uuid) | Kennung des Protokolleintrags. |
| `agenda_item` | nein | Zeichenkette (uuid) | Nur Einträge dieses TOPs. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "entry": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d"
}
```

### work.factionprotocolentry.update v1

**Protokolleintrag ändern.** Ändert Inhalt, Art und sprechende Person; mit agenda_item nur Einträge dieses TOPs. Ersteller:in der Sitzung, „vollständig verwalten“, „Protokolle erstellen“ oder „bearbeiten“ oder der eigene Eintrag, solange das Protokoll nicht genehmigt ist. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionprotocolentry.update/v1.json`](../mandari/hub/contracts/schemas/work.factionprotocolentry.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Fraktionssitzung. |
| `entry` | ja | Zeichenkette (uuid) | Kennung des Protokolleintrags. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Text des Eintrags. |
| `entry_type` | nein | Code: `speech`, `decision`, `action`, `note`, `vote`, `addendum` | Art des Eintrags. |
| `speaker` | nein | Zeichenkette (uuid) | Mitgliedschaft der sprechenden Person. |
| `agenda_item` | nein | Zeichenkette (uuid) | Nur Einträge dieses TOPs. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "entry": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "content": "Korrigierter Wortbeitrag"
}
```

### work.factionstandardagendaitem.apply_suggestion v1

**Übliche Standard-Tagesordnung übernehmen.** Übernimmt die übliche Grundstruktur (Beschlüsse, Politische Arbeit, Termine, Presse und Social Media, Sonstiges), nur solange die Standard-Tagesordnung leer ist (422 unzulaessig). Zahl in data.count. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionstandardagendaitem.apply_suggestion/v1.json`](../mandari/hub/contracts/schemas/work.factionstandardagendaitem.apply_suggestion/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### work.factionstandardagendaitem.create v1

**Standard-TOP anlegen.** Setzt einen Punkt an das Ende seines Teils der Standard-Tagesordnung; er steht auf jeder neu angelegten Sitzung. Nichtöffentliche Punkte nur für Vereidigte und nur, wenn die Sitzungsart einen nichtöffentlichen Teil hat (422 unzulaessig). Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.factionstandardagendaitem.create/v1.json`](../mandari/hub/contracts/schemas/work.factionstandardagendaitem.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `title` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Titel des Punkts. |
| `visibility` | nein | Code: `public`, `internal` | public (öffentlich) oder internal (nichtöffentlich). |

Beispiel 1:

```json
{
  "title": "Presse und Social Media",
  "visibility": "public"
}
```

### work.factionstandardagendaitem.delete v1

**Standard-TOP entfernen.** Entfernt einen Punkt der Standard-Tagesordnung; TOPs bestehender Sitzungen bleiben. Nichtöffentliche Punkte nur für Vereidigte (sonst 404). Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionstandardagendaitem.delete/v1.json`](../mandari/hub/contracts/schemas/work.factionstandardagendaitem.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Punkts der Standard-Tagesordnung. |

Beispiel 1:

```json
{
  "item": "9f0a1b2c-3d4e-4f5a-8b6c-7d8e9f0a1b2c"
}
```

### work.factionstandardagendaitem.move v1

**Standard-TOP verschieben.** Verschiebt einen Punkt in seinem Teil um eine Position nach oben oder unten. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionstandardagendaitem.move/v1.json`](../mandari/hub/contracts/schemas/work.factionstandardagendaitem.move/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `item` | ja | Zeichenkette (uuid) | Kennung des Punkts der Standard-Tagesordnung. |
| `direction` | ja | Code: `up`, `down` | up oder down. |

Beispiel 1:

```json
{
  "item": "9f0a1b2c-3d4e-4f5a-8b6c-7d8e9f0a1b2c",
  "direction": "up"
}
```

### work.factionsuspensionrule.create v1

**Ausfallregel anlegen.** Nach einer Sitzung des Gremiums entfällt die nächste Fraktionssitzung der Reihe; schon angelegte, noch nicht eingeladene Termine, die danach entfallen, entfallen sofort (Zahl in data.cancelled). Gremium nur aus den Kommunen der Organisation. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionsuspensionrule.create/v1.json`](../mandari/hub/contracts/schemas/work.factionsuspensionrule.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `schedule` | ja | Zeichenkette (uuid) | Kennung der Sitzungsreihe. |
| `ris_organization` | ja | Zeichenkette (uuid) | Kennung des Gremiums im Ratsinformationssystem. |

Beispiel 1:

```json
{
  "schedule": "4a1b2c3d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  "ris_organization": "7d8e9f0a-1b2c-4d3e-8f4a-5b6c7d8e9f0a"
}
```

### work.factionsuspensionrule.delete v1

**Ausfallregel entfernen.** Entfernt eine Ausfallregel der Reihen der Organisation. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.factionsuspensionrule.delete/v1.json`](../mandari/hub/contracts/schemas/work.factionsuspensionrule.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `rule` | ja | Zeichenkette (uuid) | Kennung der Ausfallregel. |

Beispiel 1:

```json
{
  "rule": "8e9f0a1b-2c3d-4e4f-8a5b-6c7d8e9f0a1b"
}
```

### work.file_annotation.create v1

**Anmerkung an einer Datei.** Schreibt eine Anmerkung zu einer Seite einer Datei: einer Datei des RIS aus einer Körperschaft der Organisation (oparl) oder einer Anlage der Organisation (doc), sonst 404. Anmerkungen sieht die ganze Organisation. Ohne Text 422. Recht in der Organisation: Sitzungen vorbereiten. Die Quittung nennt die Kennung der Anmerkung und unter count die Zahl der Anmerkungen an der Datei. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.file_annotation.create/v1.json`](../mandari/hub/contracts/schemas/work.file_annotation.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `anchor_type` | ja | Code: `oparl`, `doc` | oparl für eine Datei des RIS, doc für eine Anlage der Organisation. |
| `file` | ja | Zeichenkette (uuid) | Kennung der Datei bzw. Anlage. |
| `page` | nein | Ganzzahl (1 bis 2147483647) | Seite der Datei; ohne Angabe die erste. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Text der Anmerkung. |

Beispiel 1:

```json
{
  "anchor_type": "oparl",
  "file": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "page": 2,
  "content": "Die Zahlen auf Seite 2 prüfen."
}
```

### work.file_annotation.delete v1

**Anmerkung an einer Datei löschen.** Löscht eine Anmerkung an einer Datei; nur wer sie geschrieben hat (sonst 403), Anmerkungen anderer Organisationen sind 404. Recht in der Organisation: Sitzungen vorbereiten. Die Quittung nennt die Kennung der Anmerkung. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.file_annotation.delete/v1.json`](../mandari/hub/contracts/schemas/work.file_annotation.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `annotation` | ja | Zeichenkette (uuid) | Kennung der Anmerkung. |

Beispiel 1:

```json
{
  "annotation": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.folder.create v1

**Ordner anlegen.** Legt einen Ordner für Dokumente an, auf der obersten Ebene oder in einem Ordner (höchstens vier Ebenen). Recht in der Organisation: Dokumente anlegen. Die Quittung nennt den Ordner. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.folder.create/v1.json`](../mandari/hub/contracts/schemas/work.folder.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 100 Zeichen) | Name des Ordners. |
| `parent` | nein | Zeichenkette (uuid) | Ohne Angabe die oberste Ebene. |
| `color` | nein | Code: ``, `red`, `orange`, `amber`, `green`, `teal`, `blue`, `indigo`, `purple`, `pink`, `gray` | Farbe in der Liste; leer ohne Farbe. |

Beispiel 1:

```json
{
  "name": "Haushalt 2027",
  "color": "green"
}
```

Beispiel 2:

```json
{
  "name": "Anfragen",
  "parent": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.folder.delete v1

**Ordner löschen.** Löscht einen Ordner; seine Dokumente und Unterordner wandern in den übergeordneten Ordner bzw. auf die oberste Ebene. Eigene Ordner verwaltet, wer Dokumente anlegen darf, fremde nur mit dem Recht Organisation bearbeiten; „Nichtöffentliche Vorgänge“ verwaltet Work selbst. Recht in der Organisation: Dokumente anlegen oder Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.folder.delete/v1.json`](../mandari/hub/contracts/schemas/work.folder.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `folder` | ja | Zeichenkette (uuid) | Kennung des Ordners. |

Beispiel 1:

```json
{
  "folder": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.folder.set_ki_source v1

**Ordner als Quelle für Entwürfe freigeben.** Gibt einen Ordner als Quelle für KI-Entwürfe frei oder nimmt die Freigabe zurück (Wissensbasis der Fraktion). Freigegeben dürfen Abschnitte der Dokumente, die die ganze Organisation sieht, in diesem Ordner und darunter an den KI-Dienst gehen, wenn Antwortentwurf, Fragen an die Ratsdaten oder Schreibhilfe danach suchen; nie Entwürfe, private oder zurückgezogene Dokumente. Wirksam nur mit einem KI-Endpunkt, der für Inhalte der Organisation zugelassen ist. „Nichtöffentliche Vorgänge“ und Ordner darunter lassen sich nicht freigeben (422). Eigene Ordner verwaltet, wer Dokumente anlegen darf, fremde nur mit dem Recht Organisation bearbeiten. Recht in der Organisation: Dokumente anlegen oder Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.folder.set_ki_source/v1.json`](../mandari/hub/contracts/schemas/work.folder.set_ki_source/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `folder` | ja | Zeichenkette (uuid) | Kennung des Ordners. |
| `source` | ja | Wahrheitswert | true gibt den Ordner frei, false nimmt die Freigabe zurück. |

Beispiel 1:

```json
{
  "folder": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "source": true
}
```

### work.folder.update v1

**Ordner ändern.** Benennt einen Ordner um, ändert seine Farbe oder verschiebt ihn (parent; null: oberste Ebene); nur die genannten Felder ändern sich, ein leerer Name lässt den Namen. Unter einen für Gäste freigegebenen Ordner nur mit dem Recht zum Teilen der Dokumente darunter. Eigene Ordner verwaltet, wer Dokumente anlegen darf, fremde nur mit dem Recht Organisation bearbeiten; „Nichtöffentliche Vorgänge“ verwaltet Work selbst. Recht in der Organisation: Dokumente anlegen oder Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.folder.update/v1.json`](../mandari/hub/contracts/schemas/work.folder.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `folder` | ja | Zeichenkette (uuid) | Kennung des Ordners. |
| `name` | nein | Zeichenkette (höchstens 100 Zeichen) | Neuer Name. |
| `color` | nein | Code: ``, `red`, `orange`, `amber`, `green`, `teal`, `blue`, `indigo`, `purple`, `pink`, `gray` | Farbe in der Liste; leer ohne Farbe. |
| `parent` | nein | Zeichenkette oder null (uuid) | Neuer übergeordneter Ordner; null ist die oberste Ebene. |

Beispiel 1:

```json
{
  "folder": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "name": "Haushalt 2028"
}
```

Beispiel 2:

```json
{
  "folder": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "parent": null
}
```

### work.foldershare.delete v1

**Ordner-Freigabe entziehen.** Entzieht die Freigabe eines Ordners für einen Gast. Eigene Ordner verwaltet, wer Dokumente anlegen darf, fremde nur mit dem Recht Organisation bearbeiten; „Nichtöffentliche Vorgänge“ verwaltet Work selbst. Recht in der Organisation: Gäste verwalten oder Dokumente teilen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.foldershare.delete/v1.json`](../mandari/hub/contracts/schemas/work.foldershare.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `share` | ja | Zeichenkette (uuid) | Kennung der Ordner-Freigabe. |

Beispiel 1:

```json
{
  "share": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.foldershare.save v1

**Ordner für einen Gast freigeben.** Gibt einen Ordner einem Gast der Organisation (über die Adresse) mit einer Stufe frei oder ändert die Stufe. Die Freigabe gilt für alle Unterordner und dort für die organisationsweiten und geteilten Dokumente der freigebenden Person, nie für private. Eigene Ordner verwaltet, wer Dokumente anlegen darf, fremde nur mit dem Recht Organisation bearbeiten; „Nichtöffentliche Vorgänge“ verwaltet Work selbst. Recht in der Organisation: Gäste verwalten oder Dokumente teilen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.foldershare.save/v1.json`](../mandari/hub/contracts/schemas/work.foldershare.save/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `folder` | ja | Zeichenkette (uuid) | Kennung des Ordners. |
| `email` | ja | Zeichenkette (höchstens 254 Zeichen) | Adresse des Gastes. Jede Schreibweise zählt; gehört sie zu keinem Mitglied und keinem Gast der Organisation, ergibt das 422 (kein-mitglied). |
| `level` | nein | Code: `view`, `comment`, `edit` | Lesen, Kommentieren oder Bearbeiten; ohne Angabe Lesen. |
| `allow_download` | nein | Wahrheitswert | Exportieren und Anhänge laden; ohne Angabe bleibt der bisherige Wert (neu: erlaubt). |

Beispiel 1:

```json
{
  "folder": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "email": "gast@example.org",
  "level": "view",
  "allow_download": false
}
```

### work.foldershare.update v1

**Ordner-Freigabe ändern.** Schaltet „Herunterladen erlauben“ einer Ordner-Freigabe an oder ab. Eigene Ordner verwaltet, wer Dokumente anlegen darf, fremde nur mit dem Recht Organisation bearbeiten; „Nichtöffentliche Vorgänge“ verwaltet Work selbst. Recht in der Organisation: Gäste verwalten oder Dokumente teilen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.foldershare.update/v1.json`](../mandari/hub/contracts/schemas/work.foldershare.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `share` | ja | Zeichenkette (uuid) | Kennung der Ordner-Freigabe. |
| `allow_download` | ja | Wahrheitswert | Exportieren und Anhänge laden erlauben. |

Beispiel 1:

```json
{
  "share": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "allow_download": true
}
```

### work.full_export.create v1

**Gesamtexport anstoßen.** Exportiert alle Daten der Organisation: jeden Datensatz als JSON, alle Dateien, Dokumente und Protokolle. Das Paket (ZIP nach BagIt, Format mandari-export) entsteht im Hintergrund und liegt danach sieben Tage zum Herunterladen bereit. Die Quittung nennt die Kennung des Exports. Läuft schon einer: 409 export-laeuft. Recht in der Organisation: Vollständige Administration, dazu die Verpflichtung zur Verschwiegenheit (sonst 403), denn das Paket enthält Nichtöffentliches. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.full_export.create/v1.json`](../mandari/hub/contracts/schemas/work.full_export.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `openpgp_key` | nein, Inhalt | Zeichenkette (höchstens 65536 Zeichen) | Schlüsselblock (BEGIN PGP PUBLIC KEY BLOCK), für den das Paket zusätzlich verschlüsselt wird. Ohne Angabe ist das Paket ein gewöhnliches ZIP. |

Beispiel 1:

```json
{}
```

### work.full_export.delete v1

**Gesamtexport löschen.** Löscht das Paket eines fertigen Gesamtexports vor Ablauf der sieben Tage; der Eintrag bleibt als Nachweis. Solange der Export läuft oder wenn das Paket schon gelöscht ist: 422. Recht in der Organisation: wie beim Anstoßen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.full_export.delete/v1.json`](../mandari/hub/contracts/schemas/work.full_export.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `full_export` | ja | Zeichenkette (uuid) | Kennung des Gesamtexports. |

Beispiel 1:

```json
{
  "full_export": "5a6b7c8d-9e0f-4a1b-8c2d-3e4f5a6b7c8d"
}
```

### work.guest.invite v1

**Gast einladen.** Richtet einen Gastzugang ein (Konto ohne Passwort, falls nötig, Mitgliedschaft ohne Rollen) und sendet die Zugangs-Mail. Optional mit Freigaben von Dokumenten und Ordnern, die die einladende Person freigeben darf; Dokumente ohne Freigaberecht höchstens mit der eigenen Stufe. data.documents und data.folders nennen die Zahl der Freigaben. Gast-Limit erreicht: 422 unzulaessig. Recht in der Organisation: Gäste einladen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.guest.invite/v1.json`](../mandari/hub/contracts/schemas/work.guest.invite/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `email` | ja, Inhalt | Zeichenkette (höchstens 254 Zeichen) | Adresse des Gastes. |
| `message` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Persönliche Nachricht in der Zugangs-Mail und an den Freigaben. |
| `share_level` | nein | Code: `view`, `comment`, `edit` | Lesen, Kommentieren oder Bearbeiten; ohne Angabe Lesen. |
| `documents` | nein | Liste aus Zeichenkette (uuid) (0 bis 200 Einträge) | Kennungen der Dokumente, die der Gast erhält. |
| `folders` | nein | Liste aus Zeichenkette (uuid) (0 bis 200 Einträge) | Kennungen der Ordner, die der Gast samt Unterordnern erhält. |
| `allow_download` | nein | Wahrheitswert | Die Freigaben erlauben Export und Anhänge; ohne Angabe erlaubt. |

Beispiel 1:

```json
{
  "email": "gast@example.org",
  "share_level": "comment",
  "documents": [
    "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
  ],
  "allow_download": false
}
```

### work.guest.resend_access v1

**Zugang eines Gastes erneut senden.** Sendet einem aktiven Gast die Zugangs-Mail erneut: einen frischen Link zum Festlegen des Passworts bzw. den Direktlink zu den freigegebenen Dokumenten. Recht in der Organisation: Gäste einladen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.guest.resend_access/v1.json`](../mandari/hub/contracts/schemas/work.guest.resend_access/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft des Gastes. |
| `message` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Persönliche Nachricht in der Mail. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "message": "Hier noch einmal Ihr Zugang."
}
```

### work.hint.postpone v1

**Hinweis zurückstellen.** Stellt einen Hinweis auf der Startseite für einige Tage zurück (Später), bisher die Empfehlung zum zweiten Faktor. Ändert nur Angaben der Person selbst; es genügt die aktive Mitgliedschaft in der Organisation, auch als Gast. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.hint.postpone/v1.json`](../mandari/hub/contracts/schemas/work.hint.postpone/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `hint` | ja | Code: `two_factor` | Der Hinweis, der zurücktritt. |

Beispiel 1:

```json
{
  "hint": "two_factor"
}
```

### work.inquiry.dismiss v1

**Weitergeleitete Anfrage verwerfen.** Löscht eine weitergeleitete Anfrage aus dem Eingang für „Anfrage beantworten“, etwa nach dem Entwurf. Nur die Person, die sie weitergeleitet hat; für alle anderen ist sie unbekannt (404). Recht in der Organisation: RIS-Daten anzeigen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.inquiry.dismiss/v1.json`](../mandari/hub/contracts/schemas/work.inquiry.dismiss/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `inquiry` | ja | Zeichenkette (uuid) | Kennung der weitergeleiteten Anfrage. |

Beispiel 1:

```json
{
  "inquiry": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.inquiryinbox.update v1

**Eingang für Anfragen einstellen.** Schaltet den Eingang per Weiterleitung für „Anfrage beantworten“ ein oder aus. Beim ersten Einschalten entsteht eine Adresse mit zufälliger Kennung; renew ersetzt sie durch eine neue, die alte gilt dann nicht mehr. Angenommen werden nur Weiterleitungen von Adressen aktiver Mitglieder der Organisation; abgeholt wird per Zeitplan, ohne KI-Aufruf. Ohne eingerichteten Eingang der Installation 422. Die Quittung nennt die Adresse. Recht in der Organisation: Organisationseinstellungen bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.inquiryinbox.update/v1.json`](../mandari/hub/contracts/schemas/work.inquiryinbox.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `active` | ja | Wahrheitswert | true nimmt Weiterleitungen an, false nicht. |
| `renew` | nein | Wahrheitswert | true vergibt eine neue Kennung; die bisherige Adresse gilt nicht mehr. |

Beispiel 1:

```json
{
  "active": true
}
```

Beispiel 2:

```json
{
  "active": true,
  "renew": true
}
```

### work.invitation.accept v1

**Einladung annehmen.** Die eingeladene Person nimmt die Einladung mit dem Token aus der Mail an und wird Mitglied mit den Rollen der Einladung. Nur das Konto mit der eingeladenen Adresse; eine Mitgliedschaft in der Organisation ist dafür nicht nötig. data.result nennt beigetreten oder schon-mitglied. Unbekanntes Token: 404, abgelaufene Einladung, deaktivierter Zugang oder Mitglieder-Limit: 422 unzulaessig. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.invitation.accept/v1.json`](../mandari/hub/contracts/schemas/work.invitation.accept/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `token` | ja | Zeichenkette (Muster `^[A-Za-z0-9_-]{8,255}$`, höchstens 255 Zeichen) | Token aus dem Link der Einladungsmail. |

Beispiel 1:

```json
{
  "token": "q3Zr7mN0xYb1Tk4Lw9Hs2Df5Gh8Jp6Ve0Ac3Bn7Mx1"
}
```

### work.invitation.cancel v1

**Einladung zurückziehen.** Zieht eine offene Einladung zurück; ihr Link wird ungültig. Recht in der Organisation: Mitglieder einladen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.invitation.cancel/v1.json`](../mandari/hub/contracts/schemas/work.invitation.cancel/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `invitation` | ja | Zeichenkette (uuid) | Kennung der offenen Einladung. |

Beispiel 1:

```json
{
  "invitation": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.invitation.create v1

**Mitglied einladen.** Lädt eine Person per Mail ein, mit Rollen im Rahmen der eigenen Rechte. Hat die Adresse schon eine deaktivierte Mitgliedschaft, wird sie reaktiviert bzw. eine offene Registrierungsanfrage freigeschaltet; data.result nennt eingeladen, reaktiviert oder freigeschaltet, data.mail, ob die Mail rausging. Schon Mitglied oder schon eingeladen: 409 schon-vorhanden. Mitglieder-Limit erreicht: 422 unzulaessig. Recht in der Organisation: Mitglieder einladen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.invitation.create/v1.json`](../mandari/hub/contracts/schemas/work.invitation.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `email` | ja, Inhalt | Zeichenkette (höchstens 254 Zeichen) | Adresse der eingeladenen Person. |
| `roles` | nein | Liste aus Zeichenkette (uuid) (0 bis 100 Einträge) | Kennungen der Rollen, die die Person beim Annehmen erhält. |
| `message` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Persönliche Nachricht in der Einladungsmail. |

Beispiel 1:

```json
{
  "email": "neu@example.org",
  "roles": [
    "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
  ],
  "message": "Willkommen in der Fraktion!"
}
```

### work.invitation.resend v1

**Einladung erneut senden.** Verlängert eine offene Einladung um sieben Tage und mailt sie mit neuem Link; der Link der ersten Mail wird ungültig. Eine abgelaufene Einladung unterliegt wieder dem Mitglieder-Limit. Recht in der Organisation: Mitglieder einladen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.invitation.resend/v1.json`](../mandari/hub/contracts/schemas/work.invitation.resend/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `invitation` | ja | Zeichenkette (uuid) | Kennung der offenen Einladung. |

Beispiel 1:

```json
{
  "invitation": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.letterhead.create v1

**Briefkopf anlegen.** Legt einen Briefkopf der Organisation an: als PDF (Datei als Anlage des Befehls, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data) oder generiert aus Logo, Farben und Angaben. Recht in der Organisation: Organisation bearbeiten. Die Quittung nennt den Briefkopf. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.letterhead.create/v1.json`](../mandari/hub/contracts/schemas/work.letterhead.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 200 Zeichen) | Name des Briefkopfs. |
| `description` | nein | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung des Briefkopfs. |
| `kind` | nein | Code: `pdf`, `generated` | PDF-Datei oder generiert aus Logo, Farben und Angaben. |
| `pdf_file` | nein | Objekt | Einseitiges PDF, höchstens 10 MB; die Datei geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data. |
| `pdf_file.name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung .pdf. |
| `pdf_file.size` | ja | Ganzzahl (1 bis 10485760) | Größe in Bytes. |
| `pdf_file.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei (hexadezimal). |
| `header_logo_enabled` | nein | Wahrheitswert | Logo der Organisation im Kopf (generiert). |
| `sender_line` | nein | Zeichenkette (höchstens 300 Zeichen) | Absenderzeile über der Anschrift (generiert). |
| `address_block` | nein | Zeichenkette (höchstens 5000 Zeichen) | Anschrift der Organisation (generiert). |
| `footer_text` | nein | Zeichenkette (höchstens 5000 Zeichen) | Text der Fußzeile (generiert). |
| `accent_color_enabled` | nein | Wahrheitswert | Akzentfarbe der Organisation (generiert). |
| `content_margin_top` | nein | Ganzzahl (0 bis 1000) | Abstand des Inhalts oben in mm. |
| `content_margin_left` | nein | Ganzzahl (0 bis 1000) | Abstand links in mm. |
| `content_margin_right` | nein | Ganzzahl (0 bis 1000) | Abstand rechts in mm. |
| `content_margin_bottom` | nein | Ganzzahl (0 bis 1000) | Abstand unten in mm. |
| `font_family` | nein | Zeichenkette (höchstens 100 Zeichen) | Schrift des Satzes; unbekannte Namen ergeben die Standardschrift. |
| `font_size` | nein | Ganzzahl (0 bis 1000) | Grundschriftgröße in pt. |
| `is_default` | nein | Wahrheitswert | Standard-Briefkopf der Organisation; nimmt es dem bisherigen. |

Beispiel 1:

```json
{
  "name": "Fraktion",
  "kind": "generated",
  "sender_line": "Fraktion · Rathausplatz 1",
  "is_default": true
}
```

### work.letterhead.delete v1

**Briefkopf löschen.** Löscht einen Briefkopf der Organisation; einer, den Dokumente oder Vorlagen nutzen, bleibt (409). Recht in der Organisation: Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.letterhead.delete/v1.json`](../mandari/hub/contracts/schemas/work.letterhead.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `letterhead` | ja | Zeichenkette (uuid) | Kennung des Briefkopfs. |

Beispiel 1:

```json
{
  "letterhead": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.letterhead.update v1

**Briefkopf ändern.** Ändert einen Briefkopf der Organisation; nur die genannten Felder ändern sich, eine neue PDF-Datei ersetzt die bisherige. Recht in der Organisation: Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.letterhead.update/v1.json`](../mandari/hub/contracts/schemas/work.letterhead.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `letterhead` | ja | Zeichenkette (uuid) | Kennung des Briefkopfs. |
| `name` | nein | Zeichenkette (höchstens 200 Zeichen) | Name des Briefkopfs. |
| `description` | nein | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung des Briefkopfs. |
| `kind` | nein | Code: `pdf`, `generated` | PDF-Datei oder generiert aus Logo, Farben und Angaben. |
| `pdf_file` | nein | Objekt | Einseitiges PDF, höchstens 10 MB; die Datei geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data. |
| `pdf_file.name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung .pdf. |
| `pdf_file.size` | ja | Ganzzahl (1 bis 10485760) | Größe in Bytes. |
| `pdf_file.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei (hexadezimal). |
| `header_logo_enabled` | nein | Wahrheitswert | Logo der Organisation im Kopf (generiert). |
| `sender_line` | nein | Zeichenkette (höchstens 300 Zeichen) | Absenderzeile über der Anschrift (generiert). |
| `address_block` | nein | Zeichenkette (höchstens 5000 Zeichen) | Anschrift der Organisation (generiert). |
| `footer_text` | nein | Zeichenkette (höchstens 5000 Zeichen) | Text der Fußzeile (generiert). |
| `accent_color_enabled` | nein | Wahrheitswert | Akzentfarbe der Organisation (generiert). |
| `content_margin_top` | nein | Ganzzahl (0 bis 1000) | Abstand des Inhalts oben in mm. |
| `content_margin_left` | nein | Ganzzahl (0 bis 1000) | Abstand links in mm. |
| `content_margin_right` | nein | Ganzzahl (0 bis 1000) | Abstand rechts in mm. |
| `content_margin_bottom` | nein | Ganzzahl (0 bis 1000) | Abstand unten in mm. |
| `font_family` | nein | Zeichenkette (höchstens 100 Zeichen) | Schrift des Satzes; unbekannte Namen ergeben die Standardschrift. |
| `font_size` | nein | Ganzzahl (0 bis 1000) | Grundschriftgröße in pt. |
| `is_default` | nein | Wahrheitswert | Standard-Briefkopf der Organisation; nimmt es dem bisherigen. |

Beispiel 1:

```json
{
  "letterhead": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "footer_text": "www.example.org",
  "font_size": 11
}
```

### work.meeting_preparation.complete v1

**Vorbereitung abschließen.** Markiert die Vorbereitung einer Sitzung des RIS als abgeschlossen (früher „Als vorbereitet markieren“); gibt es noch keine Vorbereitung, entsteht sie. Recht in der Organisation: Sitzungen vorbereiten. Die Sitzung muss zu einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Vorbereitung. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.meeting_preparation.complete/v1.json`](../mandari/hub/contracts/schemas/work.meeting_preparation.complete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung im RIS. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.meeting_preparation.reopen v1

**Vorbereitung wieder öffnen.** Nimmt die Markierung „vorbereitet“ einer Sitzung des RIS zurück; gibt es noch keine Vorbereitung, entsteht sie. Recht in der Organisation: Sitzungen vorbereiten. Die Sitzung muss zu einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Vorbereitung. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.meeting_preparation.reopen/v1.json`](../mandari/hub/contracts/schemas/work.meeting_preparation.reopen/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung im RIS. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.meeting_preparation.update_notes v1

**Sitzungsnotizen speichern.** Speichert die Notizen der Organisation zu einer Sitzung des RIS (automatisches Speichern der Vorbereitung). Die Vorbereitung entsteht mit dem ersten Speichern und gilt danach als begonnen. Recht in der Organisation: Sitzungen vorbereiten. Die Sitzung muss zu einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Vorbereitung. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.meeting_preparation.update_notes/v1.json`](../mandari/hub/contracts/schemas/work.meeting_preparation.update_notes/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `meeting` | ja | Zeichenkette (uuid) | Kennung der Sitzung im RIS. |
| `notes` | ja, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Notizen der Organisation zur Sitzung. |

Beispiel 1:

```json
{
  "meeting": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "notes": "Haushalt vorher in der Fraktion besprechen."
}
```

### work.membership.apply_committee_suggestions v1

**Gremien aus dem RIS übernehmen.** Ordnet einem Mitglied die Gremien zu, in denen seine verknüpfte RIS-Person heute Mitglied ist; die Liste ersetzt die bisherige. Die Quittung nennt die Zahl in data.committees. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.apply_committee_suggestions/v1.json`](../mandari/hub/contracts/schemas/work.membership.apply_committee_suggestions/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.membership.approve_registration v1

**Registrierungsanfrage freischalten.** Schaltet eine offene Registrierungsanfrage frei und informiert die Person per Mail; data.mail nennt, ob sie rausging. Mitglieder-Limit erreicht: 422 unzulaessig, die Anfrage bleibt offen. Recht in der Organisation: Mitglieder einladen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.approve_registration/v1.json`](../mandari/hub/contracts/schemas/work.membership.approve_registration/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft mit offener Registrierungsanfrage. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.membership.assign_committees v1

**Gremien eines Mitglieds zuordnen.** Ordnet einem Mitglied Gremien der verknüpften Kommune(n) zu; die Liste ersetzt die bisherige, fremde Gremien fallen weg. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.assign_committees/v1.json`](../mandari/hub/contracts/schemas/work.membership.assign_committees/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |
| `committees` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der Gremien im RIS-Bestand. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "committees": [
    "7c8d9e0f-1a2b-4c3d-8e4f-5a6b7c8d9e0f",
    "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
  ]
}
```

Beispiel 2:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "committees": []
}
```

### work.membership.assign_roles v1

**Rollen eines Mitglieds zuordnen.** Ordnet einem Mitglied Rollen zu; die Liste ersetzt die bisherige. Keine Rechteausweitung: Die eigenen Rollen und die Administrator-Rolle ändern nur Administratoren, neue Rollen gehen nicht über die eigenen Rechte hinaus, und mindestens ein Administrator bleibt. Gäste haben keine Rollen. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer), dazu Rollen zuweisen; fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.assign_roles/v1.json`](../mandari/hub/contracts/schemas/work.membership.assign_roles/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |
| `roles` | ja | Liste aus Zeichenkette (uuid) (0 bis 100 Einträge) | Kennungen der Rollen der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "roles": [
    "7c8d9e0f-1a2b-4c3d-8e4f-5a6b7c8d9e0f"
  ]
}
```

### work.membership.assign_topics v1

**Fachgebiete eines Mitglieds zuordnen.** Ordnet einem Mitglied Fachgebiete aus dem Themenkatalog der Organisation zu; die Liste ersetzt die bisherige. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.assign_topics/v1.json`](../mandari/hub/contracts/schemas/work.membership.assign_topics/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |
| `topics` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der Themen der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "topics": [
    "7c8d9e0f-1a2b-4c3d-8e4f-5a6b7c8d9e0f"
  ]
}
```

### work.membership.cancel_deletion v1

**Geplante Löschung zurücknehmen.** Nimmt die geplante Löschung einer Mitgliedschaft im Auslauf „Nur Lesen“ zurück; sie bleibt deaktiviert. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer), dazu Mitglieder entfernen; fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.cancel_deletion/v1.json`](../mandari/hub/contracts/schemas/work.membership.cancel_deletion/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.membership.deactivate v1

**Mitglied deaktivieren.** Deaktiviert eine Mitgliedschaft; offene Einladungen an die Person und von ihr verfallen. Eigentümer und die eigene Mitgliedschaft sind ausgenommen, Administratoren deaktivieren nur Administratoren. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer), dazu Mitglieder entfernen; fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.deactivate/v1.json`](../mandari/hub/contracts/schemas/work.membership.deactivate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.membership.leave v1

**Organisation verlassen.** Deaktiviert die eigene Mitgliedschaft nach Prüfung des Passworts; offene Einladungen an die Person und von ihr verfallen. Eigentümer übertragen vorher die Eigentümerschaft. Für die vollständige Löschung des Kontos ist der Support da. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.leave/v1.json`](../mandari/hub/contracts/schemas/work.membership.leave/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `password` | ja, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Passwort des eigenen Kontos zur Bestätigung. |

Beispiel 1:

```json
{
  "password": "Beispiel-Passwort-123"
}
```

### work.membership.link_person v1

**Mitglied mit RIS-Person verknüpfen.** Verknüpft ein Mitglied mit einer Person im RIS-Bestand der verknüpften Kommune(n); Zugang und Vereidigung bleiben unverändert. Eine unbekannte Person ergibt 404. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.link_person/v1.json`](../mandari/hub/contracts/schemas/work.membership.link_person/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |
| `person` | nein | Zeichenkette (uuid) | Kennung der Person im RIS-Bestand. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "person": "7c8d9e0f-1a2b-4c3d-8e4f-5a6b7c8d9e0f"
}
```

### work.membership.reactivate v1

**Mitglied reaktivieren.** Aktiviert eine deaktivierte Mitgliedschaft wieder (auch aus „Nur Lesen“) und informiert die Person per Mail. Mitglieder- und Gast-Limit gelten; weitergehende Rechte kehren nur durch Administratoren zurück. Die Quittung nennt in data.mail, ob die Mail rausging. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.reactivate/v1.json`](../mandari/hub/contracts/schemas/work.membership.reactivate/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.membership.reject_registration v1

**Registrierungsanfrage ablehnen.** Lehnt eine offene Registrierungsanfrage ab (die Mitgliedschaft entfällt) und informiert die Person per Mail, optional mit Begründung; data.mail nennt, ob die Mail rausging. Recht in der Organisation: Mitglieder einladen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.reject_registration/v1.json`](../mandari/hub/contracts/schemas/work.membership.reject_registration/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft mit offener Registrierungsanfrage. |
| `reason` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Begründung für die Person. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "reason": "Die Fraktion nimmt derzeit keine weiteren Mitglieder auf."
}
```

### work.membership.remove v1

**Mitglied entfernen.** Entfernt eine Mitgliedschaft endgültig. Inhalte der Organisation bleiben und zeigen danach „Ehemaliges Mitglied“, persönliche Daten entfallen. Eigentümer und die eigene Mitgliedschaft sind ausgenommen. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer), dazu Mitglieder entfernen; fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.remove/v1.json`](../mandari/hub/contracts/schemas/work.membership.remove/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.membership.schedule_deletion v1

**Mitglied auf „Nur Lesen“ setzen.** Setzt eine Mitgliedschaft auf „Nur Lesen, Löschung nach 30 Tagen“: Die Person lädt nur noch ihre eigenen Daten herunter, danach wird die Mitgliedschaft gelöscht. Die Quittung nennt das Löschdatum und in data.mail, ob die Mail an die Person rausging. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer), dazu Mitglieder entfernen; fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.schedule_deletion/v1.json`](../mandari/hub/contracts/schemas/work.membership.schedule_deletion/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.membership.unlink_person v1

**Verknüpfung mit der RIS-Person entfernen.** Entfernt die Verknüpfung eines Mitglieds mit seiner RIS-Person. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.unlink_person/v1.json`](../mandari/hub/contracts/schemas/work.membership.unlink_person/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.membership.update_permissions v1

**Einzelrechte eines Mitglieds ändern.** Setzt zusätzliche und verweigerte Einzelrechte eines Mitglieds; beide Listen ersetzen die bisherigen. Nur Administratoren, nicht für Gäste. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.update_permissions/v1.json`](../mandari/hub/contracts/schemas/work.membership.update_permissions/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |
| `individual_permissions` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Codes der Rechte, die das Mitglied zusätzlich hat. |
| `denied_permissions` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Codes der Rechte, die dem Mitglied verweigert sind. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "individual_permissions": [
    "motions.share"
  ],
  "denied_permissions": []
}
```

### work.membership.update_sworn_in v1

**Vereidigung vermerken.** Vermerkt die Vereidigung eines Mitglieds oder entfernt den Vermerk. Er schaltet nichtöffentliche Inhalte frei; den eigenen setzen nur Administratoren. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.membership.update_sworn_in/v1.json`](../mandari/hub/contracts/schemas/work.membership.update_sworn_in/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft in der Organisation. |
| `is_sworn_in` | ja | Wahrheitswert | Vereidigt (true) oder nicht (false). |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "is_sworn_in": true
}
```

### work.news.mark_seen v1

**Neuigkeiten als gesehen merken.** Merkt Was ist neu? als gesehen, wenn der genannte Tag nicht vor dem jüngsten Eintrag liegt; der Punkt neben der Version entfällt, bis es Neues gibt. Ändert nur Angaben der Person selbst; es genügt die aktive Mitgliedschaft in der Organisation, auch als Gast. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.news.mark_seen/v1.json`](../mandari/hub/contracts/schemas/work.news.mark_seen/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `until` | ja | Zeichenkette (date) | Tag, bis zu dem die Person die Neuigkeiten gesehen hat (meist heute). |

Beispiel 1:

```json
{
  "until": "2026-11-29"
}
```

### work.notification.mark_all_seen v1

**Alle Benachrichtigungen als gelesen markieren.** Markiert alle eigenen Benachrichtigungen in dieser Organisation als gelesen, die bis zum genannten Zeitpunkt eingegangen sind; spätere bleiben ungelesen. Ändert nur Angaben der Person selbst; es genügt die aktive Mitgliedschaft in der Organisation, auch als Gast. Die Quittung nennt unter count ihre Zahl. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.notification.mark_all_seen/v1.json`](../mandari/hub/contracts/schemas/work.notification.mark_all_seen/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `until` | ja | Zeichenkette (date-time) | Zeitpunkt, bis zu dem Benachrichtigungen als gelesen gelten (meist jetzt). |

Beispiel 1:

```json
{
  "until": "2026-11-29T18:30:00+01:00"
}
```

### work.notification.mark_seen v1

**Benachrichtigung als gelesen markieren.** Markiert eine eigene Benachrichtigung als gelesen; eine Ankündigung gilt danach in allen Organisationen der Person als gelesen. Benachrichtigungen anderer sind 404. Ändert nur Angaben der Person selbst; es genügt die aktive Mitgliedschaft in der Organisation, auch als Gast. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.notification.mark_seen/v1.json`](../mandari/hub/contracts/schemas/work.notification.mark_seen/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `notification` | ja | Zeichenkette (uuid) | Kennung der Benachrichtigung. |

Beispiel 1:

```json
{
  "notification": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.notification_preference.update v1

**Benachrichtigungen einstellen.** Legt Kanäle, Zusammenfassung, Ruhezeiten und die Arten der Benachrichtigungen der handelnden Person fest; nur die genannten Angaben und Arten. Beginn und Ende der Ruhezeit gelten nur bei eingeschalteter Ruhezeit. Eine Art, die sich nicht einstellen lässt, ergibt 422. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.notification_preference.update/v1.json`](../mandari/hub/contracts/schemas/work.notification_preference.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `email_enabled` | nein | Wahrheitswert | Benachrichtigungen auch per E-Mail. |
| `email_digest` | nein | Code: `instant`, `daily`, `weekly`, `never` | Wie oft E-Mails kommen. |
| `push_enabled` | nein | Wahrheitswert | Benachrichtigungen als Push-Mitteilung auf den eingerichteten Geräten. |
| `quiet_hours_enabled` | nein | Wahrheitswert | In der Ruhezeit kommen keine Benachrichtigungen. |
| `quiet_hours_start` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Beginn der Ruhezeit als HH:MM. |
| `quiet_hours_end` | nein | Zeichenkette (Muster `^[0-2][0-9]:[0-5][0-9]$`) | Ende der Ruhezeit als HH:MM. |
| `types` | nein | Objekt | Je Art der Benachrichtigung, ob sie in Work (in_app), per E-Mail (email) und als Push-Mitteilung (push) kommt. |

Beispiel 1:

```json
{
  "email_enabled": true,
  "email_digest": "daily",
  "quiet_hours_enabled": true,
  "quiet_hours_start": "22:00",
  "quiet_hours_end": "07:00",
  "types": {
    "task_assigned": {
      "in_app": true,
      "email": false
    }
  }
}
```

### work.organization.assign_parties v1

**Parteizugehörigkeit festlegen.** Stillgelegt: Die Parteizugehörigkeit einer Organisation legt allein die Plattform fest (mandari-Admin, Bereitstellung aus dem ERP). Wer die Organisation ansehen darf, erhält immer 403 mit dem Satz „Die Parteizugehörigkeit legt der mandari-Support fest.“, auch die Verwaltung der Organisation; alle anderen Aufrufer scheitern vorher mit den üblichen Antworten zu Zugang und Recht. Das Schema bleibt für ältere Einträge im Journal bestehen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.assign_parties/v1.json`](../mandari/hub/contracts/schemas/work.organization.assign_parties/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `parties` | ja | Liste aus Zeichenkette (uuid) (0 bis 100 Einträge) | Kennungen der Parteien; ersetzt die bisherigen. |
| `new_party` | nein | Zeichenkette (höchstens 200 Zeichen) | Name einer bestehenden Partei, die dazukommt. |

Beispiel 1:

```json
{
  "parties": [
    "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
  ],
  "new_party": "Beispielpartei"
}
```

### work.organization.configure_encryption v1

**Ende-zu-Ende-Verschlüsselung einstellen.** Schaltet die Ende-zu-Ende-Verschlüsselung der Kommentare an Aufgaben und Dokumenten und der Diskussion in der Sitzungsvorbereitung ein oder aus. Eingeschaltet nimmt mandari Kommentare und Beiträge nur noch als Chiffrat aus dem Browser an; gespeicherte Kommentare bleiben, wie sie sind. Recht in der Organisation: Organisation ansehen und Organisationseinstellungen bearbeiten; fehlt das zweite, kommt 403 mit dem Satz der Seite. Nur von der Person selbst (403 für Anwendungen). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.configure_encryption/v1.json`](../mandari/hub/contracts/schemas/work.organization.configure_encryption/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `e2e_comments` | ja | Wahrheitswert | Kommentare und Beiträge der Diskussion nur noch Ende-zu-Ende verschlüsselt. |

Beispiel 1:

```json
{
  "e2e_comments": true
}
```

### work.organization.configure_faction_meetings v1

**Fraktionssitzungen einstellen.** Speichert die Einstellungen der Fraktionssitzungen: Einladung, Erinnerungen, Protokoll, öffentliche Protokolle, Beschlussfähigkeit und erster TOP. Mit fields nur die genannten Einstellungen; alle anderen bleiben, ungültige Werte: 422 unzulaessig mit dem Satz der Seite. Ohne fields das ganze Formular wie bisher: fehlende Schalter sind aus, ungültige Werte bleiben unbeachtet, Stunden außerhalb der Grenzen werden begrenzt. Öffentliche Protokolle nur mit dem Recht „Protokolle veröffentlichen“. Recht in der Organisation: Fraktionssitzungen vollständig verwalten (inkl. Status). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.configure_faction_meetings/v1.json`](../mandari/hub/contracts/schemas/work.organization.configure_faction_meetings/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `fields` | nein | Liste aus Code: `agenda_reminder_enabled`, `agenda_reminder_hours`, `auto_create_approval_item`, `auto_lock_protocol_on_complete`, `auto_position_tasks`, `auto_speech_tasks`, `carry_positions`, `first_agenda_description`, `first_agenda_title_no_previous`, `first_agenda_title_with_previous`, `invitation_dispatch`, `invitation_lead_hours`, `invitation_mode`, `link_previous_meeting`, `meeting_reminder_enabled`, `meeting_reminder_hours`, `protocol_dispatch`, `protocol_dispatch_delay_hours`, `protocol_revision_safe`, `publish_protocols`, `quorum_rule`, `require_protocol_approval`, `ris_outcomes`, `ris_proposals` (0 bis 19 Einträge) | Nur diese Einstellungen speichern (sofort speichern je Abschnitt); ohne Angabe alle. |
| `invitation_mode` | nein | Code: `opt_in`, `opt_out` | opt_in (Zusage nötig) oder opt_out (Absage nötig). |
| `invitation_dispatch` | nein | Code: `automatic`, `approval` | automatic oder approval (nach Freigabe). |
| `invitation_lead_hours` | nein | Ganzzahl (-100000 bis 100000) | Stunden vor Beginn (1 bis 1440). |
| `agenda_reminder_enabled` | nein | Wahrheitswert | Erinnerung einschalten. |
| `agenda_reminder_hours` | nein | Ganzzahl (-100000 bis 100000) | Stunden vor Beginn. |
| `meeting_reminder_enabled` | nein | Wahrheitswert | Erinnerung einschalten. |
| `meeting_reminder_hours` | nein | Ganzzahl (-100000 bis 100000) | Stunden vor Beginn. |
| `protocol_dispatch` | nein | Code: `off`, `after_completion`, `after_approval` | off, after_completion (nach der Sitzung) oder after_approval (nach der Genehmigung). |
| `protocol_dispatch_delay_hours` | nein | Ganzzahl (-100000 bis 100000) | Verzögerung in Stunden. |
| `require_protocol_approval` | nein | Wahrheitswert | Protokolle müssen genehmigt werden. |
| `protocol_revision_safe` | nein | Wahrheitswert | Protokolle revisionssicher führen. |
| `auto_lock_protocol_on_complete` | nein | Wahrheitswert | Protokoll beim Abschluss der Sitzung sperren. |
| `link_previous_meeting` | nein | Wahrheitswert | Sitzungen automatisch verketten. |
| `quorum_rule` | nein | Code: `majority` | Regel der Beschlussfähigkeit. |
| `publish_protocols` | nein | Wahrheitswert | Protokolle öffentlich zeigen (Recht „Protokolle veröffentlichen“). |
| `auto_create_approval_item` | nein | Wahrheitswert | Ersten TOP mit der Genehmigung anlegen. |
| `first_agenda_title_with_previous` | nein | Zeichenkette (höchstens 500 Zeichen) | Mit Platzhaltern wie {datum_letzte_sitzung}. |
| `first_agenda_title_no_previous` | nein | Zeichenkette (höchstens 500 Zeichen) | Titel. |
| `first_agenda_description` | nein | Zeichenkette (höchstens 10000 Zeichen) | Beschreibung. |
| `ris_proposals` | nein | Wahrheitswert | Vorlagen aus den Gremien der Fraktion als Vorschläge in die nächste Fraktionssitzung legen. Fehlt das Feld ohne fields, bleibt die Einstellung. |
| `auto_position_tasks` | nein | Wahrheitswert | Zu angenommenen Vorschlägen aus dem RIS die Aufgabe „Position vorschlagen“ an Mitglieder des beratenden Gremiums geben. Fehlt das Feld ohne fields, bleibt die Einstellung. |
| `auto_speech_tasks` | nein | Wahrheitswert | Wer laut Vorbereitung redet, bekommt die Aufgabe „Rede vorbereiten“. Fehlt das Feld ohne fields, bleibt die Einstellung. |
| `carry_positions` | nein | Wahrheitswert | Die Position der letzten Beratung am TOP des nächsten Gremiums vorschlagen. Fehlt das Feld ohne fields, bleibt die Einstellung. |
| `ris_outcomes` | nein | Wahrheitswert | Ergebnisse aus dem RIS an die Positionen setzen und auf Abweichungen hinweisen. Fehlt das Feld ohne fields, bleibt die Einstellung. |

Beispiel 1:

```json
{
  "fields": [
    "agenda_reminder_enabled",
    "agenda_reminder_hours"
  ],
  "agenda_reminder_enabled": true,
  "agenda_reminder_hours": 6
}
```

Beispiel 2:

```json
{
  "invitation_mode": "opt_in",
  "invitation_lead_hours": 72,
  "require_protocol_approval": true
}
```

### work.organization.configure_registration v1

**Selbstregistrierung einstellen.** Schaltet die Selbstregistrierung ein oder aus und legt fest, ob Anfragen sofort gelten, welche Domains der Adresse erlaubt sind und welche Standardrolle neue Mitglieder erhalten. Die Standardrolle ist nie die Administrator-Rolle und geht nicht über die eigenen Rechte hinaus (422 unzulaessig). Recht in der Organisation: Organisationseinstellungen bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.configure_registration/v1.json`](../mandari/hub/contracts/schemas/work.organization.configure_registration/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `registration_enabled` | ja | Wahrheitswert | Personen können sich selbst registrieren. |
| `auto_approve` | ja | Wahrheitswert | Registrierungen gelten sofort, sonst als Anfrage zum Freischalten. |
| `email_domains` | nein | Liste aus Zeichenkette (höchstens 253 Zeichen) (0 bis 200 Einträge) | Domains der Adresse, etwa fraktion.example.org; leer erlaubt jede Adresse. |
| `default_role` | nein | Zeichenkette (uuid) | Kennung der Rolle neuer Mitglieder; ohne Angabe keine. |

Beispiel 1:

```json
{
  "registration_enabled": true,
  "auto_approve": false,
  "email_domains": [
    "fraktion.example.org"
  ],
  "default_role": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.organization.rename_coalition v1

**Koalition benennen.** Ändert den Namen der Koalition, etwa Ampel; ein leerer Name entfernt ihn. Recht in der Organisation: Organisationseinstellungen bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.rename_coalition/v1.json`](../mandari/hub/contracts/schemas/work.organization.rename_coalition/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `coalition_name` | ja | Zeichenkette (höchstens 200 Zeichen) | Name der Koalition. |

Beispiel 1:

```json
{
  "coalition_name": "Ampel"
}
```

### work.organization.send_test_mail v1

**Testmail senden.** Sendet eine Testmail an die Adresse der handelnden Person über den eingestellten Versandweg; die Quittung nennt ihn unter route (smtp oder mandari). Recht in der Organisation: Organisationseinstellungen bearbeiten. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.send_test_mail/v1.json`](../mandari/hub/contracts/schemas/work.organization.send_test_mail/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### work.organization.transfer_ownership v1

**Eigentümerschaft übertragen.** Überträgt die Eigentümerschaft der Organisation auf ein aktives Mitglied. Nur der aktuelle Eigentümer. Recht in der Organisation: Mitglieder ansehen und Mitglieder bearbeiten (Administratoren immer); fehlt eines, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.organization.transfer_ownership/v1.json`](../mandari/hub/contracts/schemas/work.organization.transfer_ownership/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `membership` | ja | Zeichenkette (uuid) | Kennung der Mitgliedschaft, die Eigentümer wird. |

Beispiel 1:

```json
{
  "membership": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.organization.update v1

**Stammdaten der Organisation ändern.** Ändert Name, Beschreibung, Farben und Logo der Organisation; nur die genannten Felder. Ein leerer Name ist nicht möglich. Das Logo (JPG, PNG oder WebP bis 5 MB) geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data. Recht in der Organisation: Organisation ansehen und Organisationseinstellungen bearbeiten; fehlt das zweite, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.update/v1.json`](../mandari/hub/contracts/schemas/work.organization.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | nein | Zeichenkette (höchstens 200 Zeichen) | Name der Organisation. |
| `description` | nein | Zeichenkette (höchstens 10000 Zeichen) | Kurze Beschreibung der Organisation; leer entfernt sie. |
| `primary_color` | nein | Zeichenkette (höchstens 20 Zeichen) | Farbe als Hexwert, etwa #6366f1; ein leerer oder ungültiger Wert behält die bisherige. |
| `secondary_color` | nein | Zeichenkette (höchstens 20 Zeichen) | Farbe als Hexwert, etwa #8b5cf6; ein leerer oder ungültiger Wert behält die bisherige. |
| `logo` | nein | Objekt | Name, Größe und SHA-256 des neuen Logos. |
| `logo.name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung. |
| `logo.size` | ja | Ganzzahl (0 bis 1073741824) | Größe in Byte; die Grenze für die Datei prüft der Befehl wie die Seite. |
| `logo.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei, hexadezimal und klein geschrieben. |
| `remove_logo` | nein | Wahrheitswert | Entfernt das bisherige Logo. |

Beispiel 1:

```json
{
  "name": "Fraktion Beispiel",
  "description": "Ratsfraktion in Beispielstadt",
  "primary_color": "#6366f1"
}
```

### work.organization.update_contact v1

**Kontaktdaten der Organisation ändern.** Ändert E-Mail, Telefon, Website und Adresse der Organisation; nur die genannten Felder, leere entfernen die Angabe. E-Mail und Website müssen gültig sein. Recht in der Organisation: Organisation ansehen und Organisationseinstellungen bearbeiten; fehlt das zweite, kommt 403 mit dem Satz der Seite. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.update_contact/v1.json`](../mandari/hub/contracts/schemas/work.organization.update_contact/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `contact_email` | nein | Zeichenkette (höchstens 254 Zeichen) | Kontaktadresse der Organisation. |
| `contact_phone` | nein | Zeichenkette (höchstens 50 Zeichen) | Telefonnummer der Organisation. |
| `website` | nein | Zeichenkette (höchstens 200 Zeichen) | Adresse der Website mit http oder https. |
| `address` | nein | Zeichenkette (höchstens 2000 Zeichen) | Postanschrift der Organisation. |

Beispiel 1:

```json
{
  "contact_email": "fraktion@example.org",
  "website": "https://fraktion.example.org"
}
```

### work.organization.update_discoverability v1

**Auffindbarkeit in der Partei ändern.** Legt fest, ob Organisationen derselben Partei diese Organisation beim Teilen von Dokumenten und Ordnern über die Suche finden (Standard: ja). Ausgetragen bleibt sie über ihren genauen Kurznamen erreichbar; bestehende Freigaben bleiben. Recht in der Organisation: Organisation ansehen und Organisationseinstellungen bearbeiten; fehlt das zweite, kommt 403 mit dem Satz der Seite. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.update_discoverability/v1.json`](../mandari/hub/contracts/schemas/work.organization.update_discoverability/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `discoverable` | ja | Wahrheitswert | Organisationen derselben Partei finden diese Organisation über die Suche im Teilen-Dialog. |

Beispiel 1:

```json
{
  "discoverable": false
}
```

### work.organization.update_mail_delivery v1

**E-Mail-Versand einstellen.** Legt fest, ob Mails der Organisation über mandari oder das eigene SMTP gehen, und speichert die Zugangsdaten; nur die genannten Felder. Der Server muss öffentlich erreichbar sein und einen Mail-Port nutzen. Das Passwort ändert sich nur, wenn eines genannt ist; ändern sich Server, Port oder Benutzer ohne neues Passwort, verfällt das gespeicherte. Die Quittung nennt server_missing (eigenes SMTP ohne Server) und password_discarded. Recht in der Organisation: Organisationseinstellungen bearbeiten. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.organization.update_mail_delivery/v1.json`](../mandari/hub/contracts/schemas/work.organization.update_mail_delivery/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `mail_sender_mode` | nein | Code: `mandari`, `smtp` | mandari: Standardversand; smtp: eigenes SMTP der Organisation. |
| `smtp_fallback_to_mandari` | nein | Wahrheitswert | Scheitert das eigene SMTP, geht die Mail über mandari. |
| `smtp_host` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name des Servers. |
| `smtp_port` | nein | Ganzzahl (1 bis 65535) | Port des Servers. |
| `smtp_username` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Benutzername am Server. |
| `smtp_use_tls` | nein | Wahrheitswert | Verbindung mit TLS. |
| `smtp_from_email` | nein, Inhalt | Zeichenkette (höchstens 254 Zeichen) | Adresse, von der Mails kommen. |
| `smtp_from_name` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name, der als Absender erscheint. |
| `smtp_password` | nein, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Neues Passwort am Server; liegt nur verschlüsselt. |
| `smtp_password_clear` | nein | Wahrheitswert | Entfernt das gespeicherte Passwort. |

Beispiel 1:

```json
{
  "mail_sender_mode": "smtp",
  "smtp_host": "mail.example.org",
  "smtp_port": 587,
  "smtp_use_tls": true
}
```

### work.organization.update_security v1

**Anmeldesicherheit ändern.** Schaltet die Zwei-Faktor-Pflicht für alle Mitglieder ein oder aus und legt fest, wann Mitglieder mit Verwaltungsrechten ohne Eingabe abgemeldet werden. Die Administration, Mitglieder mit Verwaltungsrechten und Rollen mit Zwei-Faktor-Pflicht melden sich unabhängig davon immer mit zweitem Faktor an. Recht in der Organisation: Organisation ansehen und Organisationseinstellungen bearbeiten; fehlt das zweite, kommt 403 mit dem Satz der Seite. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.update_security/v1.json`](../mandari/hub/contracts/schemas/work.organization.update_security/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `require_2fa` | ja | Wahrheitswert | Alle Mitglieder melden sich mit zweitem Faktor an. |
| `admin_idle_minutes` | nein | Code: `30`, `60`, `120`, `240`, `480`, `1440`, `10080` | Minuten ohne Eingabe, nach denen Mitglieder mit Verwaltungsrechten abgemeldet werden. Ohne Angabe bleibt die Einstellung. |

Beispiel 1:

```json
{
  "require_2fa": true
}
```

### work.organization.update_trash_retention v1

**Papierkorb automatisch leeren.** Legt fest, nach wie vielen Tagen gelöschte Dokumente im Papierkorb endgültig gelöscht werden: 30 Tage, 90 Tage (3 Monate) oder nie (null). Wird die Frist kürzer oder neu eingeschaltet, gilt sie ab der Änderung: Was schon im Papierkorb liegt, bekommt die volle Frist ab jetzt, nichts verschwindet sofort. Gelöscht wird stündlich, nur in aktiven Organisationen, jedes Dokument mit Eintrag im Änderungsprotokoll (Issue #1820). Neue Organisationen beginnen mit 30 Tagen, bestehende mit nie. Recht in der Organisation: Organisation ansehen und Organisationseinstellungen bearbeiten; fehlt das zweite, kommt 403 mit dem Satz der Seite. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization.update_trash_retention/v1.json`](../mandari/hub/contracts/schemas/work.organization.update_trash_retention/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `days` | ja | Code: `30`, `90`, `None` | 30 oder 90 Tage nach dem Löschen; null: nie automatisch. |

Beispiel 1:

```json
{
  "days": 30
}
```

Beispiel 2:

```json
{
  "days": null
}
```

### work.organization_share.create v1

**Mit einer anderen Organisation teilen.** Gibt ein Dokument oder einen Ordner der Organisation einer anderen Organisation frei, zum Lesen, Kommentieren oder Bearbeiten (Issue #582). Genau eines von document und folder. Ohne share genau ein Empfänger: eine Organisation derselben Partei (organization, aus der Suche im Teilen-Dialog), eine ausdrücklich über ihren Kurznamen benannte Organisation (short_name, etwa ein Koalitionspartner) eine Koalition, der die eigene Organisation angehört (coalition), oder die ganze Partei (party, Issue #1820). Mit person zu organization oder short_name erreicht die Freigabe nur diese Person der Organisation; ein leeres person (auch nur Leerzeichen) ergibt 422, nie eine Freigabe an die ganze Organisation. Koalition und Organisation bzw. Person zugleich: 422; ebenso party neben einem anderen Empfänger. An die ganze Partei teilt nur eine Organisation, deren Partei der mandari-Support bestätigt hat, nur wer dazu Gastzugänge und Freigaben verwaltet (sonst 403), und nur zum Lesen oder Kommentieren (edit: 422). Besteht die Freigabe an diesen Empfänger schon, ändert der Befehl Stufe, Ablauf und Herunterladen. Mit share wird eine bestehende Freigabe über ihre Kennung geändert; dann fehlen alle Empfängerfelder (organization, short_name, person, coalition, party), sonst 422. Eine niedrigere Stufe gilt sofort, auch in offenen Bearbeitungen. Ein privates Dokument wird nur mit make_shared auf „Geteilt“ gestellt, sonst 422. Drosseln, dauerhaft gezählt (Entziehen senkt nichts, abgelehnte Befehle zählen mit): höchstens 50 neue Freigaben je Organisation in 24 Stunden, höchstens 30 Anfragen mit person je Konto und Stunde. Nötig ist das Recht zum Teilen am Dokument bzw. die Verwaltung des Ordners und dazu Anträge anzeigen; „Nichtöffentliche Vorgänge“ lassen sich nie teilen. Die empfangende Organisation wird informiert (Mitglieder mit „Dokumente teilen“ und „Gastzugänge und Freigaben verwalten“, bei einer Koalition in jeder ihrer Organisationen, bei person nur die Person); bei party niemand, die Organisationen der Partei finden das Dokument unter „Mit uns geteilt“. Personenbezogen, weil person eine Person nennt: Idempotenz und Quittung hashen den Inhalt mit einem geheimen Schlüssel. Recht in der Organisation: Dokumente teilen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern, personenbezogen
- Schema: [`work.organization_share.create/v1.json`](../mandari/hub/contracts/schemas/work.organization_share.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | nein | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `folder` | nein | Zeichenkette (uuid) | Kennung des Ordners; die Freigabe gilt auch für Unterordner und für die organisationsweiten Dokumente darin sowie die geteilten Dokumente der freigebenden Person, nie für private. An jedem Dokument gibt sie höchstens, was die freigebende Person daran selbst darf, und nichts, was sie nicht sieht. |
| `organization` | nein | Zeichenkette (uuid) | Kennung der empfangenden Organisation aus der Suche im Teilen-Dialog (nur Organisationen derselben Partei). |
| `short_name` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Kurzname der empfangenden Organisation, wie in deren Adresse /work/&lt;kurzname&gt;/; für Organisationen außerhalb der eigenen Partei. |
| `person` | nein, Inhalt | Zeichenkette (höchstens 254 Zeichen) | E-Mail-Adresse eines Mitglieds der mit organization oder short_name benannten Organisation: Nur diese Person erhält die Freigabe und sieht sie (nicht die übrige Organisation, auch nicht deren Verwaltung). Gefunden wird nur über die ganze Adresse; passen mehrere ältere Konten in unterschiedlicher Schreibweise, nur das der genauen Schreibweise, sonst keins. Jede Anfrage mit person zählt zur Drossel. Für die ganze Organisation das Feld weglassen; leer oder nur Leerzeichen: 422. |
| `coalition` | nein | Zeichenkette (uuid) | Kennung einer Koalition, der die eigene Organisation angehört (statt organization und short_name): Die Freigabe erreicht alle Organisationen, die ihr gerade angehören. |
| `party` | nein | Zeichenkette (uuid) | Kennung der Partei (statt organization, short_name, person und coalition): die bestätigte Partei der eigenen Organisation oder eine übergeordnete. Die Freigabe erreicht alle Organisationen, deren Partei bestätigt ist und in diesem Teilbaum liegt; wechselt eine Organisation die Partei, endet die Wirkung für sie sofort. |
| `share` | nein | Zeichenkette (uuid) | Kennung einer bestehenden Freigabe dieses Dokuments oder Ordners der eigenen Organisation: ändert Stufe, Ablauf und Herunterladen, ohne den Empfänger zu nennen. Dann ohne organization, short_name, person und coalition, sonst 422. |
| `level` | nein | Code: `view`, `comment`, `edit` | view (Lesen), comment (Kommentieren: Kommentare und Änderungsvorschläge; verschlüsselt die eigene Organisation Kommentare Ende-zu-Ende, sind die Kommentare der empfangenden Organisation es nicht und so gekennzeichnet, die verschlüsselten sieht sie nicht) oder edit (Bearbeiten: Titel und Text, auch gemeinsam live). Mitglieder der empfangenden Organisation erhalten höchstens, was ihre Rolle dort für Dokumente erlaubt; über einen Ordner an einem Dokument höchstens, was die freigebende Person daran selbst darf. Ohne Angabe: neu Lesen, bestehend unverändert. |
| `expires_on` | nein | Zeichenkette oder null (date) | Letzter Tag der Freigabe; null oder ohne Angabe ohne Ablauf. |
| `allow_download` | nein | Wahrheitswert | Mitglieder der empfangenden Organisation dürfen exportieren (PDF, Word) und Anhänge laden; ohne Angabe bleibt der bisherige Wert (neu: erlaubt). |
| `make_shared` | nein | Wahrheitswert | Bei einem privaten Dokument nötig: Es wird dabei auf „Geteilt“ gestellt und ist dann auch über Ordner-Freigaben der Person lesbar. Ohne diese Bestätigung ergibt ein privates Dokument 422. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "organization": "7a1e2b3c-4d5e-4f60-8a9b-0c1d2e3f4a5b"
}
```

Beispiel 2:

```json
{
  "folder": "5b2d7c1e-8f3a-4e9b-a4c6-1d2e3f4a5b6c",
  "short_name": "partner-fraktion",
  "level": "edit",
  "expires_on": "2027-03-31",
  "allow_download": false
}
```

Beispiel 3:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "short_name": "partner-fraktion",
  "person": "vorsitz@partner-fraktion.example",
  "level": "comment"
}
```

Beispiel 4:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "coalition": "9c1d2e3f-4a5b-4c6d-8e7f-0a1b2c3d4e5f",
  "level": "edit"
}
```

Beispiel 5:

```json
{
  "folder": "5b2d7c1e-8f3a-4e9b-a4c6-1d2e3f4a5b6c",
  "party": "2e4f6a8c-1b3d-4f5e-8a7c-9d0e1f2a3b4c",
  "level": "comment"
}
```

### work.organization_share.decline v1

**Eingehende Freigabe entfernen.** Entfernt eine Freigabe, die eine andere Organisation mit dieser Organisation geteilt hat (Issue #582): Das Dokument oder der Ordner erscheint nicht mehr unter „Mit uns geteilt“. Eine persönliche Freigabe entfernt nur die Person, an die sie geht, auch ohne jedes Recht in der Organisation; jede andere braucht Dokumente teilen und Gastzugänge und Freigaben verwalten (eines allein reicht nicht), auch ohne Anträge anzeigen. Wer weder Anträge anzeigen noch Dokumente teilen noch Gastzugänge und Freigaben verwalten hat, findet nur die eigenen persönlichen Freigaben (sonst 404). Freigaben an eine Koalition enden mit dem Austritt (work.coalition.leave). Prüfprotokoll: Der Eintrag dieser Organisation ist Pflicht (scheitert er, 409 und nichts entfernt); bei einer persönlichen Freigabe nennt er weder die Person noch die teilende Organisation. Die teilende Organisation sieht in ihrem Prüfprotokoll, dass die Freigabe von hier entfernt wurde (bei einer persönlichen: von der Person). Fehlt dieser Eintrag, wird trotzdem entfernt, mit einem Vermerk im Protokoll dieser Organisation, bei einer persönlichen Freigabe ohne die teilende Organisation, die Person oder die handelnde Person zu nennen. Recht in der Organisation: aktive Mitgliedschaft (für jeden Weg prüft der Befehl danach das Nötige). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization_share.decline/v1.json`](../mandari/hub/contracts/schemas/work.organization_share.decline/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `share` | ja | Zeichenkette (uuid) | Kennung der eingehenden Freigabe. |

Beispiel 1:

```json
{
  "share": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.organization_share.revoke v1

**Freigabe an eine Organisation entziehen.** Entzieht eine Freigabe eines Dokuments oder Ordners an eine andere Organisation (Issue #582); sie wirkt beim nächsten Aufruf nicht mehr. Nötig ist das Recht zum Teilen am Dokument oder die Verwaltung des Ordners; wer dazu „Gastzugänge und Freigaben verwalten“ hat, entzieht jede Freigabe der Organisation. „Gastzugänge und Freigaben verwalten“ allein reicht nicht. Steht im Prüfprotokoll beider Organisationen. Recht in der Organisation: Dokumente teilen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.organization_share.revoke/v1.json`](../mandari/hub/contracts/schemas/work.organization_share.revoke/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `share` | ja | Zeichenkette (uuid) | Kennung der Freigabe an die andere Organisation. |

Beispiel 1:

```json
{
  "share": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.paper_comment.create v1

**Vorlage kommentieren.** Schreibt einen Kommentar zu einer Vorlage des RIS, gremienübergreifend sichtbar nach der gewählten Sichtbarkeit. Ohne Text 422. Recht in der Organisation: Sitzungen vorbereiten. Die Vorlage muss zu einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung des Kommentars. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.paper_comment.create/v1.json`](../mandari/hub/contracts/schemas/work.paper_comment.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `paper` | ja | Zeichenkette (uuid) | Kennung der Vorlage im RIS. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 50000 Zeichen) | Text des Kommentars. |
| `visibility` | nein | Code: `private`, `organization`, `consulting` | Wer den Kommentar sieht; ohne Angabe die Organisation. |
| `is_recommendation` | nein | Wahrheitswert | Der Kommentar gilt als Empfehlung der Organisation. |

Beispiel 1:

```json
{
  "paper": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "content": "Bitte im Ausschuss nachfragen.",
  "visibility": "organization"
}
```

### work.paper_comment.delete v1

**Kommentar zu einer Vorlage löschen.** Löscht einen eigenen Kommentar zu einer Vorlage; fremde und unbekannte sind 404. Recht in der Organisation: Sitzungen vorbereiten. Die Quittung nennt die Kennung des Kommentars. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.paper_comment.delete/v1.json`](../mandari/hub/contracts/schemas/work.paper_comment.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `comment` | ja | Zeichenkette (uuid) | Kennung des Kommentars. |

Beispiel 1:

```json
{
  "comment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.profile.follow_committees v1

**Meine Gremien festlegen.** Ersetzt die Gremien, denen die handelnde Person folgt (Meine Gremien); Gremien anderer Kommunen fallen weg. Die Quittung nennt ihre Zahl (count). Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.profile.follow_committees/v1.json`](../mandari/hub/contracts/schemas/work.profile.follow_committees/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `committees` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der Gremien der verknüpften Kommunen. |

Beispiel 1:

```json
{
  "committees": [
    "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
  ]
}
```

### work.profile.remove_avatar v1

**Profilbild entfernen.** Entfernt das Profilbild der handelnden Person; die Quittung nennt unter removed, ob es eines gab. Recht in der Organisation: Start ansehen, auch für Gastzugänge; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.profile.remove_avatar/v1.json`](../mandari/hub/contracts/schemas/work.profile.remove_avatar/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### work.profile.update v1

**Profil ändern.** Ändert Vor- und Nachname, Telefon und Profilbild der handelnden Person; nur die genannten Felder. Das Profilbild (JPG, PNG oder WebP bis 5 MB) geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data. Recht in der Organisation: Start ansehen, auch für Gastzugänge; der Befehl ändert nur Eigenes der handelnden Person. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.profile.update/v1.json`](../mandari/hub/contracts/schemas/work.profile.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `first_name` | nein, Inhalt | Zeichenkette (höchstens 150 Zeichen) | Vorname der Person. |
| `last_name` | nein, Inhalt | Zeichenkette (höchstens 150 Zeichen) | Nachname der Person. |
| `phone` | nein, Inhalt | Zeichenkette (höchstens 50 Zeichen) | Telefonnummer der Person. |
| `avatar` | nein, Inhalt | Objekt | Name, Größe und SHA-256 des neuen Profilbilds. |
| `avatar.name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung. |
| `avatar.size` | ja | Ganzzahl (0 bis 1073741824) | Größe in Byte; die Grenze für die Datei prüft der Befehl wie die Seite. |
| `avatar.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei, hexadezimal und klein geschrieben. |

Beispiel 1:

```json
{
  "first_name": "Mia",
  "last_name": "Muster"
}
```

### work.profile.update_expertise v1

**Eigene Fachgebiete festlegen.** Ersetzt die Fachgebiete der handelnden Person aus dem Themenkatalog der Organisation; Themen anderer Organisationen fallen weg. Die Quittung nennt ihre Zahl (count). Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.profile.update_expertise/v1.json`](../mandari/hub/contracts/schemas/work.profile.update_expertise/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `topics` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der Themen. |

Beispiel 1:

```json
{
  "topics": [
    "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
  ]
}
```

### work.profile.update_visibility v1

**Sichtbarkeit im Team ändern.** Ändert Kurzvorstellung, Sichtbarkeit von E-Mail und Telefon im Teamverzeichnis und den bevorzugten Kontaktweg der handelnden Person; nur die genannten Felder. Recht in der Organisation: Start ansehen; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.profile.update_visibility/v1.json`](../mandari/hub/contracts/schemas/work.profile.update_visibility/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `bio` | nein, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Kurze Vorstellung im Teamverzeichnis. |
| `show_email` | nein | Wahrheitswert | Die E-Mail-Adresse erscheint im Teamverzeichnis. |
| `show_phone` | nein | Wahrheitswert | Die Telefonnummer erscheint im Teamverzeichnis. |
| `preferred_contact` | nein | Code: `email`, `phone`, `signal` | Wie die Person am liebsten erreicht wird. |
| `contact_signal` | nein, Inhalt | Zeichenkette (höchstens 100 Zeichen) | Kontakt über Signal. |

Beispiel 1:

```json
{
  "show_email": true,
  "show_phone": false,
  "preferred_contact": "email"
}
```

### work.public_api_access.regenerate_token v1

**Token der Fraktions-API erneuern.** Erzeugt ein neues Token der öffentlichen API; bisherige Adressen gelten sofort nicht mehr. Die neue Adresse zeigt die Seite, die Quittung nennt das Token nicht. Recht in der Organisation: Fraktionssitzungen verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.public_api_access.regenerate_token/v1.json`](../mandari/hub/contracts/schemas/work.public_api_access.regenerate_token/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### work.public_api_access.update v1

**Öffentliche Fraktions-API einstellen.** Schaltet die öffentliche API der Fraktion an oder aus und legt Zeitfenster, Inhaltsumfang, CORS-Ursprünge und Cache-Dauer fest; nur die genannten Felder. Die Quittung nennt unter is_enabled, ob die API danach aktiv ist. Recht in der Organisation: Fraktionssitzungen verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.public_api_access.update/v1.json`](../mandari/hub/contracts/schemas/work.public_api_access.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `is_enabled` | nein | Wahrheitswert | Die öffentliche API liefert Daten. |
| `show_location` | nein | Wahrheitswert | Termine nennen den Ort. |
| `show_agenda` | nein | Wahrheitswert | Termine nennen die öffentliche Tagesordnung. |
| `past_days` | nein | Ganzzahl (0 bis 3650) | Wie weit zurück Sitzungen erscheinen. |
| `future_days` | nein | Ganzzahl (1 bis 3650) | Wie weit voraus Termine erscheinen. |
| `cache_seconds` | nein | Ganzzahl (0 bis 86400) | Cache-Control max-age der Antworten. |
| `allowed_origins` | nein | Zeichenkette (höchstens 5000 Zeichen) | Ursprünge mit http oder https, getrennt durch Komma oder Zeilenumbruch; andere fallen weg. |

Beispiel 1:

```json
{
  "is_enabled": true,
  "past_days": 30,
  "future_days": 90,
  "allowed_origins": "https://fraktion.example.org"
}
```

### work.push_device.register v1

**Gerät für Push-Mitteilungen einrichten.** Richtet einen Browser oder die installierte App für Push-Mitteilungen ein oder erneuert das Abonnement (PushSubscription nach W3C Push API). Das Gerät gilt für alle Organisationen der Person und hängt an der genannten Anmeldung: Endet sie, kommen keine Mitteilungen mehr. Zulässig sind nur die Pushdienste der Browserhersteller (422). Adresse und Schlüssel sind verschlüsselt gespeichert, die Quittung nennt sie nie. Nur die Person selbst, nicht eine Anwendung mit Access-Token (403). Recht in der Organisation: aktive Mitgliedschaft, auch als Gast; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.push_device.register/v1.json`](../mandari/hub/contracts/schemas/work.push_device.register/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `session` | ja | Zeichenkette (uuid) | Kennung der laufenden Anmeldung auf diesem Gerät. |
| `endpoint` | ja, Inhalt | Zeichenkette (höchstens 1000 Zeichen) | Adresse des Abonnements beim Pushdienst (endpoint), https; liegt verschlüsselt. |
| `p256dh` | ja | Zeichenkette (Muster `^[A-Za-z0-9_=-]{80,100}$`) | Öffentlicher Schlüssel des Browsers (keys.p256dh), Base64url. |
| `auth` | ja | Zeichenkette (Muster `^[A-Za-z0-9_=-]{20,30}$`) | Geheimnis des Abonnements (keys.auth), Base64url. |
| `name` | nein, Inhalt | Zeichenkette (höchstens 120 Zeichen) | Bezeichnung des Geräts in der Liste. |
| `show_content` | nein | Wahrheitswert | Titel und Text der Benachrichtigung auch auf dem Sperrbildschirm zeigen; sonst nur ihre Art und die Organisation. |

Beispiel 1:

```json
{
  "session": "0b9f2c3a-6d1e-4c57-9a55-1f0f6f2f8a10",
  "endpoint": "https://updates.push.services.mozilla.com/wpush/v2/beispiel",
  "p256dh": "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
  "auth": "BTBZMqHH6r4Tts7J_aSIgg",
  "name": "Firefox auf Windows PC",
  "show_content": false
}
```

### work.push_device.remove v1

**Gerät für Push-Mitteilungen entfernen.** Beendet die Push-Mitteilungen auf einem eigenen Gerät. Geräte anderer sind 404. Nur die Person selbst, nicht eine Anwendung mit Access-Token (403). Recht in der Organisation: aktive Mitgliedschaft, auch als Gast; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.push_device.remove/v1.json`](../mandari/hub/contracts/schemas/work.push_device.remove/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Geräts. |

Beispiel 1:

```json
{
  "device": "0b9f2c3a-6d1e-4c57-9a55-1f0f6f2f8a10"
}
```

### work.push_device.test v1

**Probemitteilung schicken.** Schickt eine Probemitteilung an ein eigenes Gerät. Geräte anderer sind 404. Nur die Person selbst, nicht eine Anwendung mit Access-Token (403). Recht in der Organisation: aktive Mitgliedschaft, auch als Gast; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.push_device.test/v1.json`](../mandari/hub/contracts/schemas/work.push_device.test/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Geräts. |

Beispiel 1:

```json
{
  "device": "0b9f2c3a-6d1e-4c57-9a55-1f0f6f2f8a10"
}
```

### work.push_device.update v1

**Gerät für Push-Mitteilungen ändern.** Legt fest, ob die Mitteilungen auf einem eigenen Gerät Titel und Text zeigen. Geräte anderer sind 404. Nur die Person selbst, nicht eine Anwendung mit Access-Token (403). Recht in der Organisation: aktive Mitgliedschaft, auch als Gast; der Befehl ändert nur Eigenes der handelnden Person. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: personenbezogen
- Schema: [`work.push_device.update/v1.json`](../mandari/hub/contracts/schemas/work.push_device.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `device` | ja | Zeichenkette (uuid) | Kennung des Geräts. |
| `show_content` | ja | Wahrheitswert | Titel und Text der Benachrichtigung auch auf dem Sperrbildschirm zeigen; sonst nur ihre Art und die Organisation. |

Beispiel 1:

```json
{
  "device": "0b9f2c3a-6d1e-4c57-9a55-1f0f6f2f8a10",
  "show_content": true
}
```

### work.revision.restore v1

**Frühere Fassung wiederherstellen.** Stellt den Text einer früheren Fassung eines Dokuments der Fraktion in Work (eigener mandari-Typ, kein OParl-Paper) wieder her. Der bisherige Text bleibt als Fassung erhalten, die Wiederherstellung steht als eigene Fassung; offene Editoren laden neu. Nötig sind Verwaltungsrecht am Dokument (Autorin oder Recht alle Anträge bearbeiten) und die Stufe Bearbeiten im Editor (mit Status-Sperre). Recht in der Organisation: Dokumente bearbeiten. Die Quittung nennt die neue Fassung (version). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.revision.restore/v1.json`](../mandari/hub/contracts/schemas/work.revision.restore/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments (Dokument der Fraktion, eigener mandari-Typ, kein OParl-Paper). |
| `revision` | ja | Zeichenkette (uuid) | Kennung der früheren Fassung des Dokuments. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "revision": "8d2e4f60-1a3b-4c5d-9e7f-0a1b2c3d4e5f"
}
```

### work.risreassignment.revert v1

**Übernahme aus dem Ratsinformationssystem zurücknehmen.** Veröffentlicht ein Ratsinformationssystem eine Sitzung, einen Tagesordnungspunkt, eine Vorlage oder eine Datei unter neuer Kennung, hängt Work die Daten der Organisation an den Nachfolger um und hält das als Übernahme fest. Dieser Befehl nimmt eine Übernahme der Organisation zurück: Die Datensätze kommen an das frühere Objekt und bleiben dort. Bei einer Sitzung gehören die Tagesordnungspunkte dazu, die mit ihr umzogen. Recht in der Organisation: Organisationseinstellungen bearbeiten. Die Quittung nennt die Kennung der Übernahme, die Zahl der zurückgenommenen Datensätze und der Einträge, die an einer Eindeutigkeit hängen bleiben. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.risreassignment.revert/v1.json`](../mandari/hub/contracts/schemas/work.risreassignment.revert/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `reassignment` | ja | Zeichenkette (uuid) | Kennung der Übernahme, wie sie die Seite der Sitzung nennt. |

Beispiel 1:

```json
{
  "reassignment": "5b2f0c1e-8d3a-4f6b-9e7c-2a1d0f3e4b5c"
}
```

### work.role.create v1

**Rolle anlegen.** Legt eine Rolle der Organisation mit Rechten an. Keine Rechteausweitung: Administrator-Rollen nur durch Administratoren, sonst nur Rechte, die die Person selbst hat. Name fehlt oder schon vergeben, Regel verletzt: 422 unzulaessig mit dem Satz der Seite. Recht in der Organisation: Rollen verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.role.create/v1.json`](../mandari/hub/contracts/schemas/work.role.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 100 Zeichen) | Name der Rolle, je Organisation eindeutig. |
| `description` | nein | Zeichenkette (höchstens 2000 Zeichen) | Wofür die Rolle gedacht ist. |
| `color` | nein | Zeichenkette (höchstens 20 Zeichen) | Farbe als Hexwert, etwa #6b7280; ein ungültiger Wert behält die bisherige Farbe. |
| `priority` | nein | Ganzzahl (0 bis 100) | Reihenfolge der Rollen, 0 bis 100; bei Systemrollen unverändert. |
| `is_admin` | nein | Wahrheitswert | Administrator-Vollmacht (alle Rechte außer dem Stimmrecht); nur Administratoren. |
| `require_2fa` | nein | Wahrheitswert | Mitglieder mit dieser Rolle melden sich nur mit zweitem Faktor an. |
| `permissions` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Codes der Rechte, etwa motions.view, members.invite; ersetzt die bisherigen ganz. Administrator-Rollen haben keine eigenen Rechte. |

Beispiel 1:

```json
{
  "name": "Pressesprecher",
  "description": "Pressearbeit der Fraktion",
  "color": "#2563eb",
  "priority": 40,
  "is_admin": false,
  "require_2fa": true,
  "permissions": [
    "motions.view",
    "motions.create"
  ]
}
```

### work.role.delete v1

**Rolle löschen.** Löscht eine Rolle. Systemrollen und Rollen, die noch Mitgliedern zugewiesen sind, bleiben (422 unzulaessig). Recht in der Organisation: Rollen verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.role.delete/v1.json`](../mandari/hub/contracts/schemas/work.role.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `role` | ja | Zeichenkette (uuid) | Kennung der Rolle. |

Beispiel 1:

```json
{
  "role": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.role.reset_to_default v1

**Rolle auf den Standard zurücksetzen.** Setzt eine Standardrolle auf ihre Definition zurück (Rechte-Invariante wie beim Ändern). Rollen ohne Standard-Definition: 422 unzulaessig. Recht in der Organisation: Rollen verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.role.reset_to_default/v1.json`](../mandari/hub/contracts/schemas/work.role.reset_to_default/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `role` | ja | Zeichenkette (uuid) | Kennung der Rolle. |

Beispiel 1:

```json
{
  "role": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.role.restore_defaults v1

**Fehlende Standardrollen anlegen.** Legt die Standardrollen an, die der Organisation fehlen; bestehende, auch angepasste, bleiben unverändert. data.roles nennt die Kennungen der neuen Rollen. Recht in der Organisation: Rollen verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.role.restore_defaults/v1.json`](../mandari/hub/contracts/schemas/work.role.restore_defaults/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `only_missing` | ja | Konstante `true` | Nur fehlende Standardrollen anlegen, bestehende bleiben unverändert; immer true. |

Beispiel 1:

```json
{
  "only_missing": true
}
```

### work.role.update v1

**Rolle ändern.** Ändert eine Rolle; nur die genannten Felder, permissions ersetzt die Rechte ganz. Bei Systemrollen bleiben Administrator-Vollmacht und Priorität. Die eigene Rolle und Administrator-Rollen ändern nur Administratoren; mindestens ein Administrator bleibt (422 unzulaessig). Recht in der Organisation: Rollen verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.role.update/v1.json`](../mandari/hub/contracts/schemas/work.role.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `role` | ja | Zeichenkette (uuid) | Kennung der Rolle. |
| `name` | nein | Zeichenkette (höchstens 100 Zeichen) | Name der Rolle, je Organisation eindeutig. |
| `description` | nein | Zeichenkette (höchstens 2000 Zeichen) | Wofür die Rolle gedacht ist. |
| `color` | nein | Zeichenkette (höchstens 20 Zeichen) | Farbe als Hexwert, etwa #6b7280; ein ungültiger Wert behält die bisherige Farbe. |
| `priority` | nein | Ganzzahl (0 bis 100) | Reihenfolge der Rollen, 0 bis 100; bei Systemrollen unverändert. |
| `is_admin` | nein | Wahrheitswert | Administrator-Vollmacht (alle Rechte außer dem Stimmrecht); nur Administratoren. |
| `require_2fa` | nein | Wahrheitswert | Mitglieder mit dieser Rolle melden sich nur mit zweitem Faktor an. |
| `permissions` | nein | Liste aus Zeichenkette (Muster `^[a-z][a-z0-9_]{0,31}[.][a-z][a-z0-9_]{0,31}$`, höchstens 65 Zeichen) (0 bis 200 Einträge) | Codes der Rechte, etwa motions.view, members.invite; ersetzt die bisherigen ganz. Administrator-Rollen haben keine eigenen Rechte. |

Beispiel 1:

```json
{
  "role": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "name": "Pressestelle",
  "permissions": [
    "motions.view"
  ]
}
```

### work.share.delete v1

**Freigabe entziehen.** Entzieht eine Freigabe eines Dokuments. Nötig ist das Recht zum Teilen am Dokument oder, bei persönlichen Freigaben an Gäste, die Gast-Verwaltung. Recht in der Organisation: Dokumente teilen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.share.delete/v1.json`](../mandari/hub/contracts/schemas/work.share.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `share` | ja | Zeichenkette (uuid) | Kennung der Freigabe. |

Beispiel 1:

```json
{
  "share": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.share.update v1

**Freigabe ändern.** Schaltet „Herunterladen erlauben“ einer persönlichen Freigabe an oder ab. Rechte wie beim Entziehen. Recht in der Organisation: Dokumente teilen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.share.update/v1.json`](../mandari/hub/contracts/schemas/work.share.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `share` | ja | Zeichenkette (uuid) | Kennung der persönlichen Freigabe. |
| `allow_download` | ja | Wahrheitswert | Exportieren und Anhänge laden erlauben. |

Beispiel 1:

```json
{
  "share": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "allow_download": false
}
```

### work.submission_connection.connect v1

**Mit der Verwaltung verbinden.** Prüft den Einreichungs-Token, den die Verwaltung in mandari Session ausgestellt hat, und verbindet die Organisation mit ihr (oder stellt auf die neue Verwaltung um). Arbeitet die Verwaltung in einer anderen mandari-Installation, nennt address deren Adresse (https, kein internes Netz): Dann prüft Work Adresse und Token dort und legt den Token mit dem Schlüssel der Organisation verschlüsselt ab, weil er bei jedem Aufruf mitgeht. Sonst ist nur der Hash des Tokens gespeichert. Die Quittung nennt die Kennung der Verbindung und der Verwaltung (tenant, wie tenant_ref bei einer anderen Installation). Recht in der Organisation: Fraktionssitzungen verwalten. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.submission_connection.connect/v1.json`](../mandari/hub/contracts/schemas/work.submission_connection.connect/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `token` | ja | Zeichenkette (höchstens 256 Zeichen) | Einreichungs-Token der Verwaltung, 64 Zeichen. |
| `address` | nein | Zeichenkette (höchstens 300 Zeichen) | Nur wenn die Verwaltung eine andere mandari-Installation nutzt: deren Adresse, z. B. https://ris.stadt.example (Issue #542). |

Beispiel 1:

```json
{
  "token": "4f8c2a9e1b7d3f6a0c5e8b2d9f1a4c7e3b6d0f9a2c5e8b1d4f7a0c3e6b9d2f5a"
}
```

Beispiel 2:

```json
{
  "token": "4f8c2a9e1b7d3f6a0c5e8b2d9f1a4c7e3b6d0f9a2c5e8b1d4f7a0c3e6b9d2f5a",
  "address": "https://ris.musterstadt.example"
}
```

### work.submission_connection.disconnect v1

**Verbindung zur Verwaltung trennen.** Trennt die Verbindung zur Verwaltung; die Quittung nennt unter disconnected, ob eine bestand. Recht in der Organisation: Fraktionssitzungen verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.submission_connection.disconnect/v1.json`](../mandari/hub/contracts/schemas/work.submission_connection.disconnect/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### work.supplementary_document.add_link v1

**Verweis zu einem TOP ergänzen.** Ergänzt einen Verweis (http- oder https-Adresse, sonst 422) als Anlage zu einem TOP, auf Wunsch an einer Vorlage dieses TOPs und dann über Gremien geteilt. Eine Vorlage, die der TOP nicht berät, bleibt unbeachtet. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Anlage. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.supplementary_document.add_link/v1.json`](../mandari/hub/contracts/schemas/work.supplementary_document.add_link/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |
| `title` | ja, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Titel des Verweises. |
| `url` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | http- oder https-Adresse des Verweises. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 10000 Zeichen) | Beschreibung des Verweises. |
| `paper` | nein | Zeichenkette (uuid) | Kennung einer Vorlage, die der TOP berät. |
| `share_across_committees` | nein | Wahrheitswert | Die Anlage erscheint bei jedem TOP der Organisation zu dieser Vorlage. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "title": "Gutachten",
  "url": "https://www.example.org/gutachten.pdf"
}
```

### work.supplementary_document.delete v1

**Anlage zu einem TOP entfernen.** Entfernt eine selbst hinzugefügte Anlage (Verweis oder Datei samt Datei); fremde und unbekannte sind 404. Recht in der Organisation: Sitzungen vorbereiten. Die Quittung nennt die Kennung der Anlage. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.supplementary_document.delete/v1.json`](../mandari/hub/contracts/schemas/work.supplementary_document.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung der Anlage. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.supplementary_document.upload v1

**Datei zu einem TOP hochladen.** Hängt eine Datei (Dokumente bis 50 MB) als Anlage an einen TOP, auf Wunsch an einer Vorlage dieses TOPs und dann über Gremien geteilt. Die Datei geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ohne Datei 422 am Feld file. Ohne Titel gilt der Dateiname. Recht in der Organisation: Sitzungen vorbereiten. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Anlage. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.supplementary_document.upload/v1.json`](../mandari/hub/contracts/schemas/work.supplementary_document.upload/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |
| `file` | ja, Inhalt | Objekt | Name, Größe und SHA-256 der Datei. |
| `file.name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung. |
| `file.size` | ja | Ganzzahl (0 bis 1073741824) | Größe in Byte; die Grenze für die Datei prüft der Befehl wie die Seite. |
| `file.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei, hexadezimal und klein geschrieben. |
| `title` | nein, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Titel der Anlage; ohne Angabe der Dateiname. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 10000 Zeichen) | Beschreibung der Anlage. |
| `paper` | nein | Zeichenkette (uuid) | Kennung einer Vorlage, die der TOP berät. |
| `share_across_committees` | nein | Wahrheitswert | Die Anlage erscheint bei jedem TOP der Organisation zu dieser Vorlage. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "file": {
    "name": "gutachten.pdf",
    "size": 48213,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
  }
}
```

### work.support_ticket.close v1

**Support-Ticket schließen.** Schließt ein Support-Ticket. Recht in der Organisation: Support anzeigen; nur wer das Ticket erstellt hat oder den Support der Organisation verwaltet. Ein Ticket, das die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.support_ticket.close/v1.json`](../mandari/hub/contracts/schemas/work.support_ticket.close/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `support_ticket` | ja | Zeichenkette (uuid) | Kennung des Support-Tickets. |

Beispiel 1:

```json
{
  "support_ticket": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.support_ticket.create v1

**Support-Ticket anlegen.** Legt ein Support-Ticket an; Betreff und Beschreibung sind Pflicht (sonst 422 unzulaessig), die Beschreibung liegt verschlüsselt. Anlagen (Dokumente bis 10 MB) gehen als Anlagen des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ungeeignete fallen weg. Recht in der Organisation: Support-Tickets erstellen. Die Quittung nennt die Kennung des Tickets. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.support_ticket.create/v1.json`](../mandari/hub/contracts/schemas/work.support_ticket.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `subject` | ja, Inhalt | Zeichenkette (höchstens 500 Zeichen) | Betreff des Tickets. |
| `description` | ja, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Beschreibung des Anliegens. |
| `category` | nein | Code: `bug`, `feature`, `question`, `account`, `other` | Art des Anliegens; ohne Angabe Frage. |
| `priority` | nein | Code: `low`, `normal`, `high`, `urgent` | Dringlichkeit; ohne Angabe normal. |
| `attachments` | nein, Inhalt | Liste aus Objekt (0 bis 5 Einträge) | Name, Größe und SHA-256 je Anlage, höchstens fünf. |
| `attachments[].name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung. |
| `attachments[].size` | ja | Ganzzahl (0 bis 1073741824) | Größe in Byte; die Grenze für die Datei prüft der Befehl wie die Seite. |
| `attachments[].sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei, hexadezimal und klein geschrieben. |

Beispiel 1:

```json
{
  "subject": "Export bricht ab",
  "description": "Beim Export als PDF erscheint ein Fehler.",
  "category": "bug"
}
```

### work.support_ticket.reopen v1

**Support-Ticket wieder öffnen.** Öffnet ein gelöstes, geschlossenes oder zurückgestelltes Ticket wieder; bei einem offenen ändert sich nichts. Recht in der Organisation: Support anzeigen; nur wer das Ticket erstellt hat oder den Support der Organisation verwaltet. Ein Ticket, das die Person nicht sieht, ist 404. Die Quittung sagt unter reopened, ob es wieder geöffnet wurde. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.support_ticket.reopen/v1.json`](../mandari/hub/contracts/schemas/work.support_ticket.reopen/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `support_ticket` | ja | Zeichenkette (uuid) | Kennung des Support-Tickets. |

Beispiel 1:

```json
{
  "support_ticket": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.support_ticket.reply v1

**Auf ein Support-Ticket antworten.** Schreibt eine Nachricht zum Ticket (Pflicht, sonst 422 unzulaessig, verschlüsselt); ein wartendes, zurückgestelltes oder gelöstes Ticket ist danach wieder offen. Anlagen (Dokumente bis 10 MB) gehen als Anlagen des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ungeeignete fallen weg. Recht in der Organisation: Support anzeigen; nur wer das Ticket erstellt hat oder den Support der Organisation verwaltet. Ein Ticket, das die Person nicht sieht, ist 404. Die Quittung nennt unter message die Kennung der Nachricht. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.support_ticket.reply/v1.json`](../mandari/hub/contracts/schemas/work.support_ticket.reply/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `support_ticket` | ja | Zeichenkette (uuid) | Kennung des Support-Tickets. |
| `content` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text der Nachricht. |
| `attachments` | nein, Inhalt | Liste aus Objekt (0 bis 3 Einträge) | Name, Größe und SHA-256 je Anlage, höchstens drei. |
| `attachments[].name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung. |
| `attachments[].size` | ja | Ganzzahl (0 bis 1073741824) | Größe in Byte; die Grenze für die Datei prüft der Befehl wie die Seite. |
| `attachments[].sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei, hexadezimal und klein geschrieben. |

Beispiel 1:

```json
{
  "support_ticket": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "content": "Der Fehler tritt nur bei langen Dokumenten auf."
}
```

### work.task.add_encrypted_comment v1

**Aufgabe verschlüsselt kommentieren.** Kommentiert eine Aufgabe Ende-zu-Ende verschlüsselt: Megolm-Chiffrat aus dem Browser, die Kennung des Kommentars erzeugt der Browser und verschlüsselt sie mit. Beteiligte werden ohne Text benachrichtigt. Recht in der Organisation: Aufgaben anzeigen, dazu Zugriff auf die Aufgabe; die Organisation muss die Ende-zu-Ende-Verschlüsselung eingeschaltet haben, sonst 409. Nur von der Person selbst (403 für Anwendungen). Die Quittung nennt unter comment die Kennung. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.add_encrypted_comment/v1.json`](../mandari/hub/contracts/schemas/work.task.add_encrypted_comment/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `comment` | ja | Zeichenkette (uuid) | Kennung des neuen Kommentars, im Browser erzeugt. |
| `ciphertext` | ja, Inhalt | Zeichenkette (höchstens 65536 Zeichen) | JSON-Text mit algorithm (m.megolm.v1.aes-sha2), ciphertext, session_id, sender_key und device_id. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "comment": "6d1e2f3a-4b5c-4d6e-8f70-81a2b3c4d5e6",
  "ciphertext": "{\"algorithm\":\"m.megolm.v1.aes-sha2\",\"ciphertext\":\"AwgAEnA\",\"session_id\":\"hOUL2nDj\",\"device_id\":\"ABCDEFGHIJ\"}"
}
```

### work.task.change_status v1

**Status einer Aufgabe ändern.** Wechselt die Spalte einer Aufgabe ohne neue Position und ohne Eintrag im Verlauf. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.change_status/v1.json`](../mandari/hub/contracts/schemas/work.task.change_status/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `status` | ja | Code: `todo`, `in_progress`, `done` | Neue Spalte. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "status": "done"
}
```

### work.task.comment v1

**Aufgabe kommentieren.** Kommentiert eine Aufgabe; Beteiligte werden benachrichtigt. Recht in der Organisation: Aufgaben anzeigen, dazu Zugriff auf die Aufgabe. Die Quittung nennt unter comment die Kennung des Kommentars. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.comment/v1.json`](../mandari/hub/contracts/schemas/work.task.comment/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 10000 Zeichen) | Text des Kommentars. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "content": "Entwurf liegt im Ordner der Fraktion."
}
```

### work.task.create v1

**Aufgabe anlegen.** Legt eine Aufgabe an, am Ende ihrer Spalte. Zuständige werden benachrichtigt. Recht in der Organisation: Aufgaben erstellen. Die Quittung nennt die Kennung der Aufgabe. Geprüft wird wie im Formular der Seite; Fehler kommen als 422 mit einem Satz je Feld (Pflichtangaben, Zeitraum, Auswahl). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.create/v1.json`](../mandari/hub/contracts/schemas/work.task.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel der Aufgabe; Pflichtangabe. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Beschreibung der Aufgabe. |
| `status` | nein | Code: `todo`, `in_progress`, `done` | Spalte auf dem Board; ohne Angabe zu erledigen. |
| `priority` | nein | Code: `urgent`, `high`, `medium`, `low` | Priorität; ohne Angabe mittel. |
| `due_date` | nein | Zeichenkette oder null (date) | Fälligkeit; null ohne Fälligkeit. |
| `assigned_to` | nein | Zeichenkette oder null (uuid) | Mitgliedschaft der zuständigen Person; ohne Angabe die anlegende Person. |
| `visibility` | nein | Code: `private`, `shared`, `organization` | Privat, geteilt oder für die Organisation; ohne Angabe privat. |
| `additional_assignees` | nein | Liste aus Zeichenkette (uuid) (0 bis 200 Einträge) | Mitgliedschaften weiterer Zuständiger neben der zuständigen Person; jede wird benachrichtigt. |
| `tags` | nein, Inhalt | Liste aus Zeichenkette (höchstens 100 Zeichen) (0 bis 50 Einträge) | Freie Schlagwörter der Aufgabe. |
| `related_motion` | nein | Zeichenkette (uuid) | Dokument, zu dem die Aufgabe gehört; nur ein Dokument, das die Person sieht, sonst ohne. |

Beispiel 1:

```json
{
  "title": "Haushaltsrede vorbereiten",
  "priority": "high",
  "due_date": "2026-12-10",
  "visibility": "organization"
}
```

Beispiel 2:

```json
{
  "title": "Rückfrage an die Verwaltung",
  "status": "in_progress"
}
```

### work.task.create_from_agenda_item v1

**Aufgabe aus einem TOP anlegen.** Legt eine Aufgabe zu einem TOP der Sitzungsvorbereitung an, verknüpft mit TOP und Sitzung und für die Organisation sichtbar. Zuständig ist ein aktives Mitglied der Organisation ohne Gastzugang, ohne Angabe die anlegende Person. Recht in der Organisation: Sitzungen vorbereiten und Aufgaben erstellen. Der TOP muss zu einer Sitzung einer Körperschaft der Organisation gehören (sonst 404). Die Quittung nennt die Kennung der Aufgabe. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: nichtoeffentlich
- Schema: [`work.task.create_from_agenda_item/v1.json`](../mandari/hub/contracts/schemas/work.task.create_from_agenda_item/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `agenda_item` | ja | Zeichenkette (uuid) | Kennung des Tagesordnungspunkts im RIS. |
| `title` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel der Aufgabe. |
| `assigned_to` | nein | Zeichenkette (uuid) | Mitgliedschaft der zuständigen Person. |
| `due_date` | nein | Zeichenkette (date) | Tag, an dem die Aufgabe fällig ist. |

Beispiel 1:

```json
{
  "agenda_item": "9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d",
  "title": "Rückfrage an die Verwaltung",
  "due_date": "2026-12-15"
}
```

### work.task.delete v1

**Aufgabe löschen.** Löscht eine Aufgabe mit Checkliste, Anhängen und Verlauf. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.delete/v1.json`](../mandari/hub/contracts/schemas/work.task.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.task.import v1

**Aufgaben aus einer Datei übernehmen.** Liest Aufgaben aus einer Datei (CSV, JSON, XML, auch Trello-Export, höchstens 5 MB und 1000 Zeilen). Zeilen mit bekannter Kennung ändern die Aufgabe, wenn die Person sie bearbeiten darf; ein Titel, den es schon gibt, ist ein Duplikat und fällt weg. Lässt sich die Datei nicht lesen, kommt 422 unzulaessig mit dem Grund. Recht in der Organisation: Aufgaben erstellen. Die Quittung nennt nur Zahlen (total, created, updated, skipped, failed). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.import/v1.json`](../mandari/hub/contracts/schemas/work.task.import/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `filename` | ja, Inhalt | Zeichenkette (höchstens 255 Zeichen) | Name der Datei mit Endung (.csv, .json, .xml); danach richtet sich das Format. |
| `content` | ja, Inhalt | Zeichenkette (höchstens 5242880 Zeichen) | Inhalt der Datei als Text (UTF-8). |

Beispiel 1:

```json
{
  "filename": "aufgaben.csv",
  "content": "Titel;Status\nHaushaltsrede vorbereiten;offen\n"
}
```

### work.task.import_from_protocol v1

**Aufgaben aus Protokolleinträgen übernehmen.** Legt zu Protokolleinträgen der Fraktionssitzungen (Art Aufgabe) je eine Aufgabe an. Schon übernommene, erledigte und für die Person nicht sichtbare Einträge fallen weg. Recht in der Organisation: Aufgaben erstellen. Die Quittung nennt unter created die Zahl der neuen Aufgaben. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.import_from_protocol/v1.json`](../mandari/hub/contracts/schemas/work.task.import_from_protocol/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `entries` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der Protokolleinträge. |

Beispiel 1:

```json
{
  "entries": [
    "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
    "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
  ]
}
```

### work.task.move v1

**Aufgabe verschieben.** Zieht eine Aufgabe auf dem Board in eine Spalte und an eine Position; beide Spalten ordnen sich lückenlos nach. Wechselt die Spalte, steht das im Verlauf. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.move/v1.json`](../mandari/hub/contracts/schemas/work.task.move/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `status` | ja | Code: `todo`, `in_progress`, `done` | Spalte, in die die Aufgabe kommt. |
| `position` | ja | Ganzzahl (0 bis 100000) | Position in der Spalte, von oben ab 0. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "status": "in_progress",
  "position": 0
}
```

### work.task.share v1

**Aufgabe teilen.** Legt die Sichtbarkeit einer Aufgabe fest; geteilt mit den genannten Mitgliedern (ohne Gastzugänge), sonst ohne Freigaben. Recht in der Organisation: Alle Aufgaben verwalten, dazu das Bearbeitungsrecht an der Aufgabe. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.share/v1.json`](../mandari/hub/contracts/schemas/work.task.share/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `visibility` | ja | Code: `private`, `shared`, `organization` | Privat, geteilt oder für die Organisation. |
| `share_with` | nein | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Mitgliedschaften, die die geteilte Aufgabe sehen. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "visibility": "shared",
  "share_with": [
    "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
  ]
}
```

Beispiel 2:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "visibility": "organization"
}
```

### work.task.toggle_completion v1

**Aufgabe erledigen oder wieder öffnen.** Hakt eine offene Aufgabe ab oder öffnet eine erledigte wieder, je nach jetzigem Stand. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Die Quittung nennt Status und Erledigung danach. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.toggle_completion/v1.json`](../mandari/hub/contracts/schemas/work.task.toggle_completion/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `reopen_status` | nein | Code: `todo`, `in_progress` | Spalte einer wieder geöffneten Aufgabe; ohne Angabe in Bearbeitung. |
| `record_activity` | nein | Wahrheitswert | Eintrag im Verlauf und Benachrichtigung bei Erledigung; ohne Angabe ja. Das Abhaken in der Sitzungsvorbereitung sendet nein. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

Beispiel 2:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "reopen_status": "todo",
  "record_activity": false
}
```

### work.task.toggle_label v1

**Label an einer Aufgabe umschalten.** Wählt ein Label der Organisation an der Aufgabe an oder ab, je nach jetzigem Stand. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Die Quittung sagt unter added, ob das Label danach an der Aufgabe ist. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.toggle_label/v1.json`](../mandari/hub/contracts/schemas/work.task.toggle_label/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `label` | ja | Zeichenkette (uuid) | Kennung des Labels der Organisation. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "label": "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f"
}
```

### work.task.update v1

**Aufgabe ändern.** Ändert eine Aufgabe wie das Panel; nur die genannten Felder ändern sich. Änderungen stehen im Verlauf der Aufgabe, neue Zuständige werden benachrichtigt. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Die Quittung nennt unter additional_assignees die gespeicherten weiteren Zuständigen, wenn der Inhalt sie nennt. Geprüft wird wie im Formular der Seite; Fehler kommen als 422 mit einem Satz je Feld (Pflichtangaben, Zeitraum, Auswahl). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task.update/v1.json`](../mandari/hub/contracts/schemas/work.task.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `title` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Titel der Aufgabe; Pflichtangabe. |
| `description` | nein, Inhalt | Zeichenkette (höchstens 2000 Zeichen) | Beschreibung der Aufgabe. |
| `status` | nein | Code: `todo`, `in_progress`, `done` | Spalte auf dem Board. |
| `priority` | nein | Code: `urgent`, `high`, `medium`, `low` | Priorität. |
| `due_date` | nein | Zeichenkette oder null (date) | Fälligkeit; null ohne Fälligkeit. |
| `assigned_to` | nein | Zeichenkette oder null (uuid) | Mitgliedschaft der zuständigen Person; null ohne Zuständige. |
| `visibility` | nein | Code: `private`, `shared`, `organization` | Privat, geteilt oder für die Organisation. |
| `additional_assignees` | nein | Liste aus Zeichenkette (uuid) (0 bis 200 Einträge) | Mitgliedschaften weiterer Zuständiger neben der zuständigen Person; jede wird benachrichtigt. Ohne Angabe bleiben sie, wie sie sind. |
| `additional_assignees_known` | nein | Liste aus Zeichenkette (uuid) (0 bis 200 Einträge) | Weitere Zuständige, wie das Panel sie zuletzt kannte. Mit dieser Angabe gilt nur der Unterschied: Wer inzwischen von anderen ergänzt wurde, bleibt. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Haushaltsrede vorbereiten",
  "due_date": null
}
```

Beispiel 2:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "priority": "urgent"
}
```

### work.task_attachment.create v1

**Anhang an eine Aufgabe hängen.** Hängt eine Datei an eine Aufgabe (Dokumente und Bilder bis 20 MB); die Datei geht als Anlage des Befehls mit, über die Schnittstelle als Teil attachment einer Anfrage mit multipart/form-data; ohne Datei 422 am Feld file. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Die Quittung nennt die Kennung des Anhangs. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task_attachment.create/v1.json`](../mandari/hub/contracts/schemas/work.task_attachment.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `file` | ja, Inhalt | Objekt | Name, Größe und SHA-256 der Datei. |
| `file.name` | ja | Zeichenkette (höchstens 255 Zeichen) | Dateiname mit Endung. |
| `file.size` | ja | Ganzzahl (0 bis 1073741824) | Größe in Byte; die Grenze für die Datei prüft der Befehl wie die Seite. |
| `file.sha256` | ja | Zeichenkette (Muster `^[0-9a-f]{64}$`) | SHA-256 der Datei, hexadezimal und klein geschrieben. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "file": {
    "name": "entwurf.pdf",
    "size": 48213,
    "sha256": "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
  }
}
```

### work.task_attachment.delete v1

**Anhang einer Aufgabe entfernen.** Entfernt einen Anhang samt Datei. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task_attachment.delete/v1.json`](../mandari/hub/contracts/schemas/work.task_attachment.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task_attachment` | ja | Zeichenkette (uuid) | Kennung des Anhangs. |

Beispiel 1:

```json
{
  "task_attachment": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.task_checklist_item.create v1

**Punkt der Checkliste anlegen.** Hängt einen Punkt an das Ende der Checkliste einer Aufgabe. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Die Quittung nennt die Kennung des Punkts. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task_checklist_item.create/v1.json`](../mandari/hub/contracts/schemas/work.task_checklist_item.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `title` | ja, Inhalt | Zeichenkette (höchstens 300 Zeichen) | Text des Punkts. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "title": "Zahlen beim Kämmerer erfragen"
}
```

### work.task_checklist_item.delete v1

**Punkt der Checkliste löschen.** Löscht einen Punkt der Checkliste. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task_checklist_item.delete/v1.json`](../mandari/hub/contracts/schemas/work.task_checklist_item.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task_checklist_item` | ja | Zeichenkette (uuid) | Kennung des Punkts der Checkliste. |

Beispiel 1:

```json
{
  "task_checklist_item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.task_checklist_item.reorder v1

**Checkliste ordnen.** Bringt die Punkte der Checkliste einer Aufgabe in die genannte Reihenfolge; Kennungen anderer Aufgaben bleiben ohne Wirkung. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task_checklist_item.reorder/v1.json`](../mandari/hub/contracts/schemas/work.task_checklist_item.reorder/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task` | ja | Zeichenkette (uuid) | Kennung der Aufgabe. |
| `order` | ja | Liste aus Zeichenkette (uuid) (0 bis 500 Einträge) | Kennungen der Punkte von oben nach unten. |

Beispiel 1:

```json
{
  "task": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "order": [
    "8d3f2a1b-6c4e-4f7a-9b2d-1e0c3a5b7d9f",
    "c1a2b3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
  ]
}
```

### work.task_checklist_item.toggle v1

**Punkt der Checkliste abhaken.** Hakt einen Punkt ab oder öffnet ihn wieder, je nach jetzigem Stand. Recht in der Organisation: Aufgaben anzeigen, dazu das Bearbeitungsrecht an der Aufgabe (erstellt, zuständig oder alle Aufgaben verwalten bei Aufgaben, die die Person sieht); eine Aufgabe, die die Person nicht sieht, ist 404. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task_checklist_item.toggle/v1.json`](../mandari/hub/contracts/schemas/work.task_checklist_item.toggle/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task_checklist_item` | ja | Zeichenkette (uuid) | Kennung des Punkts der Checkliste. |

Beispiel 1:

```json
{
  "task_checklist_item": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.task_label.create v1

**Label anlegen.** Legt ein Label für die Aufgaben der Organisation an; der Name ist in der Organisation eindeutig (sonst 422 unzulaessig). Recht in der Organisation: Alle Aufgaben verwalten. Die Quittung nennt die Kennung des Labels. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task_label.create/v1.json`](../mandari/hub/contracts/schemas/work.task_label.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja, Inhalt | Zeichenkette (höchstens 50 Zeichen) | Name des Labels. |
| `color` | nein | Code: `red`, `orange`, `amber`, `green`, `teal`, `blue`, `indigo`, `purple`, `pink`, `gray` | Farbe des Labels; ohne Angabe blau. |

Beispiel 1:

```json
{
  "name": "Haushalt",
  "color": "green"
}
```

### work.task_label.delete v1

**Label löschen.** Löscht ein Label der Organisation; an den Aufgaben fällt es weg. Recht in der Organisation: Alle Aufgaben verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.task_label.delete/v1.json`](../mandari/hub/contracts/schemas/work.task_label.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `task_label` | ja | Zeichenkette (uuid) | Kennung des Labels. |

Beispiel 1:

```json
{
  "task_label": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.template.create v1

**Vorlage anlegen.** Legt eine Vorlage für neue Dokumente an (vorausgefüllter Inhalt, Dokumenttyp, Briefkopf, Hinweise). Typ und Briefkopf nur aus der Organisation. Recht in der Organisation: Organisation bearbeiten. Die Quittung nennt die Vorlage. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.template.create/v1.json`](../mandari/hub/contracts/schemas/work.template.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 200 Zeichen) | Name der Vorlage. |
| `description` | nein | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung der Vorlage. |
| `document_type` | nein | Zeichenkette oder null (uuid) | Dokumenttyp der Organisation; null ohne Typ. |
| `letterhead` | nein | Zeichenkette oder null (uuid) | Briefkopf der Organisation; null ohne Briefkopf. |
| `content_template` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Vorausgefüllter Inhalt für neue Dokumente (HTML) mit Platzhaltern. |
| `structure_hints` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Hinweise für die KI-Unterstützung. |
| `signature_block` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text unter dem Dokument. |
| `is_shared_party` | nein | Wahrheitswert | Die Vorlage steht der ganzen Partei zur Verfügung. |
| `is_default` | nein | Wahrheitswert | Standard-Vorlage ihres Dokumenttyps; nimmt es der bisherigen. |
| `is_active` | nein | Wahrheitswert | Nur aktive Vorlagen erscheinen beim Anlegen. |

Beispiel 1:

```json
{
  "name": "Antrag an den Rat",
  "content_template": "<p>Der Rat möge beschließen:</p>",
  "is_active": true
}
```

### work.template.create_from_document v1

**Vorlage aus einem Dokument anlegen.** Legt eine Vorlage der Organisation aus einem Dokument an: Sein gespeicherter Text wird der vorausgefüllte Inhalt. Nutzt das Dokument ein dokumenteigenes Briefpapier (übernommenes PDF), wird es als Briefpapier der Organisation kopiert und mit der Vorlage verknüpft; Textzeilen darin, die nur zum Original gehören, lassen sich weglassen. Recht in der Organisation: Organisationseinstellungen bearbeiten, dazu Zugriff auf das Dokument. Die Quittung nennt die Kennung der Vorlage und gegebenenfalls des Briefpapiers. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.template.create_from_document/v1.json`](../mandari/hub/contracts/schemas/work.template.create_from_document/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `document` | ja | Zeichenkette (uuid) | Kennung des Dokuments, aus dem die Vorlage entsteht. |
| `name` | ja, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name, unter dem die Vorlage beim Anlegen eines Dokuments erscheint. |
| `letterhead_name` | nein, Inhalt | Zeichenkette (höchstens 200 Zeichen) | Name des kopierten Briefpapiers; ohne Angabe der Name der Vorlage. |
| `omit_letterhead_texts` | nein | Liste aus Zeichenkette (höchstens 500 Zeichen) (0 bis 50 Einträge) | Textzeilen des dokumenteigenen Briefpapiers, die in der Kopie fehlen sollen (etwa die Nummer des Antrags), genau wie der Editor sie nennt. |

Beispiel 1:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "name": "Koalitionsantrag",
  "letterhead_name": "Koalition Grüne · SPD · Volt",
  "omit_letterhead_texts": [
    "Antrag an den Rat Nr. A-R/0067/2026"
  ]
}
```

Beispiel 2:

```json
{
  "document": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "name": "Anfrage an die Verwaltung"
}
```

### work.template.delete v1

**Vorlage löschen.** Löscht eine Vorlage der Organisation; eine Vorlage, die Dokumente nutzen, bleibt (409). Recht in der Organisation: Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.template.delete/v1.json`](../mandari/hub/contracts/schemas/work.template.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `template` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |

Beispiel 1:

```json
{
  "template": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c"
}
```

### work.template.update v1

**Vorlage ändern.** Ändert eine Vorlage der Organisation; nur die genannten Felder ändern sich. Recht in der Organisation: Organisation bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.template.update/v1.json`](../mandari/hub/contracts/schemas/work.template.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `template` | ja | Zeichenkette (uuid) | Kennung der Vorlage. |
| `name` | nein | Zeichenkette (höchstens 200 Zeichen) | Name der Vorlage. |
| `description` | nein | Zeichenkette (höchstens 5000 Zeichen) | Beschreibung der Vorlage. |
| `document_type` | nein | Zeichenkette oder null (uuid) | Dokumenttyp der Organisation; null ohne Typ. |
| `letterhead` | nein | Zeichenkette oder null (uuid) | Briefkopf der Organisation; null ohne Briefkopf. |
| `content_template` | nein, Inhalt | Zeichenkette (höchstens 200000 Zeichen) | Vorausgefüllter Inhalt für neue Dokumente (HTML) mit Platzhaltern. |
| `structure_hints` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Hinweise für die KI-Unterstützung. |
| `signature_block` | nein, Inhalt | Zeichenkette (höchstens 20000 Zeichen) | Text unter dem Dokument. |
| `is_shared_party` | nein | Wahrheitswert | Die Vorlage steht der ganzen Partei zur Verfügung. |
| `is_default` | nein | Wahrheitswert | Standard-Vorlage ihres Dokumenttyps; nimmt es der bisherigen. |
| `is_active` | nein | Wahrheitswert | Nur aktive Vorlagen erscheinen beim Anlegen. |

Beispiel 1:

```json
{
  "template": "3f0c8a52-6b1d-4e2a-9c7f-1d2e3f4a5b6c",
  "name": "Antrag an den Rat",
  "is_default": true
}
```

### work.topic.create v1

**Thema anlegen.** Legt ein Thema am Ende des Themenkatalogs an; Themen ordnen Dokumente und stellen die Fachgebiete der Mitglieder. Name fehlt oder schon vergeben: 422 unzulaessig mit dem Satz der Seite. Recht in der Organisation: Organisationseinstellungen bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.topic.create/v1.json`](../mandari/hub/contracts/schemas/work.topic.create/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `name` | ja | Zeichenkette (höchstens 100 Zeichen) | Name des Themas, je Organisation eindeutig. |
| `color` | nein | Code: `red`, `orange`, `amber`, `green`, `teal`, `blue`, `indigo`, `purple`, `pink`, `gray` | Farbe des Themas. |

Beispiel 1:

```json
{
  "name": "Verkehr",
  "color": "green"
}
```

### work.topic.delete v1

**Thema löschen.** Löscht ein Thema; Dokumente und Fachgebiete verlieren nur die Zuordnung. Recht in der Organisation: Organisationseinstellungen bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.topic.delete/v1.json`](../mandari/hub/contracts/schemas/work.topic.delete/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `topic` | ja | Zeichenkette (uuid) | Kennung des Themas. |

Beispiel 1:

```json
{
  "topic": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e"
}
```

### work.topic.update v1

**Thema ändern.** Ändert Name, Farbe oder Sortierung eines Themas; nur die genannten Felder. Recht in der Organisation: Organisationseinstellungen bearbeiten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.topic.update/v1.json`](../mandari/hub/contracts/schemas/work.topic.update/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `topic` | ja | Zeichenkette (uuid) | Kennung des Themas. |
| `name` | nein | Zeichenkette (höchstens 100 Zeichen) | Name des Themas, je Organisation eindeutig. |
| `color` | nein | Code: `red`, `orange`, `amber`, `green`, `teal`, `blue`, `indigo`, `purple`, `pink`, `gray` | Farbe des Themas. |
| `sort_order` | nein | Ganzzahl (0 bis 100000) | Position im Katalog, aufsteigend. |

Beispiel 1:

```json
{
  "topic": "5b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e",
  "name": "Verkehr und Mobilität",
  "sort_order": 2
}
```

### work.trash.empty v1

**Papierkorb leeren.** Löscht alle Dokumente im Papierkorb endgültig, die die Person endgültig löschen darf; fremde bleiben. Recht in der Organisation: Dokumente bearbeiten. Die Quittung nennt die Zahl (count). Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.trash.empty/v1.json`](../mandari/hub/contracts/schemas/work.trash.empty/v1.json)

Keine Felder.

Beispiel 1:

```json
{}
```

### work.website.check v1

**Website-Verbindung prüfen.** Prüft die Verbindung zu einer Website mit dem gespeicherten Schlüssel und erneuert, was die Website dazu meldet (Name, Sprachen, Stufen je Bereich, Ablauf des Schlüssels). Inhalte der Website speichert mandari nicht. Recht in der Organisation: Website ansehen. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.website.check/v1.json`](../mandari/hub/contracts/schemas/work.website.check/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `website` | ja | Zeichenkette (uuid) | Kennung der verbundenen Website. |

Beispiel 1:

```json
{
  "website": "3f2b8c1e-7d4a-4c6b-9e1f-0a2b3c4d5e6f"
}
```

### work.website.connect v1

**Website verbinden.** Verbindet die Organisation mit ihrer Website (Website-API v2) oder ersetzt den Schlüssel einer verbundenen Website (website). Work prüft Domain (https, kein internes Netz) und Schlüssel bei der Website (GET /me); die Domain der Website muss zur angegebenen passen. Der Schlüssel liegt mit dem Schlüssel der Organisation verschlüsselt, die Quittung nennt ihn nie, nur die Kennung der Verbindung und die wirksame Stufe je Bereich (stufen). Nur die Person selbst, nicht eine Anwendung in ihrem Namen. Recht in der Organisation: Website-Verbindung verwalten. Fachliche Hindernisse kommen als 422 unzulaessig mit dem Satz, den die Oberfläche zeigt; ist die Website nicht erreichbar, 503. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.website.connect/v1.json`](../mandari/hub/contracts/schemas/work.website.connect/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `address` | nein | Zeichenkette (höchstens 300 Zeichen) | Domain der Website (fraktion.example) oder volle Adresse der Schnittstelle (https://fraktion.example/-/api/v2). Beim Ersetzen des Schlüssels (website) kann sie fehlen. |
| `key` | ja | Zeichenkette (höchstens 300 Zeichen) | Schlüssel aus der Verwaltung der Website (bei der Website-API v2 beginnt er mit vapi_). |
| `website` | nein | Zeichenkette (uuid) | Kennung einer verbundenen Website, deren Schlüssel ersetzt wird. |

Beispiel 1:

```json
{
  "address": "fraktion.example",
  "key": "vapi_AbCdEfGh_0123456789abcdefghijklmnopqrstuv"
}
```

Beispiel 2:

```json
{
  "website": "3f2b8c1e-7d4a-4c6b-9e1f-0a2b3c4d5e6f",
  "key": "vapi_IjKlMnOp_0123456789abcdefghijklmnopqrstuv"
}
```

### work.website.disconnect v1

**Website trennen.** Trennt die Verbindung zu einer Website: mandari vergisst Adressen und Schlüssel, auf der Website bleibt alles, wie es ist. Den Schlüssel widerruft man in der Verwaltung der Website. Nur die Person selbst. Recht in der Organisation: Website-Verbindung verwalten. Handler: apps.work.

- Art: Befehl
- Eigentümer: `apps.work`
- Sichtbarkeit: intern
- Schema: [`work.website.disconnect/v1.json`](../mandari/hub/contracts/schemas/work.website.disconnect/v1.json)

| Feld | Pflicht | Typ | Beschreibung |
|---|---|---|---|
| `website` | ja | Zeichenkette (uuid) | Kennung der verbundenen Website. |

Beispiel 1:

```json
{
  "website": "3f2b8c1e-7d4a-4c6b-9e1f-0a2b3c4d5e6f"
}
```
