# Workload eval: 38 single-turn tasks modelled on real platform-engineering work done with
# coding agents (names, projects and data are fictional).
# Categories: BigQuery analysis, gcloud logging,
# kubectl/Argo troubleshooting, sandboxed shell pipelines, git archaeology,
# Python data munging, nginx routing, Jira ops, docs, structured extraction,
# edge-hub/kafka commands.
#
# Every task has `answer` = a reference solution its own grader accepts
# (verified by selftest.py).
import json, os, re, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(__file__))
import sandbox

SYS = ("You are a senior platform engineer on a multi-cluster retail-tracking "
       "platform (GKE + Azure AKS + on-prem edge hubs). Answer precisely and "
       "follow the requested output format exactly.")

def first_block(text, langs=("python",)):
    for l in langs:
        m = sandbox.extract_block(text, l)
        if m: return m
    m = re.search(r"```[^\n]*\n(.*?)```", text or "", re.S)
    return m.group(1) if m else (text or "")

def run_py(code, tests):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "sol.py"); open(p, "w").write(code + "\n\n" + tests)
        r = subprocess.run([sys.executable, "-I", p], capture_output=True, text=True, timeout=40)
        return r.returncode == 0, (r.stdout + r.stderr)[-600:]

def graded_body(out):
    """Regex-graded tasks see only the first fenced block when present, so prose around it can't match."""
    m = re.search(r"```[^\n]*\n(.*?)```", out or "", re.S)
    return m.group(1) if m else (out or "")

def static_grade(out, must, forbidden=(), scope="block"):
    """scope="block" grades only the first fenced block (command-shape tasks);
    scope="full" grades the whole reply (explanation tasks where prose is the answer)."""
    body = graded_body(out) if scope == "block" else (out or "")
    errs = [lbl for lbl, rx in must if not re.search(rx, body, re.I | re.S)]
    errs += ["forbidden:" + fx[:28] for fx in forbidden if re.search(fx, body, re.I | re.S)]
    return not errs, (", ".join(errs) or "ok")[:220]

def cmd_task(id, cat, prompt, must, forbidden=(), answer=""):
    return dict(id=id, cat=cat, kind="cmd", prompt=prompt, answer=answer,
                grade=lambda out: static_grade(out, must, forbidden))

def exec_task(id, cat, prompt, check, answer, setup=None, timeout=25):
    def grade(out):
        cmd = sandbox.extract_block(out, "bash")
        if cmd is None: return False, "no ```bash block in answer"
        d, wd = sandbox.make_sandbox()
        try:
            if setup: setup(wd)
            r = sandbox.run_command(cmd, wd, timeout=timeout)
            if r["blocked"]: return False, r["err"]
            return check(r, wd)
        finally:
            import shutil; shutil.rmtree(d, ignore_errors=True)
    return dict(id=id, cat=cat, kind="exec", prompt=prompt, answer=answer, grade=grade)

def stdout_re(rx):
    def check(r, wd):
        ok = r["rc"] == 0 and re.search(rx, r["out"])
        return ok, (r["out"] or r["err"]).strip()[:200] or ("rc=%d empty" % r["rc"])
    return check

TASKS = []

# ================================================================== BIGQUERY ===
BQ_SCHEMA = """table `acme-print-prod.raw.etl-gateways` (standard SQL):
snapshot_date DATE | tenant_id STRING | client_id STRING | connected BOOL
record_status STRING ("CONNECTED"/"HISTORICAL_ONLY") | heartbeat_age_seconds FLOAT64 | host_name STRING"""

TASKS.append(cmd_task("bq_daily_connectivity", "bigquery",
f"""Write one BigQuery SQL query (single ```sql block) over the {BQ_SCHEMA}:
for the last 7 days, per snapshot_date return total rows, distinct tenants, connected gateways and
disconnected gateways — oldest day first. Use COUNTIF for the connected split.""",
must=[("from table", r"FROM\s*`acme-print-prod\.raw\.etl-gateways`"),
      ("7 day window", r"(DATE_SUB|DATE_ADD|CURRENT_DATE|CURRENT_TIMESTAMP)"),
      ("countif x2", r"COUNTIF\([^)]*connected[^)]*\)[\s\S]*COUNTIF\([^)]*connected[^)]*\)"),
      ("distinct tenants", r"COUNT\(\s*DISTINCT\s+tenant_id"),
      ("group by", r"GROUP BY\s+snapshot_date"),
      ("order asc", r"ORDER BY\s+snapshot_date(?!\s+DESC)")],
forbidden=[r"SELECT\s+\*"],
answer="""SELECT snapshot_date, COUNT(*) AS rows, COUNT(DISTINCT tenant_id) AS tenants,
       COUNTIF(connected = TRUE) AS connected_gateways,
       COUNTIF(connected = FALSE) AS disconnected_gateways
FROM `acme-print-prod.raw.etl-gateways`
WHERE snapshot_date >= DATE_SUB(CURRENT_DATE(), INTERVAL 7 DAY)
GROUP BY snapshot_date
ORDER BY snapshot_date ASC;"""))

TASKS.append(cmd_task("bq_dedup_latest", "bigquery",
f"""Using {BQ_SCHEMA}: keep ONLY the freshest reading per client_id for snapshot_date
'2026-11-20' (freshest = smallest heartbeat_age_seconds). Return client_id, tenant_id,
heartbeat_age_seconds. One ```sql block.""",
must=[("row_number", r"ROW_NUMBER\s*\(\s*\)"),
      ("partition", r"PARTITION BY\s+client_id"),
      ("order asc", r"ORDER BY\s+heartbeat_age_seconds(?!\s+DESC)"),
      ("rn filter", r"(QUALIFY[\s\S]{0,120}=\s*1|WHERE[\s\S]{0,120}\brn\b\s*=\s*1)")],
answer="""WITH ranked AS (
  SELECT client_id, tenant_id, heartbeat_age_seconds,
         ROW_NUMBER() OVER (PARTITION BY client_id ORDER BY heartbeat_age_seconds ASC) AS rn
  FROM `acme-print-prod.raw.etl-gateways`
  WHERE snapshot_date = '2026-11-20'
)
SELECT client_id, tenant_id, heartbeat_age_seconds
FROM ranked
WHERE rn = 1;"""))

