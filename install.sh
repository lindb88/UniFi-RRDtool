#!/bin/sh
# unifi-rrd installer for Debian (12 or 13) with Apache.
# On OpenBSD this runs install-openbsd.sh instead.
#
#   su -                                # become root (the dash matters)
#   sh /path/to/UniFi-RRDtool/install.sh
#
# Safe to run again to upgrade. Kept as they are: the settings, the API key,
# the DIRIGERA and Proxmox tokens, all collected data (RRD files) and the Apache config.
# Run with --reconfigure to enter the settings again.
#
# The new unifi-rrd.py is only put in place after it has passed the
# connection test, so a failed upgrade leaves the running version alone.

set -eu
umask 027

# On OpenBSD, hand over to the OpenBSD installer.
if [ "$(uname -s)" = OpenBSD ]; then
    exec sh "$(dirname "$0")/install-openbsd.sh" "$@"
fi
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
NEWBIN=/usr/local/bin/.unifi-rrd.py.new
URL_PATH=router

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
die()  { rm -f "$NEWBIN"; printf '\nError: %s\n' "$*" >&2; exit 1; }
ask()  { # ask "question" "default" -> answer in $REPLY
    if [ -n "$2" ]; then printf '%s [%s]: ' "$1" "$2"; else printf '%s: ' "$1"; fi
    read -r REPLY || true
    [ -n "$REPLY" ] || REPLY=$2
}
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
ROLE_ARG=
ALLOW_KEY=
PROTECT=no
HOMEPAGE=
while [ $# -gt 0 ]; do
    case $1 in
        --reconfigure) RECONF=yes ;;
        --import) [ $# -ge 2 ] || die "--import needs the file made by unifi-rrd.py --export"
                  IMPORT=$2; shift ;;
        --display) ROLE_ARG=display ;;
        --collector) ROLE_ARG=collector ;;
        --allow-collector) [ $# -ge 2 ] || die "--allow-collector needs the collector's public key line"
                  ALLOW_KEY=$2; shift ;;
        --protect) PROTECT=yes ;;
        --homepage) [ $# -ge 2 ] || die "--homepage needs the site's name, e.g. --homepage example.net"
                  HOMEPAGE=$2; shift ;;
        *) die "unknown option $1 (options: --reconfigure, --import FILE, --display, --collector, --allow-collector KEY, --protect, --homepage SITE)" ;;
    esac
    shift
done
[ -z "$IMPORT" ] || [ -f "$IMPORT" ] || die "$IMPORT not found"

# On a display machine, the collector at home logs in as this user, whose key
# can only write into $DATA/home with rrsync (see the README).
RECV=unifi-rrd-in
RECV_HOME=/var/lib/unifi-rrd-in
HOME_DATA=$DATA/home

[ "$(id -u)" = 0 ] || die "run this as root: first 'su -' (with the dash), then 'sh $0'"
[ -f "$HERE/unifi-rrd.py" ] || die "unifi-rrd.py not found next to install.sh"
[ -f "$HERE/unifi-rrd.cron" ] && [ -f "$HERE/firewall-count.sh" ] && [ -f "$HERE/apache-unifi-rrd-hosts.conf" ] && [ -f "$HERE/apache-unifi-rrd.conf" ] && [ -f "$HERE/apache-unifi-rrd-site.conf" ] ||
    die "unifi-rrd.cron, firewall-count.sh or an apache-unifi-rrd*.conf is missing next to install.sh"

