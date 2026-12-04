#!/usr/bin/env python3
"""Workload eval runner: single-turn graded tasks + multi-turn agentic shell tasks.

  KEY=... python3 run2.py LABEL BASE_URL MODEL PAR [EXTRA_BODY_JSON] [--only cats] [--no-agentic|--agentic-only]

Same CLI shape as engineering-eval/run.py; writes results_<LABEL>.json next to the
script. EXTRA_BODY_JSON example: {"reasoning_effort":"medium"}.

Output JSON: {"meta": {run details: model, base, engine version, effort, totals,
throughput, wall time}, "results": [per-task records]}. Per task: ok/note/out,
secs (wall incl. grading), api_secs, prompt/completion/reasoning tokens and
tok_per_sec (completion tokens / api time; at par>1 single-stream tok/s is
under-load). Older flat-list results files are still readable by compare2.py.
"""
import json, os, re, sys, time, urllib.request, concurrent.futures as cf
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sandbox
from tasks2 import TASKS, SYS
from agentic import SHELL_TASKS, AG_SYS

args = [a for a in sys.argv[1:]]
flags = [a for a in args if a.startswith("--")]
pos = [a for a in args if not a.startswith("--")]
name, base, model, par = pos[0], pos[1], pos[2], int(pos[3])
extra = json.loads(pos[4]) if len(pos) > 4 else {}
key = os.environ.get("KEY", "none")
m = re.search(r"--only=(\S+)", " ".join(sys.argv))
only = set(m.group(1).split(",")) if m else None

def get_json(url, timeout=10):
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + key})
    return json.load(urllib.request.urlopen(req, timeout=timeout))

def engine_details():
    """Best effort: this server exposes /health + /v1 only (no /version); the LABEL
    carries the engine version. served_models proves which ids the engine answers for."""
    origin = base.split("/v1")[0]
    out = {}
    try:
        out["health"] = get_json(origin + "/health").get("status", "?")
    except Exception:
        out["health"] = "unreachable"
    try:
        ids = [x.get("id") for x in get_json(base + "/models").get("data", [])]
        if ids:
            out["served_models"] = ids[:10]
    except Exception:
        pass
    return out

def chat(messages, max_tokens=12000):
    body = {"model": model, "messages": messages, "max_tokens": max_tokens,
            "temperature": 0.2, **extra}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": "Bearer " + key})
    t0 = time.perf_counter()
    d = json.load(urllib.request.urlopen(req, timeout=1500))
    api_secs = time.perf_counter() - t0
    m = d["choices"][0].get("message") or {}
    u = d.get("usage") or {}
    return (m.get("content") or "", u, d["choices"][0].get("finish_reason"),
            m.get("reasoning_content"), api_secs)

def usage_fields(u):
    rt = (u.get("completion_tokens_details") or {}).get("reasoning_tokens")
    return dict(prompt_tokens=u.get("prompt_tokens"), completion_tokens=u.get("completion_tokens"),
                total_tokens=u.get("total_tokens"), reasoning_tokens=rt)

def tps(comp, api_secs):
    return round(comp / api_secs, 1) if comp and api_secs else None

def call_single(t):
    t0 = time.time()
    try:
        out, u, finish, _, api_secs = chat([{"role": "system", "content": SYS},
                                            {"role": "user", "content": t["prompt"]}])
        ok, note = t["grade"](out)
        r = dict(id=t["id"], cat=t["cat"], kind=t["kind"], ok=bool(ok), note=str(note)[:300],
                 secs=round(time.time() - t0, 1), api_secs=round(api_secs, 2),
                 finish=finish, out=out[-2500:], **usage_fields(u))
        r["tok_per_sec"] = tps(r.get("completion_tokens"), api_secs)
        return r
    except Exception as e:
        return dict(id=t["id"], cat=t["cat"], kind=t["kind"], ok=False, note="ERROR " + str(e)[:250],
                    secs=round(time.time() - t0, 1), out="")

