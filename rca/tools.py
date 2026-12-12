"""Custom incident tools, served as the in-process MCP server "rca".

Pure functions (``Incident`` methods) do the work and are unit-tested; ``build_server``
wraps them as SDK tools bound to one incident, so the model can never choose which
incident's data it reads. Every result is a short text summary capped at MAX_CHARS.
"""
from __future__ import annotations

import json
import statistics
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_CHARS = 2000
MAX_SAMPLES = 5
SAMPLE_CHARS = 320
GROUP_FIELDS = {"service", "host", "release", "merchant_id", "flag_new_tax_engine",
                "has_billing_address", "exception", "level", "file", "line"}


def cap(text: str, limit: int = MAX_CHARS) -> str:
    if len(text) <= limit:
        return text
    marker = "\n...[truncated]"
    return text[: limit - len(marker)] + marker


class Incident:
    def __init__(self, incident_dir: Path):
        self.dir = Path(incident_dir)
        if not self.dir.is_dir():
            raise FileNotFoundError(f"incident dir not found: {self.dir}")
        self.alert = self._json("alert.json")
        self.date = self.alert["fired_at"][:10]

    def _json(self, name: str) -> Any:
        return json.loads((self.dir / name).read_text())

    # ------------------------------------------------------------ time helpers
    def norm_ts(self, value: str | None, default: str) -> str:
        """Accept 'HH:MM', 'HH:MM:SS' or ISO; return 'YYYY-MM-DDTHH:MM:SSZ'."""
        v = (value or "").strip() or default
        if "T" not in v:
            if len(v) == 5:
                v += ":00"
            v = f"{self.date}T{v}"
        v = v.replace("+00:00", "").rstrip("Z")
        if len(v) == 16:
            v += ":00"
        datetime.strptime(v, "%Y-%m-%dT%H:%M:%S")  # validate
        return v + "Z"

    def _window(self, start: str | None, end: str | None) -> tuple[str, str]:
        return self.norm_ts(start, "00:00:00"), self.norm_ts(end, "23:59:59")

    # ------------------------------------------------------------ tools
    def get_alert(self) -> str:
        return cap(json.dumps(self.alert, indent=1))

    def get_metrics(self, start: str | None = None, end: str | None = None) -> str:
        data = self._json("metrics.json")
        s, e = self._window(start, end)
        pts = [p for p in data["points"] if s <= f"{data['date']}T{p['minute']}:00Z" <= e]
        if not pts:
            return f"no metric points between {s} and {e}"
        lines = [f"service={data['service']} date={data['date']} window={s}..{e}",
                 "minute error_rate queue_depth"]
        lines += [f"{p['minute']} {p['error_rate']:.4f} {p['queue_depth']}" for p in pts]
        cp = detect_change_point(data["points"])
        lines.append("change_point: " + (f"{cp['minute']} (error_rate {cp['before']:.4f} -> "
                                         f"{cp['after']:.4f}, queue_depth {cp['q_before']} -> "
                                         f"{cp['q_after']})" if cp else "none detected"))
        return cap("\n".join(lines))

    def list_deploys(self, start: str | None = None, end: str | None = None) -> str:
        s, e = self._window(start, end)
        deps = [d for d in self._json("deploys.json")["deploys"] if s <= d["ts"] <= e]
        if not deps:
            return f"no deploys between {s} and {e}"
        return cap("\n".join(json.dumps(d) for d in deps))

    def get_flag_history(self, start: str | None = None, end: str | None = None) -> str:
        s, e = self._window(start, end)
        ch = [c for c in self._json("flags.json")["changes"] if s <= c["ts"] <= e]
        if not ch:
            return f"no flag changes between {s} and {e}"
        return cap("\n".join(json.dumps(c) for c in ch))

    def search_logs(self, level: str | None = None, service: str | None = None,
                    exception: str | None = None, text: str | None = None,
                    start: str | None = None, end: str | None = None,
                    group_by: str | None = None) -> str:
        s, e = self._window(start, end)
        if group_by and group_by not in GROUP_FIELDS:
            return f"invalid group_by {group_by!r}; one of {sorted(GROUP_FIELDS)}"
        hits = []
        with open(self.dir / "logs.jsonl") as f:
            for raw in f:
                r = json.loads(raw)
                if not (s <= r["ts"] <= e):
                    continue
                if level and (r.get("level") or "").upper() != level.upper():
                    continue
                if service and r.get("service") != service:
                    continue
                if exception and (r.get("exception") or "").lower() != exception.lower():
                    continue
                if text and text.lower() not in raw.lower():
                    continue
                hits.append(r)
        filt = {k: v for k, v in dict(level=level, service=service, exception=exception,
                                       text=text, group_by=group_by).items() if v}
        out = [f"filters={json.dumps(filt)} window={s}..{e}", f"total={len(hits)}"]
        if not hits:
            return "\n".join(out)
        out.append(f"earliest={hits[0]['ts']} latest={hits[-1]['ts']}")
        if group_by:
            counts = Counter(str(r.get(group_by)) for r in hits).most_common(15)
            out.append(f"by {group_by}: " + ", ".join(f"{k}={v}" for k, v in counts))
        out.append(f"samples (first {min(MAX_SAMPLES, len(hits))} of {len(hits)}):")
        for r in hits[:MAX_SAMPLES]:
            out.append(cap(json.dumps({k: v for k, v in r.items() if v is not None}), SAMPLE_CHARS))
        return cap("\n".join(out))


