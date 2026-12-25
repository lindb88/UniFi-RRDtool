#!/usr/bin/python3 -I
"""Runs as root from /etc/cron.d/unifi-rrd on a display machine whose pages
need a password from the internet (install.sh --protect).

Reads home-address.json, which the collector at home sends with its data,
and writes Apache's rule that lets those addresses in without a password:

    home-access.py /var/lib/unifi-rrd/home/home-address.json /etc/apache2/unifi-rrd-home.conf

The file comes from the network, so it is checked strictly: only public
IPv4 addresses and public IPv6 networks of /48 to /64, at most 8, and only
while the report is less than an hour old. Otherwise the rule lets nobody in
without the password. Apache is reloaded only when the rule changes, and
only if it accepts the new config; else the old rule is put back.
"""
import ipaddress
import json
import os
import stat
import subprocess
import sys
import tempfile
import time

MAX_AGE = 3600
MAX_SIZE = 4096


def read_report(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SIZE:
        os.close(fd)
        return None
    with os.fdopen(fd, "rb") as fh:
        try:
            data = json.loads(fh.read(MAX_SIZE))
        except ValueError:
            return None
    return data if isinstance(data, dict) else None


def home_networks(report, now=None):
    """The addresses to let in, as Apache writes them; [] when in doubt."""
    if not report:
        return []
    now = time.time() if now is None else now
    try:
        age = now - float(report.get("time"))
    except (TypeError, ValueError):
        return []
    if not 0 <= age <= MAX_AGE:
        return []
    out = []
    for a in report.get("ipv4") or []:
        try:
            ip = ipaddress.IPv4Address(str(a))
        except ValueError:
            continue
        if ip.is_global:
            out.append(str(ip))
    for n in report.get("ipv6") or []:
        try:
            net = ipaddress.IPv6Network(str(n), strict=True)
        except ValueError:
            continue
        if net.is_global and 48 <= net.prefixlen <= 64:
            out.append(str(net))
    return sorted(set(out))[:8]


def rule(nets):
    head = ("# Written by home-access.py every 5 minutes from the collector's report:\n"
            "# these addresses (home) see the pages without a password.\n")
    if not nets:
        return head + "# (none known now: everyone needs the password)\n"
    return head + "Require ip " + " ".join(nets) + "\n"


def write(path, text):
    folder = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".unifi-rrd-home.")
    with os.fdopen(fd, "w") as fh:
        fh.write(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def main(src, dest):
    new = rule(home_networks(read_report(src)))
    try:
        with open(dest) as fh:
            old = fh.read()
    except OSError:
        old = None
    if new == old:
        return 0
    write(dest, new)
    test = subprocess.run(["apache2ctl", "configtest"], capture_output=True)
    if test.returncode != 0:
        if old is not None:
            write(dest, old)
        else:
            os.remove(dest)
        print("Apache refused the new home rule; kept the old one", file=sys.stderr)
        return 1
    return subprocess.run(["systemctl", "reload", "apache2"]).returncode


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: home-access.py HOME-ADDRESS.JSON APACHE-RULE.CONF")
    sys.exit(main(sys.argv[1], sys.argv[2]))
