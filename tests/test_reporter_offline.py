import json
import tempfile
import unittest
from pathlib import Path
from reporter.offline import collect, summarize, write

class ReporterTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.run=Path(self.temp.name); (self.run/'tasks').mkdir()
    def add(self,task='t',model='m',**kwargs):
        folder=self.run/'tasks'/task/'attempts'/model; folder.mkdir(parents=True,exist_ok=True)
        a=dict(task_id=task,model_requested=model,model_served=model,ended='finished',minutes=2,cost_usd=.1)
        r=dict(task_id=task,model=model,solved_strict=True,solved_wording_ignored=True,existing_tests_broken=[],runtime_errors=[])
        a.update(kwargs.pop('a',{})); r.update(kwargs.pop('r',{}))
        (folder/'attempt.json').write_text(json.dumps(a)); (folder/'result.json').write_text(json.dumps(r))
        return folder
    def test_paired_savings(self):
        self.add(model='open',a={'cost_usd':.2}); self.add(model='reference',a={'cost_usd':1})
        rows,_,_=collect(self.run); s=summarize(rows,'reference')
        self.assertAlmostEqual(s['savings']['open']['savings_usd'],.8)
        self.assertAlmostEqual(s['savings']['open']['savings_percent'],80)
    def test_unsolved_and_unpaired_not_in_savings(self):
        self.add(model='open',r={'solved_strict':False,'solved_wording_ignored':False}); self.add(model='reference')
        self.add(task='other',model='open')
        self.assertEqual(summarize(collect(self.run)[0],'reference')['savings']['open']['paired_tasks'],0)
    def test_gpu_not_double_counted(self):
        self.add(a={'cost_usd':0,'gpu_hours':2,'gpu_hourly_rate_usd':.4})
        self.assertAlmostEqual(collect(self.run)[0][0]['cost_usd'],.8)
    def test_missing_gpu_rate_is_unknown(self):
        self.add(a={'cost_usd':0,'gpu_hours':2})
        self.assertIsNone(collect(self.run)[0][0]['cost_usd'])
    def test_missing_cost_not_zero(self):
        f=self.add(); a=json.loads((f/'attempt.json').read_text()); del a['cost_usd']; (f/'attempt.json').write_text(json.dumps(a))
        self.assertIsNone(collect(self.run)[0][0]['cost_usd'])
    def test_failure_categories(self):
        variants=[({'ended':'time_limit'},{'solved_strict':False,'solved_wording_ignored':False},'ran out of budget'),
          ({},{'existing_tests_broken':['x']},'broke existing tests'),
          ({},{'solved_strict':False,'runtime_errors':['x']},'runtime/setup error — needs review'),
          ({},{'solved_strict':False},'wording only'),
          ({},{'solved_strict':False,'needs_review':True},'needs review'),
          ({'infrastructure_error':'host unavailable'},{'solved_strict':False},'infrastructure')]
        for i,(a,r,category) in enumerate(variants): self.add(task=str(i),a=a,r=r)
        self.assertEqual([r['category'] for r in collect(self.run)[0]],[x[2] for x in variants])
    def test_real_agent_cost_cap_and_error_names(self):
        self.add(task='cap',a={'ended':'cost_cap'},r={'solved_strict':False,'solved_wording_ignored':False})
        self.add(task='error',a={'ended':'error'},r={'solved_strict':False,'solved_wording_ignored':False})
        self.assertEqual([r['category'] for r in collect(self.run)[0]],['ran out of budget','infrastructure'])
    def test_missing_time_and_nonfinite_cost(self):
        self.add(a={'minutes':None,'cost_usd':float('nan')})
        model=summarize(collect(self.run)[0])['models']['m']
        self.assertIsNone(model['average_minutes']); self.assertEqual(model['cost_records'],0)
    def test_api_cost_does_not_add_gpu_rental(self):
        self.add(a={'cost_usd':.2,'gpu_hours':2,'gpu_hourly_rate_usd':.4})
        self.assertEqual(collect(self.run)[0][0]['cost_usd'],.2)
    def test_missing_result_visible(self):
        f=self.add(); (f/'result.json').unlink()
        rows,_,warnings=collect(self.run)
        self.assertEqual(rows[0]['category'],'needs review'); self.assertFalse(rows[0]['solved_strict']); self.assertTrue(warnings)
    def test_malformed_json_visible(self):
        f=self.add(); (f/'result.json').write_text('{bad')
        self.assertFalse(collect(self.run)[0][0]['solved_strict'])
    def test_string_boolean_not_truthy(self):
        self.add(r={'solved_strict':'false'})
        self.assertFalse(collect(self.run)[0][0]['solved_strict'])
    def test_identity_mismatch(self):
        self.add(a={'model_served':'other'})
        self.assertEqual(collect(self.run)[0][0]['category'],'needs review')
    def test_zero_solves_has_no_cost_per_solve(self):
        self.add(r={'solved_strict':False,'solved_wording_ignored':False})
        self.assertIsNone(summarize(collect(self.run)[0])['models']['m']['cost_per_solved'])
    def test_failure_spend_included(self):
        self.add(); self.add(task='failed',a={'cost_usd':.3},r={'solved_strict':False,'solved_wording_ignored':False})
        self.assertAlmostEqual(summarize(collect(self.run)[0])['models']['m']['cost_per_solved'],.4)
    def test_dropped_task(self):
        f=self.run/'tasks/dropped'; f.mkdir(); (f/'task.meta.json').write_text(json.dumps({'status':'dropped','drop_reason':'bad tests'}))
        self.assertEqual(collect(self.run)[1][0]['reason'],'bad tests')
    def test_html_escape_and_outputs(self):
        self.add(model='<script>')
        out=self.run/'report'; write(self.run,out,demo=True)
        page=(out/'report.html').read_text()
        self.assertIn('&lt;script&gt;',page); self.assertNotIn('<script>',page); self.assertIn('PRACTICE DATA',page)
        self.assertEqual({p.name for p in out.iterdir()},{'report.html','report.md','results.csv','summary.json'})
    def test_empty_run_clear_error(self):
        with self.assertRaisesRegex(ValueError,'No attempt'): write(self.run,self.run/'report')

