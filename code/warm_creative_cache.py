"""Warm the creative cache for every ad with a media file.

A full batch calls the vision model once per unique asset. Warming first means
the planning pass reads cached descriptions, so a rate limit cannot silently
leave an ad described only by its copy.

Usage:
    python code/warm_creative_cache.py
"""

from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tools  # noqa: E402


def main() -> int:
    ads = [a for a in tools.query("ads", "SELECT * FROM ads") if a.get("media_path")]
    done = {"ok": 0, "copy_only": 0, "skipped": 0}

    def one(ad: dict) -> str:
        report = tools.inspect_creative_asset(ad)
        if report["media_kind"] == "none" and not report["visual_elements"]:
            return "skipped"
        return "ok" if report["visual_elements"] else "copy_only"

    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, result in enumerate(pool.map(one, ads), 1):
            done[result] += 1
            if i % 10 == 0 or i == len(ads):
                print(json.dumps({"processed": i, **done}), flush=True)

    cached = len(list((tools.CACHE_DIR / "creative").glob("*.json")))
    summary = {"ads_with_media": len(ads), "cached_reports": cached, **done}
    (tools.CACHE_DIR / "warm_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0 if done["copy_only"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
