"""Offline Meridian Gauge Reporter (Varsha). Python 3.10+, standard library only.
Run: python3 -m reporter.offline examples/demo_run --baseline commercial-reference

Reads a run folder only (no gateway, no model call). Writes to <run>/report/offline/ unless
--output is given, so it never replaces the main reporter's files in <run>/report/.
The main report (python -m reporter) also uses collect() and summarize() from here for its
outcomes, cost coverage, paired savings, limitations and data-warnings sections.
"""
import argparse
import csv
import html
import json
import math
from pathlib import Path
from collections import Counter

LIMITS = [
    'Passing these tests supports only the sampled tasks; it does not prove equal overall code quality.',
    'Maintainability, security, production performance, repeated-run reliability and untested behavior were not scored (the quality and performance indicators are shown but not scored).',
    'Public repository tasks can have appeared in model training data; contamination has not been ruled out.',
    'Savings compare paired, strictly solved tasks with known costs. They exclude fallback, review, migration and hosting overhead beyond recorded GPU rental.',
    'A wording-ignored pass is a separate diagnostic score, not a strict pass.',
    'Missing, invalid or incomplete records require review. Missing costs are unknown, never assumed to be zero.',
]

def read(path, warnings):
    if not path.exists():
        return None
    try:
        obj = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(obj, dict):
            raise ValueError('expected a JSON object')
        return obj
    except (ValueError, OSError) as exc:
        warnings.append(f'{path}: {exc}')
        return None

def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value >= 0 else None

def served_matches(requested, served, details):
    """The host may report the provider's model id (e.g. Qwen/Qwen3.8-27B) instead of our
    name for it (qwen3.8-27b). Accept either: the run's details.json records the api id."""
    if not served or not requested or served == requested:
        return True
    api_id = str(((details or {}).get('model_config') or {}).get('model') or '')
    if not api_id:
        return False
    norm = lambda x: x.lower().split('/', 1)[-1] if x.lower().startswith(('openai/', 'deepinfra/', 'hosted_vllm/')) else x.lower()
    s, a = served.lower(), api_id.lower()
    return s == a or norm(s) == norm(a) or s.endswith('/' + norm(a)) or a.endswith('/' + norm(s))

def classify(a, r, valid):
    if not valid:
        return 'needs review'
    if r.get('existing_tests_broken'):
        return 'broke existing tests'
    if r.get('solved_strict') is True:
        return 'passed'
    if r.get('needs_review') or r.get('review_required'):
        return 'needs review'
    ended = str(a.get('ended', '')).lower()
    if any(x in ended for x in ('timeout', 'time_limit', 'max_time', 'step_limit', 'max_steps', 'cost_limit', 'cost_cap', 'budget', 'max_cost')):
        return 'ran out of budget'
    if a.get('infrastructure_error') or r.get('infrastructure_error') or ended == 'error':
        return 'infrastructure'
    if r.get('runtime_errors'):
        return 'runtime/setup error — needs review'
    if r.get('solved_wording_ignored') is True:
        return 'wording only'
    return 'failed tests'

def collect(run, gpu_rate=None):
    warnings, rows, dropped = [], [], []
    task_root = run / 'tasks'
    if not task_root.exists():
        raise ValueError(f'No tasks/ folder found in {run}')
    for task in sorted(p for p in task_root.iterdir() if p.is_dir()):
        meta = read(task / 'task.meta.json', warnings) or {}
        key = read(task / 'answer_key.json', warnings) or {}
        if meta.get('status') == 'dropped' or key.get('usable') is False:
            dropped.append({'task_id': meta.get('task_id', task.name), 'reason': meta.get('drop_reason') or '; '.join(map(str, key.get('problems', []))) or 'No reason supplied'})
            continue
        for folder in sorted((task / 'attempts').glob('*')):
            if not folder.is_dir():
                continue
            a = read(folder / 'attempt.json', warnings)
            r = read(folder / 'result.json', warnings)
            valid = a is not None and r is not None
            a, r = a or {}, r or {}
            ids = [x for x in (a.get('task_id'), r.get('task_id'), meta.get('task_id')) if x]
            if len(set(ids)) > 1 or any(x != folder.name for x in (a.get('model_requested'), r.get('model')) if x):
                valid = False
                warnings.append(f'{folder}: identity mismatch')
            details = read(folder / 'details.json', warnings) if (folder / 'details.json').exists() else None
            if not served_matches(a.get('model_requested'), a.get('model_served'), details):
                valid = False
                warnings.append(f'{folder}: requested and served model differ; review aliases with gateway owner')
            if not all(isinstance(r.get(k), bool) for k in ('solved_strict', 'solved_wording_ignored')):
                valid = False
            if r.get('solved_strict') and not r.get('solved_wording_ignored'):
                valid = False
            elif r.get('solved_strict') and r.get('runtime_errors'):
                # The grader can pass every hidden test while unrelated tests elsewhere error
                # (for example an optional package missing). Keep the pass; flag it for a look.
                warnings.append(f'{folder}: solved, but the grading run also had errors in other tests; worth a look')
            category = classify(a, r, valid)
            if not valid:
                warnings.append(f'{folder}: incomplete or inconsistent record; excluded from solved count')
            token_cost = number(a.get('cost_usd'))
            hours = number(a.get('gpu_hours'))
            rate = number(a.get('gpu_hourly_rate_usd'))
            rate = rate if rate is not None else gpu_rate
            rental = hours * rate if hours is not None and rate is not None else None
            # API cost and GPU rental are alternative bases; never blindly add both.
            if rental is not None and (token_cost is None or token_cost == 0):
                cost, basis = rental, 'GPU rental estimate'
            else:
                cost, basis = token_cost, 'recorded API cost' if token_cost is not None else 'unknown'
            if token_cost == 0 and hours is not None and hours > 0 and rate is None:
                cost, basis = None, 'GPU rate missing'
            strict = valid and category == 'passed'
            wording = valid and not r.get('existing_tests_broken') and (strict or not r.get('runtime_errors')) and r.get('solved_wording_ignored') is True
            rows.append(dict(task_id=ids[0] if ids else task.name, model=folder.name,
                solved_strict=strict, solved_wording_ignored=wording, category=category,
                complete=valid, minutes=number(a.get('minutes')), tokens_in=number(a.get('tokens_in')),
                tokens_out=number(a.get('tokens_out')), cost_usd=cost, cost_basis=basis,
                ended=a.get('ended', 'unknown'), runtime_errors=json.dumps(r.get('runtime_errors', [])),
                existing_tests_broken=json.dumps(r.get('existing_tests_broken', []))))
    return rows, dropped, warnings

