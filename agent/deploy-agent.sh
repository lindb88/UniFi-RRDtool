#!/bin/sh
# Installs or upgrades the agent on a remote server, from the main server
# (OpenBSD or Debian). It detects the remote OS and CPU, uploads the matching agent
# over SSH, runs install-agent.sh there as root, then checks that unifi-rrd
# can log in. With -s it also adds the server to the Servers page.
#
# Usage, as root on the main server, after agent/build.sh:
#   agent/deploy-agent.sh [-p port] [-b su|sudo|doas] [-s id [-t title]] user@host
#
#   user@host  your normal login on the remote server
#   -p port    its SSH port (default 22)
#   -b how     how to become root there (default su)
#   -s id      add it to /etc/unifi-rrd/unifi-rrd.conf with this id
#   -t title   name shown on the page (default: the id)
#
# Example:
#   agent/deploy-agent.sh -p 4022 -s vps1 -t "VPS 1" admin@willow.example.net
#
# All steps share one SSH connection, so you log in once.

set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

me=deploy-agent
die() { echo "$me: $*" >&2; exit 1; }
usage() {
	echo "usage: $me [-p port] [-b su|sudo|doas] [-s id [-t title]] user@host" >&2
	exit 2
}

port=22
become=su
id=
title=
while getopts p:b:s:t: opt; do
	case $opt in
	p) port=$OPTARG ;;
	b) become=$OPTARG ;;
	s) id=$OPTARG ;;
	t) title=$OPTARG ;;
	*) usage ;;
	esac
done
shift $((OPTIND - 1))
[ $# -eq 1 ] || usage
dest=$1
case $dest in
*@*) ;;
*) die "give the login as user@host" ;;
esac
host=${dest#*@}

case $port in
'' | *[!0-9]*) die "-p must be a port number" ;;
esac
case $become in
su | sudo | doas) ;;
*) die "-b must be su, sudo or doas" ;;
esac
if [ -n "$id" ]; then
	case $id in
	*[!A-Za-z0-9_-]*) die "-s id may only contain letters, digits, - and _" ;;
	esac
	[ -n "$title" ] || title=$id
fi

[ "$(id -u)" -eq 0 ] || die "must run as root on the main server (use su -)"
# The main server's service user, and where its SSH key lives (the data
# folder's .ssh: on OpenBSD the user's home is /var/empty).
case $(uname -s) in
OpenBSD)
	svc=_unifirrd data=/var/db/unifi-rrd
	as_svc() { su -s /bin/sh "$svc" -c "$*"; }
	;;
*)
	svc=unifi-rrd data=/var/lib/unifi-rrd
	as_svc() { runuser -u "$svc" -- sh -c "$*"; }
	;;
esac
conf=/etc/unifi-rrd/unifi-rrd.conf
id "$svc" >/dev/null 2>&1 || die "user $svc not found: run the unifi-rrd installer first"
sshdir=$data/.ssh
pub=$sshdir/id_ed25519.pub
if [ ! -f "$pub" ]; then
	install -d -o "$svc" -g "$svc" -m 0700 "$sshdir"
	as_svc "ssh-keygen -q -t ed25519 -N '' -f '$sshdir/id_ed25519' -C '$svc@$(hostname -s)'"
	echo "made an SSH key for $svc: $pub"
fi
sshopts="-i '$sshdir/id_ed25519' -o 'UserKnownHostsFile=$sshdir/known_hosts'"
[ -f "$sshdir/config" ] && sshopts="$sshopts -F '$sshdir/config'"

root=$(cd "$(dirname "$0")" && pwd)
bindir=$root/build
[ -d "$bindir" ] || die "no binaries found: run agent/build.sh first"

# One shared SSH connection for every step.
work=$(mktemp -d /tmp/deploy-agent.XXXXXX)
ctl="$work/ssh"
cleanup() {
	ssh -o ControlPath="$ctl" -O exit "$dest" 2>/dev/null || true
	rm -rf "$work"
}
trap cleanup EXIT INT TERM
sshr() { ssh -p "$port" -o ControlMaster=auto -o ControlPath="$ctl" -o ControlPersist=300 "$dest" "$@"; }

# --- what is the remote machine? ------------------------------------------
echo "connecting to $dest (port $port)"
info=$(sshr 'uname -s; uname -m')
ros=$(printf '%s\n' "$info" | sed -n 1p)
rmach=$(printf '%s\n' "$info" | sed -n 2p)
case $ros in
Linux) goos=linux; example=dashagent.conf.example ;;
OpenBSD) goos=openbsd; example=dashagent-openbsd.conf.example ;;
*) die "remote system $ros is not supported yet" ;;
esac
case $rmach in
x86_64 | amd64) goarch=amd64 ;;
aarch64 | arm64) goarch=arm64 ;;
*) die "remote CPU $rmach is not supported yet" ;;
esac
binary="$bindir/dashagent-$goos-$goarch"
[ -f "$binary" ] || die "$binary not found: run agent/build.sh"
echo "remote is $ros on $rmach: using $(basename "$binary")"

# --- upload ------------------------------------------------------------------
# A tar stream over plain SSH: works even where scp/sftp doesn't.
mkdir "$work/stage"
cp "$binary" "$work/stage/dashagent"
cp "$root/install-agent.sh" "$root/configs/$example" "$work/stage/"
rdir=$(sshr 'mktemp -d /tmp/dashagent.XXXXXX')
tar -C "$work/stage" -cf - . | sshr "tar -C '$rdir' -xf -"
echo "uploaded to $rdir"

# --- install as root ----------------------------------------------------------
key=$(cat "$pub")
inner="sh $rdir/install-agent.sh -c $rdir/$example -k '$key' $rdir/dashagent"
echo "running the installer as root ($become may ask for a password)"
case $become in
su) remote="su root -c \"$inner\"" ;;
sudo) remote="sudo $inner" ;;
doas) remote="doas $inner" ;;
esac
status=0
ssh -t -p "$port" -o ControlPath="$ctl" "$dest" "$remote" || status=$?
sshr "rm -rf '$rdir'" || true
[ "$status" -eq 0 ] || die "the installer failed on $host"

# --- can unifi-rrd log in? -----------------------------------------------------
if [ "$port" = 22 ]; then
	cdest="_dashboard@$host"
else
	cdest="ssh://_dashboard@$host:$port"
fi
echo "testing $svc's login to $cdest"
if as_svc "ssh -T -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 \
	$sshopts -- '$cdest'" | grep -q '"agent_schema"'; then
	echo "login: ok"
else
	die "$svc could not log in as _dashboard; see /var/log/auth.log or /var/log/authlog on $host"
fi

# --- add to the Servers page ------------------------------------------------------
if [ -n "$id" ]; then
	if grep -Eq "^[[:space:]]*MACHINE[[:space:]]*=[[:space:]]*$id[[:space:]]" "$conf"; then
		echo "$conf already has a machine \"$id\"; left it unchanged"
	else
		printf 'MACHINE = %s %s %s\n' "$id" "$cdest" "$title" >>"$conf"
		echo "added \"$title\": it appears on the Servers page after the next run (5 minutes)"
	fi
fi
echo "done"
