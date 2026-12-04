#!/usr/bin/env python3
"""Grader selftest: every task's own `answer` must PASS its grader, and an empty
reply must FAIL it. Run after editing tasks2.py — before trusting any model run."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tasks2 import TASKS

fails = []
for t in TASKS:
    ans = t["answer"]
    if t["kind"] == "exec" and "```" not in ans:
        ans = "```bash\n" + ans + "\n```"
    try:
        ok, note = t["grade"](ans)
    except Exception as e:
        ok, note = False, "grader raised: %s" % e
    status = "OK  " if ok else "FAIL"
    print("%s %-24s %s" % (status, t["id"], ("" if ok else str(note)[:160])))
    if not ok: fails.append(t["id"])
    try:
        nok, nnote = t["grade"]("")
        if nok:
            print("WARN %-24s empty answer PASSED — grader too lax (%s)" % (t["id"], nnote[:80]))
            fails.append(t["id"] + "(lax)")
    except Exception:
        pass
print("\n%d/%d graders self-consistent" % (len(TASKS) - len(fails), len(TASKS)))
sys.exit(1 if fails else 0)
