"""Tests for unifi-rrd.py. Run from the project folder:

    python3 -m unittest discover -s tests -v

Nothing here talks to a real UniFi console, DIRIGERA hub or Dashboard: the
API answers are mocked, HTTP and TLS are tested against a local server with
a throwaway certificate, and RRD storage uses tests/fake_rrdtool.py (which can
be told to fail). RealRrdtoolTests also runs against the real rrdtool when it
is installed (as on the server), drawing every graph.
"""
import contextlib
import datetime
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "unifi-rrd.py")
FAKE_RRDTOOL = os.path.join(HERE, "fake_rrdtool.py")
REAL_RRDTOOL = shutil.which("rrdtool")


def read(path):
    with open(path) as fh:
        return fh.read()


def load_module():
    name = f"unifi_rrd_{time.monotonic_ns()}"
    loader = importlib.machinery.SourceFileLoader(name, SCRIPT)
    spec = importlib.util.spec_from_loader(name, loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    return m


class Clock:
    """Stands in for the time module inside unifi-rrd.py, with a time we set."""

    def __init__(self, t):
        self.t = float(t)

    def time(self):
        return self.t

    def __getattr__(self, name):
        return getattr(time, name)


class FakeAPI:
    """Answers get_json(path, key, post) from a table, like the UniFi console."""

    def __init__(self):
        self.routes = {}
        self.calls = []

    def add(self, path, answer):
        self.routes[path] = answer

    def get_json(self, path, key, post=None):
        self.calls.append((path, post))
        base = path.split("?")[0]
        if base not in self.routes:
            raise Exception(f"unexpected request {base}")   # a test bug, not a Fail
        a = self.routes[base]
        if callable(a):
            a = a(path, post)
        if isinstance(a, Exception):
            raise a
        return json.loads(json.dumps(a))


def paged(items, page_size=200, total=True):
    """An integration-API list answer that honours offset and limit."""
    def answer(path, post):
        q = dict(p.split("=") for p in path.split("?", 1)[1].split("&"))
        off, lim = int(q["offset"]), int(q["limit"])
        page = {"data": items[off:off + lim]}
        if total:
            page["totalCount"] = len(items)
        return page
    return answer


API = "/proxy/network/integration/v1"


def gateway(**extra):
    d = {"type": "udm", "mac": "aa:bb:cc:00:00:01", "uptime": 1000,
         "wan1": {"rx_bytes": 1000000, "tx_bytes": 500000},
         "system-stats": {"cpu": "12.5", "mem": "40"},
         "sys_stats": {"mem_total": 4000000000, "mem_used": 3000000000},
         "port_table": [{"port_idx": 1, "up": True}, {"port_idx": 2, "up": False}]}
    d.update(extra)
    return d


def poe_switch(mac, watts, budget=None, name="Switch"):
    ports = [{"port_idx": i + 5, "up": True, "port_poe": True, "poe_power": str(w)}
             for i, w in enumerate(watts)]
    d = {"type": "usw", "mac": mac, "name": name, "port_table": ports}
    if budget is not None:
        d["total_max_power"] = budget
    return d


def standard_api(sites=("default",), health=None, devices=None, clients=None):
    api = FakeAPI()
    site_items = [{"id": f"id-{s}", "internalReference": s} for s in sites]
    api.add(API + "/sites", paged(site_items))
    for s in sites:
        api.add(f"{API}/sites/id-{s}/clients",
                paged(clients if clients is not None else [{"type": "WIRED"}, {"type": "WIRELESS"}]))
        api.add(f"/proxy/network/api/s/{s}/stat/health",
                (health or {}).get(s, {"data": [{"subsystem": "www", "status": "ok",
                                                 "latency": 20, "drops": 3}]}))
        api.add(f"/proxy/network/api/s/{s}/stat/device",
                {"meta": {"rc": "ok"}, "data": (devices or {}).get(s, [gateway()] if s == sites[0] else [])})
    return api


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="unifi-rrd-test-")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        wrapper = os.path.join(self.bin, "rrdtool")
        with open(wrapper, "w") as fh:
            fh.write(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_RRDTOOL}" "$@"\n')
        os.chmod(wrapper, 0o755)
        self.rrdlog = os.path.join(self.tmp, "rrd.log")
        self.env = mock.patch.dict(os.environ, {
            "PATH": self.bin + os.pathsep + os.environ.get("PATH", ""),
            "FAKE_RRD_LOG": self.rrdlog, "UNIFI_RRD_CONF": os.path.join(self.tmp, "none.conf")})
        self.env.start()
        os.environ.pop("FAKE_RRD_FAIL", None)
        os.environ.pop("FAKE_RRD_FAIL_AFTER_ROWS", None)
        self.m = load_module()
        self.data = os.path.join(self.tmp, "data")
        self.web = os.path.join(self.tmp, "web")
        os.makedirs(self.data)
        os.makedirs(self.web)
        m = self.m
        for k, f in (("RRD_FILE", "router.rrd"), ("POE_RRD_FILE", "poe.rrd"),
                     ("FLOWS_RRD_FILE", "flows.rrd"), ("INTERNET_RRD_FILE", "internet.rrd"),
                     ("APPS_RRD_FILE", "apps.rrd")):
            setattr(m, k, os.path.join(self.data, f))
        m.WEB_DIR = self.web
        m.PING_TARGET = ""
        m.SERVER_PAGE = 0
        m.DIRIGERA_HUB = ""
        m.DASHBOARD_DATA = "off"

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rows(self, path):
        with open(path + ".fake.json") as fh:
            return json.load(fh)["rows"]

    def use(self, api):
        self.m.get_json = api.get_json
        return api


# ------------------------------------------------------------- numbers --

class NumberTests(Base):
    def test_valid_and_invalid_numbers(self):
        num, cnt = self.m.num, self.m.cnt
        self.assertEqual(num("12.5"), 12.5)
        self.assertEqual(num(3), 3.0)
        for bad in (None, "", "abc", float("nan"), "nan", float("inf"), "-inf", "1e999", True, [], {}):
            self.assertIsNone(num(bad), bad)
        self.assertIsNone(cnt(-1))
        self.assertIsNone(cnt("-0.5"))
        self.assertEqual(cnt(0), 0.0)
        self.assertIsNone(num(101, lo=0, hi=100))
        self.assertEqual(num(100, lo=0, hi=100), 100.0)