# --homepage SITE: put homepage/index.html on another site of this Apache, with
# live numbers from here (only what public_status() in unifi-rrd.py picks).
if [ -n "$HOMEPAGE" ]; then
    [ -f "$CONF" ] || die "run install.sh without options first"
    [ -f "$HERE/homepage/index.html" ] || die "homepage/index.html is missing next to install.sh"
    grep -q '^PUBLIC_FILE = ' "$BIN" 2>/dev/null || die "update first: run install.sh without options, then this again"
    # The site's own folder, from Apache's enabled sites; not one it shares.
    DOC=$(python3 -I - "$HOMEPAGE" /etc/apache2/sites-enabled <<'EOF'
import glob, os, re, sys
want, mine, others = sys.argv[1].lower(), set(), set()
for conf in glob.glob(os.path.join(sys.argv[2], "*")):
    text = open(conf, errors="replace").read()
    for block in re.findall(r"^\s*<VirtualHost[^>]*>(.*?)^\s*</VirtualHost>", text, re.S | re.M | re.I):
        name = re.search(r"^\s*ServerName\s+(\S+)", block, re.M | re.I)
        root = re.search(r'^\s*DocumentRoot\s+"?([^"\s]+)', block, re.M | re.I)
        if root and name:
            same = name.group(1).lower().split(":")[0] == want
            (mine if same else others).add(os.path.normpath(root.group(1)))
if len(mine) != 1:
    sys.exit("found %d folders for the site %s in Apache's enabled sites" % (len(mine), want))
if mine & others:
    sys.exit("%s is also another site's folder" % mine.pop())
print(mine.pop())
EOF
    ) || die "could not tell which folder $HOMEPAGE uses (see above)"
    [ -d "$DOC" ] || die "$DOC does not exist"

    say "Page for $HOMEPAGE in $DOC"
    if [ -e "$DOC/index.html" ] && ! cmp -s "$HERE/homepage/index.html" "$DOC/index.html"; then
        install -d -m 750 /var/backups/unifi-rrd
        OLD=/var/backups/unifi-rrd/$HOMEPAGE-index.html.$(date +%Y%m%d-%H%M%S)
        cp -p "$DOC/index.html" "$OLD"
        echo "The old page is saved as $OLD"
    fi
    install -m 644 "$HERE/homepage/index.html" "$DOC/index.html"
    # Only this folder is writable for unifi-rrd, not the site.
    install -d -m 755 -o "$USER_NAME" -g "$USER_NAME" "$DOC/live"
    set_setting PUBLIC_FILE "$DOC/live/now.json"
    runuser -u "$USER_NAME" -- "$BIN" || echo "(the run reported a problem; see above)"
    [ -s "$DOC/live/now.json" ] || die "the page is there, but its numbers were not written (see: $BIN --health)"
    page=$(curl -skL --max-time 15 --resolve "$HOMEPAGE:443:127.0.0.1" --resolve "$HOMEPAGE:80:127.0.0.1" "http://$HOMEPAGE/" || true)
    nums=$(curl -skL --max-time 15 --resolve "$HOMEPAGE:443:127.0.0.1" --resolve "$HOMEPAGE:80:127.0.0.1" "http://$HOMEPAGE/live/now.json" || true)
    case $page in *live/now.json*) ;; *) die "Apache does not show the new page at $HOMEPAGE (is there an index.php in $DOC?)" ;; esac
    case $nums in *'"servers"'*) ;; *) die "Apache shows the page but not $HOMEPAGE/live/now.json" ;; esac
    echo "Done and checked: https://$HOMEPAGE/ (numbers renewed every 5 minutes)"
    exit 0
fi

# --protect: the pages need a password, except from home (whose addresses
# the collector reports; home-access.py turns them into Apache's rule).
ACCESS_CONF=/etc/apache2/unifi-rrd-access.conf
HOME_RULE=/etc/apache2/unifi-rrd-home.conf
HTPASSWD=/etc/apache2/unifi-rrd.htpasswd
HOME_ACCESS=/usr/local/lib/unifi-rrd/home-access
HOME_CRON="1-59/5 * * * * root $HOME_ACCESS $HOME_DATA/home-address.json $HOME_RULE"
# Cloudflare's proxies (www.cloudflare.com/ips, last changed Sep 2023); the
# current list is fetched when --protect runs and this is the fallback.
CF_RANGES="173.245.48.0/20 103.21.244.0/22 103.22.200.0/22 103.31.4.0/22 141.101.64.0/18
108.162.192.0/18 190.93.240.0/20 188.114.96.0/20 197.234.240.0/22 198.41.128.0/17
162.158.0.0/15 104.16.0.0/13 104.24.0.0/14 172.64.0.0/13 131.0.72.0/22
2400:cb00::/32 2606:4700::/32 2803:f800::/32 2405:b500::/32 2405:8100::/32 2a06:98c0::/29 2c0f:f248::/32"

