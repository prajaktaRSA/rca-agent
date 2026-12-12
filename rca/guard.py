"""Safety guard, run as a PreToolUse hook on every tool call (lead and subagents).

``Guard.check`` is a pure function (unit-tested). ``Guard.hook`` adapts it to the SDK
hook signature and returns an explicit allow/deny decision.

Policy:
  * per-agent tool allowlist (the hook input carries ``agent_type`` inside subagents)
  * Bash: allowlisted commands only; git read-only subcommands only; no network,
    package installs, sudo, rm, command substitution or output redirection
  * Write/Edit: lead -> output/<incident>/ only, repro-tester -> sandbox/ only
  * Read/Grep/Glob: inside the project root only, never under eval/
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import Any, Callable

from rca.tools import ALL_TOOLS, LEAD_TOOLS, mcp_name

LEAD = "lead"
META_TOOLS = {"ToolSearch", "TodoWrite"}  # harmless harness tools

AGENT_TOOLS: dict[str, set[str]] = {
    LEAD: {"Agent", "Task", "Read", "Write", *(mcp_name(t) for t in LEAD_TOOLS)},
    "log-analyst": {mcp_name("search_logs"), mcp_name("get_metrics")},
    "code-investigator": {"Read", "Grep", "Glob", "Bash"},
    "repro-tester": {"Read", "Write", "Bash"},
    "rca-reviewer": {"Read"},
}
SUBAGENTS = set(AGENT_TOOLS) - {LEAD}
assert all(t in ALL_TOOLS for t in LEAD_TOOLS)

GIT_READ = {"log", "show", "diff", "blame", "archive", "tag", "rev-parse", "ls-files"}
READ_CMDS = {"ls", "cat", "grep", "head", "tail", "wc", "cd", "pwd", "echo", "sort", "uniq"}
EXEC_CMDS = {"python", "python3", "pytest", "mkdir", "tar"}
# code-investigator is read-only: no python/pytest/tar/mkdir
BASH_CMDS = {"code-investigator": {"git"} | READ_CMDS,
             "repro-tester": {"git"} | READ_CMDS | EXEC_CMDS}
DENY_WORDS = {"curl", "wget", "ssh", "scp", "aws", "pip", "pip3", "uv", "sudo", "rm", "nc",
              "chmod", "chown", "dd", "mv", "cp", "env", "bash", "sh", "zsh", "eval", "exec"}
SEGMENT_SPLIT = re.compile(r"&&|\|\||;|\||\n")
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
SAFE_REDIRECTS = re.compile(r"\d?>&\d|[12]?>\s*/dev/null")


class Guard:
    def __init__(self, root: Path, incident: str, log: Callable[[dict], None] | None = None):
        self.root = Path(root).resolve()
        self.incident = incident
        self.output = self.root / "output" / incident
        self.sandbox = self.root / "sandbox"
        self.eval = self.root / "eval"
        self.log = log

    # ------------------------------------------------------------ paths
    def _resolve(self, p: str, cwd: Path | None = None) -> Path:
        path = Path(os.path.expanduser(p))
        if not path.is_absolute():
            path = (cwd or self.root) / path
        return path.resolve()

    @staticmethod
    def _under(path: Path, base: Path) -> bool:
        return path == base or base in path.parents

    def _readable(self, p: str) -> tuple[bool, str]:
        path = self._resolve(p)
        if not self._under(path, self.root):
            return False, f"read outside project root denied: {p}"
        if self._under(path, self.eval):
            return False, "eval/ is off limits"
        return True, ""

    def _writable(self, p: str, agent: str) -> tuple[bool, str]:
        path = self._resolve(p)
        allowed = {LEAD: [self.output], "repro-tester": [self.sandbox]}.get(agent, [])
        if any(self._under(path, b) for b in allowed):
            return True, ""
        where = " or ".join(str(b.relative_to(self.root)) + "/" for b in allowed) or "nowhere"
        return False, f"{agent} may write only under {where}; got {p}"

    # ------------------------------------------------------------ bash
    def _check_bash(self, cmd: str, agent: str) -> tuple[bool, str]:
        if "eval/" in cmd or re.search(r"(^|[\s/'\"])eval($|[\s/'\"])", cmd):
            return False, "eval/ is off limits"
        if "$(" in cmd or "`" in cmd or "<(" in cmd:
            return False, "command substitution not allowed"
        stripped = SAFE_REDIRECTS.sub(" ", cmd)
        if ">" in stripped:
            return False, "output redirection not allowed; use the Write tool"
        allowed_cmds = BASH_CMDS.get(agent, set())
        cwd = self.root
        for seg in SEGMENT_SPLIT.split(stripped):
            seg = seg.strip()
            if not seg:
                continue
            try:
                toks = shlex.split(seg)
            except ValueError:
                return False, f"cannot parse: {seg}"
            while toks and ASSIGN.match(toks[0]):
                toks = toks[1:]
            if not toks:
                continue
            prog = os.path.basename(toks[0])
            if prog in DENY_WORDS or any(t in DENY_WORDS for t in toks[:1]):
                return False, f"command {prog!r} is denied"
            if prog not in allowed_cmds:
                return False, f"command {prog!r} not allowed for {agent}"
            if prog == "git":
                ok, why = self._check_git(toks)
                if not ok:
                    return False, why
            if prog == "rm" or "-rf" in toks:
                return False, "rm -rf denied"
            for t in toks[1:]:  # no absolute or ../ paths escaping the root
                if t.startswith(("/", "~", "..")) or "/.." in t:
                    p = self._resolve(t, cwd)
                    if not self._under(p, self.root):
                        return False, f"path outside project root: {t}"
            if prog == "cd" and len(toks) > 1:
                cwd = self._resolve(toks[1], cwd)
                if not self._under(cwd, self.root):
                    return False, "cd outside project root"
            if prog in ("mkdir", "tar"):
                ok, why = self._check_write_targets(prog, toks, cwd)
                if not ok:
                    return False, why
        return True, ""

    @staticmethod
    def _check_git(toks: list[str]) -> tuple[bool, str]:
        i = 1
        while i < len(toks) and toks[i].startswith("-"):
            i += 2 if toks[i] in ("-C", "-c") else 1
        sub = toks[i] if i < len(toks) else ""
        if sub not in GIT_READ:
            return False, f"git {sub or '(none)'} not allowed (read-only: {sorted(GIT_READ)})"
        if sub == "tag" and any(t in ("-d", "-a", "-f", "--delete") for t in toks[i + 1:]):
            return False, "git tag may only list"
        if any(t.startswith("--output") for t in toks):
            return False, "git --output not allowed"
        return True, ""

    def _check_write_targets(self, prog: str, toks: list[str], cwd: Path) -> tuple[bool, str]:
        if prog == "mkdir":
            targets = [t for t in toks[1:] if not t.startswith("-")]
        else:  # tar: only extraction into sandbox via -C
            if not any("x" in t for t in toks[1:] if t.startswith("-") or t in ("x", "xf")):
                return True, ""  # listing (tar -t) is fine
            targets = [toks[j + 1] for j, t in enumerate(toks[:-1]) if t == "-C"]
            if not targets:
                return False, "tar -x must extract with -C sandbox/<dir>"
        for t in targets:
            p = self._resolve(t, cwd)
            if not (self._under(p, self.sandbox) or self._under(p, self.output)):
                return False, f"{prog} may only target sandbox/ or output/: {t}"
        return True, ""

    # ------------------------------------------------------------ main check
    def check(self, tool: str, tool_input: dict[str, Any], agent: str | None) -> tuple[bool, str]:
        agent = agent or LEAD
        if tool in META_TOOLS:
            return True, ""
        allowed = AGENT_TOOLS.get(agent)
        if allowed is None:
            return False, f"unknown agent {agent!r}"
        if tool not in allowed:
            return False, f"tool {tool} not allowed for {agent}"
        if tool in ("Agent", "Task"):
            sub = tool_input.get("subagent_type")
            if sub not in SUBAGENTS:
                return False, f"delegate only to {sorted(SUBAGENTS)}; got {sub!r}"
            if tool_input.get("run_in_background"):
                return False, ("run subagents in the foreground (omit run_in_background): "
                               "you need their report before the next step")
            return True, ""
        if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            return self._writable(tool_input.get("file_path") or tool_input.get("notebook_path", ""), agent)
        if tool == "Read":
            return self._readable(tool_input.get("file_path", ""))
        if tool in ("Grep", "Glob"):
            ok, why = self._readable(tool_input.get("path") or str(self.root))
            if not ok:
                return ok, why
            pat = str(tool_input.get("pattern", "")) + str(tool_input.get("glob", ""))
            if "eval" in pat.split("/")[0] or "/eval" in pat:
                return False, "eval/ is off limits"
            return True, ""
        if tool == "Bash":
            return self._check_bash(str(tool_input.get("command", "")), agent)
        return True, ""

    async def hook(self, input_data: dict, tool_use_id: str | None, context: Any) -> dict:
        agent = input_data.get("agent_type") or LEAD
        tool = input_data.get("tool_name", "")
        ok, why = self.check(tool, input_data.get("tool_input") or {}, agent)
        if self.log:
            self.log({"event": "guard", "agent": agent, "tool": tool, "allowed": ok,
                      "reason": why, "tool_use_id": tool_use_id})
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow" if ok else "deny",
            "permissionDecisionReason": why or "allowed by rca guard"}}
