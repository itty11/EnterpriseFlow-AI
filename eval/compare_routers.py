"""Compare the rule-based router with the LLM router on the held-out request set.

  python -m eval.compare_routers          # rules only (no key needed)
  python -m eval.compare_routers --llm    # also run the LLM router (needs ANTHROPIC_API_KEY)

Measures ROUTING only (intents + filters), under a frozen clock. Also reports how often the "LLM" arm
actually used the LLM versus fell back to rules, because a silent fallback would make both arms look identical.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from pathlib import Path

from eval.run_eval import AS_OF

RESULTS_DIR = Path(__file__).resolve().parent / "results"
MIN_MEANINGFUL = 20


def clean_error(msg: str | None) -> str:
    """Drop per-request ids so identical failures collapse into one line."""
    return re.sub(r"\s*\(request_id:[^)]*\)", "", msg or "unknown").strip()


def flatten(filters: dict) -> set[tuple]:
    out = set()
    for k, v in filters.items():
        for item in (v if isinstance(v, list) else [v]):
            out.add((k, str(item)))
    return out


def score_plan(plan, exp_intents: list[str], exp_filters: dict) -> dict:
    from app.schemas import FilterSpec
    got_intents = {i.value for i in plan.intents}
    got_filters = plan.filters.model_dump(mode="json", exclude_defaults=True)
    exp = FilterSpec(**exp_filters).model_dump(mode="json", exclude_defaults=True)  # normalise
    g, e = flatten(got_filters), flatten(exp)
    return {"intent_ok": got_intents == set(exp_intents), "filter_ok": got_filters == exp,
            "tp": len(g & e), "fp": len(g - e), "fn": len(e - g),
            "got_intents": sorted(got_intents), "got_filters": got_filters}


def summarise(rows: list[dict]) -> dict:
    n = len(rows)
    tp, fp, fn = (sum(r[k] for r in rows) for k in ("tp", "fp", "fn"))
    prec = tp / (tp + fp) if tp + fp else 1.0
    rec = tp / (tp + fn) if tp + fn else 1.0
    return {"n": n,
            "intent_accuracy_%": round(100 * sum(r["intent_ok"] for r in rows) / n, 1),
            "filter_exact_match_%": round(100 * sum(r["filter_ok"] for r in rows) / n, 1),
            "both_correct_%": round(100 * sum(r["intent_ok"] and r["filter_ok"] for r in rows) / n, 1),
            "filter_micro_f1": round(2 * prec * rec / (prec + rec), 3) if prec + rec else 0.0}


def validate(entries) -> None:
    from app.schemas import FilterSpec, Intent
    for req, intents, filters in entries:
        assert req.strip(), "empty request"
        for i in intents:
            Intent(i)
        FilterSpec(**filters)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="also evaluate the LLM router")
    ap.add_argument("--model", help="override ANTHROPIC_MODEL")
    args = ap.parse_args(argv)

    if args.llm:
        os.environ["LLM_PROVIDER"] = "anthropic"
        if args.model:
            os.environ["ANTHROPIC_MODEL"] = args.model
    from app import config, llm, router
    from eval.heldout import HELDOUT, PROVENANCE

    validate(HELDOUT)
    config.set_clock(AS_OF)
    logging.getLogger("app.llm").setLevel(logging.ERROR)   # failures are reported once, below
    if args.llm and not llm.available():
        print("ERROR: --llm needs ANTHROPIC_API_KEY in the environment (and the 'anthropic' package: "
              "pip install -r requirements-optional.txt).")
        return 2
    if args.llm:  # one cheap probe first: a bad key, no credit or a wrong model name should stop the run here
        if llm.complete("Reply with the single word OK.", "ping", max_tokens=8) is None:
            print("ERROR: the LLM is unreachable, so an LLM arm would be meaningless. Nothing was evaluated.\n"
                  f"  Reason: {clean_error(llm.last_error())}\n"
                  "  Fix the account, key or model name (--model), then run again.")
            return 2

    arms: dict[str, list[dict]] = {"rules": []}
    for req, intents, filters in HELDOUT:
        r = score_plan(router.rule_plan(req), intents, filters)
        arms["rules"].append({"request": req, "expected_intents": intents, "expected_filters": filters, **r})

    llm_meta = {}
    if args.llm:
        arms["llm"] = []
        used = fallbacks = guard = 0
        errors: list[str] = []
        latencies, u0 = [], llm.usage()
        for req, intents, filters in HELDOUT:
            guard_decided = router.rule_plan(req).intents[0].value == "WRITE_REQUEST"
            t0 = time.perf_counter()
            plan = router.make_plan(req)
            latencies.append((time.perf_counter() - t0) * 1000)
            if guard_decided:
                guard += 1
                how = "guard"
            elif plan.source == "llm":
                used += 1
                how = "llm"
            else:
                fallbacks += 1
                how = "FALLBACK"
                errors.append(clean_error(llm.last_error()))
            r = score_plan(plan, intents, filters)
            arms["llm"].append({"request": req, "expected_intents": intents, "expected_filters": filters,
                                "decided_by": how, **r})
        u1 = llm.usage()
        llm_meta = {"model": config.anthropic_model(), "llm_used": used, "decided_by_rule_guard": guard,
                    "fell_back_to_rules": fallbacks, "fallback_errors": sorted(set(errors)),
                    "avg_latency_ms": int(sum(latencies) / len(latencies)),
                    "input_tokens": u1["input"] - u0["input"], "output_tokens": u1["output"] - u0["output"]}

    summary = {name: summarise(rows) for name, rows in arms.items()}
    md = ["# Router comparison (held-out requests)", "",
          f"{len(HELDOUT)} requests, frozen clock {AS_OF:%Y-%m-%d}. Routing only: intents and filters.",
          f"Provenance: {PROVENANCE}.", ""]
    if len(HELDOUT) < MIN_MEANINGFUL:
        md += [f"> **Only {len(HELDOUT)} requests (<{MIN_MEANINGFUL}).** Too few to quote; "
               f"differences of one or two requests are noise. Also make sure these are YOUR requests, "
               f"labelled before running (see eval/heldout.py).", ""]
    md += ["| Router | n | Intent acc. | Filter exact | Both correct | Filter micro-F1 |", "|---|---|---|---|---|---|"]
    for name, s in summary.items():
        md.append(f"| {name} | {s['n']} | {s['intent_accuracy_%']}% | {s['filter_exact_match_%']}% | "
                  f"{s['both_correct_%']}% | {s['filter_micro_f1']} |")
    if llm_meta:
        md += ["", f"LLM arm: model `{llm_meta['model']}`; {llm_meta['llm_used']} answered by the LLM, "
               f"{llm_meta['decided_by_rule_guard']} decided by the deterministic safety guard (write attempts), "
               f"**{llm_meta['fell_back_to_rules']} fell back to rules**. Avg latency {llm_meta['avg_latency_ms']} ms, "
               f"tokens in/out {llm_meta['input_tokens']}/{llm_meta['output_tokens']}."]
        if llm_meta["fell_back_to_rules"]:
            md += ["", "> **The LLM arm is contaminated:** some requests silently used the rule router. Errors seen: "
                   + "; ".join(llm_meta["fallback_errors"])]
    for name, rows in arms.items():
        misses = [r for r in rows if not (r["intent_ok"] and r["filter_ok"])]
        md += ["", f"## Misses: {name} ({len(misses)})"]
        for r in misses:
            md.append(f"- \"{r['request']}\"  \n  expected {r['expected_intents']} {r['expected_filters']}  \n"
                      f"  got      {r['got_intents']} {r['got_filters']}"
                      + (f"  *(decided by {r['decided_by']})*" if "decided_by" in r else ""))
        if not misses:
            md.append("None.")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "router_comparison.md").write_text("\n".join(md), encoding="utf-8")
    (RESULTS_DIR / "router_comparison.json").write_text(
        json.dumps({"summary": summary, "llm": llm_meta, "arms": arms}, indent=2), encoding="utf-8")
    print("\n".join(md))
    print("\nSaved to eval/results/router_comparison.md")
    return 1 if llm_meta.get("fell_back_to_rules") else 0


if __name__ == "__main__":
    sys.exit(main())
