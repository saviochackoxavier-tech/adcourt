"""AdCourt deterministic tool layer.

Every function here is a tool the agents may call. Each call is recorded in the
trace so the evaluator can check what evidence the agent used.

Design notes
------------
* All SQLite access is read-only and filtered by the request's ``as_of`` cutoff.
  Nothing newer than ``as_of`` can leak into a plan.
* Numbers are computed here, not by the language model, so budget math and
  guardrail checks are exact and repeatable.
* The only model call in this module is the creative inspector, which needs a
  vision model to describe images and video keyframes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd
from dotenv import load_dotenv
from pydantic import BaseModel, Field

try:  # optional, only needed for video keyframes
    import cv2  # type: ignore
except Exception:  # pragma: no cover
    cv2 = None

ROOT = Path(__file__).resolve().parent.parent
DATASET = Path(os.environ.get("ADCOURT_DATASET", ROOT / "dataset"))
CACHE_DIR = Path(os.environ.get("ADCOURT_CACHE", ROOT / "code" / ".cache"))
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Load credentials here too, so the tool layer also works when imported alone.
for _env in (ROOT / ".env", ROOT.parent / ".env"):
    if _env.exists():
        load_dotenv(_env)
        break

DB_FILES = {
    "case_scopes": "case_scopes.sqlite",
    "ad_limits": "ad_limits.sqlite",
    "ads": "ads.sqlite",
    "delivery": "delivery_report.sqlite",
    "outcome": "outcome_reports.sqlite",
    "secondary": "secondary_reports.sqlite",
    "ab_tests": "ab_tests.sqlite",
    "video": "video_segment_metrics.sqlite",
}


# --------------------------------------------------------------------------- #
# SQLite helpers
# --------------------------------------------------------------------------- #
def _connect(name: str) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DATASET / DB_FILES[name]}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def query(db: str, sql: str, params: tuple | list = ()) -> list[dict]:
    """Run a read-only SQL query and return rows as dicts."""
    con = _connect(db)
    try:
        return [dict(r) for r in con.execute(sql, params)]
    finally:
        con.close()


def sql_in(values: list[str]) -> str:
    """Placeholders for an IN clause. Callers check that the list is not empty."""
    return ",".join("?" * len(values))


def safe_media_path(media_path: str) -> Path | None:
    """Resolve a dataset media path and refuse anything outside dataset/media."""
    if not media_path:
        return None
    media_root = (DATASET / "media").resolve()
    candidate = (DATASET / media_path).resolve()
    try:
        candidate.relative_to(media_root)
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


UNIT_VALUE_RE = re.compile(r"\$([\d,]+(?:\.\d+)?)[^$.;]{0,60}?\b(ad_\d+)\b")


def parse_unit_values(question: str | None) -> dict[str, float]:
    """Read per-ad signed contributions published in the question text.

    Example: 'The signed contribution is $22 per qualifying unit for ad_09 and
    $25 for ad_11.' Returns {'ad_09': 22.0, 'ad_11': 25.0}.
    """
    text = question or ""
    values: dict[str, float] = {}
    for amount, ad_id in UNIT_VALUE_RE.findall(text):
        try:
            values[ad_id] = float(amount.replace(",", ""))
        except ValueError:
            continue
    return values


SINGLE_BLOCK_RE = re.compile(
    r"\b(?:one|single|1)\b[^.;]{0,45}?\b(?:block|booking|slot|spot|placement|package)\b",
    re.IGNORECASE)


def single_block_requested(question: str | None) -> bool:
    """True when the client allows only one funded block in this request."""
    return bool(SINGLE_BLOCK_RE.search(question or ""))


MIN_OUTCOMES_RE = re.compile(r"at least (\d+)\s+(?:confirmed\s+)?outcomes?", re.IGNORECASE)


def min_confirmed_outcomes(question: str | None) -> int:
    """Read a stated minimum sample size, for example 'at least 11 confirmed outcomes'."""
    match = MIN_OUTCOMES_RE.search(question or "")
    return int(match.group(1)) if match else 0


# --------------------------------------------------------------------------- #
# Creative inspection (vision model)
# --------------------------------------------------------------------------- #
class CreativeReport(BaseModel):
    visual_elements: list[str] = Field(default_factory=list)
    on_screen_text_and_cta: str = ""
    placement_compliance_notes: str = ""
    guardrail_risk_flag: bool = False


_client_singleton = None
_client_lock = threading.Lock()


def gemini_client():
    """Return one long-lived client.

    A temporary client is closed when it is garbage collected, which aborts a
    request that is still in flight, so the client is kept at module level.
    """
    global _client_singleton
    from google import genai

    with _client_lock:
        if _client_singleton is None:
            key = os.environ.get("GEMINI_API_KEY")
            if not key:
                raise RuntimeError("GEMINI_API_KEY is not set")
            _client_singleton = genai.Client(api_key=key)
    return _client_singleton


def _model_name() -> str:
    return os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")


def _video_keyframes(path: Path, count: int = 3) -> list[bytes]:
    """Extract evenly spaced JPEG keyframes from a local video file."""
    if cv2 is None:
        return []
    cap = cv2.VideoCapture(str(path))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    frames: list[bytes] = []
    if total > 0:
        for i in range(count):
            idx = min(total - 1, int(total * (i + 1) / (count + 1)))
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if ok:
                ok2, buf = cv2.imencode(".jpg", frame)
                if ok2:
                    frames.append(buf.tobytes())
    cap.release()
    return frames


def inspect_creative_asset(ad: dict, trace: list | None = None) -> dict:
    """Inspect a creative's copy and local media with a vision model.

    Returns a CreativeReport-shaped dict plus the media path and a cache flag.
    Results are cached on disk by media path + size so a 500-case run inspects
    each asset once.
    """
    ad_id = ad.get("ad_id", "")
    media_path = (ad.get("media_path") or "").strip()
    copy = ad.get("ad_copy") or ""
    cta = ad.get("cta") or ""
    abs_media = safe_media_path(media_path)
    size = abs_media.stat().st_size if abs_media else 0
    key = hashlib.sha1(f"{ad_id}|{media_path}|{size}|{copy[:40]}".encode()).hexdigest()[:16]
    cache_file = CACHE_DIR / "creative" / f"{key}.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    if cache_file.exists():
        cached = json.loads(cache_file.read_text(encoding="utf-8"))
        if trace is not None:
            trace.append({"tool": "inspect_creative_asset", "args": {"ad_id": ad_id}, "result": cached})
        return cached

    images: list[bytes] = []
    media_kind = "none"
    if abs_media:
        suffix = abs_media.suffix.lower()
        if suffix in {".jpg", ".jpeg", ".png", ".webp"}:
            media_kind = "image"
            images = [abs_media.read_bytes()]
        elif suffix in {".mp4", ".mov", ".webm"}:
            media_kind = "video"
            images = _video_keyframes(abs_media, 3)

    prompt = (
        "You audit a paid social ad creative for a marketing budget decision. "
        "Describe only what is visible or written.\n"
        f"Ad copy: {copy!r}\nCall to action: {cta!r}\n"
        + ("The attached frames are keyframes in playback order from the linked video."
           if media_kind == "video" else "The attached image is the ad creative."
           if media_kind == "image" else "No media file is available; judge the copy only.")
        + "\nReport: visual elements (people, product, setting, on-screen text), "
        "the on-screen text and CTA, whether any claim or offer looks likely to raise "
        "returns, cancellations, failed fulfilment or low-intent installs, and "
        "placement compliance notes (wrong market names, language mismatch, brand mismatch)."
    )
    from google.genai import types

    parts: list[Any] = [prompt]
    for img in images:
        parts.append(types.Part.from_bytes(data=img, mime_type="image/jpeg"))

    report = CreativeReport()
    failed = False
    try:
        import pace

        pace.wait()
        resp = gemini_client().models.generate_content(
            model=_model_name(),
            contents=parts,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=CreativeReport,
                temperature=0.1,
            ),
        )
        report = CreativeReport.model_validate_json(resp.text)
    except Exception as exc:  # keep the pipeline alive on quota or network errors
        failed = True
        report = CreativeReport(placement_compliance_notes=f"inspection unavailable: {type(exc).__name__}")

    out = {
        "ad_id": ad_id,
        "media_path": media_path,
        "media_kind": media_kind,
        "frames": len(images),
        "copy": copy,
        "cta": cta,
        **report.model_dump(),
    }
    # Never cache a failed inspection, so a later run can retry the asset.
    if not failed:
        cache_file.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    if trace is not None:
        trace.append({"tool": "inspect_creative_asset", "args": {"ad_id": ad_id}, "result": out})
    return out


# --------------------------------------------------------------------------- #
# Request + brief
# --------------------------------------------------------------------------- #
@lru_cache(maxsize=8)
def load_requests(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    df = df.where(pd.notna(df), None)
    return df


@lru_cache(maxsize=4)
def request_index(paths: tuple[str, ...]) -> dict[str, dict]:
    """Index every request row by case_id across the scored and sample files."""
    recs: dict[str, dict] = {}
    for p in paths:
        if not Path(p).exists():
            continue
        for _, row in load_requests(p).iterrows():
            rec = {k: (None if v is None or (isinstance(v, float) and pd.isna(v)) else v) for k, v in row.items()}
            recs[str(rec["case_id"])] = rec
    return recs


def get_request(case_id: str) -> dict:
    paths = tuple(str(DATASET / n) for n in ("marketing_requests.csv", "sample_marketing_requests.csv"))
    idx = request_index(paths)
    if case_id not in idx:
        raise KeyError(f"unknown case_id {case_id}")
    return idx[case_id]


def get_case_and_brief(case_id: str, campaign_id: str, trace: list | None = None) -> dict:
    """Return the client brief, case scopes, effective caps and ad catalog."""
    brief_path = DATASET / "campaign_briefs" / f"{campaign_id}.md"
    brief = brief_path.read_text(encoding="utf-8") if brief_path.exists() else ""
    scopes = query("case_scopes", "SELECT * FROM case_scopes WHERE case_id=?", (case_id,))
    ads = query("ads", "SELECT * FROM ads WHERE campaign_id=?", (campaign_id,))
    out = {"case_id": case_id, "campaign_id": campaign_id, "brief": brief, "scopes": scopes, "ads": ads}
    if trace is not None:
        trace.append({"tool": "get_case_and_brief", "args": {"case_id": case_id, "campaign_id": campaign_id},
                      "result": {k: (len(v) if isinstance(v, list) else v) for k, v in out.items()}})
    return out


# --------------------------------------------------------------------------- #
# Metrics
# --------------------------------------------------------------------------- #
def _rate(numerator: float, denominator: float) -> float | None:
    if not denominator:
        return None
    return round(100.0 * numerator / denominator, 2)


def query_campaign_metrics(case_id: str, as_of: str, req: dict, trace: list | None = None) -> dict:
    """Aggregate delivery, outcome, secondary, A/B and video evidence by as_of.

    Returns per (ad, scope) cohorts with spend, qualifying outcomes, the
    objective metric, the guardrail metric and its settlement status.
    """
    metric = req["secondary_metric"]
    operator = req["secondary_operator"]
    limit = float(req["secondary_limit_pct"]) if req.get("secondary_limit_pct") is not None else None
    event = req["success_event"]

    scopes = query("case_scopes", "SELECT * FROM case_scopes WHERE case_id=?", (case_id,))
    scope_ids = [s["scope_id"] for s in scopes]
    if not scope_ids:
        return {"cohorts": [], "scopes": [], "ab_tests": [], "video": []}

    deliveries = query(
        "delivery",
        f"SELECT * FROM delivery_report WHERE scope_id IN ({sql_in(scope_ids)}) AND delivery_date <= ?",
        (*scope_ids, as_of),
    )
    delivery_ids = [d["delivery_id"] for d in deliveries]

    outcomes, secondary, videos, ab_rows = [], [], [], []
    if delivery_ids:
        outcomes = query(
            "outcome",
            f"SELECT * FROM outcome_reports WHERE delivery_id IN ({sql_in(delivery_ids)}) AND reported_on <= ?",
            (*delivery_ids, as_of),
        )
        secondary = query(
            "secondary",
            f"SELECT * FROM secondary_reports WHERE delivery_id IN ({sql_in(delivery_ids)}) AND metric=? AND reported_on <= ?",
            (*delivery_ids, metric, as_of),
        )
        videos = query("video", f"SELECT * FROM video_segment_metrics WHERE delivery_id IN ({sql_in(delivery_ids)}) "
                               "AND reported_on <= ?", (*delivery_ids, as_of))
        ab_rows = query("ab_tests", f"SELECT * FROM ab_tests WHERE delivery_id IN ({sql_in(delivery_ids)}) "
                                    "AND reported_on <= ?", (*delivery_ids, as_of))

    # latest report per (delivery, stage/event) and per (delivery, metric)
    latest_outcome: dict[tuple[str, str], dict] = {}
    for r in sorted(outcomes, key=lambda x: (x["reported_on"], x["report_id"])):
        if r["stage"] == "outcome":
            latest_outcome[(r["delivery_id"], r["event"])] = r
    latest_secondary: dict[str, dict] = {}
    for r in sorted(secondary, key=lambda x: (x["reported_on"], x["report_id"])):
        latest_secondary[r["delivery_id"]] = r

    scope_map = {s["scope_id"]: s for s in scopes}
    ads = {a["ad_id"]: a for a in query("ads", "SELECT * FROM ads WHERE campaign_id=?", (req["campaign_id"],))}
    limits = query(
        "ad_limits",
        f"SELECT * FROM ad_limits WHERE scope_id IN ({sql_in(scope_ids)}) AND effective_on <= ? "
        "ORDER BY effective_on ASC, reported_on ASC",
        (*scope_ids, as_of),
    ) if scope_ids else []
    limit_map: dict[tuple[str, str], dict] = {}
    for r in limits:  # later (more recent) rows win
        limit_map[(r["scope_id"], r["ad_id"])] = r

    # group deliveries by (ad, scope)
    cohorts: dict[tuple[str, str], dict] = {}
    for d in deliveries:
        key = (d["ad_id"], d["scope_id"])
        c = cohorts.setdefault(key, {
            "ad_variant_id": d["ad_id"], "scope_id": d["scope_id"],
            "deliveries": [], "spend_usd": 0.0,
            "outcomes": 0, "outcomes_pending": 0,
            "secondary_numerator": 0, "secondary_denominator": 0,
            "secondary_pending": False, "secondary_reports": [],
            "outcome_reports": [],
        })
        c["deliveries"].append(d["delivery_id"])
        c["spend_usd"] += float(d["spend_usd"] or 0)
        rep = latest_outcome.get((d["delivery_id"], event))
        if rep is None:
            any_outcome = [v for (did, _), v in latest_outcome.items() if did == d["delivery_id"]]
            rep = any_outcome[-1] if any_outcome else None
        if rep is not None:
            if rep["count"] is None or rep.get("settles_on"):
                c["outcomes_pending"] += 1
            else:
                c["outcomes"] += int(rep["count"])
            c["outcome_reports"].append(rep["report_id"])
        sec = latest_secondary.get(d["delivery_id"])
        if sec is not None:
            c["secondary_reports"].append(sec["report_id"])
            if sec["numerator"] is None:
                c["secondary_pending"] = True
            else:
                c["secondary_numerator"] += int(sec["numerator"])
                c["secondary_denominator"] += int(sec["denominator"] or 0)

    video_by_delivery: dict[str, list[dict]] = {}
    for v in videos:
        video_by_delivery.setdefault(v["delivery_id"], []).append(v)

    out_cohorts = []
    for (ad_id, scope_id), c in sorted(cohorts.items()):
        scope = scope_map.get(scope_id, {})
        ad = ads.get(ad_id, {})
        spend = round(c["spend_usd"], 2)
        outcomes_n = c["outcomes"]
        cpo = round(spend / outcomes_n, 2) if outcomes_n else None

        if c["secondary_denominator"]:
            sec_val = _rate(c["secondary_numerator"], c["secondary_denominator"])
            status = "partial_window" if c["secondary_pending"] else "confirmed"
        elif c["secondary_pending"]:
            sec_val, status = None, "pending"
        else:
            sec_val, status = None, "unavailable"

        meets = None
        stress_meets = None
        if sec_val is not None and limit is not None:
            meets = sec_val <= limit if operator == "<=" else sec_val >= limit
            if operator == "<=":
                stress_meets = _rate(c["secondary_numerator"] + 1, c["secondary_denominator"]) <= limit
            else:
                stress_meets = _rate(c["secondary_numerator"] - 1, c["secondary_denominator"]) >= limit

        lim = limit_map.get((scope_id, ad_id))
        out_cohorts.append({
            "ad_variant_id": ad_id,
            "scope_id": scope_id,
            "ad_source": ad.get("ad_source"),
            "ad_copy": ad.get("ad_copy"),
            "cta": ad.get("cta"),
            "media_path": ad.get("media_path"),
            "region": scope.get("region"),
            "audience": scope.get("audience"),
            "platform": scope.get("platform"),
            "language": scope.get("language"),
            "eligible_scope": bool(scope.get("eligible")),
            "scope_cap_usd": scope.get("max_spend_usd"),
            "deliveries": c["deliveries"],
            "spend_usd": spend,
            "qualifying_outcomes": outcomes_n,
            "outcomes_pending": c["outcomes_pending"],
            "cost_per_outcome": cpo,
            "secondary": {
                "name": metric, "operator": operator, "limit": limit,
                "numerator": c["secondary_numerator"],
                "denominator": c["secondary_denominator"],
                "value": sec_val, "status": status,
                "meets_limit": meets, "stress_meets_limit": stress_meets,
                "reports": c["secondary_reports"],
            },
            "ad_limit": ({
                "limit_id": lim["limit_id"], "max_spend_usd": lim["max_spend_usd"],
                "remaining_capacity": lim["remaining_capacity"], "effective_on": lim["effective_on"],
                "reason": lim["reason"],
            } if lim else None),
            "video_segments": video_by_delivery.get(c["deliveries"][0], []) if c["deliveries"] else [],
        })

    result = {
        "case_id": case_id,
        "as_of": as_of,
        "metric": metric,
        "cohorts": out_cohorts,
        "scopes": scopes,
        "ab_tests": ab_rows,
        "video": videos,
    }
    if trace is not None:
        trace.append({
            "tool": "query_campaign_metrics",
            "args": {"case_id": case_id, "as_of": as_of},
            "result": {"cohorts": len(out_cohorts), "ab_tests": len(ab_rows), "scope_ids": scope_ids},
        })
    return result


def explain_ab_tests(ab_rows: list[dict], metrics: dict) -> list[dict]:
    """Group A/B rows into comparisons enriched with each arm's settled metrics."""
    by_cmp: dict[str, list[dict]] = {}
    for r in ab_rows:
        by_cmp.setdefault(r["comparison_id"], []).append(r)
    cohort_by_delivery = {}
    for c in metrics["cohorts"]:
        for did in c["deliveries"]:
            cohort_by_delivery[did] = c
    out = []
    for cmp_id, rows in by_cmp.items():
        arms = []
        for r in rows:
            c = cohort_by_delivery.get(r["delivery_id"], {})
            arms.append({
                "arm_id": r["arm_id"],
                "delivery_id": r["delivery_id"],
                "ad_variant_id": c.get("ad_variant_id"),
                "scope_id": c.get("scope_id"),
                "spend_usd": c.get("spend_usd"),
                "qualifying_outcomes": c.get("qualifying_outcomes"),
                "cost_per_outcome": c.get("cost_per_outcome"),
                "secondary_value": (c.get("secondary") or {}).get("value"),
                "secondary_status": (c.get("secondary") or {}).get("status"),
                "secondary_meets": (c.get("secondary") or {}).get("meets_limit"),
                "changed_element": r["changed_element"],
                "held_fixed": r["held_fixed"],
                "reported_on": r["reported_on"],
            })
        out.append({"comparison_id": cmp_id, "arms": arms})
    return out


