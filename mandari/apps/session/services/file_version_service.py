# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fassungen von Anlagen und Speicherkonzept (Issue #226).

Speicherkonzept
- Jeder Dateiinhalt liegt je Mandant genau einmal im Speicher (``SessionFileBlob``, SHA-256).
  Hochladen, Ersetzen und Wiederherstellen suchen zuerst einen vorhandenen Inhalt und
  verweisen darauf, statt die Datei erneut abzulegen. Mandantenübergreifend wird bewusst
  nicht zusammengelegt: Mandanten bleiben auch im Speicher getrennt und einzeln löschbar.
- Die Anlage (``SessionFile.file``) zeigt auf den Speichernamen ihres aktuellen Inhalts, jede
  Fassung (``SessionFileVersion``) auf ihren Inhalt. Beim Ersetzen bleibt die bisherige
  Fassung samt Datei abrufbar.
- Anlagen aus der Zeit vor der Versionierung werden beim ersten Bedarf erfasst
  (``ensure_current_version``): Die Prüfsumme entsteht aus der gespeicherten Datei, gleiche
  Inhalte werden dabei zusammengeführt.

Verschlüsselung (Issue #1695, Entscheidung 4)
- Der Inhalt (``SessionFileBlob.file``) liegt verschlüsselt im Speicher, mit einem Datenschlüssel je Datei und unter
  einem Zufallsnamen. Anlage und Fassungen lesen über ihn (``SessionFile.file`` ist ein ``InhaltsverweisFeld``,
  ``apps/session/dateiverweis.py``). Die Prüfsumme gilt dem Klartext, dedupliziert wird wie bisher je Mandant.

Löschen
- Eine Anlage zu löschen entfernt sie samt ihrem Verlauf. Inhalte, die in einer Fassung der
  Vorlage stecken, bleiben dort erhalten; alles Übrige räumt ``collect_garbage`` nach dem
  Commit aus dem Speicher. Ein Inhalt verschwindet erst, wenn nichts mehr auf ihn verweist.
- Datenschutz-Löschung (``purge_content``): entfernt einen Inhalt endgültig aus dem Speicher,
  auch aus gesicherten Fassungen. Ausgenommen sind der aktuelle Inhalt einer Anlage (erst
  ersetzen oder löschen) und die beschlossene Fassung einer Vorlage (amtlicher Stand).
"""

from __future__ import annotations

import hashlib
import logging
from collections import Counter
from collections.abc import Iterable, Sequence, Set
from typing import IO, Any, cast

from django.core.files.base import File
from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, ProtectedError, RestrictedError
from django.utils import timezone

from apps.session import audit
from apps.session.models import (
    SessionFile,
    SessionFileBlob,
    SessionFileVersion,
    SessionPaper,
    SessionPaperVersionFile,
    SessionTenant,
    SessionUser,
)
from apps.session.services import file_service

logger = logging.getLogger(__name__)

_log_event = cast(Any, audit).log_event

_CHUNK = 1024 * 1024
#: Hinweis an Fassungen, die nachträglich erfasst wurden (Bestand vor der Versionierung)
NOTE_BACKFILLED = "Nachträglich erfasst"


class ContentLockedError(Exception):
    """Der Inhalt der Vorlage ist festgeschrieben; die Meldung ist für die Oberfläche formuliert."""


def ensure_content_unlocked(session_file: SessionFile) -> None:
    """
    Anlage einer Vorlage: Vorlage bis zum Ende der Transaktion sperren und die Festschreibung am gespeicherten
    Stand prüfen.

    Zwischen der Prüfung beim Laden und dem Speichern liegen Virenscan und Textauslese. Wird die Vorlage in
    dieser Zeit zur Freigabe vorgelegt oder freigegeben, gehörte die Anlage sonst nicht zum vorgelegten Stand.
    Die Zeilensperre hält den Statuswechsel zurück, bis die Anlage gespeichert ist; ein schon vollzogener
    Wechsel weist sie ab. Anlagen an Sitzung, TOP oder Antrag haben keine Vorlage und bleiben unberührt.

    Die Schreibwege der Oberfläche rufen die Prüfung in ihrer Transaktion auf, unmittelbar vor dem Speichern
    (und vor dem Ablegen eines neuen Inhalts, damit bei einer Ablehnung keine Datei im Speicher zurückbleibt).
    Das Speichern selbst (:func:`attach_upload`, :func:`replace_content`) prüft nicht; es dient auch Wegen ohne
    Vorlage, etwa den Anhängen eines Antrags.

    Raises:
        ContentLockedError: Der Inhalt der Vorlage ist festgeschrieben.
    """
    if not session_file.paper_id:
        return
    from apps.session.services import paper_version_service

    status = (
        SessionPaper.objects.select_for_update()
        .filter(pk=session_file.paper_id)
        .values_list("status", flat=True)
        .first()
    )
    if status in paper_version_service.CONTENT_LOCKED_STATUSES:
        raise ContentLockedError(paper_version_service.CONTENT_LOCKED_MESSAGE)


class PurgeRefusedError(Exception):
    """Datenschutz-Löschung nicht möglich (nutzerfreundliche Meldung)."""


# =============================================================================
# Prüfsummen und Speicher
# =============================================================================


def _sha256_of_upload(uploaded: Any) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    uploaded.seek(0)
    chunks = uploaded.chunks() if hasattr(uploaded, "chunks") else iter(lambda: uploaded.read(_CHUNK), b"")
    for chunk in chunks:
        chunk = chunk.encode("utf-8") if isinstance(chunk, str) else chunk
        digest.update(chunk)
        size += len(chunk)
    uploaded.seek(0)
    return digest.hexdigest(), size


def _sha256_of_handle(handle: IO[bytes]) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: handle.read(_CHUNK), b""):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _file_field() -> Any:
    return SessionFile._meta.get_field("file")


def _storage() -> Any:
    return _file_field().storage


def _store(blob: SessionFileBlob, uploaded: Any, name: str) -> None:
    """
    Upload verschlüsselt ablegen (unter ``session/files/<Jahr>/<Monat>/`` mit Zufallsnamen) und Speichername samt
    Datenschlüssel am Inhalt setzen; gespeichert wird der Inhalt vom Aufrufer.
    """
    uploaded.seek(0)
    blob.file.save(name or "anlage", uploaded, save=False)


def _exists(name: str) -> bool:
    try:
        return bool(name) and bool(_storage().exists(name))
    except (OSError, ValueError):
        return False


def _find_blob(tenant_id: Any, sha256: str) -> SessionFileBlob | None:
    return SessionFileBlob.objects.filter(tenant_id=tenant_id, sha256=sha256, purged_at__isnull=True).first()


def _blob_for_upload(
    tenant: SessionTenant, uploaded: Any, sha256: str, size: int, name: str | None = None
) -> SessionFileBlob:
    """Vorhandenen Inhalt wiederverwenden, sonst ablegen – keine Datei doppelt im Speicher."""
    name = name or getattr(uploaded, "name", None) or "anlage"
    blob = _find_blob(tenant.pk, sha256)
    if blob is not None and _exists(str(blob.file.name)):
        return blob
    if blob is not None:
        # Eintrag ohne Datei im Speicher (etwa nach einer Rücksicherung): mit dem neuen Upload heilen. Er bekommt einen
        # neuen Namen und Datenschlüssel; die Anlagen mit dem alten Namen ziehen mit.
        alt = str(blob.file.name or "")
        _store(blob, uploaded, name)
        blob.size = size
        with transaction.atomic():
            blob.save(update_fields=["file", "file_schluessel", "size"])
            _move_file_references(tenant.pk, alt, str(blob.file.name))
        return blob
    neu = SessionFileBlob(tenant=tenant, sha256=sha256, size=size)
    _store(neu, uploaded, name)
    try:
        with transaction.atomic():
            neu.save(force_insert=True)
            return neu
    except IntegrityError:
        # Denselben Inhalt hat gerade jemand anderes abgelegt: dessen Eintrag nutzen, eigene Kopie freigeben
        release_storage_names([str(neu.file.name)])
        return SessionFileBlob.objects.get(tenant=tenant, sha256=sha256, purged_at__isnull=True)


def store_content(tenant: SessionTenant, content: Any, name: str) -> SessionFileBlob:
    """
    Inhalt ablegen oder einen gleichen wiederverwenden (``SessionFile.file.save``, ``SessionFile(file=…)``); die
    Fassung erfasst ``ensure_current_version`` beim ersten Bedarf.
    """
    sha256, size = _sha256_of_upload(content)
    return _blob_for_upload(tenant, content, sha256, size, name)


def open_blob(blob: SessionFileBlob | None) -> File[Any] | None:
    """Inhalt zum Lesen öffnen; None, wenn gelöscht oder im Speicher nicht vorhanden."""
    if blob is None or not blob.is_available:
        return None
    try:
        # Über das Feld: entschlüsselt, abschnittsweise (apps/common/dateiverschluesselung.py)
        return cast("File[Any]", blob.file.lesen())  # type: ignore[attr-defined]
    except (OSError, ValueError):
        return None


def read_text(blob: SessionFileBlob, mime_type: str, name: str) -> str:
    """Text für die Suche aus einem gespeicherten Inhalt (best effort, wie beim Upload)."""
    if blob.size > file_service.TEXT_EXTRACTION_MAX_SIZE_MB * 1024 * 1024:
        return ""
    handle = open_blob(blob)
    if handle is None:
        return ""
    with handle:
        data = handle.read()
    return file_service.extract_text(data, mime_type, name)


# =============================================================================
# Fassungen einer Anlage
# =============================================================================


def _record(
    session_file: SessionFile,
    blob: SessionFileBlob,
    *,
    user: SessionUser | None,
    note: str = "",
    vorgaenger_nichtoeffentlich: bool | None = None,
    vorgaenger_vertraulich: bool = False,
) -> SessionFileVersion:
    return SessionFileVersion.objects.create(
        tenant_id=session_file.tenant_id,
        session_file=session_file,
        number=session_file.version,
        blob=blob,
        name=session_file.name,
        mime_type=session_file.mime_type,
        size=blob.size,
        note=note[:200],
        created_by=user,
        vorgaenger_nichtoeffentlich=vorgaenger_nichtoeffentlich,
        vorgaenger_vertraulich=vorgaenger_vertraulich,
    )


def attach_upload(
    session_file: SessionFile, uploaded: UploadedFile[bytes], *, user: SessionUser | None
) -> SessionFileVersion:
    """Neue Anlage mit ihrem ersten Inhalt speichern (Fassung ``session_file.version``)."""
    sha256, size = _sha256_of_upload(uploaded)
    with transaction.atomic():
        blob = _blob_for_upload(session_file.tenant, uploaded, sha256, size)
        session_file.file.name = str(blob.file.name)
        session_file.size = size
        session_file.save()
        return _record(session_file, blob, user=user)


def ensure_current_version(
    session_file: SessionFile, versions: Sequence[SessionFileVersion] | None = None
) -> SessionFileVersion | None:
    """
    Fassung zum aktuellen Inhalt der Anlage – bei Bedarf nachträglich erfasst.

    ``versions`` (neueste zuerst) spart die Abfrage, wenn sie schon geladen sind. Liefert None,
    wenn der Inhalt im Speicher nicht lesbar ist; die Anlage bleibt dann unverändert.
    """
    if versions is None:
        latest = session_file.versions.select_related("blob").order_by("-number").first()
    else:
        latest = versions[0] if versions else None
    name = str(session_file.file.name or "")
    if latest is not None and latest.number == session_file.version and str(latest.blob.file.name) == name:
        return latest
    if not name:
        return None
    try:
        # Über das Feld der Anlage: Klartext des Inhalts mit diesem Namen, sonst Altbestand im Klartext
        with session_file.file.lesen() as handle:  # type: ignore[attr-defined]
            sha256, size = _sha256_of_handle(handle)
    except (OSError, ValueError):
        logger.warning("Anlage %s: Inhalt im Speicher nicht lesbar – Fassung ohne Inhalt.", session_file.pk)
        return None

    with transaction.atomic():
        blob = _find_blob(session_file.tenant_id, sha256)
        if blob is None:
            try:
                with transaction.atomic():
                    blob = SessionFileBlob.objects.create(
                        tenant_id=session_file.tenant_id, sha256=sha256, size=size, file=name
                    )
            except IntegrityError:
                blob = SessionFileBlob.objects.get(tenant_id=session_file.tenant_id, sha256=sha256, purged_at=None)
        if str(blob.file.name) != name:
            if _exists(str(blob.file.name)):
                # Derselbe Inhalt liegt schon im Speicher: Anlage darauf umstellen, eigene Kopie freigeben
                SessionFile.objects.filter(pk=session_file.pk).update(file=blob.file.name)
                session_file.file.name = str(blob.file.name)
                release_storage_names([name])
            else:
                # Die Datei der Anlage ist Altbestand im Klartext (sonst gehörte sie zu einem Inhalt): ohne Datenschlüssel;
                # die übrigen Anlagen mit dem alten Namen des Inhalts ziehen mit
                alt = str(blob.file.name or "")
                blob.file.name = name
                blob.file_schluessel = None
                blob.save(update_fields=["file", "file_schluessel"])
                _move_file_references(session_file.tenant_id, alt, name)

        number = session_file.version if latest is None else max(session_file.version, latest.number + 1)
        if number != session_file.version:
            SessionFile.objects.filter(pk=session_file.pk).update(version=number)
            session_file.version = number
        return _record(session_file, blob, user=None, note=NOTE_BACKFILLED)


def _switch_content(
    session_file: SessionFile,
    blob: SessionFileBlob,
    *,
    user: SessionUser | None,
    name: str,
    mime_type: str,
    text_content: str,
    note: str = "",
) -> SessionFileVersion:
    latest = session_file.versions.order_by("-number").values_list("number", flat=True).first() or 0
    # Stand der abgelösten Fassung, bevor sich etwas ändert: Aus nichtöffentlicher Zeit bleibt sie dem NÖ-Recht
    # vorbehalten, auch wenn die Anlage oder ihr Elternobjekt später freigegeben wird (``nur_mit_noe``)
    vorgaenger_noe = file_service.is_non_public(session_file)
    vorgaenger_vertraulich = file_service.is_confidential(session_file)
    session_file.file.name = str(blob.file.name)
    session_file.name = name[:500]
    session_file.mime_type = mime_type[:100]
    session_file.size = blob.size
    session_file.text_content = text_content
    session_file.version = max(session_file.version, latest) + 1
    session_file.save()
    return _record(
        session_file,
        blob,
        user=user,
        note=note,
        vorgaenger_nichtoeffentlich=vorgaenger_noe,
        vorgaenger_vertraulich=vorgaenger_vertraulich,
    )


def replace_content(
    session_file: SessionFile,
    uploaded: UploadedFile[bytes],
    *,
    user: SessionUser | None,
    mime_type: str,
    text_content: str,
) -> SessionFileVersion | None:
    """
    Anlage durch eine neue Datei ersetzen: neue Fassung, die bisherige bleibt abrufbar.

    Liefert None, wenn die Datei dem aktuellen Inhalt gleicht – dann ändert sich nichts.
    """
    sha256, size = _sha256_of_upload(uploaded)
    with transaction.atomic():
        current = ensure_current_version(session_file)
        if current is not None and current.blob.sha256 == sha256 and current.blob.is_available:
            return None
        blob = _blob_for_upload(session_file.tenant, uploaded, sha256, size)
        return _switch_content(
            session_file,
            blob,
            user=user,
            name=uploaded.name or session_file.name,
            mime_type=mime_type,
            text_content=text_content,
        )


def restore_content(
    session_file: SessionFile,
    blob: SessionFileBlob,
    *,
    user: SessionUser | None,
    name: str,
    mime_type: str,
    note: str,
) -> SessionFileVersion | None:
    """Früheren Inhalt als neue Fassung der Anlage einsetzen (ohne Kopie); None, wenn schon aktuell."""
    with transaction.atomic():
        current = ensure_current_version(session_file)
        if current is not None and current.blob_id == blob.pk:
            if session_file.name != name:
                session_file.name = name[:500]
                session_file.save()
            return None
        return _switch_content(
            session_file,
            blob,
            user=user,
            name=name,
            mime_type=mime_type,
            text_content=read_text(blob, mime_type, name),
            note=note,
        )


def recreate_attachment(
    paper: SessionPaper,
    attachment_id: Any,
    blob: SessionFileBlob,
    *,
    user: SessionUser | None,
    name: str,
    mime_type: str,
    note: str,
    is_confidential: bool = False,
) -> SessionFile:
    """
    Gelöschte Anlage aus einer Fassung wieder anlegen – unter ihrer bisherigen Kennung, damit
    Vergleich und Audit-Log sie wiedererkennen. Sie kommt bewusst nichtöffentlich zurück:
    Wer sie gelöscht hatte, hatte womöglich einen Grund; die Freigabe entscheidet ein Mensch. War sie vertraulich
    (Issue #774), bleibt sie es und braucht einen neuen Kreis.
    """
    with transaction.atomic():
        session_file = SessionFile(
            id=attachment_id,
            tenant=paper.tenant,
            paper=paper,
            name=name[:500],
            file=str(blob.file.name),
            mime_type=mime_type[:100],
            size=blob.size,
            is_public=False,
            is_confidential=is_confidential,
            created_by=user,
            text_content=read_text(blob, mime_type, name),
        )
        session_file.save(force_insert=True)
        _record(session_file, blob, user=user, note=note)
    return session_file


def nur_mit_noe(session_file: SessionFile) -> set[int]:
    """
    Nummern abgelöster Fassungen, die nur mit NÖ-Sichtrecht abrufbar sind (``file_service.file_visible_as_non_public``).

    Abgelöst ist jede Fassung außer der neuesten. Ob die Anlage beim Ablösen nichtöffentlich war, vermerkt die jeweils
    nächste Fassung; ohne Vermerk (Fassungen aus der Zeit davor, nachträglich erfasster Bestand) vorsichtshalber ja.
    """
    zeilen = sorted(session_file.versions.values_list("number", "vorgaenger_nichtoeffentlich"))
    return {nummer for (nummer, _), (_, vermerk) in zip(zeilen, zeilen[1:], strict=False) if vermerk is not False}


def nur_im_kreis(session_file: SessionFile) -> set[int]:
    """
    Nummern abgelöster Fassungen aus vertraulicher Zeit (Issue #774): nur für den benannten Kreis der Anlage oder ihres
    Bezugsobjekts (``Kreis.anlage_benannt``), auch nach dem Aufheben der Stufe.
    """
    zeilen = sorted(session_file.versions.values_list("number", "vorgaenger_vertraulich"))
    return {nummer for (nummer, _), (_, vermerk) in zip(zeilen, zeilen[1:], strict=False) if vermerk}


def vorbehalten(permissions: Set[str], session_file: SessionFile) -> set[int]:
    """Nummern abgelöster Fassungen, die es für diese Rechte nicht gibt (:func:`nur_mit_noe`, :func:`nur_im_kreis`)."""
    from apps.session.rechte.pruefung import als_zugriff

    nummern: set[int] = set()
    if not file_service.file_visible_as_non_public(permissions, session_file):
        nummern |= nur_mit_noe(session_file)
    im_kreis = nur_im_kreis(session_file)
    if im_kreis and not als_zugriff(permissions).kreis.war_benannt(session_file):
        nummern |= im_kreis
    return nummern


def history(session_file: SessionFile) -> list[SessionFileVersion]:
    """Frühere Fassungen einer Anlage (ohne die aktuelle), neueste zuerst."""
    current_name = str(session_file.file.name or "")
    result = []
    for version in session_file.versions.select_related("blob", "created_by__user").order_by("-number"):
        if version.number == session_file.version and str(version.blob.file.name) == current_name:
            continue
        result.append(version)
    return result


# =============================================================================
# Aufräumen und Datenschutz-Löschung
# =============================================================================


def release_storage_names(names: Iterable[str]) -> None:
    """Speichernamen nach dem Commit löschen, sofern weder eine Anlage noch ein Inhalt darauf verweist."""
    pending = [name for name in names if name]
    if not pending:
        return

    def run() -> None:
        storage = _storage()
        for name in pending:
            if SessionFile.objects.filter(file=name).exists() or SessionFileBlob.objects.filter(file=name).exists():
                continue
            try:
                storage.delete(name)
            except OSError:
                logger.warning("Speichername %s konnte nicht gelöscht werden.", name)

    transaction.on_commit(run)


def _named_by_file(blob: SessionFileBlob) -> bool:
    """Nennt eine Anlage des Mandanten den Inhalt als aktuelle Datei (auch ohne Fassung, etwa über ``SessionFile(file=…)``)?"""
    return bool(blob.file) and SessionFile._base_manager.filter(tenant_id=blob.tenant_id, file=blob.file.name).exists()


def _move_file_references(tenant_id: Any, old: str, new: str) -> None:
    """Anlagen von einem Speichernamen auf einen anderen umstellen (der Inhalt hat einen neuen Namen bekommen)."""
    if old and old != new:
        SessionFile._base_manager.filter(tenant_id=tenant_id, file=old).update(file=new)
        release_storage_names([old])


def collect_garbage(blob_ids: Iterable[Any]) -> None:
    """
    Inhalte ohne Verweis (keine Anlagen-Fassung, keine Vorlagen-Fassung, keine Anlage mit diesem Speichernamen) nach
    dem Commit entfernen. Mit dem Inhalt geht sein Datenschlüssel: Solange eine Anlage ihn nennt, bleibt er.
    """
    pending = {blob_id for blob_id in blob_ids if blob_id}
    if not pending:
        return

    def run() -> None:
        for blob in SessionFileBlob.objects.filter(pk__in=pending):
            if blob.file_versions.exists() or blob.paper_version_files.exists() or _named_by_file(blob):
                continue
            try:
                with transaction.atomic():
                    blob.delete()  # Signal gibt den Speichernamen frei
            except (ProtectedError, RestrictedError):
                continue  # inzwischen wieder in Gebrauch

    transaction.on_commit(run)


def purge_blocker(blob: SessionFileBlob) -> str | None:
    """Grund, warum ein Inhalt nicht endgültig gelöscht werden darf; None, wenn es geht."""
    if blob.purged_at is not None:
        return "Der Inhalt ist bereits gelöscht."
    if blob.file and SessionFile.objects.filter(tenant_id=blob.tenant_id, file=blob.file.name).exists():
        return "Der Inhalt ist die aktuelle Datei einer Anlage – bitte die Anlage zuerst ersetzen oder löschen."
    if blob.paper_version_files.filter(version__is_resolved=True).exists():
        return "Der Inhalt gehört zur beschlossenen Fassung einer Vorlage und bleibt unverändert erhalten."
    return None


def purgeable_blob_ids(blobs: Iterable[SessionFileBlob | None]) -> set[Any]:
    """Inhalte, deren Datenschutz-Löschung zulässig ist – für die Anzeige; verbindlich prüft ``purge_blocker``."""
    candidates = {blob.pk: blob for blob in blobs if blob is not None and blob.purged_at is None}
    if not candidates:
        return set()
    names = {str(blob.file.name) for blob in candidates.values() if blob.file}
    in_use = set(SessionFile.objects.filter(file__in=names).values_list("file", flat=True))
    resolved = set(
        SessionPaperVersionFile.objects.filter(blob_id__in=candidates, version__is_resolved=True).values_list(
            "blob_id", flat=True
        )
    )
    return {pk for pk, blob in candidates.items() if str(blob.file.name) not in in_use and pk not in resolved}


def purge_content(blob: SessionFileBlob, *, user: SessionUser | None, reason: str) -> None:
    """
    Inhalt endgültig aus dem Speicher löschen (Datenschutz), auch aus gesicherten Fassungen.

    Prüfsumme und Größe bleiben als Nachweis; Fassungen zeigen „Inhalt gelöscht“. Der Grund steht
    im Audit-Log. Raises PurgeRefusedError, wenn ``purge_blocker`` einen Grund nennt.
    """
    reason = reason.strip()[:300]
    if not reason:
        raise PurgeRefusedError("Bitte einen Grund für die Löschung angeben.")
    with transaction.atomic():
        locked = SessionFileBlob.objects.select_for_update().get(pk=blob.pk)
        blocker = purge_blocker(locked)
        if blocker:
            raise PurgeRefusedError(blocker)
        # Mit dem Inhalt geht seine PDF-Fassung (Issue #1774)
        namen = [str(locked.file.name or ""), str(locked.pdf.name or "")]
        locked.purged_at = timezone.now()
        locked.purged_by = user
        locked.purge_reason = reason
        locked.file.name = ""
        locked.file_schluessel = None
        locked.pdf.name = ""
        locked.pdf_schluessel = None
        locked.pdf_size = 0
        locked.save(
            update_fields=[
                "purged_at",
                "purged_by",
                "purge_reason",
                "file",
                "file_schluessel",
                "pdf",
                "pdf_schluessel",
                "pdf_size",
            ]
        )
        _log_event(
            "delete",
            locked,
            user=user,
            changes={"inhalt": "endgültig gelöscht (Datenschutz)", "sha256": locked.sha256, "grund": reason},
        )
        release_storage_names(namen)


# =============================================================================
# Altbestand erfassen (dateien_verschluesseln, Issue #1695)
# =============================================================================


def unversioned_files() -> Any:
    """Anlagen, deren Datei zu keinem Inhalt gehört: Altbestand aus der Zeit vor der Versionierung, im Klartext."""
    inhalt = SessionFileBlob.objects.filter(
        tenant_id=OuterRef("tenant_id"), file=OuterRef("file"), purged_at__isnull=True
    )
    return SessionFile._base_manager.exclude(file="").exclude(file__isnull=True).exclude(Exists(inhalt))


def capture_unversioned(*, trocken: bool) -> Counter[str]:
    """
    Altbestand erfassen: je Anlage ohne Inhalt die aktuelle Fassung (``ensure_current_version``), damit ihre Datei
    zu einem Inhalt gehört und ``dateien_verschluesseln`` sie verschlüsselt. Zähler: ``ohne_inhalt``, ``erfasst``,
    ``nicht_lesbar`` (Datei fehlt im Speicher).
    """
    zaehler: Counter[str] = Counter()
    for pk in list(unversioned_files().order_by("pk").values_list("pk", flat=True)):
        zaehler["ohne_inhalt"] += 1
        if trocken:
            continue
        session_file = SessionFile._base_manager.select_related("tenant").filter(pk=pk).first()
        if session_file is None:
            continue
        zaehler["erfasst" if ensure_current_version(session_file) is not None else "nicht_lesbar"] += 1
    return zaehler
