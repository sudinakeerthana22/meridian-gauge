# Reporter specification — draft for team approval

Status: implementation supplied as a reviewable draft. No teammate approval has been obtained. Submit this file alone for approval first if following the prescribed workflow. Do not claim that review or the human usability check has happened.

## Purpose
Read saved benchmark attempts and turn them into a report answering: which tasks could move to open-weight models, what could this save, and what was not measured? All calculations use ordinary Python. No model call or API key is needed.

## Inputs
- `tasks/<task>/attempts/<model>/attempt.json`: identity, termination reason, time, tokens, recorded API cost and optional GPU hours.
- Adjacent `result.json`: strict and wording-ignored grades, runtime/setup errors and regressions.
- `tasks/<task>/task.meta.json`: dropped task and reason.
- Optional `answer_key.json`: unusable task and problems.
- Command options: baseline model folder name; optional GPU rental rate in USD/hour.
- A `PRACTICE_DATA.txt` marker automatically labels synthetic results.

## Outputs
`report.html`, `report.md`, `results.csv`, `summary.json`. One CSV row per observed attempt folder, including incomplete attempts. Dropped tasks are shown separately. HTML is self-contained and opens offline; it has three report sections matching the three required decisions.

## Ordered steps
1. Scan task folders, identify dropped tasks, and read attempt/result pairs.
2. Validate identities, boolean grades and basic numeric fields. Flag inconsistent or missing records for review.
3. Preserve trusted grading outcomes; never re-run tests or infer a wording-only pass from error text.
4. Classify outcome: pass, regression, budget exhaustion, explicit infrastructure failure, runtime/setup error needing review, wording-only, review, or failing tests.
5. Use recorded API cost; for zero/absent token cost with GPU hours, use GPU hours times supplied rental rate. Do not add both bases. Missing rate makes GPU cost unknown.
6. Summarize observed attempts, strict/wording passes, distinct tasks, cost/time coverage, average cost/time, and total spend divided by strict solves.
7. Compare paired tasks strictly solved by both candidate and named baseline. Unknown-cost/unpaired tasks do not enter savings.
8. Export all four files with limitations, warnings and dropped-task reasons.

## Acceptance checks
- Synthetic run: five tasks times three models, plus a dropped task; every required outcome represented.
- Expected strict passes: open-demo-a 2/5; open-demo-b 2/5; commercial-reference 5/5.
- Expected wording-ignored passes: 2/5, 3/5, 5/5 respectively.
- Hand-calculated costs and paired savings match output.
- Unknown cost is never silently zero; zero solved tasks has no cost-per-solve value.
- Malformed/missing results and identity mismatches are visible and not solved.
- HTML escapes input text. Exports run with standard-library Python.
- Real run parity and outsider usability review remain human/team acceptance checks.

## Integration and open questions
The inspected repository at commit 7c80f3a03b207a0b096f6ee30898ff2e26b47af7 already has `reporter/__main__.py` calling `mcp_servers/report.py`. This draft adds `reporter/offline.py` without replacing that route. Run it explicitly after a pipeline run. MCP endpoint adoption should be a separate reviewed integration change; this package does not claim that existing pipeline calls are redirected.

- Confirm the commercial baseline and availability of its attempt-level cost records.
- Confirm whether `model_served` is a provider identifier or normalized model name; current draft flags differences conservatively for review.
- `gpu_hourly_rate_usd`, `needs_review`, `review_required` and `infrastructure_error` are optional extension fields, not required by the shared example schema. Existing files work without them. Agree schema extensions with the team before production writes.
- Confirm denominator policy for incomplete and never-started attempts. This draft counts observed attempt directories; absent pairs are not failures. No claims of all planned attempts being present.
- Confirm budget-versus-regression precedence. Regression wins; otherwise a validated pass wins over termination metadata.
- Runtime errors alone do not establish whether the model or environment caused them; show them for review.
- Older screenshots and current configuration use different hosting/model setups. Do not combine their costs as if measured in one equivalent run.