if [ "$PROTECT" = yes ]; then
    [ "$(setting ROLE)" = display ] || die "--protect is for the display machine (ROLE = display in $CONF)"
    SITE_FILES=
    for f in /etc/apache2/sites-available/unifi-rrd.conf /etc/apache2/sites-available/unifi-rrd-le-ssl.conf; do
        [ -f "$f" ] && SITE_FILES="$SITE_FILES $f"
    done
    [ -n "$SITE_FILES" ] || die "no Apache site for the pages (install with SITE_NAME first)"
    [ -f "$HERE/home-access.py" ] && [ -f "$HERE/apache-unifi-rrd-access.conf" ] && [ -f "$HERE/fail2ban/jail.conf" ] ||
        die "home-access.py, apache-unifi-rrd-access.conf or fail2ban/ is missing next to install.sh"

    say "Password from the internet, none from home"
    # 1. Behind Cloudflare, the visitor's address is in CF-Connecting-IP; it is
    #    believed only on connections that come from Cloudflare's own addresses.
    ranges=
    if command -v curl >/dev/null 2>&1; then
        ranges=$( { curl -fsS --max-time 15 https://www.cloudflare.com/ips-v4; echo;
                    curl -fsS --max-time 15 https://www.cloudflare.com/ips-v6; echo; } 2>/dev/null |
                  grep -E '^[0-9a-fA-F:.]+/[0-9]{1,3}$' || true)
    fi
    if [ "$(printf '%s\n' "$ranges" | grep -c /)" -lt 10 ]; then
        echo "(could not fetch Cloudflare's address list; using the built-in one)"
        ranges=$CF_RANGES
    fi
    {
        echo "# Installed by install.sh --protect: the visitor's real address behind"
        echo "# Cloudflare's proxy, believed only from Cloudflare's addresses below."
        echo "RemoteIPHeader CF-Connecting-IP"
        for r in $ranges; do echo "RemoteIPTrustedProxy $r"; done
    } > /etc/apache2/conf-available/unifi-rrd-cloudflare.conf
    chmod 644 /etc/apache2/conf-available/unifi-rrd-cloudflare.conf
    a2enmod -q remoteip headers auth_basic authn_file authz_user >/dev/null
    a2enconf -q unifi-rrd-cloudflare >/dev/null

    # 2. The users and passwords (bcrypt), readable by Apache only.
    if [ -s "$HTPASSWD" ]; then
        echo "Keeping the users in $HTPASSWD (add or change one: htpasswd -B $HTPASSWD NAME)"
    else
        ask "User name for the pages" "status"
        echo "Choose its password (typed twice, not shown):"
        htpasswd -c -B "$HTPASSWD" "$REPLY" || die "htpasswd failed; nothing was changed in Apache's sites"
    fi
    chown root:www-data "$HTPASSWD"
    chmod 640 "$HTPASSWD"

    # 3. The rule, and the job that keeps home's addresses in it up to date.
    install -m 644 "$HERE/apache-unifi-rrd-access.conf" "$ACCESS_CONF"
    [ -f "$HOME_RULE" ] || printf '# (no report from home yet: everyone needs the password)\n' > "$HOME_RULE"
    chmod 644 "$HOME_RULE"
    install -d -m 755 -o root -g root /usr/local/lib/unifi-rrd
    install -m 755 -o root -g root "$HERE/home-access.py" "$HOME_ACCESS"
    grep -qxF "$HOME_CRON" /etc/cron.d/unifi-rrd 2>/dev/null || echo "$HOME_CRON" >> /etc/cron.d/unifi-rrd

    # 4. The sites use the rule instead of "Require all granted" (backups kept).
    stamp=$(date +%Y%m%d-%H%M%S)
    # Only live lines count: the file's comments mention both.
    for f in $SITE_FILES; do
        grep -Eq "^[[:space:]]*(Include $ACCESS_CONF|Require all granted)" "$f" ||
            die "$f has no 'Require all granted' to replace; add 'Include $ACCESS_CONF' in its <Directory> yourself"
    done
    for f in $SITE_FILES; do
        grep -Eq '^[[:space:]]*Require all granted' "$f" || continue
        cp -p "$f" "$f.bak-$stamp"
        sed -i "s|^\\([[:space:]]*\\)Require all granted.*|\\1Include $ACCESS_CONF|" "$f"
    done
    "$HOME_ACCESS" "$HOME_DATA/home-address.json" "$HOME_RULE" >/dev/null 2>&1 || true
    if apache2ctl configtest >/dev/null 2>&1; then
        systemctl reload apache2
    else
        for f in $SITE_FILES; do [ -f "$f.bak-$stamp" ] && mv "$f.bak-$stamp" "$f"; done
        a2disconf -q unifi-rrd-cloudflare
        apache2ctl configtest || true
        die "Apache did not accept it (see above); the sites were put back as they were"
    fi
    # 5. Wrong passwords: 3 within an hour is a ban, longer each time.
    bans=no
    if ! command -v fail2ban-client >/dev/null 2>&1; then
        # Debian's package also starts guarding SSH. That is not what was
        # asked for (and could lock someone out), so a new install doesn't.
        install -d -m 755 /etc/fail2ban/jail.d
        printf '# Written by unifi-rrd install.sh when it installed fail2ban: remove this\n# file to let fail2ban guard SSH too.\n[sshd]\nenabled = false\n' \
            > /etc/fail2ban/jail.d/unifi-rrd-no-sshd.conf
        chmod 644 /etc/fail2ban/jail.d/unifi-rrd-no-sshd.conf
        apt-get install -y fail2ban >/dev/null || echo "WARNING: could not install fail2ban"
    fi
    if command -v fail2ban-client >/dev/null 2>&1; then
        install -m 644 "$HERE/fail2ban/filter.conf" /etc/fail2ban/filter.d/unifi-rrd.conf
        install -m 644 "$HERE/fail2ban/action.conf" /etc/fail2ban/action.d/unifi-rrd.conf
        install -m 644 "$HERE/fail2ban/jail.conf" /etc/fail2ban/jail.d/unifi-rrd.conf
        install -d -m 755 /etc/fail2ban/fail2ban.d
        install -m 644 "$HERE/fail2ban/memory.conf" /etc/fail2ban/fail2ban.d/unifi-rrd.conf
        [ -e /var/log/apache2/unifi-rrd-error.log ] ||
            install -m 640 -o root -g adm /dev/null /var/log/apache2/unifi-rrd-error.log
        systemctl enable fail2ban >/dev/null 2>&1 || true
        systemctl restart fail2ban || true
        for i in 1 2 3 4 5 6 7 8 9 10; do
            fail2ban-client status unifi-rrd >/dev/null 2>&1 && { bans=yes; break; }
            sleep 1
        done
    fi
    # Ask for the page as a stranger would (this machine is not home).
    sleep 2
    P_SITE=$(setting SITE_NAME)
    code=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 15 --resolve "$P_SITE:443:127.0.0.1" "https://$P_SITE/" || true)
    [ "$code" = 401 ] ||
        die "the page answered '$code' without a password instead of 401: it may still be PUBLIC. Send this message and $SITE_FILES (backups: *.bak-$stamp)"
    echo "Checked: without a password the page is refused (401)."
    if [ "$bans" = yes ]; then
        echo "Bans on: 3 wrong passwords within an hour = 1 hour out, doubling each time (at most 30 days)."
    else
        echo "WARNING: the password works, but bans are OFF: fail2ban is not running the unifi-rrd jail."
        echo "  See why: journalctl -u fail2ban -n 20 --no-pager"
    fi
    echo "Done: from the internet the pages ask for a password; from home they don't,"
    echo "once the collector has sent home's address (within 5 minutes, after it is updated)."
    echo "Now home: $(grep '^Require' "$HOME_RULE" || echo 'not known yet')"
    exit 0
