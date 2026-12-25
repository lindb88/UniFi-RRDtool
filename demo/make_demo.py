#!/usr/bin/env python3
"""Builds the demo pages: the real script, fed a year of made-up numbers.

    demo/make_demo.py OUTPUT-FOLDER

Needs rrdtool and the DejaVu fonts, like the script itself. It reads nothing
from any network or from this machine: the home, the servers, the sites and
the prices below are all invented. Takes a few minutes.
"""
import datetime
import glob
import importlib.machinery
import importlib.util
import json
import math
import os
import random
import re
import subprocess
import sys
import tempfile
import time as real_time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["TZ"] = "Europe/Stockholm"
real_time.tzset()
REPO = "https://github.com/lindb88/UniFi-RRDtool"
random.seed(2026)

loader = importlib.machinery.SourceFileLoader("unifi_rrd", os.path.join(HERE, "..", "unifi-rrd.py"))
m = importlib.util.module_from_spec(importlib.util.spec_from_loader("unifi_rrd", loader))
loader.exec_module(m)

out = os.path.abspath(sys.argv[1])
os.makedirs(out, exist_ok=True)
work = tempfile.mkdtemp(prefix="unifi-rrd-demo.")
f = lambda name: os.path.join(work, name)

m.TITLE = "Home"
m.WEB_DIR = out
m.RRD_FILE, m.POE_RRD_FILE, m.FLOWS_RRD_FILE = f("router.rrd"), f("poe.rrd"), f("flows.rrd")
m.INTERNET_RRD_FILE, m.APPS_RRD_FILE = f("internet.rrd"), f("apps.rrd")
m.SERVER_PAGE, m.WEB_LOGS = 1, "off"
m.PROXMOX_HOST, m.DIRIGERA_HUB, m.DIRIGERA_TOKEN_FILE = "192.0.2.10", "192.0.2.11", f("token")
m.INTERNET_DOWN_MBIT = m.INTERNET_UP_MBIT = 250
m.ELECTRICITY_ZONE = "SE3"
m.HEARTBEAT = 3 * 3600            # the older part of the year is one value an hour
open(f("token"), "w").write("none")

# ------------------------------------------------- a clock and a fast rrdtool --

NOW = int(real_time.time()) // 300 * 300
START = NOW - 366 * 86400


class Clock:
    now = START

    def time(self):
        return float(self.now)

    def __getattr__(self, name):
        return getattr(real_time, name)


clock = m.time = Clock()
real_rrdtool, rows, last, infos = m.rrdtool, {}, {}, {}


def run_rrdtool(*args):   # the prices are invented, so don't name a real source
    return real_rrdtool(*[re.sub(r"Source\\*: elprisetjustnu\.se", "Made-up prices", str(a)) for a in args])


def flush(path=None):
    for (p, tmpl), vals in list(rows.items()):
        if path in (None, p):
            for i in range(0, len(vals), 1500):
                run_rrdtool("update", p, *(["--template", tmpl] if tmpl else []), "--", *vals[i:i + 1500])
            del rows[(p, tmpl)]


def rrdtool(cmd, *args):
    """Collects the updates and writes them in big batches, at the clock's time."""
    args = [str(a) for a in args]
    path = args[0]
    if cmd == "update":
        tmpl = args[args.index("--template") + 1] if "--template" in args else ""
        for a in args[1:]:
            if re.match(r"^(N|\d+):", a) and a != tmpl:
                t = clock.now if a[0] == "N" else int(a.split(":", 1)[0])
                if t > last.get(path, 0):
                    rows.setdefault((path, tmpl), []).append(f"{t}:{a.split(':', 1)[1]}")
                    last[path] = t
        return ""
    if cmd == "last" and path in last:
        return str(last[path])
    if cmd == "info" and path in infos:
        return infos[path]
    if cmd in ("create", "tune"):
        flush(path)
        infos.pop(path, None)
        if cmd == "create" and "--start" not in args:
            args[1:1] = ["--start", str(clock.now - 3600)]
    elif cmd == "graph":
        flush()
    res = run_rrdtool(cmd, *args)
    if cmd == "info":
        infos[path] = res
    return res


