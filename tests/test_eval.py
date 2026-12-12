import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval"))
from evaluate import score  # noqa: E402

EXP = json.loads((ROOT / "eval" / "inc-1.expected.json").read_text())
SECTIONS = ("Summary", "Impact", "Timeline", "Detection", "Trigger vs root cause", "Root cause",
            "Contributing factors", "Hypotheses considered", "What went well / badly",
            "Action items", "Confidence and open questions")
GOOD = "\n".join(f"## {s}\nx" for s in SECTIONS) + f"""
Root cause: billing/webhook.py:{EXP['root_cause_line']} in v1.4.0 reads
customer["billing_address"]["country"] with no null check.
| H2 | new_tax_engine flag | ... | errors in both cohorts | rejected | counts |
Mitigation: roll back to v1.3.0.
"""


def test_perfect_score():
    assert all(ok for _, ok, _ in score(GOOD, EXP))


def test_wrong_answer_scores_low():
    bad = "## Summary\nThe new_tax_engine flag caused it. Turn the flag off."
    assert sum(ok for _, ok, _ in score(bad, EXP)) == 0