# -------------------------------------------------------------- config --

class ConfigTests(Base):
    def write_conf(self, text):
        path = os.path.join(self.tmp, "unifi-rrd.conf")
        with open(path, "w") as fh:
            fh.write(text)
        self.m.CONFIG_FILE = path
        return path

    def base_conf(self):
        return (f"CONSOLE = https://192.168.1.1\nFINGERPRINT = {'AB:' * 31}AB\n"
                f"API_KEY_FILE = {self.tmp}/api.key\nWEB_DIR = {self.web}\n"
                f"RRD_FILE = {self.data}/router.rrd\n")

    def test_valid_file_with_quotes_and_comments(self):
        self.write_conf("# comment\n\n" + self.base_conf() + 'TITLE = "Hemma"\nPOE_BUDGET = None\n'
                        "INTERNET_DOWN_MBIT = 250\n")
        self.m.load_config()
        self.assertEqual(self.m.TITLE, "Hemma")
        self.assertIsNone(self.m.POE_BUDGET)
        self.assertEqual(self.m.INTERNET_DOWN_MBIT, 250)

    def test_unknown_setting(self):
        self.write_conf(self.base_conf() + "BOGUS = 1\n")
        with self.assertRaisesRegex(self.m.Fail, "unknown setting 'BOGUS'"):
            self.m.load_config()

    def test_bad_values(self):
        cases = [("CONSOLE = http://192.168.1.1", "CONSOLE"),
                 ("CONSOLE = https://bad host", "CONSOLE"),
                 ("CONSOLE = https://192.168.1.1/x?y", "CONSOLE"),
                 ("GRAPH_WIDTH = 10", "GRAPH_WIDTH"),
                 ("GRAPH_WIDTH = abc", "GRAPH_WIDTH"),
                 ("PING_TARGET = -f", "PING_TARGET"),
                 ("RRD_FILE = relative/router.rrd", "RRD_FILE"),
                 ("FINGERPRINT = nothex", "FINGERPRINT"),
                 ("TITLE = " + "x" * 81, "TITLE"),
                 ("SERVER_INTERFACES = eth0;rm", "SERVER_INTERFACES"),
                 ("DIRIGERA_HUB = not a host!", "DIRIGERA_HUB")]
        for line, key in cases:
            with self.subTest(line=line):
                self.m = load_module()
                self.write_conf(self.base_conf() + line + "\n")
                with self.assertRaisesRegex(self.m.Fail, key):
                    self.m.load_config()

    def test_validate_option_for_the_installers(self):
        def run(*args):
            return subprocess.run([sys.executable, SCRIPT, "--validate", *args],
                                  capture_output=True, text=True).returncode
        self.assertEqual(run("CONSOLE", "https://192.168.1.1"), 0)
        self.assertEqual(run("CONSOLE", "https://10.0.0.1:8443"), 0)
        self.assertEqual(run("CONSOLE", "192.168.1.1"), 1)
        self.assertEqual(run("TITLE", "Hemma <b>"), 0)
        self.assertEqual(run("TITLE", ""), 1)
        self.assertEqual(run("INTERNET_DOWN_MBIT", "250"), 0)
        self.assertEqual(run("INTERNET_DOWN_MBIT", "abc"), 1)
        self.assertEqual(run("PING_TARGET", "--help"), 1)
        self.assertEqual(run("NOPE", "1"), 1)


# --------------------------------------------------------- pagination --

class PaginationTests(Base):
    def get_all(self, answer):
        api = FakeAPI()
        api.add("/x", answer)
        self.use(api)
        return self.m.get_all("/x", "key"), api

    def test_several_pages(self):
        items = [{"id": i} for i in range(450)]
        got, api = self.get_all(paged(items))
        self.assertEqual(got, items)
        self.assertEqual(len(api.calls), 3)

    def test_no_total_count_stops_at_a_short_page(self):
        items = [{"id": i} for i in range(250)]
        got, _ = self.get_all(paged(items, total=False))
        self.assertEqual(len(got), 250)

    def test_incomplete_list_fails(self):
        def answer(path, post):
            return {"data": [] if "offset=200" in path else [{"id": i} for i in range(200)],
                    "totalCount": 500}
        with self.assertRaisesRegex(self.m.Fail, "incomplete"):
            self.get_all(answer)

    def test_pagination_that_does_not_advance_fails(self):
        with self.assertRaisesRegex(self.m.Fail, "does not advance"):
            self.get_all(lambda p, q: {"data": [{"id": i} for i in range(200)]})

    def test_endless_pagination_is_stopped(self):
        counter = iter(range(10 ** 6))

        def answer(path, post):
            n = next(counter)
            return {"data": [{"id": n * 1000 + i} for i in range(200)]}
        with self.assertRaisesRegex(self.m.Fail, "more than"):
            self.get_all(answer)

    def test_bad_answers(self):
        for answer, msg in (({"data": "x"}, "no list"), ({"data": [1, 2]}, "no list"),
                            ({"data": [], "totalCount": -1}, "totalCount"),
                            ({"data": [], "totalCount": "5"}, "totalCount")):
            with self.subTest(answer=answer):
                with self.assertRaisesRegex(self.m.Fail, msg):
                    self.get_all(answer)


# ------------------------------------------------------------ collect --