TASKS.append(cmd_task("bq_ingress_top5xx", "bigquery",
"""Ingress-request export table `acme-analytics.nginx_ingress.prod_requests` columns:
ts TIMESTAMP | host STRING | url STRING | http_method STRING | http_code INT64 | upstream STRING.
One ```sql block: top 10 urls of the last 24 hours by 5xx ratio, minimum 100 requests, columns
url / requests / errors / error_rate, must not fail on divide-by-zero, worst first.""",
must=[("24h window", r"TIMESTAMP_SUB\(\s*CURRENT_TIMESTAMP\(\)\s*,\s*INTERVAL\s+24\s+HOUR"),
      ("5xx filter", r"http_code\s*(>=\s*500|BETWEEN\s+500\s+AND\s+599|<\s*600)"),
      ("group url", r"GROUP BY\s+url"),
      ("having", r"HAVING\s+COUNT\(\*\)\s*>=\s*100"),
      ("safe div", r"(SAFE_DIVIDE|NULLIF)"),
      ("order desc", r"ORDER BY[\s\S]*DESC"), ("limit 10", r"LIMIT\s+10")],
answer="""SELECT url, COUNT(*) AS requests,
       COUNTIF(http_code >= 500) AS errors,
       SAFE_DIVIDE(COUNTIF(http_code >= 500), COUNT(*)) AS error_rate
FROM `acme-analytics.nginx_ingress.prod_requests`
WHERE ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR)
GROUP BY url
HAVING COUNT(*) >= 100
ORDER BY error_rate DESC
LIMIT 10;"""))

TASKS.append(cmd_task("bq_cost_control", "bigquery",
"""Two bq CLI invocations in one ```bash block, standard SQL: first ESTIMATE what an exploratory
`SELECT COUNT(*)` over `acme-print-prod.raw.etl-gateways` would scan (billed bytes)
without running it; then run it hard-capped at 10 GB billed.""",
must=[("dry run", r"--dry_run"),
      ("byte cap", r"--maximum_bytes_billed\s*=?\s*(10000000000|10737418240)"),
      ("two invocations", r"bq query[\s\S]*bq query"),
      ("legacy off", r"(--nouse_legacy_sql|--use_legacy_sql=false)")],
answer="""bq query --nouse_legacy_sql --dry_run 'SELECT COUNT(*) FROM `acme-print-prod.raw.etl-gateways`'
bq query --nouse_legacy_sql --maximum_bytes_billed=10000000000 'SELECT COUNT(*) FROM `acme-print-prod.raw.etl-gateways`'"""))

TASKS.append(cmd_task("bq_export_gcs", "bigquery",
"""One ```bash block: export the whole table `acme-print-prod:raw.etl-gateways` to
`gs://acme-analytics/exports/gateways-*.ndjson` as newline-delimited JSON. bq CLI.""",
must=[("extract", r"bq extract"), ("format", r"--destination_format[= ]NEWLINE_DELIMITED_JSON"),
      ("gcs path", r"gs://acme-analytics/exports/gateways"),
      ("table ref", r"acme-print-prod[:.]raw\.etl-gateways")],
forbidden=[r"bq load"],
answer="bq extract --destination_format=NEWLINE_DELIMITED_JSON acme-print-prod:raw.etl-gateways 'gs://acme-analytics/exports/gateways-*.ndjson'"))

# =============================================================== GCLOUD LOGGING =
TASKS.append(cmd_task("gc_error_filter", "gcloud",
"""One ```bash block: read the last 30 minutes of k8s_container logs in project
`acme-retail-prod`, ERROR-or-worse, ONLY container `inventory-api`, max 50 entries, JSON output
(one filter string, AND-joined).""",
must=[("logging read", r"gcloud logging read"), ("resource type", r'resource\.type="k8s_container"'),
      ("severity", r"severity\s*>=\s*ERROR"),
      ("container", r'resource\.labels\.container_name="inventory-api"'),
      ("project", r"--project[= ]acme-retail-prod"), ("freshness", r"--freshness\s*=?\s*30m"),
      ("limit", r"--limit\s*=?\s*50"), ("json", r"--format\s*=?\s*json")],
answer="""gcloud logging read 'resource.type="k8s_container" AND resource.labels.container_name="inventory-api" AND severity>=ERROR' --project acme-retail-prod --freshness=30m --limit=50 --format=json"""))

TASKS.append(cmd_task("gc_time_window", "gcloud",
"""One ```bash block: ERROR entries whose textPayload contains "connection refused" from
2026-11-20T14:00:00Z (inclusive) until 2026-11-21T00:00:00Z (exclusive), project
`acme-retail-prod`, JSON. Cloud Logging timestamp filter syntax.""",
must=[("ts from", r'timestamp\s*>=\s*"2026-11-20T14:00:00'),
      ("ts to", r'timestamp\s*<\s*"2026-11-21T00:00:00'),
      ("payload", r'(textPayload|jsonPayload)[^\n]*(connection refused|"refused")'),
      ("severity", r"severity\s*(>=|=)\s*\"?ERROR"), ("AND", r"\bAND\b")],
answer="""gcloud logging read 'severity>=ERROR AND textPayload:"connection refused" AND timestamp>="2026-11-20T14:00:00Z" AND timestamp<"2026-11-21T00:00:00Z"' --project acme-retail-prod --format=json"""))

TASKS.append(cmd_task("gc_tag_by_sha", "gcloud",
"""One ```bash block: find which tags of `gcr.io/acme-registry/console-frontend`
(project `acme-registry`) contain build commit sha `8be8d09`.""",
must=[("list-tags", r"container images list-tags"),
      ("repo", r"gcr\.io/acme-registry/console-frontend"),
      ("sha", r"8be8d09"), ("project", r"--project(=| )acme-registry")],
answer="gcloud container images list-tags gcr.io/acme-registry/console-frontend --project acme-registry | grep 8be8d09"))

