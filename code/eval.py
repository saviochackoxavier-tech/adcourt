"""AdCourt evaluator.

Runs on the sample requests, where `sample_output.csv` gives one worked plan per
case, and checks three layers:

1. Deterministic verifiers: schema, budget conservation, eligibility, guardrail
   compliance and allocation agreement with the worked plan.
2. An LLM judge with a 1-5 rubric on evidence grounding, actionability with
   counterfactuals, and alignment with the worked plan.
3. A per-case verdict in `evaluation/evaluation.md`.

Usage:
    python code/eval.py                 # sample rows
    python code/eval.py --limit 5
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

import pandas as pd
from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agents  # noqa: E402
import tools  # noqa: E402

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]
JSON_COLUMNS = ["allocations_json", "decision_metrics_json", "creative_recommendations_json",
                "comparisons_json", "evidence_refs_json"]


class JudgeVerdict(BaseModel):
    evidence_grounding: int = Field(ge=1, le=5)
    actionability: int = Field(ge=1, le=5)
    alignment: int = Field(ge=1, le=5)
    notes: str = ""


def _ids(cell: str) -> set[tuple[str, str]]:
    try:
        return {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in json.loads(cell)}
    except Exception:
        return set()


def deterministic_checks(row: dict, expected: dict, pack: dict) -> dict:
    """Rule-based checks that must hold for any acceptable plan."""
    req = pack["request"]
    budget = float(req["budget_usd"])
    problems: list[str] = []

    missing = [c for c in COLUMNS if c not in row]
    if missing:
        problems.append(f"missing columns: {missing}")
    for col in JSON_COLUMNS:
        try:
            if not isinstance(json.loads(row[col]), list):
                problems.append(f"{col} is not a JSON array")
        except Exception as exc:
            problems.append(f"{col} is not valid JSON: {exc}")

    try:
        allocations = json.loads(row["allocations_json"])
    except Exception:
        allocations = []
    spent = sum(int(a.get("allocation_usd", 0)) for a in allocations)
    unallocated = int(float(row["unallocated_budget_usd"]))
    budget_ok = abs(spent + unallocated - budget) < 0.5
    if not budget_ok:
        problems.append(f"budget not conserved: {spent}+{unallocated} != {budget}")

    idx = {(c["ad_variant_id"], c["scope_id"]): c for c in pack["metrics"]["cohorts"]}
    eligible_ok = True
    guardrail_ok = True
    for a in allocations:
        c = idx.get((a["ad_variant_id"], a["scope"]["scope_id"]))
        if c is None or not c["eligible_scope"] or c["ad_source"] == "peer":
            eligible_ok = False
            problems.append(f"ineligible allocation {a['ad_variant_id']}/{a['scope']['scope_id']}")
            continue
        sec = c.get("secondary") or {}
        if sec.get("meets_limit") is False:
            guardrail_ok = False
            problems.append(f"guardrail breach {a['ad_variant_id']}/{a['scope']['scope_id']}")
        if c["scope_cap_usd"] is not None and a["allocation_usd"] > c["scope_cap_usd"] + 0.5:
            problems.append(f"scope cap exceeded {a['scope']['scope_id']}")

    got = _ids(row["allocations_json"])
    want = _ids(expected["allocations_json"])
    overlap = len(got & want) / len(got | want) if (got | want) else 1.0
    expected_unallocated = float(expected["unallocated_budget_usd"])
    unalloc_ok = abs(unallocated - expected_unallocated) < 0.5

    return {
        "schema_ok": not missing and all(p.startswith(("allocations", "decision", "creative", "comparisons", "evidence")) is False for p in problems),
        "budget_ok": budget_ok,
        "eligibility_ok": eligible_ok,
        "guardrail_ok": guardrail_ok,
        "allocation_exact": got == want,
        "allocation_overlap": round(overlap, 3),
        "unallocated_ok": unalloc_ok,
        "problems": problems,
    }


JUDGE_PROMPT = """You are grading one marketing budget plan against a worked reference plan.
Score each axis from 1 (bad) to 5 (excellent). Be strict and specific.

