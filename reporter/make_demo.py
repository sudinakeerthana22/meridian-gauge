"""Generate synthetic practice data, never measured benchmark results."""
import json
from pathlib import Path

def main():
    root=Path(__file__).resolve().parent.parent/'examples/demo_run'
    root.mkdir(parents=True,exist_ok=True)
    (root/'PRACTICE_DATA.txt').write_text('SYNTHETIC PRACTICE DATA. Not real benchmark results.\n')
    models=['open-demo-a','open-demo-b','commercial-reference']
    outcomes=[['pass','wording','pass'],['budget','pass','pass'],['broken','error','pass'],['review','fail','pass'],['pass','pass','pass']]
    for i,outcomes_for_task in enumerate(outcomes,1):
        task=f'demo-task-{i:02d}'
        td=root/'tasks'/task
        td.mkdir(parents=True,exist_ok=True)
        (td/'task.meta.json').write_text(json.dumps({'task_id':task,'status':'usable'}))
        for j,(model,outcome) in enumerate(zip(models,outcomes_for_task)):
            folder=td/'attempts'/model
            folder.mkdir(parents=True,exist_ok=True)
            a=dict(task_id=task,model_requested=model,model_served=model,host='synthetic',ended='time_limit' if outcome=='budget' else 'finished',steps=10+i,minutes=2+i+j,tokens_in=1000*i,tokens_out=100*i,cost_usd=round((j+1)*i*.01,4))
            if j==0:
                a.update(cost_usd=0,gpu_hours=.1*i,gpu_hourly_rate_usd=.5)
            r=dict(task_id=task,model=model,hidden_tests={'passed':int(outcome=='pass'),'total':1,'failed':[] if outcome=='pass' else ['synthetic_test']},existing_tests_broken=['synthetic_old_test'] if outcome=='broken' else [],runtime_errors=['synthetic setup error'] if outcome=='error' else [],solved_strict=outcome=='pass',solved_wording_ignored=outcome in ('pass','wording'),needs_review=outcome=='review')
            (folder/'attempt.json').write_text(json.dumps(a,indent=2)+'\n')
            (folder/'result.json').write_text(json.dumps(r,indent=2)+'\n')
    drop=root/'tasks/demo-dropped'
    drop.mkdir(parents=True,exist_ok=True)
    (drop/'task.meta.json').write_text(json.dumps({'task_id':'demo-dropped','status':'dropped','drop_reason':'Synthetic example: acceptance tests failed to load at starting commit.'},indent=2))
    print(root)

if __name__=='__main__': main()
