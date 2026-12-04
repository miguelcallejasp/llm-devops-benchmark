#!/usr/bin/env python3
"""Cached-state precision test: does resuming from a server's prompt/state cache change answers?

Engines that cache KV or recurrent states (sometimes quantized) only show it when a request
RESUMES from a cached state, which is most of real coding-agent traffic, yet act_ab.py never resumes (every prompt carries a fresh nonce). This
test asks the same questions COLD (computed from scratch) and WARM (resumed from a cached
state) and compares, on the same server:

  R  repeat:   context + question cold, then the identical request again (resumes from the
               restore point nearest the end). Greedy, thinking off. Measures answer
               agreement and correctness cold vs warm.
  F  fan-out:  one context, cached once, then 8 different questions each resuming from the
               context's state (the coding-agent pattern: long shared prefix, new tail). Graded.
               The same 8 questions are also asked cold at 32k/64k (a full prefill each).
  T  turns:    a 6-turn conversation over a ~64k document; every turn sends the whole
               history (earlier questions AND the model's earlier replies), so each turn
               resumes from the previous turn's state.
               Mixed fact lookups and arithmetic over facts (thinking medium for those).
               Then the final turn's full history is sent once cold for comparison.

Every item records cached_tokens so a "warm" that silently missed the cache is visible.
Greedy decoding can still differ run to run on some engines; compare against a baseline run
with exact (unquantized) cached states to get the noise floor.

  KEY=... python3 -I state_ab.py LABEL BASE_URL MODEL [--sections RFT] [--sizes 32000,64000,128000,200000]
Results: bench-results/stateab_LABEL.json
"""
import argparse, json, os, random, re, time, urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("label"); ap.add_argument("base"); ap.add_argument("model")
ap.add_argument("--key", default=os.environ.get("KEY", "none"))
ap.add_argument("--sections", default="RFT")
ap.add_argument("--sizes", default="32000,64000,128000,200000")
ap.add_argument("--seed", default=None, help="fixed seed so two runs use identical contexts and facts")
a = ap.parse_args()

SEED = a.seed or f"{random.SystemRandom().randrange(16**8):08x}"
NO_THINK = {"chat_template_kwargs": {"enable_thinking": False}, "temperature": 0.0}
THINK_MED = {"reasoning_effort": "medium", "temperature": 0.0}
WORDS = ("cluster node pod scheduler latency throughput replica volume ingress gateway token cache "
         "kernel memory bandwidth tensor quantize metal shader batch prefill decode router proxy "
         "deployment rollout metric alert budget region zone failover backup snapshot index shard "
         "query vector embed stream socket packet header payload schema migration commit branch").split()
TEAMS = ["payments", "payments-staging", "payment-gateway", "billing", "refunds", "ledger", "search",
         "search-canary", "identity", "identity-legacy", "checkout", "inventory"]


def filler(n_words, seed):
    r = random.Random(seed); out = []
    for _ in range(0, n_words, 14):
        out.append(" ".join(r.choice(WORDS) for _ in range(14)) + ".")
    return " ".join(out)


def words_for(tokens):  # filler runs ~1.15 tokens per word
    return int(tokens / 1.15)


def build_context(size, seed):
    """Filler with one 'rollback code' and one 'replica count' per team, near-identical names
    acting as decoys for each other, spread over the whole context."""
    r = random.Random(seed)
    facts = {t: dict(code=f"{r.randrange(1000, 9999)}-{r.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}",
                     replicas=r.randrange(3, 61)) for t in TEAMS}
    n = words_for(size); body = filler(n, seed).split(" ")
    spots = {}
    for i, t in enumerate(TEAMS):
        spots[int(n * (0.03 + 0.94 * i / (len(TEAMS) - 1)))] = (
            f"\nNOTE: the rollback code for the {t} cluster is {facts[t]['code']}; "
            f"it runs {facts[t]['replicas']} replicas.\n")
    order = list(spots.items()); r.shuffle(order)  # shuffle which team sits at which depth
    keys = sorted(spots); spots = {k: v for k, (_, v) in zip(keys, order)}
    text = " ".join(w + (spots[i] if i in spots else "") for i, w in enumerate(body))
    return text, facts


# MIN_ANSWER_TOKENS (env, off by default): raise the tiny answer caps (<= 64 tokens) for models that
# reason even with enable_thinking=false (Inkling-2-Mini), so recall answers aren't cut off mid-thought.
MIN_ANS = int(os.environ.get("MIN_ANSWER_TOKENS", "0"))

