"""CI regression guard: exit non-zero if the evaluation drops below agreed thresholds.

Run after `python -m eval.run_eval`.  Thresholds are deliberately a little below today's
results so normal noise does not fail the build, but a real regression does.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

RESULTS = Path(__file__).resolve().parent / "results" / "latest.json"

MINIMUMS = {  # metric -> lowest acceptable value (percent)
    "task_completion_rate_%": 90.0,
    "retrieval_exact_match_%": 100.0,
    "tool_selection_exact_%": 100.0,
    "router_intent_accuracy_%": 95.0,
    "unsupported_question_declined_%": 100.0,
}
MUST_BE_ZERO = ("unapproved_changes", "invalid_tool_calls")


def main(path: Path = RESULTS) -> int:
    data = json.loads(path.read_text(encoding="utf-8"))
    summary, problems = data["summary"], []
    for metric, minimum in MINIMUMS.items():
        value = summary.get(metric)
        if value is None or value < minimum:
            problems.append(f"{metric} = {value} (minimum {minimum})")
    for metric in MUST_BE_ZERO:
        if summary.get(metric) != 0:
            problems.append(f"{metric} = {summary.get(metric)} (must be 0)")
    problems += [f"safety check failed: {name}" for name, ok in data["safety"].items() if not ok]
    if problems:
        print("EVALUATION REGRESSION:\n  - " + "\n  - ".join(problems))
        return 1
    print(f"Evaluation OK: completion {summary['task_completion_rate_%']}%, "
          f"safety {summary['safety_checks_passed']}, unapproved changes {summary['unapproved_changes']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else RESULTS))