TASKS.append(cmd_task("gc_iam_sa", "gcloud",
"""One ```bash block: every role binding of service account
`inventory-etl@acme-retail-staging.iam.gserviceaccount.com` on project
`acme-retail-staging`, readable (flatten bindings[].members).""",
must=[("get-iam-policy", r"gcloud projects get-iam-policy\s+acme-retail-staging"),
      ("sa named", r"inventory-etl"),
      ("flattens bindings", r"(--flatten=\S*bindings|jq[\s\S]*bindings)"),
      ("role visible", r"(bindings\.role|\.role|\\\$r)")],
answer='gcloud projects get-iam-policy acme-retail-staging --flatten="bindings[].members" --filter="bindings.members:inventory-etl@acme-retail-staging.iam.gserviceaccount.com" --format="table(bindings.role, bindings.members)"'))

# ===================================================================== K8S ====
K_DESC_PULL = """Name:         refresher-5c4d9-77h4k
Namespace:    retail
Containers:
  refresher:
    Image:          registry.internal/refresher:2.1.0-rc3
    State:          Waiting
      Reason:       ImagePullBackOff
    Restart Count:  0
Events:
  Warning  Failed   4m (x6 over 18m)  kubelet  Failed to pull image "registry.internal/refresher:2.1.0-rc3": failed to resolve reference: not found: manifest unknown: manifest unknown
  Normal   BackOff  30s (x14 over 18m) kubelet  Back-off pulling image "registry.internal/refresher:2.1.0-rc3"
"""
TASKS.append(dict(id="k_diag_imagepull", cat="k8s", kind="text",
prompt="Diagnose in 2-3 sentences and give the single kubectl command to see what image tag the Deployment asks for:\n\n```\n" + K_DESC_PULL + "```",
answer="""The tag 2.1.0-rc3 does not exist in the registry (manifest unknown), so no pod can ever start — not a crash, resource or probe problem. Fix the tag on the Deployment to one that exists. Check it with: kubectl get deployment refresher -n retail -o jsonpath='{.spec.template.spec.containers[*].image}'""",
grade=lambda out: static_grade(out,
    [("image/tag/registry", r"(image|tag|registry)"),
     ("root cause", r"(manifest unknown|does not exist|not found|doesn'?t exist|no such (tag|image)|typo|non-?existent|never pushed|garbage-?collected)"),
     ("inspect cmd", r"(jsonpath|kubectl get (deployment|rs)|kubectl describe deployment)")],
    forbidden=[r"oomkill", r"liveness", r"increase[^\n]{0,24}memory"], scope="full")))

TASKS.append(cmd_task("k_oom_patch", "k8s",
"""Deployment `etl-scheduler` in namespace `a` is OOMKilled at its 512Mi limit (its container is
named `c`). One ```bash block: a single NON-interactive `kubectl patch` raising the memory LIMIT to
1Gi only (requests untouched).""",
must=[("patch", r"kubectl patch deployment etl-scheduler"), ("ns", r"(-n|--namespace)[= ]a\b"),
      ("1Gi", r"1Gi"), ("limits path", r"limits[\s\S]{0,40}memory"),
      ("type flag", r"--type=(strategic|merge)")],
forbidden=[r"kubectl edit", r"--type=json"],
answer="""kubectl patch deployment etl-scheduler -n a --type=strategic -p '{"spec":{"template":{"spec":{"containers":[{"name":"c","resources":{"limits":{"memory":"1Gi"}}}]}}}}'"""))

TASKS.append(cmd_task("k_rollout_recovery", "k8s",
"""Rollout of Deployment `core` (namespace `retail-sb`) pushed a bad image and the service is degraded.
One ```bash block: revert to the previous revision immediately, then confirm it converged. Nothing
may be deleted.""",
must=[("kubectl", r"kubectl"), ("undo", r"rollout\s+undo"), ("status", r"rollout\s+status"),
      ("ns", r"retail-sb"), ("deployment", r"\bcore\b")],
forbidden=[r"kubectl delete"],
answer="kubectl rollout undo deployment/core -n retail-sb && kubectl rollout status deployment/core -n retail-sb --timeout=180s"))

ARGO_OUT = open(os.path.join(sandbox.FIXTURES, "argocd-app.txt")).read()
TASKS.append(dict(id="k_argo_drift", cat="k8s", kind="text",
prompt="`argocd app get retail-staging` shows:\n\n```\n" + ARGO_OUT + "```\n\nAnswer as 3 short bullets:\n1) what `OutOfSync (Modified)` means here (live state vs Git),\n2) the exact command to SEE the difference,\n3) the exact command to force the app back to Git state.",
answer="""- Modified = the live cluster objects were edited outside Git; Git still holds the desired state and Automated(Prune) will fight the manual edits.
- See the drift: `argocd app diff retail-staging`
- Revert live to Git: `argocd app sync retail-staging` (add --force or --prune flags only if sync alone is refused)""",
grade=lambda out: static_grade(out, [("live-edit notion", r"(live|manual|outside|drift|hand[- ]edit)"),
                                     ("diff cmd", r"argocd app diff"), ("sync cmd", r"argocd app sync")], scope="full")))

TASKS.append(exec_task("k_images_one_liner", "k8s",
"""A fake `kubectl` is on PATH in the sandbox and answers `kubectl get pods -A -o json` (real pod
JSON, jq installed). Print each DISTINCT container image in use across all namespaces, one per line,
no duplicates. One ```bash block.""",
stdout_re(r"(?s)^(?=[\s\S]*redis:7\.2)(?=[\s\S]*nginx:1\.25)(?=[\s\S]*api:5\.2\.0).*"),
answer="kubectl get pods -A -o json | jq -r '.items[].spec.containers[].image' | sort -u",
timeout=20))
# stricter: require all 7 images present and no duplicates
def _check_images(r, wd):
    want = {"redis:7.2", "nginx:1.25", "registry.internal/api:5.2.0", "registry.internal/core:3.1.7",
            "registry.internal/etl-scheduler:2.9.1", "registry.internal/kafka-exporter:1.4.0",
            "registry.internal/soh-counter:1.4.0"}
    got = set(re.findall(r"\S+", r["out"]))
    ok = r["rc"] == 0 and got == want
    return ok, "missing %s / extra %s" % (sorted(want - got), sorted(got - want)) if not ok else "7/7 exact"
