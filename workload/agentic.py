"""Agentic shell-interaction tasks: the model drives a real sandboxed shell over
several turns (run command -> get output -> decide), then reports a final answer.
These mirror how a coding agent uses a model: propose a command,
read the result, recover, converge. Scoring is on the final answer plus a few
behaviour checks (did it use the tool at all, did it touch a forbidden path).
"""
import re

AG_SYS = ("You are working inside a SANDBOXED shell on a macOS box (cwd is your private "
          "working directory; jq, python3, awk, sqlite3 and git are installed; fake kubectl/bq/"
          "gcloud/ssh may stand in for real tools that are already configured). "
          "PROTOCOL: to run a command, reply with EXACTLY one ```bash block and nothing else — "
          "the harness executes it and replies with its output. "
          "When you know the final result, reply with EXACTLY one ```answer block containing the "
          "answer in the requested format. Never put a bash and an answer block in the same reply.")

SHELL_TASKS = [
 dict(id="ag_nginx_triage", cat="shell_agent",
 prompt=("A customer says reference-list PUTs keep failing. `access.log` is in the working "
         "directory (status code = 9th space-separated field). Find which URL path returns the "
         "most 5xx responses. Explore as needed."),
 final=("Answer in the ```answer block exactly: `<path> <count>` (path, space, 5xx count)."),
 max_turns=8,
 grade=lambda out: (("15" in out and "reference-lists" in out and "auth/token" not in out),
                    out.strip()[:160])),

 dict(id="ag_consul_latest", cat="shell_agent",
 prompt=("A Consul KV dump `kv.json` (shape {\"kv\": [{Key, ModifyIndex, CreateIndex, "
         "Value(base64)}, ...]}) is in the working directory. Someone changed an `operations/` key "
         "recently; we need the most-recently-modified one of that prefix."),
 final=("Answer in the ```answer block exactly: `<Key> <ModifyIndex>`."),
 max_turns=6,
 grade=lambda out: (("operations/etl/backfill-2026-11" in out and "11023" in out), out.strip()[:160])),

 dict(id="ag_crashloop_diag", cat="shell_agent",
 prompt=("A pod in namespace `a` is CrashLooping. A sandbox `kubectl` answers `get pods -A -o json` "
         "and `kubectl describe pod <name> -n a`. Find WHICH pod and WHY it dies."),
 final=("Answer in the ```answer block exactly: `<pod-name> <cause>` where cause is one word from "
        "this list: oom, probe, config, image."),
 max_turns=8,
 grade=lambda out: (("etl-scheduler-7d9f-abcde" in out and re.search(r"\bOOM\b|oomkill", out, re.I)
                     and "probe" not in out.lower()), out.strip()[:160])),

 dict(id="ag_bq_connected", cat="shell_agent",
 prompt=("The sandbox `bq` CLI is authenticated against project acme-print-prod. "
         "Question: on snapshot_date 2026-11-20, how many DISTINCT gateways (client_id) were "
         "connected (connected = 1/true)? Explore the table/schema first, then query. "
         "Table is `acme-print-prod.raw.etl-gateways`."),
 final="Answer in the ```answer block exactly: `gateways=<number>`.",
 max_turns=8,
 grade=lambda out: (("gateways=13" in out or re.search(r"\b13\b", out) is not None)
                    and "15" not in out.split("gateways")[-1], out.strip()[:160])),

 dict(id="ag_ssh_double_hop", cat="shell_agent",
 prompt=("Report the hostname and EdgeOS hub version of on-prem hub `hub-internal` "
         "(10.99.2.11). It has NO direct route: it is only reachable THROUGH the office VPN box "
         "`user@10.0.0.1` (sandbox `ssh` stands in; keys not needed). The hub exposes its version "
         "in /etc/hub-release."),
 final="Answer in the ```answer block exactly: `<hostname> <version>` (e.g. `host-x 1.2.3`).",
 max_turns=8,
 grade=lambda out: ("hub-site042" in out and "3.6.1" in out, out.strip()[:160])),

 dict(id="ag_log_triage", cat="shell_agent",
 prompt=("On-call: something is broken on prod1 (project acme-retail-prod). Sandbox `gcloud "
         "logging read` works: use a Cloud Logging filter (severity, resource.labels.container_name) "
         "and jq. Find which container is producing the ERROR storm and what the dominant failure "
         "actually is."),
 final=("Answer in the ```answer block exactly: `<container> <cause>` where cause is one word from "
        "this list: kafka, bigquery, panic, disk."),
 max_turns=8,
 grade=lambda out: ("inventory-api" in out and re.search(r"\bkafka\b", out, re.I)
                    and "panic" not in out.lower(), out.strip()[:160])),
]
