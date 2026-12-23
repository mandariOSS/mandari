# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# mandari-postgres: postgres:16-alpine mit der Erweiterung pgvector (Vektorsuche, Issue #1694)
# =============================================================================
# Bewusst auf Alpine wie bisher: Ein Wechsel auf ein Debian-Image (etwa pgvector/pgvector:pg16)
# brächte eine andere C-Bibliothek (glibc statt musl) und damit eine andere Sortierung; Textindizes
# wären danach ungültig und müssten neu gebaut werden (Issue #1114). Dieses Image ändert am
# Datenverzeichnis nichts: Es ist dieselbe PostgreSQL-Hauptversion mit einer Bibliothek mehr.
#
# pgvector wird portabel gebaut (OPTFLAGS=""): Mit dem Standard -march=native liefe das Image nur auf
# Prozessoren wie dem des Bauläufers (AVX-512 auf dem Läufer, Zen 2 in Produktion). Die Abstandsfunktionen
# wählen ihren Pfad (AVX, F16C) zur Laufzeit. Ohne Bitcode für den JIT (with_llvm=no): Der JIT von
# PostgreSQL übersetzt Ausdrücke, die Vektorfunktionen ruft pgvector ohnehin direkt.
#
# Bauen:   docker build -t mandari-postgres:16-pgvector0.8.7 deploy/postgres
# Prüfen:  docker run --rm mandari-postgres:16-pgvector0.8.7 sh -c 'ls /usr/local/lib/postgresql/vector.so'
# =============================================================================
# Basis mit Digest: Ein Tag kann auf ein anderes Image zeigen, ein Digest nicht. Als eigene Stage, damit Dependabot
# Tag und Digest hebt (ARG-Vorgaben fasst es nicht an). POSTGRES_IMAGE ersetzt sie durch ein anderes Image.
ARG POSTGRES_IMAGE=postgres-basis

FROM postgres:16-alpine@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93 AS postgres-basis

FROM ${POSTGRES_IMAGE} AS bau

ARG PGVECTOR_VERSION=0.8.7
ARG PGVECTOR_SHA256=cac0b10c360f05b2d521200105ba3697e773d4cd3731f5a915a7e37ebe0bea85

# hadolint ignore=DL3018
RUN apk add --no-cache build-base curl
WORKDIR /tmp/pgvector
RUN curl -fsSL -o pgvector.tar.gz "https://github.com/pgvector/pgvector/archive/refs/tags/v${PGVECTOR_VERSION}.tar.gz" \
    && echo "${PGVECTOR_SHA256}  pgvector.tar.gz" | sha256sum -c - \
    && tar -xzf pgvector.tar.gz --strip-components=1 \
    && make OPTFLAGS="" with_llvm=no \
    && make install OPTFLAGS="" with_llvm=no DESTDIR=/tmp/ziel

FROM ${POSTGRES_IMAGE}

ARG PGVECTOR_VERSION=0.8.7
LABEL org.opencontainers.image.title="mandari-postgres" \
      org.opencontainers.image.description="postgres:16-alpine mit pgvector ${PGVECTOR_VERSION} für mandari" \
      org.opencontainers.image.source="https://github.com/mandariOSS/mandari" \
      org.opencontainers.image.licenses="PostgreSQL"

# Die Basis steht mit Digest fest; Korrekturen der Alpine-Pakete holt der wöchentliche Neubau hier.
# hadolint ignore=DL3017
RUN apk upgrade --no-cache

COPY --from=bau /tmp/ziel/usr/local/ /usr/local/
RUN test -f "$(pg_config --pkglibdir)/vector.so" \
    && test -f "$(pg_config --sharedir)/extension/vector.control"