# --------------------------------------------------------------------------- #
# Full case pack
# --------------------------------------------------------------------------- #
def build_case_pack(case_id: str, inspect_media: bool = True, trace: list | None = None) -> dict:
    """Assemble everything a planner needs for one case."""
    trace = trace if trace is not None else []
    req = get_request(case_id)
    req = dict(req)
    req["_unit_values"] = parse_unit_values(req.get("question"))
    case = get_case_and_brief(case_id, req["campaign_id"], trace)
    metrics = query_campaign_metrics(case_id, req["as_of"], req, trace)
    comparisons = explain_ab_tests(metrics["ab_tests"], metrics)
    creatives = []
    if inspect_media:
        seen = set()
        for c in metrics["cohorts"]:
            ad = next((a for a in case["ads"] if a["ad_id"] == c["ad_variant_id"]), None)
            if ad and ad["ad_id"] not in seen:
                seen.add(ad["ad_id"])
                creatives.append(inspect_creative_asset(ad, trace))
    return {"request": req, "case": case, "metrics": metrics, "comparisons": comparisons,
            "creatives": creatives, "trace": trace}


# --------------------------------------------------------------------------- #
# Deterministic allocator (fallback and audit yardstick)
# --------------------------------------------------------------------------- #
def cohort_index(pack: dict) -> dict[tuple[str, str], dict]:
    """Map (ad, scope) to its cohort."""
    return {(c["ad_variant_id"], c["scope_id"]): c for c in pack["metrics"]["cohorts"]}


