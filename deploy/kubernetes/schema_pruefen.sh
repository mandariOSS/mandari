#!/usr/bin/env bash
# Prüft eine Manifest-Datei mit kubeconform gegen die Schemas von Kubernetes.
#
#   bash deploy/kubernetes/schema_pruefen.sh <datei.yaml>
#
# Die Schemas kommen von raw.githubusercontent.com. Ohne Zwischenspeicher lädt kubeconform sie bei
# jedem Aufruf neu; GitHub drosselt das, und die CI wurde rot, obwohl am Chart nichts falsch war.
# Deshalb: Schemas in SCHEMA_SPEICHER ablegen und nur dann wiederholen, wenn das Laden scheitert.
# Ein ungültiges Manifest bricht sofort ab.
set -euo pipefail

datei="${1:?Aufruf: schema_pruefen.sh <datei.yaml>}"
version="${KUBERNETES_VERSION:-1.31.0}"
speicher="${SCHEMA_SPEICHER:-${TMPDIR:-/tmp}/kubeconform-schemas}"
pause="${SCHEMA_PAUSE:-10}"
versuche=5

mkdir -p "$speicher"
for ((versuch = 1; versuch <= versuche; versuch++)); do
  if ausgabe=$(kubeconform -cache "$speicher" -strict -summary -kubernetes-version "$version" "$datei" 2>&1); then
    echo "$ausgabe"
    exit 0
  fi
  if ! grep -q "failed downloading schema" <<< "$ausgabe" || grep -q " is invalid: " <<< "$ausgabe"; then
    break
  fi
  if [ "$versuch" -lt "$versuche" ]; then
    echo "Schemas nicht vollständig geladen (Versuch $versuch von $versuche), neuer Versuch in $((versuch * pause)) s"
    sleep $((versuch * pause))
  fi
done
echo "$ausgabe"
exit 1
