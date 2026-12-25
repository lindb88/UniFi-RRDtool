#!/usr/bin/env python3
"""unifi-rrd: rrdtool graphs for a UniFi gateway.

Run from cron every 5 minutes. Each run reads the gateway through the UniFi
Network API (one API key, read-only), stores the values in an RRD file and
redraws the graphs and the HTML pages that Apache serves.

Graphs: WAN bandwidth (with total data for the period), CPU, memory and
clients (wired/wireless). Pages: day (index.html), month, quarter, year.

Usage:
  unifi-rrd.py                    collect, update the RRD, redraw what is due
  unifi-rrd.py --test             fetch and print the values, write nothing
  unifi-rrd.py --check            the same, as a short summary
  unifi-rrd.py --graphs           redraw every graph and page now, no fetch
  unifi-rrd.py --fingerprint URL  print the console's certificate fingerprint
  unifi-rrd.py --pair-dirigera HUB  pair with an IKEA DIRIGERA hub (optional)

Needs only python3 and rrdtool. Runs on Debian and OpenBSD.
"""

# ---------------------------------------------------------------- settings --
# These are the defaults. install.sh writes your own settings to
# /etc/unifi-rrd/unifi-rrd.conf, which overrides them, so you never need to
# edit this file (and upgrading it keeps your settings).

# The UniFi OS console (Cloud Gateway, Dream Machine, ...).
CONSOLE = "https://192.168.1.1"

# File holding the API key. Create the key in UniFi Network under
# Settings > Control Plane > Integrations.
API_KEY_FILE = "/etc/unifi-rrd/api.key"

# SHA-256 fingerprint of the console's certificate (UniFi uses a self-signed
# one). Get it with:  unifi-rrd.py --fingerprint https://192.168.1.1
# Use "system" only if the console has a certificate your system trusts.
FINGERPRINT = ""

RRD_FILE = "/var/lib/unifi-rrd/router.rrd"
POE_RRD_FILE = "/var/lib/unifi-rrd/poe.rrd"
FLOWS_RRD_FILE = "/var/lib/unifi-rrd/flows.rrd"
INTERNET_RRD_FILE = "/var/lib/unifi-rrd/internet.rrd"
APPS_RRD_FILE = "/var/lib/unifi-rrd/apps.rrd"
USAGE_RRD_FILE = ""   # empty: usage.rrd next to RRD_FILE

# PoE budget in watts, used only if the switch doesn't report one.
# 60 for a US-8-60W. Set to None to draw no budget line.
POE_BUDGET = 60

# Your internet plan's speed in Mbit/s (for example 250 and 250). The
# bandwidth graph then shows the line's limit and how much of it you use.
# 0 = not set.
INTERNET_DOWN_MBIT = 0
INTERNET_UP_MBIT = 0

# The Server page: this machine's CPU, memory, disks, uptime, network and
# temperatures. SERVER_INTERFACES and SERVER_DISKS limit what is shown
# (names or mount points, separated by spaces); empty = found automatically
# (physical network interfaces, real disks).
SERVER_PAGE = 1
SERVER_INTERFACES = ""
SERVER_DISKS = ""

# Other servers on the Servers page, polled over SSH with dashagent (see
# agent/README.md). One line per server, in the order shown:
#   MACHINE = vps1 _dashboard@vps1.example.net VPS 1
#   MACHINE = vps2 ssh://_dashboard@vps2.example.net:4022 VPS 2
# Without MACHINE lines, other servers are read from the old Dashboard
# project's data folder instead: DASHBOARD_DATA, empty =
# /var/www/dashboard/data if it exists; "off" = don't show other machines.
DASHBOARD_DATA = ""

# Latency is measured by pinging this address from this server every run.
# Empty = use UniFi's own figure (a long average, so it hardly moves).
PING_TARGET = "1.1.1.1"
WEB_DIR = "/var/www/unifi-rrd"
TITLE = "Router"

# IKEA DIRIGERA hub (optional, read-only). Set up with:
#   unifi-rrd.py --pair-dirigera 192.168.1.50
# which fills in these three. Leave DIRIGERA_HUB empty to turn it off.
DIRIGERA_HUB = ""
DIRIGERA_TOKEN_FILE = "/etc/unifi-rrd/dirigera.token"
DIRIGERA_FINGERPRINT = ""

# Proxmox VE (optional, read-only): the server's address, a file with an API
# token (user@realm!tokenid=secret) of a user with the PVEAuditor role, and
# the server's certificate fingerprint ("system" for a certificate from a
# public CA, e.g. Let's Encrypt). Leave PROXMOX_HOST empty to turn it off.
PROXMOX_HOST = ""
PROXMOX_TOKEN_FILE = "/etc/unifi-rrd/proxmox.token"
PROXMOX_FINGERPRINT = ""

# Swedish electricity spot prices (elprisetjustnu.se, free, no key) for a
# price area: SE1 (Luleå), SE2, SE3 or SE4. Empty = off.
ELECTRICITY_ZONE = ""

# The web address the pages are served at, e.g. status.example.net (used by
# the installers for the web server config, and shown by --check). Empty =
# http://<this server>/router/.
SITE_NAME = ""

# Two machines instead of one (see "A collector at home and the pages on a
# VPS" in the README):
#   ROLE = all        everything on this machine (the default)
#   ROLE = collector  at home: reads UniFi, IKEA and Proxmox, and sends its
#                     data to the display machine (PUSH_TO) after each run;
#                     no graphs or pages
#   ROLE = display    e.g. a VPS: receives the collector's data (RRD_FILE and
#                     the other *_RRD_FILE settings point into the folder it
#                     arrives in), polls the other servers and the prices
#                     itself, and draws all graphs and pages
# DATA_DIR is this machine's own data folder (empty = the folder of
# RRD_FILE): servers, electricity, the SSH key, health and log.
# PUSH_TO is the display machine's receiving login, e.g.
# unifi-rrd-in@status.example.net or unifi-rrd-in@status.example.net:2222.
ROLE = "all"
DATA_DIR = ""

# Blocked packets on this machine, counted by root (firewall-count.sh from
# /etc/cron.d/unifi-rrd); nothing is drawn if the file isn't there.
FIREWALL_FILE = "/var/lib/unifi-rrd-firewall/blocked.json"

# A small JSON file for a public web page (install.sh --homepage), with only
# what public_status() puts in it; empty = none is written.
PUBLIC_FILE = ""

# Web server access logs to count requests per domain in: empty = found by
# itself (Apache's enabled sites, or OpenBSD httpd's access log); "off"; or
# "path[=domain] ..." (with =domain, every line in that file counts for it).
WEB_LOGS = ""
PUSH_TO = ""
ROLES = ("all", "collector", "display")

GRAPH_WIDTH = 800
GRAPH_HEIGHT = 200

# ------------------------------------------------------------ end settings --

import argparse
import base64
import contextlib
import datetime
import fcntl
import glob
import hashlib
import html
import io
import ipaddress
import logging
import logging.handlers
import http.client
import json
import math
import os
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "2.27"
STEP = 300              # seconds between cron runs
HEARTBEAT = 2 * STEP    # a missed run leaves no gap; two missed runs do
TIMEOUT = 15
MAX_BYTES = 5 << 20
PAGE_SIZE = 200
MAX_PAGES = 50
API = "/proxy/network/integration/v1"
WAN_PORT = re.compile(r"^wan[0-9]+$")

# name, menu label, seconds shown, seconds between redraws
PERIODS = [
    ("day", "Day", 86400, 0),
    ("month", "Month", 31 * 86400, 1800),
    ("quarter", "Quarter", 92 * 86400, 7200),
    ("year", "Year", 365 * 86400, 21600),
]

GRAPHS = [
    ("bandwidth", "Bandwidth"),
    ("aps", "Access points"),
    ("usage", "Data usage over time"),
    ("cpu", "CPU"),
    ("memory", "Memory"),
    ("clients", "Clients"),
    ("poe", "PoE"),
    ("flows", "Blocked flows"),
    ("latency", "Internet latency"),
    ("availability", "Internet availability"),
    ("apps", "Top apps"),
]


class Fail(Exception):
    pass


log = logging.getLogger("unifi-rrd")
log.addHandler(logging.NullHandler())


# -------------------------------------------------------------- the API --

def _context(pinned):
    if pinned:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # checked by fingerprint instead
        return ctx
    return ssl.create_default_context()


def _norm_fp(fp):
    return re.sub(r"[^0-9a-f]", "", fp.lower())


def _fmt_fp(der):
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def _connect(url, pinned):
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or not u.hostname:
        raise Fail(f"the console address must start with https:// ({url})")
    conn = http.client.HTTPSConnection(u.hostname, u.port or 443,
                                       context=_context(pinned), timeout=TIMEOUT)
    try:
        conn.connect()
    except (OSError, ssl.SSLError) as e:
        conn.close()
        raise Fail(f"cannot connect to {u.hostname}: {e}")
    return conn


def print_fingerprint(url):
    conn = _connect(url, pinned=True)
    try:
        print(_fmt_fp(conn.sock.getpeercert(binary_form=True)))
    finally:
        conn.close()


def get_json(path, key, post=None):
    """GET (or, with post, POST as JSON) one path on the console and return
    the JSON object it answers with. A new connection each time, so every
    request goes through the certificate check. Never logs the key."""
    pinned = FINGERPRINT.strip().lower() != "system"
    if pinned and not _norm_fp(FINGERPRINT):
        raise Fail("FINGERPRINT is not set; run: unifi-rrd.py --fingerprint " + CONSOLE)
    conn = _connect(CONSOLE, pinned)
    try:
        if pinned:
            got = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
            if got != _norm_fp(FINGERPRINT):
                raise Fail("the console's certificate does not match FINGERPRINT "
                           f"(it is {_fmt_fp(conn.sock.getpeercert(binary_form=True))})")
        headers = {
            "X-API-KEY": key,
            "Accept": "application/json",
            "User-Agent": "unifi-rrd/" + VERSION,
        }
        data = None
        if post is not None:
            data = json.dumps(post).encode()
            headers["Content-Type"] = "application/json"
        conn.request("POST" if post is not None else "GET", path, body=data, headers=headers)
        resp = conn.getresponse()
        body = resp.read(MAX_BYTES + 1)
    except socket.timeout:
        raise Fail(f"the console did not answer within {TIMEOUT} seconds")
    except (OSError, ssl.SSLError, http.client.HTTPException) as e:
        raise Fail(f"request to the console failed: {type(e).__name__}: {e}")
    finally:
        conn.close()
    where = path.split("?")[0]
    if resp.status in (401, 403):
        raise Fail(f"the console refused the API key (HTTP {resp.status}) for {where}")
    if resp.status == 404:
        raise Fail(f"not found on the console (HTTP 404): {where}; "
                   "check CONSOLE and update UniFi Network")
    if 300 <= resp.status < 400:
        raise Fail(f"the console redirected the request (HTTP {resp.status}) for {where}; "
                   "check CONSOLE (it must be the UniFi OS console itself)")
    if resp.status == 429:
        raise Fail(f"the console asked to slow down (HTTP 429) for {where}")
    if resp.status != 200:
        raise Fail(f"HTTP {resp.status} from the console for {where}")
    if len(body) > MAX_BYTES:
        raise Fail(f"answer from the console is larger than {MAX_BYTES >> 20} MB for {where}")
    try:
        ans = json.loads(body)
    except (ValueError, RecursionError):
        raise Fail(f"the console did not answer with JSON for {where}")
    if not isinstance(ans, dict):
        raise Fail(f"unexpected answer from the console for {where} (not a JSON object)")
    return ans


def get_all(path, key):
    """Read every page of an integration API list. Fails rather than return a
    list it knows is incomplete, and stops a pagination that does not advance."""
    items, offset, total, first_ids = [], 0, None, set()
    for _ in range(MAX_PAGES):
        page = get_json(f"{path}?offset={offset}&limit={PAGE_SIZE}", key)
        data = page.get("data")
        if data is None and page.get("totalCount") in (0, None):
            data = []
        if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
            raise Fail(f"unexpected answer from the console for {path} (no list of items)")
        tc = page.get("totalCount")
        if tc is not None:
            if isinstance(tc, bool) or not isinstance(tc, int) or tc < 0:
                raise Fail(f"unexpected answer from the console for {path} (bad totalCount)")
            total = tc
        if data:
            marker = json.dumps(data[0], sort_keys=True)
            if marker in first_ids:
                raise Fail(f"the console's list {path} does not advance between pages")
            first_ids.add(marker)
        items.extend(data)
        offset += len(data)
        if not data:
            break
        if total is not None and offset >= total:
            break
        if total is None and len(data) < PAGE_SIZE:
            break
    else:
        raise Fail(f"the console's list {path} has more than {MAX_PAGES} pages")
    if total is not None and offset < total:
        raise Fail(f"the console's list {path} is incomplete ({offset} of {total} items)")
    return items


def num(v, lo=None, hi=None):
    """A finite number from the API (they sometimes arrive as strings), or
    None for anything missing, invalid, NaN, infinite or outside [lo, hi]."""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(f):
        return None
    if (lo is not None and f < lo) or (hi is not None and f > hi):
        return None
    return f


def cnt(v):
    """A count, size, counter or power: a finite number that is not negative."""
    return num(v, lo=0)


_RUN_CACHE = {}   # per process: the site list, the API key, RRD data sources


def site_list(key):
    """The console's sites, fetched once per run."""
    if "sites" not in _RUN_CACHE:
        sites = get_all(API + "/sites", key)
        if not sites:
            raise Fail("the console lists no sites")
        _RUN_CACHE["sites"] = sites
    return _RUN_CACHE["sites"]


def site_refs(key):
    """The sites' names in the classic and v2 APIs ("default", ...)."""
    return [str(x.get("internalReference") or "default") for x in site_list(key)]


WWW_UP = ("ok", "warning")       # the internet works (warning: slow, still up)
WWW_DOWN = ("error", "critical")  # the internet is down


def combine_health(results):
    """Internet up (100), down (0) or unknown (None) from the sites' health.
    results: one per site, each "up", "down", "none" (the site has no gateway
    or no status) or "failed" (its health could not be read). Down wins over
    up; a site whose health could not be read makes the answer unknown, so a
    missing answer is never taken as an outage or as working."""
    if not results or "failed" in results:
        return None
    if "down" in results:
        return 0
    if "up" in results:
        return 100
    return None


def collect(key):
    """Return the current values as a dict; a value is None if unknown."""
    v = dict(rx=None, tx=None, cpu=None, mem_used=None, mem_total=None,
             wired=0, wireless=0, vpn=0, uptime=None, gateways=0,
             devices={}, ports_total=0, ports_used=0,
             poe=None, poe_budget=None, switches=0, poe_ports={}, poe_port_names={}, aps={}, ap_names={},
             latency=None, internet_up=None, drops=None, wan_ports=[])

    sites = site_list(key)
    refs = []
    for site in sites:
        refs.append(str(site.get("internalReference") or "default"))
        sid = urllib.parse.quote(str(site.get("id", "")), safe="")
        for c in get_all(f"{API}/sites/{sid}/clients", key):
            t = str(c.get("type", "")).upper()   # get_all returns only dicts
            if t == "WIRED":
                v["wired"] += 1
            elif t == "WIRELESS":
                v["wireless"] += 1
            elif t in ("VPN", "TELEPORT"):   # VPN server clients and Teleport
                v["vpn"] += 1

    # Internet health per site: up/down, latency and the connection-drop counter.
    results, latencies, drops, drops_complete = [], [], 0, True
    for ref in refs:
        try:
            h = get_json(f"/proxy/network/api/s/{urllib.parse.quote(ref, safe='')}/stat/health", key)
        except Fail as e:
            log.warning("internet health of site %s could not be read: %s", ref, e)
            results.append("failed")
            drops_complete = False
            continue
        for sub in h.get("data") or []:
            # The gateway's internet address, for a display machine that lets
            # home in without a password (send_home_address). Optional field.
            if isinstance(sub, dict) and sub.get("subsystem") == "wan" and isinstance(sub.get("wan_ip"), str):
                v.setdefault("wan_ip", []).append(sub["wan_ip"][:45])
        www = [sub for sub in h.get("data") or [] if isinstance(sub, dict) and sub.get("subsystem") == "www"]
        if not www:
            results.append("none")
            continue
        for sub in www:
            status = str(sub.get("status", "")).lower()
            if status in WWW_UP:
                results.append("up")
                lat = num(sub.get("latency"), lo=0, hi=60000)
                if lat is not None:
                    latencies.append(lat)
            elif status in WWW_DOWN:
                results.append("down")
            else:
                results.append("none")   # "unknown" or missing: not counted either way
            d = cnt(sub.get("drops"))
            if d is None:
                drops_complete = False
            else:
                drops += d
    v["internet_up"] = combine_health(results)
    if latencies:
        v["latency"] = sum(latencies) / len(latencies)
    # A counter summed over sites is only meaningful when every site gave its part;
    # otherwise the sum would jump and look like many drops.
    v["drops"] = drops if drops_complete and any(r in ("up", "down", "none") for r in results) else None

    rx = tx = 0
    for ref in refs:
        d = get_json(f"/proxy/network/api/s/{urllib.parse.quote(ref, safe='')}/stat/device", key)
        meta = d.get("meta") or {}
        if meta.get("rc") != "ok":
            raise Fail("device list refused: " + str(meta.get("msg") or meta.get("rc") or "no reason"))
        for dev in d.get("data") or []:
            # Access points: traffic through each AP. Many APs list no byte totals at
            # the top level (only switches and gateways do), so look for a running
            # total in a few places and keep the AP's live rate (bytes-r) as fallback.
            if not isinstance(dev, dict):
                continue
            if dev.get("type") == "uap":
                counter, source = _ap_counter(dev)
                rate = cnt(dev.get("bytes-r"))
                if counter is not None or rate is not None:
                    mac = re.sub(r"[^0-9a-f]", "", str(dev.get("mac", "")).lower())[-6:] or "000000"
                    v["aps"][f"ap{mac}"] = (counter, source, rate)
                    v["ap_names"][f"ap{mac}"] = tidy(dev.get("name")) or str(dev.get("model") or "AP " + mac)
            # Status box: devices by kind, and ports in use (link up) or free.
            kind = DEVICE_KINDS.get(str(dev.get("type", "")), "other")
            v["devices"][kind] = v["devices"].get(kind, 0) + 1
            for p in dev.get("port_table") or []:
                if isinstance(p, dict) and "up" in p:
                    v["ports_total"] += 1
                    v["ports_used"] += 1 if p.get("up") else 0
            # PoE: switches list per-port watts in port_table.
            poe_ports = []
            for p in dev.get("port_table") or []:
                if not (isinstance(p, dict) and p.get("port_poe")):
                    continue
                w = num(p.get("poe_power"), lo=0, hi=1000)
                idx = p.get("port_idx")
                if w is None or not isinstance(idx, int) or isinstance(idx, bool):
                    continue
                poe_ports.append((idx, w, tidy(p.get("name"))))
            if poe_ports and dev.get("type") != "uap":
                v["switches"] += 1
                v["poe"] = (v["poe"] or 0) + sum(w for _, w, _ in poe_ports)
                budget = num(dev.get("total_max_power"), lo=0, hi=100000)
                if budget:
                    v["poe_budget"] = (v["poe_budget"] or 0) + budget
                mac = re.sub(r"[^0-9a-f]", "", str(dev.get("mac", "")).lower())[-4:] or "0000"
                sw_name = tidy(dev.get("name")) or str(dev.get("model") or "Switch")
                for idx, w, pname in poe_ports:
                    ds = f"p{mac}_{idx}"
                    v["poe_ports"][ds] = w
                    label = f"Port {idx}"
                    if pname and pname.lower() != label.lower():
                        label += f" {pname}"
                    v["poe_port_names"][ds] = (sw_name, idx, label)

            ports = [(k, p) for k, p in sorted(dev.items())
                     if WAN_PORT.match(k) and isinstance(p, dict)
                     and cnt(p.get("rx_bytes")) is not None and cnt(p.get("tx_bytes")) is not None]
            if not ports:
                continue  # not a gateway, or no WAN in use
            v["gateways"] += 1
            rx += sum(int(cnt(p["rx_bytes"])) for _, p in ports)
            tx += sum(int(cnt(p["tx_bytes"])) for _, p in ports)
            # Which counters went into the sum: if this changes between runs, the
            # sum jumps, so that run's WAN traffic is stored as unknown.
            v["wan_ports"] += [f"{dev.get('mac', '?')}/{k}" for k, _ in ports]

            ss = dev.get("system-stats") or {}
            sysst = dev.get("sys_stats") or {}
            if v["cpu"] is None:
                v["cpu"] = num(ss.get("cpu"), lo=0, hi=100)
            if v["mem_total"] is None:
                total = cnt(sysst.get("mem_total"))
                pct = num(ss.get("mem"), lo=0, hi=100)
                used = cnt(sysst.get("mem_used"))
                if used is not None and total and used > total:
                    used = None
                if total:
                    v["mem_total"] = total
                    # The percentage is what the UniFi UI shows; prefer it.
                    v["mem_used"] = total * pct / 100 if pct is not None else used
            if v["uptime"] is None:
                v["uptime"] = cnt(dev.get("uptime"))

    if v["gateways"]:
        v["rx"], v["tx"] = rx, tx
    if v["switches"] and v["poe_budget"] is None and POE_BUDGET:
        v["poe_budget"] = float(POE_BUDGET)
    # Live latency: ping from this server (UniFi's own figure barely moves).
    lat, loss = ping(PING_TARGET)
    v["loss"] = loss
    if loss is not None:
        v["latency"] = lat   # None when every ping was lost
    return v


FLOW_RISKS = ("low", "medium", "high")   # the levels the console accepts
FLOW_DELAY = 60          # seconds; flows still being logged are counted next run
FLOW_MAX_WINDOW = 3600   # never count more than an hour at once


def _flows_state_file():
    return os.path.join(os.path.dirname(FLOWS_RRD_FILE), "flows.state")