class CollectTests(Base):
    def test_successful_collection(self):
        self.use(standard_api())
        v = self.m.collect("key")
        self.assertEqual((v["rx"], v["tx"]), (1000000, 500000))
        self.assertEqual(v["cpu"], 12.5)
        self.assertEqual(v["mem_total"], 4e9)
        self.assertEqual(v["mem_used"], 1.6e9)   # the UI's percentage wins over mem_used
        self.assertEqual((v["wired"], v["wireless"]), (1, 1))
        self.assertEqual(v["internet_up"], 100)
        self.assertEqual(v["latency"], 20)
        self.assertEqual(v["drops"], 3)
        self.assertEqual((v["ports_total"], v["ports_used"]), (2, 1))
        self.assertEqual(v["wan_ports"], ["aa:bb:cc:00:00:01/wan1"])

    def test_multiple_sites_add_up(self):
        api = standard_api(sites=("default", "home2"),
                           devices={"default": [gateway()], "home2": [gateway(mac="aa:bb:cc:00:00:02")]})
        self.use(api)
        v = self.m.collect("key")
        self.assertEqual(v["wired"], 2)
        self.assertEqual(v["rx"], 2000000)
        self.assertEqual(v["gateways"], 2)
        self.assertEqual(v["drops"], 6)

    def health_of(self, per_site):
        api = standard_api(sites=tuple(per_site), health=per_site)
        self.use(api)
        self.m._RUN_CACHE.clear()   # each real run is its own process
        return self.m.collect("key")

    def www(self, status, **kw):
        return {"data": [dict(subsystem="www", status=status, **kw)]}

    def test_down_wins_over_up(self):
        for order in (("a", "b"), ("b", "a")):
            per = {order[0]: self.www("error"), order[1]: self.www("ok", latency=10, drops=1)}
            self.assertEqual(self.health_of(per)["internet_up"], 0, order)

    def test_unknown_status_stays_unknown(self):
        self.assertIsNone(self.health_of({"default": self.www("unknown")})["internet_up"])
        self.assertIsNone(self.health_of({"default": {"data": []}})["internet_up"])

    def test_missing_health_answer_is_not_an_outage(self):
        v = self.health_of({"default": self.m.Fail("HTTP 500")})
        self.assertIsNone(v["internet_up"])
        self.assertIsNone(v["drops"])
        v = self.health_of({"a": self.www("ok", drops=2), "b": self.m.Fail("timeout")})
        self.assertIsNone(v["internet_up"])     # one site unreadable: unknown, not up
        self.assertIsNone(v["drops"])           # a partial sum would look like a jump

    def test_site_without_gateway_does_not_hide_the_one_with_it(self):
        v = self.health_of({"a": {"data": []}, "b": self.www("warning", latency=30, drops=1)})
        self.assertEqual(v["internet_up"], 100)
        self.assertEqual(v["latency"], 30)

    def test_drops_need_every_site(self):
        v = self.health_of({"a": self.www("ok", drops=2), "b": self.www("ok")})
        self.assertIsNone(v["drops"])

    def test_poe_over_several_switches_and_none_without_poe(self):
        devices = {"default": [gateway(), poe_switch("aa:00:00:00:00:01", [5, 2.5], budget=52),
                               poe_switch("aa:00:00:00:00:02", [1], name="Second"),
                               {"type": "usw", "mac": "aa:00:00:00:00:03",
                                "port_table": [{"port_idx": 1, "up": True, "port_poe": False}]}]}
        self.use(standard_api(devices=devices))
        v = self.m.collect("key")
        self.assertEqual(v["switches"], 2)
        self.assertAlmostEqual(v["poe"], 8.5)
        self.assertEqual(v["poe_budget"], 52)
        self.assertEqual(len(v["poe_ports"]), 3)

    def test_no_poe_switch_means_unknown_not_zero(self):
        self.use(standard_api())
        v = self.m.collect("key")
        self.assertIsNone(v["poe"])
        self.assertIsNone(v["poe_budget"])

    def test_invalid_numbers_are_dropped(self):
        bad = gateway(wan1={"rx_bytes": -5, "tx_bytes": 10}, wan2={"rx_bytes": 7, "tx_bytes": 3},
                      **{"system-stats": {"cpu": "NaN", "mem": "250"}},
                      sys_stats={"mem_total": "inf", "mem_used": 1})
        devices = {"default": [bad, poe_switch("aa:00:00:00:00:01", ["nan", -3, 4])]}
        self.use(standard_api(devices=devices))
        v = self.m.collect("key")
        self.assertEqual((v["rx"], v["tx"]), (7, 3))           # the invalid wan1 is left out
        self.assertEqual(v["wan_ports"], ["aa:bb:cc:00:00:01/wan2"])
        self.assertIsNone(v["cpu"])
        self.assertIsNone(v["mem_total"])
        self.assertEqual(v["poe"], 4)

    def test_device_list_refused(self):
        api = standard_api()
        api.add("/proxy/network/api/s/default/stat/device", {"meta": {"rc": "error", "msg": "api.err.NoPermission"}})
        self.use(api)
        with self.assertRaisesRegex(self.m.Fail, "NoPermission"):
            self.m.collect("key")


# ------------------------------------------------------- HTTP and TLS --

def make_cert(folder):
    key, crt = os.path.join(folder, "k.pem"), os.path.join(folder, "c.pem")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key,
                    "-out", crt, "-days", "1", "-subj", "/CN=test"], check=True, capture_output=True)
    return key, crt


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/slow":
            time.sleep(3)
        if self.headers.get("X-API-KEY") != "secret-key":
            return self.reply(401, b"{}")
        code, body = {"/ok": (200, b'{"a": 1}'), "/list": (200, b"[1, 2]"),
                      "/403": (403, b"{}"), "/404": (404, b"{}"), "/302": (302, b""),
                      "/500": (500, b"oops"), "/429": (429, b"{}"), "/notjson": (200, b"<html>"),
                      "/big": (200, b'{"x": "' + b"y" * 5000 + b'"}'), "/slow": (200, b"{}")}.get(p, (404, b""))
        self.reply(code, body)

    def reply(self, code, body):
        self.send_response(code)
        if code == 302:
            self.send_header("Location", "/login")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed to make a test certificate")
