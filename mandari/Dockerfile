# Mandari Django Application
# Build context: repo root (not ./mandari)
# Multi-stage build: build-deps bleiben nicht im finalen Image

# uv mit fester Version (Dependabot hebt sie wie die Python-Basis), nur für den Export aus uv.lock
FROM ghcr.io/astral-sh/uv:0.13.10@sha256:a3ea1357342c1a4bf9a0c53a3deb1b55379aefa037338d8113d5771efa01774f AS uv

# =============================================================================
# Stage 1: Python dependencies bauen
# =============================================================================
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76 AS python-builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    pkg-config \
    libcairo2-dev \
    libpango1.0-dev \
    libffi-dev \
    && rm -rf /var/lib/apt/lists/*

# uv nur im Builder, nicht im fertigen Image. UV_NO_BUILD: uv installiert nur fertige Wheels, ein Bau lüde das
# Build-Backend ohne Hash-Prüfung aus dem Paketindex (scripts/check_image_hashes.py verlangt das).
COPY --from=uv /uv /bin/uv
ENV UV_NO_BUILD=1

# Python dependencies
# Reproduzierbarer Build aus mandari/uv.lock (wie das Ingestor-Image). Verzeichnisse wie im Repo, damit der
# Pfad ../shared aus [tool.uv.sources] aufgeht.
# --locked: Build bricht ab, wenn uv.lock nicht mehr zu pyproject.toml passt (dann `uv lock` im Ordner mandari).
# --offline: Der Export liest nur uv.lock und die pyproject.toml-Dateien. Ein lokales Paket, dessen Metadaten nicht
# feststehen, baut uv dafür auch mit UV_NO_BUILD; ohne Netz scheitert das, statt ein Build-Backend zu laden.
# Export mit Hashes, pip prüft sie bei der Installation (--require-hashes). --only-binary :all: lässt nur fertige
# Wheels zu: Ein Quelltextpaket bräuchte zum Bauen ein Build-Backend, das pip ohne Hash-Prüfung nachladen würde.
# Das Build-Backend von ../shared (Gruppe build-backend: hatchling) kommt ebenso mit Hashes aus uv.lock, aber in
# die System-Python des Builders statt nach /install: Ins fertige Image geht nur /install.
# scripts/check_image_hashes.py prüft diese Regeln.
# --no-compile: Den Bytecode erzeugt der Schritt nach dem letzten Paket.
COPY shared/pyproject.toml /build/shared/pyproject.toml
COPY mandari/pyproject.toml mandari/uv.lock /build/mandari/
WORKDIR /build/mandari
RUN uv export --quiet --locked --offline --no-dev --no-emit-project --no-emit-package mandari-oparl \
        --format requirements.txt -o /tmp/requirements.lock \
    && uv export --quiet --locked --offline --only-group build-backend --no-emit-project \
        --format requirements.txt -o /tmp/build-backend.lock \
    && pip install --no-cache-dir --no-compile --prefix=/install --only-binary :all: --require-hashes -r /tmp/requirements.lock \
    && pip install --no-cache-dir --only-binary :all: --require-hashes -r /tmp/build-backend.lock

# Shared package ohne eigene Abhängigkeitsauflösung (pydantic kommt aus der Lock-Datei) und ohne Netz:
# --no-build-isolation nimmt das Build-Backend aus dem Schritt davor, --no-index und --network=none verhindern,
# dass pip etwas nachlädt.
COPY shared/ /tmp/shared/
RUN --network=none pip install --no-cache-dir --no-compile --prefix=/install --no-deps --no-build-isolation --no-index /tmp/shared/

# Bytecode der Pakete ohne Zeitstempel: Mit der Vorgabe von pip stünde darin, wann das Image gebaut wurde, und nach dem
# Angleichen der Zeitstempel eines Release passte er nicht mehr zur Quelldatei; Python übersetzte dann bei jedem Start
# alles neu. „|| true“ wie bei pip: Manche Pakete enthalten Vorlagen, die kein gültiges Python sind.
RUN PYTHONHASHSEED=0 python -m compileall -qq --invalidation-mode unchecked-hash -s /install -p /usr/local /install/lib || true

# =============================================================================
# Stage 2: Frontend assets bauen
# =============================================================================
FROM node:26-slim@sha256:a74d637856659a6f5bb7e8e815a0c9c0be1901711ae0d0279c1e8a53e8d0c27e AS node-builder

WORKDIR /build

# npm dependencies (cached layer)
COPY mandari/package.json mandari/package-lock.json ./
RUN npm ci --ignore-scripts

# Tailwind + Vite sources
COPY mandari/vite.config.ts mandari/tsconfig.json ./
COPY mandari/static/ ./static/
COPY mandari/templates/ ./templates/
COPY mandari/frontend/ ./frontend/
# Python-Quellen nur für die Icon-Auswahl des Vite-Builds: Icon-Namen aus Views und Modellen
# (frontend/vite/lucide-icons.ts). Fehlen sie, lädt die Seite den vollständigen Icon-Satz nach.
COPY mandari/apps/ ./apps/
COPY mandari/hub/ ./hub/
COPY mandari/insight_core/ ./insight_core/
COPY mandari/insight_ai/ ./insight_ai/
COPY mandari/insight_search/ ./insight_search/
COPY mandari/insight_sync/ ./insight_sync/
COPY mandari/mandari/ ./mandari/

# Build CSS (Tailwind) + JS-Bundles (Vite, Manifest in static/dist/)
# Build-Fehler muessen den Image-Build abbrechen (kein stilles Ausliefern alter Bundles)
RUN npx @tailwindcss/cli -i ./static/css/input.css -o ./static/css/styles.css --minify
RUN npx vite build

# =============================================================================
# Stage 3: Finales Runtime-Image (kein build-essential, kein Node.js)
# =============================================================================
FROM python:3.14-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76

# Environment
# MALLOC_ARENA_MAX: glibc legt sonst je Thread eigene Speicherbereiche an (bis acht je Kern) und gibt sie kaum zurück.
# Anwendung und Worker arbeiten mit vielen Threads; in Produktion lagen so 468 von 815 MB des Webprozesses brach (#1983).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    DJANGO_SETTINGS_MODULE=mandari.settings \
    MALLOC_ARENA_MAX=2

WORKDIR /app

# Runtime-Dependencies (keine Compiler, kein Node)
# libpq5: PostgreSQL Client-Library
# libcairo2, libpango-1.0-0: PDF-Generierung (xhtml2pdf)
# poppler-utils: pdftoppm für die Texterkennung (mandari_dokumente, shared/)
# tesseract-ocr: OCR
# shared-mime-info: MIME-Type-Erkennung
# curl: Health-Checks
# gnupg: verschlüsselt den Gesamtexport auf Wunsch mit dem OpenPGP-Schlüssel der Organisation (Issue #1795).
# xmlsec1: pysaml2 prüft damit die Signaturen der SAML-Anmeldung je Session-Mandant (Issue #95).
# Das Skript spielt vorher die Sicherheitsupdates von Debian ein. SOURCE_DATE_EPOCH und DEBIAN_STAND setzt nur der
# Bau eines Release: Damit lässt sich das Image bitgleich nachbauen (sicherheit/README.md, „Images nachbauen“).
ARG SOURCE_DATE_EPOCH
ARG DEBIAN_STAND
RUN --mount=type=bind,source=deploy/images/debian-pakete.sh,target=/run/debian-pakete.sh sh /run/debian-pakete.sh \
    libpq5 \
    libcairo2 \
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libffi8 \
    shared-mime-info \
    poppler-utils \
    tesseract-ocr \
    tesseract-ocr-deu \
    xmlsec1 \
    gnupg \
    curl

# Non-root user
RUN useradd --create-home --shell /bin/bash mandari

# Python packages aus Builder-Stage
COPY --from=python-builder /install /usr/local

# Anwendungscode: gehört root und ist für die Anwendung nur lesbar. Ein Angreifer mit den Rechten der Anwendung kann so
# weder Python-Dateien noch Skripte oder Bibliotheken austauschen, auch ohne das nur lesbare Dateisystem der
# docker-compose.yml (Grundschutz++ KONF.7.11 und KONF.7.12, #2076)
COPY mandari/ .

# Ingestor code (für den eingebauten Sync-Daemon)
COPY ingestor/ /ingestor/

# Frontend assets aus Node-Builder-Stage (überschreibt Source-Versionen)
COPY --from=node-builder /build/static/css/styles.css ./static/css/styles.css
COPY --from=node-builder /build/static/dist/ ./static/dist/

# Statische Dateien gleich ins Image: Der Start schreibt dann nichts mehr ins Dateisystem und ist schneller. Der
# Schlüssel gilt nur für diesen Befehl, er signiert hier nichts und steht nicht im fertigen Image.
RUN --network=none SECRET_KEY=nur-fuer-den-bau-des-images DEBUG=false python manage.py collectstatic --noinput -v 0

# Beschreibbar sind nur die beiden Verzeichnisse der Volumes. Ein neues Volume übernimmt Besitzer und Rechte von hier.
RUN mkdir -p /app/media /app/files && chown mandari:mandari /app/media /app/files

# Entrypoint vorbereiten
RUN sed -i 's/\r$//' /app/docker-entrypoint.sh && chmod 755 /app/docker-entrypoint.sh

USER mandari

EXPOSE 8000

HEALTHCHECK --interval=5s --timeout=3s --start-period=30s --retries=3 \
    CMD curl -sf http://localhost:8000/health/ || exit 1

CMD ["/app/docker-entrypoint.sh"]
