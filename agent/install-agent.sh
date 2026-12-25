#!/bin/sh
# Installs or upgrades the dashboard agent on this machine (Debian or
# OpenBSD), and sets up the locked-down _dashboard user the collector logs
# in as. Safe to run again: it never overwrites /etc/dashagent.conf and
# never adds the same key twice.
#
# Usage, as root:
#   install-agent.sh -k "ssh-ed25519 AAAA... dashboard@hazel" [-c config-example] agent-binary
#
# Usually run for you by deploy-agent.sh on the main server.

set -eu
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

me=install-agent
die() { echo "$me: $*" >&2; exit 1; }
usage() { echo "usage: $me -k 'ssh-ed25519 AAAA... comment' [-c config-example] agent-binary" >&2; exit 2; }

key=
example=
while getopts k:c: opt; do
	case $opt in
	k) key=$OPTARG ;;
	c) example=$OPTARG ;;
	*) usage ;;
	esac
done
shift $((OPTIND - 1))
[ $# -eq 1 ] && [ -n "$key" ] || usage
binary=$1

[ "$(id -u)" -eq 0 ] || die "must run as root"
[ -f "$binary" ] || die "$binary not found"

# The key must be exactly one public key line, nothing that could add
# options or extra lines to authorized_keys.
case $key in
ssh-ed25519\ * | ssh-rsa\ * | ecdsa-sha2-*\ *) ;;
*) die "-k must be an SSH public key (ssh-ed25519 ...)" ;;
esac
case $key in
*'"'* | *"'"* | *"
"*) die "-k contains quotes or line breaks" ;;
esac

os=$(uname -s)
case $os in
Linux | OpenBSD) ;;
*) die "unsupported system: $os" ;;
esac

# --- binary ---------------------------------------------------------------
install -m 0755 "$binary" /usr/local/bin/dashagent.new
mv -f /usr/local/bin/dashagent.new /usr/local/bin/dashagent
echo "installed /usr/local/bin/dashagent $(/usr/local/bin/dashagent -version)"

# --- config ---------------------------------------------------------------
if [ -e /etc/dashagent.conf ]; then
	echo "kept existing /etc/dashagent.conf"
elif [ -n "$example" ] && [ -f "$example" ]; then
	install -m 0644 "$example" /etc/dashagent.conf
	echo "created /etc/dashagent.conf: edit it to choose the services to watch"
else
	echo "no /etc/dashagent.conf: the agent will report everything except services"
fi

# --- user -----------------------------------------------------------------
if id _dashboard >/dev/null 2>&1; then
	echo "user _dashboard already exists"
else
	case $os in
	Linux) useradd --system --create-home --home-dir /var/lib/_dashboard --shell /bin/sh _dashboard ;;
	OpenBSD) useradd -m -d /home/_dashboard -s /bin/sh -c "dashboard agent" _dashboard ;;
	esac
	echo "created user _dashboard"
fi

home=$(awk -F: '$1 == "_dashboard" { print $6 }' /etc/passwd)
shell=$(awk -F: '$1 == "_dashboard" { print $7 }' /etc/passwd)
group=$(id -gn _dashboard)
[ -n "$home" ] || die "can't find the home directory of _dashboard"

# SSH runs the forced command through the user's shell, so it can't be
# nologin. The key options are what stop it from doing anything else.
if [ "$shell" != /bin/sh ]; then
	usermod -s /bin/sh _dashboard
	echo "set the shell of _dashboard to /bin/sh (was $shell)"
fi

# --- key ------------------------------------------------------------------
install -d -o _dashboard -g "$group" -m 0700 "$home/.ssh"
ak="$home/.ssh/authorized_keys"
line="restrict,command=\"/usr/local/bin/dashagent\" $key"
touch "$ak"
if grep -qxF "$line" "$ak"; then
	echo "key already authorized"
else
	printf '%s\n' "$line" >>"$ak"
	echo "authorized the collector's key (agent only)"
fi
chown _dashboard:"$group" "$ak"
chmod 0600 "$ak"

# --- sshd -----------------------------------------------------------------
cfg=/etc/ssh/sshd_config
if [ -f "$cfg" ] && grep -Eiq '^[[:space:]]*AllowUsers' "$cfg" &&
	! grep -Eiq '^[[:space:]]*AllowUsers.*[[:space:]]_dashboard([[:space:]]|$)' "$cfg"; then
	echo "WARNING: $cfg has AllowUsers without _dashboard: add it and reload sshd"
fi

# --- update checks ----------------------------------------------------------
case $os in
OpenBSD)
	# syspatch and pfctl need root. Allow exactly "syspatch -c" (list
	# available patches) and "pfctl -vsr" (the rules with their counters, for
	# blocked packets) for _dashboard and nothing else; validate before writing.
	for rule in 'permit nopass _dashboard as root cmd /usr/sbin/syspatch args -c' \
		'permit nopass _dashboard as root cmd /sbin/pfctl args -vsr'; do
	if [ -f /etc/doas.conf ] && grep -qxF "$rule" /etc/doas.conf; then
		echo "doas rule already present: $rule"
	else
		tmp=$(mktemp)
		if [ -f /etc/doas.conf ]; then cat /etc/doas.conf >"$tmp"; fi
		printf '%s\n' "$rule" >>"$tmp"
		if doas -C "$tmp"; then
			if [ -f /etc/doas.conf ]; then
				cat "$tmp" >/etc/doas.conf
			else
				install -m 0600 -o root -g wheel "$tmp" /etc/doas.conf
			fi
			echo "added to /etc/doas.conf: $rule"
		else
			echo "WARNING: /etc/doas.conf would not validate with the new rule; left unchanged"
		fi
		rm -f "$tmp"
	fi
	done
	;;
Linux)
	# The agent can only see updates the local package lists know about.
	# Debian refreshes them daily through apt-daily.timer when this is set.
	if apt-config dump 2>/dev/null | grep -Eq '^APT::Periodic::Update-Package-Lists "[1-9]'; then
		echo "apt already refreshes its package lists automatically"
	else
		printf 'APT::Periodic::Update-Package-Lists "1";\n' >/etc/apt/apt.conf.d/20dashboard-update-lists
		echo "enabled daily package list refresh (downloads lists only, installs nothing):"
		echo "  /etc/apt/apt.conf.d/20dashboard-update-lists"
	fi
	;;
esac

# --- test -----------------------------------------------------------------
if out=$(/usr/local/bin/dashagent 2>&1); then
	if printf '%s\n' "$out" | grep -q '"errors": \[\]'; then
		echo "agent test: ok"
	else
		echo "agent test: ran, but reported problems:"
		printf '%s\n' "$out" | sed -n '/"errors"/,/]/p'
	fi
else
	echo "agent test FAILED:"
	printf '%s\n' "$out" | tail -n 5
	exit 1
fi

# The update check, run the way the collector runs it: as _dashboard.
echo "checking for updates as _dashboard (may take a few seconds)"
uout=$(su -s /bin/sh _dashboard -c '/usr/local/bin/dashagent -updates' 2>&1) || true
if printf '%s\n' "$uout" | grep -q '"updates": {'; then
	n=$(printf '%s\n' "$uout" | sed -n 's/^ *"available": \([0-9]*\).*/\1/p' | head -n 1)
	echo "update check: ok, ${n:-?} pending"
else
	echo "update check FAILED:"
	printf '%s\n' "$uout" | grep -E '"error"|dashagent' | head -n 3
fi
