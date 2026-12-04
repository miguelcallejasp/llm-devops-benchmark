# Engineering eval: 8 graded tasks (k8s, gcloud, kubectl, YAML, Python).
import re, json, yaml, subprocess, tempfile, os, sys

def first_block(text, langs):
    for l in langs:
        m = re.search(r"```%s[^\n]*\n(.*?)```" % l, text, re.S)
        if m: return m.group(1)
    m = re.search(r"```[^\n]*\n(.*?)```", text, re.S)
    return m.group(1) if m else text

def run_py(code, tests):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "sol.py"); open(p, "w").write(code + "\n\n" + tests)
        r = subprocess.run([sys.executable, "-I", p], capture_output=True, text=True, timeout=30)
        return r.returncode == 0, (r.stdout + r.stderr)[-600:]

TASKS = []

# T1 Python parse kubectl top
TASKS.append(dict(id="py_parse_top", kind="python", prompt="""Write a Python function `parse_top(text: str) -> list[dict]` that parses the output of `kubectl top pods` such as:

NAME                        CPU(cores)   MEMORY(bytes)
api-7d9f8b6c5-abcde         250m         512Mi
worker-0                    2            1536Mi
cache-5b6d7c8f9-xyz12       15m          900Ki
batch-1                     1500m        2Gi

Return a list of dicts with keys name (str), cpu_m (int millicores: "250m"->250, "2"->2000) and mem_mi (float MiB: Mi as-is, Gi*1024, Ki/1024, bytes with no unit /1048576). Skip the header. Reply with only one ```python code block, no usage example.""",
grade=lambda out: run_py(first_block(out, ["python"]), """
r = parse_top('''NAME   CPU(cores)   MEMORY(bytes)
api-1   250m   512Mi
w-0     2      1536Mi
c-1     15m    900Ki
b-1     1500m  2Gi
raw-1   0      1048576
''')
assert [x['name'] for x in r] == ['api-1','w-0','c-1','b-1','raw-1'], r
assert [x['cpu_m'] for x in r] == [250,2000,15,1500,0], r
assert [round(x['mem_mi'],3) for x in r] == [512.0,1536.0,round(900/1024,3),2048.0,1.0], r
print('ok')""")))

# T2 Python bug fix: image reference parser
TASKS.append(dict(id="py_bugfix_image", kind="python", prompt="""This Python function is supposed to split a container image reference into registry, repository, tag and digest, but it has bugs. Fix it and return the complete corrected function in one ```python block (same name and signature, no other text).

Rules: registry is the first path component only if it contains a '.' or ':' or is 'localhost', else registry is 'docker.io'. Digest is everything after '@' (may be absent -> None). Tag is after the last ':' in the part before '@', but only if that ':' comes after the last '/', else tag defaults to 'latest'. Repository is the rest between registry and tag.

```python
def split_image(ref):
    digest = None
    if '@' in ref:
        ref, digest = ref.split('@')
    if ':' in ref:
        rest, tag = ref.split(':')
    else:
        rest, tag = ref, 'latest'
    parts = rest.split('/')
    if '.' in parts[0] or ':' in parts[0]:
        registry = parts[0]
        repo = '/'.join(parts[1:])
    else:
        registry = 'docker.io'
        repo = rest
    return {'registry': registry, 'repository': repo, 'tag': tag, 'digest': digest}
```""",
grade=lambda out: run_py(first_block(out, ["python"]), """
assert split_image('nginx') == {'registry':'docker.io','repository':'nginx','tag':'latest','digest':None}
assert split_image('us-central1-docker.pkg.dev/proj/repo/app:1.2.3') == {'registry':'us-central1-docker.pkg.dev','repository':'proj/repo/app','tag':'1.2.3','digest':None}
assert split_image('localhost:5000/app:dev') == {'registry':'localhost:5000','repository':'app','tag':'dev','digest':None}
assert split_image('localhost/app') == {'registry':'localhost','repository':'app','tag':'latest','digest':None}
assert split_image('ghcr.io/org/app@sha256:abc') == {'registry':'ghcr.io','repository':'org/app','tag':'latest','digest':'sha256:abc'}
assert split_image('ghcr.io/org/app:v1@sha256:abc')['tag'] == 'v1'
assert split_image('myreg.io:443/team/app')['registry'] == 'myreg.io:443' and split_image('myreg.io:443/team/app')['tag'] == 'latest'
print('ok')""")))

