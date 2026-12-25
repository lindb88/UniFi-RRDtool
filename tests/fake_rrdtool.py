#!/usr/bin/env python3
"""A stand-in for rrdtool, for the tests: it keeps each RRD's data sources,
last update time and every stored row in a JSON file next to the "RRD", and
behaves like rrdtool where the tests depend on it (create, update with
timestamps, --template and --skip-past-updates, last, info, tune, graph).

Failures can be forced with environment variables:
  FAKE_RRD_FAIL=<word>         any call whose arguments contain <word> fails
  FAKE_RRD_FAIL_AFTER_ROWS=<n> an update stores n rows, then fails
"""
import json
import os
import sys
import time


def state_path(rrd):
    # FAKE_RRD_STATE=<folder> keeps the state out of the data folder (for
    # tests that copy the whole folder, like --export).
    folder = os.environ.get("FAKE_RRD_STATE")
    if folder:
        return os.path.join(folder, os.path.abspath(rrd).replace("/", "%") + ".json")
    return rrd + ".fake.json"


def load(rrd):
    with open(state_path(rrd)) as fh:
        return json.load(fh)


def save(rrd, st):
    with open(state_path(rrd), "w") as fh:
        json.dump(st, fh)


def fail(msg):
    print("ERROR: " + msg, file=sys.stderr)
    sys.exit(1)


def main(args):
    with open(os.environ.get("FAKE_RRD_LOG", os.devnull), "a") as fh:
        fh.write(json.dumps(args) + "\n")
    word = os.environ.get("FAKE_RRD_FAIL")
    if word and any(word in a for a in args):
        if args[0] == "graph":                 # a half-written image, like a real failure can leave
            with open(args[1], "wb") as fh:
                fh.write(b"\x89PNG partial")
        fail(f"forced failure ({word})")
    cmd, rest = args[0], args[1:]
    if cmd == "create":
        rrd = rest[0]
        if "--no-overwrite" in rest and os.path.exists(rrd):
            fail("file exists")
        start = int(time.time()) - 10
        if "--start" in rest:
            start = int(rest[rest.index("--start") + 1])
        ds = [{"name": a.split(":")[1], "type": a.split(":")[2], "max": a.split(":")[5]}
              for a in rest if a.startswith("DS:")]
        open(rrd, "w").close()
        save(rrd, {"ds": ds, "last": start, "rows": []})
    elif cmd == "last":
        print(load(rest[0])["last"])
    elif cmd == "info":
        st = load(rest[0])
        for i, d in enumerate(st["ds"]):
            print(f'ds[{d["name"]}].index = {i}')
            print(f'ds[{d["name"]}].type = "{d["type"]}"')
            print(f'ds[{d["name"]}].max = {"NaN" if d["max"] in ("U", "NaN") else d["max"]}')
    elif cmd == "tune":
        rrd = rest[0]
        st = load(rrd)
        i = 1
        while i < len(rest):
            a = rest[i]
            if a.startswith("DS:"):
                p = a.split(":")
                st["ds"].append({"name": p[1], "type": p[2], "max": p[5]})
            elif a == "--maximum":
                name, val = rest[i + 1].split(":")
                for d in st["ds"]:
                    if d["name"] == name:
                        d["max"] = val
                i += 1
            i += 1
        save(rrd, st)
    elif cmd == "update":
        rrd = rest[0]
        st = load(rrd)
        names = [d["name"] for d in st["ds"]]
        skip_past = "--skip-past-updates" in rest
        template = None
        if "--template" in rest:
            template = rest[rest.index("--template") + 1].split(":")
        rows = [a for a in rest[1:] if a[:1].isdigit() or a.startswith("N:")]
        limit = os.environ.get("FAKE_RRD_FAIL_AFTER_ROWS")
        for n, row in enumerate(rows):
            if limit is not None and n >= int(limit):
                save(rrd, st)
                fail("forced failure after %s rows" % limit)
            ts, *vals = row.split(":")
            ts = int(time.time()) if ts == "N" else int(ts)
            if ts <= st["last"]:
                if skip_past:
                    continue
                save(rrd, st)
                fail(f"illegal attempt to update using time {ts} when last update time is {st['last']}")
            cols = template or names
            if len(vals) != len(cols) or any(c not in names for c in cols):
                fail("expected %d data source readings (got %d)" % (len(cols), len(vals)))
            st["rows"].append({"t": ts, "v": dict(zip(cols, vals))})
            st["last"] = ts
        save(rrd, st)
    elif cmd == "dump":            # XML-ish, with the parts a real dump has that matter here
        st = load(rest[0])
        out = ["<rrd>"]
        for d in st["ds"]:
            out.append(f"<ds><name> {d['name']} </name><type> {d.get('type', 'GAUGE')} </type>"
                       f"<last_ds> 123 </last_ds></ds>")
        out.append("<!-- fake:" + json.dumps(st) + " -->")
        out.append("</rrd>")
        print("\n".join(out))
    elif cmd == "restore":         # restore <xml> <rrd>; never overwrites
        import re
        xml_path, rrd = rest[-2], rest[-1]
        if os.path.exists(rrd) or os.path.exists(state_path(rrd)):
            fail(f"{rrd} exists")
        text = open(xml_path).read()
        st = json.loads(re.search(r"<!-- fake:(.*) -->", text).group(1))
        for d, t in zip(st["ds"], re.findall(r"<type>\s*(\w+)\s*</type>", text)):
            d["type"] = t
        st["last_ds"] = re.findall(r"<last_ds>([^<]*)</last_ds>", text)
        open(rrd, "w").close()
        save(rrd, st)
    elif cmd == "graph":
        with open(rest[0], "wb") as fh:
            fh.write(b"\x89PNG fake")
    else:
        fail("unknown command " + cmd)


if __name__ == "__main__":
    main(sys.argv[1:])
