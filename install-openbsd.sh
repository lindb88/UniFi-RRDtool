#!/bin/sh
# unifi-rrd installer for OpenBSD with httpd(8).
#
#   doas sh /path/to/UniFi-RRDtool/install-openbsd.sh
#   (or, as root: sh install.sh, which hands over to this script)
#
# Safe to run again to upgrade: your settings, API key, collected data and
# httpd.conf are kept. Run with --reconfigure to enter the settings again.

set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

HERE=$(cd "$(dirname "$0")" && pwd)
USER_NAME=_unifirrd
ETC=/etc/unifi-rrd
CONF=$ETC/unifi-rrd.conf
KEY=$ETC/api.key
DATA=/var/db/unifi-rrd
WEB=/var/www/unifi-rrd          # httpd runs chrooted in /var/www
BIN=/usr/local/bin/unifi-rrd.py
HTTPD_CONF=/etc/httpd.conf
URL_PATH=router

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
die()  { printf '\nError: %s\n' "$*" >&2; exit 1; }
ask()  { # ask "question" "default" -> answer in $REPLY
    if [ -n "$2" ]; then printf '%s [%s]: ' "$1" "$2"; else printf '%s: ' "$1"; fi
    read -r REPLY || true
    [ -n "$REPLY" ] || REPLY=$2
}
as_user() { su -s /bin/sh "$USER_NAME" -c "$*"; }

RECONF=no
[ "${1:-}" = "--reconfigure" ] && RECONF=yes

[ "$(uname -s)" = OpenBSD ] || die "this installer is for OpenBSD; on Debian use install.sh"
[ "$(id -u)" = 0 ] || die "run this as root, for example: doas sh $0"
[ -f "$HERE/unifi-rrd.py" ] || die "unifi-rrd.py not found next to install-openbsd.sh"

say "1/6  Installing packages (python3, rrdtool)"
pkg_add -I python%3 rrdtool
echo "ok"

say "2/6  User and folders"
id "$USER_NAME" >/dev/null 2>&1 ||
    useradd -L daemon -g =uid -c "unifi-rrd" -d /var/empty -s /sbin/nologin "$USER_NAME"
install -d -o "$USER_NAME" -g "$USER_NAME" -m 755 "$DATA" "$WEB"
install -d -o root -g "$USER_NAME" -m 750 "$ETC"
install -o root -g bin -m 755 "$HERE/unifi-rrd.py" "$BIN"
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
    case $REPLY in y|Y|yes|j|J|ja) ;; *) die "stopped; run the installer again" ;; esac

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
# unifi-rrd settings, written by install-openbsd.sh. Edit freely.
CONSOLE = $CONSOLE
FINGERPRINT = $FP
API_KEY_FILE = $KEY
TITLE = $TITLE
# PoE budget in watts if the switch reports none (None = no budget line)
POE_BUDGET = 60
# OpenBSD locations
WEB_DIR = $WEB
RRD_FILE = $DATA/router.rrd
POE_RRD_FILE = $DATA/poe.rrd
FLOWS_RRD_FILE = $DATA/flows.rrd
INTERNET_RRD_FILE = $DATA/internet.rrd
APPS_RRD_FILE = $DATA/apps.rrd
EOF
    chown root:"$USER_NAME" "$CONF"
    chmod 640 "$CONF"
    echo "Saved $CONF"
fi

say "     IKEA DIRIGERA hub (optional, read-only)"
OLD_HUB=$(sed -n 's/^DIRIGERA_HUB *= *//p' "$CONF")
if grep -q '^DIRIGERA_HUB' "$CONF" && [ "$RECONF" = no ]; then
    echo "Keeping: ${OLD_HUB:-not used} (run with --reconfigure to change)"
else
    ask "IKEA DIRIGERA hub address, or Enter to skip" "$OLD_HUB"
    HUB=$REPLY
    PAIR=yes
    if [ -n "$HUB" ] && [ "$HUB" = "$OLD_HUB" ] && [ -s "$ETC/dirigera.token" ]; then
        ask "Already paired with $HUB. Pair again? (y/n)" "n"
        case $REPLY in y|Y|yes|j|J|ja) ;; *) PAIR=no ;; esac
    fi
    if [ -z "$HUB" ]; then
        grep -q '^DIRIGERA_HUB' "$CONF" || echo "DIRIGERA_HUB =" >> "$CONF"
        echo "Skipped."
    elif [ "$PAIR" = yes ]; then
        "$BIN" --pair-dirigera "$HUB" ||
            echo "Pairing did not work. Try again later with: $BIN --pair-dirigera $HUB"
    fi