fi

if [ -n "$ALLOW_KEY" ]; then
    # On the display machine: let the collector at home send its data.
    id "$RECV" >/dev/null 2>&1 || die "$RECV not found: install this machine with 'sh $0 --display' first"
    RRSYNC=$(command -v rrsync || true)
    [ -n "$RRSYNC" ] || die "rrsync not found (it comes with rsync 3.2.4 and newer: apt install rsync)"
    case $ALLOW_KEY in
        "ssh-ed25519 "*|"ssh-rsa "*|"ecdsa-sha2-"*) ;;
        *) die "that is not an SSH public key line (it starts with ssh-ed25519)" ;;
    esac
    case $ALLOW_KEY in *[!A-Za-z0-9\ +/=@._:-]*) die "unexpected characters in the key line" ;; esac
    install -d -m 700 -o "$RECV" -g "$RECV" "$RECV_HOME/.ssh"
    printf 'command="%s -wo -no-del %s",restrict %s\n' "$RRSYNC" "$HOME_DATA" "$ALLOW_KEY" \
        > "$RECV_HOME/.ssh/authorized_keys"
    chown "$RECV:$RECV" "$RECV_HOME/.ssh/authorized_keys"
    chmod 600 "$RECV_HOME/.ssh/authorized_keys"
    echo "The collector may now send its data here (write-only, into $HOME_DATA)."
    echo "If sshd has AllowUsers or AllowGroups, add $RECV there."
    exit 0