def summarize(rows, baseline=None):
    models = {}
    for name in sorted({r['model'] for r in rows}):
        rs = [r for r in rows if r['model'] == name]
        solved = sum(r['solved_strict'] for r in rs)
        costs = [r['cost_usd'] for r in rs if r['cost_usd'] is not None]
        times = [r['minutes'] for r in rs if r['minutes'] is not None]
        models[name] = dict(attempts=len(rs), unique_tasks=len({r['task_id'] for r in rs}), solved_strict=solved,
            solved_wording_ignored=sum(r['solved_wording_ignored'] for r in rs),
            known_cost_total=sum(costs), cost_records=len(costs),
            average_cost=sum(costs)/len(costs) if costs else None,
            cost_per_solved=sum(costs)/solved if solved and len(costs)==len(rs) else None,
            average_minutes=sum(times)/len(times) if times else None, time_records=len(times),
            failures=dict(Counter(r['category'] for r in rs)))
    savings = {}
    refs = {r['task_id']:r for r in rows if r['model']==baseline}
    for name in models:
        if name == baseline:
            continue
        pairs = [(r,refs[r['task_id']]) for r in rows if r['model']==name and r['task_id'] in refs
                 and r['solved_strict'] and refs[r['task_id']]['solved_strict']
                 and r['cost_usd'] is not None and refs[r['task_id']]['cost_usd'] is not None]
        base = sum(b['cost_usd'] for a,b in pairs)
        candidate = sum(a['cost_usd'] for a,b in pairs)
        savings[name] = dict(paired_tasks=len(pairs), baseline_cost=base, candidate_cost=candidate,
            savings_usd=base-candidate if pairs else None,
            savings_percent=100*(base-candidate)/base if base else None)
    return dict(attempts=len(rows), unique_tasks=len({r['task_id'] for r in rows}), models=models, baseline=baseline, savings=savings)

def display(value):
    return 'Unknown / not applicable' if value is None else f'{value:.4f}' if isinstance(value, float) else str(value)

def table(headers, records):
    esc = lambda x: html.escape(display(x))
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+esc(x)+'</th>' for x in headers)+'</tr></thead><tbody>'+''.join('<tr>'+''.join('<td>'+esc(x)+'</td>' for x in row)+'</tr>' for row in records)+'</tbody></table></div>'