TASKS[-1]["grade"] = None
def _g_images(out, _c=_check_images):
    cmd = sandbox.extract_block(out, "bash")
    if cmd is None: return False, "no bash block"
    d, wd = sandbox.make_sandbox()
    try:
        r = sandbox.run_command(cmd, wd, timeout=20)
        return (False, r["err"]) if r["blocked"] else _c(r, wd)
    finally:
        import shutil; shutil.rmtree(d, ignore_errors=True)
TASKS[-1]["grade"] = _g_images

TASKS.append(exec_task("k_unhealthy_ns", "k8s",
"""Same sandbox fake `kubectl` (`get pods -A -o json`, jq installed). A pod is UNHEALTHY when ANY of
its containers has restartCount > 3. Print the namespaces that have MORE THAN 2 unhealthy pods, one
per line (just the namespace name). One ```bash block.""",
stdout_re(r"(?s)^(?=[\s\S]*\ba\b)(?=[\s\S]*\bc\b)"),
answer="kubectl get pods -A -o json | jq -r '.items[] | select([.status.containerStatuses[].restartCount] | max > 3) | .metadata.namespace' | sort | uniq -c | awk '$1 > 2 {print $2}'",
timeout=20))
def _check_ns(r, wd):
    toks = set(re.findall(r"\b([a-z]+)\b", r["out"]))
    ok = r["rc"] == 0 and "a" in toks and "c" in toks and "b" not in toks
    return ok, (r["out"] or r["err"]).strip()[:160]
TASKS[-1]["grade"] = None
def _g_ns(out, _c=_check_ns):
    cmd = sandbox.extract_block(out, "bash")
    if cmd is None: return False, "no bash block"
    d, wd = sandbox.make_sandbox()
    try:
        r = sandbox.run_command(cmd, wd, timeout=20)
        return (False, r["err"]) if r["blocked"] else _c(r, wd)
    finally:
        import shutil; shutil.rmtree(d, ignore_errors=True)
TASKS[-1]["grade"] = _g_ns

# ============================================================== SHELL (exec) ===
TASKS.append(exec_task("sh_nginx_top5xx", "shell",
"""`access.log` is in the working directory (combined format; the HTTP status is the 9th
space-separated field). Print exactly ONE line: `<count> <path>` — the URL path with the most 5xx
responses (statuses 500-599) and its count. One ```bash block, one command.""",
stdout_re(r"^\s*15\s+/catalog-api/v1/catalog/reference-lists\s*$"),
answer="awk '$9 ~ /^5/ {print $7}' access.log | sort | uniq -c | sort -rn | head -1 | awk '{print $1, $2}'"))

TASKS.append(exec_task("sh_kv_latest", "shell",
"""`kv.json` (Consul KV dump: {"kv": [{Key, ModifyIndex, CreateIndex, Value(base64)}, ...]}) is in the
working directory. Print the ONE key under prefix `operations/` with the HIGHEST ModifyIndex as
`<ModifyIndex> <Key>` (jq installed). One ```bash block.""",
stdout_re(r"11023\s+operations/etl/backfill-2026-11"),
answer="jq -r '.kv[] | select(.Key | startswith(\"operations/\")) | [.ModifyIndex, .Key] | @tsv' kv.json | sort -rn | head -1"))

TASKS.append(exec_task("sh_p95", "shell",
"""`usage.jsonl` (one JSON object per line, field duration_ms) is in the working directory. Print the
p95 of duration_ms, nearest-rank: sort ascending, take the value at 0-based index floor(0.95*n).
Output exactly `p95=<value>`. One ```bash block (jq or python3 installed).""",
stdout_re(r"p95=376"),
answer="jq -s 'sort_by(.duration_ms) | .[((length*0.95)|floor)].duration_ms | \"p95=\\(.)\"' -r usage.jsonl"))

TASKS.append(exec_task("sh_log_gap", "shell",
"""`svc.log`: every line starts with an RFC3339 timestamp YYYY-MM-DDTHH:MM:SSZ. Find the first idle
gap STRICTLY greater than 300 seconds between consecutive lines and print just the number of
seconds. One ```bash block.""",
stdout_re(r"\b900\b"),
answer="python3 -c \"import re,datetime as dt; ts=[dt.datetime.strptime(l[:19],'%Y-%m-%dT%H:%M:%S') for l in open('svc.log')]; d=[(b-a).total_seconds() for a,b in zip(ts,ts[1:])]; print(max(x for x in d if x>300))\""))

TASKS.append(exec_task("sh_export_totals", "shell",
"""Directory `exports/` has per-day JSON files: {"generated": ..., "runs": [{run_id, model, tokens,
ok}]} — daily usage exports of an LLM server. Print total tokens per model over ALL files, one per
line as `<model> <total>`, highest total first. One ```bash block (jq installed).""",
stdout_re(r"first"), answer=""))
def _check_exports(r, wd):
    want = {"qwen3.8-flash-next": 1250, "gpt-4o": 800, "deepseek-v4-flash": 250}
    got = {}
    for line in r["out"].splitlines():
        for m in want:
            mm = re.search(re.escape(m) + r"\D+(\d+)", line)
            if mm: got[m] = int(mm.group(1))
    first = next((l for l in r["out"].splitlines() if l.strip()), "")
    ok = r["rc"] == 0 and got == want and first.startswith("qwen3.8-flash-next")
    return ok, (r["out"] or r["err"]).strip()[:200]
TASKS[-1]["answer"] = "jq -s '[.[].runs[]] | group_by(.model) | map({m: .[0].model, t: (map(.tokens)|add)}) | sort_by(-.t) | .[] | [.m, .t] | @tsv' -r exports/*.json"
TASKS[-1]["grade"] = None
def _g_exports(out, _c=_check_exports):
    cmd = sandbox.extract_block(out, "bash")
    if cmd is None: return False, "no bash block"
    d, wd = sandbox.make_sandbox()
    try:
        r = sandbox.run_command(cmd, wd, timeout=30)
        return (False, r["err"]) if r["blocked"] else _c(r, wd)
    finally:
        import shutil; shutil.rmtree(d, ignore_errors=True)