m.rrdtool = rrdtool
m.fill_history = lambda *a: None

# --------------------------------------------------------- the invented home --


def hour(t):
    lt = real_time.localtime(t)
    return lt.tm_hour + lt.tm_min / 60


def bump(h, at, width):
    d = min(abs(h - at), 24 - abs(h - at))
    return math.exp(-(d / width) ** 2)


def awake(t):
    """0..1: how busy the home is at this time of day."""
    h, weekend = hour(t), real_time.localtime(t).tm_wday >= 5
    return min(1, 0.05 + 0.35 * bump(h, 7.5, 1.2) + (0.45 if weekend else 0.15) * bump(h, 13, 3.5) + 0.95 * bump(h, 20, 2.6))


def winter(t):
    """1 in January, 0 in July."""
    return (1 + math.cos((real_time.localtime(t).tm_yday - 15) / 365 * 2 * math.pi)) / 2


class Wander:
    """A value that drifts around 1, for numbers that aren't too tidy."""
    def __init__(self, k=0.25):
        self.x, self.k = 0.0, k

    def step(self):
        self.x = 0.85 * self.x + random.gauss(0, self.k)
        return math.exp(self.x)


w = {k: Wander() for k in ("down", "up", "cpu", "a", "b", "c", "web", "fw", "nas", "ha", "lat")}
total = {}


def count(key, rate, dt):
    total[key] = total.get(key, random.randint(10 ** 9, 10 ** 10)) + max(0, int(rate * dt))
    return total[key]


APS = {"apa1": ("Living room", 0.6), "apa2": ("Upstairs", 0.3), "apa3": ("Garage", 0.05)}
POE = {"psw1_1": ("Switch", 1, "Port 1 AP Living room", 6.1), "psw1_2": ("Switch", 2, "Port 2 AP Upstairs", 5.4),
       "psw1_3": ("Switch", 3, "Port 3 AP Garage", 4.8), "psw1_5": ("Switch", 5, "Port 5 Doorbell", 3.2)}
GUESTS = [(100, "nas", 4, 8, 0.12), (101, "home-assistant", 2, 4, 0.06), (102, "media", 4, 6, 0.10), (103, "test", 2, 2, 0.0)]
SITES = {"atlas": [("example.com", 9), ("blog.example.com", 4)], "beacon": [("example.net", 6), ("wiki.example.net", 2)]}
GB = 10 ** 9


