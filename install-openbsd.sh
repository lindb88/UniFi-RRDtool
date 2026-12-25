#!/bin/sh
# unifi-rrd installer for OpenBSD with httpd(8).
#
#   doas sh /path/to/UniFi-RRDtool/install-openbsd.sh
#   (or, as root: sh install.sh, which hands over to this script)
#
# Safe to run again to upgrade. Kept as they are: the settings, the API key,
# the DIRIGERA and Proxmox tokens, all collected data (RRD files) and httpd.conf.
# Run with --reconfigure to enter the settings again.
#
# The new unifi-rrd.py is only put in place after it has passed the
# connection test, so a failed upgrade leaves the running version alone.

set -eu
umask 027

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
NEWBIN=/usr/local/bin/.unifi-rrd.py.new
HTTPD_CONF=/etc/httpd.conf
URL_PATH=router

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
die()  { rm -f "$NEWBIN"; printf '\nError: %s\n' "$*" >&2; exit 1; }
ask()  { # ask "question" "default" -> answer in $REPLY
    if [ -n "$2" ]; then printf '%s [%s]: ' "$1" "$2"; else printf '%s: ' "$1"; fi
    read -r REPLY || true
    [ -n "$REPLY" ] || REPLY=$2
}
as_user() { (umask 022; su -s /bin/sh "$USER_NAME" -c "$*"); }
yes_no() { case $1 in y|Y|yes|Yes|j|J|ja|Ja) return 0 ;; *) return 1 ;; esac; }
# valid SETTING VALUE: the same checks unifi-rrd.py makes when it reads the settings
valid() {
    if out=$("$NEWBIN" --validate "$1" "$2" 2>&1); then return 0; fi
    printf '  %s\n' "${out#unifi-rrd: }" >&2
    return 1
}
setting() { sed -n "s/^$1 *= *//p" "$CONF" 2>/dev/null | head -n 1; }
# set_setting KEY VALUE: change that line where it is (or add it at the end),
# keeping every other line, the file's owner and its mode. The value is passed
# through the environment, so awk does not interpret backslashes in it.
set_setting() {
    K=$1 V=$2 awk 'BEGIN { k = ENVIRON["K"]; v = ENVIRON["V"]; done = 0 }
        $0 ~ "^" k " *=" { if (!done) { print k " = " v; done = 1 }; next }
        { print }
        END { if (!done) print k " = " v }' "$CONF" > "$CONF.new"
    cat "$CONF.new" > "$CONF"
    rm -f "$CONF.new"
}

RECONF=no
IMPORT=
while [ $# -gt 0 ]; do
    case $1 in
        --reconfigure) RECONF=yes ;;
        --import) [ $# -ge 2 ] || die "--import needs the file made by unifi-rrd.py --export"
                  IMPORT=$2; shift ;;
        *) die "unknown option $1 (options: --reconfigure, --import FILE)" ;;
    esac
    shift
done
[ -z "$IMPORT" ] || [ -f "$IMPORT" ] || die "$IMPORT not found"

[ "$(uname -s)" = OpenBSD ] || die "this installer is for OpenBSD; on Debian use install.sh"
[ "$(id -u)" = 0 ] || die "run this as root, for example: doas sh $0"
[ -f "$HERE/unifi-rrd.py" ] || die "unifi-rrd.py not found next to install-openbsd.sh"

say "1/6  Packages (python3, rrdtool)"
pkg_add -I python%3 rrdtool || die "pkg_add could not install the packages; check the messages above"
# The font the graphs use; without it rrdtool falls back to another one.
pkg_add -I dejavu-fonts >/dev/null 2>&1 || echo "note: dejavu-fonts not installed; the graphs use another font"
for cmd in rrdtool python3 ping httpd; do
    command -v "$cmd" >/dev/null 2>&1 || die "$cmd is missing after installing the packages"
done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' ||
    die "python3 is older than 3.9 ($(python3 -V 2>&1))"
echo "ok ($(python3 -V 2>&1), $(rrdtool 2>/dev/null | head -n 1 | cut -d' ' -f1-2))"

say "2/6  User, folders and permissions"
id "$USER_NAME" >/dev/null 2>&1 ||
    useradd -L daemon -g =uid -c "unifi-rrd" -d /var/empty -s /sbin/nologin "$USER_NAME"