def flows_window(now=None):
    """(start, end) of the flows not stored yet, or None if the last run was
    too recent. The flows RRD's last update is the checkpoint: a window only
    counts as done once it is in the RRD, so a failed write is retried and a
    crash after the write cannot count it twice."""
    end = int(now if now is not None else time.time()) - FLOW_DELAY
    last = rrd_last(FLOWS_RRD_FILE)
    if last is None:
        st = _load(_flows_state_file(), {})
        last = st.get("to") if isinstance(st.get("to"), int) else None
    if last is not None and last >= end:
        # The RRD is already at or past the window's end (just created: its
        # start is "now", which is after end; or the clock went back). Nothing
        # can be stored before its last update, so wait until time catches up.
        return None
    if last is None:
        start = end - STEP
    elif last < end - FLOW_MAX_WINDOW:
        log.info("flows: %d minutes not stored (no run); counting from %d minutes ago",
                 (end - last) // 60, STEP // 60)
        start = end - STEP
    else:
        start = last
    if end - start < STEP // 2:
        return None
    return start, end


def collect_flows(key, window=None):
    """Count the blocked flows per risk level in the window (start, end).
    Returns {"low": n, "medium": n, "high": n, "total": n, "seconds": s,
    "end": end}, or None if there is nothing to count yet. Writes nothing."""
    window = window or flows_window()
    if window is None:
        return None
    start, end = window
    counts = {r: 0 for r in FLOW_RISKS}
    for site in site_refs(key):
        path = f"/proxy/network/v2/api/site/{urllib.parse.quote(site, safe='')}/traffic-flows"
        for risk in FLOW_RISKS:
            try:
                ans = get_json(path, key, post={
                    "timestampFrom": start * 1000, "timestampTo": end * 1000,
                    "pageNumber": 0, "pageSize": 1, "risk": [risk],
                })
            except Fail as e:
                raise Fail(f"flows: {e}")
            n = ans.get("total_element_count")
            if isinstance(n, bool) or not isinstance(n, int) or n < 0:
                raise Fail("flows: unexpected answer from the console (no count)")
            counts[risk] += n
    counts["total"] = sum(counts[r] for r in FLOW_RISKS)
    counts["seconds"] = end - start
    counts["end"] = end
    return counts


# Traffic per app (UniFi's Traffic Identification), grouped by category.
# The category numbers and names are the ones the UniFi Network UI uses.
APP_GROUPS = [
    # ds name, label, colour, category numbers
    ("streaming", "Streaming", "#DC2626", {4}),
    ("web", "Web", "#2563EB", {13}),
    ("social", "Social", "#DB2777", {24}),
    ("games", "Games", "#9333EA", {8}),
    ("calls", "Calls & messaging", "#16A34A", {0, 6, 15}),
    ("files", "File transfer/P2P", "#CA8A04", {1, 3}),
    ("protocols", "Network protocols", "#0891B2", {18, 19, 20}),
    ("unknown", "Unknown", "#9CA3AF", {255}),
    ("other", "Other", "#4B5563", None),   # everything else
]
APP_BUCKET = 300          # the console counts traffic in 5-minute buckets
APP_MAX_BUCKETS = 12      # catch up at most an hour after a gap


def _apps_state_file():
    return os.path.join(os.path.dirname(APPS_RRD_FILE), "apps.state")


def _app_group(cat):
    for name, _, _, cats in APP_GROUPS:
        if cats is not None and cat in cats:
            return name
    return "other"


def apps_buckets(newest_only=False, now=None):
    """Ends of the finished 5-minute buckets not stored yet, oldest first. The
    apps RRD's last update is the checkpoint, so a bucket only counts as done
    once it is in the RRD (retries are safe; nothing is stored twice)."""
    last_done = (int(now if now is not None else time.time()) // APP_BUCKET) * APP_BUCKET - APP_BUCKET
    if newest_only:
        return [last_done]
    last = rrd_last(APPS_RRD_FILE)
    if last is None:
        st = _load(_apps_state_file(), {})
        last = st.get("done") if isinstance(st.get("done"), int) else None
    if last is None or last > last_done:
        last = last_done - APP_BUCKET
    elif last < last_done - APP_MAX_BUCKETS * APP_BUCKET:
        log.info("top apps: %d minutes not stored (no run); catching up the last hour",
                 (last_done - last) // 60)
        last = last_done - APP_MAX_BUCKETS * APP_BUCKET
    last -= last % APP_BUCKET
    return list(range(last + APP_BUCKET, last_done + 1, APP_BUCKET))


def collect_apps(key, ends):
    """Bytes per app group for each bucket ending at one of ends.
    Returns a list of (bucket end, {group: bytes}), oldest first. Writes nothing."""
    out = []
    for end in ends:
        groups = {g[0]: 0 for g in APP_GROUPS}
        for site in site_refs(key):
            path = (f"/proxy/network/v2/api/site/{urllib.parse.quote(site, safe='')}/traffic"
                    f"?start={(end - APP_BUCKET) * 1000}&end={end * 1000 - 1}&includeUnidentified=true")
            try:
                ans = get_json(path, key)
            except Fail as e:
                raise Fail(f"top apps: {e}")
            apps = ans.get("total_usage_by_app")
            if not isinstance(apps, list):
                raise Fail("top apps: unexpected answer from the console (no app list)")
            for app in apps:
                if not isinstance(app, dict):
                    continue
                b = cnt(app.get("total_bytes"))
                if b is None:
                    b = (cnt(app.get("bytes_received")) or 0) + (cnt(app.get("bytes_transmitted")) or 0)
                cat = app.get("category")
                groups[_app_group(int(cat) if isinstance(cat, (int, float)) and not isinstance(cat, bool)
                                  else -1)] += b
        out.append((end, groups))
    return out


# ------------------------------------------------------------ data usage --
# WAN data usage, counted from the gateway's WAN byte counters on every run
# (exact), in usage.rrd and per day in usage-days.json.
#
# Earlier days: Cloud Gateways keep no WAN usage history (their stat/report
# reports are empty). The only history they keep is Traffic Identification,
# the per-app traffic UniFi shows, which can be asked for any day. It measures
# the clients' traffic as the gateway recognised it, not the WAN port, and
# often sees only part of it (encrypted or unrecognised traffic is missed).
# So it is first compared with what this script counted on the WAN, day by
# day, over the first full days of counting. If the share it sees is steady
# from day to day, earlier days are filled in from it, scaled by that share,
# into usage-history.rrd and marked as estimates. If the share jumps around,
# nothing is filled in.

USAGE_VERSION = 2
FILL_DAYS = 370            # how far back to look
FILL_BUDGET = 20           # seconds of filling in per run at most
FILL_COMPARE_DAYS = 3      # full counted days to compare over
FILL_MIN_RATIO, FILL_MAX_RATIO = 0.25, 1.50   # share of the WAN traffic it must see
FILL_MAX_SPREAD = 1.30     # the day with the highest share / the lowest
FILL_MIN_DAY_BYTES = 100e6  # a day with less traffic says too little


def _usage_rrd():
    return USAGE_RRD_FILE or os.path.join(os.path.dirname(RRD_FILE), "usage.rrd")


def _usage_path(name):
    return os.path.join(os.path.dirname(_usage_rrd()), name)


def _load(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _save(path, data):
    """Write JSON atomically: a temporary file in the same folder, flushed to
    disk, then renamed over the old one, so a crash leaves the old or the new
    file, never half of one."""
    write_atomic(path, json.dumps(data))


def write_atomic(path, text):
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _sites(key):
    return site_refs(key)


def keep_aside(path, why):
    """Rename a file that is no longer used to path.bak-<date> instead of
    deleting it, so no history is ever destroyed. Returns the new name."""
    if not os.path.exists(path):
        return None
    new = f"{path}.bak-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}"
    os.replace(path, new)
    log.warning("kept %s aside as %s (%s)", os.path.basename(path), os.path.basename(new), why)
    return new


INTERNAL_CATEGORIES = {18, 19, 20}   # "Network protocols": often traffic inside your own network


def traffic_id_bytes(key, sites, start, end, exclude=()):
    """[download, upload] bytes that Traffic Identification saw in [start, end),
    leaving out the app categories in exclude."""
    rx = tx = 0
    for site in sites:
        path = (f"/proxy/network/v2/api/site/{urllib.parse.quote(site, safe='')}/traffic"
                f"?start={int(start * 1000)}&end={int(end * 1000) - 1}&includeUnidentified=true")
        ans = get_json(path, key)
        apps = ans.get("total_usage_by_app")
        if not isinstance(apps, list):
            raise Fail("Traffic Identification: unexpected answer from the console (no app list)")
        for app in apps:
            if not isinstance(app, dict) or app.get("category") in exclude:
                continue
            rx += cnt(app.get("bytes_received")) or 0
            tx += cnt(app.get("bytes_transmitted")) or 0
    return [rx, tx]


def _local_day(ts):
    return datetime.date.fromtimestamp(ts).isoformat()


def _day_start(day):
    return datetime.datetime.combine(datetime.date.fromisoformat(day), datetime.time()).timestamp()


def update_usage(key, v):
    """Count the WAN bytes since the last run, then fill in a little history.

    Order: the RRD first, then usage-days.json, then usage.state. If a run
    stops after the RRD write but before the state is saved, the next run sees
    that the RRD is newer than the state and starts counting again from the
    current counters instead of counting that interval twice."""
    path = _usage_rrd()
    state_path, days_path = _usage_path("usage.state"), _usage_path("usage-days.json")
    st = _load(state_path, None)
    days = _load(days_path, {})
    now = time.time()
    if not isinstance(days, dict):
        keep_aside(days_path, "it could not be read")
        days = {}
    if os.path.exists(state_path) and not isinstance(st, dict):
        # Damaged state: keep the counted days and usage.rrd, keep the damaged
        # file aside, and start counting again from the current counters.
        log.warning("data usage: usage.state could not be read; counting goes on from now, "
                    "the days counted so far are kept")
        keep_aside(state_path, "it could not be read")
        st = {"v": USAGE_VERSION, "first": now, "fill": {}}
    st = st if isinstance(st, dict) else {}
    if st.get("v") != USAGE_VERSION:
        # First run, or files from the first version (gateway reports): keep
        # them aside, never delete them.
        for f in (path, path + ".state", _usage_path("usage.json"), _usage_path("usage-history.rrd"),
                  days_path):
            keep_aside(f, "data usage started again")
        days = {}
        st = {"v": USAGE_VERSION, "first": now, "fill": {}}
    if not os.path.exists(path):
        rrdtool("create", path, "--step", 3600, "--start", int(now) - 3600, "--no-overwrite",
                f"DS:rx:GAUGE:{2 * 86400}:0:U", f"DS:tx:GAUGE:{2 * 86400}:0:U",
                "RRA:AVERAGE:0.5:1:1500", "RRA:AVERAGE:0.5:24:1900")

    rx, tx = v.get("rx"), v.get("tx")
    if rx is not None and tx is not None:
        last = st.get("last") if isinstance(st.get("last"), dict) else None
        stored = rrd_last(path) or 0
        if last and stored > last.get("t", 0) + 1:
            log.warning("data usage: the last run stopped after storing its count; "
                        "starting again from the current counters (no double counting)")
            last = None
        if (last and rx >= last["rx"] and tx >= last["tx"] and 0 < now - last["t"] <= 2 * 86400
                and int(now) > stored):
            drx, dtx, dt = rx - last["rx"], tx - last["tx"], now - last["t"]
            rrdtool("update", path, f"{int(now)}:{drx / dt:.3f}:{dtx / dt:.3f}")
            # bytes down, up, seconds counted, and when this count started
            c = st.setdefault("counted", [0, 0, 0, last["t"]])
            c[0] += drx
            c[1] += dtx
            c[2] += dt
            day = days.setdefault(_local_day(now), [0, 0, "counted"])
            day[0] += drx
            day[1] += dtx
            day[2] = "counted"
            _save(_usage_path("usage-days.json"), days)
        # A counter that went down means the gateway restarted: start again from here.
        st["last"] = {"t": now, "rx": rx, "tx": tx}
        _save(_usage_path("usage.state"), st)

    try:
        fill_history(key, v, st, days)
    finally:
        _save(_usage_path("usage-days.json"), days)
        _save(_usage_path("usage.state"), st)


def _next_day(d):
    return (datetime.date.fromisoformat(d) + datetime.timedelta(days=1)).isoformat()


def compare_days(st, days, now):
    """The full days this script counted itself: after the day counting
    started, before today, with enough traffic. [(day, [rx, tx]), ...] oldest first."""
    first_day, today = _local_day(st["first"]), _local_day(now)
    out = []
    for d in sorted(days):
        row = days[d]
        if (first_day < d < today and isinstance(row, list) and len(row) == 3
                and row[2] == "counted" and row[0] + row[1] >= FILL_MIN_DAY_BYTES):
            out.append((d, [row[0], row[1]]))
    return out


def fill_history(key, v, st, days):
    fill = st.setdefault("fill", {})
    if fill.get("method") != "steady":
        # Earlier versions compared one period and wanted 80-125% agreement;
        # a steady share is what matters, so compare again the new way.
        fill.clear()
        fill["method"] = "steady"
        for d in [d for d, row in days.items() if isinstance(row, list) and row[2:3] == ["estimate"]]:
            del days[d]
        keep_aside(_usage_path("usage-history.rrd"), "the estimate is made again")
    if fill.get("status") in ("done", "skipped"):
        return
    now = time.time()
    first_day = _local_day(st["first"])
    sites = _sites(key)
    if not fill.get("status"):
        cmp = compare_days(st, days, now)
        if len(cmp) < FILL_COMPARE_DAYS:
            fill["note"] = (f"waiting for {FILL_COMPARE_DAYS} full days of counting to compare with "
                            f"({len(cmp)} so far)")
            return
        cmp = cmp[:FILL_COMPARE_DAYS]
        # Try all identified traffic, and the same without "Network protocols",
        # which can be traffic between your own networks that never reaches
        # the internet. Use whichever gives the steadiest share.
        tries = []
        for excl in ((), sorted(INTERNAL_CATEGORIES)):
            per_day, wan, ti = [], [0, 0], [0, 0]
            for d, w in cmp:
                t = traffic_id_bytes(key, sites, _day_start(d), _day_start(_next_day(d)), excl)
                if min(t) <= 0:
                    per_day = None
                    break
                per_day.append(sum(t) / sum(w))
                for i in (0, 1):
                    wan[i] += w[i]
                    ti[i] += t[i]
            if per_day:
                tries.append((max(per_day) / min(per_day), sum(ti) / sum(wan), per_day, wan, ti, excl))
        if not tries:
            fill.update(status="skipped", note="Traffic Identification has no data for the counted days "
                                               "(is it turned on?)")
            return
        spread, ratio, per_day, wan, ti, excl = min(tries, key=lambda x: x[0])
        shares = ", ".join(f"{r:.0%}" for r in per_day)
        if spread > FILL_MAX_SPREAD or not FILL_MIN_RATIO <= ratio <= FILL_MAX_RATIO:
            fill.update(status="skipped",
                        note=f"Traffic Identification saw {shares} of the WAN traffic on the "
                             f"first {len(per_day)} counted days; that is not steady enough "
                             f"to estimate earlier days from")
            return
        log.info("data usage: Traffic Identification saw %s of the WAN traffic; "
                 "estimating earlier days from it", shares)
        fill.update(status="filling", factor=[wan[0] / ti[0], wan[1] / ti[1]], shares=per_day,
                    ratio=ratio, exclude=list(excl), next=_local_day(now - FILL_DAYS * 86400), empty=0)
        hist = _usage_path("usage-history.rrd")
        if not os.path.exists(hist):
            rrdtool("create", hist, "--step", 86400, "--start", int(_day_start(fill["next"])) - 86400,
                    f"DS:rx:GAUGE:{2 * 86400}:0:U", f"DS:tx:GAUGE:{2 * 86400}:0:U",
                    "RRA:AVERAGE:0.5:1:1900")

    hist = _usage_path("usage-history.rrd")
    started = time.time()
    rows, new_days, nxt = [], {}, fill["next"]
    while nxt < first_day and time.time() - started < FILL_BUDGET:
        a = _day_start(nxt)
        b = _day_start((datetime.date.fromisoformat(nxt) + datetime.timedelta(days=1)).isoformat())
        ti = traffic_id_bytes(key, sites, a, b, fill.get("exclude") or ())
        if sum(ti) > 0:
            est = [ti[0] * fill["factor"][0], ti[1] * fill["factor"][1]]
            new_days[nxt] = [est[0], est[1], "estimate"]
            rows.append(f"{int(b)}:{est[0] / (b - a):.3f}:{est[1] / (b - a):.3f}")
        nxt = (datetime.date.fromisoformat(nxt) + datetime.timedelta(days=1)).isoformat()
    if rows:
        # --skip-past-updates: days already stored by an interrupted run are skipped.
        rrdtool("update", hist, "--skip-past-updates", *rows)
    # Only now, with the RRD written, do the days count as done.
    days.update(new_days)
    if new_days:
        fill.setdefault("oldest", min(new_days))
    fill["next"] = nxt
    if fill["next"] >= first_day:
        # The first day itself: estimate the hours before counting started.
        a = _day_start(first_day)
        if st["first"] - a > 60:
            ti = traffic_id_bytes(key, sites, a, st["first"], fill.get("exclude") or ())
            if sum(ti) > 0:
                day = days.setdefault(first_day, [0, 0, "counted"])
                day[0] += ti[0] * fill["factor"][0]
                day[1] += ti[1] * fill["factor"][1]
                day[2] = "estimate"
        fill["status"] = "done"
        shares = ", ".join(f"{r:.0%}" for r in fill.get("shares", [fill.get("ratio", 1)]))
        fill["note"] = (f"days before {first_day} (marked ~) estimated from Traffic Identification, "
                        f"which saw {shares} of the WAN traffic on the days compared"
                        + (f"; from {fill['oldest']}" if fill.get("oldest") else " (none found)"))


def usage_totals():
    """Bytes [down, up] and whether estimated, for today, yesterday, this month
    and last month, from usage-days.json."""
    days = _load(_usage_path("usage-days.json"), None)
    if days is None:
        return None
    today = datetime.date.today()
    month = today.replace(day=1)
    last_month = (month - datetime.timedelta(days=1)).replace(day=1)

    def total(a, b):   # days a <= d < b
        t = [0, 0, False]
        for d, (rx, tx, kind) in days.items():
            if a.isoformat() <= d < b.isoformat():
                t[0] += rx
                t[1] += tx
                t[2] = t[2] or kind == "estimate"
        return t
    one = datetime.timedelta(days=1)
    return {"today": total(today, today + one), "yesterday": total(today - one, today),
            "this_month": total(month, today + one), "last_month": total(last_month, month),
            "month": month.strftime("%B"), "last_month_name": last_month.strftime("%B")}


def fmt_bytes(b):
    return f"{b / 1e12:.2f} TB" if b >= 1e12 else f"{b / 1e9:.1f} GB"


def usage_html():
    u = usage_totals()
    if not u:
        return ""
    tiles = [("Today", u["today"]), ("Yesterday", u["yesterday"]),
             (u["month"], u["this_month"]), (u["last_month_name"], u["last_month"])]
    note = _load(_usage_path("usage.state"), {}).get("fill", {}).get("note", "")
    est = any(t[2] for _, t in tiles)
    return ('<section><h2>Data usage</h2><div class="status">' + "".join(
        f'<div><b>{"~" if e else ""}{fmt_bytes(rx + tx)}</b><span>{html.escape(name)}</span>'
        f'<small>&darr; {fmt_bytes(rx)} &nbsp; &uarr; {fmt_bytes(tx)}</small></div>'
        for name, (rx, tx, e) in tiles) + "</div>"
        + (f'<p class="note">~ includes estimated days: {html.escape(note)}.</p>' if est and note else "")
        + "</section>")


# ---------------------------------------------------------------- server --
# This machine (the one running the script): CPU, memory, disks, uptime,
# network traffic and temperatures, read from /proc and /sys on Linux and
# from sysctl, df and netstat on OpenBSD.

IS_OPENBSD = sys.platform.startswith("openbsd")


def _own_dir():
    """This machine's own data: servers, electricity, SSH key, health, log.
    The same as the UniFi data's folder unless DATA_DIR says otherwise (on a
    display machine, whose UniFi data comes from the collector)."""
    return DATA_DIR or os.path.dirname(RRD_FILE)


def _server_file(name):
    return os.path.join(_own_dir(), name)


def _run(*cmd):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20,
                           env=dict(os.environ, LC_ALL="C"))
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _read(path):
    try:
        with open(path) as fh:
            return fh.read()
    except OSError:
        return ""


def _cpu_ticks():
    """(busy, total) CPU time since boot, in ticks."""
    if IS_OPENBSD:
        vals = [int(x) for x in re.findall(r"\d+", _run("sysctl", "-n", "kern.cp_time"))]
        if len(vals) < 5:
            return None
        return sum(vals) - vals[-1], sum(vals)   # idle is last
    line = _read("/proc/stat").splitlines()[:1]
    vals = [int(x) for x in line[0].split()[1:9]] if line else []
    if len(vals) < 5:
        return None
    total = sum(vals)
    return total - vals[3] - vals[4], total       # minus idle and iowait


def _mem():
    """(used, total) bytes."""
    if IS_OPENBSD:
        total = num(_run("sysctl", "-n", "hw.physmem").strip())
        lines = _run("vmstat").splitlines()
        if not total or len(lines) < 3:
            return None, total
        head, vals = lines[1].split(), lines[2].split()
        if "fre" not in head or len(vals) != len(head):
            return None, total
        m = re.match(r"([\d.]+)([KMGT]?)", vals[head.index("fre")])
        free = float(m.group(1)) * {"": 1024, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3,
                                    "T": 1024 ** 4}[m.group(2)] if m else None
        return (total - free if free is not None else None), total
    info = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, rest = line.partition(":")
        if rest.split():
            info[k] = int(rest.split()[0]) * 1024
    total, avail = info.get("MemTotal"), info.get("MemAvailable")
    return (total - avail if total and avail is not None else None), total


def _uptime():
    if IS_OPENBSD:
        out = _run("sysctl", "-n", "kern.boottime").strip()
        if out.isdigit():
            return time.time() - int(out)
        try:
            return time.time() - time.mktime(time.strptime(out, "%a %b %d %H:%M:%S %Y"))
        except ValueError:
            return None
    try:
        return float(_read("/proc/uptime").split()[0])
    except (IndexError, ValueError):
        return None


def _disks():
    """{mount point: [used bytes, size bytes]} for real disks."""
    wanted = SERVER_DISKS.split()
    out, seen = {}, set()
    for line in _run("df", "-kP").splitlines()[1:]:
        f = line.split()
        if len(f) < 6:
            continue
        dev, size, used, mnt = f[0], f[1], f[2], " ".join(f[5:])
        if wanted:
            if mnt not in wanted:
                continue
        elif not dev.startswith("/dev/") or dev.startswith("/dev/loop") or dev in seen:
            continue
        seen.add(dev)
        try:
            out[mnt] = [int(used) * 1024, int(size) * 1024]
        except ValueError:
            pass
    return out


def _net():
    """{interface: [bytes in, bytes out]} since boot."""
    wanted = SERVER_INTERFACES.split()
    out = {}
    if IS_OPENBSD:
        for line in _run("netstat", "-ibn").splitlines()[1:]:
            f = line.split()
            if len(f) < 5 or not f[2].startswith("<Link"):
                continue
            name = f[0].rstrip("*")
            if wanted and name not in wanted:
                continue
            if not wanted and re.match(r"(lo|enc|pflog|pfsync|carp)\d", name):
                continue
            try:
                out[name] = [int(f[-2]), int(f[-1])]
            except ValueError:
                pass
        return out
    for line in _read("/proc/net/dev").splitlines()[2:]:
        name, _, rest = line.partition(":")
        name, f = name.strip(), rest.split()
        if len(f) < 9:
            continue
        if wanted:
            if name not in wanted:
                continue
        elif not os.path.exists(f"/sys/class/net/{name}/device"):   # physical only
            continue
        out[name] = [int(f[0]), int(f[8])]
    return out


def _temps():
    """{label: degrees C}."""
    out = {}
    if IS_OPENBSD:
        for m in re.finditer(r"^hw\.sensors\.([^.]+)\.(temp\d+)=([\d.]+) degC(?: \(([^)]*)\))?",
                             _run("sysctl", "hw.sensors"), re.M):
            out[f"{m.group(1)} {m.group(4) or m.group(2)}"] = float(m.group(3))
        return out
    names = {}
    for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        name = _read(f"{hw}/name").strip() or os.path.basename(hw)
        names[name] = names.get(name, 0) + 1
        tag = name if names[name] == 1 else f"{name} {names[name]}"
        inputs = sorted(glob.glob(f"{hw}/temp*_input"))
        if name == "coretemp":   # keep the package, not every core
            pkg = [i for i in inputs if _read(i.replace("_input", "_label")).startswith("Package")]
            inputs = pkg or inputs[:1]
        else:
            inputs = inputs[:1]
        for i in inputs:
            v = num(_read(i).strip())
            label = _read(i.replace("_input", "_label")).strip()
            if v is not None and -40 < v / 1000 < 150:
                out[f"{tag} {label}".strip() if name == "coretemp" and len(inputs) > 1 else tag] = v / 1000
    if not out:
        for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
            v = num(_read(f"{z}/temp").strip())
            if v is not None and -40 < v / 1000 < 150:
                out[_read(f"{z}/type").strip() or os.path.basename(z)] = v / 1000
    return out


SENSOR_NAMES = [   # hwmon / sensor driver name (start) -> what it is
    (("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu"), "CPU"),
    (("nouveau", "amdgpu", "radeon", "i915", "xe"), "Graphics card"),
    (("nvme",), "NVMe drive"),
    (("drivetemp",), "Disk"),
    (("acpitz",), "Motherboard"),
    (("asus", "nct", "it87", "f71", "w83"), "Motherboard sensor"),
    (("pch_",), "Chipset"),
    (("iwlwifi", "mt7", "ath"), "Wi-Fi card"),
]


def sensor_name(raw):
    """'nouveau' -> 'Graphics card', 'nvme 2' -> 'NVMe drive 2', unknown -> as is."""
    head, _, rest = raw.partition(" ")
    for starts, name in SENSOR_NAMES:
        if head.lower().startswith(starts):
            extra = re.sub(r"^(temp\d+|Package id \d+)$", "", rest).strip()
            return f"{name} {extra}".strip() if extra and not extra.isdigit() else (
                f"{name} {rest}" if rest.isdigit() else name)
    return raw


def _sds(prefix, key):
    return prefix + hashlib.sha1(key.encode()).hexdigest()[:10]


def collect_server(commit=True):
    sv = {"host": socket.gethostname(), "uptime": _uptime(), "cpu": None,
          "mem": _mem(), "disks": _disks(), "net": _net(), "temps": _temps()}
    st = _load(_server_file("server.state"), {})
    # The longest uptime seen so far, and when that run of uptime started.
    now = time.time()
    if sv["uptime"] is not None:
        rec = st.get("record") or {}
        if sv["uptime"] >= rec.get("seconds", 0):
            st["record"] = {"seconds": sv["uptime"], "boot": now - sv["uptime"], "until": now}
    sv["record"] = st.get("record")
    ticks = _cpu_ticks()
    if ticks and st.get("cpu"):
        db, dt = ticks[0] - st["cpu"][0], ticks[1] - st["cpu"][1]
        if dt > 0 and 0 <= db <= dt:
            sv["cpu"] = 100.0 * db / dt
    if ticks:
        st["cpu"] = list(ticks)
    if commit:   # --check reads only
        _save(_server_file("server.state"), st)
    return sv


def update_server_rrds(sv):
    names = {}
    if sv["cpu"] is not None:
        update_dynamic_rrd(_server_file("server-cpu.rrd"), {"cpu": sv["cpu"]}, "0:100")
    if sv["uptime"] is not None:
        update_dynamic_rrd(_server_file("server-uptime.rrd"), {"uptime": sv["uptime"]})
    used, total = sv["mem"]
    if total:
        update_dynamic_rrd(_server_file("server-mem.rrd"), {"used": used, "total": total})
    disks = {}
    for mnt, (u, size) in sv["disks"].items():
        ds = _sds("d", mnt)
        disks[ds] = 100.0 * u / size if size else None
        names[ds] = mnt
    update_dynamic_rrd(_server_file("server-disk.rrd"), disks, "0:100")
    net = {}
    for ifc, (rx, tx) in sv["net"].items():
        net[_sds("r", ifc)], net[_sds("t", ifc)] = rx, tx
        names[_sds("r", ifc)] = names[_sds("t", ifc)] = ifc
    update_dynamic_rrd(_server_file("server-net.rrd"), net, dstype="DERIVE")
    if net:
        ensure_max(_server_file("server-net.rrd"), list(net), WAN_MAX_BYTES)
    temps = {}
    for label, v in sv["temps"].items():
        temps[_sds("c", label)] = v
        names[_sds("c", label)] = sensor_name(label)
    update_dynamic_rrd(_server_file("server-temp.rrd"), temps, "U:U")
    _merge_names(_server_file("server-names.json"), names)
    _save(_server_file("server-status.json"), {k: sv[k] for k in sv} | {"time": int(time.time())})


def server_html():
    sv = _load(_server_file("server-status.json"), None)
    if not sv:
        return ""
    used, total = sv.get("mem") or (None, None)
    temps = sv.get("temps") or {}
    rec = sv.get("record") or {}
    tiles = [("Uptime", fmt_uptime(sv.get("uptime")) or "?",
              f"longest {fmt_uptime(rec['seconds'])}" if rec.get("seconds") else sv.get("host", "")),
             ("CPU", f"{sv['cpu']:.0f}%" if sv.get("cpu") is not None else "?", "in use"),
             ("Memory", f"{used / total * 100:.0f}%" if used and total else "?",
              f"{used / 1e9:.1f} of {total / 1e9:.1f} GB" if used and total else ""),
             disk_tile(sv.get("disks"))]
    if temps:
        hot = max(temps.items(), key=lambda kv: kv[1])
        tiles.append(("Hottest", f"{hot[1]:.0f}°C", sensor_name(hot[0])))
    cols = len(tiles)
    return (f'<section class="status" style="grid-template-columns: repeat({cols}, 1fr)">' + "".join(
        f'<div><b>{html.escape(str(val))}</b><span>{html.escape(name)}</span>'
        f'<small>{html.escape(note)}</small></div>' for name, val, note in tiles) + "</section>")


SERVER_GRAPHS = [("server-uptime", "Uptime"), ("server-cpu", "CPU"), ("server-mem", "Memory"), ("server-disk", "Disk space"),
                 ("server-net", "Network traffic"), ("server-temp", "Temperature")]


def machine_groups():
    """[(graph prefix, folder, machines.json)] of polled servers: on a display
    machine first those the collector at home polls (on the LAN; "hm-"
    graphs), then those this machine polls itself ("m-" graphs)."""
    groups = [("hm", os.path.dirname(RRD_FILE))] if ROLE == "display" else []
    groups.append(("m", _own_dir()))
    out = []
    for prefix, folder in groups:
        saved = _load(os.path.join(folder, "machines.json"), {})
        saved = dict(saved) if isinstance(saved, dict) else {}
        # The collector's list comes over the network, and the ids end up in
        # file names and in the pages: only ids that MACHINE allows too.
        order = saved.get("order") if isinstance(saved.get("order"), list) else []
        saved["order"] = [i for i in order if isinstance(i, str) and MACHINE_ID_RE.fullmatch(i)]
        if not isinstance(saved.get("machines"), dict):
            saved["machines"] = {}
        out.append((prefix, folder, saved))
    return out


MACHINE_STALE = 3600   # a list nobody has updated for an hour: its poller stopped


def polled_machines():
    """[(graph prefix, folder, id, machine)] in the order shown. Every poll
    stamps each machine, also one that is offline; a machine without a recent
    stamp is no longer polled by anyone and is left out."""
    out = []
    now = time.time()
    for prefix, folder, saved in machine_groups():
        for mid in saved.get("order") or []:
            m = (saved.get("machines") or {}).get(mid)
            if isinstance(m, dict) and now - (num(m.get("time")) or 0) <= MACHINE_STALE:
                out.append((prefix, folder, mid, m))
    return out


def retire_machines():
    """No MACHINE lines (any more): empty the list of polled machines, so it
    isn't shown, or sent to a display machine, as if they were still polled.
    Their uptime records and RRD files stay."""
    path = _server_file("machines.json")
    saved = _load(path, None)
    if isinstance(saved, dict) and saved.get("order"):
        records = saved.get("records") or {}
        for mid, m in (saved.get("machines") or {}).items():
            if isinstance(m, dict) and m.get("record"):
                records.setdefault(mid, m["record"])
        _save(path, {"machines": {}, "order": [], "records": records})
        log.info("no MACHINE lines: emptied the list of polled machines (%s)", ", ".join(saved["order"]))


def _polled_graph(name):
    """"hm-holly-cpu" -> (folder, "holly", machine), for the graph code."""
    prefix, rest = name.split("-", 1)
    mid = rest.rsplit("-", 1)[0]
    for p, folder, saved in machine_groups():
        if p == prefix:
            return folder, mid, ((saved.get("machines") or {}).get(mid) or {})
    return _own_dir(), mid, {}


def _home_file(name):
    """A file the collector at home sent (on a display machine)."""
    return os.path.join(os.path.dirname(RRD_FILE), name)


def home_machine():
    """On a display machine: the collector at home as a machine, from its own
    server statistics that it sends with the UniFi data; else None."""
    if ROLE != "display":
        return None
    sv = _load(_home_file("server-status.json"), None)
    if not isinstance(sv, dict) or not os.path.exists(_home_file("server-uptime.rrd")):
        return None
    last = rrd_last(_home_file("server-uptime.rrd")) or 0
    online = time.time() - last <= 3 * STEP
    return {"title": sv.get("host") or "Home", "host": sv.get("host"), "os": None, "online": online,
            "error": None, "uptime": sv.get("uptime"), "cpu": sv.get("cpu"), "load": None,
            "mem": sv.get("mem") or [None, None], "disks": sv.get("disks") or {}, "net": {},
            "services": [], "record": sv.get("record") or {}}


def _graph_source(name):
    """(kind, rrd path, {data source: label}, uptime record) for a server
    graph ("server-cpu", this machine), a polled machine's ("m-vps1-cpu"), or
    the collector at home's ("h-cpu", on a display machine)."""
    kind = name.rsplit("-", 1)[1]
    if name.startswith("h-"):
        sv = _load(_home_file("server-status.json"), {}) or {}
        return (kind, _home_file(f"server-{kind}.rrd"), _load(_home_file("server-names.json"), {}),
                sv.get("record") or {})
    if name.startswith("server-"):
        return (kind, _server_file(name + ".rrd"), _load(_server_file("server-names.json"), {}),
                (_load(_server_file("server-status.json"), {}) or {}).get("record") or {})
    folder, mid, m = _polled_graph(name)
    return (kind, os.path.join(folder, f"m-{mid}-{kind}.rrd"),
            _load(os.path.join(folder, f"m-{mid}-names.json"), {}), m.get("record") or {})


def _graph_disks(name):
    """{mount: [used, total]} now, for a server's disk graph."""
    if name.startswith("server-"):
        sv = _load(_server_file("server-status.json"), {})
    elif name.startswith("h-"):
        sv = _load(_home_file("server-status.json"), {})
    else:
        sv = _polled_graph(name)[2]
    disks = (sv or {}).get("disks") if isinstance(sv, dict) else None
    return disks if isinstance(disks, dict) else {}


def server_graph_defs(name):
    kind, path, names, rec = _graph_source(name)
    q = path.replace(":", "\\:")
    if kind == "uptime":
        d = [f"DEF:u={q}:uptime:AVERAGE", f"DEF:um={q}:uptime:MAX",
             "CDEF:days=u,86400,/", "CDEF:daysm=um,86400,/",
             "VDEF:dl=days,LAST", "VDEF:dp=daysm,MAXIMUM",
             f"AREA:days{BLUE}80:Uptime\\n",
             "GPRINT:dl:Now\\:                          %8.1lf days\\n",
             "GPRINT:dp:Longest in this period\\:       %8.1lf days\\n"]
        if rec.get("seconds"):
            when = ""
            if isinstance(rec.get("boot"), (int, float)) and isinstance(rec.get("until"), (int, float)):
                ongoing = time.time() - rec["until"] < 2 * STEP
                boot = datetime.datetime.fromtimestamp(rec["boot"]).strftime("%Y-%m-%d")
                end = "still running" if ongoing else "until " + datetime.datetime.fromtimestamp(
                    rec["until"]).strftime("%Y-%m-%d")
                when = f" (from {boot}, {end})"
            d.append(f"COMMENT:Longest ever recorded\\:        {rec['seconds'] / 86400:8.1f} days{when}\\n")
        return ["--vertical-label", "days", "--lower-limit", "0", "--units-exponent", "0"], d
    if kind == "cpu":
        return ["--vertical-label", "percent", "--lower-limit", "0", "--upper-limit", "100", "--rigid"], [
            f"DEF:c={q}:cpu:AVERAGE", f"DEF:cm={q}:cpu:MAX",
            "VDEF:cl=c,LAST", "VDEF:ca=c,AVERAGE", "VDEF:cp=cm,MAXIMUM",
            "COMMENT:          Current   Average      Peak\\n",
            f"AREA:c{GREEN}80:CPU   ",
            "GPRINT:cl:%7.1lf%%", "GPRINT:ca:%7.1lf%%", "GPRINT:cp:%7.1lf%%\\n"]
    if kind == "mem":
        return ["--vertical-label", "bytes", "--base", "1024", "--lower-limit", "0"], [
            f"DEF:u={q}:used:AVERAGE", f"DEF:um={q}:used:MAX", f"DEF:t={q}:total:AVERAGE",
            "CDEF:pct=u,t,/,100,*",
            "VDEF:ul=u,LAST", "VDEF:ua=u,AVERAGE", "VDEF:up=um,MAXIMUM", "VDEF:tl=t,LAST",
            "VDEF:pl=pct,LAST",
            "COMMENT:           Current      Average         Peak\\n",
            f"AREA:u{PURPLE}80:Used  ",
            "GPRINT:ul:%7.1lf %sB", "GPRINT:ua:%7.1lf %sB", "GPRINT:up:%7.1lf %sB",
            "GPRINT:pl:   (%.1lf%% now)\\n",
            f"LINE1.5:t{GREY}:Total ", "GPRINT:tl:%7.1lf %sB\\n"]
    sources = _rrd_ds(path)
    if kind == "disk":
        # Fullest first, each with its size; nearly empty partitions (OpenBSD
        # has many: /tmp, /usr/obj, /usr/src...) are listed, not drawn on the
        # bottom line on top of each other.
        now = _graph_disks(name)
        rows = []
        for ds in sources:
            mount = names.get(ds, ds)
            v = now.get(mount)
            used, total = (num(v[0], 0), num(v[1], 0)) if isinstance(v, list) and len(v) >= 2 else (None, None)
            pct = used / total * 100 if used is not None and total else None
            rows.append((ds, mount, pct, total))
        rows.sort(key=lambda r: (-(r[2] if r[2] is not None else 101), r[1]))
        shown = [r for r in rows if r[2] is None or r[2] >= 1]
        empty = [r[1] for r in rows if r[2] is not None and r[2] < 1]
        d = ["COMMENT:                          Used now   Average       Size\\n"]
        for i, (ds, mount, pct, total) in enumerate(shown):
            label = legend(mount, 0)[:24]
            size = f"{(fmt_bytes(total) if total >= 1e9 else f'{total / 1e6:.0f} MB'):>10}" if total else ""
            d += [f"DEF:{ds}={q}:{ds}:AVERAGE", f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}a={ds},AVERAGE",
                  f"LINE2:{ds}{DISK_COLORS[i % len(DISK_COLORS)]}:{label:<24}",
                  f"GPRINT:{ds}l:%7.1lf%%", f"GPRINT:{ds}a:%7.1lf%%",
                  f"COMMENT:{legend(size, 0)}\\n"]
        if empty:
            d.append("COMMENT:Nearly empty, not drawn\\: " + legend(", ".join(empty), 0)[:180] + "\\n")
        return ["--vertical-label", "percent used", "--lower-limit", "0",
                "--upper-limit", "100", "--rigid"], d
    if kind == "net":
        d = ["COMMENT:                          Current      Average         Peak        Total\\n"]
        ifaces = []
        for ds in sources:
            if ds.startswith("r") and names.get(ds) not in ifaces:
                ifaces.append(names.get(ds, ds))
        for i, ifc in enumerate(ifaces):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            for kind, word, style in (("r", "in ", ""), ("t", "out", ":dashes")):
                ds = _sds(kind, ifc)
                if ds not in sources:
                    continue
                label = legend(f"{ifc} {word}", 0)[:24]
                d += [f"DEF:{ds}={q}:{ds}:AVERAGE", f"DEF:{ds}x={q}:{ds}:MAX",
                      f"CDEF:{ds}b={ds},8,*", f"CDEF:{ds}xb={ds}x,8,*",
                      f"CDEF:{ds}g={ds},1000000000,/",
                      f"VDEF:{ds}l={ds}b,LAST", f"VDEF:{ds}a={ds}b,AVERAGE",
                      f"VDEF:{ds}p={ds}xb,MAXIMUM", f"VDEF:{ds}t={ds}g,TOTAL",
                      f"LINE1.5:{ds}b{col}:{label:<24}{style}",
                      f"GPRINT:{ds}l:%7.2lf %sb/s", f"GPRINT:{ds}a:%7.2lf %sb/s",
                      f"GPRINT:{ds}p:%7.2lf %sb/s", f"GPRINT:{ds}t:%8.2lf GB\\n"]
        return ["--vertical-label", "bits per second", "--base", "1000", "--lower-limit", "0"], d
    if kind == "temp":
        d = ["COMMENT:                          Current   Average       Max\\n"]
        for i, ds in enumerate(sources):
            label = legend(names.get(ds, ds), 0)[:24]
            d += [f"DEF:{ds}={q}:{ds}:AVERAGE", f"DEF:{ds}x={q}:{ds}:MAX",
                  f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}a={ds},AVERAGE", f"VDEF:{ds}p={ds}x,MAXIMUM",
                  f"LINE2:{ds}{PORT_COLORS[i % len(PORT_COLORS)]}:{label:<24}",
                  f"GPRINT:{ds}l:%6.1lf °C", f"GPRINT:{ds}a:%6.1lf °C", f"GPRINT:{ds}p:%6.1lf °C\\n"]
        return ["--vertical-label", "°C", "--units-exponent", "0"], d
    raise ValueError(name)


# ------------------------------------------------- Dashboard machines --
# Other machines, read from the Dashboard project's data files
# (lindb88/Dashboard): its collector polls every server with dashagent and
# writes data/index.json and data/servers/<id>.json. Nothing new runs on
# the other machines; this only reads those files on this server.

DASHBOARD_DIRS = ["/var/www/dashboard/data"]
MACHINE_GRAPHS = [("uptime", "Uptime"), ("cpu", "CPU"), ("mem", "Memory"),
                  ("disk", "Disk space"), ("net", "Network traffic")]


def _dashboard_dir():
    if DASHBOARD_DATA.strip().lower() in ("off", "none", "0"):
        return None
    for d in ([DASHBOARD_DATA] if DASHBOARD_DATA.strip() else DASHBOARD_DIRS):
        if os.path.exists(os.path.join(d, "index.json")):
            return d
    return None


def collect_machines():
    """{id: machine} for every server module of the Dashboard, except this
    machine itself (it has its own, fuller graphs)."""
    base = _dashboard_dir()
    if not base:
        return {}
    index = _load(os.path.join(base, "index.json"), {})
    me = socket.gethostname().split(".")[0].lower()
    out = {}
    for mod in index.get("modules") or []:
        f = str(mod.get("file") or "")
        if mod.get("type") != "server" or not f.endswith(".json"):
            continue
        mid = re.sub(r"[^A-Za-z0-9_-]", "", str(mod.get("id") or ""))[:64]
        # Only files inside the Dashboard's data folder (no "..", no absolute
        # paths, no symlinks pointing elsewhere).
        root = os.path.realpath(base)
        path = os.path.realpath(os.path.join(root, f))
        if f.startswith("/") or ".." in f.split("/") or not path.startswith(root + os.sep):
            log.warning("Dashboard: skipping %r (outside its data folder)", f)
            continue
        env = _load(path, None)
        if not mid or not isinstance(env, dict):
            continue
        # The collector wraps the data: {"collected": time, "error": ..., "data": {...}}.
        data = env.get("data") if isinstance(env.get("data"), dict) else (
            {} if "data" in env else env)
        host = str(data.get("hostname") or "").split(".")[0].lower()
        if host == me:   # this machine has its own, fuller graphs
            continue
        age = None
        if env.get("collected"):
            try:
                age = time.time() - datetime.datetime.fromisoformat(
                    str(env["collected"]).replace("Z", "+00:00")).timestamp()
            except ValueError:
                age = None
        if age is None:
            try:
                age = time.time() - os.path.getmtime(path)
            except OSError:
                pass
        mem = data.get("memory") or {}
        out[mid] = {
            "title": str(mod.get("title") or mid), "host": data.get("hostname"),
            "os": (data.get("os") or {}).get("name"),
            "error": env.get("error") if isinstance(env.get("error"), str) else None,
            "online": bool(data) and age is not None and age < 10 * 60,
            "uptime": num(data.get("uptime_seconds")),
            "cpu": num((data.get("cpu") or {}).get("usage_percent")),
            "load": (data.get("load") or [None])[0],
            "mem": [num(mem.get("used_bytes")), num(mem.get("total_bytes"))],
            "disks": {str(d.get("mount")): [num(d.get("used_bytes")), num(d.get("total_bytes"))]
                      for d in data.get("disks") or [] if isinstance(d, dict) and d.get("mount")},
            "net": {str(n.get("interface")): [num(n.get("rx_bytes_per_second")),
                                               num(n.get("tx_bytes_per_second"))]
                    for n in data.get("network") or [] if isinstance(n, dict) and n.get("interface")},
        }
    return out


# ------------------------------------------------- machines over SSH --
# Other servers, polled directly: unifi-rrd logs in over SSH as _dashboard,
# whose key can only run dashagent (see agent/README.md), and reads its JSON
# report: raw CPU and network counters, memory, disks, services. CPU usage
# and network rates come from comparing two reports, so the previous one's
# counters are kept in m-<id>.sample.json. Once an hour the agent is asked
# for pending OS updates instead (the word "updates" reaches it through
# SSH_ORIGINAL_COMMAND). The graphs and RRD files are the same as when the
# Dashboard project collected this, so their history carries on.

MACHINES = []                 # [(id, ssh destination, title)] from MACHINE lines
SSH_PATH = "ssh"
AGENT_SCHEMA = 1
MACHINE_TIMEOUT = 30          # seconds for one report
UPDATES_TIMEOUT = 120         # seconds for an update check
UPDATES_EVERY = 3600          # seconds between update checks
UPDATES_RETRY = 900           # after a failed check
MACHINE_MAX_GAP = 1800        # longer between two reports: no rate, just a gap
MACHINE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SSH_URL_RE = re.compile(r"^ssh://([A-Za-z0-9._-]+@)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9][A-Za-z0-9._-]*)(:\d{1,5})?$")
SSH_DEST_RE = re.compile(r"^([A-Za-z0-9._-]+@)?([A-Za-z0-9][A-Za-z0-9._-]*|[0-9A-Fa-f]*:[0-9A-Fa-f:.]+)$")


def parse_machine(val):
    """'vps1 _dashboard@vps1.example.net VPS 1' -> (id, destination, title)."""
    parts = val.split(None, 2)
    if len(parts) < 2:
        raise ValueError("MACHINE must be: <id> <ssh destination> [title], "
                         "e.g. MACHINE = vps1 _dashboard@vps1.example.net VPS 1")
    mid, dest = parts[0], parts[1]
    title = parts[2].strip() if len(parts) > 2 else mid
    if not MACHINE_ID_RE.match(mid):
        raise ValueError(f"MACHINE id {mid!r} may only have letters, digits, - and _")
    if dest.startswith("-") or not (SSH_URL_RE.match(dest) or SSH_DEST_RE.match(dest)):
        raise ValueError(f"MACHINE {mid}: {dest!r} is not an SSH destination "
                         "(user@host, a Host from ~/.ssh/config, or ssh://user@host:port)")
    if not 1 <= len(title) <= 80 or any(ord(c) < 32 for c in title):
        raise ValueError(f"MACHINE {mid}: the title must be 1 to 80 characters")
    return mid, dest, title


def _ssh(dest, word=None, timeout=MACHINE_TIMEOUT):
    """Run the agent on `dest` over SSH and return its JSON report."""
    cmd = [SSH_PATH, "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
           "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2"]
    # The key, known hosts and ssh config live in the data folder's .ssh (the
    # service user's home on Debian; on OpenBSD its home is /var/empty).
    sshdir = os.path.join(_own_dir(), ".ssh")
    if os.path.exists(os.path.join(sshdir, "id_ed25519")):
        cmd += ["-i", os.path.join(sshdir, "id_ed25519"),
                "-o", "UserKnownHostsFile=" + os.path.join(sshdir, "known_hosts")]
        if os.path.exists(os.path.join(sshdir, "config")):
            cmd += ["-F", os.path.join(sshdir, "config")]
    cmd += ["--", dest]
    if word:
        cmd.append(word)
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Fail(f"no answer within {timeout} seconds")
    except OSError as e:
        raise Fail(f"cannot run {SSH_PATH}: {e.strerror}")
    if p.returncode != 0:
        lines = p.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Fail((lines[-1].strip() if lines else f"ssh exited with {p.returncode}")[:300])
    if len(p.stdout) > MAX_BYTES:
        raise Fail("the agent's report is too large")
    try:
        rep = json.loads(p.stdout)
    except (ValueError, RecursionError):
        raise Fail("the agent's output is not valid JSON (is the key limited to dashagent?)")
    if not isinstance(rep, dict):
        raise Fail("the agent's output is not a JSON object")
    if rep.get("agent_schema") != AGENT_SCHEMA:
        raise Fail(f"the agent uses output schema {rep.get('agent_schema')!r}, expected {AGENT_SCHEMA}; "
                   "upgrade it with agent/deploy-agent.sh")
    return rep


def _agent_time(rep):
    try:
        return datetime.datetime.fromisoformat(str(rep.get("time")).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return time.time()


def machine_from_report(title, rep, prev):
    """The machine dict the Servers page and its RRDs use, from one agent
    report and the previous report's counters (or None)."""
    t = _agent_time(rep)
    dt = t - prev["t"] if prev else 0
    rates_ok = prev is not None and 0 < dt <= MACHINE_MAX_GAP
    cpu = None
    c = rep.get("cpu") if isinstance(rep.get("cpu"), dict) else {}
    tot, idle = cnt(c.get("total_ticks")), cnt(c.get("idle_ticks"))
    if rates_ok and tot is not None and idle is not None and prev.get("cpu"):
        dtot, didle = tot - prev["cpu"][0], idle - prev["cpu"][1]
        if dtot > 0 and didle >= 0:
            cpu = round(min(1.0, max(0.0, 1 - didle / dtot)) * 100, 1)
    mem = rep.get("memory") if isinstance(rep.get("memory"), dict) else {}
    used, total = cnt(mem.get("used_bytes")), cnt(mem.get("total_bytes"))
    if used is not None and total is not None and used > total:
        used = None
    disks = {}
    for d in rep.get("disks") or []:
        if isinstance(d, dict) and d.get("mount"):
            u, s = cnt(d.get("used_bytes")), cnt(d.get("total_bytes"))
            disks[str(d["mount"])[:200]] = [u if u is not None and s and u <= s else None, s]
    net, counters = {}, {}
    prev_net = (prev or {}).get("net") or {}
    for n in rep.get("network") or []:
        if not (isinstance(n, dict) and n.get("interface")):
            continue
        ifc = str(n["interface"])[:64]
        rx, tx = cnt(n.get("rx_bytes")), cnt(n.get("tx_bytes"))
        counters[ifc] = [rx, tx]
        rate = [None, None]
        p = prev_net.get(ifc)
        if rates_ok and p:
            for i, (a, b) in enumerate(zip(p, (rx, tx))):
                if a is not None and b is not None and b >= a:   # smaller: counter reset
                    rate[i] = round((b - a) / dt)
        net[ifc] = rate
    services = [{"name": str(s.get("name"))[:64], "state": str(s.get("state") or "unknown")[:20]}
                for s in rep.get("services") or [] if isinstance(s, dict) and s.get("name")]
    osi = rep.get("os") if isinstance(rep.get("os"), dict) else {}
    load = rep.get("load") if isinstance(rep.get("load"), list) else []
    web = {}
    for w in rep.get("web") or []:
        if isinstance(w, dict) and w.get("domain"):
            n = cnt(w.get("requests"))
            d = web_domain(str(w["domain"])) or "other"
            if n is not None:
                web[d] = web.get(d, 0) + n
    fw = rep.get("firewall")
    machine = {
        "title": title, "host": str(rep.get("hostname") or "")[:100] or None, "web": web,
        "blocked": cnt(fw.get("blocked")) if isinstance(fw, dict) else None,
        "os": " ".join(str(x) for x in (osi.get("name"), osi.get("version")) if x)[:60] or None,
        "error": None, "online": True, "uptime": cnt(rep.get("uptime_seconds")), "cpu": cpu,
        "load": num(load[0], 0) if load else None,
        "mem": [used, total], "disks": disks, "net": net, "services": services,
        "agent_errors": [str(e)[:200] for e in rep.get("errors") or []][:10],
    }
    sample = {"t": t, "cpu": [tot, idle] if tot is not None and idle is not None else None, "net": counters}
    return machine, sample


def _updates_due(mid):
    u = _load(_server_file(f"m-{mid}-updates.json"), {})
    u = u if isinstance(u, dict) else {}
    last = num(u.get("attempt")) or 0
    wait = UPDATES_RETRY if u.get("error") else UPDATES_EVERY
    return time.time() - last >= wait, u


def _check_updates(mid, dest, old, commit=True):
    now = int(time.time())
    try:
        rep = _ssh(dest, "updates", UPDATES_TIMEOUT)
        u = rep.get("updates")
        if not isinstance(u, dict):
            raise Fail(str(rep.get("error") or "")[:200] or
                       "this agent can't check for updates yet; upgrade it with agent/deploy-agent.sh")
        avail, sec = cnt(u.get("available")), cnt(u.get("security"))
        out = {"attempt": now, "checked": now, "kind": str(u.get("kind") or "")[:20],
               "available": None if avail is None else int(avail),
               "security": None if sec is None else int(sec), "error": None}
    except Fail as e:
        log.warning("machine %s: update check: %s", mid, e)
        out = dict(old, attempt=now, error=str(e))
    if commit:
        _save(_server_file(f"m-{mid}-updates.json"), out)
    return out


def poll_machine(mid, dest, title, commit=True):
    """(machine, sample or None). Never raises: an unreachable machine is
    returned offline, with the reason in the log, not on the page."""
    prev = _load(_server_file(f"m-{mid}.sample.json"), None)
    prev = prev if isinstance(prev, dict) and isinstance(prev.get("t"), (int, float)) else None
    try:
        rep = _ssh(dest)
    except Fail as e:
        return {"title": title, "online": False, "error": str(e), "host": None, "os": None,
                "uptime": None, "cpu": None, "load": None, "mem": [None, None], "disks": {}, "net": {},
                "services": [], "agent_errors": []}, None
    machine, sample = machine_from_report(title, rep, prev)
    due, old = _updates_due(mid)
    machine["updates"] = _check_updates(mid, dest, old, commit) if due or not commit else old
    return machine, sample


def collect_ssh_machines(commit=True):
    """{id: machine} for every MACHINE, polled in parallel, and their samples."""
    import concurrent.futures
    out, samples = {}, {}
    if not MACHINES:
        return out, samples
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(MACHINES))) as pool:
        futures = {mid: pool.submit(poll_machine, mid, dest, title, commit) for mid, dest, title in MACHINES}
        for mid, _, _ in MACHINES:
            out[mid], samples[mid] = futures[mid].result()
    return out, samples


