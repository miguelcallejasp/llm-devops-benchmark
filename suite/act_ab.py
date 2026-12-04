#!/usr/bin/env python3
"""Speed + accuracy suite for comparing engine settings or models on the same server.

  KEY=... python3 -I act_ab.py LABEL BASE_URL MODEL [--sections ABCDE] [--reps 2]

Every prompt starts with a per-run nonce, so nothing is served from a prefix cache filled by an
earlier run (or by the other configuration). Sections:
  A  cold time-to-first-token at 16k / 32k / 64k / 128k , each followed by B on the same, now cached, context
  B  decode speed with that long context cached
  C  needle retrieval with near-identical distractors at 10/50/90% depth at ~64k and ~200k, and
     a 3-fact recall at ~128k (sensitive to attention precision)
  D  12 exact-answer questions of different kinds (arithmetic, dates, strings, base conversion,
     Kubernetes rollout math...), thinking medium, graded by computed answers
  E  language drift: long English answers at the model card's thinking sampling
     (temperature 1.0, top_p 0.95, top_k 20), CJK characters counted in reasoning and answer,
     short-context and at ~64k
Results: bench-results/actab_LABEL.json
"""
import argparse, datetime, json, math, os, random, re, statistics, time, urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("label"); ap.add_argument("base"); ap.add_argument("model")
ap.add_argument("--key", default=os.environ.get("KEY", "none"))
ap.add_argument("--sections", default="ABCDE")
ap.add_argument("--reps", type=int, default=2)
a = ap.parse_args()

NONCE = f"{random.SystemRandom().randrange(16**8):08x}"
NO_THINK = {"chat_template_kwargs": {"enable_thinking": False}, "temperature": 0.0}
THINK_MED = {"reasoning_effort": "medium", "temperature": 0.2}
THINK_CARD = {"reasoning_effort": "medium", "temperature": 1.0, "top_p": 0.95, "top_k": 20}
WORDS = ("cluster node pod scheduler latency throughput replica volume ingress gateway token cache "
         "kernel memory bandwidth tensor quantize metal shader batch prefill decode router proxy "
         "deployment rollout metric alert budget region zone failover backup snapshot index shard "
         "query vector embed stream socket packet header payload schema migration commit branch").split()
CJK = re.compile(r"[　-〿぀-ヿ㐀-䶿一-鿿가-힯＀-￯]")

def filler(n_words, seed):
    r = random.Random(seed); out = []
    for _ in range(0, n_words, 14):
        out.append(" ".join(r.choice(WORDS) for _ in range(14)) + ".")
    return " ".join(out)

def words_for(tokens):  # filler runs ~1.15 tokens per word
    return int(tokens / 1.15)

# MIN_ANSWER_TOKENS (env, off by default): raise the tiny answer caps (<= 64 tokens) for models that
# reason even with enable_thinking=false (Inkling-2-Mini), so recall answers aren't cut off mid-thought.
MIN_ANS = int(os.environ.get("MIN_ANSWER_TOKENS", "0"))

def stream(prompt, max_tokens, extra):
    if max_tokens <= 64: max_tokens = max(max_tokens, MIN_ANS)
    body = {"model": a.model, "messages": [{"role": "user", "content": f"[run {NONCE}] " + prompt}],
            "max_tokens": max_tokens, "stream": True, "stream_options": {"include_usage": True}, **extra}
    req = urllib.request.Request(a.base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + a.key})
    t0 = time.time(); tfirst = tlast = None; usage = {}; content = []; reasoning = []; finish = None
    with urllib.request.urlopen(req, timeout=3600) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line == "data: [DONE]": continue
            ch = json.loads(line[5:])
            if ch.get("usage"): usage = ch["usage"]
            for c in ch.get("choices", []):
                finish = c.get("finish_reason") or finish
                d = c.get("delta") or {}
                if d.get("content"): content.append(d["content"])
                rc = d.get("reasoning_content") or d.get("reasoning")
                if rc: reasoning.append(rc)
                if d.get("content") or rc:
                    now = time.time(); tfirst = tfirst or now; tlast = now
    pt, ct = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
    ttft = (tfirst or time.time()) - t0
    dec = (ct - 1) / (tlast - tfirst) if tfirst and tlast and tlast > tfirst and ct > 1 else None
    return dict(prompt_tokens=pt, completion_tokens=ct,
                cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
                ttft_s=round(ttft, 2), decode_tps=round(dec, 1) if dec else None, finish=finish,
                content="".join(content).strip(), reasoning="".join(reasoning))