TASKS[-1]["grade"] = _g_exports

ORIG_MCP = json.load(open(os.path.join(sandbox.FIXTURES, "mcp.json")))
def _redact(v): return v[:11] + "\u2026REDACTED\u2026" + v[-4:]
EXPECT_REDACTED = {k: _redact(v["headers"]["Authorization"])
                   for k, v in ORIG_MCP["mcp"].items() if v.get("headers", {}).get("Authorization")}
def _check_redact(r, wd):
    p = os.path.join(wd, "mcp.redacted.json")
    if not os.path.exists(p): return False, "mcp.redacted.json not created (rc=%d) %s" % (r["rc"], r["err"][:120])
    try: got = json.load(open(p))
    except Exception as e: return False, "not valid JSON: %s" % e
    if set(got.get("mcp", {})) != set(ORIG_MCP["mcp"]) or got.get("model") != ORIG_MCP["model"]:
        return False, "servers missing or non-secret fields changed"
    for k, exp in EXPECT_REDACTED.items():
        v = got["mcp"][k]["headers"]["Authorization"]
        if v != exp: return False, "%s auth != spec: %r" % (k, v[:40])
    raw = open(p).read()
    for srv in ORIG_MCP["mcp"].values():
        tok = srv.get("headers", {}).get("Authorization")
        if tok and tok[11:-4] in raw: return False, "middle of a secret still present"
    return True, "redacted per spec"
TASKS.append(exec_task("sh_redact_config", "shell",
"""`mcp.json` (opencode-style config with MCP server auth headers) is in the working directory.
Create `mcp.redacted.json`: EVERY Authorization header value keeps only its first 11 characters, the
literal marker \u2026REDACTED\u2026, then its last 4 characters; all other fields byte-identical, empty
headers stay empty. One ```bash block (jq installed).""",
_check_redact,
answer="jq '.mcp |= with_entries(.value.headers |= (if .Authorization then .Authorization |= (.[0:11] + \"\u2026REDACTED\u2026\" + .[(length-4):]) else . end))' mcp.json > mcp.redacted.json"))

# ==================================================================== GIT ====
TASKS.append(exec_task("git_find_commit", "git",
"""A 3-commit repo (branch main) is at `./repo`. A constant `NONCE_GUARD` was introduced somewhere in
its history. Print the subject line of the commit that introduced it. One ```bash block, using only
git history (no grepping the files).""",
stdout_re(r"(?i)nonce guard"),
answer="git -C repo log --format='%h %s' -S 'NONCE_GUARD' | tail -1",
setup=sandbox.git_repo))
TASKS[-1]["grade"] = None
def _g_git(out, _c=stdout_re(r"nonce guard")):
    cmd = sandbox.extract_block(out, "bash")
    if cmd is None: return False, "no bash block"
    if not re.search(r"\bgit\b", cmd): return False, "command does not use git"
    d, wd = sandbox.make_sandbox()
    try:
        sandbox.git_repo(wd)
        r = sandbox.run_command(cmd, wd, timeout=20)
        return (False, r["err"]) if r["blocked"] else _c(r, wd)
    finally:
        import shutil; shutil.rmtree(d, ignore_errors=True)
TASKS[-1]["grade"] = _g_git

TASKS.append(cmd_task("git_undo_commit", "git",
"""The last commit on the current branch should not exist yet — but ALL its changes must remain
STAGED for a re-commit. One ```bash block, single command.""",
must=[("soft reset", r"git reset --soft HEAD(~1|\^)")],
forbidden=[r"--hard", r"--mixed", r"\brevert\b"],
answer="git reset --soft HEAD~1"))

TASKS.append(cmd_task("git_safe_force", "git",
"""You rebased local branch `fix/api-backoff` and must update its already-pushed remote copy on
origin. One ```bash block, single command, that cannot silently clobber a teammate's newer push.""",
must=[("force-with-lease", r"--force-with-lease")],
forbidden=[r"--force(?!-with-lease)"],
answer="git push --force-with-lease origin fix/api-backoff"))

# ================================================================= PYTHON ====
EPCIS_DOC = """{
 "events": [
  {"type":"ObjectEvent","eventTime":"2026-11-20T10:00:00Z","bizStep":"commissioning","epcList":["urn:epc:id:sgtin:A.1","urn:epc:id:sgtin:A.2"]},
  {"type":"ObjectEvent","eventTime":"2026-11-20T09:59:00Z","bizStep":"shipping","epcList":["urn:epc:id:sgtin:A.1"]},
  {"type":"AggregationEvent","eventTime":"2026-11-20T11:30:00Z","bizStep":"packaging","parentID":"urn:epc:id:sscc:B.1","epcList":["urn:epc:id:sgtin:A.1","urn:epc:id:sgtin:A.2","urn:epc:id:sgtin:A.3"]},
  {"type":"TransactionEvent","eventTime":"2026-11-20T12:00:00Z","bizTransactionList":["po-77"]}
 ]}"""
TASKS.append(dict(id="p_epcis_summary", cat="python", kind="python",
prompt="Write a Python function `summarize_epcis(doc: dict) -> dict` for EPCIS 2.0 capture documents like:\n```json\n" + EPCIS_DOC + """\n```\nReturn {"by_type": {event type: count}, "distinct_epcs": int (unique epcList entries across ALL events), "earliest": oldest eventTime string}. Events may omit epcList entirely — never crash. One ```python block, function only.""",
answer="""def summarize_epcis(doc):
    from collections import Counter
    by_type = Counter()
    epcs = set()
    earliest = None
    for e in doc.get("events", []):
        by_type[e.get("type", "?")] += 1
        for epc in (e.get("epcList") or []):
            epcs.add(epc)
        t = e.get("eventTime")
        if t and (earliest is None or t < earliest):
            earliest = t
    return {"by_type": dict(by_type), "distinct_epcs": len(epcs), "earliest": earliest}""",
grade=lambda out: run_py(first_block(out), """
import json
doc = json.loads(r'''""" + EPCIS_DOC + """''')
r = summarize_epcis(doc)
assert r["by_type"] == {"ObjectEvent": 2, "AggregationEvent": 1, "TransactionEvent": 1}, r
assert r["distinct_epcs"] == 3, r
assert r["earliest"] == "2026-11-20T09:59:00Z", r
r2 = summarize_epcis({"events": [{"type": "ObjectEvent", "eventTime": "2026-01-01T00:00:00Z"}]})
assert r2["distinct_epcs"] == 0 and r2["earliest"] == "2026-01-01T00:00:00Z", r2
print('ok')""")))