def update_ssh_machines():
    machines, samples = collect_ssh_machines()
    update_machine_rrds(machines)
    for mid, sample in samples.items():   # only after the RRD writes: no rate is lost or doubled
        if sample:
            _save(_server_file(f"m-{mid}.sample.json"), sample)
    down = [f"{machines[mid]['title']}: {machines[mid]['error']}" for mid in machines
            if not machines[mid]["online"]]
    if down:
        raise Fail("not reachable: " + "; ".join(down))
    return machines


def update_machine_rrds(machines):
    saved_all = _load(_server_file("machines.json"), {})
    saved_all = saved_all if isinstance(saved_all, dict) else {}
    saved = saved_all.get("machines") or {}
    # Uptime records outlive a machine's place in the list (e.g. one that was
    # moved here with --import and whose agent isn't set up yet).
    records = saved_all.get("records") or {}
    now = time.time()
    for mid, m in machines.items():
        recs = [r for r in ((saved.get(mid) or {}).get("record"), records.get(mid)) if r]
        rec = max(recs, key=lambda r: r.get("seconds", 0)) if recs else {}
        if m["online"]:
            f = lambda kind: _server_file(f"m-{mid}-{kind}.rrd")
            if m["uptime"] is not None:
                update_dynamic_rrd(f("uptime"), {"uptime": m["uptime"]})
                if m["uptime"] >= rec.get("seconds", 0):
                    rec = {"seconds": m["uptime"], "boot": now - m["uptime"], "until": now}
            if m["cpu"] is not None:
                update_dynamic_rrd(f("cpu"), {"cpu": m["cpu"]}, "0:100")
            if m["mem"][1]:
                update_dynamic_rrd(f("mem"), {"used": m["mem"][0], "total": m["mem"][1]})
            names = {}
            disks = {}
            for mnt, (u, size) in m["disks"].items():
                ds = _sds("d", mnt)
                disks[ds] = 100.0 * u / size if u is not None and size else None
                names[ds] = mnt
            update_dynamic_rrd(f("disk"), disks, "0:100")
            net = {}
            for ifc, (rx, tx) in m["net"].items():   # bytes per second, from the Dashboard
                net[_sds("r", ifc)], net[_sds("t", ifc)] = rx, tx
                names[_sds("r", ifc)] = names[_sds("t", ifc)] = ifc
            update_dynamic_rrd(f("net"), net)
            web = {}
            for domain, n in (m.get("web") or {}).items():   # requests since the log was rotated
                web[_sds("w", domain)] = n
                names[_sds("w", domain)] = domain
            if web:
                update_dynamic_rrd(f("web"), web, "0:U", "DERIVE")
            if m.get("blocked") is not None:   # since pf's rules were loaded
                update_dynamic_rrd(f("firewall"), {"blocked": m["blocked"]}, "0:U", "DERIVE")
            _merge_names(_server_file(f"m-{mid}-names.json"), names)
        m["record"] = rec
        m["time"] = int(now)
        if rec:
            records[mid] = rec
    _save(_server_file("machines.json"), {"machines": machines, "order": list(machines), "records": records})


def disk_summary(disks):
    """(percent, used, total, fullest mount, its percent) over all of a
    server's partitions, or None. OpenBSD splits a disk into many
    partitions, so "/" alone is a small part of it."""
    items = []
    for mount, v in (disks or {}).items():
        if isinstance(v, (list, tuple)) and len(v) >= 2:
            u, t = num(v[0], 0), num(v[1], 0)
            if u is not None and t:
                items.append((mount, u, t))
    if not items:
        return None
    used, total = sum(i[1] for i in items), sum(i[2] for i in items)
    mount, u, t = max(items, key=lambda i: (i[1] / i[2], i[0]))
    return used / total * 100, used, total, mount, u / t * 100


def _gb(b):
    return f"{b / 1e9:.1f}" if b < 10e9 else f"{b / 1e9:.0f}"


DISK_FULL = 80   # % a single partition is named at


def disk_tile(disks):
    sm = disk_summary(disks)
    if not sm:
        return ("Disk", "?", "")
    pct, used, total, mount, full = sm
    note = f"{_gb(used)} of {_gb(total)} GB used"
    if full >= DISK_FULL and len(disks) > 1:
        note += f" · {mount} {full:.0f}% full"
    return ("Disk", f"{pct:.0f}%", note)


def disk_bit(disks):
    sm = disk_summary(disks)
    if not sm:
        return ""
    pct, _, _, mount, full = sm
    return f"disk {pct:.0f}%" + (f" ({mount} {full:.0f}%)" if full >= DISK_FULL and len(disks) > 1 else "")


def machine_html(mid, m):
    used, total = m.get("mem") or (None, None)
    rec = m.get("record") or {}
    if not m.get("online"):   # the reason is in the log and --health, not on the (maybe public) page
        tiles = [("Status", "Offline", "not reachable at the last poll")]
    else:
        tiles = [("Uptime", fmt_uptime(m.get("uptime")) or "?",
                  f"longest {fmt_uptime(rec['seconds'])}" if rec.get("seconds") else ""),
                 ("CPU", f"{m['cpu']:.0f}%" if m.get("cpu") is not None else "?",
                  f"load {m['load']:.2f}" if isinstance(m.get("load"), (int, float)) else ""),
                 ("Memory", f"{used / total * 100:.0f}%" if used and total else "?",
                  f"{used / 1e9:.1f} of {total / 1e9:.1f} GB" if used and total else ""),
                 disk_tile(m.get("disks"))]
    sub = " · ".join(x for x in (m.get("host"), m.get("os")) if x)
    extra = []
    if m.get("online") and m.get("services"):
        bad = [s for s in m["services"] if s.get("state") != "running"]
        extra.append("Services: " + (
            f"all {len(m['services'])} running" if not bad else
            '<span class="bad">' + html.escape(", ".join(f"{s['name']} {s['state']}" for s in bad)) + "</span>"
            + f" ({len(m['services']) - len(bad)} of {len(m['services'])} running)"))
    upd = m.get("updates") or {}
    if m.get("online") and upd.get("checked"):
        # Only whether updates are waiting, not how many or which (the page may be public).
        waiting = (upd.get("available") or 0) > 0
        when = datetime.datetime.fromtimestamp(upd["checked"]).strftime("%H:%M")
        extra.append("OS updates: " + ('<span class="bad">waiting</span>' if waiting else "up to date")
                     + f" <small>(checked {when})</small>")
    return (f'<h2 class="machine" id="m-{mid}">{html.escape(m.get("title") or mid)}'
            f'{f" <small>{html.escape(sub)}</small>" if sub else ""}</h2>'
            f'<section class="status" style="grid-template-columns: repeat({len(tiles)}, 1fr)">' + "".join(
                f'<div><b>{html.escape(str(val))}</b><span>{html.escape(name)}</span>'
                f'<small>{html.escape(note)}</small></div>' for name, val, note in tiles) + "</section>"
            + (f'<p class="note machine-extra">{" · ".join(extra)}</p>' if extra else ""))


def _uptime_sources():
    """[(label, rrd path, uptime record)] for this machine and each Dashboard machine."""
    out = []
    path = _server_file("server-uptime.rrd")
    if os.path.exists(path):
        sv = _load(_server_file("server-status.json"), {})
        out.append((sv.get("host") or "This server", path, sv.get("record") or {}))
    hm = home_machine()
    if hm:
        out.append((hm["title"], _home_file("server-uptime.rrd"), hm["record"]))
    for prefix, folder, mid, m in polled_machines():
        path = os.path.join(folder, f"m-{mid}-uptime.rrd")
        if os.path.exists(path):
            out.append((m.get("title") or mid, path, m.get("record") or {}))
    return out


def all_uptime_defs():
    d = ["COMMENT:                          Now     Longest here    Longest ever\\n"]
    for i, (label, path, rec) in enumerate(_uptime_sources()):
        q = path.replace(":", "\\:")
        label = legend(label, 0)[:24]
        ever = f"{rec['seconds'] / 86400:8.1f} days" if rec.get("seconds") else "         -"
        d += [f"DEF:u{i}={q}:uptime:AVERAGE", f"DEF:x{i}={q}:uptime:MAX",
              f"CDEF:d{i}=u{i},86400,/", f"CDEF:dx{i}=x{i},86400,/",
              f"VDEF:l{i}=d{i},LAST", f"VDEF:p{i}=dx{i},MAXIMUM",
              f"LINE2:d{i}{PORT_COLORS[i % len(PORT_COLORS)]}:{label:<24}",
              f"GPRINT:l{i}:%6.1lf d", f"GPRINT:p{i}:%10.1lf d",
              f"COMMENT:   {ever}\\n"]
    return ["--vertical-label", "days", "--lower-limit", "0", "--units-exponent", "0"], d


def _net_sources():
    """[(label, network RRD)] for every server, in the Servers page's order.
    The Proxmox host is left out: its traffic includes its VMs'."""
    out = []
    for label, path, _ in _uptime_sources():
        net = path[:-len("uptime.rrd")] + "net.rrd"
        if os.path.exists(net) and _rrd_ds(net):
            out.append((label, net))
    return out


def all_net_defs():
    """Every server's network traffic in one graph: in above the line, out
    below it, stacked, so the outline is the total. Each server's interfaces
    are added up (data sources r... = in, t... = out)."""
    d, ins, outs = [], [], []
    for i, (label, path) in enumerate(_net_sources()):
        q = path.replace(":", "\\:")
        dss = _rrd_ds(path)
        parts = {"r": [x for x in dss if x.startswith("r")], "t": [x for x in dss if x.startswith("t")]}
        for way, names in parts.items():
            if not names:
                continue
            v = f"{way}{i}"
            for j, ds in enumerate(names):
                d += [f"DEF:{v}a{j}={q}:{ds}:AVERAGE", f"DEF:{v}m{j}={q}:{ds}:MAX"]
            add = lambda kind: ",".join([f"{v}{kind}0"] + [f"{v}{kind}{j},ADDNAN" for j in range(1, len(names))])  # noqa: E731
            d += [f"CDEF:{v}={add('a')},8,*", f"CDEF:{v}x={add('m')},8,*",
                  f"CDEF:{v}g={add('a')},1000000000,/",
                  f"VDEF:{v}l={v},LAST", f"VDEF:{v}v={v},AVERAGE", f"VDEF:{v}p={v}x,MAXIMUM",
                  f"VDEF:{v}t={v}g,TOTAL"]
            if way == "t":
                d.append(f"CDEF:{v}n={v},-1,*")
            (ins if way == "r" else outs).append((v, label, PORT_COLORS[i % len(PORT_COLORS)]))
    if not ins and not outs:
        return ["--vertical-label", "bits per second"], ["COMMENT:No data yet\\n"]
    for title, rows, neg in (("In", ins, False), ("Out (below the line)", outs, True)):
        d.append(f"COMMENT:{title:<26}Current      Average         Peak        Total\\n")
        for k, (v, label, col) in enumerate(rows):
            d += [f"AREA:{v}{'n' if neg else ''}{col}{'90' if neg else 'D0'}:{legend(label, 0)[:24]:<24}"
                  + (":STACK" if k else ""),
                  f"GPRINT:{v}l:%7.2lf %sb/s", f"GPRINT:{v}v:%7.2lf %sb/s",
                  f"GPRINT:{v}p:%7.2lf %sb/s", f"GPRINT:{v}t:%8.2lf GB\\n"]
    d.append(f"HRULE:0{DARK}")
    return ["--vertical-label", "bits per second", "--base", "1000"], d


# ------------------------------------------------------------ web access --
# Requests per domain, for one graph with every website on every server.
# This machine reads its own web server's access logs: Apache's, found from
# its enabled sites (each site's CustomLog, and other_vhosts_access.log whose
# lines start with the site's name), or OpenBSD httpd's, whose lines start
# with the site's name. Other servers' counts come from dashagent. Logs are
# read from where the last run stopped (by inode and offset, in web.state),
# so each line is read once; the counts are kept as totals that only grow,
# and the RRD (DERIVE) turns them into requests per second.

APACHE_SITES = "/etc/apache2/sites-enabled"
APACHE_LOG_DIR = "/var/log/apache2"
HTTPD_LOG = "/var/www/logs/access.log"
WEB_READ_MAX = 64 << 20        # bytes per log per run; the rest next run


def web_domain(line):
    """The site's name at the start of a log line ("example.com ..." or
    "example.com:443 ..."); "other" if it isn't a plain host name. www.x
    counts as x."""
    word = line.split(" ", 1)[0]
    if not word:
        return None
    host, sep, port = word.partition(":")
    if sep and port.isdigit():
        word = host
    word = word.lower().rstrip(".")
    if len(word) > 253 or not re.fullmatch(r"[a-z0-9._-]+", word):
        return "other"
    return word[4:] if word.startswith("www.") and "." in word[4:] else word


APACHE_HOSTS_LOG = "unifi-rrd-hosts.log"


