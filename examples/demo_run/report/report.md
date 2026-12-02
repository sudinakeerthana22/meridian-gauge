# Meridian Gauge — Reporter

PRACTICE DATA — synthetic examples, not actual model performance.

5 tasks; 15 attempts; 1 dropped tasks.

| Model | Strict passes / attempts | Wording ignored | Known cost $ | Cost coverage | Cost per solve $ |
|---|---|---|---|---|---|
| commercial-reference | 5/5 | 5/5 | 0.4500 | 5/5 | 0.0900 |
| open-demo-a | 2/5 | 2/5 | 0.7500 | 5/5 | 0.3750 |
| open-demo-b | 2/5 | 3/5 | 0.3000 | 5/5 | 0.1500 |

## Paired savings

Baseline: commercial-reference

{
  "open-demo-a": {
    "paired_tasks": 2,
    "baseline_cost": 0.18,
    "candidate_cost": 0.3,
    "savings_usd": -0.12,
    "savings_percent": -66.66666666666667
  },
  "open-demo-b": {
    "paired_tasks": 2,
    "baseline_cost": 0.21,
    "candidate_cost": 0.14,
    "savings_usd": 0.06999999999999998,
    "savings_percent": 33.33333333333333
  }
}

## Limitations

- Passing these tests supports only the sampled tasks; it does not prove equal overall code quality.
- Maintainability, security, production performance, repeated-run reliability and untested behavior were not measured.
- Public repository tasks can have appeared in model training data; contamination has not been ruled out.
- Savings compare paired, strictly solved tasks with known costs. They exclude fallback, review, migration and hosting overhead beyond recorded GPU rental.
- A wording-ignored pass is a separate diagnostic score, not a strict pass.
- Missing, invalid or incomplete records require review. Missing costs are unknown, never assumed to be zero.

## Dropped tasks

[
  {
    "task_id": "demo-dropped",
    "reason": "Synthetic example: acceptance tests failed to load at starting commit."
  }
]

## Data warnings


