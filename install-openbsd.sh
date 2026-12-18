#!/bin/sh
# unifi-rrd installer for OpenBSD with httpd(8).
#
#   su -        (or: doas -s)
#   sh /path/to/UniFi-RRDtool/install-openbsd.sh
#
# Safe to run again to upgrade: your settings, API key and collected data
# are kept. Options:
#   --reconfigure        enter the settings again
#   --import FILE.tgz    restore data and settings exported on the old server
#                        with export-data.sh (see README.md)
#
# The site gets its own name in httpd.conf, router.home.arpa by default.
# Change it with SITE_NAME=router.example.lan sh install-openbsd.sh

set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

HERE=$(cd "$(dirname "$0")" && pwd)
USER_NAME=_unifirrd
ETC=/etc/unifi-rrd
CONF=$ETC/unifi-rrd.conf
KEY=$ETC/api.key
DATA=/var/db/unifi-rrd
WEB=/var/www/htdocs/unifi-rrd       # httpd sees this as /htdocs/unifi-rrd
BIN=/usr/local/bin/unifi-rrd.py
SITE_NAME=${SITE_NAME:-router.home.arpa}
HTTPD_CONF=/etc/httpd.conf

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
die()  { printf '\nError: %s\n' "$*" >&2; exit 1; }
ask()  { # ask "question" "default" -> answer in $REPLY
    if [ -n "$2" ]; then printf '%s [%s]: ' "$1" "$2"; else printf '%s: ' "$1"; fi
    read -r REPLY || true
    [ -n "$REPLY" ] || REPLY=$2
}
as_user() { su -s /bin/sh "$USER_NAME" -c "$*"; }

RECONF=no
IMPORT=
while [ $# -gt 0 ]; do
    case $1 in
    --reconfigure) RECONF=yes ;;
    --import) [ $# -ge 2 ] || die "--import needs a file"; IMPORT=$2; shift ;;
    *) die "unknown option $1" ;;
    esac
    shift
done

[ "$(uname -s)" = OpenBSD ] || die "this installer is for OpenBSD; on Debian use install.sh"
[ "$(id -u)" = 0 ] || die "run this as root: first 'su -' or 'doas -s', then 'sh $0'"
[ -f "$HERE/unifi-rrd.py" ] || die "unifi-rrd.py not found next to install-openbsd.sh"
[ -z "$IMPORT" ] || [ -f "$IMPORT" ] || die "$IMPORT not found"

say "1/7  Installing packages (rrdtool, python3, DejaVu fonts)"
pkg_add -I rrdtool python3 dejavu-fonts >/dev/null
command -v python3 >/dev/null || die "python3 is missing after pkg_add; check 'pkg_info -Q python'"
echo "ok"

say "2/7  User and folders"
id "$USER_NAME" >/dev/null 2>&1 ||
    useradd -d "$DATA" -s /sbin/nologin -c "UniFi rrdtool graphs" -L daemon "$USER_NAME"
install -d -o "$USER_NAME" -g "$USER_NAME" "$DATA" "$WEB"
install -d -m 750 -o root -g "$USER_NAME" "$ETC"
install -m 755 "$HERE/unifi-rrd.py" "$BIN"
echo "ok"

if [ -n "$IMPORT" ]; then
    say "2b   Importing data from $IMPORT"
    TMP=$(mktemp -d)
    trap 'rm -rf "$TMP"' EXIT
    tar -xzf "$IMPORT" -C "$TMP"
    [ -d "$TMP/unifi-rrd-export" ] || die "$IMPORT is not a file from export-data.sh"
    X=$TMP/unifi-rrd-export
    for xml in "$X"/*.rrd.xml; do
        [ -f "$xml" ] || continue
        rrd=$DATA/$(basename "$xml" .xml)
        rm -f "$rrd"
        rrdtool restore "$xml" "$rrd"
        chown "$USER_NAME:$USER_NAME" "$rrd"
        echo "  restored $(basename "$rrd")"
    done
    for st in "$X"/*.state; do
        [ -f "$st" ] || continue
        install -m 644 -o "$USER_NAME" -g "$USER_NAME" "$st" "$DATA/"
    done
    if [ -s "$X/api.key" ]; then
        install -m 640 -o root -g "$USER_NAME" "$X/api.key" "$KEY"
        echo "  restored the API key"
    fi
    if [ -f "$X/unifi-rrd.conf" ] && { [ ! -f "$CONF" ] || [ "$RECONF" = yes ]; }; then
        # Keep CONSOLE, FINGERPRINT, TITLE, POE_BUDGET and graph sizes;
        # the paths are set for OpenBSD below.
        grep -Ev '^(API_KEY_FILE|RRD_FILE|POE_RRD_FILE|FLOWS_RRD_FILE|INTERNET_RRD_FILE|APPS_RRD_FILE|WEB_DIR) *=' \
            "$X/unifi-rrd.conf" > "$CONF.new"
        mv "$CONF.new" "$CONF"
        RECONF=no
        echo "  restored the settings"
    fi
fi

say "3/7  Settings"
if [ -f "$CONF" ] && [ -s "$KEY" ] && [ "$RECONF" = no ]; then
    echo "Keeping the settings in $CONF (run with --reconfigure to change them)."
else
    OLD_CONSOLE=https://192.168.1.1
    OLD_TITLE=Router
    if [ -f "$CONF" ]; then
        OLD_CONSOLE=$(sed -n 's/^CONSOLE *= *//p' "$CONF")
        OLD_TITLE=$(sed -n 's/^TITLE *= *//p' "$CONF")
    fi

    ask "Router address (your Cloud Gateway)" "$OLD_CONSOLE"
    CONSOLE=$REPLY
    case $CONSOLE in https://*) ;; http://*) CONSOLE="https://${CONSOLE#http://}" ;; *) CONSOLE="https://$CONSOLE" ;; esac
    CONSOLE=${CONSOLE%/}

    echo "Getting the router's certificate fingerprint..."
    FP=$("$BIN" --fingerprint "$CONSOLE") || die "could not reach $CONSOLE; check the address"
    echo "  $FP"
    ask "Is $CONSOLE your router? (y/n)" "y"
    case $REPLY in y|Y|yes|j|J|ja) ;; *) die "stopped; run install-openbsd.sh again" ;; esac

    if [ -s "$KEY" ]; then
        ask "Keep the API key already saved? (y/n)" "y"
        case $REPLY in y|Y|yes|j|J|ja) NEWKEY=no ;; *) NEWKEY=yes ;; esac
    else
        NEWKEY=yes
    fi
    if [ "$NEWKEY" = yes ]; then
        echo
        echo "Create an API key in UniFi Network: Settings > Control Plane > Integrations."
        printf 'Paste the API key (not shown): '
        stty -echo 2>/dev/null || true
        read -r APIKEY || true
        stty echo 2>/dev/null || true
        echo
        [ -n "$APIKEY" ] || die "no API key given"
        umask 027
        printf '%s\n' "$APIKEY" > "$KEY"
        umask 022
    fi

    ask "Page title" "$OLD_TITLE"
    TITLE=$REPLY

    cat > "$CONF" <<EOF