def apache_site_names():
    """Every ServerName and ServerAlias of Apache's enabled sites (www.x as
    x); "*.x" aliases as ".x". The site of these pages (SITE_NAME) too,
    since its config file may be readable by root only."""
    names = {web_domain(SITE_NAME)} if SITE_NAME.strip() else set()
    for conf in sorted(glob.glob(os.path.join(APACHE_SITES, "*"))):
        try:
            with open(conf, errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        for m in re.finditer(r"^\s*Server(?:Name|Alias)\s+(.+)$", text, re.M | re.I):
            for word in m.group(1).split():
                if word.startswith("*."):
                    names.add(word[1:].lower())
                elif "*" not in word and "?" not in word:
                    d = web_domain(word)
                    if d and d != "other":
                        names.add(d)
    return names


def hosts_line_domain(line, names):
    """A line of unifi-rrd-hosts.log, "<site that answered> <Host asked
    for>": the name asked for if one of the sites has it, else "other"
    (scanners asking for the address or names that aren't yours)."""
    parts = line.split()
    if len(parts) < 2:
        return "other"
    d = web_domain(parts[1])
    if d in names:
        return d
    # A wildcard site counts as one: visitors choose the names under it, and
    # each name would become a line in the graph for good.
    return next(("*" + n for n in sorted(names) if n.startswith(".") and d.endswith(n)), "other")


def web_logs():
    """[(log path, domain or None)]; None: the domain starts each line."""
    if WEB_LOGS.strip().lower() == "off":
        return []
    if WEB_LOGS.strip():
        out = []
        for item in WEB_LOGS.split():
            path, _, domain = item.partition("=")
            out.append((path, domain.lower() or None))
        return out
    out = {}
    hosts = os.path.join(APACHE_LOG_DIR, APACHE_HOSTS_LOG)
    if os.path.isdir(APACHE_SITES) and os.path.exists(hosts):
        return [(hosts, ":hosts")]   # every request, with the name asked for
    if os.path.isdir(APACHE_SITES):
        for conf in sorted(glob.glob(os.path.join(APACHE_SITES, "*"))):
            try:
                with open(conf, errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            for block in re.findall(r"<VirtualHost[^>]*>(.*?)</VirtualHost>", text, re.S | re.I):
                name = re.search(r"^\s*ServerName\s+(\S+)", block, re.M | re.I)
                site = name.group(1).lower().split(":")[0] if name else "other"
                for m in re.finditer(r'^\s*CustomLog\s+("?)([^"\s]+)\1\s+(.+)$', block, re.M | re.I):
                    path = m.group(2).replace("${APACHE_LOG_DIR}", APACHE_LOG_DIR)
                    if path.startswith("|") or not os.path.isabs(path):
                        continue   # piped or relative: not a file we can read
                    fmt = m.group(3).strip().strip('"')
                    out.setdefault(path, None if fmt.startswith("vhost") or fmt.startswith("%v") else site)
        other = os.path.join(APACHE_LOG_DIR, "other_vhosts_access.log")
        if os.path.exists(other):
            out.setdefault(other, None)
    elif os.path.exists(HTTPD_LOG):
        out[HTTPD_LOG] = None
    return sorted(out.items())


def count_web():
    """(totals by domain, new file positions, errors), reading each log from
    where the last run stopped. Writes nothing."""
    st = _load(_server_file("web.state"), {})
    st = st if isinstance(st, dict) else {}
    files = st.get("files") if isinstance(st.get("files"), dict) else {}
    totals = dict(st.get("totals") or {})
    new_files, errors = {}, []
    names = None
    for path, domain in web_logs():
        try:
            info = os.stat(path)
        except OSError as e:
            if not os.path.exists(path):
                continue
            errors.append(f"{path}: {e.strerror}")
            continue
        rec = files.get(path)
        if not isinstance(rec, dict):
            off = info.st_size                      # first time: from now on
        elif rec.get("ino") != info.st_ino or info.st_size < (rec.get("off") or 0):
            off = 0                                 # rotated: a new file
        else:
            off = rec.get("off") or 0
        try:
            with open(path, "rb") as fh:
                fh.seek(off)
                chunk = fh.read(WEB_READ_MAX)
        except OSError as e:
            errors.append(f"{path}: {e.strerror} (install.sh gives unifi-rrd read access)")
            new_files[path] = rec if isinstance(rec, dict) else {"ino": info.st_ino, "off": info.st_size}
            continue
        end = chunk.rfind(b"\n") + 1                # whole lines only
        if domain == ":hosts" and names is None:
            names = apache_site_names()
        for line in chunk[:end].decode("utf-8", "replace").splitlines():
            d = hosts_line_domain(line, names) if domain == ":hosts" else domain or web_domain(line)
            if d:
                totals[d] = totals.get(d, 0) + 1
        new_files[path] = {"ino": info.st_ino, "off": off + end}
    return totals, new_files, errors


def update_web():
    totals, files, errors = count_web()
    if totals:
        update_dynamic_rrd(_server_file("web.rrd"), {_sds("w", d): n for d, n in totals.items()},
                           "0:U", "DERIVE")
        _merge_names(_server_file("web-names.json"), {_sds("w", d): d for d in totals})
    _save(_server_file("web.state"), {"files": files, "totals": totals})   # after the RRD write
    if errors:
        raise Fail("cannot read " + "; ".join(errors))


def _server_rrds(kind):
    """[(server, RRD, names)] for every server that has a <kind> RRD: this
    machine, the collector at home (on a display machine) and the polled
    machines."""
    out = []
    sv = _load(_server_file("server-status.json"), {}) or {}
    for label, path, names in [(sv.get("host") or "this server", _server_file(f"{kind}.rrd"),
                                _server_file(f"{kind}-names.json"))] + (
            [((home_machine() or {}).get("title") or "home", _home_file(f"{kind}.rrd"),
              _home_file(f"{kind}-names.json"))]
            if ROLE == "display" else []) + [
            (m.get("title") or mid, os.path.join(folder, f"m-{mid}-{kind}.rrd"),
             os.path.join(folder, f"m-{mid}-names.json")) for _, folder, mid, m in polled_machines()]:
        if os.path.exists(path) and os.path.realpath(path) not in {os.path.realpath(p) for _, p, _ in out}:
            out.append((label, path, _load(names, {}) or {}))
    return out


def _web_sources():
    return _server_rrds("web")


def _firewall_sources():
    return _server_rrds("firewall")


def _per_minute_defs(rows, what):
    """Stacked areas, one per (label, RRD, DS) row, of a DERIVE counter in
    per minute, with current, average, peak and total in the legend."""
    d = ["COMMENT:" + " " * 30 + "  Current      Average         Peak        Total\\n"]
    for i, (label, path, ds) in enumerate(rows):
        q = path.replace(":", "\\:")
        v = f"w{i}"
        label = legend(label, 0)[:30]
        d += [f"DEF:{v}r={q}:{ds}:AVERAGE", f"DEF:{v}x={q}:{ds}:MAX",
              f"CDEF:{v}={v}r,60,*", f"CDEF:{v}m={v}x,60,*",
              f"VDEF:{v}l={v},LAST", f"VDEF:{v}a={v},AVERAGE", f"VDEF:{v}p={v}m,MAXIMUM",
              f"VDEF:{v}t={v}r,TOTAL",
              f"AREA:{v}{DISK_COLORS[i % len(DISK_COLORS)]}C0:{label:<30}" + (":STACK" if i else ""),
              f"GPRINT:{v}l:%7.1lf/min", f"GPRINT:{v}a:%7.1lf/min", f"GPRINT:{v}p:%7.1lf/min",
              f"GPRINT:{v}t:%10.0lf\\n"]
    if len(d) == 1:
        d.append(f"COMMENT:No {what} counted yet\\n")
    return ["--vertical-label", f"{what} per minute", "--lower-limit", "0"], d


def web_defs(period):
    """Requests per minute for every site on every server, stacked; each
    labelled with its server, so the same site on two servers is clear."""
    rows = []
    for server, path, names in _web_sources():
        for ds in _rrd_ds(path):
            if ds.startswith("w"):
                rows.append((names.get(ds, ds), server, path, ds))
    rows.sort(key=lambda r: (r[0] == "other", r[0], r[1]))
    return _per_minute_defs([(f"{dom} ({srv})", path, ds) for dom, srv, path, ds in rows], "requests")


def firewall_defs(period):
    """Packets the firewall blocked, per minute, one area per server."""
    rows = [(server, path, "blocked") for server, path, _ in _firewall_sources() if "blocked" in _rrd_ds(path)]
    return _per_minute_defs(rows, "packets")


# Written by firewall-count.sh, as root, from /etc/cron.d/unifi-rrd.
FIREWALL_MAX_AGE = 900


def update_firewall():
    rec = _load(FIREWALL_FILE, None)
    if not isinstance(rec, dict):
        raise Fail(f"cannot read {FIREWALL_FILE}")
    age = time.time() - (num(rec.get("time"), 0) or 0)
    if age > FIREWALL_MAX_AGE:
        raise Fail(f"the count in {FIREWALL_FILE} is {age / 60:.0f} minutes old "
                   "(is root's line in /etc/cron.d/unifi-rrd there?)")
    n = cnt(rec.get("blocked"))
    if n is None:
        raise Fail(f"no count in {FIREWALL_FILE}")
    update_dynamic_rrd(_server_file("firewall.rrd"), {"blocked": n}, "0:U", "DERIVE")


def _own_ipv6_prefixes():
    """The global IPv6 /64s of this machine's addresses (from the kernel's
    list), i.e. the home network's, for devices that reach the display
    machine over IPv6. Temporary addresses are in the same /64."""
    nets = set()
    try:
        with open("/proc/net/if_inet6") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    for line in lines:
        f = line.split()
        if len(f) < 6 or f[5] == "lo":
            continue
        try:
            addr = ipaddress.IPv6Address(int(f[0], 16))
        except ValueError:
            continue
        if addr.is_global:
            nets.add(str(ipaddress.IPv6Network((addr, 64), strict=False)))
    return sorted(nets)


def send_home_address(v):
    """On a collector: write home-address.json, sent to the display machine
    with the data. It holds only the home's public addresses, which the
    display's Apache lets in without a password (see home-access.py)."""
    v4 = []
    for a in (v or {}).get("wan_ip") or []:
        try:
            ip = ipaddress.IPv4Address(a)
        except ValueError:
            continue
        if ip.is_global and str(ip) not in v4:
            v4.append(str(ip))
    v6 = _own_ipv6_prefixes()
    _save(_server_file("home-address.json"), {"time": int(time.time()), "ipv4": v4, "ipv6": v6})
    if not v4 and not v6:
        # Not a failure: only a display with --protect uses it.
        log.info("home address: no public one found (the gateway reports none, or it is behind CGNAT)")


def proxmox_host_graphs():
    """The Proxmox host(s) as servers: a status box per host from the API,
    then the host graphs (the same as on the Proxmox page)."""
    if not _shows("proxmox"):
        return []
    st = _load(_pve_file("pve-status.json"), {})
    nodes = (st.get("nodes") or []) if isinstance(st, dict) else []
    out = []
    for n in nodes:
        disk = n.get("disk") or [None, None]
        m = {"title": f"{n.get('name', '?')} (Proxmox)", "host": None, "os": None,
             "online": bool(n.get("online")), "uptime": n.get("uptime"), "cpu": n.get("cpu"),
             "load": None, "mem": n.get("mem") or [None, None], "disks": {"/": disk}, "net": {},
             "services": [], "record": {}}
        out.append(("__html__", machine_html("pve-" + re.sub(r"[^A-Za-z0-9_-]", "", str(n.get("name")))[:40], m)))
    if nodes:
        out += [(name, title) for name, title, f in PVE_GRAPHS
                if name.startswith("pve-node-") and os.path.exists(_pve_rrd(f))]
    return out


def machine_graphs():
    """[(graph name, label)] per machine, with an HTML heading first."""
    out = []
    hm = home_machine()
    if hm:   # the collector at home, with the temperatures it measures itself
        out.append(("__html__", machine_html("home", hm)))
        for kind, label in MACHINE_GRAPHS + [("temp", "Temperature")]:
            if os.path.exists(_home_file(f"server-{kind}.rrd")):
                out.append((f"h-{kind}", label))
    out += proxmox_host_graphs()
    for prefix, folder, mid, m in polled_machines():
        out.append(("__html__", machine_html(f"{prefix}-{mid}", m)))
        for kind, label in MACHINE_GRAPHS:
            if os.path.exists(os.path.join(folder, f"m-{mid}-{kind}.rrd")):
                out.append((f"{prefix}-{mid}-{kind}", label))
    return out


# --------------------------------------------------------- IKEA DIRIGERA --
# Read-only. After pairing, the script only ever sends GET requests to the
# hub: it reads power, on/off, sensor values and battery, and never switches
# or changes a device. The hub's API is unofficial (reverse-engineered by the
# community), so an IKEA firmware update could change it.

DIRIGERA_PORT = 8443

# metric, device attribute, graph title, unit, rrd min:max
IKEA_METRICS = [
    ("power", "currentActivePower", "IKEA power", "W", "0:U"),
    ("temperature", "currentTemperature", "Temperature", "°C", "U:U"),
    ("humidity", "currentRH", "Humidity", "%", "0:100"),
    ("pm25", "currentPM25", "PM2.5", "µg/m³", "0:U"),
    ("co2", "currentCO2", "CO2", "ppm", "0:U"),
    ("voc", "vocIndex", "VOC index", "", "0:U"),
]
IKEA_KINDS = {"light": "light", "outlet": "plug", "environmentSensor": "sensor",
              "motionSensor": "motion sensor", "openCloseSensor": "door sensor",
              "blinds": "blind", "airPurifier": "air purifier", "speaker": "speaker",
              "lightController": "remote", "blindsController": "remote",
              "soundController": "remote", "shortcutController": "button",
              "waterSensor": "leak sensor", "electricalSensor": "power meter"}


def _ikea_dir():
    return os.path.dirname(RRD_FILE)


def _ikea_rrd(metric):
    return os.path.join(_ikea_dir(), f"ikea-{metric}.rrd")


def _hub_base():
    h = re.sub(r"^https?://", "", DIRIGERA_HUB.strip()).rstrip("/")
    if h.count(":") == 0:
        h += f":{DIRIGERA_PORT}"
    return "https://" + h


def _hub_request(method, path, fp, token=None, form=None):
    """One request to the hub, checking its certificate against fp."""
    conn = _connect(_hub_base(), pinned=True)
    try:
        der = conn.sock.getpeercert(binary_form=True)
        if hashlib.sha256(der).hexdigest() != _norm_fp(fp):
            raise Fail("the DIRIGERA hub's certificate does not match DIRIGERA_FINGERPRINT "
                       f"(it is {_fmt_fp(der)}); pair again with --pair-dirigera")
        headers = {"Accept": "application/json", "User-Agent": "unifi-rrd/" + VERSION}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn.request(method, path, body=data, headers=headers)
        resp = conn.getresponse()
        body = resp.read(MAX_BYTES + 1)
    except (OSError, ssl.SSLError, http.client.HTTPException) as e:
        raise Fail(f"request to the DIRIGERA hub failed: {e}")
    finally:
        conn.close()
    if resp.status in (401, 403):
        raise Fail(f"the DIRIGERA hub refused the request (HTTP {resp.status})")
    if resp.status != 200:
        raise Fail(f"HTTP {resp.status} from the DIRIGERA hub for {path.split('?')[0]}")
    try:
        return json.loads(body)
    except ValueError:
        raise Fail("the DIRIGERA hub did not answer with JSON")


def set_config(updates):
    """Write KEY = value lines into CONFIG_FILE, keeping everything else."""
    try:
        with open(CONFIG_FILE) as fh:
            lines = fh.read().splitlines()
        st = os.stat(CONFIG_FILE)
    except FileNotFoundError:
        lines, st = [], None
    left = dict(updates)
    for i, line in enumerate(lines):
        key = line.partition("=")[0].strip()
        if key in left:
            lines[i] = f"{key} = {left.pop(key)}"
    lines += [f"{k} = {v}" for k, v in left.items()]
    _write_private(CONFIG_FILE, "\n".join(lines) + "\n",
                   (st.st_mode & 0o777) if st else 0o640, st.st_uid if st else None,
                   st.st_gid if st else None)
    globals().update(updates)


def _write_private(path, text, mode, uid=None, gid=None):
    """Write a settings or token file atomically with the given mode and owner,
    never readable by others in between (the temporary file starts as 0600)."""
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp",
                               dir=os.path.dirname(path) or ".")
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if uid is not None or gid is not None:
            try:
                os.chown(tmp, -1 if uid is None else uid, -1 if gid is None else gid)
            except PermissionError:
                pass
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def pair_dirigera(hub):
    """Pair with the hub (press its button), save the token and settings."""
    global DIRIGERA_HUB
    problem = check_setting("DIRIGERA_HUB", hub)
    if problem:
        raise Fail(problem)
    DIRIGERA_HUB = hub
    conn = _connect(_hub_base(), pinned=True)
    try:
        fp = _fmt_fp(conn.sock.getpeercert(binary_form=True))
    finally:
        conn.close()
    say = lambda m: print(m, file=sys.stderr)
    say(f"Hub certificate fingerprint: {fp}")

    verifier = base64.urlsafe_b64encode(os.urandom(96)).decode().rstrip("=")[:128]
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    q = urllib.parse.urlencode({"audience": "homesmart.local", "response_type": "code",
                                "code_challenge": challenge, "code_challenge_method": "S256"})
    code = (_hub_request("GET", "/v1/oauth/authorize?" + q, fp) or {}).get("code")
    if not code:
        raise Fail("the hub did not start pairing (no code in its answer)")

    token = None
    for attempt in range(3):
        say("\nPress the action button on the bottom of the DIRIGERA hub,"
            "\nthen press Enter here (within 60 seconds).")
        try:
            input()
        except EOFError:
            raise Fail("pairing needs a terminal to wait for the button press")
        try:
            ans = _hub_request("POST", "/v1/oauth/token", fp, form={
                "code": code, "code_verifier": verifier,
                "name": "unifi-rrd on " + socket.gethostname(),
                "grant_type": "authorization_code"})
            token = (ans or {}).get("access_token")
            if token:
                break
        except Fail as e:
            say(f"Not yet: {e}")
    if not token:
        raise Fail("pairing failed; the button press was not seen. If this keeps "
                   "timing out, check that the network's MTU is 1500.")

    try:   # readable by root and the group that may read the settings
        gid = os.stat(os.path.dirname(CONFIG_FILE)).st_gid
    except OSError:
        gid = None
    _write_private(DIRIGERA_TOKEN_FILE, token + "\n", 0o640, 0 if os.geteuid() == 0 else None, gid)
    set_config({"DIRIGERA_HUB": hub, "DIRIGERA_FINGERPRINT": fp,
                "DIRIGERA_TOKEN_FILE": DIRIGERA_TOKEN_FILE})
    say(f"Paired. Token saved in {DIRIGERA_TOKEN_FILE}; settings in {CONFIG_FILE}.")


def _ikea_ds(device_id):
    return "d" + hashlib.sha1(str(device_id).encode()).hexdigest()[:12]


def _ikea_mains(devices):
    """{device id: the device it is a part of}. The hub lists many products
    as several devices with the same relationId: GRILLPLATS is a plug and a
    power meter, TIMMERFLOTTE a temperature and a humidity sensor, and only
    one of the parts has the name and room chosen in the app. The main part
    is the one that switches on and off, else the one with a room, else the
    one with the temperature. Two parts that both switch stay two devices."""
    groups = {}
    for d in devices:
        if isinstance(d, dict) and d.get("id") is not None and d.get("deviceType") != "gateway":
            groups.setdefault(d.get("relationId") or d["id"], []).append(d)

    def switches(d):
        return (d.get("deviceType") in ("outlet", "light")
                and isinstance((d.get("attributes") or {}).get("isOn"), bool))

    def rank(d):
        a = d.get("attributes") or {}
        return (not switches(d), not d.get("room"), num(a.get("currentTemperature")) is None, str(d["id"]))
    out = {}
    for g in groups.values():
        first = min(g, key=rank)
        for d in g:
            out[d["id"]] = d if switches(d) else first
    return out


def collect_ikea():
    """Read every device on the hub (GET only). Returns a dict with the
    device list for the page, the per-metric values and the on counts."""
    try:
        with open(DIRIGERA_TOKEN_FILE) as fh:
            token = fh.read().strip()
    except OSError as e:
        raise Fail(f"IKEA: cannot read the token: {e}")
    try:
        devices = _hub_request("GET", "/v1/devices", DIRIGERA_FINGERPRINT, token=token)
    except Fail as e:
        raise Fail(f"IKEA: {e}")
    if not isinstance(devices, list):
        raise Fail("IKEA: unexpected answer from the hub")

    out = {"devices": [], "metrics": {m[0]: {} for m in IKEA_METRICS}, "names": {},
           "lights": 0, "lights_on": 0, "plugs": 0, "plugs_on": 0}
    mains = _ikea_mains(devices)
    rows = {}      # main part's id -> the product's row
    for d in devices:
        if not isinstance(d, dict) or d.get("deviceType") == "gateway":
            continue
        a = d.get("attributes") or {}
        main = mains.get(d.get("id"), d)      # d itself, or the device it is a part of
        ma = main.get("attributes") or {}
        dtype = str(main.get("deviceType") or main.get("type") or "")
        kind = IKEA_KINDS.get(dtype, dtype or "device")
        name = tidy(ma.get("customName")) or str(ma.get("model") or kind)
        room = tidy((main.get("room") or {}).get("name"))
        reachable = d.get("isReachable", True) is not False
        ds = _ikea_ds(d.get("id"))
        out["names"][ds] = f"{name} ({room})" if room else name

        is_on = ma.get("isOn") if isinstance(ma.get("isOn"), bool) else None
        if d is not main:
            pass               # counted with its main part
        elif kind == "light":
            out["lights"] += 1
            out["lights_on"] += 1 if (is_on and reachable) else 0
        elif kind == "plug":
            out["plugs"] += 1
            out["plugs_on"] += 1 if (is_on and reachable) else 0

        readings = []
        for metric, attr, _, unit, _ in IKEA_METRICS:
            val = num(a.get(attr))
            if val is None:
                continue
            if reachable:
                out["metrics"][metric][ds] = val
            prefix = {"pm25": "PM2.5 ", "co2": "CO2 ", "voc": "VOC "}.get(metric, "")
            readings.append(f"{prefix}{val:g} {unit}".strip())
        if kind == "light" and is_on and num(a.get("lightLevel")) is not None:
            readings.append(f"{num(a.get('lightLevel')):g}% bright")
        row = {"name": name, "room": room, "kind": kind, "reachable": reachable,
               "on": is_on, "readings": readings, "battery": num(a.get("batteryPercentage"))}
        same = rows.get(main.get("id"))
        if same:               # another part of the same product: one row
            same["readings"] = readings + same["readings"] if d is main else same["readings"] + readings
            same["reachable"] = same["reachable"] and reachable
            same["battery"] = row["battery"] if same["battery"] is None else same["battery"]
            continue
        if main.get("id") is not None:
            rows[main["id"]] = row
        out["devices"].append(row)
    out["devices"].sort(key=lambda x: (x["room"].lower(), x["name"].lower()))
    return out


def update_ikea_rrds(ik):
    _merge_names(os.path.join(_ikea_dir(), "ikea-names.json"), ik["names"])
    for metric, _, _, _, minmax in IKEA_METRICS:
        update_dynamic_rrd(_ikea_rrd(metric), ik["metrics"][metric], minmax)
    path = _ikea_rrd("on")
    if ik["lights"] or ik["plugs"]:
        if not os.path.exists(path):
            rrdtool("create", path, "--step", STEP, "--no-overwrite",
                    f"DS:lights:GAUGE:{HEARTBEAT}:0:U", f"DS:plugs:GAUGE:{HEARTBEAT}:0:U",
                    *_rras())
        rrdtool("update", path, f"N:{ik['lights_on']}:{ik['plugs_on']}")
    _save(os.path.join(_ikea_dir(), "ikea-status.json"), {"devices": ik["devices"], "time": int(time.time())})


def _ikea_labels():
    try:
        with open(os.path.join(_ikea_dir(), "ikea-names.json")) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


# --------------------------------------------------------------- Proxmox --
# Proxmox VE, read-only. One call to /cluster/resources gives every node,
# guest (VM and container) and storage with their usage; one call per node
# to /nodes/<node>/rrddata gives the node's network traffic. It uses an API
# token of a user with the PVEAuditor role (read only), and every request
# checks the server's certificate against PROXMOX_FINGERPRINT, like the
# UniFi console. Both endpoints are part of Proxmox's documented API.

PROXMOX_PORT = 8006
PVE_NET_MAX = 1250000000       # 10 Gbit/s per guest: anything faster is a counter jump
PVE_DISK_MAX = 20000000000     # 20 GB/s
PVE_TOKEN_RE = re.compile(r"^[^\s!=@]+@[^\s!=@]+![A-Za-z0-9][A-Za-z0-9_.-]*=[A-Za-z0-9-]{8,}$")

# metric file, rrd type, min:max
PVE_METRICS = [
    ("node-cpu", "GAUGE", "0:100"),            # % of the host's CPU
    ("node-mem", "GAUGE", "0:U"),              # bytes used
    ("node-memtotal", "GAUGE", "0:U"),         # bytes installed
    ("node-netin", "GAUGE", "0:U"),            # bytes/s
    ("node-netout", "GAUGE", "0:U"),
    ("cpu", "GAUGE", "0:U"),                   # cores in use, per guest
    ("mem", "GAUGE", "0:U"),                   # bytes, per guest
    ("netin", "DERIVE", f"0:{PVE_NET_MAX}"),   # byte counters, per guest
    ("netout", "DERIVE", f"0:{PVE_NET_MAX}"),
    ("diskread", "DERIVE", f"0:{PVE_DISK_MAX}"),
    ("diskwrite", "DERIVE", f"0:{PVE_DISK_MAX}"),
    ("storage", "GAUGE", "0:100"),             # % used, per storage
]

# graph name, title, the file that must exist for it
PVE_GRAPHS = [
    ("pve-node-cpu", "Host CPU", "node-cpu"),
    ("pve-node-mem", "Host memory", "node-mem"),
    ("pve-node-net", "Host network", "node-netin"),
    ("pve-guests", "Guests running", "guests"),
    ("pve-cpu", "Guest CPU", "cpu"),
    ("pve-mem", "Guest memory", "mem"),
    ("pve-net", "Guest network", "netin"),
    ("pve-disk", "Guest disk I/O", "diskread"),
    ("pve-storage", "Storage", "storage"),
]


def _shows(section):
    """Whether this machine shows IKEA or Proxmox: when it polls them, or on
    a display machine when the collector sends their data."""
    if section == "ikea":
        return bool(DIRIGERA_HUB.strip()) or (ROLE == "display" and os.path.exists(_ikea_rrd("on")))
    return bool(PROXMOX_HOST.strip()) or (ROLE == "display" and os.path.exists(_pve_rrd("guests")))


def _pve_rrd(metric):
    return os.path.join(os.path.dirname(RRD_FILE), f"pve-{metric}.rrd")


def _pve_file(name):
    return os.path.join(os.path.dirname(RRD_FILE), name)


def _pve_base():
    h = re.sub(r"^https?://", "", PROXMOX_HOST.strip()).rstrip("/")
    if h.startswith("["):                      # [IPv6] or [IPv6]:port
        has_port = "]:" in h
    elif h.count(":") > 1:                     # bare IPv6
        h, has_port = f"[{h}]", False
    else:
        has_port = ":" in h
    return "https://" + (h if has_port else f"{h}:{PROXMOX_PORT}")


def _pve_token():
    try:
        with open(PROXMOX_TOKEN_FILE) as fh:
            token = fh.read().strip()
    except OSError as e:
        raise Fail(f"cannot read the Proxmox token file {PROXMOX_TOKEN_FILE}: {e.strerror}")
    if not PVE_TOKEN_RE.match(token):   # never print the file's content
        raise Fail(f"{PROXMOX_TOKEN_FILE} should hold one line like "
                   "unifi-rrd@pve!graphs=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx")
    return token


def pve_get(path, token):
    """GET one API path on the Proxmox server; returns the answer's "data".
    Never logs the token."""
    base = _pve_base()
    pinned = PROXMOX_FINGERPRINT.strip().lower() != "system"
    if pinned and not _norm_fp(PROXMOX_FINGERPRINT):
        raise Fail("PROXMOX_FINGERPRINT is not set; run: unifi-rrd.py --fingerprint " + base)
    conn = _connect(base, pinned)
    try:
        if pinned:
            der = conn.sock.getpeercert(binary_form=True)
            if hashlib.sha256(der).hexdigest() != _norm_fp(PROXMOX_FINGERPRINT):
                raise Fail("the Proxmox server's certificate does not match PROXMOX_FINGERPRINT "
                           f"(it is {_fmt_fp(der)}); if you renewed it, run install.sh --reconfigure")
        conn.request("GET", path, headers={
            "Authorization": "PVEAPIToken=" + token,
            "Accept": "application/json",
            "User-Agent": "unifi-rrd/" + VERSION})
        resp = conn.getresponse()
        body = resp.read(MAX_BYTES + 1)
    except socket.timeout:
        raise Fail(f"the Proxmox server did not answer within {TIMEOUT} seconds")
    except (OSError, ssl.SSLError, http.client.HTTPException) as e:
        raise Fail(f"request to the Proxmox server failed: {type(e).__name__}: {e}")
    finally:
        conn.close()
    where = path.split("?")[0]
    if resp.status == 401:
        raise Fail("the Proxmox server refused the API token (HTTP 401); check the token file")
    if resp.status == 403:
        raise Fail(f"the API token may not read {where} (HTTP 403); give the user the "
                   "PVEAuditor role on / (see the README)")
    if resp.status != 200:
        raise Fail(f"HTTP {resp.status} from the Proxmox server for {where}")
    if len(body) > MAX_BYTES:
        raise Fail(f"answer from the Proxmox server is larger than {MAX_BYTES >> 20} MB for {where}")
    try:
        ans = json.loads(body)
    except (ValueError, RecursionError):
        raise Fail(f"the Proxmox server did not answer with JSON for {where}")
    if not isinstance(ans, dict) or "data" not in ans:
        raise Fail(f"unexpected answer from the Proxmox server for {where}")
    return ans["data"]


def _pve_id(prefix, text):
    return prefix + hashlib.sha1(str(text).encode()).hexdigest()[:12]


def _pve_node_net(node, token):
    """The node's latest network rates [in, out] in bytes/s, from the
    one-minute averages Proxmox keeps itself."""
    rows = pve_get(f"/api2/json/nodes/{urllib.parse.quote(node, safe='')}/rrddata"
                   "?timeframe=hour&cf=AVERAGE", token)
    if not isinstance(rows, list):
        raise Fail(f"unexpected network data for node {node}")
    newest = None
    for r in rows:
        if isinstance(r, dict) and cnt(r.get("netin")) is not None and cnt(r.get("netout")) is not None:
            if newest is None or (num(r.get("time")) or 0) > (num(newest.get("time")) or 0):
                newest = r
    if newest is None or time.time() - (num(newest.get("time")) or 0) > 15 * 60:
        return [None, None]   # nothing recent: a gap, not zero
    return [cnt(newest["netin"]), cnt(newest["netout"])]


def collect_proxmox():
    token = _pve_token()
    res = pve_get("/api2/json/cluster/resources", token)
    if not isinstance(res, list):
        raise Fail("unexpected answer from the Proxmox server (no resource list)")
    now = int(time.time())
    out = {"nodes": [], "guests": [], "storage": [], "names": {}, "seen": {},
           "metrics": {m[0]: {} for m in PVE_METRICS}, "running": 0, "stopped": 0, "time": now}
    m = out["metrics"]
    shared_done = set()
    for r in res:
        if not isinstance(r, dict):
            continue
        kind = r.get("type")
        node = str(r.get("node") or "")[:64]
        if kind == "node" and node:
            ds = _pve_id("n", node)
            online = r.get("status") == "online"
            cpu = num(r.get("cpu"), 0, 1)
            mem, maxmem = cnt(r.get("mem")), cnt(r.get("maxmem"))
            if mem is not None and maxmem and mem > maxmem:
                mem = None
            disk, maxdisk = cnt(r.get("disk")), cnt(r.get("maxdisk"))
            out["names"][ds] = node
            out["seen"][ds] = now
            out["nodes"].append({"name": node, "online": online, "ds": ds,
                                 "cpu": None if cpu is None else round(cpu * 100, 1),
                                 "cores": cnt(r.get("maxcpu")), "mem": [mem, maxmem],
                                 "disk": [disk, maxdisk], "uptime": cnt(r.get("uptime")) if online else None})
            if online:
                m["node-cpu"][ds] = None if cpu is None else cpu * 100
                m["node-mem"][ds] = mem
                m["node-memtotal"][ds] = maxmem
        elif kind in ("qemu", "lxc"):
            if r.get("template") in (1, True, "1"):
                continue
            vmid = num(r.get("vmid"), 1, 999999999)
            if vmid is None or vmid != int(vmid):
                continue
            vmid = int(vmid)
            ds = f"g{vmid}"
            name = str(r.get("name") or "")[:64]
            status = str(r.get("status") or "unknown")[:20]
            running = status == "running"
            out["running" if running else "stopped"] += 1
            cpu, cores = num(r.get("cpu"), 0, 1), cnt(r.get("maxcpu"))
            mem, maxmem = cnt(r.get("mem")), cnt(r.get("maxmem"))
            out["names"][ds] = f"{vmid} {name}".strip()
            out["seen"][ds] = now
            out["guests"].append({"vmid": vmid, "name": name, "type": "VM" if kind == "qemu" else "CT",
                                  "node": node, "status": status,
                                  "cpu": None if cpu is None else round(cpu * 100, 1), "cores": cores,
                                  "mem": [mem, maxmem], "uptime": cnt(r.get("uptime")) if running else None})
            if running:
                m["cpu"][ds] = cpu * cores if cpu is not None and cores is not None else None
                m["mem"][ds] = mem
                for key in ("netin", "netout", "diskread", "diskwrite"):
                    m[key][ds] = cnt(r.get(key))
            else:   # really nothing in use; the counters restart when it starts again
                m["cpu"][ds] = 0.0
                m["mem"][ds] = 0.0
                for key in ("netin", "netout", "diskread", "diskwrite"):
                    m[key][ds] = None
        elif kind == "storage":
            name = str(r.get("storage") or "")[:64]
            if not name:
                continue
            shared = r.get("shared") in (1, True, "1")
            label = name if shared else f"{name} ({node})"
            if shared:
                if name in shared_done:
                    continue
                shared_done.add(name)
            ds = _pve_id("s", label)
            used, total = cnt(r.get("disk")), cnt(r.get("maxdisk"))
            ok = r.get("status") == "available" and used is not None and bool(total) and used <= total
            out["names"][ds] = label
            out["seen"][ds] = now
            out["storage"].append({"name": label, "available": r.get("status") == "available",
                                   "used": used, "total": total})
            m["storage"][ds] = used / total * 100 if ok else None
    if not out["nodes"]:
        raise Fail("the Proxmox server listed no nodes; does the token have the PVEAuditor role on / ?")
    for n in out["nodes"]:
        if not n["online"]:
            continue
        try:
            rx, tx = _pve_node_net(n["name"], token)
        except Fail as e:
            log.warning("Proxmox: network traffic of node %s: %s", n["name"], e)
            rx = tx = None
        m["node-netin"][n["ds"]], m["node-netout"][n["ds"]] = rx, tx
        n["net"] = [rx, tx]
    out["nodes"].sort(key=lambda x: x["name"].lower())
    out["guests"].sort(key=lambda x: x["vmid"])
    out["storage"].sort(key=lambda x: x["name"].lower())
    return out


def update_proxmox_rrds(px):
    _merge_names(_pve_file("pve-names.json"), px["names"])
    seen = _load(_pve_file("pve-seen.json"), {})
    seen = seen if isinstance(seen, dict) else {}
    seen.update(px["seen"])
    _save(_pve_file("pve-seen.json"), seen)
    for metric, dstype, minmax in PVE_METRICS:
        update_dynamic_rrd(_pve_rrd(metric), px["metrics"][metric], minmax, dstype)
    path = _pve_rrd("guests")
    if not os.path.exists(path):
        rrdtool("create", path, "--step", STEP, "--no-overwrite",
                f"DS:running:GAUGE:{HEARTBEAT}:0:U", f"DS:stopped:GAUGE:{HEARTBEAT}:0:U", *_rras())
    rrdtool("update", path, f"N:{px['running']}:{px['stopped']}")
    _save(_pve_file("pve-status.json"), {k: px[k] for k in ("nodes", "guests", "storage", "time")})


def _pve_sources(metric, period):
    """The data sources in a Proxmox RRD that were seen during the period, so
    a guest deleted months ago doesn't clutter the day graph's legend."""
    seconds = next(p[2] for p in PERIODS if p[0] == period)
    seen = _load(_pve_file("pve-seen.json"), {})
    cutoff = time.time() - seconds
    return [ds for ds in _rrd_ds(_pve_rrd(metric))
            if not isinstance(seen, dict) or (num(seen.get(ds)) or 0) >= cutoff]


def _sum_cdef(name, parts):
    return f"CDEF:{name}=" + ",".join(parts[:1] + [f"{x},ADDNAN" for x in parts[1:]])


def pve_graph_defs(name, period):
    labels = _load(_pve_file("pve-names.json"), {})
    labels = labels if isinstance(labels, dict) else {}

    def lab(ds):
        return f"{legend(labels.get(ds, ds), 0)[:24]:<24}"

    def q(metric):
        return _pve_rrd(metric).replace(":", "\\:")

    d = []
    if name == "pve-guests":
        p = q("guests")
        return ["--vertical-label", "guests", "--lower-limit", "0", "--units-exponent", "0"], [
            f"DEF:r={p}:running:AVERAGE", f"DEF:s={p}:stopped:AVERAGE", f"DEF:rm={p}:running:MAX",
            "VDEF:rl=r,LAST", "VDEF:ra=r,AVERAGE", "VDEF:rp=rm,MAXIMUM", "VDEF:sl=s,LAST",
            "COMMENT:             Current   Average      Peak\\n",
            f"AREA:r{GREEN}C0:Running  ", "GPRINT:rl:%7.0lf", "GPRINT:ra:%9.1lf", "GPRINT:rp:%9.0lf\\n",
            f"LINE1.5:s{GREY}:Stopped  ", "GPRINT:sl:%7.0lf\\n"]
    if name == "pve-node-cpu":
        d.append("COMMENT:                          Current   Average      Peak\\n")
        for i, ds in enumerate(_pve_sources("node-cpu", period)):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            d += [f"DEF:{ds}={q('node-cpu')}:{ds}:AVERAGE", f"DEF:{ds}x={q('node-cpu')}:{ds}:MAX",
                  f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}a={ds},AVERAGE", f"VDEF:{ds}p={ds}x,MAXIMUM",
                  f"LINE2:{ds}{col}:{lab(ds)}",
                  f"GPRINT:{ds}l:%7.1lf %%", f"GPRINT:{ds}a:%7.1lf %%", f"GPRINT:{ds}p:%7.1lf %%\\n"]
        opts = ["--vertical-label", "%", "--lower-limit", "0", "--upper-limit", "100"]
    elif name == "pve-node-mem":
        d.append("COMMENT:                          Current   Average      Peak     Total\\n")
        for i, ds in enumerate(_pve_sources("node-mem", period)):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            d += [f"DEF:{ds}={q('node-mem')}:{ds}:AVERAGE", f"DEF:{ds}x={q('node-mem')}:{ds}:MAX",
                  f"DEF:{ds}t={q('node-memtotal')}:{ds}:AVERAGE",
                  f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}a={ds},AVERAGE", f"VDEF:{ds}p={ds}x,MAXIMUM",
                  f"VDEF:{ds}tl={ds}t,LAST",
                  f"AREA:{ds}{col}60:{lab(ds)}" + (":STACK" if i else ""),
                  f"GPRINT:{ds}l:%6.1lf %sB", f"GPRINT:{ds}a:%6.1lf %sB",
                  f"GPRINT:{ds}p:%6.1lf %sB", f"GPRINT:{ds}tl:%6.1lf %sB\\n"]
        srcs = _pve_sources("node-mem", period)
        if srcs:
            d += [_sum_cdef("tot", [f"{ds}t" for ds in srcs]), f"LINE1.5:tot{DARK}:Installed\\n:dashes"]
        opts = ["--vertical-label", "bytes", "--base", "1024", "--lower-limit", "0"]
    elif name == "pve-node-net":
        d.append("COMMENT:                          Current   Average      Peak     Total\\n")
        for i, ds in enumerate(_pve_sources("node-netin", period)):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            for way in ("in", "out"):
                f_ = q(f"node-net{way}")
                v = f"{ds}{way}"
                d += [f"DEF:{v}={f_}:{ds}:AVERAGE", f"DEF:{v}x={f_}:{ds}:MAX", f"CDEF:{v}b={v},8,*",
                      f"CDEF:{v}xb={v}x,8,*", f"CDEF:{v}g={v},1000000000,/",
                      f"VDEF:{v}l={v}b,LAST", f"VDEF:{v}a={v}b,AVERAGE", f"VDEF:{v}p={v}xb,MAXIMUM",
                      f"VDEF:{v}t={v}g,TOTAL"]
            name_in = legend(f"{labels.get(ds, ds)} in", 0)[:24]
            name_out = legend(f"{labels.get(ds, ds)} out", 0)[:24]
            d += [f"AREA:{ds}inb{col}60:{name_in:<24}", f"GPRINT:{ds}inl:%7.2lf %sb/s",
                  f"GPRINT:{ds}ina:%7.2lf %sb/s", f"GPRINT:{ds}inp:%7.2lf %sb/s", f"GPRINT:{ds}int:%8.2lf GB\\n",
                  f"LINE2:{ds}outb{col}:{name_out:<24}", f"GPRINT:{ds}outl:%7.2lf %sb/s",
                  f"GPRINT:{ds}outa:%7.2lf %sb/s", f"GPRINT:{ds}outp:%7.2lf %sb/s", f"GPRINT:{ds}outt:%8.2lf GB\\n"]
        opts = ["--vertical-label", "bits per second", "--base", "1000", "--lower-limit", "0"]
    elif name in ("pve-cpu", "pve-mem"):
        metric = name[4:]
        f_ = q(metric)
        if metric == "cpu":
            d.append("COMMENT:                          Current   Average      Peak  (cores)\\n")
            fmt, opts = "%7.2lf", ["--vertical-label", "cores in use", "--lower-limit", "0",
                                   "--units-exponent", "0"]
        else:
            d.append("COMMENT:                          Current   Average      Peak\\n")
            fmt, opts = "%6.1lf %sB", ["--vertical-label", "bytes", "--base", "1024", "--lower-limit", "0"]
        for i, ds in enumerate(_pve_sources(metric, period)):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            d += [f"DEF:{ds}={f_}:{ds}:AVERAGE", f"DEF:{ds}x={f_}:{ds}:MAX",
                  f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}a={ds},AVERAGE", f"VDEF:{ds}p={ds}x,MAXIMUM",
                  f"AREA:{ds}{col}C0:{lab(ds)}" + (":STACK" if i else ""),
                  f"GPRINT:{ds}l:{fmt}", f"GPRINT:{ds}a:{fmt}", f"GPRINT:{ds}p:{fmt}\\n"]
    elif name in ("pve-net", "pve-disk"):
        a, b = ("netin", "netout") if name == "pve-net" else ("diskread", "diskwrite")
        bits = name == "pve-net"
        unit = "%sb/s" if bits else "%sB/s"
        d.append("COMMENT:                          Current   Average      Peak     Total\\n")
        for i, ds in enumerate(_pve_sources(a, period)):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            mul = "8,*" if bits else "1,*"
            d += [f"DEF:{ds}a={q(a)}:{ds}:AVERAGE", f"DEF:{ds}b={q(b)}:{ds}:AVERAGE",
                  f"DEF:{ds}ax={q(a)}:{ds}:MAX", f"DEF:{ds}bx={q(b)}:{ds}:MAX",
                  f"CDEF:{ds}={ds}a,{ds}b,ADDNAN,{mul}", f"CDEF:{ds}x={ds}ax,{ds}bx,ADDNAN,{mul}",
                  f"CDEF:{ds}g={ds}a,{ds}b,ADDNAN,1000000000,/",
                  f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}v={ds},AVERAGE", f"VDEF:{ds}p={ds}x,MAXIMUM",
                  f"VDEF:{ds}t={ds}g,TOTAL",
                  f"AREA:{ds}{col}C0:{lab(ds)}" + (":STACK" if i else ""),
                  f"GPRINT:{ds}l:%7.2lf {unit}", f"GPRINT:{ds}v:%7.2lf {unit}",
                  f"GPRINT:{ds}p:%7.2lf {unit}", f"GPRINT:{ds}t:%8.2lf GB\\n"]
        d.append("COMMENT:" + ("Download + upload" if bits else "Read + write").replace(":", "\\:")
                 + " per guest\\n")
        opts = ["--vertical-label", "bits per second" if bits else "bytes per second",
                "--base", "1000", "--lower-limit", "0"]
    elif name == "pve-storage":
        d.append("COMMENT:                          Current      Peak\\n")
        for i, ds in enumerate(_pve_sources("storage", period)):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            d += [f"DEF:{ds}={q('storage')}:{ds}:AVERAGE", f"DEF:{ds}x={q('storage')}:{ds}:MAX",
                  f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}p={ds}x,MAXIMUM",
                  f"LINE2:{ds}{col}:{lab(ds)}",
                  f"GPRINT:{ds}l:%7.1lf %%", f"GPRINT:{ds}p:%7.1lf %%\\n"]
        opts = ["--vertical-label", "% used", "--lower-limit", "0", "--upper-limit", "100", "--rigid"]
    else:
        raise Fail(f"unknown graph {name}")
    if len(d) == 1:
        d.append("COMMENT:No data yet\\n")
    return opts, d