install -d -m 755 -o "$USER_NAME" -g "$USER_NAME" "$DATA" "$WEB"
install -d -m 750 -o root -g "$USER_NAME" "$ETC"
# Files a manual run as root left behind would stop the cron job: give them back.
find "$DATA" "$WEB" -xdev ! -user "$USER_NAME" -exec chown -h "$USER_NAME:$USER_NAME" {} + 2>/dev/null || true
for f in "$CONF" "$KEY" "$ETC/dirigera.token" "$ETC/proxmox.token"; do
    [ -e "$f" ] && chown root:"$USER_NAME" "$f" && chmod 640 "$f"
done
# The new version waits here until it has passed the test in step 4.
install -o root -g bin -m 755 "$HERE/unifi-rrd.py" "$NEWBIN"
"$NEWBIN" --version >/dev/null || die "the new unifi-rrd.py does not start"
if [ -n "$IMPORT" ]; then
    echo "Importing the data, settings and keys from $IMPORT..."
    UNIFI_RRD_CONF=$CONF "$NEWBIN" --import "$IMPORT" "$DATA" ||
        die "the import failed (see above); nothing was imported"
    find "$DATA" -xdev ! -user "$USER_NAME" -exec chown -h "$USER_NAME:$USER_NAME" {} + 2>/dev/null || true
    for f in "$CONF" "$KEY" "$ETC/dirigera.token" "$ETC/proxmox.token"; do
        [ -e "$f" ] && chown root:"$USER_NAME" "$f" && chmod 640 "$f"
    done
fi
echo "ok"

say "3/6  Settings"
if [ -f "$CONF" ] && [ -s "$KEY" ] && [ "$RECONF" = no ]; then
    echo "Keeping the settings in $CONF (run with --reconfigure to change them)."
else
    OLD_CONSOLE=https://192.168.1.1
    OLD_TITLE=Router
    if [ -f "$CONF" ]; then
        OLD_CONSOLE=$(setting CONSOLE)
        OLD_TITLE=$(setting TITLE)
    fi

    while :; do
        ask "Router address (your Cloud Gateway)" "$OLD_CONSOLE"
        CONSOLE=$REPLY
        case $CONSOLE in https://*) ;; http://*) CONSOLE="https://${CONSOLE#http://}" ;; *) CONSOLE="https://$CONSOLE" ;; esac
        CONSOLE=${CONSOLE%/}
        valid CONSOLE "$CONSOLE" && break
    done

    echo "Getting the router's certificate fingerprint..."
    FP=$("$NEWBIN" --fingerprint "$CONSOLE") || die "could not reach $CONSOLE; check the address"
    valid FINGERPRINT "$FP" || die "unexpected fingerprint from $CONSOLE"
    echo "  $FP"
    ask "Is $CONSOLE your router? (y/n)" "y"
    yes_no "$REPLY" || die "stopped; run install.sh again"

    NEWKEY=yes
    if [ -s "$KEY" ]; then
        ask "Keep the API key already saved? (y/n)" "y"
        yes_no "$REPLY" && NEWKEY=no
    fi
    if [ "$NEWKEY" = yes ]; then
        echo
        echo "Create an API key in UniFi Network: Settings > Control Plane > Integrations."
        printf 'Paste the API key (not shown): '
        stty -echo 2>/dev/null || true
        read -r APIKEY || true
        stty echo 2>/dev/null || true
        echo
        APIKEY=$(printf '%s' "$APIKEY" | tr -d ' \t\r')
        [ -n "$APIKEY" ] || die "no API key given"
        case $APIKEY in *[!A-Za-z0-9._~+/=-]*) die "that does not look like an API key (unexpected characters)" ;; esac
        printf '%s\n' "$APIKEY" > "$KEY.new"
        chown root:"$USER_NAME" "$KEY.new"
        chmod 640 "$KEY.new"
        mv "$KEY.new" "$KEY"
    fi

    while :; do
        ask "Page title" "$OLD_TITLE"
        TITLE=$REPLY
        valid TITLE "$TITLE" && break
    done

    if [ -f "$CONF" ]; then
        # Reconfigure: change only these lines, keep everything else you set.
        set_setting CONSOLE "$CONSOLE"
        set_setting FINGERPRINT "$FP"
        set_setting API_KEY_FILE "$KEY"
        set_setting TITLE "$TITLE"
    else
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
    fi
    chown root:"$USER_NAME" "$CONF"
    chmod 640 "$CONF"
    echo "Saved $CONF"
fi