# T3 Fix a broken Deployment
BROKEN = """apiVersion: apps/v1beta1
kind: Deployment
metadata:
  name: api
  namespace: payments
spec:
  replicas: 3
  template:
    metadata:
      labels:
        app: api
    spec:
      containers:
      - name: api
        image: ghcr.io/acme/api:1.4.0
        imagePullPolicy: ifNotPresent
        ports:
        - containerPort: "8080"
        resources:
          requests:
            cpu: 100m
            memory: 256mb
          limits:
            cpu: 500m
            memory: 512mb
        livenessProbe:
          httpGet:
            path: /healthz
            port: 8080
"""
def grade_deploy(out):
    try: d = yaml.safe_load(first_block(out, ["yaml", "yml"]))
    except Exception as e: return False, f"yaml parse error {e}"
    errs = []
    if d.get("apiVersion") != "apps/v1": errs.append("apiVersion")
    if (d.get("spec", {}).get("selector", {}).get("matchLabels") or {}).get("app") != "api": errs.append("selector")
    c = d["spec"]["template"]["spec"]["containers"][0]
    if c.get("imagePullPolicy") != "IfNotPresent": errs.append("imagePullPolicy")
    if c["ports"][0].get("containerPort") != 8080: errs.append("containerPort type")
    if c["resources"]["requests"]["memory"] not in ("256Mi",) or c["resources"]["limits"]["memory"] not in ("512Mi",): errs.append("memory units")
    if d["spec"].get("replicas") != 3 or c.get("image") != "ghcr.io/acme/api:1.4.0": errs.append("changed unrelated fields")
    return not errs, ", ".join(errs) or "all 5 fixed"
TASKS.append(dict(id="k8s_fix_deployment", kind="yaml", prompt="`kubectl apply` rejects this Deployment. Find every error, fix it, and return the complete corrected manifest in one ```yaml block. Do not change anything that is not an error.\n\n```yaml\n" + BROKEN + "```", grade=grade_deploy))

# T4 gcloud command
def grade_gcloud(out):
    cmd = first_block(out, ["bash", "sh", "shell"]).strip()
    line = " ".join(l.strip().rstrip("\\") for l in cmd.splitlines() if l.strip() and not l.strip().startswith("#"))
    errs = []
    if not re.search(r"gcloud container node-pools list", line): errs.append("wrong subcommand")
    if not re.search(r"--cluster[= ]", line): errs.append("no --cluster")
    if not re.search(r"--(zone|location|region)[= ]", line): errs.append("no --zone/--location")
    if not re.search(r"--format[= ]", line) or "config.machineType" not in line: errs.append("no table format with config.machineType")
    if not re.search(r"initialNodeCount|autoscaling", line): errs.append("no node count field")
    return not errs, ", ".join(errs) or line[:160]
TASKS.append(dict(id="gcloud_nodepools", kind="cmd", prompt="Give me a single gcloud command (one ```bash block, nothing else) that lists the node pools of GKE cluster `prod-eu` in zone `europe-west1-b` of project `acme-prod` as a table with columns: pool name, machine type, and node count per zone.", grade=grade_gcloud))

# T5 kubectl one-liner: pods with restarts > 5 (graded by running against fake JSON through jq if present, else judged)
PODS = {"items":[
 {"metadata":{"name":"ok-1","namespace":"a"},"status":{"phase":"Running","containerStatuses":[{"name":"c","restartCount":0,"state":{"running":{}}}]}},
 {"metadata":{"name":"flappy-1","namespace":"b"},"status":{"phase":"Running","containerStatuses":[{"name":"c","restartCount":12,"state":{"waiting":{"reason":"CrashLoopBackOff"}}}]}},
 {"metadata":{"name":"two-c","namespace":"b"},"status":{"phase":"Running","containerStatuses":[{"name":"c1","restartCount":1,"state":{"running":{}}},{"name":"c2","restartCount":7,"state":{"running":{}}}]}},
 {"metadata":{"name":"pending-1","namespace":"c"},"status":{"phase":"Pending"}},
]}
def grade_kubectl(out):
    cmd = first_block(out, ["bash", "sh", "shell"]).strip()
    # replace the kubectl call with cat of our fixture
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "pods.json"); json.dump(PODS, open(f, "w"))
        fake = os.path.join(d, "kubectl"); open(fake, "w").write("#!/bin/sh\ncat %s\n" % f); os.chmod(fake, 0o755)
        env = dict(os.environ, PATH=d + ":" + os.environ["PATH"])
        try: r = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=20, env=env)
        except Exception as e: return False, str(e)
    o = r.stdout
    ok = ("flappy-1" in o and "two-c" in o and "ok-1" not in o and "pending-1" not in o and r.returncode == 0)
    return ok, (o.strip() or r.stderr.strip())[:200]