def network(t, dt):
    a = awake(t)
    down = 1.5e4 + 2.6e6 * a ** 2 * w["down"].step()
    if random.random() < 0.012:
        down += random.uniform(8e6, 2.4e7)
    up = 9e3 + 2.4e5 * a * w["up"].step() + (1.1e6 if 2.9 < hour(t) < 3.6 else 0)
    down, up = min(down, 3.0e7), min(up, 2.8e7)
    down_now = random.random() < 0.0006
    v = {"rx": count("rx", down, dt), "tx": count("tx", up, dt), "wan_ports": ["demo/wan1"],
         "cpu": min(95, 5 + down / 5e5 + 2 * w["cpu"].step()), "mem_used": int((1.72 + 0.1 * a) * GB), "mem_total": int(3.0 * GB),
         "wired": 9 + round(3 * a), "wireless": 7 + round(11 * a + random.random()), "vpn": int(random.random() < 0.2 * a),
         "poe_ports": {k: p[3] + random.uniform(-0.3, 0.4) + 0.8 * a for k, p in POE.items()},
         "poe_port_names": {k: p[:3] for k, p in POE.items()}, "poe_budget": 95,
         "aps": {k: (None, "device", (down + up) * share * random.uniform(0.7, 1.1)) for k, (_, share) in APS.items()},
         "ap_names": {k: n for k, (n, _) in APS.items()},
         "latency": None if down_now else 6.5 + 2.5 * a * w["lat"].step(), "internet_up": 0 if down_now else 100,
         "loss": 100 if down_now else 0, "drops": count("drops", 0, 0) + int(total.get("d", 0)),
         "uptime": (t - START) % (47 * 86400) + 3600, "gateways": 1,
         "devices": {"gateway": 1, "switch": 2, "access point": 3}, "ports_total": 29, "ports_used": 17}
    v["poe"] = sum(v["poe_ports"].values())
    m.update_rrd(v)
    m.update_poe_rrd(v)
    m.update_ap_rrd(v)
    m.update_internet_rrd(v)
    m.save_status(v)
    risk = {r: max(0, random.gauss(mu, mu / 3)) for r, mu in zip(m.FLOW_RISKS, (9, 3, 0.7))}
    flows = dict({r: int(x) for r, x in risk.items()}, seconds=300, end=t, total=int(sum(risk.values())))
    m.update_flows_rrd(flows)
    m.update_usage(None, v)
    m.save_network_now(v, flows)
    weights = [random.uniform(0.6, 1.4) * x for x in (30, 14, 9, 7, 5, 4, 3, 2, 2, 1, 1, 1)][:len(m.APP_GROUPS)]
    weights += [1] * (len(m.APP_GROUPS) - len(weights))
    first = t - dt + 300 if dt > 300 else t
    m.update_apps_rrd([(e, {g[0]: (down + up) * 300 * x / sum(weights) * random.uniform(0.7, 1.3)
                            for g, x in zip(m.APP_GROUPS, weights)}) for e in range(int(first), int(t) + 1, 300)])


def ikea(t):
    h, a, cold = hour(t), awake(t), winter(t)
    dark = h < 7.5 or h > 21 - 5 * cold
    on = lambda lamp: bool(dark and a > lamp)
    out_t = -4 * cold + 18 * (1 - cold) + 4 * math.sin((h - 9) / 24 * 2 * math.pi)
    room = lambda base, k: round(base + k * a + out_t * 0.03 + random.gauss(0, 0.05), 2)

    def dev(i, kind, name, where, **attrs):
        return {"id": i, "deviceType": kind, "isReachable": True, "attributes": dict(customName=name, **attrs), "room": {"name": where}}
    washing = 9 < h < 10.8 and real_time.localtime(t).tm_wday in (2, 5, 6)
    desk = 8.2 < h < 17 and real_time.localtime(t).tm_wday < 5
    return [dev("l1", "light", "Ceiling", "Kitchen", isOn=on(0.2), lightLevel=80), dev("l2", "light", "Floor lamp", "Living room", isOn=on(0.35), lightLevel=45),
            dev("l3", "light", "Bedside", "Bedroom", isOn=on(0.8), lightLevel=20),
            dev("p1", "outlet", "Washing machine", "Laundry", isOn=True, currentActivePower=round((random.choice((180, 210, 1900, 260)) if washing else 0.9), 1)),
            dev("p2", "outlet", "Desk", "Office", isOn=True, currentActivePower=round((95 + 25 * w["a"].step() if desk else 3.1), 1)),
            dev("p3", "outlet", "Fridge", "Kitchen", isOn=True, currentActivePower=round(random.choice((2, 2, 78)) + random.random(), 1)),
            dev("s1", "environmentSensor", "Bedroom", "Upstairs", currentTemperature=room(19.4, 0.8), currentRH=round(48 - 16 * cold + 5 * bump(h, 4, 4)), batteryPercentage=84),
            dev("s2", "environmentSensor", "Living room", "Downstairs", currentTemperature=room(21.0, 1.1), currentRH=round(45 - 15 * cold + 4 * a),
                currentPM25=round(3 + 9 * a * random.random()), currentCO2=round(480 + 620 * a + random.gauss(0, 15)))]


