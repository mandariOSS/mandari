#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Hängt signierte Attestierungen an ein Release-Image und prüft jede danach (Issue #1956).
#
#   scripts/attestieren.sh <image>@sha256:<digest> <Ordner>
#
# Der Ordner enthält:
#   sbom-*.cdx.json   Stückliste(n), CycloneDX
#   vex.cdx.json      bewertete Schwachstellen, CycloneDX VEX
#   herkunft.json     Build-Herkunft, Prädikat nach SLSA 1.0 (scripts/slsa_herkunft.py)
#   befund.sarif      Prüfergebnis von Trivy, SARIF 2.1.0
#
# Signiert ohne eigenen Schlüssel über Sigstore: Das OIDC-Token des Workflows weist nach, welcher Workflow in welchem
# Repository signiert hat; jede Signatur steht im öffentlichen Transparenzprotokoll Rekor. Abgelegt wird im Format
# „sha256-<digest>.att“ (--new-bundle-format=false), denn nur das liest die Badge-API von openCode.
#
# Umgebung: GITHUB_WORKFLOW_REF, GITHUB_SERVER_URL (setzt GitHub Actions), Anmeldung an der Registry,
#           COSIGN_OPTIONEN (nur Tests, etwa --allow-http-registry).
set -euo pipefail

image="${1:?Image mit Digest fehlt}"
ordner="${2:?Ordner mit den Nachweisen fehlt}"
aussteller="https://token.actions.githubusercontent.com"
identitaet="${GITHUB_SERVER_URL:?}/${GITHUB_WORKFLOW_REF:?}"

[[ "$image" =~ @sha256:[0-9a-f]{64}$ ]] || { echo "::error::$image nennt keinen Digest"; exit 1; }
read -r -a optionen <<< "${COSIGN_OPTIONEN:-}"

# Prädikattypen wörtlich wie in der Badge-API (pkg/common/oci_attestation.go)
VEX="https://cyclonedx.org/vex"
SARIF="https://www.schemastore.org/schemas/json/sarif-2.1.0.json"

shopt -s nullglob
stuecklisten=("$ordner"/sbom-*.cdx.json)
[ "${#stuecklisten[@]}" -gt 0 ] || { echo "::error::keine Stückliste in $ordner"; exit 1; }
nachweise=()
for datei in "${stuecklisten[@]}"; do nachweise+=("cyclonedx=$datei"); done
nachweise+=("$VEX=$ordner/vex.cdx.json" "slsaprovenance1=$ordner/herkunft.json" "$SARIF=$ordner/befund.sarif")

# Erst alle Dateien prüfen, dann signieren: Ein Eintrag in Rekor lässt sich nicht zurücknehmen
for nachweis in "${nachweise[@]}"; do
  [ -s "${nachweis#*=}" ] || { echo "::error::${nachweis#*=} fehlt oder ist leer"; exit 1; }
done

# --replace beim ersten Nachweis eines Typs: Ein wiederholter Lauf ersetzt die Nachweise desselben Images, statt
# veraltete daneben stehen zu lassen. Die zweite Stückliste (Frontend) kommt hinzu.
declare -A gesehen=()
for nachweis in "${nachweise[@]}"; do
  typ="${nachweis%%=*}"
  ersetzen=true
  if [ -n "${gesehen[$typ]:-}" ]; then ersetzen=false; fi
  gesehen[$typ]=1
  echo "Attestiere ${nachweis#*=} ($typ)"
  # --use-signing-config=false: Die Signaturkonfiguration von Cosign 3 kennt nur das neue Bundle-Format
  cosign attest --yes --new-bundle-format=false --use-signing-config=false --replace="$ersetzen" "${optionen[@]}" \
    --type "$typ" --predicate "${nachweis#*=}" "$image"
done

for typ in cyclonedx "$VEX" slsaprovenance1 "$SARIF"; do
  cosign verify-attestation --new-bundle-format=false "${optionen[@]}" --type "$typ" \
    --certificate-identity "$identitaet" --certificate-oidc-issuer "$aussteller" "$image" > /dev/null
  echo "Geprüft: $typ, signiert von $identitaet"
done
