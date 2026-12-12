"""rca-agent entry point.

    python -m rca.main --incident inc-1
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DELEGATION_TOOLS = {"Agent", "Task"}  # "Task" in CLI versions before 2.1.63


def short(obj, n: int = 110) -> str:
    if isinstance(obj, dict):
        if "subagent_type" in obj:
            obj = f"{obj['subagent_type']}: {obj.get('description') or obj.get('prompt', '')}"
        elif "command" in obj:
            obj = obj["command"]
        elif "file_path" in obj:
            obj = obj["file_path"]
        else:
            obj = json.dumps(obj, separators=(",", ":"))
    s = " ".join(str(obj).split())
    return s if len(s) <= n else s[: n - 1] + "…"


class Trace:
    def __init__(self, path: Path):
        self.path = path
        self.f = open(path, "w")
        self.t0 = time.time()

    def __call__(self, rec: dict) -> None:
        rec = {"t": round(time.time() - self.t0, 2), **rec}
        self.f.write(json.dumps(rec, default=str) + "\n")
        self.f.flush()


def parse_final(text: str) -> dict:
    out = {}
    for key in ("VERDICT", "ROOT_CAUSE", "CONFIDENCE", "MITIGATION"):
        m = re.search(rf"^\s*\**{key}\**\s*:\s*(.+)$", text or "", re.M)
        out[key] = m.group(1).strip() if m else "(not reported)"
    return out


def build_options(incident: str, max_turns: int, budget: float, trace: Trace):
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher

    from rca.agents import build_agents, load_prompt
    from rca.guard import AGENT_TOOLS, Guard
    from rca.tools import SERVER, build_server

    out_dir = f"output/{incident}"
    vars = {"INCIDENT": incident, "OUTPUT_DIR": out_dir, "TEMPLATE": "rca/rca_template.md"}
    guard = Guard(ROOT, incident, log=trace)
    every_tool = sorted(set().union(*AGENT_TOOLS.values()))
    env = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    return ClaudeAgentOptions(
        system_prompt=load_prompt("lead", **vars),
        agents=build_agents(**vars),
        mcp_servers={SERVER: build_server(ROOT / "incidents" / incident)},
        # Per-agent tool restriction is enforced by the guard hook (and by
        # AgentDefinition.tools for subagents), so the base tool set is left default.
        allowed_tools=every_tool,
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[guard.hook])]},
        setting_sources=[],      # never load CLAUDE.md / user or project settings
        max_turns=max_turns,
        max_budget_usd=budget,
        cwd=str(ROOT),
        env=env,
        model=os.environ.get("ANTHROPIC_MODEL") or None,
    )


async def run(incident: str, max_turns: int, budget: float) -> int:
    from claude_agent_sdk import query

    os.environ["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    out = ROOT / "output" / incident
    out.mkdir(parents=True, exist_ok=True)
    (ROOT / "sandbox").mkdir(exist_ok=True)
    trace = Trace(out / "trace.jsonl")
    options = build_options(incident, max_turns, budget, trace)

    agent_of: dict[str, str] = {}   # Agent tool_use id -> subagent name
    tool_names: dict[str, str] = {}
    prompt = (f"Investigate incident {incident}. Follow your method, keep output/{incident}/notes.md "
              f"up to date, and write the final RCA to output/{incident}/rca.md.")
    print(f"▶ rca-agent  incident={incident}  max_turns={max_turns}  budget=${budget:.2f}\n")
    trace({"event": "start", "incident": incident, "prompt": prompt})
    results: list = []
    try:
        await _stream(query(prompt=prompt, options=options), agent_of, tool_names, trace,
                      lambda r: results.append(r))
    except Exception as e:  # model access, auth, CLI exit: report cleanly
        trace({"event": "error", "error": repr(e)})
        msg = str(e).split("(exit code")[0].strip()
        print(f"\n✗ run failed: {type(e).__name__}: {msg[:400]}")
        if "not available" in msg or "Legacy" in msg or "denied" in msg.lower():
            print("  hint: run `make smoke`; set ANTHROPIC_MODEL to a model id it reports as working.")
    result = results[-1] if results else None
    _summary(out, result)
    rca_path = out / "rca.md"
    return 0 if result and not result.is_error and rca_path.exists() else 1


async def _stream(messages, agent_of, tool_names, trace, on_result) -> None:
    from claude_agent_sdk import (AssistantMessage, ResultMessage, SystemMessage, TextBlock,
                                  ToolResultBlock, ToolUseBlock, UserMessage)

    async for msg in messages:
        who = agent_of.get(getattr(msg, "parent_tool_use_id", None) or "", "lead")
        pad = "    " if who != "lead" else ""
        if isinstance(msg, SystemMessage) and msg.subtype == "init":
            trace({"event": "init", "data": msg.data})
            print(f"  model={msg.data.get('model')}  tools={len(msg.data.get('tools', []))}  "
                  f"agents={msg.data.get('agents')}")
        elif isinstance(msg, AssistantMessage):
            for b in msg.content:
                if isinstance(b, ToolUseBlock):
                    tool_names[b.id] = b.name
                    trace({"event": "tool_use", "agent": who, "tool": b.name, "id": b.id,
                           "input": b.input})
                    if b.name in DELEGATION_TOOLS:
                        sub = b.input.get("subagent_type", "?")
                        agent_of[b.id] = sub
                        print(f"{pad}[{who}] ⇢ delegate to {sub}: {short(b.input.get('description') or b.input.get('prompt'))}")
                    else:
                        name = b.name.replace("mcp__rca__", "")
                        print(f"{pad}[{who}] {name} {short(b.input)}")
                elif isinstance(b, TextBlock) and b.text.strip():
                    trace({"event": "text", "agent": who, "text": b.text})
                    if who == "lead":
                        print(f"[lead] 💬 {short(b.text, 160)}")
        elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
            for b in msg.content:
                if isinstance(b, ToolResultBlock):
                    content = b.content if isinstance(b.content, str) else json.dumps(b.content, default=str)
                    trace({"event": "tool_result", "agent": who, "id": b.tool_use_id,
                           "tool": tool_names.get(b.tool_use_id), "is_error": b.is_error,
                           "content": content[:4000]})
                    if b.is_error:
                        print(f"{pad}[{who}]   ✗ {short(content, 140)}")
                    elif tool_names.get(b.tool_use_id) in DELEGATION_TOOLS:
                        print(f"[lead] ⇠ {agent_of.get(b.tool_use_id, '?')} reported back")
        elif isinstance(msg, ResultMessage):
            on_result(msg)
            trace({"event": "result", "subtype": msg.subtype, "cost_usd": msg.total_cost_usd,
                   "turns": msg.num_turns, "duration_ms": msg.duration_ms, "result": msg.result,
                   "errors": msg.errors, "permission_denials": msg.permission_denials})



def _summary(out: Path, result) -> None:
    rca_path = out / "rca.md"
    final = parse_final(result.result if result else "")
    print("\n" + "=" * 72)
    print(f"status:     {result.subtype if result else 'no result'}")
    print(f"verdict:    {final['VERDICT']}")
    print(f"root cause: {final['ROOT_CAUSE']}")
    print(f"confidence: {final['CONFIDENCE']}")
    print(f"mitigation: {final['MITIGATION']}")
    if result:
        cost = f"${result.total_cost_usd:.2f}" if result.total_cost_usd is not None else "n/a"
        note = "  (Claude-price estimate; real gateway cost is far lower)" if os.environ.get("ANTHROPIC_BASE_URL") else ""
        print(f"cost:       {cost}   turns: {result.num_turns}   duration: {result.duration_ms / 1000:.0f}s{note}")
    print(f"files:      {out}/notes.md  {rca_path}  {out}/trace.jsonl")
    print(f"rca.md:     {'written' if rca_path.exists() else 'MISSING'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rca.main",
                                 description="Investigate a recorded incident and write an RCA.")
    ap.add_argument("--incident", required=True, help="incident id under incidents/, e.g. inc-1")
    ap.add_argument("--max-turns", type=int, default=40, help="lead agent turn cap (default 40)")
    ap.add_argument("--budget", type=float, default=3.0, help="USD budget cap (default 3.0)")
    args = ap.parse_args(argv)

    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.incident):
        ap.error("invalid incident id")
    if not (ROOT / "incidents" / args.incident / "alert.json").exists():
        ap.error(f"no such incident: incidents/{args.incident}/alert.json")
    if not (ROOT / "workspace" / "mini-billing" / ".git").exists():
        ap.error("workspace/mini-billing missing: run `make setup` (scripts/build_target_repo.py)")
    return asyncio.run(run(args.incident, args.max_turns, args.budget))


if __name__ == "__main__":
    sys.exit(main())
