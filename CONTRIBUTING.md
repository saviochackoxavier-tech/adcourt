# Contributing to AdCourt

Thanks for your interest. This guide keeps changes reviewable and the decision
logic trustworthy.

## Before you start

* Open an issue for a bug or a design change before writing a large patch.
* Do not commit data, keys or generated outputs. `.env` and a local `dataset/`
  folder are ignored by git and remain read-only inputs.

## Setup

```bash
git clone https://github.com/saviochackoxavier-tech/adcourt.git
cd adcourt
# Fetch the challenge dataset locally (not included in this repository)
git clone --depth 1 https://github.com/interviewstreet/hackerrank-orchestrate-december26.git ../adcourt-dataset
cp -r ../adcourt-dataset/dataset ./dataset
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

## Workflow

1. Fork the repository and create a branch: `feat/short-name` or `fix/short-name`.
2. Make one focused change.
3. Run the checks below.
4. Open a pull request that states the problem, the change, and the evidence you
   used to validate it.

## Checks before a pull request

```bash
# 1. Sample evaluation: schema, budget, guardrails, allocation agreement, judge
python code/eval.py

# 2. Deterministic audit of a generated batch
python code/audit_math.py

# 3. Ten-persona acceptance test
python code/uat_suite.py
```

A pull request should not lower the sample score, and `audit_math.py` must report
zero issues. Paste the three summaries into the pull request.

If your change touches the allocator or the auditor, also run a small batch:

```bash
python code/main.py --limit 20 --no-resume --out /tmp/check.csv
python code/evaluate_run.py --output /tmp/check.csv
```

## Code style

* **Type hints** on every public function, and a one-line docstring that says
  what the function returns.
* **Pydantic models** for anything the model returns. Never parse model output by
  hand.
* **Parameterised SQL only.** Use `?` placeholders. The one exception is a
  generated list of placeholders such as `?,?,?`.
* **Read-only databases.** Keep the `mode=ro` URI.
* **Numbers come from code, not from the model.** If a value appears in the
  output, a function in `tools.py` must compute it.
* **No case-specific logic.** Do not branch on a `case_id` or a campaign name.
  Add a general rule that applies to any case with the same property.
* Keep functions under roughly 60 lines. Split the tool layer, the agent loop and
  the formatter rather than growing one file.
* Format with 4 spaces, keep lines under 120 characters, and use `snake_case`.

## Adding a tool

1. Add it to `code/tools.py` with a docstring and a type hint.
2. Append its call and result to the `trace` list so the evaluator can audit it.
3. Update `code/README.md` with the new tool and its inputs.
4. Add a check to `code/audit_math.py` if the tool can change an allocation.

## Reporting security issues

Follow `SECURITY.md`. Do not open a public issue for a vulnerability.

## Code of conduct

Participation is covered by `CODE_OF_CONDUCT.md`.
