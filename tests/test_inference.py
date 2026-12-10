from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from app import benchmark_api, benchmarks, db, inference
from app.main import app
from test_web_benchmarks import Cluster

run=inference.runner
IMAGE='fra.ocir.io/team/hpc-benchmarks@sha256:'+'a'*64

def profile(goal='shard'):
    return dict(goal=goal,nodes=['n1','n2','n3','n4'],backend='ggml',repeats=2,tokens=32)

def test_design_keeps_controls_and_uses_nested_workers():
    plan=list(run.schedule(profile()))
    assert len(plan)==10
    assert [r['transport'] for r in plan if r['nodes']==4]==['rdma','tcp','tcp','rdma']
    assert {r['selected'] for r in plan if r['nodes']==2}=={'n1 n2'}
    assert {r['transport'] for r in run.schedule(profile('replicas'))}=={'local','independent'}
    local=list(run.schedule(dict(profile('kernels'),nodes=['a'])))
    assert [r['backend'] for r in local]==['ggml','mkl','mkl','ggml']

def test_requires_timed_traffic_graph_and_matching_ucx_evidence():
    c=profile()
    data={'batch_seconds':2,'workers':[{'rank':0,'node':'n1','metrics':{'prefill_tps':44,'decode_tps':10,'ttft_ms':50,'prompt_tokens':128,'output_tokens':32},'traffic':{'1':{'rx':8,'tx':51}}},{'rank':1,'node':'n2','metrics':None,'remote_graph':True,'traffic':{'0':{'rx':51,'tx':8}}}]}
    def check(d):return run.measured(d,{'transport':'rdma'},['n1','n2'],c)
    assert check(data)['output_tps']==16
    for mutate in [lambda w:w.update(node='n1'),lambda w:w.update(remote_graph=False),lambda w:w['traffic']['0'].update(rx=0)]:
        bad=deepcopy(data);mutate(bad['workers'][1])
        with pytest.raises(ValueError):check(bad)
    for text in ['ep_cfg[2]: tag(rc_mlx5/mlx5_2:1)','inter-node cfg#1 tag(rc_verbs/mlx5_2:1)']:
        assert run.lane_proof([text],'rdma','mlx5_2:1')
    for line in ['inter-node cfg#2 tag(tcp/eth0)','ep_cfg[1]: tag(rc_mlx5/mlx5_2:2)','self cfg#0 tag(rc_mlx5/mlx5_2:1)','ep_cfg[2]: tag(rc_mlx5/mlx5_2:1 tcp/eth0)']:
        with pytest.raises(ValueError):run.lane_proof([line],'rdma','mlx5_2:1')

def test_api_review_requires_confirmation_and_unchanged_workers(monkeypatch):
    c=Cluster(); client=TestClient(app);db.init_db()
    monkeypatch.setattr(benchmark_api,'load_settings',lambda:c.s);monkeypatch.setattr(benchmark_api,'get_provider',lambda _:c)
    base='/api/v1/benchmarks/inference'
    form={'goal':'kernels','nodes':['worker-a'],'image':IMAGE}
    assert client.post(base+'/preview',json=form).status_code==401
    client.headers.update({'Authorization':'Bearer demo'})
    p=client.post(base+'/preview',json=form);assert p.status_code==200,p.text
    approved=p.json();assert approved['total']==2 and len(approved['config']['profile']['shards'])==2
    req={'form':form,'review':approved['review'],'confirmation':'wrong'}
    assert client.post(base+'/runs',json=req).status_code>=400
    req['confirmation']=c.s.environment_name;c.boot='new-boot'
    assert client.post(base+'/runs',json=req).status_code>=400
    c.boot='boot-a'
    reply=client.post(base+'/runs',json=req);assert reply.status_code==200,reply.text
    rid=reply.json()['id'];data=client.get('/api/v1/benchmarks/runs/'+rid).json()
    assert data['kind']=='inference' and data['state']=='Queued'
    assert benchmarks.history()[0]['apps']==['inference']
    assert client.post(base+'/preview',json={**form,'nodes':['worker-a','worker-b']}).status_code>=400
    assert client.post(base+'/preview',json={**form,'image':'registry/ai:latest'}).status_code>=400

def test_interruption_preserves_passes_and_reports_failures(tmp_path,monkeypatch):
    cfg=dict(profile('kernels'),nodes=['a'],repeats=1)
    engine=SimpleNamespace(kube=None,objects=None)
    attempts=[]
    def measure(kube,objects,c,r,d,rid):
        attempts.append(r['backend']);d.mkdir()
        if attempts==['ggml','mkl']:raise ValueError('workload failure')
        return {'prefill_tps':20.,'decode_tps':10.,'ttft_ms':11.,'requests_per_s':1.,'output_tps':32.,'prompt_tokens':64,'output_tokens_per_request':32}
    monkeypatch.setattr(run,'trial',measure)
    def execute():return run.experiment(engine,cfg,tmp_path,'test',lambda *a:None,lambda:False,lambda:None)
    with pytest.raises(ValueError,match='workload failure'):execute()
    rows=json.loads((tmp_path/'rows.json').read_text())
    assert [r['status'] for r in rows]==['passed','failed']
    assert run.comparisons(run.groups(rows),cfg)==[]
    assert execute()=='passed' and attempts==['ggml','mkl','mkl']
    assert 'oneMKL / GGML prompt rate' in (tmp_path/'report.html').read_text()
    assert len((tmp_path/'runs.csv').read_text().splitlines())==3

def test_reports_pull_failure_immediately():
    item={'metadata':{'name':'worker-pod'},'status':{'containerStatuses':[{'state':{'waiting':{'reason':'ErrImagePull','message':'denied'}}}]}}
    with pytest.raises(ValueError,match='ErrImagePull.*denied'):
        run.wait_ready(lambda *a:json.dumps({'items':[item]}),'hpc-workloads','run',['worker-pod'])


def test_unpack_enospc_names_the_worker_and_its_image_storage():
    item = {'metadata': {'name': 'bench'}, 'spec': {'nodeName': 'cpu-worker'}, 'status': {'containerStatuses': [
        {'state': {'waiting': {'reason': 'ErrImagePull', 'message': 'unpacking layer: no space left on device'}}}]}}
    with pytest.raises(ValueError, match='cpu-worker.*no space left on device.*CRI-O'):
        run.wait_ready(lambda *_: json.dumps({'items': [item]}), 'ns', 'run', ['bench'])