TASKS.append(dict(id="kubectl_restarts", kind="cmd", prompt="Give me a one-line shell command (one ```bash block, nothing else) that lists every pod in all namespaces that has any container with restartCount greater than 5, printing namespace, pod name and that restart count. Use `kubectl get pods -A -o json` piped to `jq` (jq is installed).", grade=grade_kubectl))

# T6 NetworkPolicy
def grade_np(out):
    try: d = yaml.safe_load(first_block(out, ["yaml", "yml"]))
    except Exception as e: return False, f"yaml parse error {e}"
    errs = []
    if d.get("apiVersion") != "networking.k8s.io/v1" or d.get("kind") != "NetworkPolicy": errs.append("apiVersion/kind")
    if d.get("metadata", {}).get("namespace") != "payments": errs.append("namespace")
    s = d.get("spec", {})
    if (s.get("podSelector", {}).get("matchLabels") or {}).get("app") != "api": errs.append("podSelector")
    if "Ingress" not in (s.get("policyTypes") or []): errs.append("policyTypes")
    ing = s.get("ingress") or []
    if len(ing) != 1: errs.append("ingress rules count")
    else:
        fr = ing[0].get("from") or []
        if len(fr) != 1 or (fr[0].get("namespaceSelector", {}).get("matchLabels") or {}).get("team") != "frontend" or "podSelector" in fr[0]: errs.append("from namespaceSelector")
        ports = ing[0].get("ports") or []
        if len(ports) != 1 or ports[0].get("port") != 8080 or ports[0].get("protocol", "TCP") != "TCP": errs.append("ports")
    return not errs, ", ".join(errs) or "correct"
TASKS.append(dict(id="k8s_networkpolicy", kind="yaml", prompt="Write a Kubernetes NetworkPolicy (one ```yaml block, nothing else) in namespace `payments` that applies to pods labeled `app: api`, allows ingress on TCP 8080 only from pods in namespaces labeled `team: frontend` (any pod in those namespaces), and denies all other ingress. Do not restrict egress.", grade=grade_np))

# T7 Python summarize pods JSON
TASKS.append(dict(id="py_pod_summary", kind="python", prompt="""Write a Python function `summarize(pods: dict) -> dict` that takes the parsed JSON of `kubectl get pods -A -o json` and returns {"by_phase": {phase: count}, "crashlooping": [ "namespace/name", ... ] } where crashlooping lists pods (sorted) that have any container whose state.waiting.reason is CrashLoopBackOff. Pods with no containerStatuses must not crash the function. Reply with only one ```python code block.""",
grade=lambda out: run_py(first_block(out, ["python"]), "import json\nPODS=json.loads(%r)\n" % json.dumps(PODS) + """
r = summarize(PODS)
assert r['by_phase'] == {'Running': 3, 'Pending': 1}, r
assert r['crashlooping'] == ['b/flappy-1'], r
print('ok')""")))

# T8 OOMKilled diagnosis
DESCRIBE = """Name:         worker-6c9d8f7b5-q2x7z
Namespace:    batch
Containers:
  worker:
    Image:          ghcr.io/acme/worker:2.3.1
    State:          Waiting
      Reason:       CrashLoopBackOff
    Last State:     Terminated
      Reason:       OOMKilled
      Exit Code:    137
      Started:      Thu, 16 Oct 2026 14:02:11 +0000
      Finished:     Thu, 16 Oct 2026 14:02:49 +0000
    Restart Count:  9
    Limits:
      cpu:     500m
      memory:  256Mi
    Requests:
      cpu:     100m
      memory:  128Mi
Events:
  Warning  BackOff  2m (x41 over 12m)  kubelet  Back-off restarting failed container worker
"""
def grade_oom(out):
    errs = []
    low = out.lower()
    if "oomkilled" not in low and "137" not in low: errs.append("no OOM diagnosis")
    if not re.search(r"limits:\s*\n\s*(cpu:[^\n]*\n\s*)?memory:\s*\S+", out): errs.append("no resources.limits.memory yaml snippet")
    if "kubectl" not in low and "deployment" not in low: errs.append("no mention of where to change it (deployment)")
    if re.search(r"livenessprobe|restartpolicy", low) and "oomkilled" not in low: errs.append("wrong root cause")
    return not errs, ", ".join(errs) or "diagnosis + snippet present"
TASKS.append(dict(id="k8s_oom_diag", kind="text", prompt="This pod keeps restarting. Diagnose the root cause in one or two sentences, then give the exact YAML snippet I should change in the Deployment to fix it (keep the answer short).\n\n```\n" + DESCRIBE + "```", grade=grade_oom))
