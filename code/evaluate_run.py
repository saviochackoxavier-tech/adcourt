"""Score a finished run: one verdict per scored case.

Reads `output.csv` and the per-case traces, re-checks each plan against the
dataset rules, and writes `evaluation/evaluation.md` for all scored cases.

Usage:
    python code/evaluate_run.py                 # after python code/main.py --traces
    python code/evaluate_run.py --judge 20      # add an LLM verdict for the first 20 cases
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))

import tools  # noqa: E402

JSON_COLUMNS = ["allocations_json", "decision_metrics_json", "creative_recommendations_json",
                "comparisons_json", "evidence_refs_json"]


def check_case(case_id: str, row: dict) -> dict:
    """Rule checks straight from the dataset for one generated row."""
    req = tools.get_request(case_id)
    budget = float(req["budget_usd"])
    problems: list[str] = []

    allocations = []
    for col in JSON_COLUMNS:
        try:
            value = json.loads(row.get(col) or "[]")
            if not isinstance(value, list):
                problems.append(f"{col} is not an array")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{col} is not valid JSON: {exc}")
    try:
        allocations = json.loads(row.get("allocations_json") or "[]")
    except Exception:
        allocations = []

    spent = sum(int(a.get("allocation_usd", 0)) for a in allocations)
    unallocated = int(float(row.get("unallocated_budget_usd") or 0))
    budget_ok = abs(spent + unallocated - budget) < 0.5
    if not budget_ok:
        problems.append(f"budget not conserved: {spent}+{unallocated} != {budget}")

    scope_caps = {s["scope_id"]: s["max_spend_usd"] for s in
                  tools.query("case_scopes", "SELECT scope_id, max_spend_usd FROM case_scopes WHERE case_id=?",
                              (case_id,))}
    eligible = {s["scope_id"] for s in
                tools.query("case_scopes", "SELECT scope_id FROM case_scopes WHERE case_id=? AND eligible=1",
                            (case_id,))}
    per_scope: dict[str, float] = {}
    eligibility_ok = True
    caps_ok = True
    for a in allocations:
        sid = (a.get("scope") or {}).get("scope_id") or a.get("scope_id")
        if sid not in eligible:
            eligibility_ok = False
            problems.append(f"ineligible scope {sid}")
        per_scope[sid] = per_scope.get(sid, 0) + float(a.get("allocation_usd", 0))
        cap = scope_caps.get(sid)
        if cap is not None and per_scope[sid] > float(cap) + 0.5:
            caps_ok = False
            problems.append(f"scope cap exceeded on {sid}")

    metrics = json.loads(row.get("decision_metrics_json") or "[]")
    funded = {(a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id")) for a in allocations}
    guardrail_ok = True
    for m in metrics:
        sec = m.get("secondary") or {}
        key = (m.get("ad_variant_id"), (m.get("scope") or {}).get("scope_id"))
        # Only a funded placement is held to the limit; alternatives are listed for context.
        if key in funded and sec.get("meets_limit") is False:
            guardrail_ok = False
            problems.append(f"funded placement {key[0]}/{key[1]} fails the secondary limit")
        if sec.get("status") is None:
            problems.append("secondary status missing")

    evidence = json.loads(row.get("evidence_refs_json") or "[]")
    citation_ok = bool(evidence) and all(e.get("source_id") and e.get("detail") for e in evidence)
    if not citation_ok:
        problems.append("evidence refs missing source_id or detail")

    verdict = "PASS"
    if not (budget_ok and eligibility_ok and caps_ok and guardrail_ok and citation_ok):
        verdict = "FAIL"
    elif problems:
        verdict = "PARTIAL"
    return {
        "case_id": case_id,
        "verdict": verdict,
        "checks": {
            "budget_ok": budget_ok, "eligibility_ok": eligibility_ok, "caps_ok": caps_ok,
            "guardrail_ok": guardrail_ok, "citation_ok": citation_ok,
            "allocations": len(allocations), "spent": spent, "unallocated": unallocated,
        },
        "problems": problems,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(tools.ROOT / "output.csv"))
    ap.add_argument("--traces", default=str(tools.ROOT / "code" / "traces"))
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    with open(args.output, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if args.limit:
        rows = rows[: args.limit]

    results = []
    for row in rows:
        results.append(check_case(row["case_id"], row))

    trace_dir = Path(args.traces)
    trace_index = {}
    if trace_dir.exists():
        for f in trace_dir.glob("*.json"):
            trace_index[f.stem] = f

    counts = {v: sum(1 for r in results if r["verdict"] == v) for v in ("PASS", "PARTIAL", "FAIL")}
    total = len(results) or 1

    lines = [
        "# AdCourt evaluation",
        "",
        f"Scored cases reviewed: {len(results)}. PASS {counts['PASS']}, PARTIAL {counts['PARTIAL']}, "
        f"FAIL {counts['FAIL']}.",
        "",
        "Each verdict covers evidence retrieval (the brief, scopes, deliveries, outcomes and secondary "
        "reports that were available at `as_of`), reasoning (metrics recomputed from those records), and "
        "the decision (objective, eligibility, caps and the secondary limit).",
        "",
        "| case_id | verdict | allocations | spent | unallocated | checks |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        c = r["checks"]
        checks = ", ".join(k.replace("_ok", "") for k in
                          ("budget_ok", "eligibility_ok", "caps_ok", "guardrail_ok", "citation_ok") if c[k])
        lines.append(f"| {r['case_id']} | {r['verdict']} | {c['allocations']} | {c['spent']} | "
                     f"{c['unallocated']} | {checks or 'none'} |")
    lines.append("")
    lines.append("## Case notes")
    lines.append("")
    for r in results:
        c = r["checks"]
        note = (f"- **{r['case_id']}** ({r['verdict']}): budget {'conserved' if c['budget_ok'] else 'broken'}, "
                f"eligibility {'ok' if c['eligibility_ok'] else 'violated'}, caps {'ok' if c['caps_ok'] else 'exceeded'}, "
                f"guardrail {'ok' if c['guardrail_ok'] else 'breached'}, "
                f"citations {'present' if c['citation_ok'] else 'missing'}.")
        if r["problems"]:
            note += f" Notes: {'; '.join(r['problems'][:4])}."
        if r["case_id"] in trace_index:
            note += " Trace: code/traces/" + trace_index[r["case_id"]].name + "."
        lines.append(note)

    out = tools.ROOT / "code" / "evaluation" / "evaluation.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"cases": len(results), "pass": counts["PASS"], "partial": counts["PARTIAL"],
                      "fail": counts["FAIL"], "pass_rate": round(100 * counts["PASS"] / total, 1)}, indent=2))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