def proxmox_html():
    st = _load(_pve_file("pve-status.json"), None)
    if not isinstance(st, dict):
        return ""
    e = html.escape

    def gb(b):
        return "?" if b is None else f"{b / 1e9:.1f}"

    def pct(a, b):
        return f"{a / b * 100:.0f}%" if a is not None and b else "?"

    when = datetime.datetime.fromtimestamp(st.get("time", 0)).strftime("%H:%M")
    rows = []
    for n in st.get("nodes") or []:
        state = '<span class="on">Online</span>' if n.get("online") else '<span class="bad">Offline</span>'
        mem, disk = n.get("mem") or [None, None], n.get("disk") or [None, None]
        cells = (e(n.get("name", "")), state,
                 "" if n.get("cpu") is None else f"{n['cpu']:.0f}%" + (
                     f" <small>of {n['cores']:g} cores</small>" if isinstance(n.get("cores"), (int, float)) else ""),
                 f"{pct(*mem)} <small>({gb(mem[0])} of {gb(mem[1])} GB)</small>",
                 f"{pct(*disk)} <small>({gb(disk[0])} of {gb(disk[1])} GB)</small>",
                 fmt_uptime(n.get("uptime")) if n.get("uptime") else "")
        rows.append("<tr>" + "".join(f'<td class="c{i}">{c}</td>' for i, c in enumerate(cells)) + "</tr>")
    out = ('<section><h2>Hosts <small>at ' + when + '</small></h2><div class="tw"><table>'
           '<tr><th class="c0">Host</th><th class="c1">State</th><th class="c2">CPU</th>'
           '<th class="c3">Memory</th><th class="c4">Root disk</th><th class="c5">Uptime</th></tr>'
           + "".join(rows) + "</table></div></section>")
    rows = []
    for g in st.get("guests") or []:
        running = g.get("status") == "running"
        state = '<span class="on">Running</span>' if running else e(g.get("status", "").capitalize())
        mem = g.get("mem") or [None, None]
        cells = (str(g.get("vmid", "")), e(g.get("name", "")), e(g.get("type", "")), e(g.get("node", "")),
                 state, f"{g['cpu']:.0f}%" if running and g.get("cpu") is not None else "",
                 f"{gb(mem[0])} of {gb(mem[1])} GB" if running else "",
                 fmt_uptime(g.get("uptime")) if g.get("uptime") else "")
        rows.append("<tr>" + "".join(f'<td class="c{i}">{c}</td>' for i, c in enumerate(cells)) + "</tr>")
    if rows:
        out += ('<section><h2>Guests</h2><div class="tw"><table>'
                '<tr><th class="c0">ID</th><th class="c1">Name</th><th class="c2">Type</th>'
                '<th class="c3">Host</th><th class="c4">State</th><th class="c5">CPU</th>'
                '<th class="c6">Memory</th><th class="c7">Uptime</th></tr>'
                + "".join(rows) + "</table></div></section>")
    rows = []
    for s in st.get("storage") or []:
        used, total = s.get("used"), s.get("total")
        p = used / total * 100 if used is not None and total else None
        usage = ("" if p is None else
                 (f'<span class="bad">{p:.0f}%</span>' if p >= 90 else f"{p:.0f}%")
                 + f" <small>({gb(used)} of {gb(total)} GB)</small>")
        cells = (e(s.get("name", "")), "Available" if s.get("available") else '<span class="bad">Not available</span>',
                 usage)
        rows.append("<tr>" + "".join(f'<td class="c{i}">{c}</td>' for i, c in enumerate(cells)) + "</tr>")
    if rows:
        out += ('<section><h2>Storage</h2><div class="tw"><table>'
                '<tr><th class="c0">Storage</th><th class="c1">State</th><th class="c2">Used</th></tr>'
                + "".join(rows) + "</table></div></section>")
    return out


def proxmox_card_rows():
    st = _load(_pve_file("pve-status.json"), {})
    st = st if isinstance(st, dict) else {}
    e = html.escape
    rows = []
    for n in st.get("nodes") or []:
        mem = n.get("mem") or [None, None]
        bits = [f"up {fmt_uptime(n['uptime'])}" if n.get("uptime") else "",
                f"CPU {n['cpu']:.0f}%" if n.get("cpu") is not None else "",
                f"mem {mem[0] / mem[1] * 100:.0f}%" if mem[0] is not None and mem[1] else ""]
        dot = '<i class="dot ok"></i>' if n.get("online") else '<i class="dot bad"></i>'
        rows.append((dot + e(n.get("name", "")), " · ".join(b for b in bits if b) if n.get("online")
                     else '<span class="bad">offline</span>'))
    guests = st.get("guests") or []
    if guests:
        vms = [g for g in guests if g.get("type") == "VM"]
        cts = [g for g in guests if g.get("type") == "CT"]
        run = lambda gs: sum(1 for g in gs if g.get("status") == "running")   # noqa: E731
        parts = ([f"{run(vms)} of {len(vms)} VMs"] if vms else []) + ([f"{run(cts)} of {len(cts)} containers"]
                                                                       if cts else [])
        rows.append(("Running", " · ".join(parts)))
    full = [s for s in st.get("storage") or []
            if s.get("used") is not None and s.get("total") and s["used"] / s["total"] >= 0.9]
    if full:
        rows.append(("Storage", '<span class="bad">' + e(", ".join(
            f"{s['name']} {s['used'] / s['total'] * 100:.0f}%" for s in full)) + " full</span>"))
    return rows


# ----------------------------------------------------------- electricity --
# Swedish spot prices per price area (SE1-SE4) from elprisetjustnu.se: Nord
# Pool day-ahead prices in SEK, free, no key, the same source the Dashboard
# project used. Since October 2025 the market has 15-minute periods; older
# days have hourly prices. Prices are excl. VAT, energy tax and grid fees.
#
# Each day's prices are fetched once (tomorrow's from about 13:00) and kept
# in elpris/ for a few days. electricity-<zone>.rrd gets the price of every
# 5 minutes as it happens; its history is filled in from November 2022 (the
# oldest the service has), ELPRIS_FETCH_PER_RUN days per run, in order, so
# like the other RRDs it continues from its last stored time. Each day's
# cheapest and dearest hour is kept in electricity-<zone>-days.json for the
# records. electricity-ahead.rrd holds today's and tomorrow's prices for the
# graph of what's coming; it is rebuilt every run.

ELPRIS_URL = "https://www.elprisetjustnu.se/api/v1/prices/{y:04d}/{m:02d}-{d:02d}_{zone}.json"
ELPRIS_FIRST_DAY = datetime.date(2022, 11, 1)
ELPRIS_FETCH_PER_RUN = 20
ELPRIS_BUDGET = 40            # seconds of fetching history per run
ELPRIS_KEEP_RAW = 3           # days of raw prices kept (besides today and tomorrow)
ELPRIS_MAX_BYTES = 1 << 20
ZONES = ("SE1", "SE2", "SE3", "SE4")


def _sweden():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/Stockholm")
    except Exception:   # no tz data: the server's own time zone
        return None


def _el_day(ts):
    return datetime.datetime.fromtimestamp(ts, _sweden()).date()


def _el_midnight(day):
    tz = _sweden()
    dt = datetime.datetime(day.year, day.month, day.day, tzinfo=tz) if tz else \
        datetime.datetime(day.year, day.month, day.day)
    return int(dt.timestamp())


def _el_base():
    return _own_dir()


def _el_rrd():
    return os.path.join(_el_base(), f"electricity-{ELECTRICITY_ZONE.lower()}.rrd")


def _el_ahead_rrd():
    return os.path.join(_el_base(), "electricity-ahead.rrd")


def _el_raw(day):
    return os.path.join(_el_base(), "elpris", f"{ELECTRICITY_ZONE}-{day.isoformat()}.json")


def _el_days_file():
    return os.path.join(_el_base(), f"electricity-{ELECTRICITY_ZONE.lower()}-days.json")


def _el_status_file():
    return os.path.join(_el_base(), "electricity-status.json")