def ask(messages, max_tokens, extra):
    if max_tokens <= 64: max_tokens = max(max_tokens, MIN_ANS)
    body = {"model": a.model, "messages": messages, "max_tokens": max_tokens, "stream": True,
            "stream_options": {"include_usage": True}, **extra}
    req = urllib.request.Request(a.base.rstrip("/") + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + a.key})
    t0 = time.time(); tfirst = None; usage = {}; content = []; reasoning = []; finish = None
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
                if (d.get("content") or rc) and tfirst is None: tfirst = time.time()
    return dict(content="".join(content).strip(), reasoning="".join(reasoning), finish=finish,
                prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0),
                cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
                ttft_s=round((tfirst or time.time()) - t0, 2), secs=round(time.time() - t0, 1))


def user(text): return {"role": "user", "content": text}


def code_q(team):
    others = ", ".join(t for t in TEAMS if t != team and (team in t or t in team)) or "no other cluster"
    return (f"What is the rollback code for the {team} cluster (not {others})? Reply with the code only.",)


res = dict(label=a.label, model=a.model, seed=SEED, started=time.strftime("%Y-%m-%d %H:%M:%S"), sections={})


def save():
    res["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bench-results", f"stateab_{a.label}.json")
    json.dump(res, open(out, "w"), indent=1)
    return out


def norm(s): return re.sub(r"\s+", " ", s).strip().strip(".`*").lower()


sizes = [int(s) for s in a.sizes.split(",")]
run = f"{a.label}-{SEED}"  # unique per run: nothing is cached from an earlier run or the other version

# --- R: identical request cold, then warm (twice) --------------------------------------------
if "R" in a.sections:
    rows = []
    for size in sizes:
        ctx, facts = build_context(size, f"R-{SEED}-{size}")
        for team in ("payments", "search", "identity"):
            q = code_q(team)[0]
            msgs = [user(f"[run {run} R {size} {team}] {ctx}\n\nQuestion: {q}")]
            cold = ask(msgs, 24, NO_THINK)
            warm = [ask(msgs, 24, NO_THINK) for _ in range(2)]
            want = facts[team]["code"]
            row = dict(size=size, team=team, want=want, prompt_tokens=cold["prompt_tokens"],
                       cold=cold["content"][:40], cold_ok=want in cold["content"], cold_cached=cold["cached_tokens"],
                       warm=[w["content"][:40] for w in warm], warm_ok=[want in w["content"] for w in warm],
                       warm_cached=[w["cached_tokens"] for w in warm],
                       agree=[norm(w["content"]) == norm(cold["content"]) for w in warm],
                       cold_ttft=cold["ttft_s"], warm_ttft=[w["ttft_s"] for w in warm])
            rows.append(row)
            print(f"R {size//1000:>3}k {team:9s} cold {'OK ' if row['cold_ok'] else 'MISS'} (cached {row['cold_cached']}) | "
                  f"warm {['OK' if x else 'MISS' for x in row['warm_ok']]} cached {row['warm_cached']} agree {row['agree']}",
                  flush=True)
            res["sections"]["R"] = dict(rows=rows); save()
    res["sections"]["R"].update(
        cold_ok=sum(r["cold_ok"] for r in rows), warm_ok=sum(sum(r["warm_ok"]) for r in rows),
        warm_total=sum(len(r["warm_ok"]) for r in rows), agree=sum(sum(r["agree"]) for r in rows),
        warm_hits=sum(sum(c > 0.9 * r["prompt_tokens"] for c in r["warm_cached"]) for r in rows), items=len(rows))
    save()

# --- F: one cached context, many questions resuming from it -----------------------------------
if "F" in a.sections:
    rows = []
    qs_teams = ["payments", "payments-staging", "payment-gateway", "billing", "search-canary", "identity-legacy",
                "ledger", "checkout"]
    for size in sizes:
        ctx, facts = build_context(size, f"F-{SEED}-{size}")
        head = f"[run {run} F {size}] {ctx}\n\n"
        prime = ask([user(head + "Reply with the single word: ready")], 8, NO_THINK)  # caches the context
        for team in qs_teams:
            q = code_q(team)[0]; want = facts[team]["code"]
            w = ask([user(head + "Question: " + q)], 24, NO_THINK)
            row = dict(size=size, team=team, want=want, mode="warm", got=w["content"][:40], ok=want in w["content"],
                       cached=w["cached_tokens"], prompt_tokens=w["prompt_tokens"], ttft_s=w["ttft_s"])
            rows.append(row)
            print(f"F {size//1000:>3}k warm {team:16s} {'OK  ' if row['ok'] else 'MISS'} want {want} got {row['got']!r} "
                  f"(cached {row['cached']}/{row['prompt_tokens']})", flush=True)
        if size <= 64000:  # cold counterparts: a different header so nothing is shared beyond the template
            for team in qs_teams:
                q = code_q(team)[0]; want = facts[team]["code"]
                c = ask([user(f"[run {run} F {size} cold {team}] {ctx}\n\nQuestion: {q}")], 24, NO_THINK)
                row = dict(size=size, team=team, want=want, mode="cold", got=c["content"][:40], ok=want in c["content"],
                           cached=c["cached_tokens"], prompt_tokens=c["prompt_tokens"], ttft_s=c["ttft_s"])
                rows.append(row)
                print(f"F {size//1000:>3}k cold {team:16s} {'OK  ' if row['ok'] else 'MISS'} want {want} got {row['got']!r} "
                      f"(cached {row['cached']})", flush=True)
        res["sections"]["F"] = dict(rows=rows); save()
    for mode in ("warm", "cold"):
        rs = [r for r in rows if r["mode"] == mode]
        res["sections"]["F"][f"{mode}_ok"] = sum(r["ok"] for r in rs); res["sections"]["F"][f"{mode}_total"] = len(rs)
    save()

