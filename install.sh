#!/bin/sh
# unifi-rrd installer for Debian (12 or 13) with Apache.
#
#   su -                                # become root (the dash matters)
#   sh /path/to/unifi-rrd/install.sh
#
# Safe to run again to upgrade: your settings, API key and collected data
# are kept. Run with --reconfigure to enter the settings again.

set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

HERE=$(cd "$(dirname "$0")" && pwd)
USER_NAME=unifi-rrd
ETC=/etc/unifi-rrd
CONF=$ETC/unifi-rrd.conf
KEY=$ETC/api.key
DATA=/var/lib/unifi-rrd
WEB=/var/www/unifi-rrd
BIN=/usr/local/bin/unifi-rrd.py
URL_PATH=router

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
die()  { printf '\nError: %s\n' "$*" >&2; exit 1; }
ask()  { # ask "question" "default" -> answer in $REPLY
    if [ -n "$2" ]; then printf '%s [%s]: ' "$1" "$2"; else printf '%s: ' "$1"; fi
    read -r REPLY || true
    [ -n "$REPLY" ] || REPLY=$2
}

RECONF=no
[ "${1:-}" = "--reconfigure" ] && RECONF=yes

[ "$(id -u)" = 0 ] || die "run this as root: first 'su -' (with the dash), then 'sh $0'"
[ -f "$HERE/unifi-rrd.py" ] || die "unifi-rrd.py not found next to install.sh"

say "1/6  Installing packages (rrdtool, apache2, python3)"
apt-get install -y rrdtool apache2 python3 fonts-dejavu-core >/dev/null
echo "ok"

say "2/6  User and folders"
id "$USER_NAME" >/dev/null 2>&1 ||
    useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin "$USER_NAME"
install -d -o "$USER_NAME" -g "$USER_NAME" "$DATA" "$WEB"
install -d -m 750 -o root -g "$USER_NAME" "$ETC"
install -m 755 "$HERE/unifi-rrd.py" "$BIN"
echo "ok"

say "3/6  Settings"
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
    case $REPLY in y|Y|yes|j|J|ja) ;; *) die "stopped; run install.sh again" ;; esac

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
        chown root:"$USER_NAME" "$KEY"
        chmod 640 "$KEY"
    fi

    ask "Page title" "$OLD_TITLE"
    TITLE=$REPLY

    cat > "$CONF" <<EOF
# unifi-rrd settings, written by install.sh. Edit freely.
CONSOLE = $CONSOLE
FINGERPRINT = $FP
API_KEY_FILE = $KEY
TITLE = $TITLE
# PoE budget in watts if the switch reports none (None = no budget line)
POE_BUDGET = 60
EOF
    chown root:"$USER_NAME" "$CONF"
    chmod 640 "$CONF"
    echo "Saved $CONF"
fi

say "4/6  Testing the connection to the router"
if ! OUT=$(runuser -u "$USER_NAME" -- "$BIN" --test 2>&1); then
    echo "$OUT"
    die "the test failed; fix the problem above, then run: sh $0 --reconfigure"
fi
echo "$OUT" | python3 -c '
import json, sys
t = sys.stdin.read()
v = json.loads(t[t.index("{"):t.rindex("}") + 1])
f = v.get("flows_last_5min") or {}
print("  WAN counters: %s" % ("found" if v.get("gateways") else "NOT found"))
print("  CPU: %s%%   memory used: %s MB" % (v.get("cpu"), int((v.get("mem_used") or 0) / 1e6)))
print("  clients: %s wired, %s wireless" % (v.get("wired"), v.get("wireless")))
print("  PoE: %s W on %s switch(es)" % (v.get("poe"), v.get("switches")))
print("  internet: %s, latency %s ms" % ({100: "up", 0: "DOWN"}.get(v.get("internet_up"), "unknown"), v.get("latency")))
a = v.get("apps_last_5min_mb")
print("  top apps, last 5 min: " + (", ".join("%s %s MB" % (k, n) for k, n in sorted(a.items(), key=lambda x: -x[1])[:3]) if a else "not available (see warning above)"))
print("  blocked flows, last 5 min: " + (", ".join("%s %s" % (f[k], k) for k in ("low", "medium", "high")) if f else "not available (see warning above)"))
'

say "5/6  Cron job and Apache"
install -m 644 "$HERE/unifi-rrd.cron" /etc/cron.d/unifi-rrd
APACHE_CONF=/etc/apache2/conf-available/unifi-rrd.conf
if [ -e "$APACHE_CONF" ]; then
    # Installed before: leave it, and whether it's enabled, as you set it.
    echo "Keeping your Apache config $APACHE_CONF"
else
    install -m 644 "$HERE/apache-unifi-rrd.conf" "$APACHE_CONF"
    a2enconf -q unifi-rrd
    systemctl reload apache2 2>/dev/null || systemctl restart apache2
    echo "Installed and enabled $APACHE_CONF"
fi
echo "ok"

say "6/6  First run"
runuser -u "$USER_NAME" -- "$BIN" || echo "(the first run reported a problem; see above)"

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
say "Done."
echo "Open:  http://${IP:-this-server}/$URL_PATH/"
echo
echo "The graphs update every 5 minutes. Bandwidth needs two runs (10 minutes)"
echo "before it shows anything."