def fundable(cohort: dict, req: dict) -> bool:
    """True when this cohort may be funded.

    The client's own ad, an eligible scope, a settled secondary result that meets
    the limit, and a confirmed sample that reaches any stated minimum.
    """
    if cohort["ad_source"] == "peer" or not cohort["eligible_scope"]:
        return False
    outcomes = cohort.get("qualifying_outcomes") or 0
    if not outcomes or outcomes < min_confirmed_outcomes(req.get("question")):
        return False
    sec = cohort.get("secondary") or {}
    if sec.get("status") == "pending" or sec.get("value") is None:
        return False
    return sec.get("meets_limit") is not False


def _projected_outcomes(cohort: dict, amount: float) -> float:
    """Outcomes a spend of ``amount`` should produce, capped by settled capacity."""
    spend = cohort.get("spend_usd") or 0
    projected = amount * (cohort.get("qualifying_outcomes") or 0) / spend if spend else 0.0
    cap = (cohort.get("ad_limit") or {}).get("remaining_capacity")
    return min(projected, float(cap)) if cap is not None else projected


def _net_value(projected: float, amount: float, cohort: dict, req: dict) -> float:
    unit_values = req.get("_unit_values") or {}
    value = float(unit_values.get(cohort["ad_variant_id"], req.get("outcome_value_usd") or 0))
    incentive = float(req.get("incentive_cost_usd") or 0)
    return projected * value - amount - projected * incentive


