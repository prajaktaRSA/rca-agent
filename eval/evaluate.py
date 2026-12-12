#!/usr/bin/env python3
"""Score output/<id>/rca.md against eval/<id>.expected.json (out of 5).

    python eval/evaluate.py --incident inc-1
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECTIONS = ["Summary", "Impact", "Timeline", "Detection", "Trigger vs root cause", "Root cause",
            "Contributing factors", "Hypotheses considered", "What went well",
            "Action items", "Confidence"]
NULL_CHECK = re.compile(
    r"(null|none|missing|absent|nil)[\s\-]*(check|guard|handling|validation)"
    r"|without (a |any )?(null|none|presence|existence)?\s*(check|guard)"
    r"|no (null|none|presence|existence|key)[\s\-]*(check|guard)"
    r"|unguarded|does not (check|handle)|doesn't (check|handle)", re.I)


def score(rca: str, exp: dict) -> list[tuple[str, bool, str]]:
    low = rca.lower()
    fname = exp["root_cause_file"].lower()
    line = str(exp["root_cause_line"])
    file_ok = fname in low or Path(fname).name in low
    line_ok = re.search(rf"{re.escape(Path(fname).name)}[:#\s]*(line\s*)?{line}\b", low) is not None \
        or re.search(rf"\bline\s*{line}\b", low) is not None
    rel_ok = exp["bad_release"].lower() in low or exp["bad_release"].lstrip("v") in low
    checks = [("correct file:line + release", file_ok and line_ok and rel_ok,
               f"file={file_ok} line={line_ok} release={rel_ok}")]

    nc = bool(NULL_CHECK.search(rca)) and "billing_address" in low
    checks.append(("root cause = missing null check", nc,
                   "mentions billing_address + missing null/presence check" if nc else "not found"))

    decoy = exp["rejected_decoy"].lower()
    rejected = any(decoy in l and re.search(r"reject|ruled out|not the cause|disproven|refuted", l)
                   for l in low.splitlines())
    checks.append((f"decoy {exp['rejected_decoy']} rejected", rejected,
                   "found on a line with 'rejected'" if rejected else "not found"))

    rb = re.search(r"roll(ed|ing)?[\s\-]?back|revert", low) is not None
    checks.append(("rollback as mitigation", rb, "found" if rb else "not found"))

    heads = [h.strip().lower() for h in re.findall(r"^#{1,4}\s*(.+)$", rca, re.M)]
    missing = [s for s in SECTIONS if not any(s.lower() in h for h in heads)]
    checks.append(("all template sections present", not missing,
                   "ok" if not missing else "missing: " + ", ".join(missing)))
    return checks


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--incident", required=True)
    a = ap.parse_args()
    exp = json.loads((ROOT / "eval" / f"{a.incident}.expected.json").read_text())
    path = ROOT / "output" / a.incident / "rca.md"
    if not path.exists():
        print(f"FAIL: {path} not found (run the agent first)")
        return 1
    checks = score(path.read_text(), exp)
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
    total = sum(ok for _, ok, _ in checks)
    print(f"\nscore: {total}/{len(checks)}")
    return 0 if total == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
