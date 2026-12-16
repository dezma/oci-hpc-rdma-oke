"""Exercise cross-pool planning, partial runs and resume through the operator API."""
import csv
import io

import pytest
from fastapi.testclient import TestClient

from app import benchmark_api, benchmarks as bench, db
from app.main import app
from test_web_benchmarks import Cluster


@pytest.fixture
def operator(monkeypatch, tmp_path):
    cluster = Cluster()
    def standard():
        return [dict(name='local-'+str(i), uid='uid-'+str(i), boot_id=cluster.boot,
                     ready=True, mode='standard', pool='standard', arch='amd64',
                     shape='VM.Example', zone='ad-1') for i in range(2)]
    cluster.standard_workers = standard
    monkeypatch.setattr(db, 'DB_PATH', tmp_path/'control.db')
    monkeypatch.setenv('HPC_CONTROL_CONFIG', str(tmp_path/'config.json'))
    monkeypatch.setenv('HPC_CONTROL_RDMA_CONFIG', str(tmp_path/'rdma.json'))
    monkeypatch.setenv('HPC_CONTROL_DEMO_TOKEN', 'test-token')
    monkeypatch.setattr(benchmark_api, 'load_settings', lambda: cluster.s)
    monkeypatch.setattr(benchmark_api, 'get_provider', lambda _: cluster)
    db.init_db()
    with TestClient(app) as client:
        client.headers['Authorization']='Bearer test-token'
        yield cluster, client


def form(app='cavity', goal='strong'):
    count = 1 if goal=='local' else 2
    return dict(app=app, goal=goal, workers_per_pool=count, ranks=2, steps=25, repeats=1,
                pools=[dict(nodes=nodes[:count], image='registry.invalid/ns/science@sha256:'+str(i)*64,
                            paths=paths) for i,(nodes,paths) in enumerate([
                                (['worker-a','worker-b'],'auto'), (['local-0','local-1'],'tcp')])])


BASE = '/api/v1/benchmarks'


def launch(client, case):
    plan = client.post(BASE+'/science-pools/preview', json=case)
    assert plan.status_code==200, plan.text
    body = dict(form=case, review=plan.json()['review'], confirmation='test-environment')
    response = client.post(BASE+'/science-pools/runs', json=body)
    assert response.status_code==200, response.text
    return response.json()['id']


def test_review_eligibility_and_stale_worker(operator):
    cluster,client = operator
    url=BASE+'/science-pools/preview'
    case=form()
    assert client.post(url,json=case,headers={'Authorization':'Bearer wrong'}).status_code==401
    plan=client.post(url,json=case).json()
    assert plan['total']==5
    assert [p['config']['standard_only'] for p in plan['config']['pools']]==[False,True]
    body=dict(form=case, review=plan['review'], confirmation='test-environment')
    cluster.boot='replacement'
    assert client.post(BASE+'/science-pools/runs', json=body).status_code==409
    case['goal']='transport'
    assert client.post(url,json=case).status_code==409
    case=form(goal='local')
    case['pools'][1]=dict(case['pools'][0],nodes=['worker-b'])
    assert client.post(url,json=case).status_code==409


@pytest.mark.parametrize('app_name',['cavity','copper'])
def test_partial_success_and_retry(operator, monkeypatch, app_name):
    cluster,client=operator
    rid=launch(client, form(app_name))
    path=BASE+'/runs/'+rid
    seen=[]
    fail_once=True
    def trial(args, directory, nodes, app, mode, transport):
        nonlocal fail_once
        seen.append((args.pool,transport))
        directory.mkdir()
        (directory/'solver.log').write_text(args.pool+' '+transport)
        if transport=='rdma' and fail_once:
            fail_once=False
            raise ValueError('temporary fabric failure')
        return 8 if transport=='local' else 5
    monkeypatch.setattr(bench.engine,'trial',trial)
    monkeypatch.setattr(bench,'reconcile',lambda config,run:None)
    monkeypatch.setattr(bench,'image_check',lambda args,cancelled:None)
    def execute():
        job=db.claim_next()
        db.complete(job['id'],bench.execute(cluster,rid,job['id']))
        return client.get(path).json()
    partial=execute()
    assert partial['state']=='Partial'
    assert partial['pools'][0]['error']=='temporary fabric failure'
    assert partial['pools'][1]['complete']
    assert len(partial['rows'])==4
    assert client.post(path+'/continue',json={'confirmation':'test-environment'}).status_code==200
    result=execute()
    assert result['state']=='Completed' and result['total']==len(result['rows'])==5
    assert seen.count(('rdma','local'))==seen.count(('standard','tcp'))==1
    assert seen.count(('rdma','rdma'))==2
    rows=list(csv.DictReader(io.StringIO(client.get(path+'/export/csv').text)))
    assert {(r['pool'],r['transport']) for r in rows}==set(seen)
    assert {r['total_mpi_ranks'] for r in rows}=={'2','4'}
    assert {r['image'] for r in rows}=={p['image'] for p in form()['pools']}
    for r in rows:
        log=client.get(path+'/trial/'+r['diagnostics']).json()
        assert log['solver.log']==r['pool']+' '+r['transport']
    assert client.get(path+'/trial/0:unrecorded').status_code==404


def test_stop_at_boundary_resumes_remaining_pools(operator, monkeypatch):
    cluster,client=operator
    rid=launch(client,form(goal='local'))
    path=BASE+'/runs/'+rid
    seen=[]
    def trial(args,*_):
        seen.append(args.pool)
        if len(seen)==1:
            assert client.post(path+'/stop').status_code==200
        return 2
    monkeypatch.setattr(bench.engine,'trial',trial)
    monkeypatch.setattr(bench,'image_check',lambda *_:None)
    monkeypatch.setattr(bench,'reconcile',lambda *_:None)
    for expected in ['Cancelled','Completed']:
        job=db.claim_next()
        db.complete(job['id'],bench.execute(cluster,rid,job['id']))
        assert client.get(path).json()['state']==expected
        if expected=='Cancelled':
            assert client.post(path+'/continue',json={'confirmation':'test-environment'}).status_code==200
    assert seen==['rdma','standard']