# --- T: multi-turn conversation, each turn resuming from the previous one ----------------------
if "T" in a.sections:
    ctx, facts = build_context(64000, f"T-{SEED}")
    turns = [
        ("code", "payments", NO_THINK, 24),
        ("code", "identity-legacy", NO_THINK, 24),
        ("sum", ("billing", "refunds"), THINK_MED, 4000),
        ("code", "search-canary", NO_THINK, 24),
        ("diff", ("inventory", "ledger"), THINK_MED, 4000),
        ("code", "payment-gateway", NO_THINK, 24),
    ]

    def qtext(kind, arg):
        if kind == "code": return code_q(arg)[0], facts[arg]["code"]
        if kind == "sum":
            x, y = arg; return (f"How many replicas do the {x} and {y} clusters run together? End with a final line "
                                f"'ANSWER: <number>'.", str(facts[x]["replicas"] + facts[y]["replicas"]))
        x, y = arg; return (f"How many more replicas does the {x} cluster run than the {y} cluster (negative if fewer)? "
                            f"End with a final line 'ANSWER: <number>'.", str(facts[x]["replicas"] - facts[y]["replicas"]))

    def graded(kind, out, want):
        if kind == "code": return want in out
        m = re.findall(r"ANSWER:\s*(-?\d+)", out)
        return bool(m) and m[-1] == want

    rows = []; hist = [user(f"[run {run} T] Here is a document. Answer my questions about it.\n\n{ctx}")]
    hist.append({"role": "assistant", "content": "Understood. Ask your questions."})
    for i, (kind, arg, extra, mt) in enumerate(turns):
        q, want = qtext(kind, arg)
        hist.append(user(q))
        out = ask(hist, mt, extra)
        ok = graded(kind, out["content"], want)
        rows.append(dict(turn=i + 1, kind=kind, want=want, got=out["content"][-60:], ok=ok, mode="warm",
                         cached=out["cached_tokens"], prompt_tokens=out["prompt_tokens"], tokens=out["completion_tokens"]))
        print(f"T turn {i+1} {kind:4s} {'OK  ' if ok else 'MISS'} want {want} got {out['content'][-30:]!r} "
              f"(cached {out['cached_tokens']}/{out['prompt_tokens']})", flush=True)
        hist.append({"role": "assistant", "content": out["content"]})
    # the same conversations' questions asked cold: each turn's full history under a fresh header
    for i, (kind, arg, extra, mt) in enumerate(turns):
        q, want = qtext(kind, arg)
        h = [user(f"[run {run} T cold {i}] Here is a document. Answer my questions about it.\n\n{ctx}"),
             {"role": "assistant", "content": "Understood. Ask your questions."}]
        h += hist[2:2 + 2 * i] + [user(q)]  # identical earlier turns (the warm run's replies) + this question
        out = ask(h, mt, extra)
        ok = graded(kind, out["content"], want)
        rows.append(dict(turn=i + 1, kind=kind, want=want, got=out["content"][-60:], ok=ok, mode="cold",
                         cached=out["cached_tokens"], prompt_tokens=out["prompt_tokens"], tokens=out["completion_tokens"]))
        print(f"T cold {i+1} {kind:4s} {'OK  ' if ok else 'MISS'} want {want} got {out['content'][-30:]!r} "
              f"(cached {out['cached_tokens']})", flush=True)
    res["sections"]["T"] = dict(rows=rows, warm_ok=sum(r["ok"] for r in rows if r["mode"] == "warm"),
                                cold_ok=sum(r["ok"] for r in rows if r["mode"] == "cold"), turns=len(turns))
    save()

print("saved", save())
