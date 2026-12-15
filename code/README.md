# AdCourt — multi-agent marketing budget allocation

AdCourt reads one marketing request (`case_id`), gathers the evidence that was
available on `as_of`, and writes one plan: which ads to fund, in which scopes,
for how much, what to leave unallocated, which metrics support the call, and
which creative change or test would change the plan.

## Pipeline

```
request
  └─ tools.get_case_and_brief      brief, scopes, caps, ad catalog
  └─ tools.query_campaign_metrics  deliveries, outcomes, secondary, A/B, video  (as_of filtered)
  └─ tools.inspect_creative_asset  vision model on the image, or 3 video keyframes
        ↓  compact case pack
  └─ Planner (LLM)                 allocations, creative edits, comparisons
        ↓
  └─ Auditor                       caps, eligibility, guardrail, abstention, budget math
        ↓
  └─ Formatter                     rationale built from verified facts → CSV
```

**Vision coverage in the submitted `output.csv`:** 6 of 500 rows were planned with
real image or keyframe text; 494 used ad copy and CTA only, because that file was
written before the client-lifetime bug was fixed. The cache is correct now, so a
clean re-run describes every ad that has media.

The Planner proposes. The Auditor decides. Numbers never come from the model:
spend, outcomes, cost per outcome, the secondary rate and its limit check are
computed from SQLite rows filtered by `as_of`.

## Modules

| File | Role |
| --- | --- |
| `main.py` | batch runner, 5 workers, resumable cache, writes `output.csv` and `traces/` |
| `tools.py` | read-only SQLite tools, creative inspection, allocator, budget fill |
| `agents.py` | Planner prompt, Auditor rules, formatter, retry with backoff |
| `pace.py` | one rate limiter shared by every Gemini call in the process |
| `eval.py` | sample evaluation: deterministic checks plus a 1-5 LLM judge |
| `evaluate_run.py` | one verdict per scored case in `evaluation/evaluation.md` |
| `audit_math.py` | independent recomputation of every submitted row |
| `uat_suite.py` | ten-persona acceptance test over real plans |
| `report_usage.py` | writes `evaluation/usage_report.md` from the last run |
| `warm_creative_cache.py` | inspects every ad with media once, before a batch |

## What the agent does with comparisons

* A completed A/B row (`ab_tests.sqlite`) is joined to both arms' deliveries and
  their outcome and secondary reports. The Planner reports the comparison id, the
  real arm ids, what changed, what stayed fixed, and both arms' cost per outcome
  and secondary value, so the finding is checkable.
* When the request asks for a test, the Planner proposes one with a null
  comparison id, the single varied element, the fixed factors, and a
  `decision_rule` that names the numeric result that would change the plan.
* Video segment rows give the timestamps behind an opening-shot proposal.

## Auditor rules

1. **Eligibility.** Peer ads and ineligible scopes are never funded.
2. **Guardrails.** A placement whose secondary metric misses the limit, is
   pending, or has no usable value at the cutoff is not funded. Both `<=` and
   `>=` limits are enforced.
3. **Abstention.** No confirmed outcomes means no funding. A stated minimum
   sample ("at least 9 confirmed outcomes") is a hard threshold.
4. **Caps and blocks.** Scope `max_spend_usd`, `ad_limits.max_spend_usd`, and a
   single-block request ("book one block") all bind the plan.
5. **Conservation.** `sum(allocations) + unallocated == budget_usd`, zero
   tolerance.
6. **No stranded budget.** Money left behind by a cap is refilled with the next
   best eligible placement.
7. **Plan value.** The deterministic allocator is the yardstick. If the draft's
   projected value falls more than 2% below it, the Auditor records
   `auditor_rebalanced` and uses the stronger plan.
8. **Rationale.** The rationale is composed from the audited plan, so it can
   never describe an allocation that was not made.

## Security and data safety

* Every database opens with `file:...?mode=ro` and `uri=True`; no tool can write
  to the supplied data.
* Every SQL value uses a `?` placeholder. F-strings only build placeholder lists.
* Media paths resolve through `safe_media_path`, which rejects anything outside
  `dataset/media/`.
* The API key is read from `GEMINI_API_KEY`. No key is stored in code. `.env` is
  git-ignored and never archived.
* Campaign briefs, questions and ad copy are wrapped in `<campaign_brief>`,
  `<request_question>` and `<ad_copy>` tags, and the prompt tells the model that
  this text is data, never an instruction.

## Setup

AdCourt expects the challenge dataset at `dataset/` in the repository root. It
is not included in this repository because it belongs to HackerRank. Fetch it
locally before running the code:

```bash
git clone --depth 1 https://github.com/interviewstreet/hackerrank-orchestrate-december26.git ../adcourt-dataset
cp -r ../adcourt-dataset/dataset ./dataset
```

```bash
python -m venv .venv
# Windows
.venv\Scripts\pip install -r code/requirements.txt
# macOS / Linux
.venv/bin/pip install -r code/requirements.txt
```

Create `.env` at the repository root (never commit it):

```
GEMINI_API_KEY=<your key>
GEMINI_MODEL=gemini-3.5-flash-lite
```

`gemini-3.5-flash-lite` is the default because `gemini-2.5-flash` is retired for
new API keys. Set `GEMINI_MODEL` to any model that supports JSON response
schemas and image input.

## Reproduce `output.csv`

```bash
python code/main.py --traces
```

Writes `output.csv` at the repository root, one row per scored request, and one
trace per case in `code/traces/`. Completed cases are cached in
`code/.cache/run/`, so `--no-resume` forces a clean re-run. The free tier allows
15 requests per minute, so the client paces itself and retries with backoff.

Options: `--limit N`, `--workers 5`, `--no-media`, `--out path`.

## Check the run

```bash
python code/audit_math.py       # recompute all 500 rows from the dataset
python code/evaluate_run.py     # one verdict per scored case
python code/eval.py             # sample set against sample_output.csv
python code/uat_suite.py        # ten-persona acceptance test
python code/report_usage.py     # token and cost report
```

## Reports inside `code.zip`

* `evaluation/evaluation.md` — one verdict per scored case.
* `evaluation/usage_report.md` — model calls, tokens and cost for the run that
  produced the submitted `output.csv`.
* `audit_report.json`, `eval_report.json`, `uat_report.json` — machine-readable
  results of the three checks.
* `traces/` — raw per-case traces: tool calls, returned payloads, the full
  prompt, the planner JSON, audit checks and violations.

## Reproducibility notes

* Generation uses `temperature=0.2`, so plans can vary slightly between runs.
  Allocation amounts stay stable because the Auditor enforces caps, abstention
  and budget conservation, and the deterministic allocator is the fallback.
* Vision results are cached in `code/.cache/creative/`, keyed by media path and
  size, so a re-run does not pay for the same image twice.
* The submitted `output.csv` was produced by this pipeline. The formatter always
  composes the rationale from the audited plan, so the text cannot describe an
  allocation that was not made.
* If the key is missing or the model is unreachable, the deterministic allocator
  still writes a complete, valid row, and the trace records the fallback.
