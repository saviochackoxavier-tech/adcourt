# Token usage and cost

Run: `C:\Users\user\.config\freebuff-desktop\local-projects\4f8a02e6-e78e-40b1-a306-24d9ec1783c4\repo\dataset\marketing_requests.csv` — 500 rows written, 0 failures, 1.5s.

| Model provider | Model | Calls | Input tokens | Output tokens | Total tokens |
| --- | --- | --- | --- | --- | --- |
| Google (Gemini API) | gemini-3.5-flash-lite | 505 | 1,068,912 | 208,873 | 1,277,785 |

* Planner and judge calls: 500. Vision creative-inspection calls: 5 (cached per media file, so each asset is paid for once).

## Averages

* Requests in the run: 500
* Total tokens: 1,277,785
* Average tokens per request: 2,556
* Estimated total cost: $0.1904
* Estimated cost per request: $0.0004

## Assumptions

* Input price $0.10 per 1M tokens, output price $0.40 per 1M tokens, standard tier.
* Thinking tokens are counted as output tokens.
* Vision call token counts are not reported by the cache, so the table counts their requests but not their tokens; the text-token totals are therefore a lower bound.
