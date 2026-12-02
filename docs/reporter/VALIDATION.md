# Validation actually performed

Implementation based on the inspected Meridian Gauge repository commit `7c80f3a03b207a0b096f6ee30898ff2e26b47af7`, Reporter getting-started document, Team Build Guide and shared example JSON files.

## Automated checks
18 unit tests passed. The actual output is in TEST_RESULTS.txt. Tests exercise paired savings, excluding unpaired/unsolved comparisons, GPU rental and API alternatives, missing costs/rates, failure classification, original agent termination names, malformed/incomplete records, identity mismatch, string booleans, zero solves, failed-attempt spend, dropped tasks, HTML escaping and the four exports.

Generated the demo report by running:
`python3 -m reporter.offline examples/demo_run --baseline commercial-reference`

## Independent expected totals for synthetic practice run
| Model | Strict | Wording ignored | Total known cost | Cost per strict solve |
|---|---|---|---|---|
| commercial-reference | 5/5 | 5/5 | $0.45 | $0.09 |
| open-demo-a | 2/5 | 2/5 | $0.75 | $0.375 |
| open-demo-b | 2/5 | 3/5 | $0.30 | $0.15 |

Demo A GPU hours are 0.1+0.2+0.3+0.4+0.5 = 1.5 hours; at the synthetic $0.50/hour, total is $0.75.
Demo B API cost is $0.02+$0.04+$0.06+$0.08+$0.10 = $0.30.
Reference cost is $0.03+$0.06+$0.09+$0.12+$0.15 = $0.45.

A paired strict tasks: 1 and 5. Baseline cost $0.18; candidate cost $0.30; savings -$0.12 (-66.67%).
B paired strict tasks: 2 and 5. Baseline cost $0.21; candidate cost $0.14; savings $0.07 (33.33%).

These examples intentionally show that no token fee does not mean no compute cost, and that cheap successful substitutions do not by themselves establish the cost of a full routing policy.

## Not performed
- No claim that these are the real 29-task results.
- No paid model calls or fresh xarray model runs.
- No automatic integration with the existing MCP/pipeline route.
- No full upstream test-suite or live MCP integration run.
- No teammate approval, external reader test, GitHub push or class submission.

The hand-calculated demo totals above were asserted against generated summary.json. Human acceptance still requires real run parity and the external reader check.

Pytest execution was attempted in this environment but pytest is not installed. The 18 checks were executed successfully through Python unittest. Run the supplied pytest command in the team environment for pytest-specific confirmation.