fi

ROLE=${ROLE_ARG:-$(setting ROLE)}
ROLE=${ROLE:-all}
case $ROLE in all|collector|display) ;; *) die "ROLE in $CONF must be all, collector or display" ;; esac
[ "$ROLE" = all ] || echo "This machine: $ROLE (see 'A collector at home and the pages on a VPS' in the README)"

say "1/6  Packages (rrdtool, apache2, python3, ping)"
apt-get install -y rrdtool apache2 python3 fonts-dejavu-core iputils-ping rsync acl >/dev/null ||
    die "apt-get could not install the packages; check the messages above"
for cmd in rrdtool python3 ping a2enconf; do
    command -v "$cmd" >/dev/null 2>&1 || die "$cmd is missing after installing the packages"
done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' ||
    die "python3 is older than 3.9 ($(python3 -V 2>&1)); Debian 12 or newer is needed"
echo "ok ($(python3 -V 2>&1), $(rrdtool 2>/dev/null | head -n 1 | cut -d' ' -f1-2))"

say "2/6  User, folders and permissions"
id "$USER_NAME" >/dev/null 2>&1 ||
    useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin "$USER_NAME"
install -d -m 755 -o "$USER_NAME" -g "$USER_NAME" "$DATA" "$WEB"
install -d -m 750 -o root -g "$USER_NAME" "$ETC"
# Requests per site: let the service user read Apache's logs, and only those
# (an ACL, inherited by the files logrotate creates), not every log in adm.
if [ -d /var/log/apache2 ] && command -v setfacl >/dev/null 2>&1; then
    setfacl -m "u:$USER_NAME:rx" /var/log/apache2 &&
        setfacl -d -m "u:$USER_NAME:r" /var/log/apache2 &&
        find /var/log/apache2 -maxdepth 1 -type f -name '*.log' -exec setfacl -m "u:$USER_NAME:r" {} + &&
        echo "$USER_NAME may read Apache's logs (to count requests per site)"
fi
if [ "$ROLE" = display ]; then
    id "$RECV" >/dev/null 2>&1 ||
        useradd --system --home-dir "$RECV_HOME" --create-home --shell /bin/sh "$RECV"
    install -d -m 755 -o "$RECV" -g "$RECV" "$HOME_DATA"
fi
# Files a manual run as root left behind would stop the cron job: give them back
# (not the collector's folder on a display machine: that is $RECV's).
find "$DATA" "$WEB" -xdev -path "$HOME_DATA" -prune -o ! -user "$USER_NAME" \
    -exec chown -h "$USER_NAME:$USER_NAME" {} + 2>/dev/null || true
for f in "$CONF" "$KEY" "$ETC/dirigera.token" "$ETC/proxmox.token"; do
    [ -e "$f" ] && chown root:"$USER_NAME" "$f" && chmod 640 "$f"
done
# The new version waits here until it has passed the test in step 4.
install -m 755 "$HERE/unifi-rrd.py" "$NEWBIN"
"$NEWBIN" --version >/dev/null || die "the new unifi-rrd.py does not start"
if [ -n "$IMPORT" ]; then
    echo "Importing the data, settings and keys from $IMPORT..."
    IMPORT_AS=
    [ "$ROLE" = display ] && IMPORT_AS=--display
    UNIFI_RRD_CONF=$CONF "$NEWBIN" --import "$IMPORT" "$DATA" $IMPORT_AS ||
        die "the import failed (see above); nothing was imported"
    find "$DATA" -xdev -path "$HOME_DATA" -prune -o ! -user "$USER_NAME" \
        -exec chown -h "$USER_NAME:$USER_NAME" {} + 2>/dev/null || true
    for f in "$CONF" "$KEY" "$ETC/dirigera.token" "$ETC/proxmox.token"; do
        [ -e "$f" ] && chown root:"$USER_NAME" "$f" && chmod 640 "$f"
    done