def call_agentic(t):
    """Multi-turn shell protocol: bash block -> execute -> feed output; answer block -> grade."""
    import shutil
    t0 = time.time()
    d, wd = sandbox.make_sandbox()
    msgs = [{"role": "system", "content": AG_SYS},
            {"role": "user", "content": t["prompt"] + "\n\nWhen done: " + t["final"]}]
    transcript, turns, finish_reason = [], 0, None
    final_text = ""
    tot = dict(prompt_tokens=0, completion_tokens=0, total_tokens=0, reasoning_tokens=0)
    api_secs_sum = 0.0
    try:
        while turns < t.get("max_turns", 8):
            turns += 1
            out, u, finish_reason, _, api_secs = chat(msgs)
            api_secs_sum += api_secs
            for k in tot:
                tot[k] += ((u.get("completion_tokens_details") or {}).get("reasoning_tokens")
                           if k == "reasoning_tokens" else u.get(k) or 0) or 0
            bash = sandbox.extract_block(out, "bash")
            ans = re.search(r"```answer[ \t]*\n(.*?)```", out, re.S)
            if ans and not bash:
                final_text = ans.group(1)
                transcript.append({"role": "answer", "text": ans.group(1).strip()[:400]})
                break
            if bash:
                e0 = time.perf_counter()
                r = sandbox.run_command(bash, wd, timeout=25)
                exec_secs = round(time.perf_counter() - e0, 2)
                shown = (r["out"] + (("\n[stderr]\n" + r["err"]) if r["err"].strip() else ""))[:3000]
                transcript.append({"role": "cmd", "cmd": bash[:300], "rc": r["rc"],
                                   "exec_secs": exec_secs, "out": shown[:500]})
                msgs += [{"role": "assistant", "content": out},
                         {"role": "user", "content": "```output\n%s\n```\n(rc=%d)%s" %
                          (shown or "(no output)", r["rc"],
                           "\nReply with one bash block or your final answer." if turns == 1 else "")}]
                continue
            # neither block: nudge once, then take it as the answer
            if turns >= t.get("max_turns", 8) - 1:
                final_text = out
                break
            msgs += [{"role": "assistant", "content": out},
                     {"role": "user", "content": "Reply with exactly one ```bash block to run, or one ```answer block to finish."}]
        else:
            final_text = final_text or "NO ANSWER (turn limit reached)"
        ok, note = t["grade"](final_text)
        r = dict(id=t["id"], cat=t["cat"], kind="agentic", ok=bool(ok), note=str(note)[:300],
                 secs=round(time.time() - t0, 1), api_secs=round(api_secs_sum, 2), turns=turns,
                 finish=finish_reason, out=final_text[:1200], transcript=transcript, **tot)
        r["tok_per_sec"] = tps(tot["completion_tokens"], api_secs_sum)
        return r
    except Exception as e:
        return dict(id=t["id"], cat=t["cat"], kind="agentic", ok=False, note="ERROR " + str(e)[:250],
                    secs=round(time.time() - t0, 1), out="", transcript=transcript)
    finally:
        shutil.rmtree(d, ignore_errors=True)

single = [t for t in TASKS if (only is None or t["cat"] in only)]
ag = [t for t in SHELL_TASKS if (only is None or t["cat"] in only)]
if "--no-agentic" in flags: ag = []
if "--agentic-only" in flags: single = []

print("%d single-turn + %d agentic tasks, model=%s base=%s extra=%s" % (len(single), len(ag), model, base, extra))
run_t0 = time.perf_counter()
run_epoch = time.time()
res = []
if single:
    with cf.ThreadPoolExecutor(1 if "--one" in flags else par) as ex:
        res += list(ex.map(call_single, single))
for t in ag:  # agentic runs sequentially (single conversation with the engine)
    r = call_agentic(t)
    res.append(r)
    print(("PASS" if r["ok"] else "FAIL") + "  %-20s %6.1fs turns=%s  %s" % (r["id"], r["secs"], r.get("turns"), r["note"][:90]))
wall = time.perf_counter() - run_t0

sums = {k: sum(r.get(k) or 0 for r in res) for k in
        ("prompt_tokens", "completion_tokens", "total_tokens", "reasoning_tokens")}
api_sum = sum(r.get("api_secs") or 0 for r in res)
meta = dict(label=name, model=model, base=base, extra_body=extra, temperature=0.2,
            par=par if "--one" not in flags else 1, agentic="sequential",
            started=datetime.fromtimestamp(run_epoch, timezone.utc).isoformat(timespec="seconds"),
            finished=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            wall_secs=round(wall, 1), engine=engine_details(),
            totals=dict(**sums, api_secs=round(api_sum, 1),
                        tok_per_sec_aggregate=tps(sums["completion_tokens"], api_sum)),
            scored=sum(r["ok"] for r in res), n_tasks=len(res))

json.dump({"meta": meta, "results": res},
          open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "results_%s.json" % name), "w"), indent=1)

for r in res:
    print(("PASS" if r["ok"] else "FAIL") + "  %-24s %-13s %6.1fs tok=%-5s reason=%-5s %5.1f tok/s finish=%s  %s" %
          (r["id"], r["cat"], r["secs"], r.get("completion_tokens"), r.get("reasoning_tokens"),
           r.get("tok_per_sec") or 0, r.get("finish"), r["note"][:80]))

print("\n== per-category ==")
cats = {}
for r in res: cats.setdefault(r["cat"], []).append(r)
for c, rs in sorted(cats.items()):
    print("  %-13s %2d/%2d" % (c, sum(x["ok"] for x in rs), len(rs)))
print("TOTAL %d/%d  wall %.0fs  %s completion tokens (%s reasoning)  ~%.1f tok/s aggregate (under par-%d load)" %
      (meta["scored"], meta["n_tasks"], wall, sums["completion_tokens"], sums["reasoning_tokens"],
       meta["totals"]["tok_per_sec_aggregate"] or 0, meta["par"]))