say "     IKEA DIRIGERA hub (optional, read-only)"
OLD_HUB=$(setting DIRIGERA_HUB)
if grep -q '^DIRIGERA_HUB' "$CONF" && [ "$RECONF" = no ]; then
    echo "Keeping: ${OLD_HUB:-not used} (run with --reconfigure to change)"
else
    while :; do
        ask "IKEA DIRIGERA hub address, or Enter to skip" "$OLD_HUB"
        HUB=$REPLY
        [ -z "$HUB" ] && break
        valid DIRIGERA_HUB "$HUB" && break
    done
    PAIR=yes
    if [ -n "$HUB" ] && [ "$HUB" = "$OLD_HUB" ] && [ -s "$ETC/dirigera.token" ]; then
        ask "Already paired with $HUB. Pair again? (y/n)" "n"
        yes_no "$REPLY" || PAIR=no
    fi
    if [ -z "$HUB" ]; then
        grep -q '^DIRIGERA_HUB' "$CONF" || set_setting DIRIGERA_HUB ""
        echo "Skipped."
    elif [ "$PAIR" = yes ]; then
        UNIFI_RRD_CONF=$CONF "$NEWBIN" --pair-dirigera "$HUB" ||
            echo "Pairing did not work. Try again later with: $BIN --pair-dirigera $HUB"
    fi
fi

say "     Proxmox VE (optional, read-only)"
OLD_PVE=$(setting PROXMOX_HOST)
if grep -q '^PROXMOX_HOST' "$CONF" && [ "$RECONF" = no ]; then
    echo "Keeping: ${OLD_PVE:-not used} (run with --reconfigure to change)"
else
    while :; do
        ask "Proxmox server address (e.g. 192.168.1.20), or Enter to skip" "$OLD_PVE"
        PVE=$REPLY
        [ -z "$PVE" ] && break
        valid PROXMOX_HOST "$PVE" && break
    done
    TRIED=$PVE
    if [ -n "$PVE" ]; then
        H=${PVE#https://}
        H=${H%/}
        case $H in
            \[*\]:*) ;;
            \[*\]) H="$H:8006" ;;
            *:*:*) H="[$H]:8006" ;;
            *:*) ;;
            *) H="$H:8006" ;;
        esac
        PVE_URL="https://$H"
        echo "Getting the Proxmox server's certificate fingerprint..."
        if PFP=$("$NEWBIN" --fingerprint "$PVE_URL") && valid PROXMOX_FINGERPRINT "$PFP"; then
            echo "  $PFP"
            echo "  (Proxmox shows it under <node> > System > Certificates)"
            ask "Is $PVE_URL your Proxmox server? (y/n)" "y"
            yes_no "$REPLY" || PVE=""
        else
            echo "Could not reach $PVE_URL."
            PVE=""
        fi
    fi
    if [ -n "$PVE" ]; then
        NEWTOK=yes
        if [ -s "$ETC/proxmox.token" ]; then
            ask "Keep the Proxmox token already saved? (y/n)" "y"
            yes_no "$REPLY" && NEWTOK=no
        fi
        if [ "$NEWTOK" = yes ]; then
            echo
            echo "Make a read-only API token. On the Proxmox server, as root:"
            echo "  pveum user add unifi-rrd@pve --comment 'rrd graphs, read-only'"
            echo "  pveum acl modify / --users unifi-rrd@pve --roles PVEAuditor"
            echo "  pveum user token add unifi-rrd@pve graphs --privsep 0"
            echo "Then paste it as:  unifi-rrd@pve!graphs=<the value the last command showed>"
            printf 'Token (not shown): '
            stty -echo 2>/dev/null || true
            read -r TOK || true
            stty echo 2>/dev/null || true
            echo
            TOK=$(printf '%s' "$TOK" | tr -d ' \t\r')
            case $TOK in
                *[!A-Za-z0-9@!=._-]*) TOK="" ;;
                *@*!*=*) ;;
                *) TOK="" ;;
            esac
            if [ -n "$TOK" ]; then
                printf '%s\n' "$TOK" > "$ETC/proxmox.token.new"
                chown root:"$USER_NAME" "$ETC/proxmox.token.new"
                chmod 640 "$ETC/proxmox.token.new"
                mv "$ETC/proxmox.token.new" "$ETC/proxmox.token"
            else
                echo "That does not look like a token (user@realm!tokenid=secret)."
                PVE=""
            fi
        fi
    fi
    if [ -n "$PVE" ]; then
        set_setting PROXMOX_HOST "$PVE"
        set_setting PROXMOX_FINGERPRINT "$PFP"
        set_setting PROXMOX_TOKEN_FILE "$ETC/proxmox.token"
        echo "Saved. The test below shows whether the token works."
    else
        grep -q '^PROXMOX_HOST' "$CONF" || set_setting PROXMOX_HOST ""
        if [ -z "$TRIED" ]; then
            echo "Skipped."
        elif [ -n "$OLD_PVE" ]; then
            echo "The Proxmox settings were not changed."
        else
            echo "Proxmox is not set up; run install.sh --reconfigure to try again."
        fi
    fi
