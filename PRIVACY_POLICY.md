# Privacy policy

AdCourt runs on your computer. This policy describes what it reads, what leaves
the machine, and what it keeps.

## Local-first processing

* All campaign data stays local: `dataset/*.sqlite`, `dataset/marketing_requests.csv`,
  `dataset/campaign_briefs/` and `dataset/media/`.
* Databases are opened read-only. AdCourt never changes supplied data.
* Allocation maths, guardrail checks, budget reconciliation, evaluation scoring
  and report writing all run in the local Python process.
* The generated plans stay in `output.csv` on your disk.

## Data sent to the model provider

AdCourt calls the Google Gemini API for three tasks:

1. **Planning.** A compact case pack is sent: the request question, the campaign
   brief, scope descriptions, aggregate performance figures, ad copy, and any
   creative description.
2. **Creative inspection.** One image, or up to three video keyframes, plus the
   ad copy.
3. **Evaluation and UAT.** A sample of generated plans and their evidence, used
   only by `code/eval.py` and `code/uat_suite.py`.

What is **not** sent:

* Raw database files or the whole dataset.
* Local file paths, usernames or machine names.
* API keys, environment dumps or logs.
* Anything not needed for the current case.

## Personal data

The supplied dataset is synthetic. It contains campaign records, markets,
audience descriptions and ad creatives. It does not contain names, addresses,
phone numbers, emails, payment data or other personal identifiers.

AdCourt does not collect personal data, does not build profiles, and has no
analytics, telemetry or crash reporting.

## Retention

* **On your machine:** `output.csv`, `code/traces/`, `code/.cache/` and the
  reports remain until you delete them. The cache stores model output only
  (creative descriptions and plan text), never credentials.
* **At the provider:** prompts and responses are handled under the terms of your
  Google API account and its data-use settings. AdCourt does not control that
  retention. Review your provider's terms before you send sensitive material.
* **This repository:** AdCourt uploads nothing. The generated `output.csv` and
  trace archives are local files that you choose to submit or publish.

## Deleting local data

```bash
rm -rf code/.cache code/traces output.csv
```

Removing `.env` removes the local credential. Revoke the key at the provider if
it was shared.

## Cookies, tracking and third parties

AdCourt is a command-line tool. It sets no cookies, uses no tracking pixels, and
contacts only the model endpoint you configure. There are no other third-party
services.

## Changes

This policy is versioned with the code. A change that widens data collection
will be described in the commit message and in this file.