def objective_score(cohort: dict, req: dict, amount: float) -> float:
    """Projected value of funding ``amount`` into a cohort. Higher is better.

    Callers pass ``amount=1.0`` so the score ranks placements by value per dollar.
    """
    projected = _projected_outcomes(cohort, amount)
    objective = req.get("objective")
    if objective == "net_value":
        return _net_value(projected, amount, cohort, req)
    if objective == "max_confirmed_outcomes":
        return projected
    cpo = cohort.get("cost_per_outcome")
    return -float(cpo) if cpo is not None else -1e9


def _room(cohort: dict, remaining: float, scope_spent: dict[str, float],
          ad_spent: dict[str, float]) -> float:
    """Money this cohort can still take: budget left, scope cap and ad limit."""
    room = remaining
    if cohort["scope_cap_usd"] is not None:
        room = min(room, float(cohort["scope_cap_usd"]) - scope_spent.get(cohort["scope_id"], 0))
    limit = (cohort.get("ad_limit") or {}).get("max_spend_usd")
    if limit is not None:
        room = min(room, float(limit) - ad_spent.get(cohort["ad_variant_id"], 0))
    return room


def _ranked(pack: dict) -> list[tuple[float, dict]]:
    """Fundable cohorts, best value per dollar first."""
    req = pack["request"]
    ranked = [(objective_score(c, req, 1.0), c) for c in pack["metrics"]["cohorts"] if fundable(c, req)]
    ranked.sort(key=lambda item: item[0], reverse=True)
    return ranked


