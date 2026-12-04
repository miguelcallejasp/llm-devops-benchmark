#!/usr/bin/env python3
"""Long-context test: cold prefill at ~120k and ~240k tokens with a needle near the start,
then decode speed with a long context already in the cache.
  python3 -I longctx.py LABEL BASE_URL MODEL [--key KEY] [--sizes 120000,240000]
"""
import argparse, json, os, random, time, urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("label"); ap.add_argument("base"); ap.add_argument("model")
ap.add_argument("--key", default=os.environ.get("KEY", "none"))
ap.add_argument("--sizes", default="120000,240000")
a = ap.parse_args()

WORDS = ("cluster node pod scheduler latency throughput replica volume ingress gateway token cache "
         "kernel memory bandwidth tensor quantize metal shader batch prefill decode router proxy "
         "deployment rollout metric alert budget region zone failover backup snapshot index shard "
         "query vector embed stream socket packet header payload schema migration commit branch").split()

def filler(n, seed):
    r = random.Random(seed); out = []
    for i in range(0, n, 14):
        out.append(" ".join(r.choice(WORDS) for _ in range(14)) + ".")
    return " ".join(out)

# MIN_ANSWER_TOKENS (env, off by default): raise the tiny answer caps (<= 64 tokens) for models that
# reason even with enable_thinking=false (Inkling-2-Mini), so recall answers aren't cut off mid-thought.
MIN_ANS = int(os.environ.get("MIN_ANSWER_TOKENS", "0"))

def stream(prompt, max_tokens):
    if max_tokens <= 64: max_tokens = max(max_tokens, MIN_ANS)
    body = {"model": a.model, "messages": [{"role": "user", "content": prompt}], "max_tokens": max_tokens,
            "stream": True, "stream_options": {"include_usage": True}, "temperature": 0.0,
            "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(a.base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + a.key})
    t0 = time.time(); tfirst = tlast = None; usage = {}; text = []
    with urllib.request.urlopen(req, timeout=3600) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:") or line == "data: [DONE]": continue
            ch = json.loads(line[5:])
            if ch.get("usage"): usage = ch["usage"]
            for c in ch.get("choices", []):
                d = c.get("delta") or {}
                piece = d.get("content") or d.get("reasoning_content") or ""
                if piece:
                    now = time.time(); tfirst = tfirst or now; tlast = now; text.append(d.get("content") or "")
    pt, ct = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
    ttft = (tfirst or time.time()) - t0
    dec = (ct - 1) / (tlast - tfirst) if tfirst and tlast and tlast > tfirst and ct > 1 else None
    return dict(prompt_tokens=pt, completion_tokens=ct, ttft_s=round(ttft, 1),
                prefill_tps=round(pt / ttft) if ttft else None, decode_tps=round(dec, 1) if dec else None,
                text="".join(text).strip())

res = dict(label=a.label, model=a.model, started=time.strftime("%Y-%m-%d %H:%M:%S"), tests=[])
nonce = random.Random().randrange(10**9)
for target in [int(x) for x in a.sizes.split(",")]:
    words = int(target / 1.15)
    code = f"PELICAN-{random.Random(target + nonce).randrange(1000, 9999)}"
    head = filler(int(words * 0.05), f"{nonce}-{target}-a")
    tail = filler(words - int(words * 0.05), f"{nonce}-{target}-b")
    prompt = (f"[doc {nonce}-{target}] " + head + f"\n\nIMPORTANT FACT: the rollback code for the payments cluster is {code}.\n\n"
              + tail + "\n\nQuestion: what is the rollback code for the payments cluster? Reply with the code only.")
    r = stream(prompt, 20)
    r.update(target=target, needle=code, needle_found=code in r["text"])
    res["tests"].append(r)
    print(f"prefill ~{target//1000}k: prompt={r['prompt_tokens']} ttft={r['ttft_s']}s prefill={r['prefill_tps']} tok/s "
          f"needle={'FOUND' if r['needle_found'] else 'MISSED'} answer={r['text'][:40]!r}", flush=True)
    # decode with this long context cached: same prompt + ask for a long answer
    d = stream(prompt.replace("Reply with the code only.", "Reply with the code, then write a 400-word summary of what a rollback code is used for."), 512)
    d.update(target=target, kind="decode_at_long_context")
    res["tests"].append(d)
    print(f"decode @ ~{target//1000}k ctx: ttft={d['ttft_s']}s (prefix cache) out={d['completion_tokens']} decode={d['decode_tps']} tok/s", flush=True)

out = os.path.join(os.path.dirname(os.path.abspath(__file__)), f"longctx_{a.label}.json")
json.dump(res, open(out, "w"), indent=1); print("saved", out)