def proxmox(t, dt):
    res = [{"type": "node", "node": "hub", "status": "online", "cpu": min(0.9, 0.09 + 0.12 * awake(t) * w["b"].step()), "maxcpu": 12,
            "mem": int((19 + awake(t)) * GB), "maxmem": 34 * GB, "disk": 21 * GB, "maxdisk": 98 * GB, "uptime": int(t - START + 401000) % (90 * 86400) + 500}]
    for vmid, name, cores, mem, load in GUESTS:
        busy = load * (0.3 + 1.6 * awake(t)) * w["nas"].step()
        res.append({"type": "qemu", "node": "hub", "vmid": vmid, "name": name, "status": "running" if load else "stopped", "cpu": min(0.9, busy), "maxcpu": cores,
                    "mem": int(mem * GB * (0.55 + 0.1 * awake(t))), "maxmem": mem * GB, "uptime": int(t - START + 401000) % (90 * 86400) + 300,
                    "netin": count(f"i{vmid}", 2.2e6 * busy, dt), "netout": count(f"o{vmid}", 3.4e6 * busy, dt),
                    "diskread": count(f"r{vmid}", 2.5e6 * busy, dt), "diskwrite": count(f"w{vmid}", 1.6e6 * busy, dt)})
    grown = (t - START) / (NOW - START)
    res += [{"type": "storage", "node": "hub", "storage": n, "status": "available", "disk": int(u * GB), "maxdisk": s * GB}
            for n, u, s in (("local", 21, 98), ("vm-disks", 310 + 90 * grown, 900), ("backup", 900 + 1200 * grown, 4000))]
    m.pve_get = lambda path, token: res
    m._pve_node_net = lambda node, token: (4e5 * awake(t) * w["ha"].step(), 6e5 * awake(t) * w["ha"].step())
    m._pve_token = lambda: "none"
    return m.collect_proxmox()


def servers(t, dt):
    a, grown = awake(t), (t - START) / (NOW - START)
    boot = lambda days: int(t - START + days * 5011) % (days * 86400) + 900
    up = boot(120)
    record = {"seconds": 120 * 86400, "boot": t - up - 120 * 86400, "until": t - up}
    if t - up <= START + 120 * 86400:
        record = {"seconds": up, "boot": t - up, "until": t}
    m.update_server_rrds({"host": "atlas", "uptime": up, "cpu": min(95, 6 + 14 * a * w["c"].step()), "mem": [int((2.6 + 0.5 * a) * GB), 8 * GB],
                          "disks": {"/": [int((18 + 9 * grown) * GB), 80 * GB], "/srv": [int((90 + 60 * grown) * GB), 250 * GB]},
                          "net": {"eth0": [count("sr", 9e4 + 3e5 * a, dt), count("st", 1.6e5 + 7e5 * a * w["web"].step(), dt)]},
                          "temps": {"coretemp Package id 0": 41 + 13 * a + random.random()},
                          "record": record})
    ms = {}
    for mid, title, os_, cpu, mem, disks, days, load in (
            ("beacon", "beacon", "OpenBSD 7.8", 4, (0.6, 2), {"/": (0.3, 1), "/usr": (2.1, 6), "/var": (3 + 5 * grown, 12), "/home": (1.2, 20)}, 75, 0.7),
            ("cedar", "cedar", "Debian 13", 9, (1.4, 4), {"/": (11 + 4 * grown, 40)}, 160, 0.3)):
        k = {"beacon": "a", "cedar": "b"}[mid]
        ms[mid] = {"title": title, "host": mid, "os": os_, "error": None, "online": True, "uptime": boot(days), "cpu": min(95, cpu * (0.5 + a) * w[k].step()),
                   "load": round(0.1 + 0.5 * a * load, 2), "mem": [int(mem[0] * GB * (1 + 0.15 * a)), mem[1] * GB],
                   "disks": {p: [int(u * GB), s * GB] for p, (u, s) in disks.items()},
                   "net": {"vio0": [round(6e4 * load * (0.4 + a) * w[k].step()), round(1.5e5 * load * (0.4 + a) * w[k].step())]},
                   "services": [{"name": "sshd", "state": "running"}, {"name": "httpd" if mid == "beacon" else "nginx", "state": "running"}], "agent_errors": [],
                   "web": {s: count("w" + s, r / 60 * (0.4 + 1.2 * a) * w["web"].step(), dt) for s, r in SITES.get(mid, [])},
                   "blocked": count("f" + mid, {"beacon": 11, "cedar": 1.2}[mid] / 60 * w["fw"].step(), dt)}
    m.update_machine_rrds(ms)
    web = {s: count("w" + s, r / 60 * (0.4 + 1.2 * a) * w["web"].step(), dt) for s, r in SITES["atlas"]}
    m.update_dynamic_rrd(m._server_file("web.rrd"), {m._sds("w", s): n for s, n in web.items()}, "0:U", "DERIVE")
    m._merge_names(m._server_file("web-names.json"), {m._sds("w", s): s for s in web})
    m.update_dynamic_rrd(m._server_file("firewall.rrd"), {"blocked": count("fw", 7 / 60 * w["fw"].step(), dt)}, "0:U", "DERIVE")