# unifi-rrd settings, written by install-openbsd.sh. Edit freely.
CONSOLE = $CONSOLE
FINGERPRINT = $FP
TITLE = $TITLE
# PoE budget in watts if the switch reports none (None = no budget line)
POE_BUDGET = 60
EOF
    echo "Saved $CONF"
fi

# OpenBSD paths, added once (the script's built-in defaults are Debian's).
for kv in "API_KEY_FILE = $KEY" "RRD_FILE = $DATA/router.rrd" \
          "POE_RRD_FILE = $DATA/poe.rrd" "FLOWS_RRD_FILE = $DATA/flows.rrd" \
          "INTERNET_RRD_FILE = $DATA/internet.rrd" "APPS_RRD_FILE = $DATA/apps.rrd" \
          "WEB_DIR = $WEB"; do
    k=${kv%% =*}
    grep -q "^$k *=" "$CONF" || printf '%s\n' "$kv" >> "$CONF"
done
chown root:"$USER_NAME" "$CONF" "$KEY"
chmod 640 "$CONF" "$KEY"

say "4/7  Testing the connection to the router"
if ! OUT=$(as_user "$BIN --test" 2>&1); then
    echo "$OUT"
    die "the test failed; fix the problem above, then run: sh $0 --reconfigure"
fi
echo "$OUT" | python3 -c '
import json, sys
t = sys.stdin.read()
v = json.loads(t[t.index("{"):t.rindex("}") + 1])
print("  WAN counters: %s" % ("found" if v.get("gateways") else "NOT found"))
print("  CPU: %s%%   memory used: %s MB" % (v.get("cpu"), int((v.get("mem_used") or 0) / 1e6)))
print("  clients: %s wired, %s wireless" % (v.get("wired"), v.get("wireless")))
print("  internet: %s, latency %s ms" % ({100: "up", 0: "DOWN"}.get(v.get("internet_up"), "unknown"), v.get("latency")))
'

say "5/7  Cron job"
# OpenBSD's cron PATH has no /usr/local/bin, where python3 and rrdtool live.
CRONTAB=$(mktemp)
{ crontab -u "$USER_NAME" -l 2>/dev/null | grep -v '# unifi-rrd$' | grep -v '^PATH=' || true
  echo "PATH=/usr/local/bin:/usr/bin:/bin"
  echo "*/5 * * * * $BIN # unifi-rrd"
} > "$CRONTAB"
crontab -u "$USER_NAME" "$CRONTAB"
rm -f "$CRONTAB"
echo "Installed the crontab of $USER_NAME (crontab -u $USER_NAME -l)"

say "6/7  httpd"
touch "$HTTPD_CONF"
if ! grep -q '^types' "$HTTPD_CONF"; then
    printf 'types {\n\tinclude "/usr/share/misc/mime.types"\n}\n\n' >> "$HTTPD_CONF"
fi
if grep -q "^server \"$SITE_NAME\"" "$HTTPD_CONF"; then
    echo "Keeping your server \"$SITE_NAME\" block in $HTTPD_CONF"
else
    sed "s/router\.home\.arpa/$SITE_NAME/" "$HERE/openbsd-httpd.conf" | sed -n '/^server/,$p' >> "$HTTPD_CONF"
    echo "Added server \"$SITE_NAME\" to $HTTPD_CONF"
fi
httpd -n >/dev/null || die "$HTTPD_CONF has an error; check it with: httpd -n"
rcctl enable httpd >/dev/null
if rcctl check httpd >/dev/null; then rcctl reload httpd >/dev/null; else rcctl start httpd >/dev/null; fi
echo "ok"

say "7/7  First run"
if [ -n "$IMPORT" ]; then
    as_user "$BIN --graphs" || echo "(redrawing the imported graphs reported a problem; see above)"
fi
as_user "$BIN" || echo "(the first run reported a problem; see above)"

say "Done."
echo "Open:  http://$SITE_NAME/   (add it to your DNS or /etc/hosts)"
echo
echo "httpd has no address filter, so keep the site on your LAN with pf(4);"
echo "see README.md. The graphs update every 5 minutes."
