# llm-devops-benchmark

A benchmark for LLMs doing day-to-day platform engineering. The tasks are BigQuery SQL, gcloud and kubectl commands, nginx config, git, Jira REST calls, shell pipelines over logs and JSON, short incident write-ups, and multi-turn agent work in a sandboxed shell. Every task is graded automatically, many by running the model's code or command.

The tasks were modelled on real work done with coding agents against a local model. Every project, service, host, tenant and ticket name is fictional ("Acme"), and the data files are synthetic.

It works with any OpenAI-compatible `/v1/chat/completions` server: llama.cpp, vLLM, SGLang, LM Studio, Ollama, MLX servers, or a hosted API.

## What's in it

| Part | What it measures | Size | Time on a fast local engine |
|---|---|---|---|
| [`workload/`](workload) | **The main score.** 38 single-turn tasks + 6 multi-turn agent tasks, pass/fail each | 44 tasks | 2-6 min |
| [`engineering-eval/`](engineering-eval) | 8 longer engineering tasks (Python with tests, Kubernetes YAML, gcloud/kubectl), plus repeat runs to show consistency | 8 tasks | 1-2 min |
| [`suite/`](suite) | Long-context recall (needles among decoys up to ~240k tokens), exact-answer reasoning, language drift, answers before/after a prompt-cache resume, and speed (prefill, decode, concurrency, time to first token) | 159 graded checks + 15 speed measurements | ~1 hour |
| [`adapters/claude_shim.py`](adapters/claude_shim.py) | Runs the workload eval on Claude models through a local `claude` CLI | | |

### Workload tasks by category

| Category | Tasks | Examples |
|---|---|---|
| bigquery | 5 | daily connectivity rollup, dedup to the latest row per key, top 5xx URLs with `HAVING`, dry-run plus byte cap, export to GCS |
| gcloud | 4 | Cloud Logging filters, timestamp windows, image tags by commit SHA, IAM bindings of a service account |
| k8s | 6 | ImagePull diagnosis, Argo CD drift, `kubectl patch` of a memory limit, rollout recovery, jq over pod JSON |
| shell | 6 | top 5xx path in an access log, Consul KV, p95, idle gaps in a log, totals across JSON exports, redacting secrets in a config |
| git | 3 | find the commit that introduced a constant, undo a commit keeping it staged, safe force-push |
| python | 3 | EPCIS event summary, a buggy retry decorator, dict diffing |
| structured | 2 | timestamp normalisation, parsing `kubectl get pods` text |
| nginx | 2 | prefix-stripping proxy, WebSocket proxy |
| jira | 3 | JQL, a worklog `curl`, ticket description from findings |
| docs | 2 | incident summary from notes, a markdown table from JSON |
| edge | 2 | Kafka consumer lag, docker logs search on an edge hub |
| shell_agent | 6 | multi-turn: triage an access log, find a crashloop's cause, query a fake `bq`, hop over SSH to an edge hub, and more |

## Quick start

Requirements: Python 3.11 or newer, `jq`, `git`, `sqlite3`, `awk`, and `pip install pyyaml` (for `engineering-eval`).

```sh
# 1. check the graders (no model needed): every reference answer must pass, an empty answer must fail
python3 workload/selftest.py

# 2. the main score
BASE=http://127.0.0.1:8000/v1 MODEL=my-model KEY=my-api-key workload/run_workload.sh my-run

# 3. the 8-task engineering eval
cd engineering-eval && KEY=my-api-key python3 run.py my-run http://127.0.0.1:8000/v1 my-model 1 '{"reasoning_effort":"medium"}'

# 4. the full suite (long; run it with nothing else using the server)
BASE=http://127.0.0.1:8000/v1 MODEL=my-model KEY=my-api-key suite/run_suite.sh my-run
python3 suite/compare_suite.py run-a run-b      # two runs side by side
```

Useful options for `run_workload.sh`:

