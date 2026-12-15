"""Ten-persona user acceptance test over real generated plans.

Each persona reviews three plans from the submitted `output.csv` through their
own lens, scores them 1-5, and lists defects. The suite fails if any persona
averages below 4.5 or scores a case below 4.

Writes `code/uat_report.json`.

Usage:
    python code/uat_suite.py
    python code/uat_suite.py --cases 2
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

from pydantic import BaseModel, Field

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agents  # noqa: E402
import tools  # noqa: E402

PERSONAS = [
    ("Priya Nair", "Performance Marketing Director", "cost per outcome, budget split logic, and market room utilisation"),
    ("Marcus Vance", "VP of Finance and FP&A", "net_value maths, signed contribution, incentive cost, and whole-unit floors"),
    ("Elena Rostova", "Brand and Placement Compliance Officer", "creative visual elements, captions and CTAs against placement approvals"),
    ("David Chen", "Growth Experimentation and A/B Lead", "single-variable test design, arm spend, and decision_deadline feasibility"),
    ("Ananya Sharma", "Marketing Data Scientist", "as_of cutoffs, settled versus pending cohorts, and sample-size abstention"),
    ("Carlos Mendez", "Regional Retail Operations Manager", "cancellation and fulfilment limits, and floor metrics that must be met"),
    ("Sarah Jenkins", "Senior Account Director", "clarity, executive readiness, and counterfactual triggers"),
    ("Kenji Takahashi", "Creative Director", "visual and timestamp citations, opening hooks, and peer benchmarks"),
    ("Fatima Al-Mansoor", "Risk and Legal Governance Lead", "guardrail breaches, shared cap dates, and abstention on unproven options"),
    ("Liam O'Connor", "Agency Engineering and QA Lead", "JSON schema, trace completeness, read-only access, and error handling"),
]


class CaseScore(BaseModel):
    case_id: str
    score: int = Field(ge=1, le=5)
    defect: str | None = None


class PersonaReview(BaseModel):
    persona: str
    cases: list[CaseScore] = Field(default_factory=list)
    overall: int = Field(ge=1, le=5)
    summary: str = ""


PROMPT = """You are {name}, {role}. You review marketing budget plans with a focus on {focus}.
Be strict but fair. Score each plan 1-5 and name a concrete defect only when you find one.

Rules for the review:
- The plan must respect the budget, eligibility, the secondary limit and the cutoff date.
- Numbers must match the evidence pack.
- Empty creative or comparison lists are correct when the request asks for neither.
- A plan that leaves budget unallocated because evidence is unproven is good practice, not a defect.
- Before you call a funded choice wrong, compute the objective from the metrics in the pack
  (for net_value: outcomes/known spend * allocation * signed contribution - allocation).
  If the funded placement has the higher value, do not report it as a defect.
- Only report a defect you can point to in the evidence. If the plan is sound, score it 4 or 5.

EVIDENCE AND PLANS:
{payload}

Return one entry per case_id, an overall score, and a one-sentence summary.
"""


def compact_case(case_id: str, row: dict) -> dict:
    req = tools.get_request(case_id)
    metrics = json.loads(row["decision_metrics_json"] or "[]")[:3]
    return {
        "case_id": case_id,
        "objective": req["objective"],
        "budget_usd": req["budget_usd"],
        "cutoff": req["as_of"],
        "deadline": req["decision_deadline"],
        "secondary": f"{req['secondary_metric']} {req['secondary_operator']} {req['secondary_limit_pct']}%",
        "question": str(req["question"])[:400],
        "allocations": json.loads(row["allocations_json"] or "[]"),
        "unallocated_usd": row["unallocated_budget_usd"],
        "metrics": [
            {"ad": m.get("ad_variant_id"), "scope": (m.get("scope") or {}).get("scope_id"),
             "primary": m.get("primary"), "secondary": m.get("secondary")}
            for m in metrics
        ],
        "creative": json.loads(row["creative_recommendations_json"] or "[]")[:2],
        "comparisons": json.loads(row["comparisons_json"] or "[]")[:2],
        "evidence_ids": [e.get("source_id") for e in json.loads(row["evidence_refs_json"] or "[]")][:8],
        "rationale": row["rationale"][:900],
    }


def pick_cases(rows: list[dict], per_persona: int) -> list[str]:
    """Spread the review across objectives and campaigns, then rotate."""
    sampled = {r["case_id"]: r for r in rows}
    chosen: list[str] = []
    by_objective: dict[str, list[str]] = {}
    for cid in sampled:
        by_objective.setdefault(tools.get_request(cid)["objective"], []).append(cid)
    buckets = list(by_objective.values())
    i = 0
    while len(chosen) < per_persona * len(PERSONAS) and any(buckets):
        bucket = [b for b in buckets if b]
        b = bucket[i % len(bucket)]
        chosen.append(b.pop(0))
        i += 1
    return chosen


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(tools.ROOT / "output.csv"))
    ap.add_argument("--cases", type=int, default=3, help="cases per persona")
    args = ap.parse_args()

    with open(args.output, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    by_id = {r["case_id"]: r for r in rows}
    chosen = pick_cases(rows, args.cases)

    reviews = []
    for i, (name, role, focus) in enumerate(PERSONAS):
        mine = [chosen[(i * args.cases + k) % len(chosen)] for k in range(args.cases)]
        payload = json.dumps([compact_case(cid, by_id[cid]) for cid in mine], ensure_ascii=False)[:14000]
        prompt = PROMPT.format(name=name, role=role, focus=focus, payload=payload)
        try:
            review, meta = agents.call_model(prompt, PersonaReview, temperature=0.0)
        except Exception as exc:  # noqa: BLE001
            review = PersonaReview(persona=name, overall=1, summary=f"review unavailable: {type(exc).__name__}")
            meta = {}
        reviews.append({
            "persona": name, "role": role, "focus": focus,
            "cases": [c.model_dump() for c in review.cases] or [{"case_id": c, "score": 0} for c in mine],
            "overall": review.overall, "summary": review.summary, "usage": meta,
        })
        print(f"[{i + 1}/10] {name}: overall {review.overall}/5", flush=True)

    scores = [r["overall"] for r in reviews]
    case_scores = [c["score"] for r in reviews for c in r["cases"]]
    average = sum(scores) / len(scores) if scores else 0
    defects = [
        {"persona": r["persona"], "case_id": c["case_id"], "score": c["score"], "defect": c["defect"]}
        for r in reviews for c in r["cases"] if c.get("defect") or c.get("score", 5) < 4
    ]
    report = {
        "personas": len(reviews),
        "cases_per_persona": args.cases,
        "average_persona_score": round(average, 2),
        "min_case_score": min(case_scores) if case_scores else 0,
        "acceptance_threshold": 4.5,
        "passed": average >= 4.5 and (min(case_scores) if case_scores else 0) >= 4,
        "defects": defects,
        "reviews": reviews,
    }
    out = tools.ROOT / "code" / "uat_report.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "reviews"}, indent=2))
    print(f"wrote {out}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