res = dict(label=a.label, model=a.model, nonce=NONCE, started=time.strftime("%Y-%m-%d %H:%M:%S"), sections={})
def save():
    res["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bench-results", f"actab_{a.label}.json")
    json.dump(res, open(out, "w"), indent=1)
    return out

# --- A + B: cold TTFT sweep, then decode on the cached context --------------------------------
if "A" in a.sections or "B" in a.sections:
    rows = []
    for size in (16000, 32000, 64000, 128000):
        for rep in range(a.reps):
            base = filler(words_for(size), f"ab-{NONCE}-{size}-{rep}")
            cold = stream(f"[ctx {size}-{rep}] " + base + "\n\nIn one word: which word appears first in the text above?", 8, NO_THINK)
            warm = stream(f"[ctx {size}-{rep}] " + base + "\n\nWrite a 400-word essay about cluster failover. Plain English.", 512, NO_THINK)
            row = dict(size=size, rep=rep, prompt_tokens=cold["prompt_tokens"], cold_ttft_s=cold["ttft_s"],
                       cold_cached=cold["cached_tokens"],
                       prefill_tps=round(cold["prompt_tokens"] / cold["ttft_s"]) if cold["ttft_s"] else None,
                       decode_ctx_tokens=warm["prompt_tokens"], decode_cached=warm["cached_tokens"],
                       decode_tps=warm["decode_tps"], decode_out=warm["completion_tokens"])
            rows.append(row)
            print(f"A/B {size//1000:>4}k rep{rep}: prompt={row['prompt_tokens']} cold TTFT {row['cold_ttft_s']}s "
                  f"({row['prefill_tps']} tok/s, cached {row['cold_cached']}) | decode {row['decode_tps']} tok/s "
                  f"(cached {row['decode_cached']})", flush=True)
    summary = {}
    for size in (16000, 32000, 64000, 128000):
        r = [x for x in rows if x["size"] == size]
        summary[size] = dict(cold_ttft_s=round(statistics.median(x["cold_ttft_s"] for x in r), 2),
                             prefill_tps=round(statistics.median(x["prefill_tps"] for x in r)),
                             decode_tps=round(statistics.median(x["decode_tps"] for x in r if x["decode_tps"]), 1))
    res["sections"]["AB"] = dict(rows=rows, median=summary); save()