- `--effort low|medium|high` sets `reasoning_effort` (default `medium`). Use `--effort none` for servers that reject the field.
- `--par N` sets how many requests run in parallel (default 3).
- `--baseline` saves the run as `workload/BASELINE.json`, and `python3 workload/compare2.py results/<run>.json` then lists every task that changed.
- `EXTRA='"temperature":1.0,"top_p":0.95'` merges more fields into every request. The default temperature is 0.2.

## How it's graded

Every task is pass or fail, with no partial credit.

- **Command tasks** need one code block that contains every required piece (the command, flags, and the exact values given in the prompt) and no forbidden one (for example a plain `git push --force`).
- **Executed tasks** run the model's bash in a sandbox directory seeded with the files in `workload/fixtures/`. Fake `kubectl`, `gcloud`, `bq` and `ssh` stand in for the real tools, and the output must match.
- **Python tasks** run the model's code against unit tests.
- **Text tasks** must contain the required facts in the required sections.
- **Agent tasks** go back and forth: the model sends one `bash` block per turn, gets its output, and must give the right final answer within 8 turns.

Each single-turn task carries a reference answer, and `selftest.py` checks that the grader accepts it and rejects an empty reply. Run it after editing any task.

**Known strictness:** the graders check text, so some answers that would work still fail. Examples: `--project="x"` with quotes, `grep -m 10` instead of `| head -10`, `--force-with-lease --force-if-includes` (caught by the no-plain-`--force` rule), or a full `.svc.cluster.local` name where a short one was given. Pull requests that accept more valid variants are welcome. Run `selftest.py` before opening one.

**Noise:** scores move by a task or two between runs at the same settings, so treat a 1-2 task gap as a tie.

## Safety

Executed and agent tasks **run shell commands written by the model on your machine**. Each one runs in a fresh temporary directory with `HOME` pointed inside it, a 25-second timeout, and a blocklist (`sudo`, `curl`, `wget`, `rm -r /…`, mutating `kubectl`/`gcloud`/`bq`/`git push`, and others; see `workload/sandbox.py`). The blocklist is a guard rail, not a security boundary: run the benchmark in a VM or container if you don't trust the model.

## Results

Measured on one Mac Studio (M5 Max, 128 GB) with the Splash engine, temperature 0.2, effort medium unless noted. These ran on the pre-release copy of the tasks, which is identical apart from the fictional names.

| Model | Quantization | Workload (44) | Engineering eval (8) | Exact reasoning (24) | Long-context recall (107) | Decode tok/s |
|---|---|---|---|---|---|---|
| Qwen3.8-Flash-Next | Unsloth UD-Q4_K_XL | **42** | 8 | 24 | 107 | 99 |
| Ornith-1.5-122B | Unsloth UD-Q4_K_XL | 38 | 6 | 24 | 107 | 70 |
| Qwen3.8-27B | Unsloth UD-Q8_K_XL | 37 | 6 | 24 | 107 | 55 |
| Inkling-2-Mini | Unsloth UD-Q8_K_XL | 37 (recommended sampling) | 6 | 22 | 107 | 86 |
| Qwen4-35B-A3B | Unsloth UD-Q8_K_XL | 33 (effort low) | 7 | 24 | 107 | 120 |

Each model is shown at its best of up to three settings tries. Ran it on something else? Open an issue or PR with the model, quantization, engine, hardware, settings and the `results/*.json`.

## Contributing

- **New tasks:** add them to `workload/tasks2.py` (single-turn) or `workload/agentic.py` (multi-turn), with a reference `answer`, and data under `workload/fixtures/` if needed. Then run `selftest.py`.
- **Fixtures must stay synthetic.** No real hostnames, project IDs, tokens or customer data.
- **Keep tasks small and checkable.** One clear output and one way to verify it beats a long rubric.

## License

MIT. See [LICENSE](LICENSE).
