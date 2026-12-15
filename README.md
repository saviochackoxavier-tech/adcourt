# AdCourt — Adversarial Multi-Agent Marketing Budget Allocation

An autonomous decision-support engine that tells a marketing agency where the
next dollar should go, and proves it with the evidence available on the decision
date.

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini-3.5%20Flash%20Lite-4285F4?logo=google&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-read--only-003B57?logo=sqlite&logoColor=white)
![Pydantic](https://img.shields.io/badge/Pydantic-v2-E92063?logo=pydantic&logoColor=white)
![Agents](https://img.shields.io/badge/Architecture-planner%20%2B%20auditor-6E56CF)
![License](https://img.shields.io/badge/License-MIT-2EA043)

> Built for the **HackerRank Orchestrate — December 2026** challenge,
> *"Are the Campaigns Working?"*: 30 client campaigns, 500 scored requests, one
> plan per request.

---

## What is AdCourt?

AdCourt is a multi-agent system that reviews a marketing request and returns a
budget plan: which ads to fund, in which markets, for how much, what to leave
unallocated, which metrics support the call, which creative to change, and which
test would settle the open question.

It reads four kinds of evidence:

| Evidence | Source |
| --- | --- |
| Structured telemetry | 8 SQLite databases (delivery, outcomes, secondary checks, A/B arms, video segments, caps, scopes, ads) |
| Client intent | 30 campaign briefs (goal, qualifying outcome, budget, deadline) |
| Creative | Ad copy, CTA labels, still images and video files |
| Request | `as_of` cutoff, budget, objective, secondary metric and limit |

The engine runs locally. External calls go to the Gemini API for reasoning, and
for image or keyframe description when that path runs. Every number in the output
comes from SQLite, never from the model.

---

## The problem, and how AdCourt solves it

**The problem.** Marketing allocation tools fail in four predictable ways:

1. They maximise the primary metric and ignore the **secondary guardrail** —
   return rates, cancellations, dealer no-shows, failed fulfilment. The campaign
   looks cheap and loses money after returns.
2. They read **records published after the decision date**. A report that lands
   tomorrow cannot justify a booking today.
3. They treat a **pending cohort** as if it were settled evidence, so a market
   with "results still coming in" gets funded.
4. They read a creative's copy and never look at the **image or the opening
   seconds**, so the ad that drives low-intent installs looks like the winner.

**How AdCourt solves it.**

**Adversarial separation of duties.** The Planner proposes; a separate Auditor
verifies against the raw tool output. Proposals that break a cap, miss a
guardrail, rely on pending evidence, or ignore a stated sample minimum are
rejected, and the money returns to `unallocated_budget_usd`. The Planner never
writes the final row.

**Creative inspection, with a stated limit.** `inspect_creative_asset` can send
the ad image, or three evenly spaced keyframes from the video, to a vision model
together with the copy and CTA. It returns visual elements, on-screen text,
placement compliance notes and a guardrail-risk flag. Video segment rows add the
timestamp range where viewers drop off or click.

That path is fixed and works, but it is **not** what produced most of the
submitted `output.csv`. See [Vision coverage](#vision-coverage-in-this-outputcsv):
only **6 of 500 rows** were planned with a real image or video description. The
other 494 used ad copy and CTA text only.

**Deterministic maths and temporal guardrails.** Every query filters on
`as_of`. Cost per outcome, net value and secondary rates are recomputed from
records, not described by the model. Whole-outcome projections use `math.floor`.
A stated minimum sample ("at least 9 confirmed outcomes") is a hard threshold.
A single-block request funds exactly one placement.

---

## Core features

- **3-stage adversarial loop** — Planner → Auditor → Pydantic formatter, with the
  full prompt and response of each stage stored in the trace.
- **Read-only tool layer** — `get_case_and_brief`, `query_campaign_metrics`,
  `inspect_creative_asset`, each with a documented signature and a trace entry.
- **Deterministic allocator as a yardstick** — if the draft's projected value
  falls more than 2% below the greedy optimum, the Auditor records
  `auditor_rebalanced` and uses the stronger plan.
- **Vision cache and checkpointed batch** — 500 cases, resumable per case, with
  a shared rate limiter and exponential backoff for the free tier.
- **Evaluation harness** — `code/eval.py` (deterministic checks + 1–5 LLM judge)
  and `code/audit_math.py` (independent recomputation of every submitted row).
- **10-persona UAT** — `code/uat_suite.py` replays real plans to ten stakeholder
  lenses and fails on any score below 4.
- **Facts first rationale** — the rationale sentence is composed from the
  audited plan, so it cannot describe an allocation that was not made.

---

## System architecture

```mermaid
flowchart TD
    subgraph IN[Inputs]
        R[marketing_requests.csv<br/>case_id · as_of · budget · objective]
        DB[(8 SQLite DBs<br/>read-only mode=ro)]
        B[campaign_briefs/]
        M[media/ images and video]
    end

    subgraph TOOLS[Deterministic tool layer]
        T1[get_case_and_brief<br/>scopes · caps · eligibility]
        T2[query_campaign_metrics<br/>delivery · outcomes · secondary · A/B · video]
        T3[inspect_creative_asset<br/>image or keyframes<br/>used by 6 of 500 rows]
        C[[creative cache<br/>per media file]]
    end

    subgraph AGENTS[Adversarial agents]
        P[Planner<br/>Gemini structured JSON]
        A{Auditor<br/>caps · cutoff · guardrails<br/>abstention · block rule · budget}
        D[Deterministic allocator<br/>greedy value per dollar]
        F[Pydantic formatter<br/>facts-first rationale]
    end

    subgraph OUT[Outputs]
        O[output.csv<br/>500 plans]
        E[eval_report.json<br/>audit_report.json<br/>uat_report.json]
        TR[traces/ per case]
        Z[code.zip · chat_transcript.zip]
    end

    R --> T1
    DB --> T1
    DB --> T2
    B --> T1
    M --> T3
    T3 --> C
    T1 --> P
    T2 --> P
    T3 --> P
    P --> A
    D --> A
    A -->|rejected or over cap| D
    A --> F
    F --> O
    F --> TR
    O --> E
    TR --> Z
```

---

## Repository structure

```text
.
├── README.md                  ← you are here
├── LICENSE                    ← MIT, 2026 Savio Chacko Xavier
├── SECURITY.md                ← read-only isolation, path safety, prompt sandboxing
├── PRIVACY_POLICY.md          ← local-first data handling
├── CONTRIBUTING.md            ← workflow, style, required checks
├── CODE_OF_CONDUCT.md         ← Contributor Covenant v2.1
├── requirements.txt           ← pinned dependencies
├── .env.example               ← key template, no secret
├── AGENTS.md                  ← challenge transcript format
├── problem_statement.md       ← challenge contract
├── SUBMISSION.md              ← upload artifact rules
├── dataset/                   ← not included; fetch from HackerRank locally (see Quickstart)
└── code/
    ├── main.py                ← batch runner, cache, output.csv, traces
    ├── tools.py               ← read-only SQL tools, creative inspection, allocator
    ├── agents.py              ← Planner prompt, Auditor, formatter
    ├── pace.py                ← shared rate limiter
    ├── eval.py                ← sample checks + LLM judge
    ├── evaluate_run.py        ← one verdict per scored case
    ├── audit_math.py          ← independent maths and schema audit
    ├── uat_suite.py           ← 10-persona acceptance test
    ├── warm_creative_cache.py ← inspect every ad's media once, before a batch
    ├── report_usage.py        ← token and cost report
    ├── requirements.txt
    ├── README.md              ← solution-level notes
    ├── evaluation/            ← evaluation.md, usage_report.md
    └── traces/                ← one trace per scored case
```

---

## Case study 1 — Fanout two-channel rollout, `case_91`

**Context and constraints**

| Field | Value |
| --- | --- |
| Campaign | `campaign_13` — Fanout, first-time workspaces publishing to two channels |
| Request | `case_91` |
| Evidence cutoff | `as_of` = 2026-04-07 |
| Decision deadline | 2026-04-10 |
| Budget | $174 |
| Objective | `cost_per_outcome` — first verified two-channel cross-post |
| Guardrail | `two_channel_publication_failure_rate <= 12%` |

The question asks for three things at once: fund the approved rollout up to its
caps, judge whether a text-only A/B test fits the money left over, and state what
would justify a switch.

**Evidence found by the tools**

| Placement | Past spend | Outcomes | Cost per outcome | Failure rate | Limit check |
| --- | --- | --- | --- | --- | --- |
| `ad_58` on `scope_313` (US Eastern, cap $101) | $109.00 | 26 | **$4.19** | 9.43% (5 of 53) | pass |
| `ad_61` on `scope_314` (US Pacific, cap $64) | $109.00 | 20 | **$5.45** | 10.00% (5 of 50) | pass |

Both placements clear the limit, so both can be funded. `ad_58` is the cheaper
of the two per confirmed outcome.

**Decision and maths**

```json
[{"ad_variant_id": "ad_58", "scope": {"scope_id": "scope_313"}, "allocation_usd": 83},
 {"ad_variant_id": "ad_61", "scope": {"scope_id": "scope_314"}, "allocation_usd": 64}]
```

* `ad_58` fills the remaining room under the US Eastern cap after the cheaper
  placement is ranked first: $83.
* `ad_61` takes the full US Pacific cap: $64.
* Allocated $147 of $174, so `unallocated_budget_usd = 27`.
* Test cost is checked against what is left: two arms at the $24 media minimum is
  $48, but only $27 remains, so the plan reports `fits_budget: false` and
  `fits_deadline: true` instead of pretending the test fits.
* Creative recommendation: replace the `ad_58` copy with a text-only workspace
  prompt variation, citing the exact lines `"Schedule a test post"` and
  `"Open on the calendar"`.
* **Source of that recommendation:** the copy. Neither `ad_58` nor `ad_61` has a
  media file (`media_kind = none`), so there was no image or video to inspect for
  this case.

**What would change the plan**

* If a text-only prompt variation matches `ad_58`'s $4.19 per confirmed outcome
  while the failure rate stays at or below 12%, switch the rollout preference to
  the variant.
* If `ad_61`'s failure rate rises above 12%, its $64 is returned to
  `unallocated_budget_usd`.
* If the remaining $27 grows past $48 — for example a smaller rollout — the
  two-arm test becomes affordable and the plan flips `fits_budget` to true.

---

## Case study 2 — Stripe Payment Link, `case_429`

**Context and constraints**

| Field | Value |
| --- | --- |
| Campaign | `campaign_23` — Stripe, first completed Payment Link checkout in test mode |
| Request | `case_429` |
| Evidence cutoff | `as_of` = 2026-10-23 |
| Decision deadline | 2026-10-26 |
| Budget | $140 |
| Objective | `cost_per_outcome` — merchant's first completed checkout on the assigned link |
| Guardrail | `first_attempt_assigned_test_link_share >= 94%` (a **floor**, not a ceiling) |

The question says: spend only if both safety checks pass, and the audited rate
must be at least 94%. This is a case where the correct answer is to spend
nothing.

**Evidence found by the tools**

| Placement | Past spend | Outcomes | Cost per outcome | Audited share | Limit check |
| --- | --- | --- | --- | --- | --- |
| `ad_107` on `scope_548` (US Eastern, cap $140) | $479.85 | 115 | $4.17 | 93 of 100 = **93.0%** | **fails** the 94% floor |
| `ad_108` on `scope_548` (US Eastern, cap $140) | $479.85 | 85 | $5.65 | 92 of 100 = **92.0%** | **fails** the 94% floor |

`ad_107` is the cheaper ad and would win on cost per outcome alone. The guardrail
is a floor, so a lower number is worse. Both ads miss it, by one and two audited
merchants respectively.

**Decision and maths**

```json
[]
```

`allocated = 0`, `unallocated_budget_usd = 140`.

The Auditor refuses both placements. The rationale is generated from the audited
plan: *"No placement met the evidence bar, so the full $140 stays unallocated."*
The metrics rows are still written, with `meets_limit: false` on both, so a
reviewer can see exactly why the budget stayed put.

**What would change the plan**

* `ad_107` sits at 93 of 100 audited merchants. **One** reclassification of a
  corrected retry as a first attempt makes it 94 of 100 = 94.0%, which clears the
  floor. At that point the $140 is released to `ad_107` at $4.17 per outcome.
* If a later audit window reports a denominator above 100, the required count
  scales: 94% of 150 merchants needs 141 first attempts.
* If the client relaxes the floor below 93%, `ad_107` can be funded immediately
  and `ad_108` stays excluded at 92%.

---

## Quickstart

### Get the dataset

`dataset/` is **not included** in this repository. It is supplied by HackerRank
for the Orchestrate challenge, and its use is governed by HackerRank's terms.
Clone the official challenge repository and copy its `dataset/` folder to the
repository root:

```bash
git clone --depth 1 https://github.com/interviewstreet/hackerrank-orchestrate-december26.git ../adcourt-dataset
cp -r ../adcourt-dataset/dataset ./dataset
```

The local `dataset/` folder is ignored by git. Do not commit it.

### Install

```bash
python -m venv .venv
# Windows
.venv\Scripts\pip install -r requirements.txt
# macOS / Linux
.venv/bin/pip install -r requirements.txt
```

Create `.env` at the repository root:

```
GEMINI_API_KEY=your_gemini_api_key_here
```

`gemini-3.5-flash-lite` is the default model because `gemini-2.5-flash` is
retired for new API keys. Override it with `GEMINI_MODEL`.

### One case

```bash
python -c "import sys; sys.path.insert(0,'code'); import agents; \
print(agents.run_case('case_91')['row']['rationale'])"
```

### Sample validation

```bash
python code/eval.py            # sample checks + LLM judge (saved report: 12 cases)
```

Writes `code/eval_report.json` and prints the deterministic checks plus the
judge axes.

### Full batch

```bash
python code/main.py --traces --workers 5
```

Writes `output.csv` at the repository root and `code/traces/<case_id>.json` per
case. The run is resumable; `--no-resume` forces a clean pass. The free tier
allows 15 requests per minute, so the client paces itself.

### Audit the run

```bash
python code/audit_math.py      # recompute all 500 rows from SQLite
python code/evaluate_run.py    # one verdict per scored case
python code/uat_suite.py       # 10 personas × 3 cases
python code/report_usage.py    # tokens and cost
```

### Ten-persona UAT

```bash
python code/uat_suite.py
```

The suite fails if any persona averages below 4.5 or any case scores below 4.
Results land in `code/uat_report.json`.

---

## Results from the submitted run

| Check | Result |
| --- | --- |
| Deterministic audit (`audit_math.py`) | 500 of 500 cases, 0 issues, 0 warnings |
| Per-case verdicts (`evaluate_run.py`) | 500 PASS |
| Sample evaluation (12 cases) | 98.5 overall; 12 of 12 exact allocations |
| Ten-persona UAT | 5.0 average, 0 defects, passed |
| Output contract | 500 rows, 8 columns, 0 empty cells, UTF-8, LF |
| Rows planned with a real image or video description | **6 of 500** |
| Rows planned from ad copy and CTA only | **494 of 500** |
| Rows with a creative recommendation | 158, of which **2** used a real description |

### Vision coverage in this `output.csv`

| Row group | Cases | What the creative notes are based on |
| --- | --- | --- |
| Vision-backed | 6 (`case_36`, `case_37`, `case_38`, `case_41`, `case_43`, `case_46`) | A real image or video keyframe description from the vision model |
| Copy-only | 494 | The ad copy, CTA label and video segment counts; no image or frame description |

The 500-case run that wrote this file started before the vision client bug was
fixed. The creative cache now holds 206 successful reports and 0 failures, so a
clean re-run would use a real description for every ad that has media. It has not been re-run, because the
free tier allows 500 model requests per day and the re-run needs all 500 for
planning alone. Nothing in this table changes the allocations: the Auditor
computes every number from SQLite, and the creative text only supports the
recommendation field.

## Limitations

* **Vision coverage is partial in the submitted file.** 6 of 500 rows used a real
  image or video description; 494 used copy only. The vision path is fixed and
  the cache for all 213 ads is warm, so `python code/main.py --traces --no-resume`
  would describe every ad from its media. That re-run needs 500 model requests,
  which is the whole free-tier daily budget, so it waits for a fresh quota day.
* **6 of the ads in the catalog have no media file**, so ad copy is their only
  creative evidence in any run. `case_91` in this README is one of them.
* **Nondeterminism.** Planning runs at `temperature=0.2`. Allocation amounts stay
  stable because the Auditor enforces caps and conservation, but rationale
  wording can differ between runs.
* **Synthetic data.** The supplied performance figures are synthetic. Nothing in
  this repository is a real client result.

## License

MIT — see [LICENSE](LICENSE). Copyright (c) 2026 Savio Chacko Xavier.

The challenge dataset under `dataset/` is not included in this repository. It
is supplied by HackerRank for the Orchestrate challenge and is governed by
HackerRank's terms. The MIT licence covers only the AdCourt code and
documentation.