def fill_budget(allocations: list[dict], pack: dict) -> tuple[list[dict], int]:
    """Top up a partial plan so no dollar is stranded under a cap.

    Keeps the caller's allocations and adds the best remaining placements until
    the budget or the eligible room runs out.
    """
    req = pack["request"]
    budget = float(req["budget_usd"])
    merged: dict[tuple[str, str], int] = {
        (a["ad_variant_id"], a["scope_id"]): int(a["allocation_usd"]) for a in allocations}
    scope_spent: dict[str, float] = {}
    ad_spent: dict[str, float] = {}
    for (ad_id, scope_id), amount in merged.items():
        scope_spent[scope_id] = scope_spent.get(scope_id, 0) + amount
        ad_spent[ad_id] = ad_spent.get(ad_id, 0) + amount
    remaining = budget - sum(merged.values())

    while remaining >= 1:
        changed = False
        for _, c in _ranked(pack):
            amount = int(_room(c, remaining, scope_spent, ad_spent))
            if amount < 1:
                continue
            key = (c["ad_variant_id"], c["scope_id"])
            merged[key] = merged.get(key, 0) + amount
            scope_spent[c["scope_id"]] = scope_spent.get(c["scope_id"], 0) + amount
            ad_spent[c["ad_variant_id"]] = ad_spent.get(c["ad_variant_id"], 0) + amount
            remaining -= amount
            changed = True
            if remaining < 1:
                break
        if not changed:
            break

    out = [{"ad_variant_id": ad_id, "scope_id": scope_id, "allocation_usd": amount}
           for (ad_id, scope_id), amount in merged.items() if amount > 0]
    if single_block_requested(req.get("question")) and len(out) > 1:
        out = [max(out, key=lambda a: plan_value([a], pack))]
    return out, int(round(budget - sum(a["allocation_usd"] for a in out)))