class HttpTests(Base):
    @classmethod
    def setUpClass(cls):
        cls.certdir = tempfile.mkdtemp()
        key, crt = make_cert(cls.certdir)
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.server.handle_error = lambda *a: None   # clients that hang up on purpose (timeout test)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        cls.server.socket = ctx.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"https://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        shutil.rmtree(cls.certdir, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.m.CONSOLE = self.url
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.m.print_fingerprint(self.url)
        self.m.FINGERPRINT = out.getvalue().strip()

    def test_ok(self):
        self.assertEqual(self.m.get_json("/ok", "secret-key"), {"a": 1})

    def test_errors(self):
        cases = [("/ok", "wrong-key", "refused the API key \\(HTTP 401\\)"),
                 ("/403", "secret-key", "refused the API key \\(HTTP 403\\)"),
                 ("/404", "secret-key", "HTTP 404"), ("/302", "secret-key", "redirected"),
                 ("/429", "secret-key", "HTTP 429"), ("/500", "secret-key", "HTTP 500"),
                 ("/notjson", "secret-key", "not answer with JSON"), ("/list", "secret-key", "not a JSON object")]
        for path, key, msg in cases:
            with self.subTest(path=path):
                with self.assertRaisesRegex(self.m.Fail, msg) as cm:
                    self.m.get_json(path, key)
                self.assertNotIn("secret-key", str(cm.exception))

    def test_answer_too_large(self):
        self.m.MAX_BYTES = 1000
        with self.assertRaisesRegex(self.m.Fail, "larger than"):
            self.m.get_json("/big", "secret-key")

    def test_certificate_mismatch(self):
        self.m.FINGERPRINT = "00" * 32
        with self.assertRaisesRegex(self.m.Fail, "does not match FINGERPRINT"):
            self.m.get_json("/ok", "secret-key")

    def test_missing_fingerprint_is_refused(self):
        self.m.FINGERPRINT = ""
        with self.assertRaisesRegex(self.m.Fail, "FINGERPRINT is not set"):
            self.m.get_json("/ok", "secret-key")

    def test_timeout(self):
        self.m.TIMEOUT = 1
        with self.assertRaisesRegex(self.m.Fail, "within 1 seconds|timed out"):
            self.m.get_json("/slow", "secret-key")

    def test_connection_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self.m.CONSOLE = f"https://127.0.0.1:{port}"
        with self.assertRaisesRegex(self.m.Fail, "cannot connect"):
            self.m.get_json("/ok", "secret-key")


# ----------------------------------------------------- flows checkpoint --

class FlowsTests(Base):
    def setUp(self):
        super().setUp()
        api = standard_api()
        api.add("/proxy/network/v2/api/site/default/traffic-flows",
                lambda p, post: {"total_element_count": {"low": 30, "medium": 2, "high": 1}[post["risk"][0]]})
        self.api = self.use(api)
        self.m.create_flows_rrd()
        self.t0 = self.m.rrd_last(self.m.FLOWS_RRD_FILE)

    def test_window_starts_where_the_rrd_ends(self):
        w = self.m.flows_window(now=self.t0 + 400)
        self.assertEqual(w, (self.t0, self.t0 + 400 - self.m.FLOW_DELAY))
        self.m.update_flows_rrd(self.m.collect_flows("key", w))
        self.assertEqual(self.m.rrd_last(self.m.FLOWS_RRD_FILE), w[1])
        w2 = self.m.flows_window(now=self.t0 + 700)
        self.assertEqual(w2[0], w[1])                       # no overlap, no gap

    def test_second_run_right_away_counts_nothing(self):
        w = self.m.flows_window(now=self.t0 + 400)
        self.m.update_flows_rrd(self.m.collect_flows("key", w))
        self.assertIsNone(self.m.flows_window(now=self.t0 + 420))

    def test_failed_write_does_not_advance(self):
        w = self.m.flows_window(now=self.t0 + 400)
        c = self.m.collect_flows("key", w)
        os.environ["FAKE_RRD_FAIL"] = "update"
        with self.assertRaises(self.m.Fail):
            self.m.update_flows_rrd(c)
        del os.environ["FAKE_RRD_FAIL"]
        self.assertEqual(self.m.rrd_last(self.m.FLOWS_RRD_FILE), self.t0)
        self.assertEqual(self.m.flows_window(now=self.t0 + 700)[0], self.t0)   # retried, not lost

    def test_crash_after_the_write_does_not_count_twice(self):
        w = self.m.flows_window(now=self.t0 + 400)
        self.m.update_flows_rrd(self.m.collect_flows("key", w))
        os.remove(os.path.join(self.data, "flows.state"))   # as if the run stopped there
        self.assertEqual(self.m.flows_window(now=self.t0 + 700)[0], w[1])
        self.assertEqual(len(self.rows(self.m.FLOWS_RRD_FILE)), 1)

    def test_long_gap_restarts_the_window(self):
        w = self.m.flows_window(now=self.t0 + 5 * 3600)
        self.assertEqual(w[1] - w[0], self.m.STEP)

    def test_counts_are_scaled_to_five_minutes(self):
        w = (self.t0, self.t0 + 600)
        self.m.update_flows_rrd(self.m.collect_flows("key", w))
        row = self.rows(self.m.FLOWS_RRD_FILE)[0]["v"]
        self.assertEqual(float(row["low"]), 15.0)

    def test_bad_flow_answer(self):
        self.api.add("/proxy/network/v2/api/site/default/traffic-flows", {"total_element_count": -1})
        with self.assertRaisesRegex(self.m.Fail, "flows"):
            self.m.collect_flows("key", (self.t0, self.t0 + 300))


# ------------------------------------------------------ apps checkpoint --