Axis A - evidence grounding: does the plan cite real records from the evidence pack (report IDs,
scope IDs, spend, outcomes, counts) and creative details rather than generic claims?
Axis B - actionability and counterfactuals: if the question asks for a creative edit, comparison or
 test, are they concrete (element to change, what stays fixed, the result that would change the plan)?
 If the question does not ask for a test or a creative change, score this axis on whether the plan
 states its evidence-based allocation logic clearly. Empty creative or comparison lists are correct
 in that case and must not lower the score.
Axis C - alignment with the worked plan: same funded ads and scopes, same unallocated reserve, and a
strategy that matches the reference reasoning.

CASE PACK (evidence):
{pack}

CANDIDATE PLAN:
{plan}

WORKED REFERENCE PLAN:
{reference}
"""


def judge(pack: dict, row: dict, expected: dict) -> JudgeVerdict:
    compact = {
        "case_id": pack["request"]["case_id"],
        "question": pack["request"]["question"],
        "objective": pack["request"]["objective"],
        "budget_usd": pack["request"]["budget_usd"],
        "secondary": {
            "metric": pack["request"]["secondary_metric"],
            "operator": pack["request"]["secondary_operator"],
            "limit": pack["request"]["secondary_limit_pct"],
        },
        "cohorts": [
            {k: c[k] for k in ("ad_variant_id", "scope_id", "region", "spend_usd", "qualifying_outcomes",
                              "cost_per_outcome", "eligible_scope")} | {"secondary_value": (c.get("secondary") or {}).get("value")}
            for c in pack["metrics"]["cohorts"][:12]
        ],
    }
    prompt = JUDGE_PROMPT.format(
        pack=json.dumps(compact, ensure_ascii=False, default=str)[:6000],
        plan=json.dumps({k: row[k] for k in COLUMNS}, ensure_ascii=False)[:8000],
        reference=json.dumps({k: expected[k] for k in COLUMNS}, ensure_ascii=False)[:8000],
    )
    try:
        verdict, _ = agents.call_model(prompt, JudgeVerdict, temperature=0.0)
        return verdict
    except Exception as exc:  # noqa: BLE001
        return JudgeVerdict(evidence_grounding=1, actionability=1, alignment=1,
                            notes=f"judge unavailable: {type(exc).__name__}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(tools.DATASET / "sample_marketing_requests.csv"))
    ap.add_argument("--expected", default=str(tools.DATASET / "sample_output.csv"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-judge", action="store_true")
    ap.add_argument("--no-media", action="store_true")
    args = ap.parse_args()

    requests = pd.read_csv(args.input)
    if args.limit:
        requests = requests.head(args.limit)
    expected_df = pd.read_csv(args.expected).fillna("")

    results = []
    for i, case_id in enumerate(requests["case_id"], 1):
        out = agents.run_case(case_id, inspect_media=not args.no_media)
        row = out["row"]
        expected = expected_df[expected_df.case_id == case_id]
        exp = expected.iloc[0].to_dict() if not expected.empty else {c: "[]" for c in COLUMNS}
        checks = deterministic_checks(row, exp, out["pack"])
        verdict = JudgeVerdict(evidence_grounding=0, actionability=0, alignment=0, notes="not judged") \
            if args.no_judge else judge(out["pack"], row, exp)
        results.append({"case_id": case_id, "checks": checks, "judge": verdict.model_dump(),
                        "violations": out["violations"], "row": row, "usage": out["usage"]})
        print(f"[{i}/{len(requests)}] {case_id} exact={checks['allocation_exact']} "
              f"overlap={checks['allocation_overlap']} judge={verdict.evidence_grounding}/"
              f"{verdict.actionability}/{verdict.alignment}", flush=True)

    n = len(results)
    def pct(key: str) -> float:
        return round(100.0 * sum(1 for r in results if r["checks"][key]) / n, 1)

    axes = {
        "evidence_grounding": round(statistics.mean(r["judge"]["evidence_grounding"] for r in results), 2),
        "actionability": round(statistics.mean(r["judge"]["actionability"] for r in results), 2),
        "alignment": round(statistics.mean(r["judge"]["alignment"] for r in results), 2),
    }
    judge_score = round(100.0 * statistics.mean(axes.values()) / 5.0, 1)
    deterministic_score = round(statistics.mean([
        pct("schema_ok"), pct("budget_ok"), pct("eligibility_ok"), pct("guardrail_ok"),
        100.0 * statistics.mean(r["checks"]["allocation_overlap"] for r in results),
    ]), 1)
    overall = round(0.45 * deterministic_score + 0.55 * judge_score, 1)

    report = {
        "cases": n,
        "model": agents.MODEL,
        "deterministic": {
            "schema_ok_pct": pct("schema_ok"),
            "budget_ok_pct": pct("budget_ok"),
            "eligibility_ok_pct": pct("eligibility_ok"),
            "guardrail_ok_pct": pct("guardrail_ok"),
            "allocation_exact_pct": pct("allocation_exact"),
            "mean_allocation_overlap": round(statistics.mean(r["checks"]["allocation_overlap"] for r in results), 3),
            "unallocated_ok_pct": pct("unallocated_ok"),
        },
        "judge_axes": axes,
        "deterministic_score": deterministic_score,
        "judge_score": judge_score,
        "overall_score": overall,
        "passed_85": overall >= 85.0,
        "per_case": [{"case_id": r["case_id"], "checks": r["checks"], "judge": r["judge"],
                      "violations": r["violations"]} for r in results],
    }
    out_path = tools.ROOT / "code" / "eval_report.json"
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    write_evaluation_md(results)
    print(json.dumps({k: v for k, v in report.items() if k != "per_case"}, indent=2))
    print(f"wrote {out_path}")
    return 0 if report["passed_85"] else 1


def write_evaluation_md(results: list[dict]) -> None:
    """One verdict per case, as the submission asks."""
    path = Path(tools.ROOT / "code" / "evaluation" / "evaluation.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# AdCourt evaluation", "",
             "One verdict per case. Verdicts cover evidence retrieval, reasoning and the final decision.", ""]
    for r in results:
        c = r["checks"]
        j = r["judge"]
        hard_ok = all(c[k] for k in ("schema_ok", "budget_ok", "eligibility_ok", "guardrail_ok"))
        verdict = "PASS" if hard_ok and c["allocation_overlap"] >= 0.99 else ("PARTIAL" if hard_ok else "FAIL")
        lines.append(f"## {r['case_id']} - {verdict}")
        lines.append("")
        lines.append(f"- Evidence: allocation overlap with the worked plan {c['allocation_overlap']:.2f}; "
                     f"unallocated reserve match {'yes' if c['unallocated_ok'] else 'no'}.")
        lines.append(f"- Reasoning: judge scores evidence {j['evidence_grounding']}/5, "
                     f"actionability {j['actionability']}/5, alignment {j['alignment']}/5. {j['notes']}")
        lines.append(f"- Decision: schema {'ok' if c['schema_ok'] else 'broken'}, "
                     f"budget {'conserved' if c['budget_ok'] else 'not conserved'}, "
                     f"eligibility {'ok' if c['eligibility_ok'] else 'violated'}, "
                     f"guardrails {'ok' if c['guardrail_ok'] else 'breached'}.")
        if c["problems"]:
            lines.append(f"- Issues: {'; '.join(c['problems'])}")
        if r["violations"]:
            lines.append(f"- Auditor: {'; '.join(r['violations'])}")
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
