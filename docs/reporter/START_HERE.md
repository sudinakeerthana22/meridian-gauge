> **Now part of the repo (Dec 2).** This reporter is combined with the main one:
> `python -m reporter config.yaml` (and the pipeline) now adds its sections to `report/report.md` and
> `report/report.html` (how attempts ended, cost coverage, savings against `reporter.baseline`,
> what was not measured, dropped tasks, data warnings) and writes this standalone report to
> `report/offline/`. Run it on its own with `python -m reporter.offline runs/<name>`; it writes to
> `runs/<name>/report/offline/` by default. The repo has 10 xarray tasks. The steps under
> "Add it to the team repository" below are done.

# Meridian Gauge Reporter — start here

This package is a working, tested offline Reporter and an integration draft. It includes synthetic practice data and an already generated HTML report. It does not contain measured results from the team's xarray tasks.

## See the result immediately
1. Download and unzip `Meridian_Gauge_Reporter.zip`.
2. Open the extracted `reporter_package` folder.
3. Open `examples`, then `demo_run`, then `report`.
4. Double-click `report.html`. It opens in your browser. Internet is unnecessary.
5. The three sections answer task suitability, cost/savings, and limitations. The yellow banner identifies practice data.

## Run it on a Mac, step by step
1. Open Terminal using Spotlight: press Command-Space, type Terminal, press Return.
2. Type `cd ` (with a space). Drag the extracted `reporter_package` folder into Terminal. Press Return.
3. Enter `python3 --version`. Python 3.10 or newer is required. If unavailable, install Python from python.org before proceeding.
4. Paste this and press Return:

   `python3 -m reporter.offline examples/demo_run --baseline commercial-reference`

5. Open `examples/demo_run/report/report.html` again to see regenerated results.
6. To run all package tests:

   `python3 -m unittest discover -s tests -v`

No Docker, model account, API key, pip installation, or paid call is needed for this standalone path. Unittest is Python's built-in test runner; pytest can also run this test file in the team repository.

## Add it to the team repository after review
The guide requires a SPEC.md pull request approved before implementation. The implementation here is a draft prepared for review, not a claim that this approval has occurred.

1. Open your local `meridian-gauge` folder in VS Code (or your editor).
2. Open its Terminal. Run `git status`. If there are existing edits, preserve those before proceeding.
3. Run `git switch -c varsha/reporter` (choose another unused name if needed).
4. Copy only `reporter/SPEC.md` from this package into the existing repository's `reporter/` folder.
5. Run `git add reporter/SPEC.md`, then `git commit -m "Draft Reporter specification"`, then `git push -u origin varsha/reporter`.
6. Open GitHub, go to the team repository, choose Compare & pull request, and request a teammate's review.
7. After approval, copy `reporter/offline.py` into the repository's existing `reporter/` folder. Keep its existing `__init__.py` and `__main__.py`.
8. Copy `tests/test_reporter_offline.py` into the existing `tests/` folder. Keep all other tests.
9. Copy this package's `examples/demo_run/` to the same location in the repo only if no team-owned demo already exists. If one exists, keep it and use that data; do not overwrite it blindly.
10. In the repository terminal run `python3 -m pytest tests/test_reporter_offline.py -v`. Use the repository virtual environment if already configured.
11. Run the practice command above, then open the report.
12. Run the team's existing tests with `python3 -m pytest`. Resolve integration issues before submission. This complete team suite was not run as part of this standalone package validation.
13. Add only your new files, commit them, push, and request another review. Do not stage `.env`, API keys or unrelated edits.

## Run on actual results
Ask the team for a complete `runs/<run-id>/` folder including every attempt/result pair and dropped-task metadata. The screenshot alone cannot supply these records.

From the repository root:

`python3 -m reporter.offline runs/run-01 --baseline EXACT_BASELINE_FOLDER_NAME`

Replace the placeholder with the baseline's folder name under `attempts/`. For self-hosted runs whose files contain GPU hours but no rental rate, add `--gpu-hourly-rate 1.86` ONLY if 1.86 is the actual applicable rate; this is an example, not a verified price. Omit the option for API-priced runs.

Outputs go into `runs/run-01/report/`. Existing same-named report files in that output folder are overwritten. To retain them, use `--output runs/run-01/reporter_draft`.

The team's existing `python -m reporter config.yaml` and pipeline commands still use the existing MCP Reporter. This package adds `python -m reporter.offline ...`; it does not automatically replace those commands. Ask the maintainers to agree the route before wiring it into the pipeline.

## Understand the calculations
- Strict solved: trusted result is true, the record is consistent, and no existing test is broken.
- Wording ignored: separately recorded grade that permits error-message wording differences; not an adoption recommendation.
- Average cost: sum of known attempt costs / number of known costs. Coverage is displayed.
- Cost per solved task: total model spend (including failures) / strict solves. Unknown if any attempt cost is missing, or if there are no strict solves.
- Average time: sum of known minutes / number of known time records. Coverage is displayed.
- GPU rental estimate: GPU hours times the applicable hourly rate. A zero token price does not imply free compute.
- Savings: baseline cost minus candidate cost on shared tasks strictly solved by both with known costs. Percentage divides that difference by paired baseline cost. A negative number means the candidate was more expensive.
- Failures stay visible. Runtime/setup errors need review rather than automatic blame.

## What remains for you or the team
- Approve SPEC.md and review code; no approval is fabricated.
- Supply actual run files and commercial reference costs, then compare report totals to the original run report.
- Confirm model aliases, cost basis, missing-data policy, and current shared schema.
- Show the report to someone outside the project. Ask: "Based on this report, what should we do?" Record their exact answer and whether it matches the report's evidence. Fill in USABILITY_REVIEW.md.
- Capture a screenshot of your real test run/report if required by your instructor.
- Submit through your own GitHub/class account. Nothing has been pushed or sent to teammates.

## Included files
- `reporter/offline.py`: implementation.
- `reporter/SPEC.md`: specification and open questions.
- `tests/test_reporter_offline.py`: automated correctness and edge-case checks.
- `examples/demo_run/`: synthetic data, three models, five tasks and one dropped task.
- `examples/demo_run/report/`: ready-to-open HTML, Markdown, CSV and JSON outputs.
- `make_demo.py`: reproduce synthetic data.
- `DESIGN.md`: three-view design plan and decisions supported.
- `VALIDATION.md`: checks actually performed, hand calculations and limits.
- `USABILITY_REVIEW.md`: honest blank form for the external reader check.