class AppsTests(Base):
    def setUp(self):
        super().setUp()
        api = standard_api()
        api.add("/proxy/network/v2/api/site/default/traffic",
                {"total_usage_by_app": [{"category": 4, "total_bytes": 3000},
                                        {"category": 20, "bytes_received": 600, "bytes_transmitted": 0},
                                        {"category": 999, "total_bytes": "nan"}]})
        self.api = self.use(api)
        self.m.create_apps_rrd()

    def test_buckets_and_groups(self):
        ends = self.m.apps_buckets()
        self.assertEqual(len(ends), self.m.APP_MAX_BUCKETS)
        self.assertTrue(all(e % 300 == 0 for e in ends))
        out = self.m.collect_apps("key", ends[:1])
        groups = out[0][1]
        self.assertEqual(groups["streaming"], 3000)
        self.assertEqual(groups["protocols"], 600)
        self.assertEqual(groups["other"], 0)                 # the NaN entry adds nothing

    def test_partial_write_then_retry_stores_each_bucket_once(self):
        ends = self.m.apps_buckets()[:3]
        data = self.m.collect_apps("key", ends)
        os.environ["FAKE_RRD_FAIL_AFTER_ROWS"] = "1"
        with self.assertRaises(self.m.Fail):
            self.m.update_apps_rrd(data)
        del os.environ["FAKE_RRD_FAIL_AFTER_ROWS"]
        self.assertEqual(self.m.rrd_last(self.m.APPS_RRD_FILE), ends[0])
        nxt = self.m.apps_buckets()
        self.assertEqual(nxt[0], ends[1])                    # carries on after the stored one
        self.m.update_apps_rrd(data)                         # a full retry is also safe
        self.assertEqual([r["t"] for r in self.rows(self.m.APPS_RRD_FILE)], ends)

    def test_missing_app_list_is_an_error_not_zero(self):
        self.api.add("/proxy/network/v2/api/site/default/traffic", {"client_usage_by_app": []})
        with self.assertRaisesRegex(self.m.Fail, "no app list"):
            self.m.collect_apps("key", self.m.apps_buckets()[:1])


# ---------------------------------------------------------- data usage --

class UsageTests(Base):
    def setUp(self):
        super().setUp()
        self.use(standard_api())
        self.t = time.time() - 3600

    def run_at(self, t, rx, tx):
        with mock.patch.object(self.m, "time", Clock(t)):
            self.m.update_usage("key", {"rx": rx, "tx": tx, "uptime": 1000})

    def days_total(self):
        with open(os.path.join(self.data, "usage-days.json")) as fh:
            return sum(r[0] + r[1] for r in json.load(fh).values())

    def usage_rows(self):
        return self.rows(os.path.join(self.data, "usage.rrd"))

    def test_counting(self):
        self.run_at(self.t, 1000, 100)
        self.run_at(self.t + 300, 4000, 400)
        self.assertEqual(self.days_total(), 3300)
        self.assertEqual(len(self.usage_rows()), 1)

    def test_counter_reset_is_not_counted(self):
        self.run_at(self.t, 5000, 500)
        self.run_at(self.t + 300, 100, 10)                    # gateway restarted
        self.run_at(self.t + 600, 400, 40)
        self.assertEqual(self.days_total(), 330)

    def test_failed_write_is_counted_once_later(self):
        self.run_at(self.t, 1000, 100)
        os.environ["FAKE_RRD_FAIL"] = "update"
        with self.assertRaises(self.m.Fail):
            self.run_at(self.t + 300, 2000, 200)
        del os.environ["FAKE_RRD_FAIL"]
        self.run_at(self.t + 600, 3000, 300)
        self.assertEqual(self.days_total(), 2200)
        self.assertEqual(len(self.usage_rows()), 1)

    def snapshot(self):
        return {f: read(os.path.join(self.data, f)) for f in ("usage.state", "usage-days.json")}

    def restore(self, snap, files):
        for f in files:
            with open(os.path.join(self.data, f), "w") as fh:
                fh.write(snap[f])

    def test_crash_after_rrd_write_is_not_counted_twice(self):
        for lost in (("usage.state",), ("usage.state", "usage-days.json")):
            with self.subTest(lost=lost):
                shutil.rmtree(self.data)
                os.makedirs(self.data)
                self.run_at(self.t, 1000, 100)
                snap = self.snapshot()
                self.run_at(self.t + 300, 2000, 200)
                self.restore(snap, lost)                     # the run stopped before saving these
                self.run_at(self.t + 600, 3000, 300)
                self.run_at(self.t + 900, 4000, 400)
                self.assertEqual(len(self.usage_rows()), 2)
                total = self.days_total()
                self.assertLessEqual(total, 3300)            # never more than really used
                self.assertGreaterEqual(total, 1100)

    def test_unreadable_state_keeps_the_counted_days(self):
        self.run_at(self.t, 1000, 100)
        self.run_at(self.t + 300, 2000, 200)
        with open(os.path.join(self.data, "usage.state"), "w") as fh:
            fh.write("{not json")
        self.run_at(self.t + 600, 3000, 300)                  # baseline again, nothing counted
        self.run_at(self.t + 900, 4000, 400)
        self.assertEqual(self.days_total(), 2200)             # the first 1100 is still there
        kept = [f for f in os.listdir(self.data) if f.startswith("usage.state.bak-")]
        self.assertEqual(len(kept), 1)
        self.assertTrue(os.path.exists(os.path.join(self.data, "usage.rrd")))

    def test_deleted_state_keeps_old_files_aside(self):
        self.run_at(self.t, 1000, 100)
        self.run_at(self.t + 300, 2000, 200)
        os.remove(os.path.join(self.data, "usage.state"))     # the documented way to start again
        self.run_at(self.t + 600, 3000, 300)
        names = os.listdir(self.data)
        self.assertTrue(any(f.startswith("usage-days.json.bak-") for f in names))
        self.assertTrue(any(f.startswith("usage.rrd.bak-") for f in names))

    def test_old_files_are_kept_aside_not_deleted(self):
        old = os.path.join(self.data, "usage.rrd")
        with open(old, "w") as fh:
            fh.write("old data")
        self.run_at(self.t, 1000, 100)
        backups = [f for f in os.listdir(self.data) if f.startswith("usage.rrd.bak-")]
        self.assertEqual(len(backups), 1)
        with open(os.path.join(self.data, backups[0])) as fh:
            self.assertEqual(fh.read(), "old data")