fi

say "     Other servers and electricity prices (from the Dashboard project)"
DASHCONF=/etc/dashboard/collector.conf
DASHSSH=/var/lib/dashboard/.ssh
SSHDIR=$DATA/.ssh
if [ -f "$DASHCONF" ] && ! grep -q '^MACHINE' "$CONF"; then
    # "server <id> ssh <destination> <title>" lines; the main server itself
    # ("local") has its own, fuller page here.
    FOUND=$(awk '$1 == "server" && $3 == "ssh" && NF >= 4 {
                 t = ""; for (i = 5; i <= NF; i++) t = t (t == "" ? "" : " ") $i
                 print $2 " " $4 (t == "" ? "" : " " t) }' "$DASHCONF")
    if [ -n "$FOUND" ]; then
        echo "The Dashboard project polls these servers:"
        printf '%s\n' "$FOUND" | sed 's/^/  /'
        ask "Poll them from here instead? The Dashboard keeps running until you remove it (y/n)" "y"
        if yes_no "$REPLY"; then
            printf '%s\n' "$FOUND" | while read -r LINE; do
                if valid MACHINE "$LINE"; then
                    printf 'MACHINE = %s\n' "$LINE" >> "$CONF"
                    echo "  added: $LINE"
                fi
            done
            # The Dashboard collector's key is the one the servers accept, so
            # nothing has to change on them.
            if [ -f "$DASHSSH/id_ed25519" ] && [ ! -f "$SSHDIR/id_ed25519" ]; then
                install -d -o "$USER_NAME" -g "$USER_NAME" -m 0700 "$SSHDIR"
                for F in id_ed25519 id_ed25519.pub known_hosts config; do
                    [ -f "$DASHSSH/$F" ] || continue
                    case $F in
                        config) sed "s|/var/lib/dashboard/\.ssh|$SSHDIR|g" "$DASHSSH/$F" > "$SSHDIR/$F" ;;
                        *) cp "$DASHSSH/$F" "$SSHDIR/$F" ;;
                    esac
                    chown "$USER_NAME:$USER_NAME" "$SSHDIR/$F"
                    chmod 0600 "$SSHDIR/$F"
                done
                echo "Copied the Dashboard collector's SSH key and known hosts to $SSHDIR."
            elif [ ! -f "$SSHDIR/id_ed25519" ]; then
                echo "No SSH key found: run agent/deploy-agent.sh for each server (see agent/README.md)."
            fi
        fi
    fi
elif grep -q '^MACHINE' "$CONF"; then
    echo "Servers: $(grep -c '^MACHINE' "$CONF") in $CONF (add more with agent/deploy-agent.sh)"
fi

OLD_ZONE=$(setting ELECTRICITY_ZONE)
if grep -q '^ELECTRICITY_ZONE' "$CONF" && [ "$RECONF" = no ]; then
    echo "Electricity prices: ${OLD_ZONE:-not used} (run with --reconfigure to change)"
else
    DEF=$OLD_ZONE
    if [ -z "$DEF" ] && [ -f "$DASHCONF" ]; then
        DEF=$(awk '$1 == "electricity" && NF >= 3 { print $3; exit }' "$DASHCONF")
    fi
    while :; do
        ask "Electricity price area for spot prices (SE1, SE2, SE3, SE4, or none)" "${DEF:-none}"
        ZONE=$(printf '%s' "$REPLY" | tr 'a-z' 'A-Z')
        case $ZONE in NONE|OFF|"") ZONE=""; break ;; esac
        valid ELECTRICITY_ZONE "$ZONE" && break
    done
    set_setting ELECTRICITY_ZONE "$ZONE"
    if [ -n "$ZONE" ]; then
        echo "Saved. Price history back to November 2022 fills in over the first few hours."
    fi
