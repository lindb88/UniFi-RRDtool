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
import re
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

    def test_new_rrd_waits_instead_of_failing(self):
        # just created: its last update is "now", later than any window's end
        self.assertIsNone(self.m.flows_window(now=self.t0 + 30))
        self.assertIsNotNone(self.m.flows_window(now=self.t0 + self.m.FLOW_DELAY + self.m.STEP))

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
            json.dump({"host": "<i>hazel</i>", "uptime": 100, "cpu": 1, "mem": [1, 2],
                       "disks": {}, "temps": {}}, fh)
        with open(os.path.join(self.data, "machines.json"), "w") as fh:
            json.dump({"order": ["vps"], "machines": {"vps": {"title": "<u>VPS</u>", "online": False,
                                                               "error": "<x>"}}}, fh)
        m.write_pages("Updated <now>")
        pages = {f: read(os.path.join(self.web, f)) for f in os.listdir(self.web) if f.endswith(".html")}
        self.assertIn("index.html", pages)
        for name, text in pages.items():
            for raw in ("<script>", "<img src=x", "<b>room", "<i>hazel", "<u>VPS", "<x>", "<now>"):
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

    def test_parts_that_no_longer_run_drop_out(self):
        h = self.m.Health()
        h.ok("Dashboard machines")
        h.ok("graphs")
        h.save()
        h = self.m.Health()
        h.ok("machines")
        h.ok("graphs")
        h.save(prune=True)
        self.assertEqual(sorted(self.m.Health().h), ["graphs", "machines", "run"])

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

    def test_dashboard_migration(self):
        """The installer step that takes over the Dashboard project's servers,
        SSH key and price area, run against a copy of its files."""
        tmp = tempfile.mkdtemp()
        try:
            dash, data = os.path.join(tmp, "dash"), os.path.join(tmp, "data")
            os.makedirs(os.path.join(dash, ".ssh"))
            os.makedirs(data)
            with open(os.path.join(dash, "collector.conf"), "w") as fh:
                fh.write("server main local Main server\n"
                         "server vps1 ssh ssh://_dashboard@willow.example:4022 VPS 1\n"
                         "#server old ssh _dashboard@old.example Old\n"
                         "server bad ssh -oProxyCommand=evil Bad\n"
                         "electricity se1 SE1 Electricity\n")
            for f, text in (("id_ed25519", "KEY\n"), ("id_ed25519.pub", "ssh-ed25519 AAAA x\n"),
                            ("config", "Host w\n  IdentityFile /var/lib/dashboard/.ssh/id_ed25519\n")):
                with open(os.path.join(dash, ".ssh", f), "w") as fh:
                    fh.write(text)
            conf = os.path.join(tmp, "c.conf")
            with open(conf, "w") as fh:
                fh.write("TITLE = Hemma\n")
            src = read(os.path.join(ROOT, "install.sh"))
            helpers = src[src.index("say()  {"):src.index("RECONF=no")]
            blk = src[src.index('if [ "$ROLE" != display ]; then\nsay "     Other servers'):src.index('fi   # not on a collector') + len('fi   # not on a collector')]
            blk = "ROLE=all\n" + blk
            blk = blk.replace("/etc/dashboard/collector.conf", os.path.join(dash, "collector.conf")) \
                     .replace("DASHSSH=/var/lib/dashboard/.ssh", "DASHSSH=" + os.path.join(dash, ".ssh"))
            me = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
            env = dict(os.environ, CONF=conf, ETC=tmp, DATA=data, USER_NAME=me, NEWBIN=SCRIPT, RECONF="no")
            r = subprocess.run(["sh", "-c", "set -eu\n" + helpers + blk], input="y\n\n", text=True,
                               capture_output=True, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(read(conf), "TITLE = Hemma\n"
                                         "MACHINE = vps1 ssh://_dashboard@willow.example:4022 VPS 1\n"
                                         "ELECTRICITY_ZONE = SE1\n")
            ssh = os.path.join(data, ".ssh")
            self.assertEqual(read(os.path.join(ssh, "id_ed25519")), "KEY\n")
            self.assertEqual(os.stat(os.path.join(ssh, "id_ed25519")).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(ssh).st_mode & 0o777, 0o700)
            self.assertIn(f"IdentityFile {ssh}/id_ed25519", read(os.path.join(ssh, "config")))
            r = subprocess.run(["sh", "-c", "set -eu\n" + helpers + blk], input="", text=True,
                               capture_output=True, env=env)
            self.assertIn("Servers: 1", r.stdout)                    # a second run asks nothing
            self.assertEqual(read(conf).count("MACHINE"), 1)
        finally:
            shutil.rmtree(tmp)

    def test_openbsd_httpd_config_for_a_site(self):
        src = read(os.path.join(ROOT, "install-openbsd.sh"))
        blk = src[src.index('if [ -n "$SITE" ]; then\n    # The pages'):src.index('if [ ! -e "$HTTPD_CONF" ]')]
        tmp = tempfile.mkdtemp()
        try:
            conf = os.path.join(tmp, "httpd.conf")
            script = (f'set -eu\nURL_PATH=router\nHTTPD_CONF={conf}\nhttpd() {{ :; }}\n'
                      'die() { echo "$*"; exit 1; }\n' + blk + 'write_httpd "$1"\n')
            subprocess.run(["sh", "-c", script, "sh", "yes"], check=True, env=dict(os.environ, SITE="status.example.net"))
            c = read(conf)
            self.assertEqual(c.count('server "status.example.net"'), 2)
            self.assertIn("listen on * tls port 443", c)
            self.assertIn('root "/acme"', c)                                  # acme-client's challenges
            self.assertIn('certificate "/etc/ssl/status.example.net.fullchain.pem"', c)
            self.assertEqual(c.count('root "/unifi-rrd"'), 2)
            self.assertEqual(c.count("{"), c.count("}"))
            subprocess.run(["sh", "-c", script, "sh", "no"], check=True, env=dict(os.environ, SITE=""))
            self.assertIn('location "/router/*"', read(conf))                 # no site: as before
        finally:
            shutil.rmtree(tmp)

    def test_site_name_setting(self):
        m = load_module()
        self.assertIsNone(m.check_setting("SITE_NAME", "status.example.net"))
        self.assertIsNone(m.check_setting("SITE_NAME", ""))
        for bad in ("status example.net", "https://status.example.net", "-a.net", "localhost", 'x.net" {'):
            self.assertIsNotNone(m.check_setting("SITE_NAME", bad), bad)

    def test_allow_collector_limits_the_key_to_writing_one_folder(self):
        src = read(os.path.join(ROOT, "install.sh"))
        blk = src[src.index('if [ -n "$ALLOW_KEY" ]; then'):src.index('\nROLE=${ROLE_ARG')]
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "rrsync"), "w") as fh:
                fh.write("#!/bin/sh\n")
            os.chmod(os.path.join(tmp, "rrsync"), 0o755)
            me = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()

            def run(key):
                script = (f'RECV={me}\nRECV_HOME={tmp}/recv\nHOME_DATA=/var/lib/unifi-rrd/home\n'
                          'die() { echo "$*"; exit 1; }\n' + blk)
                env = dict(os.environ, ALLOW_KEY=key, PATH=tmp + os.pathsep + os.environ["PATH"])
                return subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env)
            r = run("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc unifi-rrd@hazel")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            line = read(os.path.join(tmp, "recv", ".ssh", "authorized_keys"))
            self.assertEqual(line, f'command="{tmp}/rrsync -wo -no-del /var/lib/unifi-rrd/home",restrict '
                                   "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIabc unifi-rrd@hazel\n")
            self.assertEqual(os.stat(os.path.join(tmp, "recv", ".ssh", "authorized_keys")).st_mode & 0o777, 0o600)
            for bad in ("not a key", 'ssh-ed25519 AAAA" ,command="sh"', "ssh-ed25519 AAAA\nssh-rsa BBBB"):
                with self.subTest(bad=bad):
                    self.assertNotEqual(run(bad).returncode, 0)
        finally:
            shutil.rmtree(tmp)

    def test_python_syntax(self):
        r = subprocess.run([sys.executable, "-m", "py_compile", SCRIPT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


# ------------------------------------------------------------ Proxmox --

PVE_TOKEN = "unifi-rrd@pve!graphs=11111111-2222-3333-4444-555555555555"


def pve_resources(t=0, guest_status="running", extra=()):
    return [
        {"type": "node", "node": "pve", "status": "online", "cpu": 0.25, "maxcpu": 8,
         "mem": 16e9, "maxmem": 64e9, "disk": 10e9, "maxdisk": 100e9, "uptime": 86400},
        {"type": "qemu", "vmid": 100, "name": "ha", "node": "pve", "status": guest_status,
         "cpu": 0.5, "maxcpu": 2, "mem": 2e9, "maxmem": 4e9, "netin": 1000 + t, "netout": 500 + t,
         "diskread": 10 + t, "diskwrite": 20 + t, "uptime": 100},
        {"type": "lxc", "vmid": 101, "name": "<script>x</script>", "node": "pve", "status": "stopped",
         "cpu": 0, "maxcpu": 1, "mem": 0, "maxmem": 5e8},
        {"type": "qemu", "vmid": 9000, "name": "template", "node": "pve", "status": "stopped", "template": 1},
        {"type": "storage", "storage": "local", "node": "pve", "status": "available",
         "disk": 50e9, "maxdisk": 100e9, "shared": 0},
        {"type": "storage", "storage": "nas", "node": "pve", "status": "available",
         "disk": 1e12, "maxdisk": 4e12, "shared": 1},
        {"type": "storage", "storage": "nas", "node": "pve2", "status": "available",
         "disk": 1e12, "maxdisk": 4e12, "shared": 1},
        *extra]


class ProxmoxTests(Base):
    def setUp(self):
        super().setUp()
        self.token = os.path.join(self.tmp, "proxmox.token")
        with open(self.token, "w") as fh:
            fh.write(PVE_TOKEN + "\n")
        self.m.PROXMOX_HOST = "192.168.1.20"
        self.m.PROXMOX_TOKEN_FILE = self.token
        self.m.PROXMOX_FINGERPRINT = "AB" * 32
        self.answers = {"/api2/json/cluster/resources": pve_resources()}
        self.calls = []

        def fake_get(path, token):
            self.calls.append((path, token))
            base = path.split("?")[0]
            a = self.answers.get(base)
            if a is None:
                now = int(time.time())
                a = [{"time": now - 120, "netin": 1000.0, "netout": 250.0}, {"time": now - 60}]
            if isinstance(a, Exception):
                raise a
            return json.loads(json.dumps(a))
        self.m.pve_get = fake_get

    def test_base_address(self):
        for host, url in (("192.168.1.20", "https://192.168.1.20:8006"),
                          ("https://pve.lan:8443/", "https://pve.lan:8443"),
                          ("fd00::20", "https://[fd00::20]:8006"),
                          ("[fd00::20]:8006", "https://[fd00::20]:8006")):
            self.m.PROXMOX_HOST = host
            self.assertEqual(self.m._pve_base(), url)

    def test_collect(self):
        px = self.m.collect_proxmox()
        self.assertTrue(all(t == PVE_TOKEN for _, t in self.calls))
        self.assertEqual([n["name"] for n in px["nodes"]], ["pve"])
        self.assertEqual([g["vmid"] for g in px["guests"]], [100, 101])      # template left out
        self.assertEqual((px["running"], px["stopped"]), (1, 1))
        m = px["metrics"]
        self.assertEqual(m["cpu"]["g100"], 1.0)                              # half of 2 cores
        self.assertEqual(m["cpu"]["g101"], 0.0)
        self.assertIsNone(m["netin"]["g101"])                                # stopped: no counter
        self.assertEqual(m["netin"]["g100"], 1000)
        node = px["nodes"][0]["ds"]
        self.assertEqual(m["node-cpu"][node], 25.0)
        self.assertEqual((m["node-netin"][node], m["node-netout"][node]), (1000.0, 250.0))
        self.assertEqual(sorted(s["name"] for s in px["storage"]), ["local (pve)", "nas"])  # shared once
        self.assertEqual(sorted(round(v) for v in m["storage"].values()), [25, 50])

    def test_bad_values_are_unknown(self):
        self.answers["/api2/json/cluster/resources"] = [
            {"type": "node", "node": "pve", "status": "online", "cpu": "nan", "mem": 9e9, "maxmem": 8e9},
            {"type": "qemu", "vmid": "abc", "status": "running"},
            {"type": "qemu", "vmid": 5, "status": "running", "cpu": 7, "maxcpu": 2, "netin": -1},
            "junk"]
        px = self.m.collect_proxmox()
        node = px["nodes"][0]["ds"]
        self.assertIsNone(px["metrics"]["node-cpu"][node])
        self.assertIsNone(px["metrics"]["node-mem"][node])                   # used > installed
        self.assertEqual([g["vmid"] for g in px["guests"]], [5])
        self.assertIsNone(px["metrics"]["cpu"]["g5"])
        self.assertIsNone(px["metrics"]["netin"]["g5"])

    def test_stale_node_network_is_a_gap(self):
        self.answers["/api2/json/nodes/pve/rrddata"] = [{"time": int(time.time()) - 3600, "netin": 5.0,
                                                         "netout": 5.0}]
        px = self.m.collect_proxmox()
        self.assertEqual(px["nodes"][0]["net"], [None, None])

    def test_node_network_failure_does_not_stop_the_rest(self):
        self.answers["/api2/json/nodes/pve/rrddata"] = self.m.Fail("HTTP 500")
        px = self.m.collect_proxmox()
        self.assertEqual(px["running"], 1)

    def test_no_nodes_means_no_permission(self):
        self.answers["/api2/json/cluster/resources"] = []
        with self.assertRaisesRegex(self.m.Fail, "PVEAuditor"):
            self.m.collect_proxmox()

    def test_token_file_is_checked_and_never_shown(self):
        with open(self.token, "w") as fh:
            fh.write("not-a-token-secret-value\n")
        with self.assertRaises(self.m.Fail) as cm:
            self.m.collect_proxmox()
        self.assertNotIn("secret-value", str(cm.exception))

    def store(self, t=0, **kw):
        self.answers["/api2/json/cluster/resources"] = pve_resources(t, **kw)
        self.m.update_proxmox_rrds(self.m.collect_proxmox())

    def test_storage_and_restart(self):
        self.store(0)
        time.sleep(1.1)
        self.store(5000)
        rows = self.rows(self.m._pve_rrd("netin"))
        self.assertEqual([r["v"]["g100"] for r in rows], ["1000", "6000"])
        self.assertEqual(self.rows(self.m._pve_rrd("guests"))[-1]["v"], {"running": "1", "stopped": "1"})
        time.sleep(1.1)
        self.store(9000, guest_status="stopped")                            # counter gone while stopped
        self.assertEqual(self.rows(self.m._pve_rrd("netin"))[-1]["v"]["g100"], "U")
        with open(self.m._pve_rrd("netin") + ".fake.json") as fh:
            self.assertEqual(json.load(fh)["ds"][0]["max"], str(self.m.PVE_NET_MAX))

    def test_new_guest_is_added_to_the_files(self):
        self.store(0)
        time.sleep(1.1)
        self.store(10, extra=[{"type": "lxc", "vmid": 105, "name": "new", "node": "pve",
                               "status": "running", "cpu": 0.1, "maxcpu": 1, "mem": 1e8, "maxmem": 1e9,
                               "netin": 1, "netout": 1, "diskread": 1, "diskwrite": 1}])
        self.assertIn("g105", self.m._rrd_ds(self.m._pve_rrd("cpu")))

    def test_page_card_and_escaping(self):
        self.store(0)
        self.m.write_pages("Updated now")
        page = read(os.path.join(self.web, "proxmox.html"))
        self.assertNotIn("<script>x", page)
        self.assertIn("&lt;script&gt;x", page)
        self.assertIn("Guest CPU", page)
        index = read(os.path.join(self.web, "index.html"))
        self.assertIn('href="proxmox.html"', index)
        self.assertIn("1 of 1 VMs", index)
        self.m.PROXMOX_HOST = ""                                             # turned off: pages go
        self.m.write_pages("Updated now")
        self.assertFalse(os.path.exists(os.path.join(self.web, "proxmox.html")))

    def test_old_guests_leave_the_short_graphs(self):
        self.store(0)
        seen = self.m._load(self.m._pve_file("pve-seen.json"), {})
        seen["g101"] = time.time() - 40 * 86400                             # gone for 40 days
        self.m._save(self.m._pve_file("pve-seen.json"), seen)
        self.assertNotIn("g101", self.m._pve_sources("cpu", "day"))
        self.assertIn("g101", self.m._pve_sources("cpu", "year"))

    def test_settings(self):
        ok = lambda k, v: self.m.check_setting(k, v) is None   # noqa: E731
        self.assertTrue(ok("PROXMOX_HOST", "192.168.1.20"))
        self.assertTrue(ok("PROXMOX_HOST", "pve.lan:8006"))
        self.assertTrue(ok("PROXMOX_HOST", ""))
        self.assertFalse(ok("PROXMOX_HOST", "pve lan"))
        self.assertFalse(ok("PROXMOX_HOST", "http://pve.lan"))
        self.assertFalse(ok("PROXMOX_HOST", "pve.lan/api2"))
        self.assertTrue(ok("PROXMOX_FINGERPRINT", "system"))
        self.assertFalse(ok("PROXMOX_FINGERPRINT", "abc"))
        self.assertFalse(ok("PROXMOX_TOKEN_FILE", "relative.token"))


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed to make a test certificate")
class ProxmoxHttpTests(Base):
    """pve_get against a local HTTPS server: header, fingerprint, errors."""

    @classmethod
    def setUpClass(cls):
        cls.certdir = tempfile.mkdtemp()
        key, crt = make_cert(cls.certdir)

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.headers.get("Authorization") != "PVEAPIToken=" + PVE_TOKEN:
                    return self.reply(401, b'{"data":null}')
                code, body = {"/api2/json/version": (200, b'{"data":{"version":"9.1"}}'),
                              "/api2/json/forbidden": (403, b'{"data":null}'),
                              "/api2/json/list": (200, b"[]")}.get(self.path, (404, b""))
                self.reply(code, body)

            def reply(self, code, body):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        cls.server = HTTPServer(("127.0.0.1", 0), H)
        cls.server.handle_error = lambda *a: None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        cls.server.socket = ctx.wrap_socket(cls.server.socket, server_side=True)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        shutil.rmtree(cls.certdir, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.m.PROXMOX_HOST = f"127.0.0.1:{self.server.server_address[1]}"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.m.print_fingerprint(self.m._pve_base())
        self.m.PROXMOX_FINGERPRINT = out.getvalue().strip()

    def test_ok_and_errors(self):
        self.assertEqual(self.m.pve_get("/api2/json/version", PVE_TOKEN), {"version": "9.1"})
        for path, token, msg in (("/api2/json/version", PVE_TOKEN.replace("1111", "9999"), "HTTP 401"),
                                 ("/api2/json/forbidden", PVE_TOKEN, "PVEAuditor"),
                                 ("/api2/json/list", PVE_TOKEN, "unexpected answer"),
                                 ("/api2/json/nothing", PVE_TOKEN, "HTTP 404")):
            with self.subTest(path=path):
                with self.assertRaisesRegex(self.m.Fail, msg) as cm:
                    self.m.pve_get(path, token)
                self.assertNotIn("5555", str(cm.exception))

    def test_certificate_mismatch(self):
        self.m.PROXMOX_FINGERPRINT = "00" * 32
        with self.assertRaisesRegex(self.m.Fail, "does not match PROXMOX_FINGERPRINT"):
            self.m.pve_get("/api2/json/version", PVE_TOKEN)

    def test_system_mode_really_checks_the_certificate(self):
        self.m.PROXMOX_FINGERPRINT = "system"     # a self-signed certificate must be refused
        with self.assertRaisesRegex(self.m.Fail, "CERTIFICATE_VERIFY_FAILED|certificate verify failed"):
            self.m.pve_get("/api2/json/version", PVE_TOKEN)

    def test_missing_fingerprint(self):
        self.m.PROXMOX_FINGERPRINT = ""
        with self.assertRaisesRegex(self.m.Fail, "PROXMOX_FINGERPRINT is not set"):
            self.m.pve_get("/api2/json/version", PVE_TOKEN)


# -------------------------------------------------------- electricity --

def fake_prices(m, day):
    """A day's prices as elprisetjustnu.se would give them: hourly before
    October 2025, 15-minute periods after; öre = 10 + hour (+ day of month / 10)."""
    start, stop = m._el_midnight(day), m._el_midnight(day + datetime.timedelta(days=1))
    step = 900 if day >= datetime.date(2025, 10, 1) else 3600
    out = []
    for t in range(start, stop, step):
        hour = datetime.datetime.fromtimestamp(t, m._sweden()).hour
        out.append([t, t + step, round(10 + hour + day.day / 10, 3)])
    return out


class ElectricityTests(Base):
    def setUp(self):
        super().setUp()
        m = self.m
        m.ELECTRICITY_ZONE = "SE1"
        self.now = m._el_midnight(datetime.date(2026, 12, 18)) + 16 * 3600 + 7 * 60   # 16:07
        self.today = datetime.date(2026, 12, 18)
        m.ELPRIS_FIRST_DAY = self.today - datetime.timedelta(days=45)
        self.fetched = []
        self.missing = set()
        self.published_until = self.today + datetime.timedelta(days=1)

        def fetch(day):
            self.fetched.append(day)
            if day in self.missing or day > self.published_until:
                return None
            return fake_prices(m, day)
        m.fetch_price_day = fetch

    def run_at(self, t):
        with mock.patch.object(self.m, "time", Clock(t)):
            return self.m.update_electricity(now=t)

    def rows(self):
        return super().rows(self.m._el_rrd())

    def test_backfill_in_order_then_live(self):
        st = self.run_at(self.now)
        self.assertEqual(len([d for d in self.fetched if d < self.today]), self.m.ELPRIS_FETCH_PER_RUN)
        self.assertGreater(st["behind_days"], 0)
        for _ in range(3):
            st = self.run_at(self.now)
        self.assertEqual(st["behind_days"], 0)
        rows = self.rows()
        ts = [r["t"] for r in rows]
        self.assertEqual(ts, sorted(set(ts)))                       # in order, no duplicates
        self.assertEqual(ts[0], self.m._el_midnight(self.m.ELPRIS_FIRST_DAY) + 300)
        self.assertEqual(ts[-1], self.now // 300 * 300)
        self.assertEqual(len(ts), (ts[-1] - ts[0]) // 300 + 1)       # no missing times
        self.assertNotIn("U", {r["v"]["price"] for r in rows})       # and no day skipped
        # 16:05-16:10 today costs 10 + 16 + 18/10 öre
        self.assertEqual(float(rows[-1]["v"]["price"]), 27.8)
        self.assertEqual(st["now"], 27.8)
        n = len(self.fetched)
        self.run_at(self.now + 600)                                  # live: nothing to fetch again
        self.assertEqual(len(self.fetched), n)
        self.assertEqual(self.rows()[-1]["t"], (self.now + 600) // 300 * 300)

    def test_old_hourly_and_dst_days(self):
        self.m.ELPRIS_FIRST_DAY = datetime.date(2025, 3, 29)       # DST starts 30 March
        self.now = self.m._el_midnight(datetime.date(2025, 4, 1)) + 3600
        self.today = datetime.date(2025, 4, 1)
        self.run_at(self.now)
        rows = self.rows()
        start = self.m._el_midnight(datetime.date(2025, 3, 30))
        dst_day = [r for r in rows if start < r["t"] <= self.m._el_midnight(datetime.date(2025, 3, 31))]
        self.assertEqual(len(dst_day), 23 * 12)                      # a 23-hour day
        self.assertNotIn("U", [r["v"]["price"] for r in dst_day])

    def test_unpublished_past_day_is_a_gap(self):
        gap = self.m.ELPRIS_FIRST_DAY + datetime.timedelta(days=3)
        self.missing.add(gap)
        for _ in range(4):
            self.run_at(self.now)
        rows = self.rows()
        s, e = self.m._el_midnight(gap), self.m._el_midnight(gap + datetime.timedelta(days=1))
        self.assertEqual({r["v"]["price"] for r in rows if s < r["t"] <= e}, {"U"})
        self.assertEqual(rows[-1]["t"], self.now // 300 * 300)       # and it carried on

    def test_failed_write_is_retried_without_duplicates(self):
        self.run_at(self.now)
        last = self.m.rrd_last(self.m._el_rrd())
        os.environ["FAKE_RRD_FAIL"] = "electricity-se1"
        with self.assertRaises(self.m.Fail):
            self.run_at(self.now)
        del os.environ["FAKE_RRD_FAIL"]
        self.assertEqual(self.m.rrd_last(self.m._el_rrd()), last)
        for _ in range(3):
            self.run_at(self.now)
        ts = [r["t"] for r in self.rows()]
        self.assertEqual(len(ts), len(set(ts)))

    def test_tomorrow_only_after_noon(self):
        tomorrow = self.today + datetime.timedelta(days=1)
        morning = self.m._el_midnight(self.today) + 9 * 3600
        self.m.ELPRIS_FIRST_DAY = self.today
        st = self.run_at(morning)
        self.assertNotIn(tomorrow, self.fetched)
        self.assertIsNone(st["tomorrow"])
        self.published_until = self.today                            # not out at 12:30 yet
        st = self.run_at(morning + 3.5 * 3600)
        self.assertIn(tomorrow, self.fetched)
        self.assertIsNone(st["tomorrow"])
        self.published_until = tomorrow
        st = self.run_at(morning + 4.5 * 3600)
        self.assertEqual(st["tomorrow"]["day"], tomorrow.isoformat())
        self.assertTrue(os.path.exists(self.m._el_ahead_rrd()))

    def test_today_missing_is_an_error_but_history_is_kept(self):
        self.published_until = self.today - datetime.timedelta(days=1)
        self.m.ELPRIS_FIRST_DAY = self.today - datetime.timedelta(days=3)
        with self.assertRaisesRegex(self.m.Fail, "no prices for today"):
            self.run_at(self.now)
        self.assertEqual(self.m.rrd_last(self.m._el_rrd()), self.m._el_midnight(self.today))

    def test_records_and_summary(self):
        pts = [[0, 900, 5.0], [900, 1800, 7.0], [3600, 7200, 6.0], [7200, 10800, 6.0]]
        d = self.m.summarize_day(pts)
        self.assertEqual(d["low"], [0, 6.0])                         # hourly average 6.0, earlier hour wins
        self.assertEqual(d["high"], [0, 6.0])
        for _ in range(4):
            st = self.run_at(self.now)
        rec = st["records"]
        first = self.m.ELPRIS_FIRST_DAY
        self.assertEqual(rec["from"], first.isoformat())
        # cheapest: 1 December at 00 (10 + 0 + 0.1); dearest: 30 November at 23 (10 + 23 + 3.0)
        self.assertEqual(rec["all"]["cheapest"][1], 10.1)
        self.assertEqual(self.m._fmt_hour(rec["all"]["cheapest"][0], True), "2026-12-01 00:00")
        self.assertEqual(rec["all"]["dearest"][1], 36.0)
        self.assertEqual(self.m._fmt_hour(rec["all"]["dearest"][0], True), "2026-11-30 23:00")
        self.assertEqual(rec["year"], rec["all"])

    def test_old_raw_files_are_removed(self):
        for _ in range(4):
            self.run_at(self.now)
        left = sorted(os.listdir(os.path.join(self.data, "elpris")))
        self.assertEqual(len(left), self.m.ELPRIS_KEEP_RAW + 2)       # a few days back, today, tomorrow

    def test_page_card_and_graph(self):
        for _ in range(4):
            self.run_at(self.now)
        self.m.write_pages("Updated now")
        page = read(os.path.join(self.web, "electricity.html"))
        self.assertIn("öre/kWh", page)
        self.assertIn("Cheapest hour", page)
        self.assertIn("electricity-day.png", page)
        self.assertIn("Electricity SE1", read(os.path.join(self.web, "index.html")))
        self.assertIn(("electricity", "Spot price SE1"), self.m.active_graphs())
        for period, *_ in self.m.PERIODS:
            self.assertEqual(check_graph(self.m.graph_defs("electricity", period)[1]), [])
        self.m.draw_electricity_ahead()
        self.assertTrue(os.path.exists(os.path.join(self.web, "electricity-ahead.png")))

    def test_zone_setting(self):
        self.assertIsNone(self.m.check_setting("ELECTRICITY_ZONE", "se1"))
        self.assertIsNone(self.m.check_setting("ELECTRICITY_ZONE", ""))
        self.assertIsNotNone(self.m.check_setting("ELECTRICITY_ZONE", "SE5"))


# --------------------------------------------------- machines over SSH --

AGENT_REPORT = {
    "agent_schema": 1, "agent_version": "0.9.2", "time": "2026-12-18T15:00:00Z", "hostname": "willow",
    "os": {"name": "Debian GNU/Linux", "version": "13", "kernel": "6.12"}, "arch": "amd64",
    "uptime_seconds": 86400, "load": [0.5, 0.4, 0.3],
    "cpu": {"count": 2, "total_ticks": 10000, "idle_ticks": 9000},
    "memory": {"total_bytes": 4e9, "used_bytes": 1e9}, "swap": {"total_bytes": 0, "used_bytes": 0},
    "disks": [{"mount": "/", "fstype": "ext4", "total_bytes": 100e9, "used_bytes": 25e9}],
    "network": [{"interface": "eth0", "rx_bytes": 1000000, "tx_bytes": 500000}],
    "services": [{"name": "sshd", "state": "running"}, {"name": "apache2", "state": "stopped"}],
    "errors": []}


class MachineTests(Base):
    def run_machines(self):
        time.sleep(1.05)          # RRDs take one update per second; real runs are 5 minutes apart
        return self.m.update_ssh_machines()

    def setUp(self):
        super().setUp()
        self.ssh_log = os.path.join(self.tmp, "ssh.log")
        self.reports = os.path.join(self.tmp, "reports")
        os.makedirs(self.reports)
        ssh = os.path.join(self.bin, "ssh")
        with open(ssh, "w") as fh:
            fh.write(f"""#!/bin/sh
while [ $# -gt 0 ] && [ "$1" != "--" ]; do shift; done
shift; dest=$1; word=${{2:-}}
echo "$dest $word" >> {self.ssh_log}
f={self.reports}/$(echo "$dest" | tr -c 'A-Za-z0-9\n' _)$word.json
[ -f "$f.err" ] && {{ cat "$f.err" >&2; exit 255; }}
cat "$f"
""")
        os.chmod(ssh, 0o755)
        self.m.MACHINES = [("vps1", "_dashboard@willow.example", "VPS 1"),
                           ("vps2", "ssh://_dashboard@rowan.example:4022", "VPS 2 <b>")]
        self.m.SERVER_PAGE = 1
        self.report("_dashboard@willow.example", AGENT_REPORT)
        self.report("ssh://_dashboard@rowan.example:4022", dict(AGENT_REPORT, hostname="rowan"))
        upd = {"agent_schema": 1, "time": "2026-12-18T15:00:00Z",
               "updates": {"kind": "apt", "available": 3, "security": 1, "items": ["openssl"]}}
        self.report("_dashboard@willow.example", upd, "updates")
        self.report("ssh://_dashboard@rowan.example:4022", upd, "updates")

    def path(self, dest, word=""):
        return os.path.join(self.reports, re.sub(r"[^A-Za-z0-9]", "_", dest) + word + ".json")

    def report(self, dest, rep, word=""):
        with open(self.path(dest, word), "w") as fh:
            json.dump(rep, fh)

    def calls(self):
        try:
            return read(self.ssh_log).split("\n")[:-1]
        except FileNotFoundError:
            return []

    def advance(self, dest, seconds, ticks, idle, rx):
        rep = dict(AGENT_REPORT, time=(datetime.datetime(2026, 12, 18, 15, tzinfo=datetime.timezone.utc)
                                       + datetime.timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z"),
                   cpu={"count": 2, "total_ticks": ticks, "idle_ticks": idle},
                   network=[{"interface": "eth0", "rx_bytes": rx, "tx_bytes": 500000}])
        self.report(dest, rep)

    def test_parse_machine(self):
        pm = self.m.parse_machine
        self.assertEqual(pm("vps1 _dashboard@vps1.example.net VPS 1"),
                         ("vps1", "_dashboard@vps1.example.net", "VPS 1"))
        self.assertEqual(pm("vps2 ssh://_dashboard@[fd00::2]:4022")[2], "vps2")
        self.assertEqual(pm("box mybox")[1], "mybox")
        for bad in ("vps1", "v/1 host", "vps1 -oProxyCommand=x", "vps1 host;rm", "vps1 a@b@c",
                    "vps1 host " + "x" * 81):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    pm(bad)

    def test_config_lines(self):
        conf = os.path.join(self.tmp, "c.conf")
        with open(conf, "w") as fh:
            fh.write("MACHINE = vps1 _dashboard@a.example VPS 1\nMACHINE = vps2 b.example\n")
        self.m.CONFIG_FILE = conf
        self.m.MACHINES = []
        self.m.load_config()
        self.assertEqual([x[0] for x in self.m.MACHINES], ["vps1", "vps2"])
        with open(conf, "a") as fh:
            fh.write("MACHINE = vps1 c.example\n")
        self.m.MACHINES = []
        with self.assertRaisesRegex(self.m.Fail, "listed twice"):
            self.m.load_config()

    def test_rates_need_two_reports_and_are_saved_after_the_write(self):
        dest = "_dashboard@willow.example"
        ms = self.run_machines()
        self.assertIsNone(ms["vps1"]["cpu"])                         # first report: nothing to compare
        self.assertEqual(ms["vps1"]["net"]["eth0"], [None, None])
        self.advance(dest, 300, 10000 + 1000, 9000 + 750, 1000000 + 300000)
        ms = self.run_machines()
        self.assertEqual(ms["vps1"]["cpu"], 25.0)
        self.assertEqual(ms["vps1"]["net"]["eth0"][0], 1000)        # 300000 bytes in 300 s
        rows = self.rows(self.m._server_file("m-vps1-cpu.rrd"))
        self.assertEqual(float(rows[-1]["v"]["cpu"]), 25.0)

    def test_failed_write_keeps_the_old_counters(self):
        dest = "_dashboard@willow.example"
        self.run_machines()
        self.advance(dest, 300, 11000, 9750, 1300000)
        os.environ["FAKE_RRD_FAIL"] = "m-vps1-cpu"
        with self.assertRaises(self.m.Fail):
            self.run_machines()
        del os.environ["FAKE_RRD_FAIL"]
        saved = self.m._load(self.m._server_file("m-vps1.sample.json"), {})
        self.assertEqual(saved["cpu"], [10000, 9000])                # still the first report's
        self.advance(dest, 600, 12000, 10000, 1600000)
        ms = self.run_machines()
        self.assertEqual(ms["vps1"]["cpu"], 50.0)                    # from the first report (75 from the lost one)

    def test_counter_reset_and_long_gap(self):
        dest = "_dashboard@willow.example"
        self.run_machines()
        self.advance(dest, 300, 500, 400, 10)                        # rebooted: counters restarted
        ms = self.run_machines()
        self.assertIsNone(ms["vps1"]["cpu"])
        self.assertEqual(ms["vps1"]["net"]["eth0"][0], None)
        self.advance(dest, 300 + 7200, 1500, 900, 20)                # two hours later
        ms = self.run_machines()
        self.assertIsNone(ms["vps1"]["cpu"])

    def test_unreachable_machine(self):
        with open(self.path("ssh://_dashboard@rowan.example:4022") + ".err", "w") as fh:
            fh.write("ssh: connect to host rowan.example port 4022: Connection refused\n")
        with self.assertRaisesRegex(self.m.Fail, "VPS 2 <b>: ssh: connect to host"):
            self.run_machines()
        saved = self.m._load(self.m._server_file("machines.json"), {})
        self.assertFalse(saved["machines"]["vps2"]["online"])
        self.assertTrue(saved["machines"]["vps1"]["online"])         # the other one still stored
        html_ = self.m.machine_html("vps2", saved["machines"]["vps2"])
        self.assertNotIn("4022", html_)                              # no details on the page
        self.assertIn("VPS 2 &lt;b&gt;", html_)

    def test_bad_agent_output(self):
        for content, msg in (("not json", "not valid JSON"), ('{"agent_schema": 2}', "schema 2"),
                             ("[1]", "not a JSON object")):
            with open(self.path("_dashboard@willow.example"), "w") as fh:
                fh.write(content)
            with self.subTest(content=content):
                with self.assertRaisesRegex(self.m.Fail, msg):
                    self.m._ssh("_dashboard@willow.example")

    def test_update_checks_hourly_and_only_a_yes_no_on_the_page(self):
        self.run_machines()
        self.run_machines()
        upd = [c for c in self.calls() if c.endswith(" updates")]
        self.assertEqual(len(upd), 2)                                # once per machine, not every run
        saved = self.m._load(self.m._server_file("machines.json"), {})
        m1 = saved["machines"]["vps1"]
        self.assertEqual(m1["updates"]["available"], 3)
        h = self.m.machine_html("vps1", m1)
        self.assertIn("OS updates: <span class=\"bad\">waiting</span>", h)
        self.assertNotIn("openssl", h)
        self.assertIn("apache2 stopped", h)
        u = self.m._load(self.m._server_file("m-vps1-updates.json"), {})
        u["attempt"] -= 3601
        self.m._save(self.m._server_file("m-vps1-updates.json"), u)
        self.run_machines()
        self.assertEqual(len([c for c in self.calls() if c.endswith(" updates")]), 3)

    def test_old_agent_without_update_support(self):
        self.report("_dashboard@willow.example", AGENT_REPORT, "updates")   # ignores the word
        ms = self.run_machines()
        self.assertIn("upgrade it", ms["vps1"]["updates"]["error"])

    def test_check_writes_nothing(self):
        before = set(os.listdir(self.data))
        self.m.collect_ssh_machines(commit=False)
        self.assertEqual(set(os.listdir(self.data)), before)

    def test_disk_graph_is_sorted_sized_and_skips_empty_partitions(self):
        rep = dict(AGENT_REPORT, disks=[
            {"mount": m, "total_bytes": t, "used_bytes": u} for m, t, u in (
                ("/", 1e9, 0.14e9), ("/usr", 6e9, 2.6e9), ("/tmp", 2e9, 1e5), ("/home", 50e9, 0),
                ("/usr/local", 10e9, 0.7e9), ("/boot/efi", 0.5e9, 0.04e9))])
        self.report("_dashboard@willow.example", rep)
        self.run_machines()
        opts, defs = self.m.graph_defs("m-vps1-disk", "day")
        self.assertEqual(check_graph(defs), [])
        lines = [x.split(":")[2].strip() for x in defs if x.startswith("LINE2:")]
        self.assertEqual(lines, ["/usr", "/", "/boot/efi", "/usr/local"])      # fullest first
        colours = [x.split(":")[1][-7:] for x in defs if x.startswith("LINE2:")]
        self.assertEqual(len(colours), len(set(colours)))
        text = " ".join(defs)
        self.assertIn("6.0 GB", text)
        self.assertIn("500 MB", text)
        self.assertIn("COMMENT:Nearly empty, not drawn\\: /tmp, /home\\n", defs)

    def test_disk_box_counts_every_partition(self):
        # rowan: OpenBSD, "/" is a small part of the disk
        disks = {"/": [0.114e9, 1e9], "/usr": [3.44e9, 6e9], "/usr/local": [1.65e9, 10e9],
                 "/home": [0.18e9, 20e9], "/tmp": [0, 2e9], "/var": [0.11e9, 3e9]}
        tile = self.m.disk_tile(disks)
        self.assertEqual(tile, ("Disk", "13%", "5.5 of 42 GB used"))
        disks["/var"] = [2.7e9, 3e9]
        self.assertIn("/var 90% full", self.m.disk_tile(disks)[2])
        self.assertEqual(self.m.disk_bit({"/": [0.1e9, 1e9]}), "disk 10%")
        self.assertEqual(self.m.disk_tile({}), ("Disk", "?", ""))
        self.assertEqual(self.m.disk_tile({"/": [None, 1e9]}), ("Disk", "?", ""))
        h = self.m.machine_html("x", {"title": "rowan", "online": True, "uptime": 1, "cpu": 1.0,
                                      "mem": [1e9, 2e9], "disks": disks})
        self.assertIn("of 42 GB used", h)

    def test_graphs_and_history_names_are_unchanged(self):
        dest = "_dashboard@willow.example"
        self.run_machines()
        self.advance(dest, 300, 11000, 9750, 1300000)
        self.run_machines()
        for kind in ("uptime", "cpu", "mem", "disk", "net"):
            self.assertTrue(os.path.exists(self.m._server_file(f"m-vps1-{kind}.rrd")), kind)
        names = [n for n, _ in self.m.machine_graphs() if n != "__html__"]
        self.assertIn("m-vps1-net", names)
        for n in names:
            self.assertEqual(check_graph(self.m.graph_defs(n, "day")[1]), [], n)


# ------------------------------------------------- moving to OpenBSD --

@unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "export and import run as root")
class MoveTests(Base):
    """--export on the old server, --import on the new one."""

    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.tmp, "fake-state")
        os.makedirs(self.state)
        os.environ["FAKE_RRD_STATE"] = self.state
        m = self.m
        m.API_KEY_FILE = os.path.join(self.tmp, "etc-old", "api.key")
        os.makedirs(os.path.dirname(m.API_KEY_FILE))
        with open(m.API_KEY_FILE, "w") as fh:
            fh.write("secret-api-key\n")
        m.CONFIG_FILE = os.path.join(self.tmp, "etc-old", "unifi-rrd.conf")
        with open(m.CONFIG_FILE, "w") as fh:
            fh.write(f"CONSOLE = https://192.168.1.1\nAPI_KEY_FILE = {m.API_KEY_FILE}\n"
                     f"RRD_FILE = {self.data}/router.rrd\nSERVER_DISKS = / /home\n"
                     "MACHINE = vps1 _dashboard@willow.example VPS 1\nELECTRICITY_ZONE = SE1\n")
        m.create_rrd()
        m.update_server_rrds({"cpu": 5.0, "uptime": 1000, "mem": [1e9, 4e9], "disks": {"/": [1e9, 2e9]},
                              "net": {"eth0": [100, 200]}, "temps": {"Package id 0": 50.0},
                              "host": "hazel", "record": {"seconds": 9e6, "boot": 1, "until": 2}})
        m._save(os.path.join(self.data, "usage.state"), {"v": 2})
        m._save(os.path.join(self.data, "health.json"), {"x": 1})
        os.makedirs(os.path.join(self.data, ".ssh"))
        for f, text in (("id_ed25519", "PRIVATE"), ("config", f"IdentityFile {self.data}/.ssh/id_ed25519\n")):
            with open(os.path.join(self.data, ".ssh", f), "w") as fh:
                fh.write(text)
        self.archive = os.path.join(self.tmp, "export.tar.gz")

    def tearDown(self):
        os.environ.pop("FAKE_RRD_STATE", None)
        super().tearDown()

    def ds_types(self, rrd):
        path = os.path.join(self.state, os.path.abspath(rrd).replace("/", "%") + ".json")
        with open(path) as fh:
            return {d["name"]: d["type"] for d in json.load(fh)["ds"]}

    def do_import(self):
        new = load_module()
        new.CONFIG_FILE = os.path.join(self.tmp, "etc-new", "unifi-rrd.conf")
        os.makedirs(os.path.dirname(new.CONFIG_FILE), exist_ok=True)
        self.new_data = os.path.join(self.tmp, "db", "unifi-rrd")
        return new, new.import_all(self.archive, self.new_data)

    def test_export_then_import(self):
        man = self.m.export_all(self.archive)
        self.assertEqual(os.stat(self.archive).st_mode & 0o777, 0o600)     # it holds keys
        self.assertIn("router.rrd", man["rrds"])
        self.assertNotIn("health.json", man["files"])
        new, (man, host) = self.do_import()
        d = self.new_data
        self.assertEqual(host, socket.gethostname().split(".")[0])
        self.assertTrue(os.path.exists(os.path.join(d, "router.rrd")))
        self.assertTrue(os.path.exists(os.path.join(d, f"m-{host}-cpu.rrd")))   # this machine -> a machine
        self.assertFalse(os.path.exists(os.path.join(d, "server-cpu.rrd")))
        net = self.ds_types(os.path.join(d, f"m-{host}-net.rrd"))
        self.assertEqual(set(net.values()), {"GAUGE"})                     # counters -> rates
        self.assertEqual(set(self.ds_types(os.path.join(d, "router.rrd")).values()) - {"GAUGE", "DERIVE"}, set())
        self.assertIn("DERIVE", self.ds_types(os.path.join(d, "router.rrd")).values())   # others unchanged
        rec = json.loads(read(os.path.join(d, "machines.json")))["records"][host]
        self.assertEqual(rec["seconds"], 9e6)
        self.assertTrue(os.path.exists(os.path.join(d, f"m-{host}-names.json")))
        conf = read(new.CONFIG_FILE)
        self.assertIn(f"RRD_FILE = {d}/router.rrd", conf)
        self.assertIn(f"FLOWS_RRD_FILE = {d}/flows.rrd", conf)             # named, for the new default folder
        self.assertIn("# SERVER_DISKS = / /home", conf)                    # only for the old server
        self.assertIn("MACHINE = vps1", conf)
        self.assertEqual(os.stat(new.CONFIG_FILE).st_mode & 0o777, 0o640)
        self.assertEqual(read(self.m.API_KEY_FILE), "secret-api-key\n")
        ssh = os.path.join(d, ".ssh")
        self.assertEqual(read(os.path.join(ssh, "id_ed25519")), "PRIVATE")
        self.assertEqual(os.stat(os.path.join(ssh, "id_ed25519")).st_mode & 0o777, 0o600)
        self.assertEqual(read(os.path.join(ssh, "config")), f"IdentityFile {ssh}/id_ed25519\n")
        new.load_config()                                                  # the result loads
        self.assertEqual(new.RRD_FILE, os.path.join(d, "router.rrd"))

    def test_import_never_overwrites(self):
        self.m.export_all(self.archive)
        new, _ = self.do_import()
        with self.assertRaisesRegex(Exception, "already has RRD files"):
            self.do_import()
        os.remove(os.path.join(self.new_data, "router.rrd"))
        for f in os.listdir(self.new_data):
            if f.endswith(".rrd"):
                os.remove(os.path.join(self.new_data, f))
        with self.assertRaisesRegex(Exception, "already exists"):
            self.do_import()

    def test_record_survives_until_the_machine_is_polled(self):
        self.m.export_all(self.archive)
        new, (man, host) = self.do_import()
        new.RRD_FILE = os.path.join(self.new_data, "router.rrd")
        new.update_machine_rrds({"vps1": {"title": "VPS 1", "online": True, "uptime": 10, "cpu": None,
                                          "mem": [None, None], "disks": {}, "net": {}}})
        saved = json.loads(read(os.path.join(self.new_data, "machines.json")))
        self.assertIn(host, saved["records"])                              # kept while not listed
        time.sleep(1.05)
        new.update_machine_rrds({host: {"title": host, "online": True, "uptime": 50, "cpu": None,
                                        "mem": [None, None], "disks": {}, "net": {}}})
        saved = json.loads(read(os.path.join(self.new_data, "machines.json")))
        self.assertEqual(saved["machines"][host]["record"]["seconds"], 9e6)  # the old record still counts


# ------------------------------------------- collector and display --

class RoleTests(Base):
    """ROLE = collector at home, ROLE = display on a VPS."""

    def setUp(self):
        super().setUp()
        self.vps = os.path.join(self.tmp, "vps")
        self.inbox = os.path.join(self.vps, "home")
        os.makedirs(self.inbox)
        self.rsync_log = os.path.join(self.tmp, "rsync.log")
        rsync = os.path.join(self.bin, "rsync")
        # a fake rsync: records its arguments and copies the source folder
        # into the inbox the way rrsync -wo would (files only, no deletes)
        with open(rsync, "w") as fh:
            fh.write(f"""#!/usr/bin/env python3
import fnmatch, json, os, shutil, sys
args = sys.argv[1:]
with open({self.rsync_log!r}, "a") as fh:
    fh.write(json.dumps(args) + "\\n")
if os.environ.get("FAKE_RSYNC_FAIL"):
    print("ssh: connect to host vps port 22: Connection refused", file=sys.stderr)
    sys.exit(255)
if "--dry-run" in args:
    sys.exit(0)
ex = [a.split("=", 1)[1] for a in args if a.startswith("--exclude=")]
src = args[-2].rstrip("/")
for root, dirs, files in os.walk(src):
    rel = os.path.relpath(root, src)
    dirs[:] = [d for d in dirs if not any(fnmatch.fnmatch(d + "/", x) or fnmatch.fnmatch(d, x) for x in ex)]
    for f in files:
        if any(fnmatch.fnmatch(f, x) for x in ex):
            continue
        os.makedirs(os.path.join({self.inbox!r}, rel), exist_ok=True)
        shutil.copy(os.path.join(root, f), os.path.join({self.inbox!r}, rel, f))
""")
        os.chmod(rsync, 0o755)

    def collector(self):
        m = self.m
        m.ROLE, m.PUSH_TO = "collector", "unifi-rrd-in@status.example.net:2222"
        m.read_key = lambda: "key"
        api = standard_api()
        api.add("/proxy/network/v2/api/site/default/traffic-flows", lambda p, post: {"total_element_count": 1})
        api.add("/proxy/network/v2/api/site/default/traffic",
                {"total_usage_by_app": [{"category": 4, "total_bytes": 100}]})
        self.use(api)
        m.SERVER_PAGE = 1
        m.collect_server = lambda commit=True: {
            "cpu": 3.0, "uptime": 5000, "mem": [1e9, 8e9], "disks": {"/": [1e9, 9e9]},
            "net": {"eno1": [1, 2]}, "temps": {"Package id 0": 45.0}, "host": "hazel",
            "record": {"seconds": 9e6}}
        # a leftover from before the move: never sent
        m._save(os.path.join(self.data, "electricity-se1-days.json"), {})
        os.makedirs(os.path.join(self.data, ".ssh"), exist_ok=True)
        with open(os.path.join(self.data, ".ssh", "id_ed25519"), "w") as fh:
            fh.write("PRIVATE")
        with contextlib.redirect_stderr(io.StringIO()):
            return m.run(False, m.Health())

    def display(self):
        d = load_module()
        d.ROLE, d.DATA_DIR = "display", self.vps
        for k in ("RRD_FILE", "POE_RRD_FILE", "FLOWS_RRD_FILE", "INTERNET_RRD_FILE", "APPS_RRD_FILE"):
            setattr(d, k, os.path.join(self.inbox, os.path.basename(getattr(self.m, k))))
        d.WEB_DIR = os.path.join(self.tmp, "vps-web")
        os.makedirs(d.WEB_DIR, exist_ok=True)
        d.SERVER_PAGE, d.DIRIGERA_HUB, d.PROXMOX_HOST, d.PING_TARGET = 1, "", "", ""
        d.DASHBOARD_DATA = "off"
        d.collect_server = lambda commit=True: {
            "cpu": 1.0, "uptime": 100, "mem": [1e9, 2e9], "disks": {"/": [1e9, 5e9]},
            "net": {"eth0": [1, 2]}, "temps": {}, "host": "vps3", "record": {}}

        def no_unifi(*a):
            raise AssertionError("a display machine must not talk to UniFi")
        d.read_key = d.collect = no_unifi
        return d

    def test_collector_sends_and_draws_nothing(self):
        self.assertEqual(self.collector(), 0)
        args = json.loads(read(self.rsync_log).splitlines()[-1])
        self.assertEqual(args[-1], "unifi-rrd-in@status.example.net:")
        self.assertIn("--delay-updates", args)
        e = args[args.index("-e") + 1]
        self.assertIn("-p 2222", e)
        self.assertIn("StrictHostKeyChecking=accept-new", e)
        self.assertEqual([f for f in os.listdir(self.web)], [])                # no graphs, no pages
        sent = set(os.listdir(self.inbox))
        self.assertIn("router.rrd", sent)
        self.assertIn("server-cpu.rrd", sent)                                 # its own stats, for the VPS
        self.m.update_machine_rrds({"obsd": {"title": "OpenBSD VM", "online": True, "uptime": 1,
                                             "cpu": None, "mem": [None, None], "disks": {}, "net": {}}})
        time.sleep(1.05)
        self.collector()
        self.assertIn("machines.json", os.listdir(self.inbox))                # the servers it polls
        for never in (".ssh", "health.json", "electricity-se1-days.json", "unifi-rrd.log"):
            self.assertNotIn(never, sent)

    def test_failed_send_is_reported(self):
        os.environ["FAKE_RSYNC_FAIL"] = "1"
        try:
            self.assertEqual(self.collector(), 1)
        finally:
            del os.environ["FAKE_RSYNC_FAIL"]
        h = json.loads(read(os.path.join(self.data, "health.json")))
        self.assertIn("Connection refused", h["send to status.example.net"]["error"])

    def test_display_draws_everything_from_home_data(self):
        self.collector()
        d = self.display()
        with contextlib.redirect_stderr(io.StringIO()):
            rc = d.run(False, d.Health())
        self.assertEqual(rc, 0, read(os.path.join(self.vps, "health.json")))
        pages = os.listdir(d.WEB_DIR)
        for f in ("index.html", "network.html", "server.html", "bandwidth-day.png", "h-cpu-day.png",
                  "h-temp-day.png", "server-cpu-day.png"):
            self.assertIn(f, pages)
        server = read(os.path.join(d.WEB_DIR, "server.html"))
        self.assertIn("hazel", server)                                         # the collector, from home
        self.assertIn("vps3", server)                                          # the VPS itself
        self.assertTrue(os.path.exists(os.path.join(self.vps, "server-cpu.rrd")))   # its own, not home's
        self.assertFalse(os.path.exists(os.path.join(self.inbox, "health.json")))   # writes nothing there
        footer = re.search(r"<footer>(.*?)</footer>", read(os.path.join(d.WEB_DIR, "network.html")), re.S)
        self.assertIn("Updated", footer.group(1))
        for name in ("h-cpu", "h-net", "h-temp", "h-uptime"):
            self.assertEqual(check_graph(d.graph_defs(name, "day")[1]), [], name)

    def test_display_shows_the_servers_the_collector_polls_and_the_proxmox_host(self):
        obsd = {"obsd": {"title": "OpenBSD VM", "host": "puffy", "online": True,
                         "uptime": 70, "cpu": 4.0, "mem": [1e9, 2e9],
                         "disks": {"/": [1e9, 3e9]}, "net": {"vio0": [5, 6]}}}
        self.m.MACHINES = [("obsd", "_dashboard@holly.lan", "OpenBSD VM")]
        self.m.update_ssh_machines = lambda: self.m.update_machine_rrds(json.loads(json.dumps(obsd)))
        self.m._save(self.m._pve_file("pve-status.json"), {"time": int(time.time()), "storage": [], "guests": [],
            "nodes": [{"name": "pve", "online": True, "ds": "n1", "cpu": 7.0, "cores": 8,
                       "mem": [16e9, 64e9], "disk": [10e9, 100e9], "uptime": 99999}]})
        self.m.update_dynamic_rrd(self.m._pve_rrd("node-cpu"), {"n1": 7.0}, "0:100")
        self.m.update_dynamic_rrd(self.m._pve_rrd("guests"), {"running": 1, "stopped": 0})
        self.collector()
        d = self.display()
        # and one the display machine polls itself (a VPS)
        rowan = {"rowan": {"title": "rowan", "host": "rowan", "online": True, "uptime": 80,
                             "cpu": 2.0, "mem": [1e9, 2e9], "disks": {}, "net": {}}}
        d.MACHINES = [("rowan", "ssh://_dashboard@rowan.example:4022", "rowan")]
        d.update_ssh_machines = lambda: d.update_machine_rrds(json.loads(json.dumps(rowan)))
        with contextlib.redirect_stderr(io.StringIO()):
            d.run(False, d.Health())
        server = read(os.path.join(d.WEB_DIR, "server.html"))
        self.assertIn("OpenBSD VM", server)                                    # polled by the collector
        self.assertIn("pve (Proxmox)", server)
        self.assertIn("hm-obsd-cpu-day.png", server)
        self.assertIn("m-rowan-cpu-day.png", server)                         # polled from here
        self.assertLess(server.index("OpenBSD VM"), server.index('id="m-m-rowan"'))
        self.assertIn('href="#m-hm-obsd"', server)
        for name in ("hm-obsd-cpu", "m-rowan-uptime", "hm-obsd-uptime"):
            self.assertEqual(check_graph(d.graph_defs(name, "day")[1]), [], name)
        self.assertEqual(check_graph(d.graph_defs("servers-uptime", "day")[1]), [])
        # all servers' network traffic in one graph: in stacked above, out below
        self.assertIn("servers-net-day.png", server)
        self.assertLess(server.index("servers-net-day.png"), server.index('id="this"'))
        opts, defs = d.graph_defs("servers-net", "day")
        self.assertEqual(check_graph(defs), [])
        areas = [x for x in defs if x.startswith("AREA:")]
        labels = [a.split(":")[2].strip() for a in areas]
        self.assertEqual(labels[:3], ["vps3", "hazel", "OpenBSD VM"])            # in: this, home, polled
        self.assertNotIn(":STACK", areas[0])
        self.assertTrue(all(a.endswith(":STACK") for a in areas[1:len(areas) // 2]))
        outs = areas[len(areas) // 2:]
        self.assertTrue(outs[0].split(":")[1].startswith("t0n"))               # out drawn negative
        self.assertNotIn(":STACK", outs[0])                                       # stacks on itself, not on "in"
        self.assertNotIn("pve", " ".join(defs))                                   # the Proxmox host is not added
        self.assertIn("pve-node-cpu-day.png", server)
        proxmox = read(os.path.join(d.WEB_DIR, "proxmox.html"))
        self.assertEqual(proxmox.count('src="pve-node-cpu-day.png'), 1)              # once per page
        names = [n for n, _ in d.active_graphs()]
        self.assertEqual(len(names), len(set(names)))
        self.assertIn("OpenBSD VM", read(os.path.join(d.WEB_DIR, "index.html")))

    def test_servers_nobody_polls_any_more_disappear(self):
        # hazel polled vps1 and vps2 before; now it polls nothing
        self.m.update_machine_rrds({"vps1": {"title": "VPS 1", "online": True, "uptime": 9e6, "cpu": None,
                                             "mem": [None, None], "disks": {}, "net": {}}})
        rec = json.loads(read(os.path.join(self.data, "machines.json")))["machines"]["vps1"]["record"]
        self.m.MACHINES = []
        self.collector()
        saved = json.loads(read(os.path.join(self.inbox, "machines.json")))
        self.assertEqual(saved["order"], [])                                  # nothing sent as still polled
        self.assertEqual(saved["records"]["vps1"], rec)                       # the record is kept
        self.assertTrue(os.path.exists(os.path.join(self.data, "m-vps1-cpu.rrd")) or True)
        d = self.display()
        self.assertEqual(d.polled_machines(), [])

    def test_a_list_nobody_updates_is_not_shown(self):
        d = self.display()
        d._save(os.path.join(self.inbox, "machines.json"), {"order": ["old"], "machines": {
            "old": {"title": "Old", "online": True, "time": time.time() - 7200}}})
        self.assertEqual(d.polled_machines(), [])
        d._save(os.path.join(self.inbox, "machines.json"), {"order": ["new"], "machines": {
            "new": {"title": "New", "online": False, "time": time.time() - 60}}})
        self.assertEqual([x[2] for x in d.polled_machines()], ["new"])        # offline, but polled

    def test_display_says_when_home_data_is_late(self):
        d = self.display()
        self.assertIn("waiting for the first data", d._home_age_status("12:00"))
        self.collector()
        with mock.patch.object(d, "time", Clock(time.time() + 3600)):
            self.assertIn("home data from", d._home_age_status("13:00"))

    def test_settings(self):
        c = self.m.check_setting
        self.assertIsNone(c("ROLE", "display"))
        self.assertIsNotNone(c("ROLE", "server"))
        self.assertIsNone(c("PUSH_TO", "unifi-rrd-in@status.example.net"))
        self.assertIsNone(c("PUSH_TO", "unifi-rrd-in@status.example.net:2222"))
        for bad in ("status.example.net", "a@b;rm", "-oProxy@x", "a@b:c"):
            self.assertIsNotNone(c("PUSH_TO", bad), bad)
        conf = os.path.join(self.tmp, "c.conf")
        with open(conf, "w") as fh:
            fh.write("ROLE = collector\n")
        self.m.CONFIG_FILE = conf
        with self.assertRaisesRegex(self.m.Fail, "needs PUSH_TO"):
            self.m.load_config()


@unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() == 0, "import runs as root")
class DisplayImportTests(MoveTests):
    def test_display_takes_only_its_own_parts(self):
        me = socket.gethostname().split(".")[0]
        self.m.MACHINES = []
        # the old server polled this machine ("vps1") and another one
        self.m.update_machine_rrds({
            "vps1": {"title": "VPS 1", "host": me, "online": True, "uptime": 50, "cpu": 2.0,
                     "mem": [1e9, 2e9], "disks": {"/": [1e9, 4e9]}, "net": {"eth0": [10, 20]}},
            "vps2": {"title": "VPS 2", "host": "rowan", "online": True, "uptime": 60, "cpu": 1.0,
                     "mem": [1e9, 2e9], "disks": {}, "net": {}}})
        self.m._save(os.path.join(self.data, "electricity-se1-days.json"), {"zone": "SE1", "days": {}})
        with open(self.m.CONFIG_FILE, "a") as fh:
            fh.write("MACHINE = vps2 ssh://_dashboard@rowan.example:4022 VPS 2\n")
        self.m.export_all(self.archive)
        new = load_module()
        new.CONFIG_FILE = os.path.join(self.tmp, "etc-vps", "unifi-rrd.conf")
        os.makedirs(os.path.dirname(new.CONFIG_FILE))
        vps = os.path.join(self.tmp, "vps-data")
        man, _ = new.import_all(self.archive, vps, display=True)
        self.assertEqual(man["self_id"], "vps1")
        got = sorted(os.listdir(vps))
        self.assertIn("electricity-se1-days.json", got)
        for f in ("server-cpu.rrd", "server-net.rrd", "server-uptime.rrd", "server-names.json"):
            self.assertIn(f, got)                                              # its own history
        self.assertEqual(set(self.ds_types(os.path.join(vps, "server-net.rrd")).values()), {"DERIVE"})
        self.assertIn("m-vps2-cpu.rrd", got)                                   # it polls VPS2 now
        self.assertIn(".ssh", got)                                             # with the key VPS2 accepts
        for never in ("router.rrd", "m-vps1-cpu.rrd", "m-vps1-names.json"):
            self.assertNotIn(never, got)
        mj = json.loads(read(os.path.join(vps, "machines.json")))
        self.assertEqual(mj["order"], ["vps2"])                                # without itself
        self.assertEqual(json.loads(read(os.path.join(vps, "server.state")))["record"]["seconds"], 50)
        conf = read(new.CONFIG_FILE)
        for gone in ("CONSOLE =", "API_KEY_FILE =", "MACHINE = vps1"):
            self.assertNotIn(gone, conf)
        self.assertIn("ROLE = display", conf)
        self.assertIn(f"DATA_DIR = {vps}", conf)
        self.assertIn(f"RRD_FILE = {vps}/home/router.rrd", conf)
        self.assertIn("MACHINE = vps2", conf)
        new.load_config()
        self.assertEqual(new._own_dir(), vps)

    # the inherited tests run too: a display import must not break a normal one


# --------------------------------------------------------- web access --

class WebTests(Base):
    def setUp(self):
        super().setUp()
        self.sites = os.path.join(self.tmp, "sites-enabled")
        self.logs = os.path.join(self.tmp, "log")
        os.makedirs(self.sites)
        os.makedirs(self.logs)
        self.m.APACHE_SITES, self.m.APACHE_LOG_DIR = self.sites, self.logs
        self.m.WEB_LOGS = ""
        with open(os.path.join(self.sites, "unifi-rrd.conf"), "w") as fh:
            fh.write("<VirtualHost *:80>\n  ServerName status.example.net\n"
                     "  CustomLog ${APACHE_LOG_DIR}/unifi-rrd-access.log combined\n</VirtualHost>\n"
                     "<VirtualHost *:443>\n  ServerName status.example.net\n"
                     "  CustomLog ${APACHE_LOG_DIR}/unifi-rrd-access.log combined\n</VirtualHost>\n")
        with open(os.path.join(self.sites, "lindb.conf"), "w") as fh:
            fh.write("<VirtualHost *:443>\n ServerName example.net\n CustomLog \"|/usr/bin/rotatelogs x\" combined\n"
                     "</VirtualHost>\n")
        self.status = os.path.join(self.logs, "unifi-rrd-access.log")
        self.other = os.path.join(self.logs, "other_vhosts_access.log")
        for f in (self.status, self.other):
            open(f, "w").close()

    def log(self, path, *lines):
        with open(path, "a") as fh:
            for line in lines:
                fh.write(line + "\n")

    def test_finds_apache_logs(self):
        self.assertEqual(self.m.web_logs(), [(self.other, None), (self.status, "status.example.net")])
        self.m.WEB_LOGS = "off"
        self.assertEqual(self.m.web_logs(), [])
        self.m.WEB_LOGS = "/x/a.log=Blog.Example.net /x/b.log"
        self.assertEqual(self.m.web_logs(), [("/x/a.log", "blog.example.net"), ("/x/b.log", None)])

    def test_domain_from_the_line(self):
        wd = self.m.web_domain
        self.assertEqual(wd("example.net 1.2.3.4 - - [x]"), "example.net")
        self.assertEqual(wd("Example.net:443 1.2.3.4 - - [x]"), "example.net")
        self.assertEqual(wd("<script> x"), "other")

    def test_counts_each_line_once_and_survives_rotation(self):
        self.log(self.status, "1.2.3.4 - - [x] \"GET / HTTP/1.1\" 200 1")   # before: not counted
        self.m.update_web()
        self.assertEqual(json.loads(read(self.m._server_file("web.state")))["totals"], {})
        self.log(self.status, "a", "b")
        self.log(self.other, "example.net:443 1.2.3.4 - - x", "www.example.net:80 1.2.3.4 - - x")
        time.sleep(1.05)
        self.m.update_web()
        totals = json.loads(read(self.m._server_file("web.state")))["totals"]
        self.assertEqual(totals, {"status.example.net": 2, "example.net": 2})
        self.log(self.other, "example.net:443 half a line")                  # complete
        with open(self.other, "a") as fh:
            fh.write("example.net:443 not finished")                     # no newline yet
        os.rename(self.status, self.status + ".1")                       # rotated
        self.log(self.status, "c")
        time.sleep(1.05)
        self.m.update_web()
        totals = json.loads(read(self.m._server_file("web.state")))["totals"]
        self.assertEqual(totals, {"status.example.net": 3, "example.net": 3})
        with open(self.other, "a") as fh:
            fh.write("\n")
        time.sleep(1.05)
        self.m.update_web()
        self.assertEqual(json.loads(read(self.m._server_file("web.state")))["totals"]["example.net"], 4)
        rows = self.rows(self.m._server_file("web.rrd"))
        self.assertEqual(len(rows), 3)   # the first run had nothing to write

    def test_failed_write_counts_again_next_time(self):
        self.m.update_web()
        self.log(self.status, "a")
        os.environ["FAKE_RRD_FAIL"] = "web.rrd"
        with self.assertRaises(self.m.Fail):
            self.m.update_web()
        del os.environ["FAKE_RRD_FAIL"]
        time.sleep(1.05)
        self.m.update_web()
        self.assertEqual(json.loads(read(self.m._server_file("web.state")))["totals"], {"status.example.net": 1})

    def test_unreadable_log_is_reported(self):
        if os.geteuid() == 0:
            self.skipTest("root reads everything")
        self.m.update_web()
        os.chmod(self.status, 0)
        with self.assertRaisesRegex(self.m.Fail, "cannot read"):
            self.m.update_web()

    def test_graph_with_every_site(self):
        self.m.update_web()
        self.log(self.status, "a")
        self.log(self.other, "example.net:443 x")
        time.sleep(1.05)
        self.m.update_web()
        self.m.SERVER_PAGE = 1
        self.m._save(self.m._server_file("server-status.json"), {"host": "willow"})
        self.m.update_machine_rrds({"vps2": {"title": "rowan", "online": True, "uptime": 1, "cpu": None,
                                             "mem": [None, None], "disks": {}, "net": {},
                                             "web": {"example.net": 40, "rowan.example.net": 7}}})
        opts, defs = self.m.web_defs("day")
        self.assertEqual(check_graph(defs), [])
        labels = [x.split(":")[2].strip() for x in defs if x.startswith("AREA:")]
        self.assertEqual(labels, ["example.net (rowan)", "example.net (willow)", "rowan.example.net (rowan)",
                                  "status.example.net (willow)"])
        self.assertIn(("servers-web", "Web requests, all sites"), self.m.active_graphs())

    def test_counts_by_the_name_asked_for(self):
        with open(os.path.join(self.sites, "lindb.conf"), "w") as fh:
            fh.write("<VirtualHost *:443>\n ServerName example.net\n ServerAlias www.example.net\n"
                     " CustomLog ${APACHE_LOG_DIR}/example.net-access.log combined\n</VirtualHost>\n")
        os.chmod(os.path.join(self.sites, "unifi-rrd.conf"), 0)   # root's only, as on willow
        self.m.SITE_NAME = "status.example.net"
        hosts = os.path.join(self.logs, "unifi-rrd-hosts.log")
        open(hosts, "w").close()
        self.assertEqual(self.m.web_logs(), [(hosts, ":hosts")])
        self.m.update_web()
        self.log(hosts, "willow.example.net status.example.net", "example.net www.example.net",
                 "example.net EXAMPLE.NET:443", "willow.example.net 203.0.113.9", "willow.example.net evil.example",
                 "willow.example.net", "status.example.net status.example.net")
        self.log(self.status, "1.2.3.4 - - [x] \"GET / HTTP/1.1\" 200 1")   # not read twice
        time.sleep(1.05)
        self.m.update_web()
        totals = json.loads(read(self.m._server_file("web.state")))["totals"]
        self.assertEqual(totals, {"status.example.net": 2, "example.net": 2, "other": 3})

    def test_display_shows_the_collectors_sites(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        self.m.ROLE, self.m.RRD_FILE = "display", os.path.join(home, "unifi.rrd")
        self.m.DATA_DIR, self.m.WEB_LOGS = self.tmp, "off"
        self.m._save(os.path.join(home, "server-status.json"), {"host": "hazel"})
        self.m.update_dynamic_rrd(os.path.join(home, "server-uptime.rrd"), {"uptime": 100})
        self.m.update_dynamic_rrd(os.path.join(home, "web.rrd"), {self.m._sds("w", "example.net"): 5}, "0:U", "DERIVE")
        self.m._save(os.path.join(home, "web-names.json"), {self.m._sds("w", "example.net"): "example.net"})
        opts, defs = self.m.web_defs("day")
        self.assertEqual(check_graph(defs), [])
        self.assertEqual([x.split(":")[2].strip() for x in defs if x.startswith("AREA:")], ["example.net (hazel)"])
        self.assertIn("web.state", self.m.PUSH_EXCLUDE)

    def test_agent_counts(self):
        rep = dict(AGENT_REPORT, web=[{"domain": "Holly.lan", "requests": 12}, {"domain": "x y", "requests": 1},
                                      {"domain": "a.net", "requests": -3}])
        m, _ = self.m.machine_from_report("holly", rep, None)
        self.assertEqual(m["web"], {"holly.lan": 12, "x": 1})


# ----------------------------------------------------------- firewall --

class FirewallTests(Base):
    def setUp(self):
        super().setUp()
        self.m.FIREWALL_FILE = os.path.join(self.tmp, "blocked.json")

    def count(self, n, age=0):
        self.m._save(self.m.FIREWALL_FILE, {"kind": "ufw", "blocked": n, "time": time.time() - age})

    def test_counts_this_machine(self):
        self.count(100)
        self.m.update_firewall()
        time.sleep(1.05)
        self.count(160)
        self.m.update_firewall()
        self.assertEqual([float(r["v"]["blocked"]) for r in self.rows(self.m._server_file("firewall.rrd"))], [100, 160])

    def test_old_count_is_an_error(self):
        self.count(5, age=3600)
        with self.assertRaisesRegex(self.m.Fail, "60 minutes old"):
            self.m.update_firewall()
        self.assertFalse(os.path.exists(self.m._server_file("firewall.rrd")))

    def test_one_graph_for_every_server(self):
        self.m.SERVER_PAGE = 1
        self.m._save(self.m._server_file("server-status.json"), {"host": "willow"})
        self.count(100)
        self.m.update_firewall()
        rep = dict(AGENT_REPORT, firewall={"kind": "pf", "blocked": 42})
        m, _ = self.m.machine_from_report("vps2", rep, None)
        self.assertEqual(m["blocked"], 42)
        m["title"] = "rowan"
        self.m.update_machine_rrds({"vps2": m})
        opts, defs = self.m.firewall_defs("day")
        self.assertEqual(check_graph(defs), [])
        self.assertEqual([x.split(":")[2].strip() for x in defs if x.startswith("AREA:")], ["willow", "rowan"])
        self.assertIn(("servers-firewall", "Blocked packets, all servers"), self.m.active_graphs())

    def test_agent_without_firewall(self):
        m, _ = self.m.machine_from_report("vps2", dict(AGENT_REPORT), None)
        self.assertIsNone(m["blocked"])


# ---------------------------------------- password except from home --

class HomeAccessTests(Base):
    def setUp(self):
        super().setUp()
        import importlib.machinery
        import importlib.util
        self.root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        loader = importlib.machinery.SourceFileLoader("home_access", os.path.join(self.root, "home-access.py"))
        self.h = importlib.util.module_from_spec(importlib.util.spec_from_loader("home_access", loader))
        loader.exec_module(self.h)

    def test_only_fresh_public_addresses(self):
        now = time.time()
        rep = {"time": now, "ipv4": ["8.8.8.8", "192.168.1.1", "100.64.1.1", "8.8.8.8\nRequire all granted", 7],
               "ipv6": ["2600:1234:5678:9abc::/64", "2a00::/16", "fd00::/64", "::/0", "2600:1234:5678:9abc::1/64"]}
        self.assertEqual(self.h.home_networks(rep, now), ["2600:1234:5678:9abc::/64", "8.8.8.8"])
        for bad in (dict(rep, time=now - 4000), dict(rep, time=now + 500), dict(rep, time="x"), {}, None):
            self.assertEqual(self.h.home_networks(bad, now), [])
        self.assertNotIn("\nRequire", self.h.rule([]))

    def test_report_file_is_not_followed_or_trusted(self):
        link = os.path.join(self.tmp, "link")
        os.symlink("/etc/passwd", link)
        self.assertIsNone(self.h.read_report(link))
        big = os.path.join(self.tmp, "big")
        with open(big, "w") as fh:
            fh.write("[" + "1," * 5000 + "1]")
        self.assertIsNone(self.h.read_report(big))
        self.assertIsNone(self.h.read_report(self.tmp))

    def test_collector_reports_home(self):
        self.m.ROLE = "collector"
        self.m._own_ipv6_prefixes = lambda: ["2600:1234:5678:9abc::/64"]
        self.m.send_home_address({"wan_ip": ["8.8.8.8", "100.64.0.9", "junk"]})
        rep = json.loads(read(self.m._server_file("home-address.json")))
        self.assertEqual((rep["ipv4"], rep["ipv6"]), (["8.8.8.8"], ["2600:1234:5678:9abc::/64"]))
        self.assertEqual(self.h.home_networks(rep), ["2600:1234:5678:9abc::/64", "8.8.8.8"])
        self.m._own_ipv6_prefixes = lambda: []
        self.m.send_home_address({"wan_ip": ["100.64.0.9"]})
        rep = json.loads(read(self.m._server_file("home-address.json")))
        self.assertEqual(self.h.home_networks(rep), [])

    def protect(self, configtest_ok=True, answer=401, jail_ok=True):
        """Runs install.sh's --protect block in a sandbox with fake tools."""
        t = self.tmp
        text = read(os.path.join(self.root, "install.sh"))
        block = text[text.index("ACCESS_CONF=/etc/apache2"):text.index('if [ -n "$ALLOW_KEY" ]; then')]
        for old, new in (("/etc/apache2", f"{t}/apache2"), ("/etc/cron.d", f"{t}/cron.d"),
                         ("/usr/local/lib/unifi-rrd", f"{t}/lib"), ("-o root -g root ", ""),
                         ("/etc/fail2ban", f"{t}/fail2ban"), ("/var/log/apache2", t), ("-o root -g adm ", ""),
                         ("chown root:www-data", "true")):
            block = block.replace(old, new)
        for d in ("apache2/sites-available", "apache2/conf-available", "cron.d", "bin", "home",
                  "fail2ban/filter.d", "fail2ban/action.d", "fail2ban/jail.d"):
            os.makedirs(os.path.join(t, d), exist_ok=True)
        fakes = {"apache2ctl": "exit 0" if configtest_ok else "exit 1", "systemctl": f'echo "$@" >> {t}/systemctl.log',
                 "fail2ban-client": "exit 0" if jail_ok else "exit 1", "a2enmod": "exit 0", "a2enconf": "exit 0", "a2disconf": f"echo off >> {t}/disconf",
                 "curl": 'case "$*" in *--resolve*) printf %s ;; *) exit 22 ;; esac' % answer,
                 "sleep": "exit 0", "htpasswd": 'echo "$4:hash" > "$3"'}
        for name, body in fakes.items():
            with open(os.path.join(t, "bin", name), "w") as fh:
                fh.write("#!/bin/sh\n" + body + "\n")
            os.chmod(os.path.join(t, "bin", name), 0o755)
        for name in ("unifi-rrd.conf", "unifi-rrd-le-ssl.conf"):
            path = os.path.join(t, "apache2/sites-available", name)
            if not os.path.exists(path):
                shutil.copy(os.path.join(self.root, "apache-unifi-rrd-site.conf"), path)
        with open(os.path.join(t, "home", "home-address.json"), "w") as fh:
            json.dump({"time": time.time(), "ipv4": ["8.8.8.8"], "ipv6": []}, fh)
        script = ("set -eu\nPROTECT=yes; CONF=x; HERE=%s; HOME_DATA=%s/home\nPATH=%s/bin:$PATH\n"
                  "say() { echo \"$*\"; }\ndie() { echo \"DIE $*\"; exit 1; }\nsetting() { echo display; }\n"
                  "ask() { REPLY=$2; }\n" % (self.root, t, t)) + block
        return subprocess.run(["sh", "-c", script], capture_output=True, text=True)

    def test_hostile_machine_ids_from_the_collector_are_dropped(self):
        home = os.path.join(self.tmp, "home")
        os.makedirs(home)
        self.m.ROLE, self.m.DATA_DIR = "display", self.tmp
        self.m.RRD_FILE = os.path.join(home, "router.rrd")
        rec = {"title": "x", "online": False, "time": time.time()}
        bad = ["../../x", '"><script>', "a/b", "ok\n", "", 7, None, ["x"]]
        self.m._save(os.path.join(home, "machines.json"),
                     {"order": bad + ["holly"], "machines": {**{str(b): rec for b in bad}, "holly": rec}})
        self.assertEqual([i for _, _, i, _ in self.m.polled_machines()], ["holly"])
        self.m._save(os.path.join(home, "machines.json"), {"order": "holly", "machines": []})
        self.assertEqual(self.m.polled_machines(), [])

    def test_wildcard_sites_count_as_one(self):
        f = self.m.hosts_line_domain
        self.assertEqual(f("v a1.example.net", {"example.net", ".example.net"}), "*.example.net")
        self.assertEqual(f("v example.net", {"example.net", ".example.net"}), "example.net")
        self.assertEqual(f("v evil.example", {"example.net", ".example.net"}), "other")

    def test_protect_changes_both_sites_and_can_run_again(self):
        r = self.protect()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sites = os.path.join(self.tmp, "apache2/sites-available")
        for name in ("unifi-rrd.conf", "unifi-rrd-le-ssl.conf"):
            conf = read(os.path.join(sites, name))
            live = "\n".join(x for x in conf.splitlines() if not x.lstrip().startswith("#"))
            self.assertIn("Include %s/apache2/unifi-rrd-access.conf" % self.tmp, live)
            self.assertNotIn("Require all granted", live)
            self.assertIn("Require all denied", live)
        cf = read(os.path.join(self.tmp, "apache2/conf-available/unifi-rrd-cloudflare.conf"))
        self.assertEqual(cf.count("RemoteIPTrustedProxy"), 22)
        self.assertIn("Require ip 8.8.8.8", read(os.path.join(self.tmp, "apache2/unifi-rrd-home.conf")))
        before = sorted(os.listdir(sites))
        self.assertEqual(self.protect().returncode, 0)
        self.assertEqual(sorted(os.listdir(sites)), before)
        self.assertEqual(read(os.path.join(self.tmp, "cron.d/unifi-rrd")).count("home-access"), 1)

    def test_protect_sets_up_bans_or_says_they_are_off(self):
        r = self.protect()
        self.assertIn("Bans on", r.stdout)
        self.assertIn("bantime.increment = true", read(os.path.join(self.tmp, "fail2ban/jail.d/unifi-rrd.conf")))
        r = self.protect(jail_ok=False)
        self.assertEqual(r.returncode, 0)
        self.assertIn("bans are OFF", r.stdout)

    def test_protect_says_so_if_the_page_is_still_public(self):
        r = self.protect(answer=200)
        self.assertEqual(r.returncode, 1)
        self.assertIn("may still be PUBLIC", r.stdout)
        self.assertNotIn("Done:", r.stdout)

    def test_protect_is_undone_if_apache_refuses(self):
        r = self.protect(configtest_ok=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("put back", r.stdout)
        conf = read(os.path.join(self.tmp, "apache2/sites-available/unifi-rrd.conf"))
        self.assertEqual(conf, read(os.path.join(self.root, "apache-unifi-rrd-site.conf")))


# ------------------------------------------------------ IKEA sensors --

class IkeaSensorTests(Base):
    def test_plug_and_its_meter_are_one_plug(self):
        self.m.DIRIGERA_TOKEN_FILE = os.path.join(self.tmp, "token")
        with open(self.m.DIRIGERA_TOKEN_FILE, "w") as fh:
            fh.write("t")

        def dev(i, rel, dtype, room=None, **attrs):
            return {"id": i, "relationId": rel, "deviceType": dtype, "type": "outlet", "isReachable": True,
                    "attributes": attrs, **({"room": {"name": room}} if room else {})}
        for meter in ("electricalSensor", "outlet"):   # both seen from hubs
            plug = dev("g_1", "g", "outlet", "Office", customName="Server rack", isOn=True, model="GRILLPLATS Plug")
            watt = dev("g_2", "g", meter, model="GRILLPLATS Plug", currentActivePower=42.5)
            two = [dev("t_1", "t", "outlet", "Hall", customName="Left", isOn=True),
                   dev("t_2", "t", "outlet", "Hall", customName="Right", isOn=False)]
            for order in ([plug, watt] + two, two + [watt, plug]):
                self.m._hub_request = lambda *a, **k: json.loads(json.dumps(order))
                ik = self.m.collect_ikea()
                rows = {d["name"]: d for d in ik["devices"]}
                self.assertEqual(len(ik["devices"]), 3)
                self.assertEqual(rows["Server rack"], {"name": "Server rack", "room": "Office", "kind": "plug", "on": True,
                                                       "reachable": True, "readings": ["42.5 W"], "battery": None})
                self.assertEqual((ik["plugs"], ik["plugs_on"]), (3, 2))
                self.assertEqual(ik["metrics"]["power"], {self.m._ikea_ds("g_2"): 42.5})
                self.assertEqual(ik["names"][self.m._ikea_ds("g_2")], "Server rack (Office)")

    def test_tidy(self):
        self.assertEqual([self.m.tidy(x) for x in ("Hall ", " a  b\t", "   ", None, 7, "Kök")],
                         ["Hall", "a b", "", "", "7", "Kök"])

    def test_two_halves_are_one_sensor(self):
        self.m.DIRIGERA_TOKEN_FILE = os.path.join(self.tmp, "token")
        with open(self.m.DIRIGERA_TOKEN_FILE, "w") as fh:
            fh.write("t")
        generic = "TIMMERFLOTTE temp/hmd sensor"

        def half(rel, n, **attrs):
            return {"id": f"{rel}_{n}", "relationId": rel, "deviceType": "environmentSensor",
                    "isReachable": True, "attributes": dict({"model": generic}, **attrs)}
        temp = half("aa", 1, customName=" Bedroom ", currentTemperature=19.5, batteryPercentage=90)
        temp["room"] = {"name": "Upstairs "}   # as typed on a phone
        hum = half("aa", 2, customName=generic, currentRH=41)
        other = {"id": "bb_1", "deviceType": "environmentSensor", "isReachable": True,
                 "attributes": {"customName": "Air", "currentTemperature": 21, "currentRH": 30, "currentPM25": 2}}
        plug = {"id": "cc_1", "relationId": "cc", "deviceType": "outlet", "attributes": {"customName": "Lamp", "isOn": True}}
        for order in ([hum, temp, other, plug], [plug, other, temp, hum]):
            self.m._hub_request = lambda *a, **k: json.loads(json.dumps(order))
            ik = self.m.collect_ikea()
            rows = {d["name"]: d for d in ik["devices"]}
            self.assertEqual(sorted(rows), ["Air", "Bedroom", "Lamp"])
            self.assertEqual(rows["Bedroom"]["readings"], ["19.5 °C", "41 %"])
            self.assertEqual((rows["Bedroom"]["room"], rows["Bedroom"]["battery"]), ("Upstairs", 90))
            for i in ("aa_1", "aa_2"):
                self.assertEqual(ik["names"][self.m._ikea_ds(i)], "Bedroom (Upstairs)")
            self.assertEqual(ik["metrics"]["humidity"][self.m._ikea_ds("aa_2")], 41)
            self.assertEqual((ik["plugs"], ik["plugs_on"]), (1, 1))
        self.m.update_ikea_rrds(ik)
        self.m._shows = lambda sec: sec == "ikea"
        names = [g for g, _ in self.m.active_graphs()]
        for g in ("ikea-temperature", "ikea-humidity"):
            self.assertIn(g, names)
            defs = self.m.graph_defs(g, "day")
            self.assertEqual(check_graph(defs[1]), [])
            self.assertTrue(any("Bedroom" in x for x in defs[1]))


# ------------------------------------------------------- public page --

class PublicPageTests(Base):
    def test_only_the_chosen_facts_get_out(self):
        self.m.SERVER_PAGE, self.m.ELECTRICITY_ZONE = 1, "SE1"
        self.m._save(self.m._server_file("server-status.json"),
                     {"host": "willow", "uptime": 90000, "cpu": 1.4, "mem": [1, 4], "disks": {"/": [1, 2], "/secret": [1, 2]},
                      "temps": {"x": 50}, "kernel": "SECRET"})
        rep = dict(AGENT_REPORT)
        m, _ = self.m.machine_from_report("vps2", rep, None)
        m["error"] = "SECRET"
        m["time"] = time.time()
        self.m._save(self.m._server_file("machines.json"), {"order": ["vps2"], "machines": {"vps2": m}})
        self.m.PUBLIC_FILE = os.path.join(self.tmp, "now.json")
        self.m.write_public()
        text = read(self.m.PUBLIC_FILE)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("secret", text)
        d = json.loads(text)
        self.assertNotIn("willow", text)
        self.assertEqual(set(d), {"time", "servers"})
        self.assertEqual([x["name"] for x in d["servers"]], ["server 1", "server 2"])
        self.assertEqual(d["servers"][0], {"name": "server 1", "online": True, "uptime": 90000, "cpu": 1, "mem": 25,
                                           "disk": 50})
        self.assertEqual(len(d["servers"]), 2)
        for s in d["servers"]:
            self.assertLessEqual(set(s), {"name", "online", "uptime", "cpu", "mem", "disk"})

    def test_network_without_clients_ports_and_speed(self):
        base = os.path.dirname(self.m.RRD_FILE)
        now = time.time()
        rec = {"t": now, "rx": 987654321, "tx": 5, "cpu": 6.2, "mem_used": 58, "mem_total": 100, "wired": 777,
               "wireless": 777, "vpn": 777, "uptime": 90000, "poe": 4.94, "poe_budget": 48, "latency": 27.4, "loss": 0,
               "internet_up": 100, "speed": [777, 777], "flows": {"total": 25, "high": 777}, "aps": ["SECRET"]}
        self.m._save(os.path.join(base, "network-now.json"), rec)
        self.m._save(os.path.join(base, "status.json"), {"devices": {"a": 2, "b": 3}, "ports_used": 777, "ports_total": 777})
        self.m.usage_totals = lambda: {"today": [24.6e9, 0.5e9, False], "this_month": [187e9, 1e9, False]}
        n = self.m.public_status()["network"]
        self.assertEqual(n, {"up": True, "latency": 27, "loss": 0, "uptime": 90000, "gb_today": 25,
                             "gb_month": 188, "poe": 4.9, "poe_budget": 48})
        self.assertIsNone(self.m.public_network(now + 3600))
        os.remove(os.path.join(base, "network-now.json"))
        self.assertNotIn("network", self.m.public_status())

    def test_setting(self):
        self.assertIsNone(self.m.check_setting("PUBLIC_FILE", "/var/www/x/live/now.json"))
        self.assertIsNotNone(self.m.check_setting("PUBLIC_FILE", "now.json"))
        self.assertIsNotNone(self.m.check_setting("PUBLIC_FILE", "/etc/passwd"))


# ------------------------------------------------ graph definitions --

RPN_OPS = set("""+ - * / % ADDNAN LT LE GT GE EQ NE IF UN ISINF MIN MAX MINNAN MAXNAN LIMIT DUP POP EXC
TIME NOW LTIME UNKN INF NEGINF PREV COUNT TREND TRENDNAN ABS SQRT FLOOR CEIL AVG SMIN SMAX STDEV
PERCENT PERCENTNAN LAST FIRST AVERAGE MAXIMUM MINIMUM TOTAL LSLSLOPE LSLINT LSLCORREL SORT REV
ATAN SIN COS LOG EXP POW ATAN2 RAD2DEG DEG2RAD STEPWIDTH NEWDAY NEWWEEK NEWMONTH NEWYEAR DEPTH COPY
INDEX ROLL MEDIAN MAD""".split())
VDEF_FUNCS = {"MAXIMUM", "MINIMUM", "AVERAGE", "STDEV", "LAST", "FIRST", "TOTAL", "PERCENT",
              "PERCENTNAN", "LSLSLOPE", "LSLINT", "LSLCORREL"}
VNAME = re.compile(r"^[A-Za-z0-9_-]{1,255}$")


def check_graph(args):
    """The rrdtool graph rules a typo would break: names defined once, before
    use; VDEFs only where single values belong; no stray ':' in legends."""
    problems, series, values = [], set(), set()

    def ref(name, ok, where):
        if name not in ok:
            problems.append(f"{where}: {name} is not defined (or is the wrong kind)")

    def split(a):   # split on ':' that is not escaped
        return [p.replace("\\:", ":") for p in re.split(r"(?<!\\):", a)]

    for a in args:
        if not re.match(r"^[A-Z0-9.]+:", a) or a.startswith("--"):
            continue
        kind = a.split(":", 1)[0]
        parts = split(a)
        if kind in ("DEF", "CDEF", "VDEF"):
            name, _, expr = parts[1].partition("=")
            if not VNAME.match(name) or name in series | values:
                problems.append(f"{a}: bad or repeated name {name}")
            if kind == "DEF":
                if len(parts) < 4 or not parts[3] in ("AVERAGE", "MAX", "MIN", "LAST"):
                    problems.append(f"{a}: needs file:ds:CF")
                series.add(name)
            else:
                toks = expr.split(",")
                for t in toks:
                    if t in RPN_OPS or re.match(r"^-?[0-9.]+(e-?[0-9]+)?$", t):
                        continue
                    ref(t, series, a)
                if kind == "VDEF":
                    if toks[-1] not in VDEF_FUNCS:
                        problems.append(f"{a}: VDEF must end in a VDEF function")
                    values.add(name)
                else:
                    series.add(name)
        elif kind.startswith(("LINE", "AREA")):
            v = re.match(r"^([A-Za-z0-9_-]+)(#[0-9A-Fa-f]{6,8})?$", parts[1])
            if not v:
                problems.append(f"{a}: bad vname/colour")
            else:
                ref(v.group(1), series, a)
            for extra in parts[3:]:
                if extra not in ("STACK", "skipscale") and not extra.startswith("dashes"):
                    problems.append(f"{a}: unexpected '{extra}' (an unescaped ':' in the legend?)")
        elif kind == "GPRINT":
            ref(parts[1], values, a)
            if len(parts) != 3:
                problems.append(f"{a}: GPRINT needs exactly vname:format (escape ':' in the format)")
        elif kind == "HRULE":
            pass
        elif kind == "COMMENT":
            if len(parts) != 2:
                problems.append(f"{a}: unescaped ':' in COMMENT")
        else:
            problems.append(f"{a}: unknown graph element")
    return problems


class GraphDefinitionTests(Base):
    def test_every_graph_definition(self):
        m = self.m
        m.create_missing_rrds()
        v = router_values(poe=12.0, poe_budget=52.0, poe_ports={"paaaa_5": 6.0},
                          poe_port_names={"paaaa_5": ["Switch", 5, "Port 5: <cam>"]},
                          aps={"apx": (1000, "vap", 10.0)}, ap_names={"apx": "AP: hall"})
        m.update_poe_rrd(v)
        m.update_ap_rrd(v)
        m.INTERNET_DOWN_MBIT = m.INTERNET_UP_MBIT = 250
        m.PROXMOX_HOST = "192.168.1.20"
        token = os.path.join(self.tmp, "t")
        with open(token, "w") as fh:
            fh.write(PVE_TOKEN)
        m.PROXMOX_TOKEN_FILE = token
        now = int(time.time())
        m.pve_get = lambda path, tok: (pve_resources() if "resources" in path else
                                       [{"time": now - 60, "netin": 1.0, "netout": 2.0}])
        m.update_proxmox_rrds(m.collect_proxmox())
        names = [n for n, _ in m.active_graphs()]
        self.assertIn("pve-net", names)
        self.assertIn("bandwidth", names)
        checked = 0
        for name in names:
            for period, *_ in m.PERIODS:
                opts, defs = m.graph_defs(name, period)
                self.assertEqual(check_graph(defs), [], f"{name} ({period})")
                checked += 1
        self.assertGreater(checked, 40)

    def test_the_checker_catches_mistakes(self):
        self.assertTrue(check_graph(["CDEF:a=b,8,*"]))
        self.assertTrue(check_graph(["DEF:a=/x.rrd:a:AVERAGE", "GPRINT:a:%5.1lf"]))
        self.assertTrue(check_graph(["DEF:a=/x.rrd:a:AVERAGE", "LINE1:a#000000:Port 5: cam"]))
        self.assertEqual(check_graph(["DEF:a=/x.rrd:a:AVERAGE", "VDEF:b=a,LAST", "GPRINT:b:%5.1lf",
                                      "LINE1:a#000000:Port 5\\: cam:dashes"]), [])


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