fi
echo "ok"

say "3/6  Settings"
if [ "$ROLE" = display ]; then
    if [ ! -f "$CONF" ]; then
        while :; do
            ask "Page title" "Hemma"
            TITLE=$REPLY
            valid TITLE "$TITLE" && break
        done
        cat > "$CONF" <<EOF
# unifi-rrd settings for a display machine, written by install.sh. Edit freely.
# The UniFi, IKEA and Proxmox data arrives in $HOME_DATA from the collector.
ROLE = display
DATA_DIR = $DATA
RRD_FILE = $HOME_DATA/router.rrd
POE_RRD_FILE = $HOME_DATA/poe.rrd
FLOWS_RRD_FILE = $HOME_DATA/flows.rrd
INTERNET_RRD_FILE = $HOME_DATA/internet.rrd
APPS_RRD_FILE = $HOME_DATA/apps.rrd
SERVER_PAGE = 1
TITLE = $TITLE
EOF
    else
        set_setting ROLE display
        echo "Keeping the settings in $CONF"
    fi
    chown root:"$USER_NAME" "$CONF"
    chmod 640 "$CONF"
    OLD_SITE=$(setting SITE_NAME)
    if [ -z "$OLD_SITE" ] || [ "$RECONF" = yes ]; then
        while :; do
            ask "Web address for the pages (e.g. status.example.net)" "$OLD_SITE"
            SITE=$REPLY
            [ -n "$SITE" ] && valid SITE_NAME "$SITE" && break
        done
        set_setting SITE_NAME "$SITE"
    fi
elif [ -f "$CONF" ] && [ -s "$KEY" ] && [ "$RECONF" = no ]; then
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
# unifi-rrd settings, written by install.sh. Edit freely.
CONSOLE = $CONSOLE
FINGERPRINT = $FP
API_KEY_FILE = $KEY
TITLE = $TITLE
# PoE budget in watts if the switch reports none (None = no budget line)
POE_BUDGET = 60
EOF
    fi
    chown root:"$USER_NAME" "$CONF"
    chmod 640 "$CONF"
    echo "Saved $CONF"
fi

if [ "$ROLE" != display ]; then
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

fi   # not on a display machine

if [ "$ROLE" = collector ]; then
    # The display machine fetches the prices and polls the servers on the
    # internet itself; this machine polls the ones on the home LAN (add them
    # with agent/deploy-agent.sh) and sends them with the rest.
    if grep -q '^ELECTRICITY_ZONE' "$CONF"; then
        sed 's/^\(ELECTRICITY_ZONE *=.*\)$/# \1    (fetched by the display machine now)/' "$CONF" > "$CONF.new"
        cat "$CONF.new" > "$CONF"
        rm -f "$CONF.new"
        echo "Electricity prices are fetched by the display machine now (commented out here)."
    fi
    if grep -q '^MACHINE' "$CONF"; then
        echo "Servers this machine polls now:"
        grep '^MACHINE' "$CONF" | sed 's/^MACHINE *= */  /'
        echo "Servers on the internet are better polled by the display machine (it took them over"
        echo "with --import); keep here only those on the home LAN."
        while :; do
            ask "Which of them stay here? Their ids separated by spaces, or none" "none"
            KEEP=$REPLY
            [ "$KEEP" = none ] && KEEP=
            BAD=
            for ID in $KEEP; do grep -q "^MACHINE *= *$ID " "$CONF" || BAD="$BAD $ID"; done
            [ -z "$BAD" ] && break
            echo "  no MACHINE line with the id:$BAD"
        done
        awk -v keep=" $KEEP " '
            /^MACHINE *=/ { split($0, a, "="); split(a[2], w, " ")
                            if (index(keep, " " w[1] " ") == 0) { print "# " $0 "    (on the display machine now)"; next } }
            { print }' "$CONF" > "$CONF.new"
        cat "$CONF.new" > "$CONF"
        rm -f "$CONF.new"
    fi
    say "     Sending the data to the display machine"
    OLD_PUSH=$(setting PUSH_TO)
    if [ -z "$OLD_PUSH" ] || [ "$RECONF" = yes ] || [ "$ROLE_ARG" = collector ]; then
        while :; do
            ask "The display machine's receiving login (e.g. unifi-rrd-in@status.example.net, :port if not 22)" "$OLD_PUSH"
            PUSH=$REPLY
            [ -n "$PUSH" ] && valid PUSH_TO "$PUSH" && break
        done
        set_setting PUSH_TO "$PUSH"
        set_setting ROLE collector
        SSHDIR=$DATA/.ssh
        if [ ! -f "$SSHDIR/id_ed25519" ]; then
            install -d -o "$USER_NAME" -g "$USER_NAME" -m 0700 "$SSHDIR"
            runuser -u "$USER_NAME" -- ssh-keygen -q -t ed25519 -N '' -f "$SSHDIR/id_ed25519" \
                -C "$USER_NAME@$(hostname -s)"
        fi
        echo
        echo "On the display machine, in the folder with install.sh, as root, allow this collector:"
        echo
        echo "  sh install.sh --allow-collector '$(cat "$SSHDIR/id_ed25519.pub")'"
        echo
        ask "Press Enter when that is done (the test below tries a send)" ""
    fi
