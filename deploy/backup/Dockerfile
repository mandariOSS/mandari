# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# mandari-backup: restic + PostgreSQL-Client in der Hauptversion der Produktion
# =============================================================================
# Die Dumps entstehen mit derselben PostgreSQL-Hauptversion wie die Datenbank
# und lassen sich im Notfall mit deren eigenem pg_restore einspielen.
# Das Image dient zugleich als Wegwerf-Datenbank für den Wiederherstellungstest
# und bringt pg_basebackup und pg_receivewal für die Wiederherstellung auf einen
# Zeitpunkt mit (BACKUP_PITR, docs/BACKUP.md). Für die Ablage in S3
# (BACKUP_PITR_ZIEL=s3) kommt WAL-G dazu.
# =============================================================================
# Basis mit Digest: Ein Tag kann auf ein anderes Image zeigen, ein Digest nicht. Als eigene Stage, damit Dependabot
# Tag und Digest hebt (ARG-Vorgaben fasst es nicht an). POSTGRES_IMAGE ersetzt sie durch ein anderes Image.
ARG POSTGRES_IMAGE=postgres-basis

FROM postgres:16-alpine@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93 AS postgres-basis

FROM restic/restic:0.20.0@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a AS restic

# WAL-G aus den Quellen: Die Release-Binaries sind gegen glibc gebaut und laufen nicht unter
# Alpine. Gebaut wird statisch (musl, libsodium für die Verschlüsselung, nur die Ablagen s3
# und fs), damit das Programm von der Alpine-Version des PostgreSQL-Images unabhängig ist.
# Version und Commit sind fest; der Commit wird nach dem Klonen verglichen.
FROM golang:1.27.4-alpine3.24@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS walg
ARG WALG_VERSION=v3.0.10
ARG WALG_COMMIT=c4f30d45e0ff829df1ca68033992e48c16051fcc
# hadolint ignore=DL3018
RUN apk add --no-cache build-base git libsodium-dev libsodium-static
RUN git clone --depth 1 --branch "$WALG_VERSION" https://github.com/wal-g/wal-g.git /src \
    && test "$(git -C /src rev-parse HEAD)" = "$WALG_COMMIT"
WORKDIR /src/main/pg
ENV CGO_ENABLED=1 GOEXPERIMENT=simd GOTOOLCHAIN=local
RUN go build -trimpath -tags "disable_grpc_modules grpcnotrace libsodium storage_s3 storage_fs" \
        -ldflags "-s -w -linkmode external -extldflags -static \
            -X github.com/wal-g/wal-g/cmd/pg.walgVersion=$WALG_VERSION \
            -X github.com/wal-g/wal-g/cmd/pg.gitRevision=$WALG_COMMIT" \
        -o /wal-g . \
    && /wal-g --version

FROM ${POSTGRES_IMAGE}

# Bewusst ohne Versions-Pin: der SSH-Client soll Sicherheitsupdates beim Neubau erhalten.
# jq liest die Liste der Basissicherungen; GNU gzip entpackt ein angefangenes WAL-Segment
# bis zum letzten vollständigen Block (das gzip von busybox verwirft dessen Ende).
# hadolint ignore=DL3018
RUN apk add --no-cache openssh-client-default jq gzip

COPY --from=restic /usr/bin/restic /usr/local/bin/restic
COPY --from=walg /wal-g /usr/local/bin/wal-g
COPY scripts/backup-entrypoint.sh /usr/local/bin/backup-entrypoint
COPY scripts/mandari-backup.sh /usr/local/bin/mandari-backup
RUN chmod 755 /usr/local/bin/backup-entrypoint /usr/local/bin/mandari-backup \
    && restic version && pg_dump --version && ssh -V \
    && pg_receivewal --version && jq --version && gzip --version | head -n 1 \
    && wal-g --version

ENTRYPOINT ["/usr/local/bin/backup-entrypoint"]
CMD []
