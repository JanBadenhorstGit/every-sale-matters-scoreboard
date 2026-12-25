#!/usr/bin/env python3
"""Fail if a published data file holds a phone, ID or student number, or an email address.
ads.json is exempt: it holds advertising IDs only."""
import json, pathlib, re, sys

DATA = pathlib.Path(__file__).resolve().parent / "data"
FILES = [DATA.parent.parent / "scoreboard.json"] + [DATA / f"{n}.json" for n in ("sales", "payments", "collections", "leads")]


def strings(o):
    if isinstance(o, dict):
        for k, v in o.items():
            yield k; yield from strings(v)
    elif isinstance(o, list):
        for v in o: yield from strings(v)
    elif isinstance(o, str): yield o


def personal(s):
    if re.match(r"20\d\d-\d\d", s) or s.startswith("http"): return False
    return bool(re.search(r"\d(?:[\s().+-]?\d){7,}|SAPTY\d|\S@\S+\.\S", s))


bad = 0
for f in FILES:
    n = len({s for s in strings(json.loads(f.read_text())) if personal(s)})
    if n: print(f"{f.name}: {n} entries look like personal details"); bad += n
if bad: sys.exit("privacy check FAILED")
print("privacy check passed")
