"""Measure language-understanding accuracy on labelled caller utterances.

    python -m scripts.eval_nlu                                   # rules only (offline, free)
    python -m scripts.eval_nlu --provider all                    # rules vs Claude vs hybrid
    python -m scripts.eval_nlu --cases evals/real_calls.jsonl    # labelled real calls

Each line of a cases file:
    {"text": "...", "expecting": "time"|null, "active_intent": "book"|null, "today": "YYYY-MM-DD",
     "expect": {"intent": "book", "party_size": 4, "date": "2026-11-13", "time": "19:00", ...}}

Only the fields listed under "expect" are checked. Special keys: "intent_not" (intent must differ),
and a value of null (field must be empty). A case passes when every listed field is right.
Claude needs RCP_ANTHROPIC_API_KEY (or ANTHROPIC_API_KEY) and makes one API call per case.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

from app.modules.voice.nlu import (
    NLU,
    AnthropicNLU,
    HybridNLU,
    NLUContext,
    NLUResult,
    RuleBasedNLU,
)


def _value(r: NLUResult, field: str) -> Any:
    v = getattr(r, field)
    if field in ("time", "new_time") and v is not None:
        return (
            f"{v.hour:02d}:{v.minute:02d}"
            if not v.ambiguous
            else {f"{v.hour:02d}:{v.minute:02d}", f"{(v.hour % 12) + 12:02d}:{v.minute:02d}"}
        )
    if field in ("date", "new_date") and v is not None:
        return v.isoformat()
    return v


def check(r: NLUResult, expect: dict[str, Any]) -> list[str]:
    errors = []
    for field, want in expect.items():
        if field == "intent_not":
            if r.intent == want:
                errors.append(f"intent should not be {want}")
            continue
        got = _value(r, field)
        ok = (want in got) if isinstance(got, set) else (got == want)
        if not ok:
            errors.append(f"{field}: expected {want!r}, got {got!r}")
    return errors


def run(nlu: NLU, cases: list[dict[str, Any]]) -> dict[str, Any]:
    passed, fields_ok, fields_total, latencies, failures, llm_calls = 0, 0, 0, [], [], 0
    intent_ok = intent_total = 0
    for c in cases:
        ctx = NLUContext(
            today=date.fromisoformat(c.get("today") or date.today().isoformat()),
            expecting=c.get("expecting"),
            active_intent=c.get("active_intent"),
        )
        t0 = time.perf_counter()
        r = nlu.parse(c["text"], ctx)
        latencies.append((time.perf_counter() - t0) * 1000)
        if getattr(nlu, "last_source", "rule_based") != "rule_based":
            llm_calls += 1
        errs = check(r, c["expect"])
        n = len(c["expect"])
        fields_total += n
        fields_ok += n - len(errs)
        if "intent" in c["expect"]:
            intent_total += 1
            intent_ok += r.intent == c["expect"]["intent"]
        if errs:
            failures.append({"text": c["text"], "expecting": c.get("expecting"), "errors": errs})
        else:
            passed += 1
    lat = sorted(latencies)
    return {
        "cases": len(cases),
        "passed": passed,
        "case_accuracy": round(passed / len(cases), 3),
        "intent_accuracy": round(intent_ok / intent_total, 3) if intent_total else None,
        "field_accuracy": round(fields_ok / fields_total, 3),
        "p50_ms": round(statistics.median(lat), 1),
        "p95_ms": round(lat[max(0, int(len(lat) * 0.95) - 1)], 1),
        "llm_calls": llm_calls,
        "failures": failures,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cases", default="evals/nlu_cases.jsonl")
    ap.add_argument("--provider", choices=["rule_based", "anthropic", "hybrid", "all"], default="rule_based")
    ap.add_argument("--out", help="write the full JSON report here")
    args = ap.parse_args()
    cases = [json.loads(line) for line in Path(args.cases).read_text().splitlines() if line.strip()]
    cases = [c for c in cases if c.get("expect")]  # unlabelled exports are skipped
    if not cases:
        print("No labelled cases.", file=sys.stderr)
        return 1
    providers: dict[str, Any] = {"rule_based": RuleBasedNLU}
    if args.provider in ("anthropic", "all"):
        providers["anthropic"] = AnthropicNLU
    if args.provider in ("hybrid", "all"):
        providers["hybrid"] = HybridNLU
    if args.provider not in ("all", "rule_based"):
        providers.pop("rule_based")
    report = {name: run(factory(), cases) for name, factory in providers.items()}

    print(f"\n{len(cases)} labelled utterances from {args.cases}\n")
    print(
        f"{'provider':<12} {'cases ok':>9} {'intent':>8} {'fields':>8} {'p50 ms':>8} {'p95 ms':>8} {'LLM calls':>10}"
    )
    for name, r in report.items():
        print(
            f"{name:<12} {r['case_accuracy']:>9.1%} {r['intent_accuracy'] or 0:>8.1%} {r['field_accuracy']:>8.1%} "
            f"{r['p50_ms']:>8} {r['p95_ms']:>8} {r['llm_calls']:>10}"
        )
    for name, r in report.items():
        if r["failures"]:
            print(f"\n{name}: {len(r['failures'])} failing case(s)")
            for f in r["failures"]:
                print(f"  - {f['text']!r} (waiting for {f['expecting']}): {'; '.join(f['errors'])}")
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2))
        print(f"\nFull report: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
