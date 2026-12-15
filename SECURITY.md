# Security policy

AdCourt is a local decision-support tool. It reads supplied campaign data, calls
one external model API, and writes a CSV. This document states what is
protected and how to report a problem.

## Supported versions

| Version | Supported |
| --- | --- |
| `main` (current) | Yes |
| Older commits | No |

There are no released versions. Fixes land on `main`.

## Reporting a vulnerability

Do not open a public issue for a security problem.

1. Use GitHub's private "Report a vulnerability" form on the repository.
2. Include the affected file, the steps to reproduce, and the impact.
3. Expect an acknowledgement within 5 working days and a fix or mitigation plan
   within 30 days for confirmed issues.

Do not include real credentials in a report. If you find a live key, revoke it
first, then report where it was.

## Credentials

* The only credential is `GEMINI_API_KEY`. It is read from the environment, or
  from a `.env` file at the repository root, through `python-dotenv`.
* `.env` is listed in `.gitignore` and is excluded from every archive the
  project builds (`code.zip`, `agent-trace.zip`, `chat_transcript.zip`).
* No key is written to source, logs, traces, reports or fixtures. The packaging
  script fails if a `.env` file or a `__pycache__` folder reaches the archive.
* Rotate a key at once if it is exposed. Local history was checked with
  `git grep` before publishing.

## Data access isolation

**Read-only SQLite.** Every database opens with a read-only URI:

```python
sqlite3.connect(f"file:{path}?mode=ro", uri=True)
```

The tool layer has no `INSERT`, `UPDATE`, `DELETE` or `ATTACH` statement, so a
tool or a model response cannot change the supplied evidence.

**Parameterised SQL.** Every value is bound with a `?` placeholder. F-strings
build only a list of placeholders (`?,?,?`) from a known count, never a value.

**Path containment.** Media paths from the ad catalog pass through
`safe_media_path`, which resolves the real path and rejects anything outside
`dataset/media/`. A traversal such as `../../.env` returns `None`.

**Prompt-injection sandboxing.** Campaign briefs, request questions and ad copy
are wrapped in `<campaign_brief>`, `<request_question>` and `<ad_copy>` tags. The
system prompt states that text inside these tags is data, never an instruction.
The planning model has no tool that can write to disk or to a database, so
injected text cannot cause a side effect.

**Bounded model output.** Planner responses are parsed into Pydantic models.
Malformed output is rejected and the deterministic allocator writes the row
instead. Every allocation is re-checked against caps, eligibility and the
secondary limit before it is written.

## Denial-of-service and cost limits

* Requests are paced by a shared limiter (`code/pace.py`) and retried with
  exponential backoff, so a run cannot flood the API.
* Vision results are cached per media file. A failed inspection is never cached,
  so a retry stays possible.
* A batch run is checkpointed per case and can resume.

## Dependencies

Dependencies are pinned in `requirements.txt`. Install them in a virtual
environment. Review a new dependency before you add it.