if __name__=='__main__': unittest.main()


# ---- How it fits the team's run folders (added when it was combined with the main report) ----

class CombinedTests(unittest.TestCase):
    setUp = ReporterTests.setUp
    add = ReporterTests.add

    def test_provider_model_id_is_not_a_mismatch(self):
        f = self.add(model='qwen3.8-27b', a={'model_served': 'Qwen/Qwen3.8-27B'})
        (f / 'details.json').write_text(json.dumps({'model_config': {'model': 'Qwen/Qwen3.8-27B'}}))
        rows, _, warnings = collect(self.run)
        self.assertTrue(rows[0]['solved_strict']); self.assertEqual(warnings, [])

    def test_unrelated_test_errors_keep_the_pass_with_a_warning(self):
        self.add(r={'runtime_errors': ['xarray/tests/test_x.py: ImportError']})
        rows, _, warnings = collect(self.run)
        self.assertTrue(rows[0]['solved_strict']); self.assertTrue(rows[0]['solved_wording_ignored'])
        self.assertTrue(any('worth a look' in w for w in warnings))

    def test_command_line_writes_to_its_own_folder(self):
        import subprocess, sys
        self.add()
        root = Path(__file__).resolve().parent.parent
        subprocess.run([sys.executable, '-m', 'reporter.offline', str(self.run)], cwd=root, check=True,
                       capture_output=True)
        self.assertTrue((self.run / 'report' / 'offline' / 'report.html').exists())
        self.assertFalse((self.run / 'report' / 'report.html').exists())

    def test_main_report_includes_the_review(self):
        from mcp_servers import report
        self.add(task='xarray-t', model='m', a={'task_id': 'xarray-t'}, r={'task_id': 'xarray-t'})
        files = report.write(self.run, cfg=None)
        out = self.run / 'report'
        md = (out / 'report.md').read_text(); page = (out / 'report.html').read_text()
        for text in ('How attempts ended', 'What was not measured', 'Data warnings', 'No baseline model'):
            self.assertIn(text, md); self.assertIn(text, page)
        self.assertTrue((out / 'offline' / 'report.html').exists())
        self.assertIn('offline_html', files)
        self.assertEqual(json.loads((out / 'summary.json').read_text())['review']['models']['m']['outcomes'],
                         {'passed': 1})

    def test_main_report_survives_a_broken_review(self):
        from unittest import mock
        from mcp_servers import report
        self.add(task='xarray-t', a={'task_id': 'xarray-t'}, r={'task_id': 'xarray-t'})
        with mock.patch('reporter.offline.collect', side_effect=RuntimeError('boom')):
            report.write(self.run, cfg=None)
        self.assertIn('review checks could not run', (self.run / 'report' / 'report.md').read_text())

    def test_baseline_from_config(self):
        from mcp_servers import report
        self.add(task='xarray-t', model='open', a={'task_id': 'xarray-t', 'cost_usd': .2}, r={'task_id': 'xarray-t'})
        self.add(task='xarray-t', model='ref', a={'task_id': 'xarray-t', 'cost_usd': 1}, r={'task_id': 'xarray-t'})
        rv = report.review(self.run, {'reporter': {'baseline': 'ref'}})
        self.assertAlmostEqual(rv['savings']['open']['savings_usd'], .8)
        rv = report.review(self.run, {'reporter': {'baseline': 'missing'}})
        self.assertIsNone(rv['baseline']); self.assertTrue(rv['warnings'])
