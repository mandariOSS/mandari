#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# =============================================================================
# Debian-Pakete eines Images installieren (mandari/Dockerfile, ingestor/Dockerfile)
# =============================================================================
#   sh debian-pakete.sh <Paket> …
#
# Spielt erst die Sicherheitsupdates ein: Das Basis-Image wird nur gelegentlich neu
# gebaut, Korrekturen (etwa für perl-base) kämen sonst erst mit dem nächsten.
#
# DEBIAN_STAND (optional, 20270112T090000Z): Paketstand dieses Zeitpunkts aus dem Archiv
# snapshot.debian.org statt des heutigen. Release-Images entstehen so und lassen sich
# damit später bitgleich nachbauen (sicherheit/README.md, „Images nachbauen“, #2076).
#
# Räumt danach alles weg, was nur festhält, wann und wo gebaut wurde.
# =============================================================================
set -eu

if [ -n "${DEBIAN_STAND:-}" ]; then
    archiv=http://snapshot.debian.org/archive
    mkdir -p /tmp/debian-stand
    # Ohne TLS: apt prüft jedes Paket gegen die Signatur von Debian, und das Archiv leitet häufig um
    sed -e "s#http://deb.debian.org/debian-security#$archiv/debian-security/$DEBIAN_STAND#" \
        -e "s#http://deb.debian.org/debian#$archiv/debian/$DEBIAN_STAND#" \
        /etc/apt/sources.list.d/debian.sources > /tmp/debian-stand/debian.sources
    if grep -q deb.debian.org /tmp/debian-stand/debian.sources || ! grep -q "$archiv" /tmp/debian-stand/debian.sources; then
        echo "FEHLER: Paketquellen des Basis-Images haben einen unerwarteten Aufbau" >&2
        cat /etc/apt/sources.list.d/debian.sources >&2
        exit 1
    fi
    # Der alte Paketstand ist abgelaufen (Valid-Until); das Archiv drosselt und braucht manchmal mehrere Versuche
    cat > /tmp/debian-stand/apt.conf <<CONF
Dir::Etc::sourcelist "/dev/null";
Dir::Etc::sourceparts "/tmp/debian-stand";
Acquire::Check-Valid-Until "false";
Acquire::Retries "8";
CONF
    export APT_CONFIG=/tmp/debian-stand/apt.conf
fi

apt-get update
apt-get upgrade -y --no-install-recommends
apt-get install -y --no-install-recommends "$@"

unset APT_CONFIG
rm -rf /tmp/debian-stand /var/lib/apt/lists/* \
    /var/log/apt/* /var/log/dpkg.log /var/log/alternatives.log \
    /var/cache/ldconfig/aux-cache