def plan_value(allocations: list[dict], pack: dict) -> float:
    """Projected objective value of a plan, comparable across plans."""
    req = pack["request"]
    idx = cohort_index(pack)
    total = 0.0
    for a in allocations:
        c = idx.get((a["ad_variant_id"], a["scope_id"]))
        if not c or not c.get("spend_usd"):
            continue
        amount = float(a["allocation_usd"])
        projected = _projected_outcomes(c, amount)
        total += _net_value(projected, amount, c, req) if req.get("objective") == "net_value" else projected
    return total


def deterministic_plan(pack: dict) -> list[dict]:
    """Greedy best-first allocation that respects caps and guardrails.

    The most efficient placement takes money first, up to its cap, then the next.
    """
    req = pack["request"]
    remaining = float(req["budget_usd"])
    scope_spend: dict[str, float] = {}
    ad_spend: dict[str, float] = {}
    picks: list[dict] = []
    for _, c in _ranked(pack):
        amount = int(_room(c, remaining, scope_spend, ad_spend))
        if amount < 1:
            continue
        picks.append({"ad_variant_id": c["ad_variant_id"], "scope_id": c["scope_id"],
                      "allocation_usd": amount})
        remaining -= amount
        scope_spend[c["scope_id"]] = scope_spend.get(c["scope_id"], 0) + amount
        ad_spend[c["ad_variant_id"]] = ad_spend.get(c["ad_variant_id"], 0) + amount
        if remaining < 1 or single_block_requested(req.get("question")):
            break
    return picks