class HistoryEstimateTests(Base):
    """Earlier days estimated from Traffic Identification, only when the share
    of the WAN traffic it sees is steady over the first full counted days."""

    def setUp(self):
        super().setUp()
        self.api = self.use(standard_api())
        self.share = {}                # day -> share of WAN traffic TI sees (default 0.5)
        self.api.add("/proxy/network/v2/api/site/default/traffic", self.ti_answer)
        today = datetime.date.today()
        self.day = lambda n: (today - datetime.timedelta(days=n)).isoformat()

    def ti_answer(self, path, post):
        q = dict(p.split("=") for p in path.split("?", 1)[1].split("&"))
        d = datetime.date.fromtimestamp(int(q["start"]) / 1000).isoformat()
        share = self.share.get(d, 0.5)
        # 1 GB down and 0.2 GB up on the WAN each day; TI sees `share` of it.
        return {"total_usage_by_app": [
            {"category": 4, "bytes_received": 1e9 * share, "bytes_transmitted": 0.2e9 * share},
            {"category": 20, "bytes_received": 0, "bytes_transmitted": 0}]}

    def state(self, full_days):
        first = self.m._day_start(self.day(full_days + 1)) + 12 * 3600   # counting began at noon
        days = {self.day(n): [1e9, 0.2e9, "counted"] for n in range(1, full_days + 1)}
        days[self.day(full_days + 1)] = [0.5e9, 0.1e9, "counted"]
        st = {"v": self.m.USAGE_VERSION, "first": first, "fill": {}}
        return st, days

    def fill(self, st, days):
        self.m.FILL_DAYS = 10
        for _ in range(5):
            self.m.fill_history("key", {}, st, days)
        return st["fill"]

    def test_waits_for_three_full_days(self):
        st, days = self.state(2)
        f = self.fill(st, days)
        self.assertNotIn("status", f)
        self.assertIn("2 so far", f["note"])

    def test_steady_share_fills_earlier_days_scaled_up(self):
        st, days = self.state(3)
        f = self.fill(st, days)
        self.assertEqual(f["status"], "done", f.get("note"))
        self.assertAlmostEqual(f["factor"][0], 2.0)
        old = days[self.day(8)]
        self.assertEqual(old[2], "estimate")
        self.assertAlmostEqual(old[0], 1e9)          # 0.5 GB seen x 2 = the real 1 GB
        self.assertIn("50%, 50%, 50%", f["note"])
        self.assertEqual(days[self.day(2)][2], "counted")   # counted days are left alone
        self.assertTrue(os.path.exists(os.path.join(self.data, "usage-history.rrd")))

    def test_share_that_jumps_is_not_used(self):
        st, days = self.state(3)
        self.share[self.day(2)] = 0.9
        f = self.fill(st, days)
        self.assertEqual(f["status"], "skipped")
        self.assertIn("not steady", f["note"])
        self.assertFalse(any(r[2] == "estimate" for r in days.values()))

    def test_too_small_a_share_is_not_used(self):
        st, days = self.state(3)
        self.share.update({self.day(n): 0.1 for n in range(1, 12)})
        self.assertEqual(self.fill(st, days)["status"], "skipped")

    def test_old_skipped_result_is_compared_again(self):
        st, days = self.state(3)
        st["fill"] = {"method": "counted", "status": "skipped",
                      "note": "Traffic Identification differs too much (53% and 50% of it)"}
        self.assertEqual(self.fill(st, days)["status"], "done")


# -------------------------------------------- APs, router, internet RRD --

def router_values(**kw):
    v = dict(rx=1000, tx=100, cpu=10.0, mem_used=1e9, mem_total=4e9, wired=1, wireless=2, vpn=0,
             wan_ports=["gw/wan1"], poe=None, poe_budget=None, poe_ports={}, poe_port_names={},
             aps={}, ap_names={}, latency=12.0, internet_up=100, drops=4, loss=0.0)
    v.update(kw)
    return v


class StorageTests(Base):
    def test_missing_values_are_stored_as_unknown(self):
        self.m.create_rrd()
        self.m.create_poe_rrd()
        self.m.update_rrd(router_values(cpu=None, mem_used=None))
        self.m.update_poe_rrd(router_values())
        row = self.rows(self.m.RRD_FILE)[-1]["v"]
        self.assertEqual((row["cpu"], row["mem_used"]), ("U", "U"))
        self.assertEqual(self.rows(self.m.POE_RRD_FILE)[-1]["v"], {"poe": "U", "poe_budget": "U"})

    def test_wan_port_change_stores_unknown_once(self):
        self.m.create_rrd()
        self.m.update_rrd(router_values())
        time.sleep(1.1)
        self.m.update_rrd(router_values(rx=5000, wan_ports=["gw/wan1", "gw/wan2"]))
        time.sleep(1.1)
        self.m.update_rrd(router_values(rx=6000, wan_ports=["gw/wan1", "gw/wan2"]))
        rows = self.rows(self.m.RRD_FILE)
        self.assertEqual([r["v"]["rx"] for r in rows], ["1000", "U", "6000"])

    def test_counters_get_an_upper_limit_and_keep_history(self):
        self.m.create_rrd()
        self.m.update_rrd(router_values())
        with open(self.m.RRD_FILE + ".fake.json") as fh:
            ds = {d["name"]: d for d in json.load(fh)["ds"]}
        self.assertEqual(ds["rx"]["max"], str(self.m.WAN_MAX_BYTES))
        self.assertEqual(len(self.rows(self.m.RRD_FILE)), 1)

    def test_old_internet_rrd_gets_the_loss_column(self):
        self.m.rrdtool("create", self.m.INTERNET_RRD_FILE, "--step", 300,
                       "DS:latency:GAUGE:600:0:U", "DS:up:GAUGE:600:0:100", "DS:drops:DERIVE:600:0:U",
                       "RRA:AVERAGE:0.5:1:10")
        self.m.update_internet_rrd(router_values())
        self.assertIn("loss", self.m._rrd_ds(self.m.INTERNET_RRD_FILE))

    def ap_values(self, counter, live=123.0):
        return router_values(aps={"apx": (counter, "vap", live)}, ap_names={"apx": "AP"})

    def test_ap_state_is_saved_only_after_the_rrd_write(self):
        os.environ["FAKE_RRD_FAIL"] = "aps.rrd"
        with self.assertRaises(self.m.Fail):
            self.m.update_ap_rrd(self.ap_values(1000))
        del os.environ["FAKE_RRD_FAIL"]
        self.assertFalse(os.path.exists(os.path.join(self.data, "aps.state")))

    def test_ap_state_older_than_the_rrd_is_not_trusted(self):
        self.m.update_ap_rrd(self.ap_values(1000))
        state = os.path.join(self.data, "aps.state")
        snap = read(state)
        time.sleep(2.1)
        self.m.update_ap_rrd(self.ap_values(31000))
        with open(state, "w") as fh:
            fh.write(snap)                                    # crash: state not saved
        time.sleep(1.1)
        self.m.update_ap_rrd(self.ap_values(61000, live=77.0))
        self.assertEqual(float(self.rows(self.m._ap_rrd())[-1]["v"]["apx"]), 77.0)

    def test_ap_rate_from_the_running_total(self):
        self.m.update_ap_rrd(self.ap_values(1000))
        time.sleep(2.1)
        self.m.update_ap_rrd(self.ap_values(31000, live=77.0))
        rate = float(self.rows(self.m._ap_rrd())[-1]["v"]["apx"])
        self.assertTrue(9000 < rate < 16000, rate)          # 30000 bytes over about 2 s