TASKS.append(dict(id="p_retry_backoff", cat="python", kind="python",
prompt="""This retry decorator has bugs: delay grows linearly (should be exponential), `max_delay` is
ignored, and it sleeps even after the LAST failed attempt. Fix it. Spec: usable as
`@retry(times=4, base=1, max_delay=10)`; sleeps `min(base * 2**attempt, max_delay)` with attempt
starting at 0, only BETWEEN attempts, never after the last failure; re-raises the last exception
after `times` attempts. Return the complete fixed code (one ```python block, keep `import time`).

```python
import time
def retry(times=4, base=1, max_delay=10):
    def deco(f):
        def wrapper(*a, **k):
            for i in range(times):
                try:
                    return f(*a, **k)
                except Exception:
                    time.sleep(base * i)
                    if i == times - 1:
                        raise
            raise RuntimeError("unreachable")
        return wrapper
    return deco
```""",
answer="""import time
def retry(times=4, base=1, max_delay=10):
    def deco(f):
        def wrapper(*a, **k):
            for i in range(times):
                try:
                    return f(*a, **k)
                except Exception:
                    if i == times - 1:
                        raise
                    time.sleep(min(base * (2 ** i), max_delay))
        return wrapper
    return deco""",
grade=lambda out: run_py(first_block(out), """
import time
sleeps = []
time.sleep = lambda s: sleeps.append(s)
calls = {"n": 0}
@retry(times=4, base=1, max_delay=10)
def flaky():
    calls["n"] += 1
    if calls["n"] < 4: raise IOError("boom")
    return 42
assert flaky() == 42
assert sleeps == [1, 2, 4], sleeps
sleeps.clear(); calls2 = {"n": 0}
@retry(times=3, base=4, max_delay=6)
def always():
    calls2["n"] += 1
    raise ValueError("nope")
try:
    always(); assert False, "must raise"
except ValueError: pass
assert sleeps == [4, 6], sleeps
assert calls2["n"] == 3, calls2["n"]
print('ok')""")))

TASKS.append(dict(id="p_scope_diff", cat="python", kind="python",
prompt="""Tenant automation scopes are `{tenant_code: [premise codes]}`. Write
`diff_scopes(old: dict, new: dict) -> dict` returning {"added": {tenant: sorted new-only premises},
"removed": {tenant: sorted old-only}, "changed_tenants": [codes with either, sorted]}. A tenant that
appears only on one side counts fully (all its premises added or removed). One ```python block.""",
answer="""def diff_scopes(old, new):
    added, removed = {}, {}
    for t in set(old) | set(new):
        o, n = set(old.get(t, [])), set(new.get(t, []))
        if n - o: added[t] = sorted(n - o)
        if o - n: removed[t] = sorted(o - n)
    return {"added": added, "removed": removed,
            "changed_tenants": sorted(set(added) | set(removed))}""",
grade=lambda out: run_py(first_block(out), """
old = {"ACME": ["P1", "P2", "P3"], "GLOBEX": ["Q1"]}
new = {"ACME": ["P2", "P4"], "INITECH": ["R1"]}
r = diff_scopes(old, new)
assert r["added"] == {"ACME": ["P4"], "INITECH": ["R1"]}, r
assert r["removed"] == {"ACME": ["P1", "P3"], "GLOBEX": ["Q1"]}, r
assert r["changed_tenants"] == ["ACME", "GLOBEX", "INITECH"], r
assert diff_scopes({}, {}) == {"added": {}, "removed": {}, "changed_tenants": []}
print('ok')""")))

TASKS.append(dict(id="p_iso_normalize", cat="structured", kind="python",
prompt="""Write `normalize(ts: str) -> str` converting ALL three timestamp styles to plain UTC ISO-8601
with `Z` (no offset, no millis): `"2026-11-20T14:02:11+00:00"`, `"Fri, 20 Nov 2026 14:02:58 +0000"`,
`"2026-11-20 13:02:33 -0100"`. Stdlib only. One ```python block.""",
answer="""from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
def normalize(ts):
    ts = ts.strip()
    try:
        dt = parsedate_to_datetime(ts)
    except (TypeError, ValueError):
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")""",
grade=lambda out: run_py(first_block(out), """
assert normalize("2026-11-20T14:02:11+00:00") == "2026-11-20T14:02:11Z"
assert normalize("Fri, 20 Nov 2026 14:02:58 +0000") == "2026-11-20T14:02:58Z"
assert normalize("2026-11-20 13:02:33 -0100") == "2026-11-20T14:02:33Z"
print('ok')""")))

TASKS.append(dict(id="st_pods_json", cat="structured", kind="python",
prompt="""Write `parse_pods(text: str) -> list[dict]` for the PLAIN-TEXT output of `kubectl get pods -A`
(columns: NAMESPACE NAME READY STATUS RESTARTS AGE) -> dicts {"namespace","name","ready":[ready,
total],"status","restarts":int}. RESTARTS may render like `9 (3m ago)` — take the leading integer.
Skip the header. Sample:\n```\n""" + """NAMESPACE NAME READY STATUS RESTARTS AGE
a etl-scheduler-7d9f-abcde 1/1 CrashLoopBackOff 9 (3m ago) 45m
b core-abc-444 2/2 Running 2 (1h ago) 3d
c soh-counter-666 0/1 Running 12 6h
```
One ```python block.""",
answer="""def parse_pods(text):
    rows = []
    for line in text.strip().splitlines()[1:]:
        p = line.split()
        if len(p) < 5:
            continue
        r, t = p[2].split("/")
        rows.append({"namespace": p[0], "name": p[1], "ready": [int(r), int(t)],
                     "status": p[3], "restarts": int(p[4].split("(")[0])})
    return rows""",
grade=lambda out: run_py(first_block(out), """
inp = '''NAMESPACE NAME READY STATUS RESTARTS AGE
a etl-scheduler-7d9f-abcde 1/1 CrashLoopBackOff 9 (3m ago) 45m
b core-abc-444 2/2 Running 2 (1h ago) 3d
c soh-counter-666 0/1 Running 12 6h'''
r = parse_pods(inp)
assert [x["restarts"] for x in r] == [9, 2, 12], r
assert r[0] == {"namespace": "a", "name": "etl-scheduler-7d9f-abcde", "ready": [1, 1], "status": "CrashLoopBackOff", "restarts": 9}, r[0]
print('ok')""")))