def prices(day):
    """A made-up day of electricity prices, in quarters."""
    r = random.Random(day.toordinal())
    base = (35 + 55 * winter(real_time.mktime(day.timetuple()))) * r.uniform(0.35, 1.7)
    start = m._el_midnight(day)
    n = int(m._el_midnight(day + datetime.timedelta(days=1)) - start) // 900
    return [[start + i * 900, start + (i + 1) * 900,
             round(max(-2, base * (0.45 + 0.7 * bump(i / 4, 8, 2) + 0.9 * bump(i / 4, 18, 2.5) + r.uniform(-0.04, 0.04))), 2)] for i in range(n)]


# ------------------------------------------------------------------- the year --

m.create_missing_rrds()
prev = START
while clock.now < NOW:
    step = 3600 if clock.now < NOW - 3 * 86400 else 300
    clock.now = min(NOW, clock.now + step)
    m._RUN_CACHE.pop("info", None)
    t, dt = clock.now, clock.now - prev
    prev = t
    network(t, dt)
    m._hub_request = lambda *a, **k: ikea(t)
    m.update_ikea_rrds(m.collect_ikea())
    m.update_proxmox_rrds(proxmox(t, dt))
    servers(t, dt)
flush()
m.rrdtool = run_rrdtool           # the rest happens once, now
m._RUN_CACHE.clear()

m.ELPRIS_FIRST_DAY = m._el_day(START)
m.ELPRIS_FETCH_PER_RUN, m.ELPRIS_BUDGET, m.fetch_price_day = 1000, 600, prices
m.update_electricity(NOW)

errors = m.draw_due(True)
for e in errors:
    print("graph:", e, file=sys.stderr)
m.write_pages(f"Drawn {datetime.datetime.fromtimestamp(NOW):%Y-%m-%d %H:%M}")

# ------------------------------------------------------- say that it is a demo --

BANNER = ('<p style="margin:0;padding:10px 20px;background:#FEF3C7;color:#78350F">This is a demo with made-up numbers: '
          f'an invented home and servers. <a style="color:inherit" href="{REPO}">UniFi-RRDtool on GitHub</a></p>')
for page in glob.glob(os.path.join(out, "*.html")):
    with open(page, encoding="utf-8") as fh:
        text = fh.read()
    if "<header>" in text:
        text = re.sub(r'<meta http-equiv="refresh"[^>]*>\n', "", text).replace("</header>", "</header>\n" + BANNER, 1)
    with open(page, "w", encoding="utf-8") as fh:
        fh.write(text)
open(os.path.join(out, ".nojekyll"), "w").close()
print(len(glob.glob(os.path.join(out, "*.html"))), "pages,", len(glob.glob(os.path.join(out, "*.png"))), "graphs,", len(errors), "errors")
sys.exit(1 if errors else 0)
