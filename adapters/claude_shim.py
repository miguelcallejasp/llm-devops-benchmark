#!/usr/bin/env python3
"""OpenAI-compatible shim over the local `claude` CLI, so run2.py can grade Claude models
with the same tasks, graders and agentic loop it uses for any OpenAI-compatible server:

  python3 adapters/claude_shim.py 8099 &
  BASE=http://127.0.0.1:8099/v1 MODEL=claude-sonnet-5-5 workload/run_workload.sh claude-sonnet

Uses whatever account the local `claude` CLI is logged in to (subscription or API key).

Each /v1/chat/completions call runs one `claude -p` with no tools, no MCP, no settings, no
session saved, from an empty directory: the system message becomes --system-prompt; the
conversation (agentic turns included) is rendered as one transcript prompt. The request's
reasoning_effort maps to --effort. temperature/top_p are ignored: the CLI does not take them.
"""
import json, os, subprocess, sys, tempfile, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8099
WORKDIR = tempfile.mkdtemp(prefix="claude-shim-")
EFFORTS = {"minimal": "low", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "max"}


def render(messages):
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [m for m in messages if m["role"] != "system"]
    if len(turns) == 1:
        return system, turns[0]["content"]
    parts = ["Conversation so far (continue it: write only your next reply as ASSISTANT):"]
    for m in turns:
        parts.append("### %s\n%s" % (m["role"].upper(), m["content"]))
    return system, "\n\n".join(parts)


def run_claude(model, system, prompt, effort):
    cmd = ["claude", "-p", "--model", model, "--output-format", "json", "--tools", "",
           "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
           "--no-session-persistence"]
    if system:
        cmd += ["--system-prompt", system]
    if effort:
        cmd += ["--effort", effort]
    p = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=WORKDIR, timeout=1400)
    try:
        d = json.loads(p.stdout)
    except Exception:
        raise RuntimeError("claude rc=%s: %s %s" % (p.returncode, p.stdout[-300:], p.stderr[-300:]))
    if d.get("is_error"):
        raise RuntimeError("claude error: %s" % str(d.get("result"))[:300])
    return d


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.endswith("/health"):
            return self._send(200, {"status": "ok"})
        if self.path.endswith("/models"):
            return self._send(200, {"data": [{"id": "sonnet"}, {"id": "opus"}]})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        system, prompt = render(body["messages"])
        try:
            d = run_claude(body.get("model", "sonnet"), system, prompt,
                           EFFORTS.get(body.get("reasoning_effort") or ""))
        except Exception as e:
            return self._send(500, {"error": str(e)})
        u = d.get("usage") or {}
        pt = (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0) \
            + (u.get("cache_creation_input_tokens") or 0)
        ct = u.get("output_tokens") or 0
        self._send(200, {
            "id": "shim-%d" % time.time_ns(), "object": "chat.completion", "model": body.get("model"),
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": d.get("result") or ""}}],
            "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct,
                      "cost_usd": d.get("total_cost_usd")},
        })

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print("claude shim on 127.0.0.1:%d (workdir %s)" % (PORT, WORKDIR), flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
