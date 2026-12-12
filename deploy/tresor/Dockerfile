# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# mandari-tresor-sicherung: Sicherung des Schlüsseltresors (Issue #1696)
# =============================================================================
# Eigene, kurze Sicherung der Personenschlüssel, getrennt von der allgemeinen
# Sicherung (deploy/backup): alle 15 Minuten ein pg_dump in zwei eigene
# restic-Repositorys, 7 Tage Frist. Nach Ablauf ist ein vernichteter Schlüssel in
# keiner Sicherung mehr (docs/adr/20261202-personenschluessel-tresor.md).
# =============================================================================
ARG POSTGRES_IMAGE=postgres:16-alpine

FROM restic/restic:0.20.0@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a AS restic

FROM ${POSTGRES_IMAGE}

# Bewusst ohne Versions-Pin: der SSH-Client soll Sicherheitsupdates beim Neubau erhalten.
# hadolint ignore=DL3018
RUN apk add --no-cache openssh-client-default

COPY --from=restic /usr/bin/restic /usr/local/bin/restic
COPY scripts/tresor-sicherung.sh /usr/local/bin/tresor-sicherung
RUN chmod 755 /usr/local/bin/tresor-sicherung \
    && restic version && pg_dump --version && ssh -V

ENTRYPOINT ["/usr/local/bin/tresor-sicherung"]
CMD ["cron"]
