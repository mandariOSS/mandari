# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# mandari-backup: restic + PostgreSQL-Client in der Hauptversion der Produktion
# =============================================================================
# Die Dumps entstehen mit derselben PostgreSQL-Hauptversion wie die Datenbank
# und lassen sich im Notfall mit deren eigenem pg_restore einspielen.
# Das Image dient zugleich als Wegwerf-Datenbank für den Wiederherstellungstest
# und bringt pg_basebackup und pg_receivewal für die Wiederherstellung auf einen
# Zeitpunkt mit (BACKUP_PITR, docs/BACKUP.md).
# =============================================================================
ARG POSTGRES_IMAGE=postgres:16-alpine

FROM restic/restic:0.20.0@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a AS restic

FROM ${POSTGRES_IMAGE}

# Bewusst ohne Versions-Pin: der SSH-Client soll Sicherheitsupdates beim Neubau erhalten.
# jq liest die Liste der Basissicherungen; GNU gzip entpackt ein angefangenes WAL-Segment
# bis zum letzten vollständigen Block (das gzip von busybox verwirft dessen Ende).
# hadolint ignore=DL3018
RUN apk add --no-cache openssh-client-default jq gzip

COPY --from=restic /usr/bin/restic /usr/local/bin/restic
COPY scripts/backup-entrypoint.sh /usr/local/bin/backup-entrypoint
COPY scripts/mandari-backup.sh /usr/local/bin/mandari-backup
RUN chmod 755 /usr/local/bin/backup-entrypoint /usr/local/bin/mandari-backup \
    && restic version && pg_dump --version && ssh -V \
    && pg_receivewal --version && jq --version && gzip --version | head -n 1

ENTRYPOINT ["/usr/local/bin/backup-entrypoint"]
CMD []
