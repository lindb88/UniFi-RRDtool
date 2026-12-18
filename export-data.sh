#!/bin/sh
# Export unifi-rrd's data and settings from this (old) server, to move them
# to a new one, e.g. from Debian to OpenBSD:
#
#   sh export-data.sh                      # as root; writes unifi-rrd-export.tgz
#   scp unifi-rrd-export.tgz newhost:      # then on the new server, as root:
#   sh install-openbsd.sh --import ~/unifi-rrd-export.tgz
#
# The RRD files are dumped to XML, because the binary format depends on the
# CPU and rrdtool version. The file also holds the API key: keep it private
# and delete it after the import.

set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

CONF=${UNIFI_RRD_CONF:-/etc/unifi-rrd/unifi-rrd.conf}
OUT=${1:-unifi-rrd-export.tgz}

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run this as root"
[ -f "$CONF" ] || die "$CONF not found"

setting() { sed -n "s/^$1 *= *//p" "$CONF" | tail -n 1; }
DATA=$(dirname "$(setting RRD_FILE)")
[ "$DATA" != . ] || DATA=/var/lib/unifi-rrd
KEY=$(setting API_KEY_FILE)
[ -n "$KEY" ] || KEY=/etc/unifi-rrd/api.key

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
X=$TMP/unifi-rrd-export
mkdir "$X"

# Dump while no cron run is writing (the script holds this lock while busy).
exec 9>"$DATA/router.rrd.lock"
command -v flock >/dev/null && flock 9

for rrd in "$DATA"/*.rrd; do
    [ -f "$rrd" ] || continue
    rrdtool dump "$rrd" > "$X/$(basename "$rrd").xml"
    echo "dumped $(basename "$rrd")"
done
for st in "$DATA"/*.state; do
    [ -f "$st" ] && cp "$st" "$X/"
done
cp "$CONF" "$X/unifi-rrd.conf"
[ -f "$KEY" ] && cp "$KEY" "$X/api.key"

umask 077
tar -czf "$OUT" -C "$TMP" unifi-rrd-export
echo "Wrote $OUT (contains your API key; delete it after the import)"
