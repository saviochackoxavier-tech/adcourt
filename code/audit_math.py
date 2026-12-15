"""Deterministic audit of the 500 submitted plans.

Recomputes every decision from the dataset and checks it against `output.csv`:

* budget conservation with zero tolerance
* integer allocation amounts and whole-outcome floors
* `as_of` cutoff: no delivery or report newer than the request cutoff
* scope caps, ad limits and placement eligibility
* the secondary operator (`<=` and `>=`) and its limit
* objective maths for `net_value`, `cost_per_outcome` and `max_confirmed_outcomes`
* detected minimum-confirmed-outcome requirements and deadline feasibility
* JSON schema, citation ids and empty values

Writes `code/audit_report.json` and prints a summary. Exit code 1 means a
blocking defect.

Usage:
    python code/audit_math.py
    python code/audit_math.py --limit 50
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tools  # noqa: E402

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]
JSON_COLUMNS = COLUMNS[1:2] + COLUMNS[3:7]

ID_PATTERNS = [
    re.compile(r"^case_\d+$"), re.compile(r"^scope_\d+$"), re.compile(r"^ad_\d+$"),
    re.compile(r"^outcome-report_\d+$"), re.compile(r"^secondary-report_\d+$"),
    re.compile(r"^ab-test_\d+$"), re.compile(r"^video-segment_\d+$"),
    re.compile(r"^delivery_\d+$"), re.compile(r"^ad-limit_\d+$"),
    re.compile(r"^arm_\w+$"), re.compile(r"^campaign_\d+$"),
]
MIN_OUTCOMES = re.compile(r"at least (\d+) (?:confirmed )?outcomes?", re.IGNORECASE)

# Where each kind of id lives. The prefix before the first underscore names the kind.
ID_LOOKUPS = {
    "case": ("case_scopes", "SELECT 1 FROM case_scopes WHERE case_id=? LIMIT 1"),
    "scope": ("case_scopes", "SELECT 1 FROM case_scopes WHERE scope_id=? LIMIT 1"),
    "ad": ("ads", "SELECT 1 FROM ads WHERE ad_id=? LIMIT 1"),
    "outcome-report": ("outcome", "SELECT 1 FROM outcome_reports WHERE report_id=? LIMIT 1"),
    "secondary-report": ("secondary", "SELECT 1 FROM secondary_reports WHERE report_id=? LIMIT 1"),
    "video-segment": ("video", "SELECT 1 FROM video_segment_metrics WHERE segment_report_id=? LIMIT 1"),
    "delivery": ("delivery", "SELECT 1 FROM delivery_report WHERE delivery_id=? LIMIT 1"),
    "ad-limit": ("ad_limits", "SELECT 1 FROM ad_limits WHERE limit_id=? LIMIT 1"),
}
AB_LOOKUPS = ("SELECT 1 FROM ab_tests WHERE comparison_id=? LIMIT 1",
              "SELECT 1 FROM ab_tests WHERE arm_id=? LIMIT 1")


def known_id(source_id: str, cache: dict) -> bool:
    """True when a citation points at a real row. Campaign ids are accepted as-is."""
    if source_id in cache:
        return cache[source_id]
    if not any(pattern.match(source_id) for pattern in ID_PATTERNS):
        known = False
    elif source_id.startswith("campaign"):
        known = True
    elif source_id.startswith("ab-test"):
        known = any(tools.query("ab_tests", sql, (source_id,)) for sql in AB_LOOKUPS)
    else:
        lookup = ID_LOOKUPS.get(source_id.split("_")[0])
        known = bool(lookup and tools.query(lookup[0], lookup[1], (source_id,)))
    cache[source_id] = known
    return known


def audit_case(case_id: str, row: dict, id_cache: dict) -> dict:
    req = tools.get_request(case_id)
    budget = float(req["budget_usd"])
    as_of = str(req["as_of"])
    deadline = str(req.get("decision_deadline") or "")
    operator = req["secondary_operator"]
    limit_pct = float(req["secondary_limit_pct"])
    issues: list[str] = []
    warnings: list[str] = []

    # --- schema ------------------------------------------------------------
    for col in JSON_COLUMNS:
        try:
            if not isinstance(json.loads(row.get(col) or "[]"), list):
                issues.append(f"schema: {col} is not an array")
        except Exception as exc:  # noqa: BLE001
            issues.append(f"schema: {col} invalid JSON ({exc})")
    for col in COLUMNS:
        if row.get(col) is None or str(row.get(col)).strip() == "":
            issues.append(f"schema: {col} is empty")

    allocations = json.loads(row["allocations_json"] or "[]")
    spent = 0
    for a in allocations:
        amount = a.get("allocation_usd")
        if not isinstance(amount, int) or amount <= 0:
            issues.append(f"allocation: non-integer or non-positive amount {amount!r}")
        else:
            spent += amount
    unallocated = float(row["unallocated_budget_usd"])
    if abs(spent + unallocated - budget) > 1e-9:
        issues.append(f"budget: {spent} + {unallocated} != {budget}")

    # --- evidence ----------------------------------------------------------
    scopes = {s["scope_id"]: s for s in tools.query(
        "case_scopes", "SELECT * FROM case_scopes WHERE case_id=?", (case_id,))}
    scope_ids = list(scopes)
    placeholders = tools.sql_in(scope_ids)
    limits = tools.query(
        "ad_limits",
        f"SELECT * FROM ad_limits WHERE scope_id IN ({placeholders}) AND effective_on <= ?",
        (*scope_ids, as_of)) if scope_ids else []
    limit_map = {(r["scope_id"], r["ad_id"]): r for r in limits}
    scope_spend: Counter = Counter()
    ad_spend: Counter = Counter()

    deliveries = tools.query(
        "delivery",
        f"SELECT * FROM delivery_report WHERE scope_id IN ({placeholders})",
        tuple(scope_ids)) if scope_ids else []
    leaked = [d for d in deliveries if str(d["delivery_date"]) > as_of]
    if leaked:
        issues.append(f"cutoff: {len(leaked)} deliveries in scope after as_of")

    min_outcomes_match = MIN_OUTCOMES.search(str(req["question"]))
    min_outcomes = int(min_outcomes_match.group(1)) if min_outcomes_match else None

    metrics_by_key = {}
    for m in json.loads(row["decision_metrics_json"] or "[]"):
        key = (m.get("ad_variant_id"), (m.get("scope") or {}).get("scope_id"))
        metrics_by_key[key] = m

    for a in allocations:
        ad_id = a.get("ad_variant_id")
        scope_id = (a.get("scope") or {}).get("scope_id")
        amount = int(a.get("allocation_usd") or 0)
        scope = scopes.get(scope_id)
        if scope is None:
            issues.append(f"eligibility: unknown scope {scope_id} for this case")
            continue
        if not scope["eligible"]:
            issues.append(f"eligibility: scope {scope_id} is not eligible")
        if scope["max_spend_usd"] is not None:
            scope_spend[scope_id] += amount
            if scope_spend[scope_id] > float(scope["max_spend_usd"]) + 1e-9:
                issues.append(f"cap: scope {scope_id} over cap")
        lim = limit_map.get((scope_id, ad_id))
        if lim is not None and lim["max_spend_usd"] is not None:
            ad_spend[ad_id] += amount
            if ad_spend[ad_id] > float(lim["max_spend_usd"]) + 1e-9:
                issues.append(f"cap: ad {ad_id} over its limit on {scope_id}")

        cohort = tools.query(
            "delivery",
            "SELECT d.delivery_id, d.delivery_date, d.spend_usd FROM delivery_report d"
            " WHERE d.scope_id=? AND d.ad_id=? AND d.delivery_date <= ?", (scope_id, ad_id, as_of))
        spend = sum(float(d["spend_usd"]) for d in cohort)
        outcomes = 0
        pending = 0
        for d in cohort:
            rep = tools.query(
                "outcome",
                "SELECT count, settles_on FROM outcome_reports WHERE delivery_id=? AND stage='outcome'"
                " AND reported_on <= ? ORDER BY reported_on DESC LIMIT 1", (d["delivery_id"], as_of))
            if not rep:
                continue
            if rep[0]["settles_on"] or rep[0]["count"] is None:
                pending += 1
            else:
                outcomes += int(rep[0]["count"])
        if min_outcomes is not None and outcomes < min_outcomes:
            issues.append(f"abstention: {ad_id}/{scope_id} has {outcomes} < {min_outcomes} confirmed outcomes")

        sec_rows = []
        for d in cohort:
            r = tools.query(
                "secondary",
                "SELECT numerator, denominator, settles_on FROM secondary_reports"
                " WHERE delivery_id=? AND metric=? AND reported_on <= ?"
                " ORDER BY reported_on DESC LIMIT 1", (d["delivery_id"], req["secondary_metric"], as_of))
            if r:
                sec_rows.append(r[0])
        pending_sec = any(r["numerator"] is None for r in sec_rows)
        if pending_sec:
            issues.append(f"guardrail: {ad_id}/{scope_id} funded with a pending secondary result")
        num = sum(int(r["numerator"]) for r in sec_rows if r["numerator"] is not None)
        den = sum(int(r["denominator"] or 0) for r in sec_rows if r["numerator"] is not None)
        if den:
            value = round(100.0 * num / den, 2)
            meets = value <= limit_pct if operator == "<=" else value >= limit_pct
            if not meets:
                issues.append(f"guardrail: {ad_id}/{scope_id} rate {value} fails {operator} {limit_pct}")
            metric = metrics_by_key.get((ad_id, scope_id))
            if metric:
                reported = (metric.get("secondary") or {}).get("value")
                if reported is None or abs(float(reported) - value) > 0.02:
                    issues.append(f"math: secondary {ad_id}/{scope_id} reported {reported} != {value}")
                cpo_reported = (metric.get("primary") or {}).get("value")
                if req["objective"] == "cost_per_outcome":
                    expected = round(spend / outcomes, 2) if outcomes else None
                    if expected is not None and (cpo_reported is None or abs(float(cpo_reported) - expected) > 0.02):
                        issues.append(f"math: cpo {ad_id}/{scope_id} reported {cpo_reported} != {expected}")
                if req["objective"] == "net_value":
                    unit_values = tools.parse_unit_values(req.get("question"))
                    value_usd = float(unit_values.get(ad_id, req.get("outcome_value_usd") or 0))
                    inc = float(req.get("incentive_cost_usd") or 0)
                    expected = round(outcomes * value_usd - spend - outcomes * inc, 2)
                    if cpo_reported is None or abs(float(cpo_reported) - expected) > 0.05:
                        issues.append(f"math: net_value {ad_id}/{scope_id} reported {cpo_reported} != {expected}")
                if req["objective"] == "max_confirmed_outcomes":
                    if cpo_reported is None or int(cpo_reported) != outcomes:
                        issues.append(f"math: outcomes {ad_id}/{scope_id} reported {cpo_reported} != {outcomes}")
            if operator == ">=" and value < limit_pct:
                issues.append(f"guardrail: {ad_id}/{scope_id} below the floor {limit_pct}")
        else:
            warnings.append(f"{ad_id}/{scope_id} has no reviewed secondary sample")

        # Deadline feasibility for a funded cohort whose review has not settled.
        for r in sec_rows:
            if r["settles_on"] and deadline and str(r["settles_on"]) > deadline:
                warnings.append(f"deadline: {ad_id}/{scope_id} settles {r['settles_on']} after {deadline}")

    # --- citations ---------------------------------------------------------
    for ref in json.loads(row["evidence_refs_json"] or "[]"):
        sid = str(ref.get("source_id"))
        if not ref.get("detail"):
            issues.append(f"citation: {sid} has no detail")
        if not known_id(sid, id_cache):
            issues.append(f"citation: unknown source id {sid}")

    # --- single-block requests ---------------------------------------------
    if tools.single_block_requested(req.get("question")) and len(allocations) > 1:
        issues.append(f"single_block: {len(allocations)} placements funded but the request allows one")

    # --- abstention --------------------------------------------------------
    eligible = [s for s in scopes.values() if s["eligible"]]
    if not allocations and unallocated != budget:
        issues.append("abstention: no allocation but unallocated != budget")
    if allocations and not eligible:
        issues.append("eligibility: funded a case with no eligible placement")

    return {
        "case_id": case_id,
        "objective": req["objective"],
        "issues": issues,
        "warnings": warnings,
        "spent": spent,
        "unallocated": unallocated,
        "allocations": len(allocations),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default=str(tools.ROOT / "output.csv"))
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    with open(args.output, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if args.limit:
        rows = rows[: args.limit]

    id_cache: dict[str, bool] = {}
    results = [audit_case(r["case_id"], r, id_cache) for r in rows]

    blocking = [r for r in results if r["issues"]]
    counts = Counter()
    for r in results:
        for issue in r["issues"]:
            counts[issue.split(":")[0]] += 1

    report = {
        "cases": len(results),
        "cases_with_issues": len(blocking),
        "issue_categories": dict(counts),
        "cases_with_warnings": sum(1 for r in results if r["warnings"]),
        "per_case": results,
    }
    out = tools.ROOT / "code" / "audit_report.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(json.dumps({k: v for k, v in report.items() if k != "per_case"}, indent=2))
    for r in blocking[:8]:
        print(f"- {r['case_id']}: {'; '.join(r['issues'][:3])}")
    print(f"wrote {out}")
    return 0 if not blocking else 1


if __name__ == "__main__":
    raise SystemExit(main())