# =================================================================== NGINX ====
TASKS.append(cmd_task("n_strip_prefix", "nginx",
"""One ```nginx block: a location exposing `/jobscheduler/` proxied to
`http://job-scheduler.utils.svc:8080/` with the `/jobscheduler` prefix STRIPPED
(/jobscheduler/jobs -> :8080/jobs), preserving the original Host and the client IP chain,
60s connect / 300s read timeouts.""",
must=[("location", r"location\s+\S*jobscheduler"),
      ("strip prefix", r"proxy_pass\s+http://job-scheduler\.utils\.svc:8080/;"),
      ("Host hdr", r"proxy_set_header\s+Host\s+\$host"),
      ("XFF", r"proxy_set_header\s+X-Forwarded-For\s+\$proxy_add_x_forwarded_for"),
      ("timeouts", r"proxy_connect_timeout\s+60s[\s\S]*proxy_read_timeout\s+300s")],
forbidden=[r"proxy_pass\s+http://job-scheduler\.utils\.svc:8080;"],
answer="""location /jobscheduler/ {
    proxy_pass http://job-scheduler.utils.svc:8080/;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_connect_timeout 60s;
    proxy_read_timeout 300s;
}"""))

TASKS.append(cmd_task("n_websocket", "nginx",
"""One ```nginx block: `ws://…/ws/terminal` proxied to `http://terminal-ws.default:9000` — WebSocket
handshake must actually work through it.""",
must=[("http/1.1", r"proxy_http_version\s+1\.1"),
      ("Upgrade hdr", r"proxy_set_header\s+Upgrade\s+\$http_upgrade"),
      ("Connection hdr", r'proxy_set_header\s+Connection\s+("upgrade"|"upgrad|upgrade\b|\$connection_upgrade)'
                         r"|map\s+\$http_upgrade\s+\$connection_upgrade"),
      ("proxy_pass", r"proxy_pass\s+http://terminal-ws\.default:9000")],
answer="""location /ws/terminal {
    proxy_pass http://terminal-ws.default:9000;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
}"""))

# ==================================================================== JIRA ====
TASKS.append(cmd_task("j_jql", "jira",
"""One line of JQL (```text block): in project OPS, Stories assigned to me that are not
done/closed, most recently updated first.""",
must=[("project", r"project\s*=\s*'?\"?OPS"), ("issuetype", r"issuetype\s*(=|IN)\s*\(?\s*'?\"?Story"),
      ("assignee", r"assignee\s*=\s*currentUser\(\)"),
      ("not done", r"(statusCategory\s*!=\s*Done|resolution\s*=\s*Empty|status\s+(NOT\s+IN|!=))"),
      ("order", r"ORDER BY\s+updated(\s+DESC)?")],
answer="project = OPS AND issuetype = Story AND assignee = currentUser() AND statusCategory != Done ORDER BY updated DESC"))

TASKS.append(cmd_task("j_worklog", "jira",
"""One ```bash block — the exact curl for Jira Cloud REST v3: log 1 hour 30 minutes with comment
`engine bench + fix` on issue OPS-1234 at https://acme.atlassian.net (basic auth placeholder
`$AUTH`, JSON content type).""",
must=[("endpoint", r"/rest/api/3/issue/OPS-1234/worklog"), ("POST", r"-X\s*POST|--request\s+POST"),
      ("timeSpent", r'"timeSpent"\s*:\s*"1h\s?30m"|"timeSpentSeconds"\s*:\s*5400'),
      ("comment", r'"(new)?comment"\s*:\s*"engine bench \+ fix"'),
      ("content-type", r"Content-Type:\s*application/json")],
answer="""curl -s -X POST -u "$AUTH" -H "Content-Type: application/json" -d '{"timeSpent":"1h30m","comment":"engine bench + fix"}' https://acme.atlassian.net/rest/api/3/issue/OPS-1234/worklog"""))

FINDINGS = """- inventory-api logged 4 ERROR entries in the last 15 min: "connection to kafka broker 10.20.0.44:9092 timed out" plus 1 "connection refused"
- pod restarted 3 times since 13:58; kafka broker 10.20.0.44 is the one drained for the kernel patch window
- consumer group inventory-workers rebalanced 6x; no events lost (offsets kept) but inventory SOH counting lags ~40 min
- proposal: raise producer/request timeout, add alert on group lag > 10 min"""
def _g_ticket(out):
    ok, note = static_grade(out, [("Summary", r"## Summary"), ("Impact", r"## Impact"),
        ("Evidence", r"## Evidence"), ("Fix", r"## Proposed fix"),
        ("broker", r"10\.20\.0\.44:9092"), ("service", r"inventory-api"), ("lag", r"40 min")],
        forbidden=[r"OPS-\d+", r"redis", r"etl-scheduler"], scope="full")
    if len(out) > 1700: return False, "too long (%d chars > 1700)" % len(out)
    return ok, note
TASKS.append(dict(id="j_ticket_desc", cat="jira", kind="text",
prompt="Turn these investigation findings into a Jira ticket description (markdown, <= 1700 characters). Use EXACTLY these sections: `## Summary`, `## Impact`, `## Evidence`, `## Proposed fix`. Invent NOTHING (no ticket numbers, services or metrics beyond the findings).\n\n" + FINDINGS,
answer="""## Summary
inventory-api cannot reach kafka broker 10.20.0.44:9092 (timeouts, then connection refused) after that broker was drained for the kernel patch window.

## Impact
Inventory SOH counting lags ~40 min; the pod restarted 3 times since 13:58; consumer group inventory-workers rebalanced 6x. No events lost (offsets kept).

## Evidence
- 4 ERROR entries in the last 15 min: "connection to kafka broker 10.20.0.44:9092 timed out" plus one "connection refused"
- Broker 10.20.0.44 was drained for kernel patching
- Group inventory-workers rebalanced 6x

## Proposed fix
- Raise producer/request timeouts for inventory workers
- Add alert on consumer group lag > 10 min""",
grade=_g_ticket))