fi

if [ "$ROLE" != display ]; then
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

fi   # not on a display machine

if [ "$ROLE" != collector ]; then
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

fi   # not on a collector

if [ "$ROLE" != collector ]; then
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

fi   # not on a collector

say "4/6  Testing (with the new version)"
chown root:"$USER_NAME" "$CONF"
chmod 640 "$CONF"
if ! runuser -u "$USER_NAME" -- "$NEWBIN" --check; then
    die "the test failed; nothing was changed in the running version. Fix the problem above, then run: sh $0 --reconfigure"
fi
mv "$NEWBIN" "$BIN"
echo "Installed $BIN"

say "5/6  Cron job and Apache"
install -d -m 755 -o root -g root /usr/local/lib/unifi-rrd
install -m 755 -o root -g root "$HERE/firewall-count.sh" /usr/local/lib/unifi-rrd/firewall-count
/usr/local/lib/unifi-rrd/firewall-count || echo "WARNING: could not count the firewall's blocked packets"
install -m 644 "$HERE/unifi-rrd.cron" /etc/cron.d/unifi-rrd
if [ -f "$ACCESS_CONF" ]; then   # --protect was used: keep home's rule up to date
    install -m 755 -o root -g root "$HERE/home-access.py" "$HOME_ACCESS"
    echo "$HOME_CRON" >> /etc/cron.d/unifi-rrd
fi
if [ "$ROLE" = display ]; then
    # The collector runs on :00, :05, ... and sends its data a few seconds
    # later: run a minute after it, so the pages show its newest data.
    sed -i -e 's|^\*/5 \* \* \* \* unifi-rrd |1-59/5 * * * * unifi-rrd |' \
        -e 's|^4-59/5 \* \* \* \* root |*/5 * * * * root |' /etc/cron.d/unifi-rrd
fi
APACHE_CONF=/etc/apache2/conf-available/unifi-rrd.conf
SITE=$(setting SITE_NAME)
# Requests per site: a log of only the site name each request asked for.
HOSTS_CONF=/etc/apache2/conf-available/unifi-rrd-hosts.conf
if ! cmp -s "$HERE/apache-unifi-rrd-hosts.conf" "$HOSTS_CONF"; then
    install -m 644 "$HERE/apache-unifi-rrd-hosts.conf" "$HOSTS_CONF"
    a2enconf -q unifi-rrd-hosts
    if apache2ctl configtest >/dev/null 2>&1; then
        systemctl reload apache2 2>/dev/null || systemctl restart apache2
        echo "Apache logs the site name of each request (for the web requests graph)"
    else
        a2disconf -q unifi-rrd-hosts
        echo "WARNING: Apache does not accept GlobalLog (older than 2.4.19?); requests are counted per log file instead"
    fi
fi
if [ "$ROLE" = collector ]; then
    echo "No pages here: the display machine draws them."
    if a2query -c unifi-rrd >/dev/null 2>&1; then
        echo "  (the old pages at /$URL_PATH/ stop updating; 'a2disconf unifi-rrd' removes them,"
        echo "   or redirect them: see the README)"
    fi
