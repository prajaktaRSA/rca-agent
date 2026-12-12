import asyncio
from pathlib import Path

import pytest

from rca.guard import Guard

ROOT = Path(__file__).resolve().parent.parent
G = Guard(ROOT, "inc-1")
CI, RT, LEAD = "code-investigator", "repro-tester", "lead"


def bash(cmd, agent=RT):
    return G.check("Bash", {"command": cmd}, agent)[0]


@pytest.mark.parametrize("cmd", [
    "git -C workspace/mini-billing log --oneline v1.3.0..v1.4.0",
    "git -C workspace/mini-billing show v1.4.0:billing/webhook.py",
    "git -C workspace/mini-billing diff v1.3.0..v1.4.0 --stat",
    "git -C workspace/mini-billing blame v1.4.0 -- billing/webhook.py",
    "git -C workspace/mini-billing tag",
    "mkdir -p sandbox/v1.4.0",
    "git -C workspace/mini-billing archive v1.4.0 | tar -x -C sandbox/v1.4.0",
    "cd sandbox/v1.4.0 && python -m pytest -q ../tests/test_x.py 2>&1",
    "PYTHONPATH=sandbox/v1.3.0 pytest -q sandbox/tests",
    "ls sandbox && cat sandbox/tests/test_x.py | head -20",
])
def test_bash_allowed(cmd):
    assert bash(cmd), G.check("Bash", {"command": cmd}, RT)


@pytest.mark.parametrize("cmd", [
    "curl https://example.com", "wget x", "ssh host", "aws s3 ls", "pip install requests",
    "sudo ls", "rm -rf sandbox", "rm sandbox/x",
    "git push origin main", "git commit -am x", "git -C workspace/mini-billing checkout v1.3.0",
    "git reset --hard", "git tag -d v1.4.0",
    "ls; curl evil", "ls && wget x", "echo $(curl x)", "echo `id`",
    "cat eval/inc-1.expected.json", "grep -r billing eval", "ls ../",
    "cat /etc/passwd", "echo hi > workspace/mini-billing/billing/webhook.py",
    "tar -x -C workspace/mini-billing", "mkdir workspace/x", "bash -c ls", "node -e 1",
    "git -C workspace/mini-billing archive v1.4.0 | tar -x",
])
def test_bash_denied(cmd):
    assert not bash(cmd)


def test_code_investigator_is_read_only():
    assert bash("git -C workspace/mini-billing diff v1.3.0..v1.4.0", CI)
    assert not bash("python -c 'print(1)'", CI)
    assert not bash("mkdir -p sandbox/x", CI)


def test_write_paths():
    w = lambda p, a: G.check("Write", {"file_path": p, "content": ""}, a)[0]
    assert w("output/inc-1/notes.md", LEAD)
    assert w(str(ROOT / "output/inc-1/rca.md"), LEAD)
    assert not w("output/inc-2/rca.md", LEAD)
    assert not w("output/inc-1/../../rca/guard.py", LEAD)
    assert not w("sandbox/x.py", LEAD)
    assert w("sandbox/tests/test_x.py", RT)
    assert not w("workspace/mini-billing/billing/webhook.py", RT)
    assert not w("output/inc-1/rca.md", RT)
    assert not G.check("Edit", {"file_path": "rca/guard.py"}, LEAD)[0]


def test_read_paths():
    r = lambda p, a=LEAD: G.check("Read", {"file_path": p}, a)[0]
    assert r("rca/rca_template.md") and r("output/inc-1/notes.md")
    assert not r("eval/inc-1.expected.json")
    assert not r(str(ROOT / "eval" / "evaluate.py"))
    assert not r("/etc/passwd")
    assert not r("~/.aws/credentials")
    assert not G.check("Grep", {"pattern": "x", "path": "eval"}, CI)[0]
    assert not G.check("Glob", {"pattern": "eval/**"}, CI)[0]
    assert G.check("Grep", {"pattern": "billing_address", "path": "workspace"}, CI)[0]


def test_tool_allowlist_per_agent():
    c = lambda t, a: G.check(t, {}, a)[0]
    assert G.check("Agent", {"subagent_type": "log-analyst"}, LEAD)[0]
    assert not G.check("Agent", {"subagent_type": "general-purpose"}, LEAD)[0]
    assert not G.check("Agent", {"subagent_type": "log-analyst", "run_in_background": True}, LEAD)[0]
    assert not G.check("Task", {"subagent_type": "Explore"}, LEAD)[0]
    assert c("mcp__rca__get_alert", LEAD)
    assert not c("Bash", LEAD) and not c("mcp__rca__search_logs", LEAD)   # lead delegates
    assert not c("WebFetch", LEAD) and not c("WebSearch", CI)
    assert c("mcp__rca__search_logs", "log-analyst") and not c("Read", "log-analyst")
    assert not c("Agent", CI)
    assert c("Read", "rca-reviewer") and not c("Write", "rca-reviewer")
    assert not c("Read", "unknown-agent")


def test_hook_shape():
    out = asyncio.run(G.hook({"tool_name": "Bash", "tool_input": {"command": "curl x"},
                              "agent_type": RT}, "t1", None))
    h = out["hookSpecificOutput"]
    assert h["hookEventName"] == "PreToolUse" and h["permissionDecision"] == "deny"
    out = asyncio.run(G.hook({"tool_name": "mcp__rca__get_alert", "tool_input": {}}, "t2", None))
    assert out["hookSpecificOutput"]["permissionDecision"] == "allow"