fi

say "     Internet speed (optional)"
OLD_DOWN=$(setting INTERNET_DOWN_MBIT)
OLD_UP=$(setting INTERNET_UP_MBIT)
if grep -q '^INTERNET_DOWN_MBIT' "$CONF" && [ "$RECONF" = no ]; then
    if [ "${OLD_DOWN:-0}" = 0 ] && [ "${OLD_UP:-0}" = 0 ]; then
        echo "Keeping: not set (run with --reconfigure to change)"
    else
        echo "Keeping: $OLD_DOWN/$OLD_UP Mbit/s (run with --reconfigure to change)"
    fi
else
    OLD_SPEED=""
    [ "${OLD_DOWN:-0}" != 0 ] && OLD_SPEED="$OLD_DOWN/$OLD_UP"
    while :; do
        ask "Your internet speed in Mbit/s as download/upload (e.g. 250/250), or Enter to skip" "$OLD_SPEED"
        case $REPLY in
            "") DOWN=0; UP=0 ;;
            */*) DOWN=${REPLY%%/*}; UP=${REPLY#*/} ;;
            *) DOWN=$REPLY; UP=$REPLY ;;
        esac
        valid INTERNET_DOWN_MBIT "$DOWN" && valid INTERNET_UP_MBIT "$UP" && break
    done
    set_setting INTERNET_DOWN_MBIT "$DOWN"
    set_setting INTERNET_UP_MBIT "$UP"
    if [ "$DOWN" = 0 ] && [ "$UP" = 0 ]; then echo "Skipped."; else echo "Saved: $DOWN/$UP Mbit/s"; fi
fi

say "4/6  Testing the connection to the router (with the new version)"
chown root:"$USER_NAME" "$CONF"
chmod 640 "$CONF"
if ! as_user "$NEWBIN --check"; then
    die "the test failed; nothing was changed in the running version. Fix the problem above, then run: sh $0 --reconfigure"
fi
mv "$NEWBIN" "$BIN"
echo "Installed $BIN"

say "5/6  Cron job and httpd"
# cron's default PATH lacks /usr/local/bin, where python3 and rrdtool live.
crontab -u "$USER_NAME" - <<EOF
# unifi-rrd, installed by install-openbsd.sh
PATH=/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin
MAILTO=root
*/5 * * * * $BIN
EOF
echo "Installed the cron job for $USER_NAME"

# --- web address ----------------------------------------------------------
OLD_SITE=$(setting SITE_NAME)
if grep -q '^SITE_NAME' "$CONF" && [ "$RECONF" = no ]; then
    SITE=$OLD_SITE
    echo "Web address: ${SITE:-http://this-server/$URL_PATH/} (run with --reconfigure to change)"
else
    while :; do
        ask "Web address for the pages (a host name like status.example.net, or none for http://this-server/$URL_PATH/)" "${OLD_SITE:-none}"
        SITE=$REPLY
        case $SITE in none|NONE|"") SITE=""; break ;; esac
        valid SITE_NAME "$SITE" && break
    done
    set_setting SITE_NAME "$SITE"
fi

if [ -n "$SITE" ]; then
    # The pages at the site's root. The web folder only holds pages and
    # graphs (the data is in /var/db/unifi-rrd); hide files being written.
    SERVE='	root "/unifi-rrd"
	directory index "index.html"
	location "*.tmp" { block return 404 }'
    ACME_LOC='	location "/.well-known/acme-challenge/*" {
		root "/acme"
		request strip 2
	}'
else
    SERVE='	location "/router" { block return 301 "$REQUEST_SCHEME://$HTTP_HOST/router/" }
	location "/router/*" {
		root "/unifi-rrd"
		request strip 1
	}'
fi