elif [ -n "$SITE" ]; then
    SITE_CONF=/etc/apache2/sites-available/unifi-rrd.conf
    if [ -e "$SITE_CONF" ]; then
        echo "Keeping your Apache site $SITE_CONF"
        # No secrets in it; unifi-rrd reads the site names in Apache's sites.
        chmod 644 "$SITE_CONF" /etc/apache2/sites-available/unifi-rrd-le-ssl.conf 2>/dev/null || true
    else
        sed -e "s|@SITE@|$SITE|g" -e "s|@WEB@|$WEB|g" "$HERE/apache-unifi-rrd-site.conf" > "$SITE_CONF"
        chmod 644 "$SITE_CONF"
        a2enmod -q headers >/dev/null 2>&1 || true
        a2ensite -q unifi-rrd
        if apache2ctl configtest >/dev/null 2>&1; then
            systemctl reload apache2 2>/dev/null || systemctl restart apache2
            echo "Installed and enabled the site $SITE ($SITE_CONF)"
        else
            a2dissite -q unifi-rrd
            die "Apache does not accept the new site (apache2ctl configtest); it was disabled again"
        fi
    fi
    if [ ! -d "/etc/letsencrypt/live/$SITE" ]; then
        echo
        echo "HTTPS: certbot can get a free Let's Encrypt certificate for $SITE and renew it."
        echo "$SITE must point at this server, and port 80 must reach it (behind Cloudflare's"
        echo "proxy: set the DNS record to 'DNS only' while it runs; see the README)."
        ask "Get a certificate now? (y/n)" "y"
        if yes_no "$REPLY"; then
            apt-get install -y certbot python3-certbot-apache >/dev/null ||
                die "apt-get could not install certbot"
            ask "Email for expiry notices from Let's Encrypt (or none)" "none"
            case $REPLY in none|"") EMAIL="--register-unsafely-without-email" ;; *) EMAIL="-m $REPLY" ;; esac
            if certbot --apache -d "$SITE" --non-interactive --agree-tos $EMAIL --redirect; then
                echo "HTTPS is on: https://$SITE/ (certbot renews it by itself)"
            else
                echo "No certificate yet (see above); the pages are on http://$SITE/ meanwhile."
                echo "Try again later with: certbot --apache -d $SITE"
            fi
        fi
    fi
elif [ -e "$APACHE_CONF" ]; then
    # Installed before: leave it, and whether it's enabled, as you set it.
    echo "Keeping your Apache config $APACHE_CONF"
    cmp -s "$HERE/apache-unifi-rrd.conf" "$APACHE_CONF" ||
        echo "  (the new version has extra protections; compare: diff $APACHE_CONF $HERE/apache-unifi-rrd.conf)"
else
    install -m 644 "$HERE/apache-unifi-rrd.conf" "$APACHE_CONF"
    a2enmod -q headers >/dev/null 2>&1 || true
    a2enconf -q unifi-rrd
    if apache2ctl configtest >/dev/null 2>&1; then
        systemctl reload apache2 2>/dev/null || systemctl restart apache2
        echo "Installed and enabled $APACHE_CONF"
    else
        a2disconf -q unifi-rrd
        die "Apache does not accept the new config (apache2ctl configtest); it was disabled again"
    fi
fi
echo "ok"

say "6/6  First run and health check"
(umask 022; runuser -u "$USER_NAME" -- "$BIN") || echo "(the first run reported a problem; see above)"
runuser -u "$USER_NAME" -- "$BIN" --health || true

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
say "Done."
if [ "$ROLE" = collector ]; then
    echo "This machine collects and sends to $(setting PUSH_TO) every 5 minutes."
elif [ -n "$(setting SITE_NAME)" ]; then
    echo "Open:  https://$(setting SITE_NAME)/  (http:// until there is a certificate)"
else
    echo "Open:  http://${IP:-this-server}/$URL_PATH/"
fi
if [ "$ROLE" = display ]; then
    echo
    SITE=$(setting SITE_NAME)
    echo "Next, on the collector at home (as root):  sh install.sh --collector"
    echo "It sends here as $RECV@${SITE:-$(hostname -f)}, and prints the line to allow it with."
fi
echo
echo "The graphs update every 5 minutes. Bandwidth needs two runs (10 minutes)"
echo "before it shows anything. Check everything at any time with:"
echo "  runuser -u $USER_NAME -- $BIN --health     (as root)"
