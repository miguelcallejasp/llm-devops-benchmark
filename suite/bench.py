#!/usr/bin/env python3
"""Engine benchmark: prefill and decode speed over the OpenAI streaming API.

Same requests for every engine. Talks to the engine directly (no proxy).

  python3 -I bench.py LABEL BASE_URL MODEL [--key KEY] [--max-prefill 60000] [--reps 3]

Measures
  prefill  cold: unique random prefix per request so no prefix cache can help.
           warm: the exact same prompt sent again (prefix cache path).
           prefill tok/s = prompt_tokens / time-to-first-token.
  decode   thinking off, 256 / 1024 / 2048 max tokens; tok/s = (completion-1) / (t_last - t_first).
           one thinking-on run (reasoning_effort medium).
  concurrency  1, 2, 3 parallel decode streams of 512 tokens.
Engine-native timings (llama.cpp "timings") are recorded when the engine sends them.
"""
import argparse, json, random, statistics, threading, time, urllib.request, os, sys

ap = argparse.ArgumentParser()
ap.add_argument("label"); ap.add_argument("base"); ap.add_argument("model")
ap.add_argument("--key", default=os.environ.get("KEY", "none"))
ap.add_argument("--max-prefill", type=int, default=60000)
ap.add_argument("--reps", type=int, default=3)
ap.add_argument("--out", default=None)
a = ap.parse_args()

NO_THINK = {"chat_template_kwargs": {"enable_thinking": False}}
THINK_MED = {"reasoning_effort": "medium", "chat_template_kwargs": {"reasoning_effort": "medium"}}
SAMPLING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20}  # Qwen non-thinking defaults, same for all engines

WORDS = ("cluster node pod scheduler latency throughput replica volume ingress gateway token cache "
         "kernel memory bandwidth tensor quantize metal shader batch prefill decode router proxy "
         "deployment rollout metric alert budget region zone failover backup snapshot index shard "
         "query vector embed stream socket packet header payload schema migration commit branch").split()

def filler(n_words, seed):
    r = random.Random(seed)
    out, line = [], []
    for i in range(n_words):
        line.append(r.choice(WORDS))
        if len(line) == 14:
            out.append(" ".join(line) + "."); line = []
    return " ".join(out)

def stream(prompt, max_tokens, extra):
    body = {"model": a.model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens,
            "stream": True, "stream_options": {"include_usage": True}, **SAMPLING, **extra}
    req = urllib.request.Request(a.base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + a.key})
    t0 = time.time(); tfirst = tlast = None; usage = {}; timings = None; chunks = 0
    with urllib.request.urlopen(req, timeout=1800) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line == "data: [DONE]":
                continue
            ch = json.loads(line[5:])
            if ch.get("usage"): usage = ch["usage"]
            if ch.get("timings"): timings = ch["timings"]
            for c in ch.get("choices", []):
                d = c.get("delta") or {}
                if d.get("content") or d.get("reasoning_content") or d.get("reasoning"):
                    now = time.time(); chunks += 1
                    tfirst = tfirst or now; tlast = now
    tend = time.time()
    pt = usage.get("prompt_tokens", 0); ct = usage.get("completion_tokens", 0)
    ttft = (tfirst or tend) - t0
    span = (tlast - tfirst) if (tfirst and tlast and tlast > tfirst) else None
    res = dict(prompt_tokens=pt, completion_tokens=ct, ttft_s=round(ttft, 3),
               prefill_tps=round(pt / ttft, 1) if ttft > 0 else None,
               decode_tps=round((ct - 1) / span, 1) if span and ct > 1 else None,
               total_s=round(tend - t0, 2), cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
    if timings:
        res["engine_prefill_tps"] = round(timings.get("prompt_per_second") or 0, 1)
        res["engine_decode_tps"] = round(timings.get("predicted_per_second") or 0, 1)
        res["engine_prompt_n"] = timings.get("prompt_n")
    return res

def med(rows, k):
    v = [r[k] for r in rows if r.get(k) is not None]
    return round(statistics.median(v), 1) if v else None

results = dict(label=a.label, base=a.base, model=a.model, started=time.strftime("%Y-%m-%d %H:%M:%S"), tests={})
def record(name, rows):
    results["tests"][name] = dict(runs=rows, median={k: med(rows, k) for k in
        ("prompt_tokens", "completion_tokens", "ttft_s", "prefill_tps", "decode_tps", "engine_prefill_tps", "engine_decode_tps")})
    m = results["tests"][name]["median"]
    print(f"{name:28s} prompt={m['prompt_tokens']} out={m['completion_tokens']} ttft={m['ttft_s']}s "
          f"prefill={m['prefill_tps']} tok/s decode={m['decode_tps']} tok/s"
          + (f"  [engine: prefill {m['engine_prefill_tps']} decode {m['engine_decode_tps']}]" if m['engine_decode_tps'] else ""), flush=True)

print(f"== {a.label}  {a.base}  {a.model}", flush=True)
print("warm-up", stream("Say hi.", 16, NO_THINK), flush=True)

# --- prefill ---------------------------------------------------------------
# ~1.3 tokens per filler word for this vocabulary; sizes are approximate, real counts are recorded.
nonce = random.Random().randrange(10**12)
for target in [t for t in (1000, 8000, 32000, 60000) if t <= a.max_prefill]:
    words = int(target / 1.3)
    rows = []
    for i in range(a.reps):
        p = f"[run {nonce}-{target}-{i}] " + filler(words, f"{nonce}-{target}-{i}") + "\n\nReply with the single word OK."
        rows.append(stream(p, 4, NO_THINK))
    record(f"prefill_cold_{target//1000}k", rows)
    rows = [stream(p, 4, NO_THINK) for _ in range(a.reps)]  # same prompt as the last cold run
    record(f"prefill_warm_{target//1000}k", rows)

# --- decode ----------------------------------------------------------------
ESSAY = ("Write a long, detailed, continuous technical explanation of how a Kubernetes cluster schedules, "
         "runs, scales and heals workloads: the scheduler's filtering and scoring, taints and tolerations, "
         "affinity, the kubelet, probes, the horizontal and vertical autoscalers, and what happens during a "
         "node failure. Plain prose, no headings, no lists. Keep writing until you are stopped.")
for n in (256, 1024, 2048):
    record(f"decode_{n}", [stream(ESSAY + f" (variant {i})", n, NO_THINK) for i in range(a.reps)])
record("decode_thinking_medium_2048", [stream(ESSAY, 2048, THINK_MED) for _ in range(max(1, a.reps - 1))])

# --- concurrency -------------------------------------------------------------
for n in (1, 2, 3):
    res = [None] * n
    def w(i): res[i] = stream(ESSAY + f" (stream {i})", 512, NO_THINK)
    th = [threading.Thread(target=w, args=(i,)) for i in range(n)]
    t = time.time(); [x.start() for x in th]; [x.join() for x in th]; wall = time.time() - t
    agg = round(sum(r["completion_tokens"] for r in res) / wall, 1)
    results["tests"][f"concurrency_{n}"] = dict(runs=res, aggregate_tps=agg, wall_s=round(wall, 2),
                                               median={"decode_tps": med(res, "decode_tps"), "ttft_s": med(res, "ttft_s")})
    print(f"concurrency_{n:<16d} per-stream decode {[r['decode_tps'] for r in res]} ttft {[r['ttft_s'] for r in res]} aggregate {agg} tok/s", flush=True)

results["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
out = a.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), f"results_{a.label}.json")
json.dump(results, open(out, "w"), indent=1)
print("saved", out)
