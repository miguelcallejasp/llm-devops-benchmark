import json, sys, time, urllib.request, os
sys.path.insert(0, os.path.dirname(__file__))
from tasks import TASKS
base, model, tid, n, maxtok = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), int(sys.argv[5])
extra = json.loads(sys.argv[6]) if len(sys.argv) > 6 else {}  # optional extra request fields
key = os.environ.get("KEY", "none"); t = [x for x in TASKS if x["id"] == tid][0]
for i in range(n):
    body = {"model": model, "messages": [{"role": "system", "content": "You are a senior platform engineer. Answer precisely and follow the output format requested."}, {"role": "user", "content": t["prompt"]}], "max_tokens": maxtok, "temperature": 0.2, **extra}
    req = urllib.request.Request(base + "/chat/completions", data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "Authorization": "Bearer " + key})
    t0 = time.time(); d = json.load(urllib.request.urlopen(req, timeout=3000)); out = d["choices"][0]["message"].get("content") or ""
    ok, note = t["grade"](out)
    print(f"run{i+1} {'PASS' if ok else 'FAIL'} {time.time()-t0:.0f}s tokens={d['usage'].get('completion_tokens')} finish={d['choices'][0].get('finish_reason')} {note[:80]}")