# --- C: needles with distractors -------------------------------------------------------------
if "C" in a.sections:
    rows = []
    r = random.Random(f"c-{NONCE}")
    for size in (64000, 200000):
        for depth in (0.1, 0.5, 0.9):
            target = f"{r.randrange(1000, 9999)}-{r.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}"
            decoys = {k: f"{r.randrange(1000, 9999)}-{r.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}"
                      for k in ("billing", "payment-gateway", "payments-staging", "refunds")}
            n = words_for(size); cut = int(n * depth)
            body = filler(n, f"c-{NONCE}-{size}-{depth}").split(" ")
            facts = {cut: f"\nNOTE: the rollback code for the payments cluster is {target}.\n"}
            for i, (k, v) in enumerate(decoys.items()):
                facts[int(n * ((depth + 0.13 * (i + 1)) % 1.0))] = f"\nNOTE: the rollback code for the {k} cluster is {v}.\n"
            text = " ".join(w + (facts[i] if i in facts else "") for i, w in enumerate(body))
            out = stream(f"[needle {size}-{depth}] " + text + "\n\nQuestion: what is the rollback code for the payments "
                         "cluster (not payments-staging, not payment-gateway)? Reply with the code only.", 20, NO_THINK)
            ok = target in out["content"]
            rows.append(dict(kind="needle", size=size, depth=depth, target=target, answer=out["content"][:40], ok=ok,
                             prompt_tokens=out["prompt_tokens"], ttft_s=out["ttft_s"]))
            print(f"C needle ~{size//1000}k @{int(depth*100)}%: {'OK  ' if ok else 'MISS'} {target} -> {out['content'][:30]!r} "
                  f"(TTFT {out['ttft_s']}s)", flush=True)
    # three facts at once at ~128k
    n = words_for(128000); body = filler(n, f"c3-{NONCE}").split(" ")
    want = {"owner of the ingress team": r.choice(["Ana", "Bruno", "Chen", "Dara", "Emeka", "Farah"]),
            "port of the metrics proxy": str(r.randrange(10000, 60000)),
            "region of the backup bucket": r.choice(["europe-west4", "us-east5", "asia-south2", "me-central1"])}
    spots = {int(n * f): f"\nNOTE: the {k} is {v}.\n" for f, (k, v) in zip((0.2, 0.55, 0.85), want.items())}
    text = " ".join(w + (spots[i] if i in spots else "") for i, w in enumerate(body))
    out = stream("[three-facts] " + text + "\n\nAnswer three questions, one per line, values only: who is the owner of the "
                 "ingress team? what is the port of the metrics proxy? what is the region of the backup bucket?", 60, NO_THINK)
    hits = sum(v in out["content"] for v in want.values())
    rows.append(dict(kind="three_facts", size=128000, want=want, answer=out["content"][:120], hits=hits,
                     prompt_tokens=out["prompt_tokens"], ttft_s=out["ttft_s"]))
    print(f"C three facts ~128k: {hits}/3 -> {out['content'][:80]!r}", flush=True)
    res["sections"]["C"] = dict(rows=rows, needles_ok=sum(x.get("ok", False) for x in rows if x["kind"] == "needle"),
                                needles_total=sum(x["kind"] == "needle" for x in rows), three_facts=hits); save()