def fetch_price_day(day):
    """[[start, end, öre/kWh], ...] for one Swedish day, or None while the
    service has no prices for it (it answers 404)."""
    url = ELPRIS_URL.format(y=day.year, m=day.month, d=day.day, zone=ELECTRICITY_ZONE)
    req = urllib.request.Request(url, headers={"User-Agent": "unifi-rrd/" + VERSION,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=ssl.create_default_context()) as r:
            body = r.read(ELPRIS_MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise Fail(f"HTTP {e.code} from elprisetjustnu.se")
    except socket.timeout:
        raise Fail(f"elprisetjustnu.se did not answer within {TIMEOUT} seconds")
    except (urllib.error.URLError, OSError) as e:
        raise Fail(f"cannot reach elprisetjustnu.se: {getattr(e, 'reason', e)}")
    if len(body) > ELPRIS_MAX_BYTES:
        raise Fail("the answer from elprisetjustnu.se is too large")
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise Fail("elprisetjustnu.se did not answer with JSON")
    if not isinstance(data, list):
        raise Fail("unexpected answer from elprisetjustnu.se (no price list)")
    points = []
    for e in data:
        if not isinstance(e, dict):
            continue
        price = num(e.get("SEK_per_kWh"), -100, 100)
        try:
            start = datetime.datetime.fromisoformat(str(e.get("time_start"))).timestamp()
            end = datetime.datetime.fromisoformat(str(e.get("time_end"))).timestamp()
        except ValueError:
            continue
        if price is None or not 0 < end - start <= 3600:
            continue
        points.append([int(start), int(end), round(price * 100, 3)])
    if not points:
        raise Fail(f"no usable prices for {day} in the answer from elprisetjustnu.se")
    points.sort()
    return points


def price_at(points, t):
    """The price of the period that contains time t, or None."""
    for start, end, p in points:
        if start <= t < end:
            return p
    return None


def summarize_day(points):
    """Average, and the cheapest and dearest hour (hourly averages, as the
    market had until October 2025; ties go to the earlier hour)."""
    hours = {}
    for start, end, p in points:
        h = start - start % 3600
        hours.setdefault(h, []).append((p, end - start))
    avg_h = {h: sum(p * w for p, w in v) / sum(w for _, w in v) for h, v in hours.items()}
    order = sorted(avg_h)
    low = min(order, key=lambda h: (avg_h[h], h))
    high = min(order, key=lambda h: (-avg_h[h], h))
    total = sum(end - start for start, end, _ in points)
    return {"avg": round(sum(p * (end - start) for start, end, p in points) / total, 3),
            "low": [low, round(avg_h[low], 3)], "high": [high, round(avg_h[high], 3)]}


def _el_load_days():
    d = _load(_el_days_file(), None)
    if not isinstance(d, dict) or d.get("zone") != ELECTRICITY_ZONE or not isinstance(d.get("days"), dict):
        if d is not None:
            keep_aside(_el_days_file(), "it was unreadable or for another price area")
        d = {"zone": ELECTRICITY_ZONE, "days": {}, "unpublished": []}
    d.setdefault("unpublished", [])
    return d


def _el_create(path, start):
    rra = []
    for cf in ("AVERAGE", "MIN", "MAX"):
        rra += [f"RRA:{cf}:0.5:1:600", f"RRA:{cf}:0.5:6:1700",
                f"RRA:{cf}:0.5:24:1200", f"RRA:{cf}:0.5:288:2600"]   # 1 day for ~7 years
    rrdtool("create", path, "--start", start, "--step", STEP, "--no-overwrite",
            f"DS:price:GAUGE:{HEARTBEAT}:-100000:100000", *rra)


def update_electricity(now=None):
    now = time.time() if now is None else now
    today = _el_day(now)
    path = _el_rrd()
    if not os.path.exists(path):
        _el_create(path, _el_midnight(ELPRIS_FIRST_DAY) - STEP)
    days = _el_load_days()
    unpublished = set(days["unpublished"])
    last = rrd_last(path)
    end_t = int(now) // STEP * STEP
    fetched, deadline = 0, time.monotonic() + ELPRIS_BUDGET
    raw = {}

    def get(day, required):
        """The day's prices from the cache or fetched; None if the service
        has none for it, LATER if this run has no time left to fetch it."""
        nonlocal fetched
        if day in raw:
            return raw[day]
        pts = _load(_el_raw(day), None)
        if not (isinstance(pts, list) and pts):
            if required and (fetched >= ELPRIS_FETCH_PER_RUN or time.monotonic() >= deadline):
                return LATER
            pts = fetch_price_day(day)
            fetched += 1
            if pts:
                os.makedirs(os.path.dirname(_el_raw(day)), exist_ok=True)
                _save(_el_raw(day), pts)
        raw[day] = pts
        if pts:
            days["days"][day.isoformat()] = summarize_day(pts)
        return pts

    LATER = object()
    values = []
    day = max(_el_day(last), ELPRIS_FIRST_DAY)
    while last < end_t and day <= today:
        start, stop = _el_midnight(day), _el_midnight(day + datetime.timedelta(days=1))
        if day.isoformat() in unpublished:
            pts = []
        else:
            try:
                pts = get(day, required=True)
            except Fail:
                if not values:
                    raise
                break       # store what we have; the rest next run
            if pts is LATER:
                break       # out of time this run
            if pts is None:
                if day < today - datetime.timedelta(days=1):   # never published: a gap
                    unpublished.add(day.isoformat())
                    pts = []
                else:
                    break   # not out yet: next run
        t = max(last, start - start % STEP) + STEP
        while t <= min(stop, end_t):
            p = price_at(pts, t - STEP)
            values.append(f"{t}:{'U' if p is None else p}")
            t += STEP
        last = t - STEP
        if stop > end_t:
            break
        day += datetime.timedelta(days=1)
    for i in range(0, len(values), 500):
        rrdtool("update", path, "--", *values[i:i + 500])
    behind = (today - _el_day(rrd_last(path))).days

    # Today's and tomorrow's prices: today's is always out by now; tomorrow's
    # from about 13:00 (looked for from 12:00, once per run until it's there).
    today_pts = get(today, required=False)
    tomorrow = today + datetime.timedelta(days=1)
    hour = datetime.datetime.fromtimestamp(now, _sweden()).hour
    tomorrow_pts = None
    if hour >= 12 or os.path.exists(_el_raw(tomorrow)):
        try:
            tomorrow_pts = get(tomorrow, required=False)
        except Fail as e:
            log.info("electricity: tomorrow's prices: %s", e)
    if not today_pts:
        raise Fail(f"no prices for today ({ELECTRICITY_ZONE}) from elprisetjustnu.se yet")
    _el_ahead(today, today_pts, tomorrow_pts)

    days["unpublished"] = sorted(unpublished)
    _save(_el_days_file(), days)
    for f in glob.glob(os.path.join(_el_base(), "elpris", f"{ELECTRICITY_ZONE}-*.json")):
        try:
            d = datetime.date.fromisoformat(os.path.basename(f)[len(ELECTRICITY_ZONE) + 1:-5])
        except ValueError:
            continue
        if d < today - datetime.timedelta(days=ELPRIS_KEEP_RAW):
            os.remove(f)
    status = {"zone": ELECTRICITY_ZONE, "time": int(now), "now": price_at(today_pts, now),
              "today": dict(summarize_day(today_pts), day=today.isoformat()),
              "tomorrow": dict(summarize_day(tomorrow_pts), day=tomorrow.isoformat()) if tomorrow_pts else None,
              "records": _el_records(days, today), "behind_days": max(0, behind)}
    _save(_el_status_file(), status)
    return status


def _el_records(days, today):
    def best(items):
        items = [(d, v) for d, v in items if isinstance(v, dict) and "low" in v]
        if not items:
            return None
        low = min(items, key=lambda x: (x[1]["low"][1], x[1]["low"][0]))[1]["low"]
        high = min(items, key=lambda x: (-x[1]["high"][1], x[1]["high"][0]))[1]["high"]
        return {"cheapest": low, "dearest": high}
    past = [(d, v) for d, v in days["days"].items() if d <= today.isoformat()]
    year = [(d, v) for d, v in past if d.startswith(str(today.year))]
    return {"year": best(year), "all": best(past), "from": min((d for d, _ in past), default=None)}


def _el_ahead(today, today_pts, tomorrow_pts):
    """Rebuild electricity-ahead.rrd: today's and tomorrow's prices, in
    15-minute steps, for the graph of what's coming."""
    pts = (today_pts or []) + (tomorrow_pts or [])
    start = _el_midnight(today)
    end = max(e for _, e, _ in pts)
    path = _el_ahead_rrd()
    tmp = path + ".new"
    with contextlib.suppress(FileNotFoundError):
        os.remove(tmp)
    rrdtool("create", tmp, "--start", start - 900, "--step", 900,
            "DS:price:GAUGE:1800:-100000:100000", "RRA:AVERAGE:0.5:1:300")
    vals = []
    for t in range(start + 900, end + 1, 900):
        p = price_at(pts, t - 900)
        vals.append(f"{t}:{'U' if p is None else p}")
    for i in range(0, len(vals), 500):
        rrdtool("update", tmp, "--", *vals[i:i + 500])
    os.replace(tmp, path)
    _forget_info(path)


def draw_electricity_ahead():
    st = _load(_el_status_file(), {})
    if not isinstance(st, dict) or not st.get("today") or not os.path.exists(_el_ahead_rrd()):
        return
    today = datetime.date.fromisoformat(st["today"]["day"])
    start = _el_midnight(today)
    end = _el_midnight(today + datetime.timedelta(days=2 if st.get("tomorrow") else 1))
    q = _el_ahead_rrd().replace(":", "\\:")
    out = os.path.join(WEB_DIR, "electricity-ahead.png")
    tmp = out + ".tmp"
    title = f"Spot price {st['zone']}, today" + (" and tomorrow" if st.get("tomorrow") else "")
    try:
        rrdtool("graph", tmp, "--imgformat", "PNG", "--start", start, "--end", end,
                "--width", GRAPH_WIDTH, "--height", GRAPH_HEIGHT, "--title", title,
                "--border", "0", "--disable-rrdtool-tag", "--font", "DEFAULT:8:DejaVu Sans Mono",
                "--vertical-label", "öre/kWh", "--x-grid", "HOUR:1:HOUR:6:HOUR:3:0:%H",
                *COLORS,
                f"DEF:p={q}:price:AVERAGE", "VDEF:pa=p,AVERAGE", "VDEF:pl=p,MINIMUM", "VDEF:ph=p,MAXIMUM",
                f"AREA:p{BLUE}50", f"LINE1.5:p{BLUE}:Spot price",
                "GPRINT:pa:Average %.1lf", "GPRINT:pl:lowest %.1lf", "GPRINT:ph:highest %.1lf öre/kWh\\n",
                f"VRULE:{int(time.time())}{RED}:Now",
                "COMMENT:Excl. VAT, energy tax and grid fees. Source\\: elprisetjustnu.se\\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)


def electricity_graph_defs(period):
    q = _el_rrd().replace(":", "\\:")
    d = [f"DEF:a={q}:price:AVERAGE", f"DEF:lo={q}:price:MIN", f"DEF:hi={q}:price:MAX",
         "VDEF:al=a,LAST", "VDEF:av=a,AVERAGE", "VDEF:mn=lo,MINIMUM", "VDEF:mx=hi,MAXIMUM",
         "COMMENT:                  Now   Average    Lowest   Highest\\n"]
    if period == "day":
        d += [f"AREA:a{BLUE}50", f"LINE1.5:a{BLUE}:Spot price "]
    else:   # the band between each interval's cheapest and dearest price
        d += [f"LINE1:hi{ORANGE}:Highest\\n:dashes", f"LINE1:lo{GREEN}:Lowest\\n:dashes",
              f"LINE2:a{BLUE}:Average    "]
    d += ["GPRINT:al:%7.1lf", "GPRINT:av:%9.1lf", "GPRINT:mn:%9.1lf", "GPRINT:mx:%9.1lf öre/kWh\\n",
          "COMMENT:Excl. VAT, energy tax and grid fees. Source\\: elprisetjustnu.se\\n"]
    return ["--vertical-label", "öre/kWh"], d


def _fmt_hour(ts, with_day=False):
    dt = datetime.datetime.fromtimestamp(ts, _sweden())
    return dt.strftime("%Y-%m-%d %H:00" if with_day else "%H:00")


def electricity_html():
    st = _load(_el_status_file(), None)
    if not isinstance(st, dict) or not st.get("today"):
        return ""

    def ore(p):
        return "?" if p is None else f"{p:.1f}"

    td, tm = st["today"], st.get("tomorrow")
    tiles = [("Now", ore(st.get("now")), "öre/kWh"),
             ("Today", ore(td["avg"]), f"cheapest {ore(td['low'][1])} at {_fmt_hour(td['low'][0])}, "
                                       f"dearest {ore(td['high'][1])} at {_fmt_hour(td['high'][0])}")]
    if tm:
        tiles.append(("Tomorrow", ore(tm["avg"]), f"cheapest {ore(tm['low'][1])} at {_fmt_hour(tm['low'][0])}, "
                                                  f"dearest {ore(tm['high'][1])} at {_fmt_hour(tm['high'][0])}"))
    else:
        tiles.append(("Tomorrow", "–", "published around 13:00"))
    out = (f'<section class="status" style="grid-template-columns: repeat({len(tiles)}, 1fr)">' + "".join(
        f'<div><b>{html.escape(v)}</b><span>{html.escape(n)}</span><small>{html.escape(note)}</small></div>'
        for n, v, note in tiles) + "</section>")
    try:
        ver = int(os.path.getmtime(os.path.join(WEB_DIR, "electricity-ahead.png")))
        out += (f'<section><h2>Today{" and tomorrow" if tm else ""}</h2>'
                f'<img src="electricity-ahead.png?v={ver}" alt="Spot price today'
                f'{" and tomorrow" if tm else ""}"></section>')
    except OSError:
        pass
    rec = st.get("records") or {}
    rows = []
    for key, label in (("year", f"This year"), ("all", "Since " + (rec.get("from") or "?"))):
        r = rec.get(key)
        if r:
            rows.append(f"<tr><td>{html.escape(label)}</td>"
                        f"<td>{ore(r['cheapest'][1])} <small>{_fmt_hour(r['cheapest'][0], True)}</small></td>"
                        f"<td>{ore(r['dearest'][1])} <small>{_fmt_hour(r['dearest'][0], True)}</small></td></tr>")
    note = ""
    if st.get("behind_days"):
        note = (f'<p class="note">Still collecting older prices: {st["behind_days"]} days left '
                f'(about {max(1, -(-st["behind_days"] // ELPRIS_FETCH_PER_RUN)) * 5} minutes). '
                "The records and the longer graphs fill in until then.</p>")
    if rows:
        out += ('<section><h2>Records <small>(hourly averages, öre/kWh)</small></h2><div class="tw"><table>'
                '<tr><th></th><th>Cheapest hour</th><th>Dearest hour</th></tr>' + "".join(rows)
                + "</table></div>" + note + "</section>")
    elif note:
        out += f"<section>{note}</section>"
    return out


def electricity_card_rows():
    st = _load(_el_status_file(), {})
    if not isinstance(st, dict) or not st.get("today"):
        return []
    td, tm = st["today"], st.get("tomorrow")
    rows = [("Now", f"{st['now']:.1f} öre/kWh" if st.get("now") is not None else "?"),
            ("Today", f"avg {td['avg']:.1f} · {td['low'][1]:.1f}–{td['high'][1]:.1f}")]
    rows.append(("Tomorrow", f"avg {tm['avg']:.1f} · {tm['low'][1]:.1f}–{tm['high'][1]:.1f}" if tm
                 else "after 13:00"))
    return [(k, html.escape(v)) for k, v in rows]



def _rrd_ds(path):
    """The data sources in an RRD, in the order they were added."""
    try:
        info = rrd_info(path)
    except Fail:
        return []
    return [ds for ds, _ in sorted(info.items(), key=lambda kv: int(kv[1].get("index", 0)))]


def active_graphs():
    """The router graphs, plus the IKEA graphs that have data."""
    graphs = [g for g in GRAPHS
              if (g[0] != "aps" or os.path.exists(_ap_rrd()))
              and (g[0] != "usage" or os.path.exists(_usage_rrd()))]
    if SERVER_PAGE:
        graphs += [g for g in SERVER_GRAPHS if os.path.exists(_server_file(g[0] + ".rrd"))]
        graphs += [g for g in machine_graphs() if g[0] != "__html__"]
        if len(_uptime_sources()) > 1:
            graphs.append(("servers-uptime", "Uptime, all servers"))
        if len(_net_sources()) > 1:
            graphs.append(("servers-net", "Network traffic, all servers"))
        if _web_sources():
            graphs.append(("servers-web", "Web requests, all sites"))
        if _firewall_sources():
            graphs.append(("servers-firewall", "Blocked packets, all servers"))
    if _shows("proxmox"):
        graphs += [(n, t) for n, t, f in PVE_GRAPHS if os.path.exists(_pve_rrd(f))]
    if ELECTRICITY_ZONE and os.path.exists(_el_rrd()):
        graphs.append(("electricity", f"Spot price {ELECTRICITY_ZONE}"))
    if _shows("ikea"):
        if os.path.exists(_ikea_rrd("on")):
            graphs.append(("ikea-on", "IKEA lights and plugs on"))
        for metric, _, title, _, _ in IKEA_METRICS:
            if os.path.exists(_ikea_rrd(metric)):
                graphs.append((f"ikea-{metric}", title))
    seen = set()   # a graph shown on two pages (the Proxmox host's) is drawn once
    return [g for g in graphs if not (g[0] in seen or seen.add(g[0]))]


# -------------------------------------------------------------- rrdtool --

def rrdtool(*args):
    try:
        # English dates and decimal points on the graphs; UTF-8 for names like "Läslampa".
        r = subprocess.run(["rrdtool", *map(str, args)], capture_output=True,
                           env=dict(os.environ, LC_ALL="C.UTF-8", LANG="C.UTF-8"),
                           text=True, timeout=120)
    except FileNotFoundError:
        raise Fail("rrdtool is not installed (apt install rrdtool)")
    if r.returncode != 0:
        raise Fail(f"rrdtool {args[0]} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout


def rrd_last(path):
    """When the RRD was last updated (unix time), or None if it does not exist."""
    if not os.path.exists(path):
        return None
    out = rrdtool("last", path).strip()
    try:
        return int(out)
    except ValueError:
        raise Fail(f"rrdtool last {os.path.basename(path)}: unexpected answer")


def rrd_info(path):
    """{data source: {"type", "max", "min"}} of an RRD (cached per run)."""
    cache = _RUN_CACHE.setdefault("info", {})
    if path not in cache:
        info = rrdtool("info", path) if os.path.exists(path) else ""
        ds = {}
        for m in re.finditer(r"^ds\[([^\]]+)\]\.(type|max|min|index) = (.*)$", info, re.M):
            ds.setdefault(m.group(1), {})[m.group(2)] = m.group(3).strip().strip('"')
        cache[path] = ds
    return cache[path]


def _forget_info(path):
    _RUN_CACHE.setdefault("info", {}).pop(path, None)


def ensure_ds(path, name, spec):
    """Add a data source to an existing RRD (rrdtool tune keeps all history)."""
    if name not in rrd_info(path):
        rrdtool("tune", path, f"DS:{name}:{spec}")
        _forget_info(path)
        log.info("added data source %s to %s", name, os.path.basename(path))


def ensure_max(path, names, maximum):
    """Give counter data sources an upper limit, so a counter that jumps (a
    reset, or a WAN port added to a sum) is stored as unknown instead of as
    an impossible spike. Changes only the limit; history is kept."""
    info = rrd_info(path)
    todo = [n for n in names if n in info and info[n].get("max", "").lower() in ("nan", "")]
    if todo:
        args = []
        for n in todo:
            args += ["--maximum", f"{n}:{maximum}"]
        rrdtool("tune", path, *args)
        _forget_info(path)
        log.info("set an upper limit on %s in %s", ", ".join(todo), os.path.basename(path))


WAN_MAX_BYTES = 1250000000      # 10 Gbit/s: anything faster is a counter jump


def _rras():
    rra = []
    for cf in ("AVERAGE", "MAX"):
        rra += [
            f"RRA:{cf}:0.5:1:600",     # 5 min for ~2 days      (day)
            f"RRA:{cf}:0.5:6:1700",    # 30 min for ~35 days    (month)
            f"RRA:{cf}:0.5:24:1200",   # 2 h for ~100 days      (quarter)
            f"RRA:{cf}:0.5:288:800",   # 1 day for ~2 years     (year)
        ]
    return rra


def _poe_ports_file():
    return os.path.join(os.path.dirname(POE_RRD_FILE), "poe-ports.rrd")


def _poe_names_file():
    return os.path.join(os.path.dirname(POE_RRD_FILE), "poe-ports.json")


def _poe_port_labels():
    """{ds: legend label} for every port stored so far, in port order."""
    try:
        with open(_poe_names_file()) as fh:
            names = json.load(fh)
    except (OSError, ValueError):
        return {}
    items = sorted(names.items(), key=lambda kv: (kv[1][0], kv[1][1]))
    multi = len({n[0] for _, n in items}) > 1
    return {ds: (f"{n[0]} " if multi else "") + n[2] for ds, n in items}


def update_dynamic_rrd(path, values, minmax="0:U", dstype="GAUGE"):
    """Update an RRD with one data source per item (a PoE port, an IKEA
    device). Items seen for the first time are added with rrdtool tune;
    items missing this run are stored as unknown."""
    if not values:
        return
    if not os.path.exists(path):
        rrdtool("create", path, "--step", STEP, "--no-overwrite",
                *[f"DS:{ds}:{dstype}:{HEARTBEAT}:{minmax}" for ds in sorted(values)], *_rras())
        _forget_info(path)
    else:
        have = set(rrd_info(path))
        new = [ds for ds in sorted(values) if ds not in have]
        if new and have:
            rrdtool("tune", path, *[f"DS:{ds}:{dstype}:{HEARTBEAT}:{minmax}" for ds in new])
            log.info("added %d data source(s) to %s", len(new), os.path.basename(path))
        _forget_info(path)
    order = sorted(values)
    rrdtool("update", path, "--template", ":".join(order),
            "N:" + ":".join("U" if values[ds] is None else
                            (str(int(values[ds])) if dstype == "DERIVE" else f"{values[ds]:.2f}")
                            for ds in order))


def _merge_names(path, new):
    """Keep a JSON file of {data source: label}, updated when labels change."""
    names = {}
    try:
        with open(path) as fh:
            names = json.load(fh)
    except (OSError, ValueError):
        pass
    if any(names.get(k) != v for k, v in new.items()):
        names.update(new)
        _save(path, names)


def _ap_counter(dev):
    """A running byte total for an AP, and where it came from, or (None, None)."""
    r, t = cnt(dev.get("rx_bytes")), cnt(dev.get("tx_bytes"))
    if r is not None and t is not None:
        return r + t, "device"
    vaps = [x for x in dev.get("vap_table") or [] if isinstance(x, dict)]
    pairs = [(cnt(x.get("rx_bytes")), cnt(x.get("tx_bytes"))) for x in vaps]
    if pairs and all(a is not None and b is not None for a, b in pairs):
        return sum(a + b for a, b in pairs), "vap"
    up = dev.get("uplink") if isinstance(dev.get("uplink"), dict) else {}
    r, t = cnt(up.get("rx_bytes")), cnt(up.get("tx_bytes"))
    if r is not None and t is not None:
        return r + t, "uplink"
    return None, None


def _ap_rrd():
    return os.path.join(os.path.dirname(RRD_FILE), "aps.rrd")


def update_ap_rrd(v):
    """Store bytes per second per AP: from the change in its running total since
    the last run when there is one, otherwise the AP's own live rate."""
    if not v["aps"]:
        return
    base = os.path.dirname(RRD_FILE)
    _merge_names(os.path.join(base, "ap-names.json"), v["ap_names"])
    state_file = os.path.join(base, "aps.state")
    last = _load(state_file, {})
    if not isinstance(last, dict):
        last = {}
    stored = rrd_last(_ap_rrd()) or 0
    now = time.time()
    rates, keep = {}, {}
    for ds, (counter, source, live) in v["aps"].items():
        rate = None
        prev = last.get(ds)
        if counter is not None:
            keep[ds] = [now, counter, source]
            # A state older than the RRD's last write means the run that wrote it
            # stopped before saving its state: its counters are unknown, so use
            # the live rate rather than count that interval twice.
            if (isinstance(prev, list) and len(prev) == 3 and prev[2] == source
                    and isinstance(prev[1], (int, float)) and counter >= prev[1]
                    and prev[0] >= stored - 1 and 0 < now - prev[0] <= 3 * STEP):
                rate = (counter - prev[1]) / (now - prev[0])
        if rate is None:
            rate = live   # first run, AP restarted, or no running total at all
        rates[ds] = rate
    update_dynamic_rrd(_ap_rrd(), rates)   # GAUGE, bytes per second
    _save(state_file, keep)                # only after the RRD has the values


def update_poe_ports_rrd(v):
    if not v["poe_ports"]:
        return
    _merge_names(_poe_names_file(), {ds: list(n) for ds, n in v["poe_port_names"].items()})
    update_dynamic_rrd(_poe_ports_file(), v["poe_ports"])


def create_poe_rrd():
    rrdtool("create", POE_RRD_FILE, "--step", STEP, "--no-overwrite",
            f"DS:poe:GAUGE:{HEARTBEAT}:0:U",         # watts in use, all PoE ports
            f"DS:poe_budget:GAUGE:{HEARTBEAT}:0:U",  # the switch's PoE budget
            *_rras())


def create_flows_rrd():
    rrdtool("create", FLOWS_RRD_FILE, "--step", STEP, "--no-overwrite",
            # blocked flows per 5 minutes, by risk level
            *[f"DS:{r}:GAUGE:{HEARTBEAT}:0:U" for r in FLOW_RISKS],
            *_rras())


def update_flows_rrd(c):
    """Store a window's counts at the window's end; that time is the next
    window's start (see flows_window)."""
    if c is None:
        return
    # Scale to a 5-minute count, in case a run was late or a window was short.
    k = STEP / c["seconds"] if c["seconds"] > 0 else 1
    rrdtool("update", FLOWS_RRD_FILE,
            f"{c['end']}:" + ":".join(f"{c[r] * k:.2f}" for r in FLOW_RISKS))
    _save(_flows_state_file(), {"to": c["end"]})   # for information; the RRD is the checkpoint


def create_internet_rrd():
    rrdtool("create", INTERNET_RRD_FILE, "--step", STEP, "--no-overwrite",
            f"DS:latency:GAUGE:{HEARTBEAT}:0:U",  # ms
            f"DS:up:GAUGE:{HEARTBEAT}:0:100",     # 100 = internet up, 0 = down
            f"DS:drops:DERIVE:{HEARTBEAT}:0:U",   # UniFi's connection-drop counter
            f"DS:loss:GAUGE:{HEARTBEAT}:0:100",   # ping packet loss, %
            *_rras())


def ping(target, count=5):
    """(average ms, packet loss %) from the system's ping, or (None, None)."""
    if not target or target.startswith("-") or not HOST_RE.match(target):
        return None, None
    try:
        r = subprocess.run(["ping", "-c", str(count), "-q", "--", target] if not IS_OPENBSD else
                           ["ping", "-c", str(count), "-q", target], capture_output=True,
                           text=True, timeout=count * 2 + 10,
                           env=dict(os.environ, LC_ALL="C"))
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    loss = re.search(r"([\d.]+)% packet loss", r.stdout)
    rtt = re.search(r"= [\d.]+/([\d.]+)/", r.stdout)   # min/avg/max on Linux and OpenBSD
    loss = num(loss.group(1), lo=0, hi=100) if loss else None
    if loss is None:
        return None, None
    return (num(rtt.group(1), lo=0, hi=60000) if rtt else None), loss


def update_internet_rrd(v):
    f = _rrd_value
    ensure_ds(INTERNET_RRD_FILE, "loss", f"GAUGE:{HEARTBEAT}:0:100")   # from before ping was used
    fields = {"latency": f(v["latency"]), "up": f(v["internet_up"]),
              "drops": "U" if v["drops"] is None else str(int(v["drops"])),
              "loss": f(v.get("loss"))}
    rrdtool("update", INTERNET_RRD_FILE, "--template", ":".join(fields), "N:" + ":".join(fields.values()))


def create_apps_rrd():
    rrdtool("create", APPS_RRD_FILE, "--step", APP_BUCKET, "--no-overwrite",
            "--start", str(int(time.time()) - 2 * 3600),
            # bytes per second, averaged over each 5-minute bucket
            *[f"DS:{g[0]}:GAUGE:{2 * APP_BUCKET}:0:U" for g in APP_GROUPS],
            *_rras())


def update_apps_rrd(buckets):
    """Store buckets at their end times. --skip-past-updates makes a retry of
    buckets that were already stored (a partly finished earlier write) safe."""
    if not buckets:
        return
    rows = [f"{end}:" + ":".join(f"{groups[g[0]] / APP_BUCKET:.2f}" for g in APP_GROUPS)
            for end, groups in buckets]
    rrdtool("update", APPS_RRD_FILE, "--skip-past-updates", *rows)
    _save(_apps_state_file(), {"done": buckets[-1][0]})   # for information


def create_rrd():
    os.makedirs(os.path.dirname(RRD_FILE), exist_ok=True)
    ds = [
        f"DS:rx:DERIVE:{HEARTBEAT}:0:U",      # WAN bytes received (counter)
        f"DS:tx:DERIVE:{HEARTBEAT}:0:U",      # WAN bytes sent (counter)
        f"DS:cpu:GAUGE:{HEARTBEAT}:0:100",
        f"DS:mem_used:GAUGE:{HEARTBEAT}:0:U",
        f"DS:mem_total:GAUGE:{HEARTBEAT}:0:U",
        f"DS:wired:GAUGE:{HEARTBEAT}:0:U",
        f"DS:wireless:GAUGE:{HEARTBEAT}:0:U",
        f"DS:vpn:GAUGE:{HEARTBEAT}:0:U",
    ]
    rrdtool("create", RRD_FILE, "--step", STEP, "--no-overwrite", *ds, *_rras())


def tidy(name):
    """A name typed in an app, without spaces at the ends or doubled ones;
    "" if there is nothing left (so that `or` picks the model instead)."""
    return " ".join(str(name).split()) if name is not None else ""


def legend(text, width=24):
    """A name (device, port, disk, machine) made safe for an rrdtool legend:
    rrdtool gives ':' and '\\' a meaning there, and control characters break
    the graph, so they are replaced. Padded or cut to width."""
    t = re.sub(r"[\x00-\x1f\x7f]", " ", str(text)).replace(":", " ").replace("\\", "/")
    return f"{t[:width]:<{width}}" if width else t


def _rrd_value(x, integer=False):
    if x is None:
        return "U"
    return str(int(x)) if integer else f"{x:.2f}"


def update_rrd(v):
    """router.rrd: WAN counters, gateway CPU and memory, clients."""
    f = _rrd_value
    ensure_ds(RRD_FILE, "vpn", f"GAUGE:{HEARTBEAT}:0:U")   # router.rrd from before VPN clients
    ensure_max(RRD_FILE, ["rx", "tx"], WAN_MAX_BYTES)
    rx, tx = v["rx"], v["tx"]
    # If the set of WAN counters that make up the sum changed (a WAN port came
    # or went), the sum jumps: store this run's traffic as unknown.
    ports_file = os.path.join(os.path.dirname(RRD_FILE), "wan-ports.json")
    seen = _load(ports_file, None)
    ports = sorted(v.get("wan_ports") or [])
    if rx is not None and isinstance(seen, list) and seen != ports:
        log.info("WAN counters changed (%s -> %s); this run's WAN traffic is stored as unknown",
                 ", ".join(seen) or "none", ", ".join(ports) or "none")
        rx = tx = None
    fields = {"rx": f(rx, True), "tx": f(tx, True), "cpu": f(v["cpu"]),
              "mem_used": f(v["mem_used"], True), "mem_total": f(v["mem_total"], True),
              "wired": str(v["wired"]), "wireless": str(v["wireless"]), "vpn": str(v["vpn"])}
    rrdtool("update", RRD_FILE, "--template", ":".join(fields), "N:" + ":".join(fields.values()))
    if v["rx"] is not None:
        _save(ports_file, ports)


def update_poe_rrd(v):
    """poe.rrd (total and budget) and poe-ports.rrd (per port)."""
    rrdtool("update", POE_RRD_FILE, f"N:{_rrd_value(v['poe'])}:{_rrd_value(v['poe_budget'])}")
    update_poe_ports_rrd(v)


# ---------------------------------------------------------------- graphs --

COLORS = [
    "--color", "BACK#FFFFFF", "--color", "CANVAS#FFFFFF",
    "--color", "SHADEA#FFFFFF", "--color", "SHADEB#FFFFFF",
    "--color", "GRID#E5E7EB", "--color", "MGRID#D1D5DB",
    "--color", "FONT#374151", "--color", "AXIS#9CA3AF",
    "--color", "FRAME#FFFFFF", "--color", "ARROW#9CA3AF",
]

BLUE, ORANGE, GREEN, PURPLE, GREY = "#2563EB", "#EA580C", "#16A34A", "#9333EA", "#6B7280"
YELLOW = "#CA8A04"
RED, DARK = "#DC2626", "#111827"
PORT_COLORS = ["#2563EB", "#16A34A", "#EA580C", "#9333EA", "#0891B2",
               "#DB2777", "#CA8A04", "#4B5563"]
DISK_COLORS = PORT_COLORS + ["#DC2626", "#65A30D", "#7C3AED", "#0D9488", "#C026D3", "#92400E"]


def _speed_defs():
    """Extra lines for the bandwidth graph when the plan's speed is set: the
    limit as a dashed line, and the share of it used (average and peak)."""
    down, up = INTERNET_DOWN_MBIT or 0, INTERNET_UP_MBIT or 0
    if not (down or up):
        return []
    d = ["COMMENT:\\s"]
    if down == up:
        d.append(f"HRULE:{down * 1000000}{RED}:Your line {down}/{up} Mbit/s:dashes")
    else:
        if down:
            d.append(f"HRULE:{down * 1000000}{BLUE}:Download limit {down} Mbit/s:dashes")
        if up:
            d.append(f"HRULE:{up * 1000000}{ORANGE}:Upload limit {up} Mbit/s:dashes")
    d.append("COMMENT:\\n")
    for key, mbit, label in (("rx", down, "Download"), ("tx", up, "Upload  ")):
        if not mbit:
            continue
        d += [f"CDEF:{key}u={key}b,{mbit * 1000000},/,100,*",
              f"CDEF:{key}um={key}mb,{mbit * 1000000},/,100,*",
              f"VDEF:{key}ua={key}u,AVERAGE", f"VDEF:{key}up={key}um,MAXIMUM",
              f"COMMENT:{label} uses",
              f"GPRINT:{key}ua:%5.1lf%% of the line on average,",
              f"GPRINT:{key}up:%5.1lf%% at peak\\n"]
    return d


def _usage_defs(q, step):
    """rx and tx in bytes/s: counted where there is a count, else estimated."""
    hist = _usage_path("usage-history.rrd")
    if not os.path.exists(hist):
        return [f"DEF:rx={q}:rx:AVERAGE:step={step}", f"DEF:tx={q}:tx:AVERAGE:step={step}"]
    h = hist.replace(":", "\\:")
    return [f"DEF:crx={q}:rx:AVERAGE:step={step}", f"DEF:ctx={q}:tx:AVERAGE:step={step}",
            f"DEF:hrx={h}:rx:AVERAGE:step={step}", f"DEF:htx={h}:tx:AVERAGE:step={step}",
            "CDEF:rx=crx,UN,hrx,crx,IF", "CDEF:tx=ctx,UN,htx,ctx,IF"]


def graph_defs(name, period="day"):
    if name == "electricity":
        return electricity_graph_defs(period)
    if name.startswith("pve-"):
        return pve_graph_defs(name, period)
    if name == "servers-uptime":
        return all_uptime_defs()
    if name == "servers-net":
        return all_net_defs()
    if name == "servers-web":
        return web_defs(period)
    if name == "servers-firewall":
        return firewall_defs(period)
    if name.startswith(("server-", "m-", "h-", "hm-")):
        return server_graph_defs(name)
    r = RRD_FILE.replace(":", "\\:")
    if name == "bandwidth":
        # The axis follows the traffic; the line's limit shows when traffic gets near it.
        return ["--vertical-label", "bits per second", "--base", "1000", "--lower-limit", "0"], [
            f"DEF:rx={r}:rx:AVERAGE", f"DEF:tx={r}:tx:AVERAGE",
            f"DEF:rxm={r}:rx:MAX", f"DEF:txm={r}:tx:MAX",
            "CDEF:rxb=rx,8,*", "CDEF:txb=tx,8,*",
            "CDEF:rxmb=rxm,8,*", "CDEF:txmb=txm,8,*",
            # bytes/s divided by 1e9, summed over time by TOTAL = GB
            "CDEF:rxg=rx,1000000000,/", "CDEF:txg=tx,1000000000,/",
            "CDEF:allg=rxg,txg,ADDNAN",
            "VDEF:rxl=rxb,LAST", "VDEF:rxa=rxb,AVERAGE", "VDEF:rxp=rxmb,MAXIMUM", "VDEF:rxt=rxg,TOTAL",
            "VDEF:txl=txb,LAST", "VDEF:txa=txb,AVERAGE", "VDEF:txp=txmb,MAXIMUM", "VDEF:txt=txg,TOTAL",
            "VDEF:allt=allg,TOTAL",
            "COMMENT:            Current      Average         Peak        Total\\n",
            f"AREA:rxb{BLUE}80:Download",
            "GPRINT:rxl:%7.2lf %sb/s", "GPRINT:rxa:%7.2lf %sb/s",
            "GPRINT:rxp:%7.2lf %sb/s", "GPRINT:rxt:%8.2lf GB\\n",
            f"LINE1.5:txb{ORANGE}:Upload  ",
            "GPRINT:txl:%7.2lf %sb/s", "GPRINT:txa:%7.2lf %sb/s",
            "GPRINT:txp:%7.2lf %sb/s", "GPRINT:txt:%8.2lf GB\\n",
            "COMMENT:\\s",
            "GPRINT:allt:Total data, download + upload\\: %.2lf GB\\r",
        ] + _speed_defs()
    if name == "cpu":
        return ["--vertical-label", "percent", "--lower-limit", "0",
                "--upper-limit", "100", "--rigid"], [
            f"DEF:c={r}:cpu:AVERAGE", f"DEF:cm={r}:cpu:MAX",
            "VDEF:cl=c,LAST", "VDEF:ca=c,AVERAGE", "VDEF:cp=cm,MAXIMUM",
            "COMMENT:          Current   Average      Peak\\n",
            f"AREA:c{GREEN}80:CPU   ",
            "GPRINT:cl:%7.1lf%%", "GPRINT:ca:%7.1lf%%", "GPRINT:cp:%7.1lf%%\\n",
        ]
    if name == "memory":
        return ["--vertical-label", "bytes", "--base", "1024", "--lower-limit", "0"], [
            f"DEF:u={r}:mem_used:AVERAGE", f"DEF:um={r}:mem_used:MAX",
            f"DEF:t={r}:mem_total:AVERAGE",
            "CDEF:pct=u,t,/,100,*",
            "VDEF:ul=u,LAST", "VDEF:ua=u,AVERAGE", "VDEF:up=um,MAXIMUM",
            "VDEF:tl=t,LAST", "VDEF:pl=pct,LAST",
            "COMMENT:           Current      Average         Peak\\n",
            f"AREA:u{PURPLE}80:Used  ",
            "GPRINT:ul:%7.1lf %sB", "GPRINT:ua:%7.1lf %sB", "GPRINT:up:%7.1lf %sB",
            "GPRINT:pl:   (%.1lf%% now)\\n",
            f"LINE1.5:t{GREY}:Total ",
            "GPRINT:tl:%7.1lf %sB\\n",
        ]
    if name == "clients":
        return ["--vertical-label", "clients", "--lower-limit", "0", "--units-exponent", "0"], [
            f"DEF:w={r}:wired:AVERAGE", f"DEF:wm={r}:wired:MAX",
            f"DEF:l={r}:wireless:AVERAGE", f"DEF:lm={r}:wireless:MAX",
            "CDEF:all=w,l,ADDNAN", "CDEF:allm=wm,lm,ADDNAN",
            "VDEF:wl=w,LAST", "VDEF:wa=w,AVERAGE", "VDEF:wp=wm,MAXIMUM",
            "VDEF:ll=l,LAST", "VDEF:la=l,AVERAGE", "VDEF:lp=lm,MAXIMUM",
            "VDEF:al=all,LAST", "VDEF:aa=all,AVERAGE", "VDEF:ap=allm,MAXIMUM",
            "COMMENT:             Current   Average      Peak\\n",
            f"AREA:w{BLUE}B0:Wired    ",
            "GPRINT:wl:%7.0lf", "GPRINT:wa:%9.1lf", "GPRINT:wp:%9.0lf\\n",
            f"AREA:l{GREEN}B0:Wireless :STACK",
            "GPRINT:ll:%7.0lf", "GPRINT:la:%9.1lf", "GPRINT:lp:%9.0lf\\n",
        ] + ([
            f"DEF:v={r}:vpn:AVERAGE", f"DEF:vm={r}:vpn:MAX",
            "VDEF:vl=v,LAST", "VDEF:va=v,AVERAGE", "VDEF:vp=vm,MAXIMUM",
            f"AREA:v{PURPLE}B0:VPN      :STACK",
            "GPRINT:vl:%7.0lf", "GPRINT:va:%9.1lf", "GPRINT:vp:%9.0lf\\n",
            "CDEF:allv=all,v,ADDNAN", "CDEF:allvm=allm,vm,ADDNAN",
            "VDEF:avl=allv,LAST", "VDEF:ava=allv,AVERAGE", "VDEF:avp=allvm,MAXIMUM",
            "COMMENT:All       ",
            "GPRINT:avl:%7.0lf", "GPRINT:ava:%9.1lf", "GPRINT:avp:%9.0lf\\n",
        ] if "vpn" in _rrd_ds(RRD_FILE) else [
            "COMMENT:All       ",
            "GPRINT:al:%7.0lf", "GPRINT:aa:%9.1lf", "GPRINT:ap:%9.0lf\\n",
        ])
    if name == "flows":
        q = FLOWS_RRD_FILE.replace(":", "\\:")
        lines = ["--vertical-label", "flows per 5 min", "--lower-limit", "0", "--units-exponent", "0"], []
        d = lines[1]
        for r in FLOW_RISKS:
            d += [f"DEF:{r}={q}:{r}:AVERAGE", f"DEF:{r}m={q}:{r}:MAX",
                  # per-5-min counts / 300 = per second; TOTAL over the period = count
                  f"CDEF:{r}s={r},300,/",
                  f"VDEF:{r}l={r},LAST", f"VDEF:{r}a={r},AVERAGE",
                  f"VDEF:{r}p={r}m,MAXIMUM", f"VDEF:{r}t={r}s,TOTAL"]
        d += ["CDEF:all=low,medium,ADDNAN,high,ADDNAN", "CDEF:alls=all,300,/",
              "VDEF:alll=all,LAST", "VDEF:alla=all,AVERAGE", "VDEF:allt=alls,TOTAL",
              "COMMENT:             Current   Average      Peak     Total\\n"]
        style = {"low": (GREEN, "Low     "), "medium": (ORANGE, "Medium  "), "high": (RED, "High    ")}
        for i, r in enumerate(FLOW_RISKS):
            col, label = style[r]
            d += [f"AREA:{r}{col}B0:{label}" + (":STACK" if i else ""),
                  f"GPRINT:{r}l:%7.0lf", f"GPRINT:{r}a:%9.1lf",
                  f"GPRINT:{r}p:%9.0lf", f"GPRINT:{r}t:%9.0lf\\n"]
        d += [f"LINE1.5:all{DARK}:Total   ",
              "GPRINT:alll:%7.0lf", "GPRINT:alla:%9.1lf",
              "COMMENT:         ", "GPRINT:allt:%9.0lf\\n"]
        return lines
    if name == "usage":
        q = _usage_rrd().replace(":", "\\:")
        hist = _usage_path("usage-history.rrd")
        step = 3600 if period == "day" else 86400
        per = "hour" if step == 3600 else "day"
        return ["--vertical-label", f"GB per {per}", "--lower-limit", "0", "--step", str(step),
                "--units-exponent", "0"], [
            *_usage_defs(q, step),
            f"CDEF:rxb=rx,{step},*,1000000000,/", f"CDEF:txb=tx,{step},*,1000000000,/",
            "CDEF:rxs=rx,1000000000,/", "CDEF:txs=tx,1000000000,/", "CDEF:alls=rxs,txs,ADDNAN",
            "VDEF:rxt=rxs,TOTAL", "VDEF:txt=txs,TOTAL", "VDEF:allt=alls,TOTAL",
            "VDEF:rxa=rxb,AVERAGE", "VDEF:txa=txb,AVERAGE",
            "VDEF:rxm=rxb,MAXIMUM", "VDEF:txm=txb,MAXIMUM",
            f"COMMENT:               Total     Per {per}   Largest {per}\\n",
            f"AREA:rxb{BLUE}C0:Download",
            "GPRINT:rxt:%8.1lf GB", "GPRINT:rxa:%8.2lf GB", "GPRINT:rxm:%8.2lf GB\\n",
            f"AREA:txb{ORANGE}C0:Upload  :STACK",
            "GPRINT:txt:%8.1lf GB", "GPRINT:txa:%8.2lf GB", "GPRINT:txm:%8.2lf GB\\n",
            "COMMENT:\\s",
            "GPRINT:allt:Total for the period\\: %.1lf GB\\r",
        ]
    if name == "aps":
        q = _ap_rrd().replace(":", "\\:")
        try:
            with open(os.path.join(os.path.dirname(RRD_FILE), "ap-names.json")) as fh:
                labels = json.load(fh)
        except (OSError, ValueError):
            labels = {}
        sources = _rrd_ds(_ap_rrd())
        d = ["COMMENT:                          Current      Average         Peak        Total\\n"]
        for i, ds in enumerate(sources):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            label = legend(labels.get(ds, ds), 0)[:24]
            d += [f"DEF:{ds}={q}:{ds}:AVERAGE", f"DEF:{ds}x={q}:{ds}:MAX",
                  f"CDEF:{ds}b={ds},8,*", f"CDEF:{ds}xb={ds}x,8,*",
                  f"CDEF:{ds}g={ds},1000000000,/",
                  f"VDEF:{ds}l={ds}b,LAST", f"VDEF:{ds}a={ds}b,AVERAGE",
                  f"VDEF:{ds}p={ds}xb,MAXIMUM", f"VDEF:{ds}t={ds}g,TOTAL",
                  f"AREA:{ds}b{col}C0:{label:<24}" + (":STACK" if i else ""),
                  f"GPRINT:{ds}l:%7.2lf %sb/s", f"GPRINT:{ds}a:%7.2lf %sb/s",
                  f"GPRINT:{ds}p:%7.2lf %sb/s", f"GPRINT:{ds}t:%8.2lf GB\\n"]
        if not sources:
            d.append("COMMENT:No access point data yet\\n")
        return ["--vertical-label", "bits per second", "--base", "1000", "--lower-limit", "0"], d
    if name == "ikea-on":
        q = _ikea_rrd("on").replace(":", "\\:")
        return ["--vertical-label", "devices on", "--lower-limit", "0", "--units-exponent", "0"], [
            f"DEF:l={q}:lights:AVERAGE", f"DEF:lm={q}:lights:MAX",
            f"DEF:p={q}:plugs:AVERAGE", f"DEF:pm={q}:plugs:MAX",
            "VDEF:ll=l,LAST", "VDEF:la=l,AVERAGE", "VDEF:lp=lm,MAXIMUM",
            "VDEF:pl=p,LAST", "VDEF:pa=p,AVERAGE", "VDEF:pp=pm,MAXIMUM",
            "COMMENT:             Current   Average      Peak\\n",
            f"AREA:l{YELLOW}C0:Lights   ",
            "GPRINT:ll:%7.0lf", "GPRINT:la:%9.1lf", "GPRINT:lp:%9.0lf\\n",
            f"AREA:p{BLUE}C0:Plugs    :STACK",
            "GPRINT:pl:%7.0lf", "GPRINT:pa:%9.1lf", "GPRINT:pp:%9.0lf\\n",
        ]
    if name.startswith("ikea-"):
        metric = name[5:]
        _, _, title, unit, _ = next(m for m in IKEA_METRICS if m[0] == metric)
        path = _ikea_rrd(metric)
        q = path.replace(":", "\\:")
        labels = _ikea_labels()
        u = unit.replace("%", "%%")
        fmt = "%7.0lf" if metric in ("co2", "voc") else "%7.1lf"
        d = ["COMMENT:                          Current   Average       Min       Max\\n"
             if metric != "power" else
             "COMMENT:                          Current   Average      Peak    Energy\\n"]
        sources = _rrd_ds(path)
        for i, ds in enumerate(sources):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            label = legend(labels.get(ds, ds), 0)[:24]
            d += [f"DEF:{ds}={q}:{ds}:AVERAGE", f"DEF:{ds}x={q}:{ds}:MAX",
                  f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}a={ds},AVERAGE",
                  f"VDEF:{ds}n={ds},MINIMUM", f"VDEF:{ds}p={ds}x,MAXIMUM"]
            if metric == "power":
                d += [f"CDEF:{ds}k={ds},3600000,/", f"VDEF:{ds}e={ds}k,TOTAL",
                      f"AREA:{ds}{col}C0:{label:<24}" + (":STACK" if i else ""),
                      f"GPRINT:{ds}l:{fmt} {u}", f"GPRINT:{ds}a:{fmt} {u}",
                      f"GPRINT:{ds}p:{fmt} {u}", f"GPRINT:{ds}e:%6.2lf kWh\\n"]
            else:
                d += [f"LINE2:{ds}{col}:{label:<24}",
                      f"GPRINT:{ds}l:{fmt} {u}", f"GPRINT:{ds}a:{fmt} {u}",
                      f"GPRINT:{ds}n:{fmt} {u}", f"GPRINT:{ds}p:{fmt} {u}\\n"]
        if metric == "power" and sources:
            d += ["CDEF:tot=" + ",".join(sources[:1] + [f"{x},ADDNAN" for x in sources[1:]]),
                  "CDEF:totk=tot,3600000,/", "VDEF:totl=tot,LAST", "VDEF:tota=tot,AVERAGE",
                  "VDEF:tote=totk,TOTAL",
                  f"LINE1.5:tot{DARK}:{'Total':<24}",
                  f"GPRINT:totl:{fmt} {u}", f"GPRINT:tota:{fmt} {u}",
                  "COMMENT:           ", "GPRINT:tote:%6.2lf kWh\\n"]
        opts = ["--vertical-label", unit or title, "--units-exponent", "0"]
        if metric == "humidity":
            opts += ["--lower-limit", "0", "--upper-limit", "100", "--rigid"]
        elif metric != "temperature":
            opts += ["--lower-limit", "0"]
        return opts, d
    if name == "latency":
        q = INTERNET_RRD_FILE.replace(":", "\\:")
        target = f"ping to {PING_TARGET}" if PING_TARGET else "as UniFi measures it"
        d = [
            f"DEF:l={q}:latency:AVERAGE", f"DEF:lm={q}:latency:MAX",
            "VDEF:ll=l,LAST", "VDEF:la=l,AVERAGE", "VDEF:lp=lm,MAXIMUM",
            "COMMENT:             Current   Average      Peak\\n",
            f"LINE1.5:l{BLUE}:Latency  ",
            "GPRINT:ll:%6.1lf ms", "GPRINT:la:%6.1lf ms", "GPRINT:lp:%6.1lf ms\\n",
        ]
        if "loss" in _rrd_ds(INTERNET_RRD_FILE):
            d += [f"DEF:x={q}:loss:AVERAGE", f"DEF:xm={q}:loss:MAX",
                  "VDEF:xl=x,LAST", "VDEF:xa=x,AVERAGE", "VDEF:xp=xm,MAXIMUM",
                  "COMMENT:Packet loss",
                  "GPRINT:xl:%5.0lf %%  ", "GPRINT:xa:%6.1lf %%  ", "GPRINT:xp:%6.0lf %%\\n"]
        d += ["COMMENT:\\s", f"COMMENT:Measured by {target}\\r"]
        return ["--vertical-label", "milliseconds", "--lower-limit", "0", "--units-exponent", "0"], d
    if name == "availability":
        q = INTERNET_RRD_FILE.replace(":", "\\:")
        return ["--vertical-label", "percent", "--lower-limit", "0",
                "--upper-limit", "100", "--rigid"], [
            f"DEF:u={q}:up:AVERAGE", f"DEF:d={q}:drops:AVERAGE",
            "CDEF:down=u,UN,UNKN,100,u,-,IF",
            "VDEF:ua=u,AVERAGE", "VDEF:dt=d,TOTAL",
            f"AREA:u{GREEN}B0:Internet up",
            f"AREA:down{RED}D0:Down:STACK",
            "COMMENT:\\n",
            "GPRINT:ua:Availability\\: %.2lf%%",
            "GPRINT:dt:    Connection drops\\: %.0lf\\n",
        ]
    if name == "apps":
        q = APPS_RRD_FILE.replace(":", "\\:")
        d = []
        for g, _, _, _ in APP_GROUPS:
            d += [f"DEF:{g}={q}:{g}:AVERAGE",
                  f"CDEF:{g}b={g},8,*",                 # bits/s
                  f"CDEF:{g}g={g},1000000000,/",        # GB/s; TOTAL = GB
                  f"VDEF:{g}a={g}b,AVERAGE", f"VDEF:{g}t={g}g,TOTAL"]
        d.append("COMMENT:                       Average        Total\\n")
        for i, (g, label, col, _) in enumerate(APP_GROUPS):
            d += [f"AREA:{g}b{col}C0:{label:<18}" + (":STACK" if i else ""),
                  f"GPRINT:{g}a:%7.2lf %sb/s", f"GPRINT:{g}t:%8.2lf GB\\n"]
        d += ["COMMENT:\\s",
              "COMMENT:All traffic the gateway identifies, also between your own networks,\\l",
              "COMMENT:so it can be more than what goes over the internet line.\\l"]
        return ["--vertical-label", "bits per second", "--base", "1000", "--lower-limit", "0"], d
    if name == "poe":
        q = POE_RRD_FILE.replace(":", "\\:")
        pq = _poe_ports_file().replace(":", "\\:")
        labels = _poe_port_labels() if os.path.exists(_poe_ports_file()) else {}
        d = [
            f"DEF:p={q}:poe:AVERAGE", f"DEF:pm={q}:poe:MAX",
            f"DEF:b={q}:poe_budget:AVERAGE",
            # watts / 1000 = kW; summed over seconds by TOTAL = kWs; / 3600 = kWh
            "CDEF:pk=p,3600000,/",
            "VDEF:pl=p,LAST", "VDEF:pa=p,AVERAGE", "VDEF:pp=pm,MAXIMUM",
            "VDEF:pe=pk,TOTAL", "VDEF:bl=b,LAST",
            "COMMENT:                          Current   Average      Peak\\n",
        ]
        for i, (ds, label) in enumerate(labels.items()):
            col = PORT_COLORS[i % len(PORT_COLORS)]
            label = legend(label, 0)[:24]
            d += [f"DEF:{ds}={pq}:{ds}:AVERAGE", f"DEF:{ds}m={pq}:{ds}:MAX",
                  f"VDEF:{ds}l={ds},LAST", f"VDEF:{ds}a={ds},AVERAGE", f"VDEF:{ds}p={ds}m,MAXIMUM",
                  f"AREA:{ds}{col}C0:{label:<24}" + (":STACK" if i else ""),
                  f"GPRINT:{ds}l:%7.1lf W", f"GPRINT:{ds}a:%7.1lf W", f"GPRINT:{ds}p:%7.1lf W\\n"]
        if labels:
            d.append(f"LINE1.5:p{DARK}:{'Total':<24}")
        else:
            d.append(f"AREA:p{YELLOW}A0:{'Total':<24}")
        d += [
            "GPRINT:pl:%7.1lf W", "GPRINT:pa:%7.1lf W", "GPRINT:pp:%7.1lf W\\n",
            f"LINE1.5:b{GREY}:{'Budget':<24}:dashes",
            "GPRINT:bl:%7.1lf W\\n",
            "COMMENT:\\s",
            "GPRINT:pe:Energy used by PoE devices\\: %.2lf kWh\\r",
        ]
        return ["--vertical-label", "watts", "--lower-limit", "0", "--units-exponent", "0"], d
    raise ValueError(name)


def _graph_prefix(name):
    """What the graph title starts with: the host for server graphs, nothing for
    IKEA graphs (their labels say IKEA or the sensor), the title otherwise."""
    if name in ("servers-uptime", "servers-net", "servers-web", "servers-firewall", "electricity"):
        return ""
    if name.startswith("pve-"):
        return "Proxmox "
    if name.startswith("server-"):
        return (_load(_server_file("server-status.json"), {}).get("host") or "Server") + " "
    if name.startswith(("m-", "hm-")):
        _, mid, m = _polled_graph(name)
        return (m.get("title") or mid) + " "
    if name.startswith("h-"):
        return ((home_machine() or {}).get("title") or "Home") + " "
    if name.startswith("ikea-"):
        return "" if "IKEA" in dict(active_graphs()).get(name, "") else "IKEA "
    return f"{TITLE} "


def draw(name, label, period, period_label, seconds):
    out = os.path.join(WEB_DIR, f"{name}-{period}.png")
    tmp = out + ".tmp"
    opts, defs = graph_defs(name, period)
    try:
        rrdtool("graph", tmp, "--imgformat", "PNG",
                "--start", f"end-{seconds}", "--end", "now",
                "--width", GRAPH_WIDTH, "--height", GRAPH_HEIGHT,
                "--title", f"{_graph_prefix(name)}{label}, last {period_label.lower()}",
                "--slope-mode", "--border", "0", "--disable-rrdtool-tag",
                "--font", "DEFAULT:8:DejaVu Sans Mono",
                *COLORS, *opts, *defs)
        # rrdtool creates the file with the caller's umask (027 under the
        # installer), which would hide it from the web server.
        os.chmod(tmp, 0o644)
        os.replace(tmp, out)
    finally:
        with contextlib.suppress(OSError):
            os.remove(tmp)            # only left over when the graph failed


def draw_due(force):
    os.makedirs(WEB_DIR, exist_ok=True)
    now = time.time()
    errors = []
    for period, plabel, seconds, every in PERIODS:
        for name, label in active_graphs():
            png = os.path.join(WEB_DIR, f"{name}-{period}.png")
            try:
                age = now - os.path.getmtime(png)
            except OSError:
                age = None
            if force or age is None or age >= every - 30:
                try:
                    draw(name, label, period, plabel, seconds)
                except Fail as e:
                    errors.append(str(e))
    if ELECTRICITY_ZONE:   # the "now" line moves, so every run
        try:
            draw_electricity_ahead()
        except Fail as e:
            errors.append(str(e))
    return errors


# ----------------------------------------------------------------- pages --

CSS = """
:root { color-scheme: light; }
body { font: 15px/1.4 system-ui, sans-serif; margin: 0; background: #F3F4F6; color: #111827; }
header { background: #111827; color: #F9FAFB; padding: 14px 20px; display: flex;
         flex-wrap: wrap; align-items: center; gap: 12px 24px; }
header h1 { font-size: 18px; margin: 0; font-weight: 600; }
nav { display: flex; flex-wrap: wrap; gap: 4px; }
nav a { color: #D1D5DB; text-decoration: none; padding: 6px 12px; border-radius: 6px; }
nav a:hover { background: #374151; color: #fff; }
nav a.on { background: #2563EB; color: #fff; }
nav.site { padding-right: 16px; margin-right: 4px; border-right: 1px solid #374151; }
nav.site a.on { background: #F9FAFB; color: #111827; }
nav.site:last-child { border-right: 0; }
@media (max-width: 600px) {
  header { padding: 12px 14px; }
  nav a { padding: 6px 10px; }
  nav.site { border-right: 0; padding-right: 0; margin-right: 0; }
  main { padding: 12px 10px; }
}
main { max-width: 920px; margin: 0 auto; padding: 16px; }
section { background: #fff; border-radius: 10px; padding: 12px; margin-bottom: 16px;
          box-shadow: 0 1px 2px rgba(0,0,0,.06); }
section h2 { font-size: 15px; margin: 2px 4px 8px; font-weight: 600; }
img { display: block; max-width: 100%; height: auto; margin: 0 auto; }
footer { color: #6B7280; font-size: 13px; text-align: center; padding: 0 16px 24px; }
.status { display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; }
.status div { display: flex; flex-direction: column; padding: 4px 8px; }
.status b { font-size: 26px; font-weight: 600; }
.status span { font-weight: 600; }
.status small { color: #6B7280; font-size: 12px; }
@media (max-width: 600px) { .status { grid-template-columns: repeat(2, 1fr) !important; } }
.tw { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: 14px; }
th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid #E5E7EB; white-space: nowrap; }
th { color: #6B7280; font-weight: 600; font-size: 12px; }
h2 small { color: #6B7280; font-weight: 400; font-size: 12px; }
td.c4 { white-space: normal; }
.nw { white-space: nowrap; margin-right: 8px; display: inline-block; }
@media (max-width: 600px) { .c2 { display: none; } th, td { padding: 6px 4px; } }
.note { color: #6B7280; font-size: 12px; margin: 8px 4px 0; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 16px; }
.card { display: block; background: #fff; border-radius: 10px; padding: 14px 16px 10px;
        box-shadow: 0 1px 2px rgba(0,0,0,.06); color: inherit; text-decoration: none; }
.card:hover { box-shadow: 0 2px 8px rgba(0,0,0,.12); }
.card h2 { font-size: 17px; margin: 0 0 8px; display: flex; align-items: center; gap: 8px; }
.card h2 span { margin-left: auto; color: #9CA3AF; font-size: 22px; font-weight: 400; }
.card table { font-size: 14px; }
.card th { color: #6B7280; font-weight: 500; font-size: 13px; padding: 5px 12px 5px 0;
           white-space: nowrap; vertical-align: top; }
.card td { padding: 5px 0; white-space: normal; border-bottom: 1px solid #F3F4F6; }
.card th { border-bottom: 1px solid #F3F4F6; }
.card small { color: #6B7280; }
.dot { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }
.dot.ok { background: #16A34A; } .dot.bad { background: #DC2626; }
h2.machine { font-size: 20px; margin: 28px 4px 12px; scroll-margin-top: 12px; }
.jump { margin: 0 4px 8px; display: flex; flex-wrap: wrap; gap: 6px; }
.jump a { background: #fff; color: #111827; text-decoration: none; padding: 4px 10px;
          border-radius: 999px; font-size: 13px; box-shadow: 0 1px 2px rgba(0,0,0,.08); }
h2.machine:first-child { margin-top: 4px; }
h2.machine small { color: #6B7280; font-weight: 400; font-size: 13px; }
.on { color: #16A34A; font-weight: 600; }
.bad { color: #DC2626; font-weight: 600; }
"""


def fmt_uptime(sec):
    if sec is None:
        return None
    sec = int(sec)
    d, sec = divmod(sec, 86400)
    h, sec = divmod(sec, 3600)
    m = sec // 60
    return f"{d}d {h}h {m}m" if d else f"{h}h {m}m"


DEVICE_KINDS = {"ugw": "gateway", "udm": "gateway", "uxg": "gateway",
                "usw": "switch", "uap": "access point"}
PLURAL = {"switch": "switches"}


def _status_file():
    return os.path.join(os.path.dirname(RRD_FILE), "status.json")


def save_status(v):
    _save(_status_file(), {k: v[k] for k in ("devices", "ports_total", "ports_used")})


def status_html():
    try:
        with open(_status_file()) as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return ""
    devs = st.get("devices") or {}
    n = sum(devs.values())
    order = ["gateway", "switch", "access point", "other"]
    parts = [f"{devs[k]} {PLURAL.get(k, k + 's') if devs[k] != 1 else k}"
             for k in order if devs.get(k)]
    total, used = st.get("ports_total", 0), st.get("ports_used", 0)
    tiles = [("Devices", n, ", ".join(parts)),
             ("Ports", total, "on all devices"),
             ("Used", used, "link up"),
             ("Free", total - used, "no link")]
    return '<section class="status">' + "".join(
        f'<div><b>{html.escape(str(val))}</b><span>{html.escape(name)}</span>'
        f'<small>{html.escape(note)}</small></div>'
        for name, val, note in tiles) + "</section>"


def ikea_html():
    if not _shows("ikea"):
        return ""
    try:
        with open(os.path.join(_ikea_dir(), "ikea-status.json")) as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return ""
    rows = []
    for d in st.get("devices") or []:
        if not d.get("reachable"):
            state = '<span class="bad">Offline</span>'
        elif d.get("on") is True:
            state = '<span class="on">On</span>'
        elif d.get("on") is False:
            state = "Off"
        else:
            state = ""
        bat = d.get("battery")
        bat = "" if bat is None else (
            f'<span class="nw bad">battery {bat:g}%</span>' if bat <= 15 else f'<span class="nw">battery {bat:g}%</span>')
        cells = (html.escape(d.get("name", "")), html.escape(d.get("room", "")),
                 html.escape(d.get("kind", "")), state,
                 " ".join([f'<span class="nw">{html.escape(r)}</span>' for r in d.get("readings") or []]
                          + ([bat] if bat else [])))
        rows.append("<tr>" + "".join(f'<td class="c{i}">{c}</td>' for i, c in enumerate(cells)) + "</tr>")
    when = datetime.datetime.fromtimestamp(st.get("time", 0)).strftime("%H:%M")
    return ('<section><h2>IKEA devices <small>at ' + when + '</small></h2><div class="tw"><table>'
            '<tr><th class="c0">Device</th><th class="c1">Room</th><th class="c2">Type</th>'
            '<th class="c3">State</th><th class="c4">Reading</th></tr>' + "".join(rows) + "</table></div></section>")


def _page_name(section, period="day"):
    """index.html for the overview; network.html, network-month.html, ...,
    server.html, ..., ikea.html, ... for the sections."""
    if section == "overview":
        return "index.html"
    return f"{section}.html" if period == "day" else f"{section}-{period}.html"


# ---- overview page

def save_network_now(v, flows):
    """The latest network figures for the overview page, with the WAN speed
    worked out from the change in the WAN counters since the last run."""
    path = os.path.join(os.path.dirname(RRD_FILE), "network-now.json")
    old = _load(path, {})
    now = time.time()
    speed = [None, None]
    if v.get("rx") is not None and old.get("rx") is not None and 0 < now - old.get("t", 0) <= 3 * STEP:
        dt = now - old["t"]
        if v["rx"] >= old["rx"] and v["tx"] >= old["tx"]:
            speed = [(v["rx"] - old["rx"]) * 8 / dt, (v["tx"] - old["tx"]) * 8 / dt]
    keep = ("rx", "tx", "cpu", "mem_used", "mem_total", "wired", "wireless", "vpn", "uptime",
            "gateways", "poe", "poe_budget", "latency", "loss", "internet_up")
    data = {k: v.get(k) for k in keep}
    data.update(t=now, speed=speed, flows=flows,
                aps=sorted(v.get("ap_names", {}).values()))
    _save(path, data)


def _fmt_bits(b):
    if b is None:
        return "?"
    for unit, div in (("Gbit/s", 1e9), ("Mbit/s", 1e6), ("kbit/s", 1e3)):
        if b >= div:
            return f"{b / div:.1f} {unit}"
    return f"{b:.0f} bit/s"


def _card(title, href, rows, badge=""):
    """rows: [(label, value)], both already HTML (callers escape names)."""
    body = "".join(f"<tr><th>{k}</th><td>{val}</td></tr>" for k, val in rows if val)
    return (f'<a class="card" href="{href}"><h2>{html.escape(title)}{badge}<span>&rsaquo;</span></h2>'
            f"<table>{body}</table></a>")


def overview_html(sections):
    e = html.escape
    cards = []
    have = {s_[0] for s_ in sections}
    base = os.path.dirname(RRD_FILE)

    # Network
    n = _load(os.path.join(base, "network-now.json"), {})
    st = _load(os.path.join(base, "status.json"), {})
    u = usage_totals()
    rows = []
    up = n.get("internet_up")
    badge = ('<i class="dot ok"></i>' if up == 100 else '<i class="dot bad"></i>' if up == 0 else "")
    inet = {100: "Up", 0: '<b class="bad">Down</b>'}.get(up, "?")
    if n.get("latency") is not None:
        inet += f" · {n['latency']:.0f} ms"
    if n.get("loss"):
        inet += f' · <span class="bad">{n["loss"]:g}% loss</span>'
    rows.append(("Internet", inet))
    sp = n.get("speed") or [None, None]
    if sp[0] is not None:
        rows.append(("Speed now", f"&darr; {_fmt_bits(sp[0])} &nbsp; &uarr; {_fmt_bits(sp[1])}"))
    if u:
        rows.append(("Data used", f"{fmt_bytes(sum(u['today'][:2]))} today · "
                                  f"{'~' if u['this_month'][2] else ''}{fmt_bytes(sum(u['this_month'][:2]))} "
                                  f"in {e(u['month'])}"))
    if n:
        c = (n.get("wired") or 0) + (n.get("wireless") or 0) + (n.get("vpn") or 0)
        rows.append(("Clients", f"{c} <small>({n.get('wired') or 0} wired, {n.get('wireless') or 0} "
                                f"wireless, {n.get('vpn') or 0} VPN)</small>"))
        g = []
        if n.get("cpu") is not None:
            g.append(f"CPU {n['cpu']:.0f}%")
        if n.get("mem_used") and n.get("mem_total"):
            g.append(f"memory {n['mem_used'] / n['mem_total'] * 100:.0f}%")
        if n.get("uptime"):
            g.append(f"up {fmt_uptime(n['uptime'])}")
        rows.append(("Gateway", " · ".join(g)))
    if st.get("ports_total"):
        rows.append(("Devices", f"{sum((st.get('devices') or {}).values())} · ports "
                                f"{st['ports_used']} of {st['ports_total']} in use"))
    if n.get("poe") is not None:
        rows.append(("PoE", f"{n['poe']:.1f} W" + (f" of {n['poe_budget']:.0f} W" if n.get("poe_budget") else "")))
    f = n.get("flows")
    if f:
        rows.append(("Blocked", f"{f.get('total', 0)} flows in 5 min"
                                + (f' · <span class="bad">{f["high"]} high risk</span>' if f.get("high") else "")))
    cards.append(_card("Network", _page_name("network"), rows, badge))

    # Servers
    if "server" in have:
        rows = []
        sv = _load(_server_file("server-status.json"), {})
        if sv:
            used, total = sv.get("mem") or (None, None)
            hot = max((sv.get("temps") or {}).values(), default=None)
            bits = [f"up {fmt_uptime(sv.get('uptime'))}",
                    f"CPU {sv['cpu']:.0f}%" if sv.get("cpu") is not None else "",
                    f"mem {used / total * 100:.0f}%" if used and total else "",
                    disk_bit(sv.get("disks")),
                    f"{hot:.0f}°C" if hot is not None else ""]
            rows.append(('<i class="dot ok"></i>' + e(sv.get("host") or "This server"),
                         " · ".join(b for b in bits if b)))
        hm = home_machine()
        for mid, m in ([("home", hm)] if hm else []) + [(mid, m) for _, _, mid, m in polled_machines()]:
            if not m.get("online"):
                rows.append(('<i class="dot bad"></i>' + e(m.get("title") or mid),
                             '<span class="bad">Offline</span>'))
                continue
            used, total = m.get("mem") or (None, None)
            bits = [f"up {fmt_uptime(m.get('uptime'))}" if m.get("uptime") else "",
                    f"CPU {m['cpu']:.0f}%" if m.get("cpu") is not None else "",
                    f"mem {used / total * 100:.0f}%" if used and total else "",
                    disk_bit(m.get("disks"))]
            rows.append(('<i class="dot ok"></i>' + e(m.get("title") or mid), " · ".join(b for b in bits if b)))
        cards.append(_card("Servers", _page_name("server"), rows))

    # Proxmox
    if "proxmox" in have:
        cards.append(_card("Proxmox", _page_name("proxmox"), proxmox_card_rows()))

    # Electricity
    if "electricity" in have:
        cards.append(_card(f"Electricity {ELECTRICITY_ZONE}", _page_name("electricity"), electricity_card_rows()))

    # IKEA
    if "ikea" in have:
        ik = _load(os.path.join(_ikea_dir(), "ikea-status.json"), {})
        devs = ik.get("devices") or []
        lights = [d for d in devs if d.get("kind") == "light"]
        plugs = [d for d in devs if d.get("kind") == "plug"]
        rows = []
        if lights:
            rows.append(("Lights on", f"{sum(1 for d in lights if d.get('on') and d.get('reachable'))} of {len(lights)}"))
        if plugs:
            rows.append(("Plugs on", f"{sum(1 for d in plugs if d.get('on') and d.get('reachable'))} of {len(plugs)}"))
        watts = [r for d in devs for r in d.get("readings") or [] if r.endswith(" W")]
        if watts:
            rows.append(("Power now", f"{sum(float(r[:-2]) for r in watts):.1f} W"))
        for d in devs:
            if d.get("kind") == "sensor" and d.get("readings"):
                rows.append((e(d.get("name", "Sensor")), e(" · ".join(d["readings"]))))
        low = [d.get("name", "?") for d in devs if d.get("battery") is not None and d["battery"] <= 15]
        if low:
            rows.append(("Low battery", '<span class="bad">' + e(", ".join(low)) + "</span>"))
        off = [d.get("name", "?") for d in devs if not d.get("reachable")]
        if off:
            rows.append(("Offline", '<span class="bad">' + e(", ".join(off)) + "</span>"))
        cards.append(_card("IKEA", _page_name("ikea"), rows))
    return '<div class="cards">' + "".join(cards) + "</div>"


# -------------------------------------------- numbers for a public page --

def public_network(now):
    """The network's part of public_status(): None while the numbers are old.
    Left out on purpose: clients, devices, ports, blocked flows and the
    current speed. Data used is in whole GB, or the speed could be worked out
    from its changes."""
    base = os.path.dirname(RRD_FILE)
    n = _load(os.path.join(base, "network-now.json"), None)
    if not isinstance(n, dict) or not 0 <= now - (num(n.get("t")) or 0) <= 4 * STEP:
        return None

    def whole(v):
        return round(v) if num(v) is not None else None
    u = usage_totals()
    return {"up": {100: True, 0: False}.get(n.get("internet_up")), "latency": whole(n.get("latency")),
            "loss": num(n.get("loss")), "uptime": whole(n.get("uptime")),
            "gb_today": round(sum(u["today"][:2]) / 1e9) if u else None,
            "gb_month": round(sum(u["this_month"][:2]) / 1e9) if u else None,
            "poe": round(n["poe"], 1) if num(n.get("poe")) is not None else None,
            "poe_budget": whole(n.get("poe_budget"))}


def public_status(now=None):
    """What anyone may see: how many servers there are ("server 1", ...),
    whether each is up, for how long, and its CPU, memory and disk use, and
    public_network(). Everything is picked by name, so nothing new gets out
    by itself: no host names, clients, speeds, IKEA, addresses or versions."""
    now = time.time() if now is None else now
    sv = _load(_server_file("server-status.json"), {}) if SERVER_PAGE else {}
    hm = home_machine()
    found = ([(True, sv)] if sv else []) + ([(hm["online"], hm)] if hm else []) + [
        (m.get("online"), m) for _, _, _, m in polled_machines()]
    servers = []
    for n, (online, m) in enumerate(found, 1):
        out = {"name": f"server {n}", "online": bool(online)}
        if online:
            used, total = m.get("mem") or (None, None)
            disk = disk_summary(m.get("disks"))
            out.update(uptime=int(m["uptime"]) if num(m.get("uptime")) is not None else None,
                       cpu=round(m["cpu"]) if num(m.get("cpu")) is not None else None,
                       mem=round(used / total * 100) if used and total else None,
                       disk=round(disk[0]) if disk else None)
        servers.append(out)
    out = {"time": int(now), "servers": servers}
    if _shows_network():
        out["network"] = public_network(now)
    return out


def _shows_network():
    return os.path.exists(os.path.join(os.path.dirname(RRD_FILE), "network-now.json"))


def write_public():
    try:
        _save(PUBLIC_FILE, public_status())
    except OSError as e:
        raise Fail(f"cannot write {PUBLIC_FILE}: {e.strerror}")


def write_pages(status):
    t = html.escape(TITLE)
    graphs = active_graphs()
    has_ikea = _shows("ikea") and os.path.exists(os.path.join(_ikea_dir(), "ikea-status.json"))
    network_names = {n for n, _ in GRAPHS}   # only the network's own graphs
    sections = [("network", "Network", status_html() + usage_html(),
                 [g for g in graphs if g[0] in network_names])]
    if SERVER_PAGE and os.path.exists(_server_file("server-status.json")):
        host = html.escape(_load(_server_file("server-status.json"), {}).get("host") or "Server")
        others = machine_graphs()
        if others:   # this machine first, then the Dashboard's machines
            hm = home_machine()
            jumps = [f'<a href="#this">{host}</a>'] + (
                [f'<a href="#m-home">{html.escape(hm["title"])}</a>'] if hm else []) + [
                f'<a href="#m-{prefix}-{mid}">{html.escape(m.get("title") or mid)}</a>'
                for prefix, _, mid, m in polled_machines()]
            mine = [("__html__", f'<p class="jump">{" ".join(jumps)}</p>'
                                 f'<h2 class="machine" id="this">{host}</h2>')]
            combined = [g for g in graphs if g[0] in ("servers-uptime", "servers-net", "servers-web", "servers-firewall")]
            mine = [mine[0][:1] + (mine[0][1].split("<h2")[0],)] + combined + [
                ("__html__", '<h2' + mine[0][1].split("<h2", 1)[1])]
            sections.append(("server", "Servers", "",
                             mine + [("__html__", server_html())]
                             + [g for g in graphs if g[0].startswith("server-")] + others))
        else:
            sections.append(("server", host, server_html(), [g for g in graphs if g[0].startswith("server-")]))
    has_pve = _shows("proxmox") and os.path.exists(_pve_file("pve-status.json"))
    if has_pve:
        sections.append(("proxmox", "Proxmox", proxmox_html(), [g for g in graphs if g[0].startswith("pve-")]))
    has_el = bool(ELECTRICITY_ZONE) and os.path.exists(_el_status_file())
    if has_el:
        sections.append(("electricity", "Electricity", electricity_html(),
                         [g for g in graphs if g[0] == "electricity"]))
    if has_ikea:
        sections.append(("ikea", "IKEA", ikea_html(), [g for g in graphs if g[0].startswith("ikea-")]))
    for sec, on in (("ikea", has_ikea), ("proxmox", has_pve), ("electricity", has_el)):
        if on:
            continue
        for period, _, _, _ in PERIODS:   # turned off: remove its old pages
            try:
                os.remove(os.path.join(WEB_DIR, _page_name(sec, period)))
            except FileNotFoundError:
                pass

    def site_nav_for(current):
        return "".join(
            f'<a href="{_page_name(s_)}"{" class=on" if s_ == current else ""}>{l_}</a>'
            for s_, l_ in [("overview", "Overview")] + [(x[0], x[1]) for x in sections])

    def write(name, text):
        write_atomic(os.path.join(WEB_DIR, name), text)

    # The overview: one card per section with the latest figures.
    write("index.html", f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{STEP}">
<title>{t}</title>
<style>{CSS}</style>
</head>
<body>
<header><h1>{t}</h1><nav class="site">{site_nav_for("overview")}</nav></header>
<main>
{overview_html(sections)}
</main>
<footer>{html.escape(status.split(" · ")[0])}</footer>
</body>
</html>
""")
    # Old addresses of the network pages (before the overview) lead to the new ones.
    for period, _, _, _ in PERIODS[1:]:
        write(f"{period}.html", f'<!DOCTYPE html><meta charset="utf-8"><meta http-equiv="refresh" '
                                f'content="0; url={_page_name("network", period)}"><title>Moved</title>'
                                f'<a href="{_page_name("network", period)}">Moved here</a>')

    for sec, sec_label, top, sec_graphs in sections:
        site_nav = site_nav_for(sec)
        for period, plabel, _, _ in PERIODS:
            nav = "".join(
                f'<a href="{_page_name(sec, p)}"{" class=on" if p == period else ""}>{pl}</a>'
                for p, pl, _, _ in PERIODS)
            parts = []
            for name, label in sec_graphs:
                if name == "__html__":   # a heading or status box between graphs
                    parts.append(label)
                    continue
                png = f"{name}-{period}.png"
                try:
                    ver = int(os.path.getmtime(os.path.join(WEB_DIR, png)))
                except OSError:
                    ver = 0
                parts.append(
                    f'<section><h2>{label}</h2>'
                    f'<img src="{png}?v={ver}" alt="{label}, last {plabel.lower()}"></section>')
            if not parts and sec == "proxmox":
                parts.append("<section><p class=note>Graphs appear after the next run.</p></section>")
            if not parts and sec == "ikea":
                parts.append("<section><p class=note>Graphs appear after a few runs, "
                             "for the devices that report values (power, sensors).</p></section>")
            title = f"{t} {sec_label}: {plabel}" if sec != "network" else f"{t}: {plabel}"
            page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{STEP}">
<title>{title}</title>
<style>{CSS}</style>
</head>
<body>
<header><h1>{t}</h1>{f'<nav class="site">{site_nav}</nav>' if site_nav else ""}<nav>{nav}</nav></header>
<main>
{top}
{chr(10).join(parts)}
</main>
<footer>{html.escape(status if sec == "network" else status.split(" · ")[0])}</footer>
</body>
</html>
"""
            write_atomic(os.path.join(WEB_DIR, _page_name(sec, period)), page)


# ------------------------------------------------------- health and logs --
# unifi-rrd.log (next to the RRDs, rotated at 1 MB, 3 kept) has every event.
# health.json has, per part of the run, when it last worked and last failed.
# Cron mail (stderr) only gets a line when a part starts failing or works
# again, not the same error every 5 minutes.

def _data_dir():
    return _own_dir()


def setup_logging():
    log.setLevel(logging.INFO)
    try:
        h = logging.handlers.RotatingFileHandler(os.path.join(_data_dir(), "unifi-rrd.log"),
                                                 maxBytes=1 << 20, backupCount=3)
    except OSError as e:
        print(f"unifi-rrd: cannot write the log: {e}", file=sys.stderr)
        return
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(h)


class Health:
    """Per part of the run: last success, last failure, the error, and since when."""

    def __init__(self):
        self.path = os.path.join(_data_dir(), "health.json")
        h = _load(self.path, {})
        self.h = h if isinstance(h, dict) else {}
        self.changes = []
        self.now = int(time.time())
        self.seen = set()

    def ok(self, part):
        self.seen.add(part)
        rec = self.h.setdefault(part, {})
        if rec.get("failing"):
            self.changes.append(f"{part}: working again")
            log.info("%s: working again", part)
        rec.update(last_ok=self.now, failing=False)

    def fail(self, part, error):
        error = str(error)
        if error.lower().startswith(part.lower() + ": "):   # "flows: flows: ..." -> "flows: ..."
            error = error[len(part) + 2:]
        error = error[:500]
        self.seen.add(part)
        rec = self.h.setdefault(part, {})
        if not rec.get("failing") or rec.get("error") != error:
            self.changes.append(f"{part}: {error}")
        if not rec.get("failing"):
            rec["since"] = self.now
        rec.update(last_fail=self.now, failing=True, error=error)
        log.error("%s: %s", part, error)

    def failing(self):
        return sorted(p for p, r in self.h.items() if isinstance(r, dict) and r.get("failing") and p != "run")

    def save(self, prune=False):
        if prune:   # parts that no longer run (turned off, or replaced) drop out
            for part in [p for p in self.h if p != "run" and p not in self.seen]:
                del self.h[part]
        self.h["run"] = {"last": self.now, "failing": self.failing()}
        try:
            _save(self.path, self.h)
        except OSError as e:
            log.error("cannot save health.json: %s", e)


def step(health, part, fn, *args):
    """Run one part of the run; record it as working or failing. A failure in
    one part (even an unexpected one, like odd API data) never stops the rest."""
    try:
        result = fn(*args)
    except Fail as e:
        health.fail(part, e)
        return None
    except Exception as e:   # a bug or an answer nobody expected: log it in full
        log.exception("%s: unexpected error", part)
        health.fail(part, f"internal error: {type(e).__name__}: {e}")
        return None
    health.ok(part)
    return result


def _age(ts):
    m = int((time.time() - ts) // 60)
    return f"{m} min ago" if m < 120 else f"{m // 60} h ago" if m < 2880 else f"{m // 1440} days ago"


def health_report():
    """--health: is the whole pipeline working? Prints a report (no secrets)
    and returns 0 (all fine), 1 (warnings) or 2 (something is broken)."""
    problems, warnings, lines = [], [], []
    h = _load(os.path.join(_data_dir(), "health.json"), {})
    run = h.get("run") if isinstance(h, dict) else None
    if not run:
        problems.append("no run has finished yet (is the cron job installed?)")
    else:
        lines.append(f"last run: {_age(run['last'])}")
        if time.time() - run["last"] > 3 * STEP:
            problems.append(f"the last run was {_age(run['last'])}; the cron job may not be running")
    for part, rec in sorted((h or {}).items()):
        if part == "run" or not isinstance(rec, dict):
            continue
        if rec.get("failing"):
            problems.append(f"{part}: failing since {_age(rec.get('since', rec.get('last_fail', 0)))}: "
                            f"{rec.get('error')}")
        else:
            lines.append(f"{part}: ok ({_age(rec['last_ok'])})" if rec.get("last_ok") else f"{part}: ok")
    checks = [(RRD_FILE, 3 * STEP), (INTERNET_RRD_FILE, 3 * STEP), (POE_RRD_FILE, 3 * STEP),
              (FLOWS_RRD_FILE, 4 * STEP), (APPS_RRD_FILE, 5 * STEP), (_usage_rrd(), 3 * 3600)]
    if _shows("proxmox"):
        checks.append((_pve_rrd("guests"), 3 * STEP))
    el = _load(_el_status_file(), {}) if ELECTRICITY_ZONE else {}
    if ELECTRICITY_ZONE and isinstance(el, dict) and el.get("behind_days") == 0:
        checks.append((_el_rrd(), 3 * STEP))   # not while it is still filling in history
    for path, limit in checks:
        try:
            last = rrd_last(path)
        except Fail as e:
            problems.append(str(e))
            continue
        if last is None:
            warnings.append(f"{os.path.basename(path)} does not exist yet")
        elif time.time() - last > limit:
            problems.append(f"{os.path.basename(path)} was last updated {_age(last)}"
                            + (" (is the collector at home sending?)" if ROLE == "display" else ""))
    png = os.path.join(WEB_DIR, "bandwidth-day.png")
    if ROLE == "collector":
        pass   # no graphs here; the display machine draws them
    elif not os.path.exists(png):
        warnings.append("no graphs drawn yet")
    elif time.time() - os.path.getmtime(png) > 3 * STEP:
        problems.append(f"graphs were last drawn {_age(os.path.getmtime(png))}")
    for path, what in ((API_KEY_FILE, "the API key"), (CONFIG_FILE, "the settings"),
                       (DIRIGERA_TOKEN_FILE, "the DIRIGERA token"),
                       (PROXMOX_TOKEN_FILE, "the Proxmox token")):
        try:
            mode = os.stat(path).st_mode
        except OSError:
            if path == API_KEY_FILE:
                problems.append(f"{what} ({path}) cannot be read")
            continue
        if mode & 0o004:
            warnings.append(f"{what} ({path}) is readable by every user; run: chmod o-r {path}")
        if mode & 0o002:
            problems.append(f"{what} ({path}) can be changed by every user; run: chmod o-w {path}")
    for line in lines:
        print("  " + line)
    for w in warnings:
        print("  WARNING: " + w)
    for p in problems:
        print("  PROBLEM: " + p)
    print("unifi-rrd health: " + ("broken" if problems else "warnings" if warnings else "OK"))
    return 2 if problems else 1 if warnings else 0


# ------------------------------------------------------------------ main --

CONFIG_FILE = os.environ.get("UNIFI_RRD_CONF", "/etc/unifi-rrd/unifi-rrd.conf")
CONFIG_KEYS = {
    "CONSOLE": str, "API_KEY_FILE": str, "FINGERPRINT": str,
    "RRD_FILE": str, "POE_RRD_FILE": str, "FLOWS_RRD_FILE": str,
    "INTERNET_RRD_FILE": str, "APPS_RRD_FILE": str, "USAGE_RRD_FILE": str, "WEB_DIR": str, "TITLE": str,
    "GRAPH_WIDTH": int, "GRAPH_HEIGHT": int, "POE_BUDGET": int,
    "INTERNET_DOWN_MBIT": int, "INTERNET_UP_MBIT": int, "PING_TARGET": str,
    "SERVER_PAGE": int, "SERVER_INTERFACES": str, "SERVER_DISKS": str, "DASHBOARD_DATA": str,
    "MACHINE": list,
    "DIRIGERA_HUB": str, "DIRIGERA_TOKEN_FILE": str, "DIRIGERA_FINGERPRINT": str,
    "PROXMOX_HOST": str, "PROXMOX_TOKEN_FILE": str, "PROXMOX_FINGERPRINT": str,
    "ELECTRICITY_ZONE": str, "SITE_NAME": str,
    "ROLE": str, "DATA_DIR": str, "PUSH_TO": str, "WEB_LOGS": str, "FIREWALL_FILE": str, "PUBLIC_FILE": str,
}


HOST_RE = re.compile(r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$|^\[?[0-9A-Fa-f:.]+\]?$")
NAME_RE = re.compile(r"^[A-Za-z0-9_.:@-]{1,64}$")
INT_RANGES = {"GRAPH_WIDTH": (200, 4000), "GRAPH_HEIGHT": (80, 2000), "POE_BUDGET": (0, 100000),
              "INTERNET_DOWN_MBIT": (0, 1000000), "INTERNET_UP_MBIT": (0, 1000000), "SERVER_PAGE": (0, 1)}
PATH_KEYS = ("API_KEY_FILE", "RRD_FILE", "POE_RRD_FILE", "FLOWS_RRD_FILE", "INTERNET_RRD_FILE",
             "APPS_RRD_FILE", "USAGE_RRD_FILE", "WEB_DIR", "DIRIGERA_TOKEN_FILE", "PROXMOX_TOKEN_FILE")


def check_setting(key, val):
    if key == "ROLE":
        return None if val in ROLES else "ROLE must be all, collector or display"
    if key == "DATA_DIR":
        return None if not val or (os.path.isabs(val) and "\n" not in val) else "DATA_DIR must be an absolute path"
    if key == "PUBLIC_FILE":
        return None if not val or re.fullmatch(r"/[^\n]+\.json", val) else "PUBLIC_FILE must be an absolute path ending in .json"
    if key == "PUSH_TO":
        if val and not PUSH_RE.match(val):
            return "PUSH_TO must be user@host or user@host:port, e.g. unifi-rrd-in@status.example.net"
        return None
    if key == "SITE_NAME":
        if val and not (re.match(r"^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$", val)
                        and len(val) <= 253):
            return "SITE_NAME must be a host name like status.example.net (or empty)"
        return None
    if key == "ELECTRICITY_ZONE":
        if val and val.upper() not in ZONES:
            return "ELECTRICITY_ZONE must be SE1, SE2, SE3 or SE4 (or empty for off)"
        return None
    if key == "MACHINE":
        try:
            parse_machine(val)
        except ValueError as e:
            return str(e)
        return None
    """The problem with one setting's value, or None if it is fine."""
    if key in INT_RANGES:
        if val is None and key == "POE_BUDGET":
            return None
        lo, hi = INT_RANGES[key]
        if not isinstance(val, int) or isinstance(val, bool) or not lo <= val <= hi:
            return f"{key} must be a whole number from {lo} to {hi}"
        return None
    if not isinstance(val, str) or any(ord(c) < 32 for c in val):
        return f"{key} contains control characters"
    if key == "CONSOLE":
        u = urllib.parse.urlsplit(val)
        try:
            port = u.port
        except ValueError:
            port = -1
        if u.scheme != "https" or not u.hostname or not HOST_RE.match(u.hostname) or port == -1 \
                or u.path not in ("", "/") or u.query or u.username:
            return "CONSOLE must look like https://192.168.1.1 (https, an address, maybe a port)"
    elif key in ("FINGERPRINT", "DIRIGERA_FINGERPRINT", "PROXMOX_FINGERPRINT"):
        if val and val.lower() != "system" and len(_norm_fp(val)) != 64:
            return f"{key} must be a SHA-256 fingerprint (64 hex digits), or empty"
        if key == "FINGERPRINT" and re.sub(r"[0-9A-Fa-f:\s]", "", val) and val.lower() != "system":
            return f"{key} may only contain hex digits and colons"
    elif key in PATH_KEYS:
        if val and (not val.startswith("/") or "\x00" in val or "/../" in val + "/"):
            return f"{key} must be an absolute path"
        if not val and key not in ("USAGE_RRD_FILE",):
            return f"{key} must not be empty"
    elif key == "TITLE":
        if not val.strip() or len(val) > 80:
            return "TITLE must be 1 to 80 characters"
    elif key == "PING_TARGET":
        if val and (val.startswith("-") or not HOST_RE.match(val)):
            return "PING_TARGET must be a host name or an IP address"
    elif key == "SERVER_INTERFACES":
        if any(not NAME_RE.match(x) for x in val.split()):
            return "SERVER_INTERFACES must be interface names separated by spaces"
    elif key == "SERVER_DISKS":
        if any(not x.startswith("/") for x in val.split()):
            return "SERVER_DISKS must be mount points (absolute paths) separated by spaces"
    elif key == "DASHBOARD_DATA":
        if val and val.lower() not in ("off", "none", "0") and not val.startswith("/"):
            return "DASHBOARD_DATA must be an absolute path, or off"
    elif key == "DIRIGERA_HUB":
        h = re.sub(r"^https?://", "", val).rstrip("/")
        hostpart = h.rsplit(":", 1)[0] if h.count(":") == 1 else h
        if val and not HOST_RE.match(hostpart):
            return "DIRIGERA_HUB must be the hub's address, like 192.168.1.50"
    elif key == "PROXMOX_HOST":
        if val:
            u = urllib.parse.urlsplit(val if "://" in val else "https://" + val)
            try:
                port = u.port
            except ValueError:
                port = -1
            if u.scheme != "https" or not u.hostname or not HOST_RE.match(u.hostname) or port == -1 \
                    or u.path not in ("", "/") or u.query or u.username:
                return "PROXMOX_HOST must be the server's address, like 192.168.1.20 or 192.168.1.20:8006"
    return None


def validate_config():
    problems = [p for p in (check_setting(k, globals().get(k)) for k in CONFIG_KEYS
                            if CONFIG_KEYS[k] is not list) if p]   # MACHINE lines are checked as read
    if problems:
        raise Fail(f"{CONFIG_FILE}: " + "; ".join(problems))


def load_config():
    """Read KEY = value lines from CONFIG_FILE, if it exists, and check them."""
    try:
        fh = open(CONFIG_FILE)
    except FileNotFoundError:
        return
    except OSError as e:
        raise Fail(f"cannot read {CONFIG_FILE}: {e}")
    with fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, val = line.partition("=")
            key, val = key.strip(), val.strip().strip('"\'')
            if not sep or key not in CONFIG_KEYS:
                raise Fail(f"{CONFIG_FILE} line {n}: unknown setting {key!r}")
            if CONFIG_KEYS[key] is list:   # may be given more than once
                try:
                    m = parse_machine(val)
                except ValueError as e:
                    raise Fail(f"{CONFIG_FILE} line {n}: {e}")
                if any(x[0] == m[0] for x in MACHINES):
                    raise Fail(f"{CONFIG_FILE} line {n}: MACHINE {m[0]} is listed twice")
                MACHINES.append(m)
                continue
            if CONFIG_KEYS[key] is int:
                if key == "POE_BUDGET" and val.lower() in ("", "none", "0"):
                    globals()[key] = None
                    continue
                try:
                    val = int(val, 10)
                except ValueError:
                    raise Fail(f"{CONFIG_FILE} line {n}: {key} must be a number")
            globals()[key] = val
    validate_config()
    globals()["ELECTRICITY_ZONE"] = ELECTRICITY_ZONE.strip().upper()
    if ROLE == "collector" and not PUSH_TO:
        raise Fail(f"{CONFIG_FILE}: ROLE = collector needs PUSH_TO (where to send the data)")


def print_summary(v):
    if SITE_NAME:
        print(f"  pages: https://{SITE_NAME}/ (or http://)")
    f = v.get("flows_last_5min")
    apps = v.get("apps_last_5min_mb")
    na = "not available (see the warning above)"
    print("  WAN counters: " + ("found" if v["gateways"] else "NOT found"))
    print(f"  CPU: {v['cpu']}%   memory used: {int((v['mem_used'] or 0) / 1e6)} MB")
    print(f"  clients: {v['wired']} wired, {v['wireless']} wireless, {v['vpn']} VPN")
    print(f"  devices: {sum(v['devices'].values())}   ports: {v['ports_total']} "
          f"({v['ports_used']} used, {v['ports_total'] - v['ports_used']} free)")
    ports = ", ".join(f"{v['poe_port_names'][ds][2]} {w:.1f} W"
                      for ds, w in sorted(v["poe_ports"].items(), key=lambda kv: v["poe_port_names"][kv[0]][1]))
    print(f"  access points: {len(v['aps'])}" + (" (" + ", ".join(sorted(v["ap_names"].values())) + ")"
                                                 if v["aps"] else ""))
    print(f"  PoE: {v['poe']} W on {v['switches']} switch(es)" + (f" ({ports})" if ports else ""))
    print("  internet: " + {100: "up", 0: "DOWN"}.get(v["internet_up"], "unknown")
          + f", latency {v['latency']} ms"
          + (f", packet loss {v['loss']:g}% (ping {PING_TARGET})" if v.get("loss") is not None else
             " (from UniFi; ping did not work)" if PING_TARGET else " (from UniFi)"))
    print("  top apps, last 5 min: " + (", ".join(
        f"{k} {n} MB" for k, n in sorted(apps.items(), key=lambda x: -x[1])[:3]) if apps else na))
    u = v.get("data_usage")
    print("  data usage: " + (
        f"today {fmt_bytes(sum(u['today'][:2]))}, {u['month']} {fmt_bytes(sum(u['this_month'][:2]))}, "
        f"{u['last_month_name']} {fmt_bytes(sum(u['last_month'][:2]))}" if u
        else "starts counting with the next run"))
    if v.get("data_usage_note"):
        print("    history: " + v["data_usage_note"])
    if SERVER_PAGE:
        sv = collect_server(commit=False)
        used, total = sv["mem"]
        rec = sv.get("record") or {}
        print(f"  server {sv['host']}: up {fmt_uptime(sv['uptime'])} "
              f"(longest recorded {fmt_uptime(rec.get('seconds'))}), "
              f"memory {used / 1e9 if used else 0:.1f}/{(total or 0) / 1e9:.1f} GB, "
              f"disks {', '.join(sv['disks']) or 'none'}, "
              f"network {', '.join(sv['net']) or 'none'}, "
              f"temperatures {', '.join(f'{k} {t:.0f}°C' for k, t in sv['temps'].items()) or 'none found'}")
    if SERVER_PAGE and MACHINES:
        ms, _ = collect_ssh_machines(commit=False)
        for mid, m in ms.items():
            if m["online"]:
                u = m.get("updates") or {}
                print(f"  {m['title']} ({mid}): {m['host']}, {m['os']}, up {fmt_uptime(m['uptime'])}, "
                      f"memory {(m['mem'][0] or 0) / 1e9:.1f}/{(m['mem'][1] or 0) / 1e9:.1f} GB, "
                      f"disks {', '.join(m['disks']) or 'none'}, services "
                      f"{', '.join(s['name'] + ' ' + s['state'] for s in m['services']) or 'none'}, updates "
                      + (f"{u.get('available')} ({u.get('security')} security)" if u.get("checked")
                         else f"not checked ({u.get('error')})" if u.get("error") else "not checked yet")
                      + (f"; agent reported: {'; '.join(m['agent_errors'])}" if m["agent_errors"] else ""))
            else:
                print(f"  {m['title']} ({mid}): NOT reachable: {m['error']}")
    elif SERVER_PAGE:
        d = _dashboard_dir()
        ms = collect_machines() if d else {}
        print("  other machines (Dashboard): " + (
            ", ".join(f"{m['title']}{'' if m['online'] else ' (offline)'}" for m in ms.values())
            or "none besides this one" if d else "Dashboard data not found (set DASHBOARD_DATA)"))
    if "electricity" in v:
        el = v["electricity"]
        print(f"  electricity {ELECTRICITY_ZONE}: " + (
            f"now {el[0]:.1f} öre/kWh, today average {el[1]['avg']:.1f}" if el and el[0] is not None
            else "today's prices not available" if el is None else "no price for this moment"))
    if "proxmox" in v:
        px = v["proxmox"]
        if px:
            hosts = ", ".join(
                f"{n['name']} ({'CPU ' + format(n['cpu'], '.0f') + '%' if n.get('cpu') is not None else 'online'})"
                if n["online"] else f"{n['name']} (offline)" for n in px["nodes"])
            print(f"  Proxmox: hosts {hosts}; guests {px['running']} running, {px['stopped']} stopped; "
                  f"storage {len(px['storage'])}")
        else:
            print("  Proxmox: " + na)
    if "ikea" in v:
        k = v["ikea"]
        print("  IKEA: " + (f"{k['devices']} devices, {k['lights_on']}/{k['lights']} lights on, "
                            f"{k['plugs_on']}/{k['plugs']} plugs on, {k['power_w']} W" if k else na))
    print("  blocked flows, last 5 min: " + (", ".join(
        f"{f[k]} {k}" for k in FLOW_RISKS) if f else na))


def read_key():
    try:
        with open(API_KEY_FILE) as fh:
            key = fh.read().strip()
    except OSError as e:
        raise Fail(f"cannot read the API key: {e}")
    if not key:
        raise Fail(f"the API key file {API_KEY_FILE} is empty")
    return key


def main():
    ap = argparse.ArgumentParser(description="rrdtool graphs for a UniFi gateway")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--test", action="store_true", help="fetch and print the values, write nothing")
    g.add_argument("--check", action="store_true", help="like --test, as a short summary (used by the installers)")
    g.add_argument("--graphs", action="store_true", help="redraw all graphs and pages now, no fetch")
    g.add_argument("--health", action="store_true",
                   help="check that collecting, storing and drawing all work (exit 0 ok, 1 warnings, 2 broken)")
    g.add_argument("--validate", nargs=2, metavar=("SETTING", "VALUE"),
                   help="check one setting's value (used by the installers)")
    g.add_argument("--fingerprint", metavar="URL", help="print the console's certificate fingerprint")
    g.add_argument("--pair-dirigera", metavar="HUB",
                   help="pair with an IKEA DIRIGERA hub (press its button when asked)")
    g.add_argument("--export", metavar="FILE",
                   help="as root: write all data, settings and keys to FILE, to move to another server")
    g.add_argument("--import", dest="import_", nargs=2, metavar=("FILE", "DATA_DIR"),
                   help="as root, on a new installation: restore what --export wrote")
    ap.add_argument("--display", action="store_true",
                   help="with --import: set this machine up as the display machine (ROLE = display)")
    g.add_argument("--version", action="version", version="unifi-rrd " + VERSION)
    a = ap.parse_args()

    try:
        if a.fingerprint:
            print_fingerprint(a.fingerprint)
            return 0
        if a.validate:
            key, val = a.validate
            if key not in CONFIG_KEYS:
                raise Fail(f"unknown setting {key}")
            if CONFIG_KEYS[key] is int:
                try:
                    val = int(val, 10)
                except ValueError:
                    raise Fail(f"{key} must be a whole number")
            problem = check_setting(key, val)
            if problem:
                raise Fail(problem)
            return 0
        if a.import_:
            man, host = import_all(*a.import_, display=a.display)
            if a.display:
                print(f"imported from {man.get('host')} as a display machine: the electricity prices, "
                      "the servers it polled over the internet (this machine polls them now)"
                      + (f", and this machine's own history (it was the machine {man['self_id']!r} there)"
                         if man.get("self_id") else "")
                      + ". The UniFi, IKEA and Proxmox data and the servers at home arrive from the collector.")
                return 0
            print(f"imported {len(man.get('rrds') or [])} RRD files and {len(man.get('files') or [])} "
                  f"state files from {man.get('host')} ({man.get('system')}); its own graphs are now "
                  f"those of a machine called {host!r}")
            return 0
        load_config()
        if a.export:
            man = export_all(a.export)
            print(f"wrote {a.export}: {len(man['rrds'])} RRD files, {len(man['files'])} state files, "
                  f"settings, {len(man['secrets'])} keys/tokens, SSH key: {'yes' if man['ssh'] else 'no'}. "
                  "It holds the API key: copy it with scp and delete it afterwards.")
            return 0
        if a.health:
            return health_report()
        if a.pair_dirigera:
            pair_dirigera(a.pair_dirigera)
            return 0
        if (a.test or a.check) and ROLE == "display":
            return display_check()
        if a.test or a.check:
            key = read_key()
            v = collect(key)
            try:
                end = int(time.time()) - FLOW_DELAY
                c = collect_flows(key, window=(end - STEP, end))
                v["flows_last_5min"] = {r: c[r] for r in FLOW_RISKS + ("total",)}
            except Fail as e:
                v["flows_last_5min"] = None
                print("warning: " + str(e), file=sys.stderr)
            try:
                b = collect_apps(key, apps_buckets(newest_only=True))
                v["apps_last_5min_mb"] = ({g: round(n / 1e6, 1) for g, n in b[-1][1].items()}
                                          if b else None)
            except Fail as e:
                v["apps_last_5min_mb"] = None
                print("warning: " + str(e), file=sys.stderr)
            v["data_usage"] = usage_totals()
            v["data_usage_note"] = _load(_usage_path("usage.state"), {}).get("fill", {}).get("note")
            if PROXMOX_HOST.strip():
                try:
                    v["proxmox"] = collect_proxmox()
                except Fail as e:
                    v["proxmox"] = None
                    print("warning: Proxmox: " + str(e), file=sys.stderr)
            if ELECTRICITY_ZONE:
                try:
                    pts = fetch_price_day(_el_day(time.time()))
                    v["electricity"] = (price_at(pts, time.time()), summarize_day(pts)) if pts else None
                except Fail as e:
                    v["electricity"] = None
                    print("warning: electricity: " + str(e), file=sys.stderr)
            if DIRIGERA_HUB.strip():
                try:
                    ik = collect_ikea()
                    v["ikea"] = {k: ik[k] for k in ("lights", "lights_on", "plugs", "plugs_on")}
                    v["ikea"]["devices"] = len(ik["devices"])
                    v["ikea"]["power_w"] = round(sum(ik["metrics"]["power"].values()), 1)
                except Fail as e:
                    v["ikea"] = None
                    print("warning: " + str(e), file=sys.stderr)
            if a.check:
                print_summary(v)
            else:
                print(json.dumps(v, indent=2))
            if not v["gateways"]:
                print("warning: no gateway with WAN counters found", file=sys.stderr)
            if ROLE == "collector":
                push_data(dry_run=True)
                print(f"  sending to {PUSH_TO}: ok (tested with --dry-run)")
            return 0

        if os.geteuid() == 0 and not os.environ.get("UNIFI_RRD_ALLOW_ROOT"):
            raise Fail("do not run this as root (files would become root's and the cron job could "
                       "no longer write them); run it as the service user, e.g. "
                       "sudo -u unifi-rrd unifi-rrd.py" + (" --graphs" if a.graphs else ""))
        if not shutil.which("rrdtool"):
            raise Fail("rrdtool is not installed (apt install rrdtool)")
        os.makedirs(os.path.dirname(RRD_FILE), exist_ok=True)
        lock = open(os.path.join(_own_dir(), os.path.basename(RRD_FILE) + ".lock"), "w")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("unifi-rrd: another run is still busy; skipping", file=sys.stderr)
            return 0
        setup_logging()
        health = Health()
        return run(a.graphs, health)
    except Fail as e:
        print("unifi-rrd: " + str(e), file=sys.stderr)
        return 1


# -------------------------------------------------------------- moving --
# Moving unifi-rrd to another server (e.g. from Debian to OpenBSD) with its
# history. --export, as root on the old server, writes one archive: every
# RRD as an rrdtool dump (XML, so it doesn't matter that the new server's
# rrdtool, OS or CPU differ), the state files, the settings, the API key
# and tokens, and the SSH key for the other servers. --import, as root on
# the new server (install-openbsd.sh --import does it), restores them. The
# old server's own graphs ("this machine") become a monitored machine named
# after it, with their history: the files and their data sources are the
# same except that network traffic is stored as rates (GAUGE) instead of
# counters (DERIVE), and the dump already holds rates.

EXPORT_FORMAT = 1
EXPORT_SKIP = ("health.json",)
MACHINE_KINDS = ("uptime", "cpu", "mem", "disk", "net", "temp")
SECRET_SETTINGS = ("API_KEY_FILE", "DIRIGERA_TOKEN_FILE", "PROXMOX_TOKEN_FILE")
HOST_ONLY_SETTINGS = ("SERVER_INTERFACES", "SERVER_DISKS", "DASHBOARD_DATA")


def _tar_add_bytes(tar, name, data, mode=0o600):
    import tarfile
    info = tarfile.TarInfo(name)
    info.size, info.mode, info.mtime = len(data), mode, int(time.time())
    tar.addfile(info, io.BytesIO(data))


def export_all(path):
    import tarfile
    if os.geteuid() != 0:
        raise Fail("run --export as root: it reads the API key and tokens")
    data = _data_dir()
    if not os.path.isdir(data):
        raise Fail(f"no data folder {data}")
    lock = open(os.path.join(_own_dir(), os.path.basename(RRD_FILE) + ".lock"), "a")
    fcntl.flock(lock, fcntl.LOCK_EX)   # wait for a running poll, and keep the next one out
    manifest = {"format": EXPORT_FORMAT, "version": VERSION, "time": int(time.time()),
                "host": socket.gethostname().split(".")[0], "system": os.uname().sysname,
                "data": data, "web": WEB_DIR, "rrds": [], "files": [], "secrets": {}, "ssh": []}
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # it holds keys
    try:
        with os.fdopen(fd, "wb") as fh, tarfile.open(fileobj=fh, mode="w:gz") as tar:
            for dirpath, dirs, files in os.walk(data):
                dirs[:] = sorted(d for d in dirs if d != ".ssh")
                for f in sorted(files):
                    full = os.path.join(dirpath, f)
                    rel = os.path.relpath(full, data)
                    if os.path.islink(full) or ".bak-" in f or f.endswith((".tmp", ".lock", ".log")) \
                            or ".log." in f or f in EXPORT_SKIP:
                        continue
                    if f.endswith(".rrd"):
                        _tar_add_bytes(tar, "rrd/" + rel + ".xml", rrdtool("dump", full).encode())
                        manifest["rrds"].append(rel)
                    elif f.endswith((".json", ".state")):
                        with open(full, "rb") as src:
                            _tar_add_bytes(tar, "data/" + rel, src.read())
                        manifest["files"].append(rel)
            with open(CONFIG_FILE, "rb") as src:
                _tar_add_bytes(tar, "etc/unifi-rrd.conf", src.read())
            on = {"API_KEY_FILE": True, "DIRIGERA_TOKEN_FILE": bool(DIRIGERA_HUB.strip()),
                  "PROXMOX_TOKEN_FILE": bool(PROXMOX_HOST.strip())}
            for key in SECRET_SETTINGS:
                p = globals().get(key)
                if on[key] and p and os.path.isfile(p):
                    with open(p, "rb") as src:
                        _tar_add_bytes(tar, f"secret/{key}", src.read())
                    manifest["secrets"][key] = p
            sshdir = os.path.join(data, ".ssh")
            for f in ("id_ed25519", "id_ed25519.pub", "known_hosts", "config"):
                if os.path.isfile(os.path.join(sshdir, f)):
                    with open(os.path.join(sshdir, f), "rb") as src:
                        _tar_add_bytes(tar, "ssh/" + f, src.read())
                    manifest["ssh"].append(f)
            _tar_add_bytes(tar, "manifest.json", json.dumps(manifest, indent=1).encode(), 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    return manifest


def _machine_name(rel, host):
    """server-cpu.rrd -> m-<host>-cpu.rrd (this machine becomes a monitored one)."""
    for kind in MACHINE_KINDS:
        if rel == f"server-{kind}.rrd":
            return f"m-{host}-{kind}.rrd"
    if rel == "server-names.json":
        return f"m-{host}-names.json"
    return rel


# What a display machine takes from an export: the electricity prices, the
# servers the old server polled over the internet (their history, MACHINE
# lines and the SSH key they accept: the display machine polls them now),
# and its own history if it was one of them (found by its host name; it
# becomes this machine's server-* graphs). The UniFi, IKEA and Proxmox data
# and the servers on the home LAN arrive from the collector, and those
# credentials stay at home.
DISPLAY_OWN = ("electricity-", "elpris/", "m-", "machines.json")
DISPLAY_DROP = ("CONSOLE", "FINGERPRINT", "API_KEY_FILE", "DIRIGERA_HUB", "DIRIGERA_TOKEN_FILE",
                "DIRIGERA_FINGERPRINT", "PROXMOX_HOST", "PROXMOX_TOKEN_FILE", "PROXMOX_FINGERPRINT",
                "PING_TARGET", "ROLE", "DATA_DIR", "PUSH_TO")
HOME_RRDS = ("RRD_FILE", "POE_RRD_FILE", "FLOWS_RRD_FILE", "INTERNET_RRD_FILE", "APPS_RRD_FILE")


def import_all(path, new_data, display=False):
    import tarfile
    if os.geteuid() != 0:
        raise Fail("run --import as root: it writes the settings, API key and tokens")
    if not os.path.isabs(new_data):
        raise Fail("the data folder must be an absolute path")
    os.makedirs(new_data, exist_ok=True)
    if any(f.endswith(".rrd") for f in os.listdir(new_data)):
        raise Fail(f"{new_data} already has RRD files; import only into a new installation "
                   "(nothing was changed)")
    if os.path.exists(CONFIG_FILE) and os.path.getsize(CONFIG_FILE):
        raise Fail(f"{CONFIG_FILE} already exists; move it away first (nothing was changed)")
    with tarfile.open(path, "r:gz") as tar:
        def member(name):
            try:
                m = tar.getmember(name)
            except KeyError:
                raise Fail(f"the archive has no {name}")
            if not m.isfile():
                raise Fail(f"{name} in the archive is not a file")
            return tar.extractfile(m).read()

        man = json.loads(member("manifest.json"))
        if man.get("format") != EXPORT_FORMAT:
            raise Fail("this archive was made by another version of unifi-rrd.py --export")
        host = re.sub(r"[^A-Za-z0-9_-]", "", str(man.get("host") or "old"))[:64] or "old"
        old_data = str(man.get("data") or "")

        def safe(rel):
            if rel.startswith("/") or ".." in rel.split("/") or not rel:
                raise Fail(f"unsafe file name in the archive: {rel!r}")
            return rel

        # On a display machine: was it one of the old server's machines?
        self_id = None
        if display and "machines.json" in (man.get("files") or []):
            mj = json.loads(member("data/machines.json") or b"{}")
            me = socket.gethostname().split(".")[0].lower()
            for mid, mm in ((mj.get("machines") or {}) if isinstance(mj, dict) else {}).items():
                if str((mm or {}).get("host") or "").split(".")[0].lower() == me:
                    self_id = mid
                    if (mm or {}).get("record"):
                        _save(os.path.join(new_data, "server.state"), {"record": mm["record"]})
        man["self_id"] = self_id

        def own_name(rel):
            """m-<self>-cpu.rrd -> server-cpu.rrd on the machine itself."""
            if self_id:
                for kind in MACHINE_KINDS:
                    if rel == f"m-{self_id}-{kind}.rrd":
                        return f"server-{kind}.rrd"
                if rel == f"m-{self_id}-names.json":
                    return "server-names.json"
            return None

        def wanted(rel):
            if not display:
                return True
            if own_name(rel) is not None:
                return True
            if self_id and (rel.startswith(f"m-{self_id}-") or rel.startswith(f"m-{self_id}.")):
                return False   # its other files as a polled machine: not needed any more
            return rel.startswith(DISPLAY_OWN)

        # RRDs, restored from their dumps (the new rrdtool's own format)
        for rel in man.get("rrds") or []:
            if not wanted(rel):
                continue
            xml = member("rrd/" + safe(rel) + ".xml").decode()
            if display and own_name(rel):
                target = os.path.join(new_data, own_name(rel))
                if rel.endswith("-net.rrd"):   # rates -> the counters this machine stores
                    xml = re.sub(r"<type>\s*GAUGE\s*</type>", "<type> DERIVE </type>", xml)
                    xml = re.sub(r"<last_ds>[^<]*</last_ds>", "<last_ds>U</last_ds>", xml)
            else:
                target = os.path.join(new_data, _machine_name(rel, host))
            if not display and target != os.path.join(new_data, rel) and rel == "server-net.rrd":
                xml = re.sub(r"<type>\s*DERIVE\s*</type>", "<type> GAUGE </type>", xml)
                xml = re.sub(r"<last_ds>[^<]*</last_ds>", "<last_ds>U</last_ds>", xml)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with tempfile.NamedTemporaryFile("w", suffix=".xml", dir=new_data, delete=False) as fh:
                fh.write(xml)
            try:
                rrdtool("restore", fh.name, target)
            finally:
                os.remove(fh.name)
        # state files
        records = {}
        for rel in man.get("files") or []:
            if not wanted(rel):
                continue
            raw = member("data/" + safe(rel))
            if display and rel == "machines.json" and self_id:   # without itself
                mj = json.loads(raw)
                (mj.get("machines") or {}).pop(self_id, None)
                mj["order"] = [x for x in mj.get("order") or [] if x != self_id]
                raw = json.dumps(mj).encode()
            if display:
                target = os.path.join(new_data, own_name(rel) or rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "wb") as fh:
                    fh.write(raw)
                continue
            if rel == "server-status.json":   # its uptime record goes with the machine
                rec = (json.loads(raw) or {}).get("record")
                if rec:
                    records[host] = rec
                continue
            target = os.path.join(new_data, _machine_name(rel, host))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(raw)
        if not display:
            mpath = os.path.join(new_data, "machines.json")
            m = _load(mpath, {})
            m = m if isinstance(m, dict) else {}
            m.setdefault("records", {}).update(records)
            _save(mpath, m)
        # settings: the same, with the new data folder; settings that only
        # make sense on the old server are left out
        lines = []
        for line in member("etc/unifi-rrd.conf").decode().splitlines():
            key = line.split("=", 1)[0].strip()
            if display and (key in DISPLAY_DROP or key in HOME_RRDS or key == "USAGE_RRD_FILE"):
                continue   # set below, or not needed here
            if display and key == "MACHINE" and self_id and \
                    line.split("=", 1)[1].split()[:1] == [self_id]:
                continue   # itself: it shows its own statistics
            if key in HOST_ONLY_SETTINGS:
                lines.append("# " + line + "    (from the old server; not used here)")
                continue
            if old_data and "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                line = k + "=" + v.replace(old_data, new_data)
            lines.append(line)
        # Files that default to the data folder: name them here, since the
        # default folder differs between systems (/var/lib on Debian,
        # /var/db on OpenBSD).
        present = {ln.split("=", 1)[0].strip() for ln in lines if "=" in ln and not ln.lstrip().startswith("#")}
        home = os.path.join(new_data, "home") if display else new_data
        if display:
            lines += ["", "# A display machine: the UniFi, IKEA and Proxmox data arrives in",
                      f"# {home} from the collector at home.", "ROLE = display", f"DATA_DIR = {new_data}"]
            os.makedirs(home, exist_ok=True)
        for key in HOME_RRDS:
            if key not in present:
                lines.append(f"{key} = {os.path.join(home, os.path.basename(globals()[key]))}")
        _write_private(CONFIG_FILE, "\n".join(lines) + "\n", 0o640, 0, None)
        for key, old_path in (man.get("secrets") or {}).items():
            if display or key not in SECRET_SETTINGS:
                continue
            p = old_path.replace(old_data, new_data) if old_data else old_path
            for line in lines:   # where the settings now say it is
                k, _, v = line.partition("=")
                if k.strip() == key:
                    p = v.strip().strip("\"'")
            if not os.path.isabs(p):
                raise Fail(f"{key} is not an absolute path")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            _write_private(p, member(f"secret/{key}").decode(), 0o640, 0, None)
        sshdir = os.path.join(new_data, ".ssh")
        if man.get("ssh"):
            os.makedirs(sshdir, mode=0o700, exist_ok=True)
            os.chmod(sshdir, 0o700)
            for f in man["ssh"]:
                if f not in ("id_ed25519", "id_ed25519.pub", "known_hosts", "config"):
                    continue
                raw = member("ssh/" + f)
                if f == "config" and old_data:
                    raw = raw.replace((old_data + "/.ssh").encode(), sshdir.encode())
                _write_private(os.path.join(sshdir, f), raw.decode(), 0o600, 0, None)
    return man, host


def create_missing_rrds():
    for path, create in ((RRD_FILE, create_rrd), (POE_RRD_FILE, create_poe_rrd),
                         (FLOWS_RRD_FILE, create_flows_rrd), (INTERNET_RRD_FILE, create_internet_rrd),
                         (APPS_RRD_FILE, create_apps_rrd)):
        if not os.path.exists(path):
            create()
            log.info("created %s", os.path.basename(path))


# ------------------------------------------------ collector -> display --
# A collector at home sends its data folder to the display machine after each
# run, with rsync over SSH. On the display machine the receiving login's key
# is limited to rrsync, write-only, into one folder (see the README), so the
# collector can't read or change anything else there. rsync writes each file
# under a temporary name and renames it, and --delay-updates puts all of a
# run's files in place together, so the display never reads half a file.

PUSH_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]*@[A-Za-z0-9][A-Za-z0-9.-]*(:\d{1,5})?$")
PUSH_EXCLUDE = (".ssh/", ".*", "*.log", "*.log.*", "*.lock", "health.json", "web.state", "*.bak-*", "*.tmp",
                # the display machine's own parts (left over here after a move)
                "electricity-*", "elpris/")
PUSH_TIMEOUT = 240


def push_data(dry_run=False):
    m = PUSH_RE.match(PUSH_TO)
    if not m:
        raise Fail("PUSH_TO is not set (or not user@host[:port])")
    dest, _, port = PUSH_TO.partition(":") if PUSH_TO.count(":") == 1 else (PUSH_TO, "", "")
    # accept-new: the display machine's host key is learnt on the first
    # connection (the installer makes it); a changed key is still refused.
    ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=10",
           "-o", "StrictHostKeyChecking=accept-new"]
    if port:
        ssh += ["-p", port]
    sshdir = os.path.join(_own_dir(), ".ssh")
    if os.path.exists(os.path.join(sshdir, "id_ed25519")):
        ssh += ["-i", os.path.join(sshdir, "id_ed25519"),
                "-o", "UserKnownHostsFile=" + os.path.join(sshdir, "known_hosts")]
    cmd = ["rsync", "-rt", "--chmod=D755,F644", "--delay-updates", "--timeout=120",
           "-e", shlex.join(ssh)] + (["--dry-run"] if dry_run else [])
    cmd += [f"--exclude={x}" for x in PUSH_EXCLUDE]
    cmd += [os.path.dirname(RRD_FILE) + "/", dest + ":"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=PUSH_TIMEOUT, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Fail(f"sending to {dest} took more than {PUSH_TIMEOUT} seconds")
    except OSError as e:
        raise Fail(f"cannot run rsync: {e.strerror} (apt install rsync)")
    if p.returncode != 0:
        lines = p.stderr.decode("utf-8", "replace").strip().splitlines()
        raise Fail(f"sending to {dest} failed: " + (lines[-1] if lines else f"rsync exited with {p.returncode}")[:300])


def display_check():
    """--check on a display machine: what arrives from home, and what this
    machine polls itself. Writes nothing."""
    print(f"unifi-rrd {VERSION}, display machine; data from home in {os.path.dirname(RRD_FILE)}")
    last = rrd_last(RRD_FILE) if os.path.exists(RRD_FILE) else None
    if last is None:
        print("  home data: nothing received yet (set up the collector: see the README)")
    else:
        print(f"  home data: last received {_age(last)}"
              + ("" if time.time() - last <= 3 * STEP else " (late: is the collector sending?)"))
        for what, on in (("IKEA", _shows("ikea")), ("Proxmox", _shows("proxmox")),
                         ("home server", home_machine() is not None)):
            print(f"  {what}: {'received' if on else 'none'}")
    if SITE_NAME:
        print(f"  pages: https://{SITE_NAME}/")
    for prefix, _, mid, m in polled_machines():
        if prefix == "hm":
            print(f"  {m.get('title') or mid} ({mid}, polled by the collector): "
                  + ("ok" if m.get("online") else "NOT reachable at its last poll"))
    if MACHINES:
        for mid, m in collect_ssh_machines(commit=False)[0].items():
            print(f"  {m['title']} ({mid}, polled from here): "
                  + (f"ok, {m['host']}, up {fmt_uptime(m['uptime'])}" if m["online"]
                     else f"NOT reachable: {m['error']}"))
    if ELECTRICITY_ZONE:
        try:
            pts = fetch_price_day(_el_day(time.time()))
            p = price_at(pts or [], time.time())
            print(f"  electricity {ELECTRICITY_ZONE}: " + (f"now {p:.1f} öre/kWh" if p is not None
                                                           else "no price for today yet"))
        except Fail as e:
            print(f"  electricity {ELECTRICITY_ZONE}: {e}")
    return 0


def _home_age_status(stamp):
    """The footer on a display machine: when the collector's data is from."""
    last = rrd_last(RRD_FILE) if os.path.exists(RRD_FILE) else None
    if last is None:
        return f"Updated {stamp} · waiting for the first data from home"
    when = datetime.datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M")
    if time.time() - last > 3 * STEP:
        return f"Updated {stamp} · home data from {when}"
    return f"Updated {when}"


def run(graphs_only, health):
    """One run: collect and store every part, then draw and write the pages."""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    status = f"Updated {stamp}" if not graphs_only else f"Graphs redrawn {stamp}"
    home = ROLE != "display"   # this machine reads UniFi, IKEA and Proxmox itself
    if home:
        step(health, "create RRDs", create_missing_rrds)
    elif not graphs_only:
        status = _home_age_status(stamp)
    if not graphs_only and home:
        key = step(health, "API key", read_key)
        v = step(health, "UniFi", collect, key) if key else None
        flows = None
        if v is not None:
            step(health, "router.rrd", update_rrd, v)
            step(health, "PoE", update_poe_rrd, v)
            step(health, "access points", update_ap_rrd, v)
            step(health, "internet", update_internet_rrd, v)
            step(health, "status box", save_status, v)
            if ROLE == "collector":
                step(health, "home address", send_home_address, v)
            if not v["gateways"]:
                health.fail("WAN counters", "no gateway with WAN counters found")
            else:
                health.ok("WAN counters")
            up = fmt_uptime(v["uptime"])
            if up:
                status += f" · gateway up {up}"
        else:
            # The public page says only that it failed; the details are in the log.
            status = f"Last poll failed at {stamp}"
        if key:
            def flows_part():
                c = collect_flows(key)
                update_flows_rrd(c)
                return c
            flows = step(health, "flows", flows_part)
            step(health, "top apps", lambda: update_apps_rrd(collect_apps(key, apps_buckets())))
            if v is not None:
                step(health, "data usage", update_usage, key, v)
                step(health, "overview", save_network_now, v, flows)
        if PROXMOX_HOST.strip():
            step(health, "Proxmox", lambda: update_proxmox_rrds(collect_proxmox()))
        if DIRIGERA_HUB.strip():
            step(health, "IKEA", lambda: update_ikea_rrds(collect_ikea()))
    if not graphs_only:
        if web_logs():
            step(health, "web logs", update_web)
        if os.path.exists(FIREWALL_FILE):
            step(health, "firewall", update_firewall)
        if SERVER_PAGE:
            step(health, "server", lambda: update_server_rrds(collect_server()))
            if MACHINES:
                step(health, "machines", update_ssh_machines)
            elif _dashboard_dir():
                step(health, "Dashboard machines", lambda: update_machine_rrds(collect_machines()))
            else:
                retire_machines()
        if ELECTRICITY_ZONE:
            step(health, "electricity", update_electricity)
    if ROLE == "collector":   # the display machine draws the graphs and pages
        if not graphs_only:
            step(health, "send to " + PUSH_TO.split("@")[-1].split(":")[0], push_data)
        health.save(prune=not graphs_only)
        for line in health.changes:
            print("unifi-rrd: " + line, file=sys.stderr)
        return 1 if health.failing() else 0

    def graphs_part():
        errors = draw_due(graphs_only)
        for e in errors:
            log.error("graph: %s", e)
        if errors:
            raise Fail(f"{len(errors)} graph(s) failed; first: {errors[0]}")
    step(health, "graphs", graphs_part)
    step(health, "pages", write_pages, status)
    if PUBLIC_FILE:
        step(health, "public numbers", write_public)
    health.save(prune=not graphs_only)
    for line in health.changes:   # cron mails this; only changes, not every 5 minutes
        print("unifi-rrd: " + line, file=sys.stderr)
    return 1 if health.failing() else 0


if __name__ == "__main__":
    sys.exit(main())
