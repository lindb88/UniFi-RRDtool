#!/bin/sh
# Runs as root from /etc/cron.d/unifi-rrd: counts the packets the firewall
# (ufw, through iptables) has blocked and writes only that number to
# /var/lib/unifi-rrd-firewall/blocked.json, which unifi-rrd reads. The folder
# is root's, so unifi-rrd can read the count but can't make root write
# anywhere else. Nothing about the rules themselves leaves this script.
#
# Blocked = the packets counted by the policy of every filter chain whose
# policy is DROP (ufw's "deny incoming" ends there), plus those of every
# rule that ends in DROP or REJECT (ufw's deny and limit rules, invalid
# packets). The counters only grow; reloading the firewall starts them at 0.
# Not counted: what ufw drops through its skip-to-policy chains, i.e.
# broadcasts and the LAN chatter it doesn't log (NetBIOS 137-139, SMB 445,
# DHCP 67-68): on a home network that is Plex, UniFi discovery and the like,
# not anything aimed at this machine.
set -u
PATH=/usr/sbin:/usr/bin:/sbin:/bin
dir=/var/lib/unifi-rrd-firewall

count() {
    "$1" -c -t filter 2>/dev/null | awk '
        function packets(f) { sub(/^\[/, "", f); split(f, c, ":"); return c[1] }
        /^:/ && $2 == "DROP" { n += packets($3) }
        /^\[/ && / -j (DROP|REJECT)( |$)/ && !/ -A ufw6?-skip-to-policy-/ { n += packets($1) }
        END { printf "%.0f\n", (n < 0 ? 0 : n) }'
}

command -v iptables-save >/dev/null 2>&1 || exit 0
v4=$(count iptables-save)
v6=0
command -v ip6tables-save >/dev/null 2>&1 && v6=$(count ip6tables-save)
kind=iptables
command -v ufw >/dev/null 2>&1 && kind=ufw

install -d -m 755 -o root -g root "$dir"
tmp=$(mktemp "$dir/.blocked.XXXXXX") || exit 1
printf '{"kind": "%s", "blocked": %s, "time": %s}\n' "$kind" "$((v4 + v6))" "$(date +%s)" >"$tmp"
chmod 644 "$tmp"
mv -f "$tmp" "$dir/blocked.json"
