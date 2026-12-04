#!/usr/bin/env python3
"""Compare a workload-eval run against the saved baseline.

  python3 compare2.py results_NEW.json [BASELINE.json]

Baseline defaults to ./BASELINE.json. Prints per-category scores and every
per-task PASS->FAIL regression / FAIL->PASS improvement. Exit code 1 if the new
run scores below baseline (useful in scripts).
"""
import json, os, sys, collections

HERE = os.path.dirname(os.path.abspath(__file__))
new_p = sys.argv[1]
base_p = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "BASELINE.json")

def load(p):
    """Accept new {meta, results} files and old flat-list results."""
    d = json.load(open(p))
    if isinstance(d, dict):
        return d.get("meta", {}), d.get("results", [])
    return {}, d

meta_n, new = load(new_p)
meta_o, old = load(base_p)
new = {r["id"]: r for r in new}
old = {r["id"]: r for r in old}

def describe(tag, meta, rs):
    eng = (meta.get("engine") or {})
    t = meta.get("totals") or {}
    bits = [meta.get("model", "?"), "effort=" + str((meta.get("extra_body") or {}).get("reasoning_effort", "-")),
            "wall=%ss" % meta.get("wall_secs", "?"),
            "tok/s=%s" % t.get("tok_per_sec_aggregate", "?"),
            "completion_tok=%s" % t.get("completion_tokens", "?"),
            "health=%s" % eng.get("health", "?")]
    if not meta:
        bits = ["(no meta — old-format results file)"]
    print("%s: %s" % (tag, "  ".join(str(b) for b in bits)))

def score(rs):
    c = collections.Counter()
    for r in rs.values():
        c[(r["cat"], "ok")] += r["ok"]
        c[(r["cat"], "n")] += 1
    return c

print("baseline: %s   new: %s" % (os.path.basename(base_p), os.path.basename(new_p)))
describe("new", meta_n, new)
describe("base", meta_o, old)
cats = sorted({r["cat"] for r in list(new.values()) + list(old.values())})
reg = impr = 0
for c in cats:
    o = sum(1 for r in old.values() if r["cat"] == c and r["ok"]); on = sum(1 for r in old.values() if r["cat"] == c)
    n = sum(1 for r in new.values() if r["cat"] == c and r["ok"]); nn = sum(1 for r in new.values() if r["cat"] == c)
    flag = "" if (o, on) == (n, nn) else ("  %s" % ("UP" if (n / max(nn, 1)) > (o / max(on, 1)) else "DOWN"))
    print("  %-13s new %2d/%-2d   base %2d/%-2d%s" % (c, n, nn, o, on, flag))
print("-" * 64)
for tid in sorted(set(old) | set(new)):
    o, n = old.get(tid), new.get(tid)
    if o and n and o["ok"] and not n["ok"]:
        reg += 1; print("REGRESSION  %-24s base PASS -> new FAIL: %s" % (tid, n["note"][:110]))
    if o and n and not o["ok"] and n["ok"]:
        impr += 1; print("IMPROVED    %-24s base FAIL -> new PASS" % tid)
    if o and not n: print("MISSING     %-24s not run in new results" % tid)
to = sum(r["ok"] for r in old.values()); tn = sum(r["ok"] for r in new.values())
print("-" * 64)
print("TOTAL   new %d/%d (%.0f%%)  baseline %d/%d (%.0f%%)   regressions=%d improvements=%d" %
      (tn, len(new), 100 * tn / max(len(new), 1), to, len(old), 100 * to / max(len(old), 1), reg, impr))
sys.exit(0 if tn >= to else 1)
