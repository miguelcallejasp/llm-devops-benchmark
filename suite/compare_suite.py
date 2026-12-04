#!/usr/bin/env python3
"""Side-by-side of two run_suite.sh runs (speed + accuracy), as Markdown tables.
  python3 -I compare_suite.py LABEL_A LABEL_B
"""
import json, os, re, sys

A, B = sys.argv[1], sys.argv[2]
H = os.path.dirname(os.path.abspath(__file__))
R = os.path.join(H, "bench-results")


def load(prefix, label):
    p = os.path.join(R, f"{prefix}_{label}.json")
    return json.load(open(p)) if os.path.exists(p) else None


def ratio(a, b, higher_better=True):
    if not a or not b: return ""
    r = b / a if higher_better else a / b
    return f"{r:.2f}×"


def row(name, a, b, fmt="{}", hb=True):
    fa = fmt.format(a) if a is not None else "–"; fb = fmt.format(b) if b is not None else "–"
    print(f"| {name} | {fa} | {fb} | {ratio(a, b, hb) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else ''} |")


def head(title):
    print(f"\n### {title}\n\n| | {A} | {B} | speed-up |\n|---|---:|---:|---:|")


# --- act_ab ---
aa, ab = load("actab", A), load("actab", B)
if aa and ab:
    head("act_ab: cold prefill and decode with the context cached")
    for size in ("16000", "32000", "64000", "128000"):
        ma, mb = aa["sections"]["AB"]["median"][size], ab["sections"]["AB"]["median"][size]
        row(f"{int(size)//1000}k cold time to first token (s)", ma["cold_ttft_s"], mb["cold_ttft_s"], hb=False)
    for size in ("16000", "32000", "64000", "128000"):
        ma, mb = aa["sections"]["AB"]["median"][size], ab["sections"]["AB"]["median"][size]
        row(f"{int(size)//1000}k decode (tok/s)", ma["decode_tps"], mb["decode_tps"])
    head("act_ab: accuracy")
    c, d = aa["sections"]["C"], ab["sections"]["C"]
    print(f"| needles among decoys, 64k + 200k | {c['needles_ok']}/{c['needles_total']} | {d['needles_ok']}/{d['needles_total']} | |")
    print(f"| three facts at 128k | {c['three_facts']}/3 | {d['three_facts']}/3 | |")
    c, d = aa["sections"]["D"], ab["sections"]["D"]
    print(f"| exact-answer questions | {c['ok']}/{c['total']} | {d['ok']}/{d['total']} | |")
    print(f"| median tokens per exact answer | {c['median_tokens']} | {d['median_tokens']} | |")
    c, d = aa["sections"]["E"], ab["sections"]["E"]
    print(f"| outputs with CJK drift | {c['outputs_with_cjk']}/{c['total']} | {d['outputs_with_cjk']}/{d['total']} | |")