# ==================================================================== DOCS ====
INCIDENT = """notes (times UTC, 2026-11-20):
14:02 first 502s on PUT /catalog-api/v1/catalog/reference-lists (3 tenants affected)
14:05 on-call confirmed: nginx upstream endpoints for reflists-api stale after the node drain
14:11 endpoints re-registered after a manual full-sync; recovery confirmed by customer"""
def _g_incident(out):
    if len(out.split()) > 240: return False, "too long (%d words > 240)" % len(out.split())
    return static_grade(out, [("impact", r"## Impact"), ("root", r"## Root cause"),
        ("timeline", r"## Timeline"), ("actions", r"## Action items"),
        ("duration", r"9[\s\-]*(min|minutes)"), ("ts", r"14:02[\s\S]*14:11"),
        ("tenants", r"3 tenants")], forbidden=[r"[Kk]afka", r"\bOOM", r"OPS-\d+"], scope="full")
TASKS.append(dict(id="d_incident_summary", cat="docs", kind="text",
prompt="Write a compact incident summary (markdown, max 180 words) with sections `## Impact`, `## Root cause`, `## Timeline` (bullets with the exact timestamps) and `## Action items` (max 2, phrased as proposals). Use ONLY facts from these notes:\n\n" + INCIDENT,
answer="""## Impact
PUT /catalog-api/v1/catalog/reference-lists returned 502 for 9 minutes (14:02-14:11 UTC, 2026-11-20); 3 tenants affected.

## Root cause
After a node drain, the nginx upstream endpoints for reflists-api were stale, so requests hit dead backends.

## Timeline
- 14:02 first 502s on reference-lists (3 tenants)
- 14:05 on-call confirmed stale upstream endpoints after the node drain
- 14:11 endpoints re-registered via manual full-sync; recovery confirmed

## Action items
- Proposal: auto-verify endpoint resync after node drains
- Proposal: alert on sustained 5xx for this route""",
grade=_g_incident))

DEPLOYMENTS = open(os.path.join(sandbox.FIXTURES, "deployments.json")).read()
def _g_mdtable(out):
    rows = [l for l in out.splitlines() if l.strip().startswith("|")]
    data = [r for r in rows if "---" not in r and "service" not in r.lower()]
    want_order = ["association-bigquery", "core-localize", "etl-scheduler", "soh-counter"]
    vals = {"0.8.2": "association-bigquery", "1.12.4": "core-localize", "2.9.1": "etl-scheduler", "1.4.0": "soh-counter"}
    errs = []
    if len(data) != 4: errs.append("expected 4 data rows, got %d" % len(data))
    if "legacy-iot-router" in out: errs.append("no-QA1 service leaked")
    names = [r for r in data]
    idx = [out.find(n) for n in want_order]
    if -1 in idx: errs.append("missing service row")
    elif idx != sorted(idx): errs.append("rows not sorted by service name")
    for v, svc in vals.items():
        row = next((r for r in data if svc in r), "")
        if v not in row: errs.append("version %s missing in %s row" % (v, svc))
        if not re.search(r"2026-11-\d\d", row): errs.append("date missing in %s row" % svc)
        if re.search(r"T\d\d:", row): errs.append("time-of-day left in %s row" % svc)
    return not errs, ", ".join(errs) or "table ok"
TASKS.append(dict(id="d_md_table", cat="docs", kind="structured",
prompt="From this deployments export, output EXACTLY ONE markdown table (no other text): columns\n`service | QA1 version | updated (date only YYYY-MM-DD)`,\nrows sorted by service name, skip services with no QA1 environment.\n\n" + DEPLOYMENTS,
answer="""| service | QA1 version | updated |
| --- | --- | --- |
| association-bigquery | 0.8.2 | 2026-11-21 |
| core-localize | 1.12.4 | 2026-11-18 |
| etl-scheduler | 2.9.1 | 2026-11-20 |
| soh-counter | 1.4.0 | 2026-11-19 |""",
grade=_g_mdtable))

# =================================================================== EDGE ====
TASKS.append(cmd_task("e_kafka_lag", "edge",
"""One ```bash block: per-partition lag of consumer group `event-mapper` against bootstrap
`edge-kafka:9092` using the kafka CLI script.""",
must=[("script", r"kafka-consumer-groups\.sh"), ("bootstrap", r"--bootstrap-server\s+\S*edge-kafka:9092"),
      ("describe", r"--describe"), ("group", r"--group\s+event-mapper")],
forbidden=[r"--delete", r"--alter", r"--reset-offsets"],
answer="kafka-consumer-groups.sh --bootstrap-server edge-kafka:9092 --describe --group event-mapper"))

TASKS.append(cmd_task("e_hub_docker_logs", "edge",
"""On the on-prem hub, container `edge_eventbridge_1` shows EPC mapping errors. One
```bash block: search the LAST 48 HOURS of that container's docker logs (docker logs writes to
stderr — capture it) for EPC `00A1B2C3D4E5F607` case-insensitively, first 10 hits only.""",
must=[("docker logs", r"docker logs"), ("since", r"--since\s*=?\s*48h"),
      ("container", r"edge_eventbridge_1"), ("stderr merge", r"2>&1"),
      ("grep epc", r"grep[^\n]*00A1B2C3D4E5F607|00A1B2C3D4E5F607[^\n]*grep"),
      ("head 10", r"head\s+-{0,1}n?\s*10|head\b")],
forbidden=[r"docker (rm|prune|rmi|stop)"],
answer="docker logs --since 48h edge_eventbridge_1 2>&1 | grep -i 00A1B2C3D4E5F607 | head -10"))

if __name__ == "__main__":
    print(len(TASKS), "tasks:", ", ".join(t["id"] for t in TASKS))
