import json, sys, time, urllib.request, concurrent.futures as cf, os
sys.path.insert(0, os.path.dirname(__file__))
from tasks import TASKS
name, base, model, par = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
extra = json.loads(sys.argv[5]) if len(sys.argv) > 5 else {}
key = os.environ.get("KEY", "none")
SYS = "You are a senior platform engineer. Answer precisely and follow the output format requested."
def call(t):
    body = {"model": model, "messages": [{"role": "system", "content": SYS}, {"role": "user", "content": t["prompt"]}], "max_tokens": 8000, "temperature": 0.2, **extra}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    t0 = time.time()
    try:
        d = json.load(urllib.request.urlopen(req, timeout=1500))
        m = d["choices"][0].get("message") or {}; out = m.get("content") or ""
        u = d.get("usage") or {}; rt = (u.get("completion_tokens_details") or {}).get("reasoning_tokens")
        ok, note = t["grade"](out)
        return dict(id=t["id"], ok=ok, note=note, secs=round(time.time() - t0, 1), completion_tokens=u.get("completion_tokens"), reasoning_tokens=rt, finish=d["choices"][0].get("finish_reason"), out=out, reasoning=m.get("reasoning_content"))
    except Exception as e:
        return dict(id=t["id"], ok=False, note="ERROR " + str(e)[:200], secs=round(time.time() - t0, 1), out="")
with cf.ThreadPoolExecutor(par) as ex: res = list(ex.map(call, TASKS))
json.dump(res, open(os.path.join(os.path.dirname(__file__), f"results_{name}.json"), "w"), indent=1)
for r in res: print(f"{'PASS' if r['ok'] else 'FAIL'}  {r['id']:22s} {r['secs']:7.1f}s  tokens={r.get('completion_tokens')} reasoning={r.get('reasoning_tokens')} finish={r.get('finish')}  {r['note'][:100]}")
print(name, "score", sum(r["ok"] for r in res), "/", len(res))