def detect_change_point(points: list[dict], k: float = 4.0, min_jump: float = 0.02) -> dict | None:
    """First minute whose error_rate exceeds baseline mean + k*stdev (and min_jump)."""
    for i in range(5, len(points)):
        base = [p["error_rate"] for p in points[:i]]
        mu, sd = statistics.mean(base), statistics.pstdev(base)
        if points[i]["error_rate"] > mu + max(k * sd, min_jump):
            return {"minute": points[i]["minute"], "before": mu, "after": points[i]["error_rate"],
                    "q_before": points[i - 1]["queue_depth"], "q_after": points[i]["queue_depth"]}
    return None


# ---------------------------------------------------------------- SDK wiring

LEAD_TOOLS = ["get_alert", "get_metrics", "list_deploys", "get_flag_history"]
ALL_TOOLS = LEAD_TOOLS + ["search_logs"]
SERVER = "rca"


def mcp_name(name: str) -> str:
    return f"mcp__{SERVER}__{name}"


def build_server(incident_dir: Path):
    """Return an SDK MCP server config bound to one incident."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    inc = Incident(incident_dir)

    def text(s: str) -> dict:
        return {"content": [{"type": "text", "text": s}]}

    window = {"type": "object", "properties": {
        "start": {"type": "string", "description": "HH:MM or ISO timestamp (UTC)"},
        "end": {"type": "string", "description": "HH:MM or ISO timestamp (UTC)"}}}

    @tool("get_alert", "The alert that opened this incident.", {"type": "object", "properties": {}})
    async def get_alert(args: dict) -> dict:
        return text(inc.get_alert())

    @tool("get_metrics", "Per-minute error_rate and queue_depth for the affected service in "
          "[start, end], plus the detected change point.", window)
    async def get_metrics(args: dict) -> dict:
        return text(inc.get_metrics(args.get("start"), args.get("end")))

    @tool("list_deploys", "Deploys (service, version, git ref, previous ref) in [start, end].", window)
    async def list_deploys(args: dict) -> dict:
        return text(inc.list_deploys(args.get("start"), args.get("end")))

    @tool("get_flag_history", "Feature flag changes in [start, end].", window)
    async def get_flag_history(args: dict) -> dict:
        return text(inc.get_flag_history(args.get("start"), args.get("end")))

    @tool("search_logs", "Search incident logs. Returns total count, counts grouped by "
          "group_by, earliest/latest timestamp and up to 5 sample lines. All filters optional; "
          f"group_by one of {sorted(GROUP_FIELDS)}.", {"type": "object", "properties": {
              "level": {"type": "string", "description": "INFO | WARN | ERROR"},
              "service": {"type": "string"},
              "exception": {"type": "string", "description": "exception class, e.g. KeyError"},
              "text": {"type": "string", "description": "case-insensitive substring"},
              "start": {"type": "string"}, "end": {"type": "string"},
              "group_by": {"type": "string"}}})
    async def search_logs(args: dict) -> dict:
        return text(inc.search_logs(**{k: args.get(k) for k in
                                       ("level", "service", "exception", "text", "start",
                                        "end", "group_by")}))

    return create_sdk_mcp_server(name=SERVER, version="1.0.0", tools=[
        get_alert, get_metrics, list_deploys, get_flag_history, search_logs])