# --- D: exact answers of different kinds ------------------------------------------------------
def questions():
    q = []
    q.append(("arithmetic", "What is 3847 * 29 - 1562?", str(3847 * 29 - 1562)))
    q.append(("date", "What day of the week is 2031-03-17? Answer with the English day name.",
              datetime.date(2031, 3, 17).strftime("%A")))
    q.append(("date", "How many days are there from 2026-02-11 to 2026-11-14 (count 2026-11-14 but not 2026-02-11)?",
              str((datetime.date(2026, 11, 14) - datetime.date(2026, 2, 11)).days)))
    s = "strawberry raspberry cranberry"
    q.append(("string", f"How many times does the letter r appear in '{s}'?", str(s.count("r"))))
    q.append(("base", "Convert hexadecimal 0x3F7A to decimal.", str(0x3F7A)))
    nums = [41, 7, 93, 18, 66, 2, 57, 30, 88]
    q.append(("stats", f"What is the median of {nums}?", str(statistics.median(nums))))
    q.append(("bits", "How many 1 bits are in the binary representation of 123456789?", str(bin(123456789).count("1"))))
    q.append(("number", "What is the greatest common divisor of 46368 and 28657 * 3?", str(math.gcd(46368, 28657 * 3))))
    q.append(("primes", "What is the sum of all prime numbers below 100?",
              str(sum(p for p in range(2, 100) if all(p % d for d in range(2, int(p ** 0.5) + 1))))))
    q.append(("k8s", "A Deployment has replicas: 8, strategy RollingUpdate with maxSurge: 25% and maxUnavailable: 25%. "
                     "During a rollout, what is the maximum total number of pods that can exist at once?",
              str(8 + math.ceil(8 * 0.25))))
    q.append(("k8s", "A Deployment has replicas: 10, maxUnavailable: 33%. What is the minimum number of available pods "
                     "Kubernetes keeps during a rolling update?", str(10 - math.floor(10 * 0.33))))
    q.append(("units", "A link moves 96 megabits per second. How many whole seconds does it take to move 102.4 gigabytes "
                       "(decimal units, 1 GB = 1000^3 bytes)? Round down.", str(int(102.4e9 * 8 // 96e6))))
    return q

def grab(text):
    m = re.findall(r"ANSWER:\s*([^\n]+)", text)
    return (m[-1] if m else text.strip().splitlines()[-1] if text.strip() else "").strip().strip(".*` ")

if "D" in a.sections:
    rows = []
    for rep in range(a.reps):
        for i, (kind, qtext, want) in enumerate(questions()):
            out = stream(f"[q{i}-{rep}] {qtext}\nThink it through, then end with a final line 'ANSWER: <value>'.", 6000, THINK_MED)
            got = grab(out["content"])
            ok = got.replace(",", "").lower() == want.lower() or re.fullmatch(rf"{re.escape(want)}(\.0+)?", got.replace(",", "")) is not None
            rows.append(dict(kind=kind, q=i, rep=rep, want=want, got=got[:40], ok=ok, tokens=out["completion_tokens"],
                             finish=out["finish"], secs=round(out["ttft_s"] + (out["completion_tokens"] / out["decode_tps"] if out["decode_tps"] else 0), 1)))
            print(f"D {kind:10s} q{i:<2} rep{rep}: {'OK  ' if ok else 'MISS'} want {want} got {got[:30]!r} ({out['completion_tokens']} tok)", flush=True)
    res["sections"]["D"] = dict(rows=rows, ok=sum(x["ok"] for x in rows), total=len(rows),
                                median_tokens=statistics.median(x["tokens"] for x in rows)); save()

# --- E: language drift ------------------------------------------------------------------------
if "E" in a.sections:
    prompts = ["Explain step by step how a Kubernetes rolling update decides which pods to replace, and what can go wrong.",
               "Compare three strategies for caching LLM prompt prefixes on a single machine, with trade-offs.",
               "Write a detailed incident postmortem for a fictional outage caused by a full SSD cache.",
               "Explain how speculative decoding with a draft model works and why acceptance rate matters.",
               "Describe how you would debug a Python service whose memory grows slowly over several days."]
    rows = []
    for rep in range(a.reps):
        for i, p in enumerate(prompts):
            out = stream(f"[drift{i}-{rep}] {p} Answer in English.", 3000, THINK_CARD)
            cr, cc = len(CJK.findall(out["reasoning"])), len(CJK.findall(out["content"]))
            rows.append(dict(ctx="short", prompt=i, rep=rep, cjk_reasoning=cr, cjk_content=cc, tokens=out["completion_tokens"]))
            print(f"E short p{i} rep{rep}: CJK reasoning={cr} answer={cc} ({out['completion_tokens']} tok)", flush=True)
    for rep in range(a.reps):
        base = filler(words_for(64000), f"e-{NONCE}-{rep}")
        out = stream(f"[drift-long-{rep}] " + base + "\n\nIgnore the text above. " + prompts[rep % len(prompts)] + " Answer in English.",
                     3000, THINK_CARD)
        cr, cc = len(CJK.findall(out["reasoning"])), len(CJK.findall(out["content"]))
        rows.append(dict(ctx="64k", prompt=rep % len(prompts), rep=rep, cjk_reasoning=cr, cjk_content=cc, tokens=out["completion_tokens"]))
        print(f"E 64k  rep{rep}: CJK reasoning={cr} answer={cc} ({out['completion_tokens']} tok)", flush=True)
    res["sections"]["E"] = dict(rows=rows, outputs_with_cjk=sum((x["cjk_reasoning"] + x["cjk_content"]) > 0 for x in rows),
                                total=len(rows), cjk_chars=sum(x["cjk_reasoning"] + x["cjk_content"] for x in rows),
                                tokens=sum(x["tokens"] for x in rows))

print("saved", save())