# -------------------------------------------------------------- HTML --

class HtmlTests(Base):
    def test_title_and_names_are_escaped(self):
        m = self.m
        m.TITLE = '<script>alert("x")</script>'
        m.SERVER_PAGE = 1
        m.DIRIGERA_HUB = "192.168.1.50"
        with open(os.path.join(self.data, "ikea-status.json"), "w") as fh:
            json.dump({"time": int(time.time()), "devices": [
                {"name": "<img src=x onerror=1>", "room": "<b>room", "kind": "plug", "reachable": True,
                 "on": True, "readings": ["5 W"], "battery": 10}]}, fh)
        with open(os.path.join(self.data, "server-status.json"), "w") as fh:
            json.dump({"host": "<i>ghost</i>", "uptime": 100, "cpu": 1, "mem": [1, 2],
                       "disks": {}, "temps": {}}, fh)
        with open(os.path.join(self.data, "machines.json"), "w") as fh:
            json.dump({"order": ["vps"], "machines": {"vps": {"title": "<u>VPS</u>", "online": False,
                                                               "error": "<x>"}}}, fh)
        m.write_pages("Updated <now>")
        pages = {f: read(os.path.join(self.web, f)) for f in os.listdir(self.web) if f.endswith(".html")}
        self.assertIn("index.html", pages)
        for name, text in pages.items():
            for raw in ("<script>", "<img src=x", "<b>room", "<i>ghost", "<u>VPS", "<x>", "<now>"):
                self.assertNotIn(raw, text, f"{raw} unescaped in {name}")
        self.assertIn("&lt;script&gt;", pages["index.html"])

    def test_graphs_are_readable_by_the_web_server_whatever_the_umask(self):
        self.m.create_rrd()
        old = os.umask(0o077)
        try:
            self.m.draw("cpu", "CPU", "day", "Day", 86400)
        finally:
            os.umask(old)
        self.assertEqual(os.stat(os.path.join(self.web, "cpu-day.png")).st_mode & 0o777, 0o644)

    def test_failed_graph_leaves_no_temporary_file(self):
        self.m.create_rrd()
        os.environ["FAKE_RRD_FAIL"] = "graph"
        with self.assertRaises(self.m.Fail):
            self.m.draw("cpu", "CPU", "day", "Day", 86400)
        del os.environ["FAKE_RRD_FAIL"]
        self.assertEqual([f for f in os.listdir(self.web) if ".tmp" in f], [])

    def test_legend_text_is_safe_for_rrdtool(self):
        self.assertEqual(self.m.legend("a:b\\c\nd", 0), "a b/c d")
        self.assertEqual(len(self.m.legend("x" * 50, 24)), 24)

    def test_failed_poll_shows_no_details_on_the_page(self):
        m = self.m
        m.read_key = lambda: "key"

        def boom(key):
            raise m.Fail("cannot connect to 10.1.2.3: secret detail")
        m.collect = boom
        m.get_json = FakeAPI().get_json
        health = m.Health()
        with contextlib.redirect_stderr(io.StringIO()):
            m.run(False, health)
        page = read(os.path.join(self.web, "network.html"))
        self.assertIn("Last poll failed at", page)
        self.assertNotIn("10.1.2.3", page)
        self.assertIn("cannot connect", health.h["UniFi"]["error"])


# --------------------------------------------------------- Dashboard --

class DashboardTests(Base):
    def test_only_files_inside_the_data_folder(self):
        dash = os.path.join(self.tmp, "dash")
        os.makedirs(os.path.join(dash, "servers"))
        outside = os.path.join(self.tmp, "outside.json")
        env = {"collected": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "error": None,
               "data": {"hostname": "vps1", "uptime_seconds": 10, "cpu": {"usage_percent": 5},
                        "memory": {"total_bytes": 10, "used_bytes": 5}, "disks": [], "network": []}}
        for path in (outside, os.path.join(dash, "servers", "ok.json")):
            with open(path, "w") as fh:
                json.dump(env, fh)
        os.symlink(outside, os.path.join(dash, "servers", "link.json"))
        mods = [{"type": "server", "id": i, "file": f} for i, f in
                (("a", "../outside.json"), ("b", outside), ("c", "servers/link.json"), ("ok", "servers/ok.json"))]
        with open(os.path.join(dash, "index.json"), "w") as fh:
            json.dump({"modules": mods}, fh)
        self.m.DASHBOARD_DATA = dash
        got = self.m.collect_machines()
        self.assertEqual(list(got), ["ok"])
        self.assertTrue(got["ok"]["online"])


# ------------------------------------------------------ health and logs --