fi

say "     Internet speed (optional)"
OLD_DOWN=$(sed -n 's/^INTERNET_DOWN_MBIT *= *//p' "$CONF")
OLD_UP=$(sed -n 's/^INTERNET_UP_MBIT *= *//p' "$CONF")
if grep -q '^INTERNET_DOWN_MBIT' "$CONF" && [ "$RECONF" = no ]; then
    if [ "${OLD_DOWN:-0}" = 0 ] && [ "${OLD_UP:-0}" = 0 ]; then
        echo "Keeping: not set (run with --reconfigure to change)"
    else
        echo "Keeping: $OLD_DOWN/$OLD_UP Mbit/s (run with --reconfigure to change)"
    fi
else
    OLD_SPEED=""
    [ "${OLD_DOWN:-0}" != 0 ] && OLD_SPEED="$OLD_DOWN/$OLD_UP"
    ask "Your internet speed in Mbit/s as download/upload (e.g. 250/250), or Enter to skip" "$OLD_SPEED"
    DOWN=${REPLY%%/*}
    case $REPLY in */*) UP=${REPLY#*/} ;; *) UP=$DOWN ;; esac
    DOWN=$(printf '%s' "$DOWN" | tr -cd 0-9); UP=$(printf '%s' "$UP" | tr -cd 0-9)
    grep -Ev '^INTERNET_(DOWN|UP)_MBIT' "$CONF" > "$CONF.tmp"
    { cat "$CONF.tmp"; echo "INTERNET_DOWN_MBIT = ${DOWN:-0}"; echo "INTERNET_UP_MBIT = ${UP:-0}"; } > "$CONF"
    rm -f "$CONF.tmp"
    if [ "${DOWN:-0}" = 0 ] && [ "${UP:-0}" = 0 ]; then echo "Skipped."; else echo "Saved: ${DOWN:-0}/${UP:-0} Mbit/s"; fi
fi

say "4/6  Testing the connection to the router"
if ! as_user "$BIN --check"; then
    die "the test failed; fix the problem above, then run: sh $0 --reconfigure"
fi

say "5/6  Cron job and httpd"
# cron's default PATH lacks /usr/local/bin, where python3 and rrdtool live.
crontab -u "$USER_NAME" - <<EOF
# unifi-rrd, installed by install-openbsd.sh
PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin
MAILTO=root
*/5 * * * * $BIN
EOF
echo "Installed the cron job for $USER_NAME"

LOCATION='	location "/router" { block return 301 "$REQUEST_SCHEME://$HTTP_HOST/router/" }
	location "/router/*" {
		root "/unifi-rrd"
		request strip 1
	}'

if [ ! -e "$HTTPD_CONF" ]; then
    cat > "$HTTPD_CONF" <<EOF
# /etc/httpd.conf, written by unifi-rrd's install-openbsd.sh. Edit freely;
# the installer never changes this file once it exists.

server "default" {
	listen on * port 80
$LOCATION
}
EOF
    httpd -n -f "$HTTPD_CONF" >/dev/null || die "the new $HTTPD_CONF does not pass httpd -n"
    rcctl enable httpd
    rcctl restart httpd >/dev/null
    echo "Wrote $HTTPD_CONF and started httpd"
elif grep -q '"/unifi-rrd"' "$HTTPD_CONF"; then
    echo "Keeping your $HTTPD_CONF (it already serves the pages)"
else
    echo "Keeping your $HTTPD_CONF unchanged. To serve the pages, add these"
    echo "lines inside the server block you want, then run: rcctl reload httpd"
    echo
    printf '%s\n' "$LOCATION"
fi

say "6/6  First run"
as_user "$BIN" || echo "(the first run reported a problem; see above)"

IP=$(ifconfig egress 2>/dev/null | awk '$1 == "inet" { print $2; exit }')
say "Done."
echo "Open:  http://${IP:-this-server}/$URL_PATH/"
echo
echo "The graphs update every 5 minutes. Bandwidth needs two runs (10 minutes)"
echo "before it shows anything. httpd has no address filter: to keep the pages"
echo "on your LAN, block port 80 from outside in pf.conf."