def write(run, output, baseline=None, gpu_rate=None, demo=False):
    rows, dropped, warnings = collect(run, gpu_rate)
    if not rows:
        raise ValueError('No attempt folders found. Supply a run folder containing tasks/<task>/attempts/<model>/.')
    s = summarize(rows, baseline)
    s.update(dropped_tasks=dropped, warnings=warnings, limitations=LIMITS, practice_data=demo)
    output.mkdir(parents=True, exist_ok=True)
    with (output/'results.csv').open('w', newline='', encoding='utf-8') as f:
        w=csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    (output/'summary.json').write_text(json.dumps(s, indent=2)+'\n', encoding='utf-8')
    title='Meridian Gauge — Reporter'
    banner='PRACTICE DATA — synthetic examples, not actual model performance.' if demo else 'Results from supplied files. Verify provenance and run configuration before making decisions.'
    model_rows=[[n,m['solved_strict'],m['solved_wording_ignored'],m['attempts'],m['unique_tasks'],m['average_cost'],f"{m['cost_records']}/{m['attempts']}",m['cost_per_solved'],m['average_minutes'],f"{m['time_records']}/{m['attempts']}"] for n,m in s['models'].items()]
    task_rows=[[r['task_id'],r['model'],r['solved_strict'],r['solved_wording_ignored'],r['category'],r['cost_usd'],r['cost_basis'],r['minutes']] for r in rows]
    savings_rows=[[n,v['paired_tasks'],v['baseline_cost'],v['candidate_cost'],v['savings_usd'],v['savings_percent']] for n,v in s['savings'].items()]
    bars=''.join(f'<p>{html.escape(n)}: {m["solved_strict"]}/{m["attempts"]} strict passes</p><meter min="0" max="{m["attempts"]}" value="{m["solved_strict"]}"></meter>' for n,m in s['models'].items())
    body=f'<h1>{title}</h1><p class="banner">{banner}</p><p>{s["unique_tasks"]} distinct tasks; {s["attempts"]} observed attempts; {len(dropped)} dropped tasks. Absent model/task pairs are not counted as failures.</p>'
    body+='<h2>1. Which tasks can move?</h2><p>Strict passes identify candidates for review. Wording-ignored results are shown separately. Broader adoption needs additional validation.</p>'+bars
    body+=table(['Model','Strict passes','Wording-ignored passes','Attempts','Tasks','Avg known cost $','Cost coverage','Cost per strict solve $','Avg minutes','Time coverage'],model_rows)
    body+=table(['Task','Model','Strict','Wording ignored','Outcome','Cost $','Cost basis','Minutes'],task_rows)
    body+='<h2>2. What could it save?</h2><p>Baseline: '+html.escape(baseline or 'Not supplied')+'. Only shared tasks strictly solved by both models with known costs enter this comparison. Total candidate spend, including failed attempts, enters cost per solve above.</p>'
    body+=table(['Model','Paired tasks','Baseline $','Candidate $','Savings $','Savings %'],savings_rows)
    body+='<h2>3. What was not measured?</h2><ul>'+''.join('<li>'+html.escape(x)+'</li>' for x in LIMITS)+'</ul>'
    body+='<h3>Dropped tasks</h3>'+table(['Task','Reason'],[[d['task_id'],d['reason']] for d in dropped])
    body+='<h3>Data warnings</h3><ul>'+''.join('<li>'+html.escape(x)+'</li>' for x in warnings)+'</ul>'
    page='<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+title+'</title><style>body{font:16px/1.55 system-ui;color:#17253b;background:#f6f8fc;max-width:1200px;margin:36px auto;padding:0 24px}h1,h2{color:#173f66}h2{margin-top:42px}.banner{padding:18px;background:#fff0bb;border-radius:12px}.scroll{overflow:auto;margin:20px 0}table{border-collapse:collapse;background:white;width:100%;font-size:14px}td,th{padding:12px;border:1px solid #d9e1ec;text-align:left}th{background:#e4edf7}meter{width:100%;height:22px}</style>'+body+'</html>'
    (output/'report.html').write_text(page, encoding='utf-8')
    md='# '+title+'\n\n'+banner+'\n\n'
    md+=f"{s['unique_tasks']} tasks; {s['attempts']} attempts; {len(dropped)} dropped tasks.\n\n"
    md+='| Model | Strict passes / attempts | Wording ignored | Known cost $ | Cost coverage | Cost per solve $ |\n|---|---|---|---|---|---|\n'
    for n,m in s['models'].items():
        md+=f"| {n} | {m['solved_strict']}/{m['attempts']} | {m['solved_wording_ignored']}/{m['attempts']} | {m['known_cost_total']:.4f} | {m['cost_records']}/{m['attempts']} | {display(m['cost_per_solved'])} |\n"
    md+='\n## Paired savings\n\nBaseline: '+str(baseline or 'not supplied')+'\n\n'+json.dumps(s['savings'],indent=2)+'\n\n## Limitations\n\n'+'\n'.join('- '+x for x in LIMITS)+'\n\n## Dropped tasks\n\n'+json.dumps(dropped,indent=2)+'\n\n## Data warnings\n\n'+'\n'.join(warnings)+'\n'
    (output/'report.md').write_text(md, encoding='utf-8')
    return s

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('run_folder',type=Path); p.add_argument('--output',type=Path)
    p.add_argument('--baseline'); p.add_argument('--gpu-hourly-rate',type=float)
    p.add_argument('--demo',action='store_true',help='Label all outputs as synthetic practice data')
    a=p.parse_args()
    if a.gpu_hourly_rate is not None and number(a.gpu_hourly_rate) is None:
        p.error('GPU rate must be finite and nonnegative')
    try:
        s=write(a.run_folder,a.output or a.run_folder/'report'/'offline',a.baseline,a.gpu_hourly_rate,a.demo or (a.run_folder/'PRACTICE_DATA.txt').exists())
    except (ValueError,OSError) as exc:
        p.exit(1,f'Cannot build report: {exc}\n')
    print(f"Report ready: {a.output or a.run_folder/'report'/'offline'}/report.html ({s['attempts']} attempts)")

if __name__=='__main__':
    main()
