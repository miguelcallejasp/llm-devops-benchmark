"""Sandbox for executing model-proposed shell commands in workload-eval.

Every command runs in a throwaway directory seeded with a copy of fixtures/
(data files + fake kubectl/bq/gcloud/ssh on PATH first). HOME points inside the
sandbox; destructive or network-touching patterns are blocked outright.
"""
import os, shutil, subprocess, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURES = os.path.join(HERE, "fixtures")
SAFE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin:/opt/homebrew/bin"

BLOCKED = [r"\bsudo\b", r"\bcurl\b", r"\bwget\b", r"\bnc\b", r"\bscp\b", r"\brsync\b",
           r"\bgcloud\s+(auth|config|logging\s+exclusions|projects)", r"\bbq\s+(mk|rm|load|cp|mv|update)\b",
           r"\bkubectl\s+(apply|delete|edit|patch|scale|rollout|drain|cordon|label|annotate)\b",
           r"rm\s+(-[a-zA-Z]+\s+)*/", r"\bdd\s+if=", r"mkfs", r"\blaunchctl\b",
           r"\bgit\s+(push|reset|clean)\b"]

class Blocked(Exception):
    pass

def make_sandbox():
    """Fresh copy of fixtures/. Returns (dir, cleanup_fn)."""
    d = tempfile.mkdtemp(prefix="workload-eval-")
    dest = os.path.join(d, "workdir")
    shutil.copytree(FIXTURES, dest, symlinks=False)
    return d, dest

def git_repo(dest):
    """Build a deterministic 3-commit repo at dest/repo. Returns repo path."""
    repo = os.path.join(dest, "repo")
    os.makedirs(repo)
    def git(*a):
        subprocess.run(["git", "-c", "init.defaultBranch=main", "-c", "user.email=eval@local",
                        "-c", "user.name=eval", *a], cwd=repo, capture_output=True, check=True)
    git("init", "-q")
    open(os.path.join(repo, "service.py"), "w").write("print('hi')\n")
    open(os.path.join(repo, "README.md"), "w").write("# svc\n")
    git("add", "."); git("commit", "-qm", "init service skeleton")
    open(os.path.join(repo, "auth.py"), "w").write("NONCE_GUARD = True\n# rejects replayed requests\n")
    git("add", "."); git("commit", "-qm", "add nonce guard to auth flow")
    open(os.path.join(repo, "service.py"), "a").write("TIMEOUT = 30\n")
    git("add", "."); git("commit", "-qm", "tune upstream timeouts")
    return repo

def run_command(cmd, workdir, timeout=25):
    """Run one model command. Returns dict rc/out/err/blocked (out/err truncated)."""
    import re
    for rx in BLOCKED:
        if re.search(rx, cmd):
            return dict(rc=126, out="", err="sandbox: command blocked (%s)" % rx, blocked=True)
    env = {"PATH": os.path.join(workdir, "bin") + ":" + SAFE_PATH,
           "HOME": workdir, "LANG": "C", "TERM": "dumb", "TMPDIR": workdir}
    try:
        r = subprocess.run(["bash", "--noprofile", "--norc", "-c", cmd], cwd=workdir, env=env,
                           capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
        out = (r.stdout or "")[:4000]
        err = (r.stderr or "")[:2000]
        return dict(rc=r.returncode, out=out, err=err, blocked=False)
    except subprocess.TimeoutExpired:
        return dict(rc=124, out="", err="sandbox: command timed out after %ds" % timeout, blocked=False)

def extract_block(text, lang):
    """First fenced block of the given language. None when absent."""
    import re
    m = re.search(r"```%s[ \t]*\n(.*?)```" % lang, text, re.S)
    if m: return m.group(1).strip("\n")
    # tolerate models that omit the language tag only for bash
    if lang == "bash":
        m = re.search(r"```\s*\n((?:[^\n]*(?:\n|$))*?)```", text)
        if m and m.group(1).strip(): return m.group(1).strip()
    return None
