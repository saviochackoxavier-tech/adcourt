"""AdCourt batch entry point.

Usage:
    python code/main.py                 # full 500-row scored run -> output.csv
    python code/main.py --limit 5       # smoke test
    python code/main.py --input dataset/sample_marketing_requests.csv

The runner is resumable: each finished case is cached under code/.cache/run/
so a rate-limit interruption never loses work.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agents  # noqa: E402
import tools  # noqa: E402

COLUMNS = [
    "case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
    "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale",
]

CACHE = tools.CACHE_DIR / "run"
TRACES = tools.ROOT / "code" / "traces"
_lock = threading.Lock()


def run_one(case_id: str, inspect_media: bool, resume: bool) -> dict:
    cache_file = CACHE / f"{case_id}.json"
    if resume and cache_file.exists():
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        data["cached"] = True
        return data
    result = agents.run_case(case_id, inspect_media=inspect_media)
    payload = {
        "row": result["row"],
        "usage": result["usage"],
        "violations": result["violations"],
        "trace": result["trace"],
    }
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default=str(tools.DATASET / "marketing_requests.csv"))
    ap.add_argument("--out", default=str(tools.ROOT / "output.csv"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=5)
    ap.add_argument("--no-media", action="store_true", help="skip vision inspection")
    ap.add_argument("--no-resume", action="store_true")
    ap.add_argument("--traces", action="store_true", help="write per-case trace files")
    ap.add_argument("--cases-file", default="", help="text file with one case_id per line")
    args = ap.parse_args()

    requests = pd.read_csv(args.input)
    if args.cases_file:
        wanted = {line.strip() for line in Path(args.cases_file).read_text().splitlines() if line.strip()}
        requests = requests[requests["case_id"].isin(wanted)]
    if args.limit:
        requests = requests.head(args.limit)
    case_ids = list(requests["case_id"])
    CACHE.mkdir(parents=True, exist_ok=True)
    TRACES.mkdir(parents=True, exist_ok=True)

    started = time.time()
    rows: dict[str, dict] = {}
    usage_totals = {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "thought_tokens": 0}
    failures = 0
    done = 0

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_one, cid, not args.no_media, not args.no_resume): cid for cid in case_ids}
        for fut in as_completed(futures):
            cid = futures[fut]
            try:
                payload = fut.result()
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"[fail] {cid}: {type(exc).__name__}: {exc}", flush=True)
                continue
            rows[cid] = payload["row"]
            u = payload.get("usage") or {}
            for k in usage_totals:
                usage_totals[k] += int(u.get(k, 0) or 0)
            if args.traces:
                (TRACES / f"{cid}.json").write_text(
                    json.dumps({"case_id": cid, "trace": payload["trace"], "row": payload["row"],
                                "violations": payload.get("violations", [])}, ensure_ascii=False, indent=1),
                    encoding="utf-8")
            with _lock:
                done += 1
                if done % 25 == 0 or done == len(case_ids):
                    print(f"  {done}/{len(case_ids)} cases  {time.time() - started:.0f}s", flush=True)

    # Write output.csv in the request order.
    out_path = Path(args.out)
    with out_path.open("w", encoding="utf-8", newline="\n") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        writer.writeheader()
        for cid in case_ids:
            if cid in rows:
                writer.writerow(rows[cid])

    summary = {
        "input": args.input,
        "cases": len(case_ids),
        "written": len(rows),
        "failures": failures,
        "elapsed_s": round(time.time() - started, 1),
        "usage": usage_totals,
        "model": agents.MODEL,
    }
    (tools.ROOT / "code" / ".cache" / "last_run.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"wrote {out_path}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