# --- state_ab ---
sa, sb = load("stateab", A), load("stateab", B)
if sa and sb:
    head("state_ab: cold vs resumed from a cached state")
    x, y = sa["sections"]["R"], sb["sections"]["R"]
    print(f"| R cold correct | {x['cold_ok']}/{x['items']} | {y['cold_ok']}/{y['items']} | |")
    print(f"| R warm correct | {x['warm_ok']}/{x['warm_total']} | {y['warm_ok']}/{y['warm_total']} | |")
    print(f"| R warm answer identical to cold | {x['agree']}/{x['warm_total']} | {y['agree']}/{y['warm_total']} | |")
    print(f"| R warm served from cache (>90%) | {x['warm_hits']}/{x['warm_total']} | {y['warm_hits']}/{y['warm_total']} | |")
    x, y = sa["sections"]["F"], sb["sections"]["F"]
    print(f"| F warm correct (8 questions × 4 sizes) | {x['warm_ok']}/{x['warm_total']} | {y['warm_ok']}/{y['warm_total']} | |")
    print(f"| F cold correct (32k, 64k) | {x['cold_ok']}/{x['cold_total']} | {y['cold_ok']}/{y['cold_total']} | |")
    x, y = sa["sections"]["T"], sb["sections"]["T"]
    print(f"| T 6-turn warm correct | {x['warm_ok']}/{x['turns']} | {y['warm_ok']}/{y['turns']} | |")
    print(f"| T 6-turn cold correct | {x['cold_ok']}/{x['turns']} | {y['cold_ok']}/{y['turns']} | |")

    def same_answers(s):  # F and T: warm vs cold text, same question, same run
        out = {}
        for sec in ("F", "T"):
            rows = s["sections"][sec]["rows"]; key = ("size", "team") if sec == "F" else ("turn",)
            w = {tuple(r[k] for k in key): r["got"] for r in rows if r["mode"] == "warm"}
            c = {tuple(r[k] for k in key): r["got"] for r in rows if r["mode"] == "cold"}
            both = [k for k in c if k in w]
            out[sec] = (sum(w[k].strip() == c[k].strip() for k in both), len(both))
        return out
    pa, pb = same_answers(sa), same_answers(sb)
    for sec in ("F", "T"):
        print(f"| {sec} warm answer identical to cold | {pa[sec][0]}/{pa[sec][1]} | {pb[sec][0]}/{pb[sec][1]} | |")

    # paired across versions: same seed => same contexts and questions
    def keyed(s):
        d = {}
        for r in s["sections"]["R"]["rows"]: d[("R", r["size"], r["team"])] = r["cold"]
        for r in s["sections"]["T"]["rows"]: d[("T", r["mode"], r["turn"])] = r["got"]
        return d
    ka, kb = keyed(sa), keyed(sb)
    common = [k for k in ka if k in kb]
    if sa.get("seed") == sb.get("seed"):
        print(f"| same answer as {A}, same question (R cold + T) | | {sum(ka[k].strip() == kb[k].strip() for k in common)}/{len(common)} | |")

    def ttft(s, mode):
        rows = [r for r in s["sections"]["F"]["rows"] if r["mode"] == mode]
        v = sorted(r["ttft_s"] for r in rows); return v[len(v) // 2] if v else None
    row("F warm time to first token, median (s)", ttft(sa, "warm"), ttft(sb, "warm"), hb=False)

# --- bench / longctx ---
ba, bb = load("results", A), load("results", B)
if ba and bb:
    head("bench.py")
    ta, tb = ba["tests"], bb["tests"]
    for k in ta:
        if k not in tb: continue
        ma, mb = ta[k].get("median", {}), tb[k].get("median", {})
        if k.startswith("prefill_cold"): row(f"{k} prefill (tok/s)", ma.get("prefill_tps"), mb.get("prefill_tps"))
        elif k.startswith("decode"): row(f"{k} (tok/s)", ma.get("decode_tps"), mb.get("decode_tps"))
        elif k.startswith("concurrency"): row(f"{k} aggregate (tok/s)", ta[k].get("aggregate_tps"), tb[k].get("aggregate_tps"))
la, lb = load("longctx", A), load("longctx", B)
if la and lb:
    head("longctx.py")
    for x, y in zip(la["tests"], lb["tests"]):
        cold = x.get("needle") is not None and x.get("prefill_tps", 0) < 100000
        name = f"~{x.get('target', 0)//1000}k " + ("cold" if cold else "cached")
        if cold:
            row(f"{name} time to first token (s)", x["ttft_s"], y["ttft_s"], hb=False)
            print(f"| {name} needle found | {x.get('needle_found')} | {y.get('needle_found')} | |")
        else:
            row(f"{name} decode (tok/s)", x.get("decode_tps"), y.get("decode_tps"))

# --- model eval ---
ev = os.path.join(H, "..", "engineering-eval", "results")
fa = [f for f in os.listdir(ev) if f"_{A}_" in f]; fb = [f for f in os.listdir(ev) if f"_{B}_" in f]
if fa and fb:
    ea, eb = json.load(open(os.path.join(ev, fa[0]))), json.load(open(os.path.join(ev, fb[0])))
    head("8-task eval, medium")
    print(f"| score | {sum(r['ok'] for r in ea)}/8 | {sum(r['ok'] for r in eb)}/8 | |")
    for r1 in ea:
        r2 = next(r for r in eb if r["id"] == r1["id"])
        print(f"| {r1['id']} | {'PASS' if r1['ok'] else 'FAIL'} {r1['secs']}s | {'PASS' if r2['ok'] else 'FAIL'} {r2['secs']}s | |")


def one_runs(label, task):
    t = open(os.path.join(R, f"suite_{label}.log")).read()
    m = re.search(rf"== {task} x\d+\n(.*?)\n\n", t, re.S)
    return (len(re.findall(r"^run\d+ PASS", m.group(1), re.M)), len(re.findall(r"^run\d+ ", m.group(1), re.M))) if m else (0, 0)


for task in ("gcloud_nodepools", "kubectl_restarts"):
    x, y = one_runs(A, task), one_runs(B, task)
    print(f"| {task} repeats | {x[0]}/{x[1]} | {y[0]}/{y[1]} | |")