class HealthTests(Base):
    def test_changes_are_reported_once(self):
        h = self.m.Health()
        h.fail("flows", "flows: HTTP 500")
        h.fail("flows", "flows: HTTP 500")
        self.assertEqual(h.changes, ["flows: HTTP 500"])
        h.save()
        h2 = self.m.Health()
        h2.fail("flows", "HTTP 500")
        self.assertEqual(h2.changes, [])                     # still the same error: no new mail
        h2.ok("flows")
        self.assertEqual(h2.changes, ["flows: working again"])

    def test_unexpected_errors_are_caught_and_recorded(self):
        h = self.m.Health()
        self.assertIsNone(self.m.step(h, "odd", lambda: {}["missing"]))
        self.assertIn("internal error: KeyError", h.h["odd"]["error"])

    def test_health_report(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.m.health_report(), 2)     # nothing has run yet
        self.assertIn("no run has finished", out.getvalue())


# ---------------------------------------------------- ping and root --

class PingTests(Base):
    def fake_ping(self, text):
        path = os.path.join(self.bin, "ping")
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\necho \"$@\" >> " + os.path.join(self.tmp, "ping.log") + "\ncat <<'EOF'\n" + text + "\nEOF\n")
        os.chmod(path, 0o755)

    def test_linux_and_openbsd_output(self):
        self.fake_ping("5 packets transmitted, 5 received, 0% packet loss, time 4005ms\n"
                       "rtt min/avg/max/mdev = 8.112/9.734/12.004/1.31 ms")
        self.assertEqual(self.m.ping("1.1.1.1"), (9.734, 0.0))
        self.fake_ping("5 packets transmitted, 3 packets received, 40.0% packet loss\n"
                       "round-trip min/avg/max/std-dev = 8.1/9.5/12.0/1.3 ms")
        self.assertEqual(self.m.ping("1.1.1.1"), (9.5, 40.0))

    def test_option_injection_is_refused(self):
        self.fake_ping("0% packet loss")
        self.assertEqual(self.m.ping("-f"), (None, None))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "ping.log")))


class RootGuardTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "only as root")
    def test_normal_run_as_root_is_refused(self):
        env = {k: v for k, v in os.environ.items() if k != "UNIFI_RRD_ALLOW_ROOT"}
        env["UNIFI_RRD_CONF"] = "/nonexistent.conf"
        r = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("do not run this as root", r.stderr)


# --------------------------------------------------------- installers --

class InstallerTests(unittest.TestCase):
    def test_shell_syntax(self):
        for f in ("install.sh", "install-openbsd.sh"):
            r = subprocess.run(["sh", "-n", os.path.join(ROOT, f)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{f}: {r.stderr}")

    def test_set_setting_changes_in_place(self):
        tmp = tempfile.mkdtemp()
        try:
            conf = os.path.join(tmp, "c.conf")
            with open(conf, "w") as fh:
                fh.write("# keep\nCONSOLE = https://old\nTITLE = Old\nPOE_BUDGET = 60\n")
            os.chmod(conf, 0o640)
            src = read(os.path.join(ROOT, "install.sh"))
            func = src[src.index("set_setting() {"):]
            func = func[:func.index("\n}\n") + 3]
            script = f'CONF="{conf}"\n{func}\nset_setting TITLE \'New \\\\ & <b>\'\nset_setting INTERNET_UP_MBIT 250\n'
            subprocess.run(["sh", "-c", script], check=True)
            self.assertEqual(read(conf),
                             "# keep\nCONSOLE = https://old\nTITLE = New \\\\ & <b>\nPOE_BUDGET = 60\n"
                             "INTERNET_UP_MBIT = 250\n")
            self.assertEqual(os.stat(conf).st_mode & 0o777, 0o640)
        finally:
            shutil.rmtree(tmp)

    def test_python_syntax(self):
        r = subprocess.run([sys.executable, "-m", "py_compile", SCRIPT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


# ------------------------------------------------------- real rrdtool --

@unittest.skipUnless(REAL_RRDTOOL, "the real rrdtool is not installed here")
class RealRrdtoolTests(unittest.TestCase):
    """With the real rrdtool: create every RRD, store values, check the
    checkpoints and draw every graph of every period."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.m = m = load_module()
        for k, f in (("RRD_FILE", "router.rrd"), ("POE_RRD_FILE", "poe.rrd"),
                     ("FLOWS_RRD_FILE", "flows.rrd"), ("INTERNET_RRD_FILE", "internet.rrd"),
                     ("APPS_RRD_FILE", "apps.rrd")):
            setattr(m, k, os.path.join(self.tmp, f))
        m.WEB_DIR = self.tmp
        m.INTERNET_DOWN_MBIT = m.INTERNET_UP_MBIT = 250

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_store_and_draw_everything(self):
        m = self.m
        m.create_missing_rrds()
        v = router_values(poe=12.0, poe_budget=52.0, poe_ports={"paaaa_5": 6.0},
                          poe_port_names={"paaaa_5": ["Switch", 5, "Port 5"]},
                          aps={"apx": (1000, "vap", 10.0)}, ap_names={"apx": "AP"})
        m.update_rrd(v)
        m.update_poe_rrd(v)
        m.update_ap_rrd(v)
        m.update_internet_rrd(v)
        end = m.rrd_last(m.FLOWS_RRD_FILE) + 300
        m.update_flows_rrd({"low": 3, "medium": 1, "high": 0, "total": 4, "seconds": 300, "end": end})
        self.assertEqual(m.rrd_last(m.FLOWS_RRD_FILE), end)
        ends = m.apps_buckets()[:2]
        m.update_apps_rrd([(e, {g[0]: 1000 for g in m.APP_GROUPS}) for e in ends])
        m.update_apps_rrd([(e, {g[0]: 1000 for g in m.APP_GROUPS}) for e in ends])   # retry is safe
        self.assertEqual(m.rrd_last(m.APPS_RRD_FILE), ends[-1])
        self.assertEqual(m.rrd_info(m.RRD_FILE)["rx"]["max"].split("e")[0].rstrip("0").rstrip("."), "1.25")
        errors = m.draw_due(True)
        self.assertEqual(errors, [])
        pngs = [f for f in os.listdir(self.tmp) if f.endswith(".png")]
        self.assertGreaterEqual(len(pngs), 4 * 9)


if __name__ == "__main__":
    unittest.main()
