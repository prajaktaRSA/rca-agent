"""Subagent definitions. Prompts live in rca/prompts/*.md."""
from __future__ import annotations

from pathlib import Path

from claude_agent_sdk import AgentDefinition

from rca.guard import AGENT_TOOLS
from rca.tools import SERVER

PROMPTS = Path(__file__).parent / "prompts"
SUBAGENT_MAX_TURNS = 12
# "inherit": model aliases may resolve to models not enabled on Bedrock.
MODEL = "inherit"


def load_prompt(name: str, **vars: str) -> str:
    text = (PROMPTS / f"{name}.md").read_text()
    for k, v in vars.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def build_agents(**vars: str) -> dict[str, AgentDefinition]:
    spec = {
        "log-analyst": ("log_analyst",
                        "Searches incident logs and metrics. Give it a question and a time window; "
                        "returns a short fixed-format report: earliest error, top exceptions, "
                        "affected cohorts, one sample stack trace."),
        "code-investigator": ("code_investigator",
                              "Reads the service git repo at release tags (read-only). Give it a "
                              "stack trace plus the good and bad release tags; returns suspect "
                              "file:line, introducing commit, and what else changed in the diff."),
        "repro-tester": ("repro_tester",
                         "Reproduces a hypothesis in sandbox/ with a minimal pytest against the bad "
                         "and the last-good release. Give it the hypothesis, prediction and tags."),
        "rca-reviewer": ("reviewer",
                         "Independent reviewer. Give it the rca.md and notes.md paths; returns "
                         "proven / unproven / wrong claims and missing template sections."),
    }
    agents = {}
    for name, (prompt_file, desc) in spec.items():
        tools = sorted(AGENT_TOOLS[name])
        uses_mcp = any(t.startswith(f"mcp__{SERVER}__") for t in tools)
        agents[name] = AgentDefinition(
            description=desc,
            prompt=load_prompt(prompt_file, **vars),
            tools=tools,
            model=MODEL,
            maxTurns=SUBAGENT_MAX_TURNS,
            mcpServers=[SERVER] if uses_mcp else None,
        )
    return agents