write_httpd() { # write_httpd with-tls(yes|no)
    {
        echo "# /etc/httpd.conf, written by unifi-rrd's install-openbsd.sh. Edit freely;"
        echo "# the installer never changes this file once it exists."
        echo
        if [ -n "$SITE" ]; then
            printf 'server "%s" {\n\tlisten on * port 80\n%s\n%s\n}\n' "$SITE" "$ACME_LOC" "$SERVE"
            if [ "$1" = yes ]; then
                printf '\nserver "%s" {\n\tlisten on * tls port 443\n\ttls {\n' "$SITE"
                printf '\t\tcertificate "/etc/ssl/%s.fullchain.pem"\n' "$SITE"
                printf '\t\tkey "/etc/ssl/private/%s.key"\n\t}\n' "$SITE"
                printf '%s\n}\n' "$SERVE"
            fi
        else
            printf 'server "default" {\n\tlisten on * port 80\n%s\n}\n' "$SERVE"
        fi
    } > "$HTTPD_CONF.new"
    httpd -n -f "$HTTPD_CONF.new" >/dev/null || { rm -f "$HTTPD_CONF.new"; die "the new httpd.conf does not pass httpd -n"; }
    mv "$HTTPD_CONF.new" "$HTTPD_CONF"
}

if [ ! -e "$HTTPD_CONF" ]; then
    write_httpd no
    rcctl enable httpd
    rcctl restart httpd >/dev/null
    echo "Wrote $HTTPD_CONF and started httpd"
    if [ -n "$SITE" ]; then
        echo
        echo "HTTPS needs a certificate. acme-client can get a free one from Let's Encrypt:"
        echo "$SITE must point at this server and port 80 must reach it from the internet."
        echo "(Behind Cloudflare's proxy: set the DNS record to 'DNS only' while it runs,"
        echo "or answer n and use Cloudflare's own certificate; see the README.)"
        ask "Get a certificate for $SITE now? (y/n)" "y"
        if yes_no "$REPLY"; then
            if ! grep -q "^domain $SITE " /etc/acme-client.conf 2>/dev/null; then
                grep -q '^authority letsencrypt ' /etc/acme-client.conf 2>/dev/null || cat >> /etc/acme-client.conf <<ACME
authority letsencrypt {
	api url "https://acme-v02.api.letsencrypt.org/directory"
	account key "/etc/acme/letsencrypt-privkey.pem"
}
ACME
                cat >> /etc/acme-client.conf <<ACME

domain $SITE {
	domain key "/etc/ssl/private/$SITE.key"
	domain full chain certificate "/etc/ssl/$SITE.fullchain.pem"
	sign with letsencrypt
}
ACME
                acme-client -n >/dev/null || die "/etc/acme-client.conf does not pass acme-client -n"
            fi
            install -d -m 755 /var/www/acme
            if acme-client -v "$SITE"; then
                write_httpd yes
                rcctl reload httpd >/dev/null
                # renew when due; acme-client exits 0 only when it got a new one
                if ! crontab -l 2>/dev/null | grep -q "acme-client $SITE"; then
                    (crontab -l 2>/dev/null; echo "~ ~ * * * acme-client $SITE && rcctl reload httpd") | crontab -
                fi
                echo "HTTPS is on: https://$SITE/ (renewed automatically by root's crontab)"
            else
                echo "No certificate yet (see above); the pages are on http://$SITE/ meanwhile."
                echo "Try again later with: acme-client -v $SITE, then run install-openbsd.sh --reconfigure"
            fi
        fi
    fi
elif grep -q '"/unifi-rrd"' "$HTTPD_CONF"; then
    echo "Keeping your $HTTPD_CONF (it already serves the pages)"
else
    echo "Keeping your $HTTPD_CONF unchanged. To serve the pages, add this, then run: rcctl reload httpd"
    echo
    if [ -n "$SITE" ]; then
        printf 'server "%s" {\n\tlisten on * port 80\n%s\n%s\n}\n' "$SITE" "$ACME_LOC" "$SERVE"
    else
        printf '%s\n' "$SERVE"
    fi
fi

say "6/6  First run and health check"
as_user "$BIN" || echo "(the first run reported a problem; see above)"
as_user "$BIN --health" || true

IP=$(ifconfig egress 2>/dev/null | awk '$1 == "inet" { print $2; exit }')
say "Done."
if [ -n "$SITE" ]; then
    if [ -f "/etc/ssl/$SITE.fullchain.pem" ]; then echo "Open:  https://$SITE/"; else echo "Open:  http://$SITE/"; fi
    echo "On the LAN also: http://${IP:-this-server}/"
else
    echo "Open:  http://${IP:-this-server}/$URL_PATH/"
fi
echo
echo "The graphs update every 5 minutes. Bandwidth needs two runs (10 minutes)"
echo "before it shows anything. httpd has no address filter: the pages are"
echo "public if ports 80/443 reach this server from the internet. Check everything with:"
echo "  doas -u $USER_NAME $BIN --health"
