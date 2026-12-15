"""Write evaluation/usage_report.md from the last full run.

Run this after `python code/main.py --traces`.
Input prices are listed so the estimate can be checked and updated.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tools  # noqa: E402

# Assumed standard prices, USD per million tokens. Update if your tier differs.
INPUT_USD_PER_MTOK = 0.10
OUTPUT_USD_PER_MTOK = 0.40

CACHE = tools.ROOT / "code" / ".cache"
TRACES = tools.ROOT / "code" / "traces"


def main() -> int:
    summary_path = CACHE / "last_run.json"
    if not summary_path.exists():
        print("no last_run.json; run code/main.py first")
        return 1
    summary = json.loads(summary_path.read_text(encoding="utf-8"))

    vision_calls = 0
    for f in (CACHE / "creative").glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if data.get("media_kind") in {"image", "video"} and "inspection unavailable" not in (
                data.get("placement_compliance_notes") or ""):
            vision_calls += 1

    usage = summary.get("usage", {})
    cases = summary.get("cases", 0) or 1
    model_calls = int(usage.get("calls", 0))
    prompt_tokens = int(usage.get("prompt_tokens", 0))
    output_tokens = int(usage.get("output_tokens", 0))
    thought_tokens = int(usage.get("thought_tokens", 0))
    total_tokens = prompt_tokens + output_tokens + thought_tokens
    cost = (prompt_tokens / 1e6) * INPUT_USD_PER_MTOK + (
        (output_tokens + thought_tokens) / 1e6) * OUTPUT_USD_PER_MTOK

    lines = [
        "# Token usage and cost",
        "",
        f"Run: `{summary.get('input')}` — {summary.get('written')} rows written, "
        f"{summary.get('failures')} failures, {summary.get('elapsed_s')}s.",
        "",
        "| Model provider | Model | Calls | Input tokens | Output tokens | Total tokens |",
        "| --- | --- | --- | --- | --- | --- |",
        f"| Google (Gemini API) | {summary.get('model')} | {model_calls + vision_calls} | "
        f"{prompt_tokens:,} | {output_tokens + thought_tokens:,} | {total_tokens:,} |",
        "",
        f"* Planner and judge calls: {model_calls}. Vision creative-inspection calls: {vision_calls} "
        "(cached per media file, so each asset is paid for once).",
        "",
        "## Averages",
        "",
        f"* Requests in the run: {cases}",
        f"* Total tokens: {total_tokens:,}",
        f"* Average tokens per request: {total_tokens / cases:,.0f}",
        f"* Estimated total cost: ${cost:,.4f}",
        f"* Estimated cost per request: ${cost / cases:,.4f}",
        "",
        "## Assumptions",
        "",
        f"* Input price ${INPUT_USD_PER_MTOK:.2f} per 1M tokens, output price "
        f"${OUTPUT_USD_PER_MTOK:.2f} per 1M tokens, standard tier.",
        "* Thinking tokens are counted as output tokens.",
        "* Vision call token counts are not reported by the cache, so the table counts their "
        "requests but not their tokens; the text-token totals are therefore a lower bound.",
    ]
    out = tools.ROOT / "code" / "evaluation" / "usage_report.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
