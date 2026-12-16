from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import contextvars
import importlib.util
import json
import threading
import time

import pytest
from app import pool_comparison as pc, benchmarks as b, db, inference
from test_cpu_pools import cluster, IMG


def form():
    return pc.Form(selections=[{'node':'arm1','image':IMG},{'node':'amd1','image':IMG}],threads=16,tokens=128,repeats=3)


def test_review_and_queue_bind_workers_images_and_one_operation(cluster, monkeypatch):
    db.init_db()
    f=form()
    original=pc.preview(cluster,f)
    assert original['total']==6
    assert {x['arch'] for x in original['config']['pools']}=={'arm64','amd64'}
    assert all(x['rdma_device']=='' for x in original['config']['pools'])
    with pytest.raises(ValueError,match='different pools'):
        pc.preview(cluster,pc.Form(selections=[{'node':n,'image':IMG} for n in ['amd1','amd2']]))
    req=pc.Launch(form=f,review=original['review'],confirmation=cluster.s.environment_name)
    rid=pc.launch(cluster,req); assert b.latest_job(rid)['state']=='QUEUED'
    with pytest.raises(ValueError,match='already active'):pc.launch(cluster,req)
    assert len(list(b.root().glob('*/meta.json')))==1
    cluster.cpu_nodes[0]['status']['nodeInfo']['bootID']='reboot'
    with pytest.raises(ValueError, match='changed'): pc.launch(cluster,req)


def exercise(tmp, *, prep_fail=False, sample_fail=False):
    configs=[{'pool':str(i),'shape':'BM.Test.'+str(i),'arch':'amd64','nodes':['node'+str(i)],'image':IMG} for i in range(3)]
    meta={'config':{'pools':configs,'repeats':3},'total':9}
    prepared=set();cleaned=set(); measured=[]; timed=threading.Barrier(3)
    ctx=contextvars.ContextVar('context-test');ctx.set('operator')
    class Worker:
        def __init__(self,i):self.i=i
        def prepare(self):
            assert ctx.get()=='operator'
            if prep_fail and self.i==1:raise ValueError('wrong image')
            prepared.add(self.i);return {'prompt_sha256':'abc'}
        def measure(self,rep):
            assert len(prepared)==3
            if rep==1:timed.wait(timeout=2)
            if sample_fail and self.i==1 and rep==2:raise ValueError('lost worker')
            a=time.time();time.sleep(.03);z=time.time();measured.append((self.i,rep))
            return {'started':a,'finished':z,'clock_offset_min':0.,'clock_offset_max':0.,
                    'prompt_tokens':415,'output_tokens':128,'ttft_ms':100,'decode_tps':4,'output_tps':3,'prefill_tps':20}
        def cleanup(self):cleaned.add(self.i)
        def diagnostics(self):return {'error':'test'}
    try:
        outcome=pc.run_rounds([Worker(i) for i in range(3)],meta,'a'*32,tmp,'job',lambda *_:None,lambda:False)
    finally:
        assert cleaned=={0,1,2}
        if prep_fail:assert not measured
    return outcome,pc.describe(tmp,meta,None)


def test_concurrent_warm_rounds_and_reports(tmp_path):
    result,d=exercise(tmp_path)
    assert result=='passed' and [g['samples'] for g in d['groups']]==[3,3,3] and all(t>0 for t in d['overlap'])
    assert (tmp_path/'runs.csv').read_text().count('\n')==10
    assert 'confirmed overlap: 3' in (tmp_path/'report.html').read_text()


def test_prepare_blocks_all_and_midrun_failure_preserves_others(tmp_path):
    with pytest.raises(ValueError,match='wrong image'):exercise(tmp_path,prep_fail=True)
    assert {r['status'] for r in json.loads((tmp_path/'rows.json').read_text())}=={'failed','not started'}
    result,d=exercise(tmp_path,sample_fail=True)
    assert result=='partial' and [g['samples'] for g in d['groups']]==[3,1,3]
    assert d['overlap'][1:]==[None,None]
    rows=[r.copy() for r in d['rows'] if r['repeat']==1]
    rows[0]['clock_offset_max']=500
    assert pc.summary(d,rows)[1][0]==0


def test_capacity_snapshot_grouping_and_no_unreported_zero():
    sp=importlib.util.spec_from_file_location('multi_capacity',Path(__file__).resolve().parents[1]/'provisioning/review-pool-capacity.py')
    m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
    p=lambda k:{'shape':'BM.Example','workers':k}
    assert m.demand({'a':p(3),'b':p(3),'c':p(0)}, {'a':p(1),'c':p(5)}, 'AD')=={('AD','BM.Example'):5}
    def check(n):
        return m.assess({'availability-domain':'AD','shape-availabilities':[{'instance-shape':'BM.Example','availability-status':'AVAILABLE','available-count':n}]},'AD','BM.Example',5)
    assert check(5)==('AVAILABLE',5) and check(None)==('UNKNOWN',None) and check(0)==('INSUFFICIENT',0)


def test_partial_pool_scope_while_another_pool_is_ready():
    from app.cpu_pools import pool_counts
    pool = {'id':'p','name':'second','node-shape':'BM.CPU','compartment-id':'comp','cluster-id':'cluster','node-config-details':{'size':3},
            'nodes':[{'id':'i1','private-ip':'a','lifecycle-state':'ACTIVE'},{'id':'i2','private-ip':'b','lifecycle-state':'ACTIVE'}]}
    fake=SimpleNamespace(s=SimpleNamespace(mode='live',cluster_id='cluster',compartment_id='comp'),
         oci=lambda *a,**kw:SimpleNamespace(stdout=json.dumps({'data':pool})),_node_instance_id=lambda n:n['id'],_node_internal_ip=lambda n:n['ip'],
         _json=lambda *_:{'items':[{'id':'i1','status':{'conditions':[{'type':'Ready','status':'True'}]}},{'id':'other','ip':'a','status':{}}]})
    report=pool_counts(fake,'p')
    assert [report[k] for k in ('requested','provisioned','registered','ready')]==[3,2,1,1]
    pool.update({'node-shape':'VM.Standard.A4.Ax.Flex','node-shape-config':{'ocpus':5,'memory-in-gbs':32}})
    configured=pool_counts(fake,'p')
    assert (configured['ocpus'],configured['memory_in_gbs'])==(5,32)
    fake.s.cluster_id='elsewhere'
    with pytest.raises(ValueError,match='configured cluster'):pool_counts(fake,'p')


def test_image_filters_exact_worker_patch_cpu_and_arch_variant():
    import re
    cfg=(Path(__file__).resolve().parents[1]/'terraform/workload-pools.tf').read_text()
    line=next(l.strip() for l in cfg.splitlines() if l.strip().startswith('image_pattern = '))
    template=line.split(' = "',1)[1][:-1]
    expression=template.replace('${replace(trimprefix(var.kubernetes_version, "v"), ".", "[.]")}','1[.]36[.]4')
    for suffix in ('','-aarch64','-Gen2'):
        m=re.fullmatch(expression,'Oracle-Linux-8.9'+suffix+'-2026.11.20-12-OKE-1.36.4-23')
        assert (m[3],m[4],m[7])==('2026.11.20','12','23')
    assert not re.fullmatch(expression,'Oracle-Linux-8.9-2026.11.20-12-OKE-1.36.40-23')
    assert not re.fullmatch(expression,'Oracle-Linux-8.9-GPU-2026.11.20-12-OKE-1.36.4-23')
    assert not re.fullmatch(expression,'Oracle-Linux-8.9-2026.11.20-12')


@pytest.mark.parametrize('mode,expected', [('vendor', ['Q8_0','Q4_K_M','Q4_K_M']),
                                          ('vendor-q8', ['Q8_0','Q8_0','Q8_0'])])
@pytest.mark.parametrize('intel', ['mkl','openvino'])
def test_vendor_comparison_launch_export_and_evidence(cluster, tmp_path, monkeypatch, mode, expected,intel):
    import csv
    from fastapi.testclient import TestClient
    from app import benchmark_api
    from app.main import app
    monkeypatch.setattr(benchmark_api,'get_provider',lambda _:cluster)
    monkeypatch.setattr(benchmark_api,'load_settings',lambda:cluster.s)
    db.init_db()
    client = TestClient(app, headers={'Authorization':'Bearer demo'})
    base = '/api/v1/benchmarks'
    form = dict(selections=[{'node':n,'image':IMG} for n in ('amd1','arm1','intel1')],
                threads=4, tokens=32, repeats=2, mode=mode)
    if intel=='openvino':
        form['intel_runtime']=intel
    plan = client.post(base+'/pool-comparisons/preview',json=form).json()
    assert plan['total'] == 12
    assert [p['profile']['quantization'] for p in plan['config']['pools']] == expected
    assert [p['vendor'] for p in plan['config']['pools']] == ['zendnn','ampere',intel]
    if intel=='openvino':
        assert plan['config']['pools'][2]['optimized_image']==inference.runner.paired.OPENVINO
        stale = dict(form=form | {'intel_runtime':'mkl'}, review=plan['review'], confirmation=cluster.s.environment_name)
        assert client.post(base+'/pool-comparisons/runs',json=stale).status_code != 200
    receipt = client.post(base+'/pool-comparisons/runs',json=dict(form=form,review=plan['review'],confirmation=cluster.s.environment_name))
    assert receipt.status_code == 200, receipt.text
    rid = receipt.json()['id']
    dest = b.folder(rid)
    def measure(kube, objects, config, row, path, run_id):
        assert path.parent.parent == dest and config['pool_pair'] and run_id == rid
        path.mkdir()
        b.write(path/'hardware.json',{'node':row['selected']})
        if config['vendor']=='mkl' and row['backend']=='mkl':
            raise ValueError('no measured GEMM')
        rate=4. if row['backend']=='ggml' else 5.
        return dict(prefill_tps=rate,decode_tps=rate,output_tps=rate,ttft_ms=100/rate,
                    prompt_tokens=415,output_tokens_per_request=32,cpu_ids='0,1,2,3',backend_evidence='fixture')
    monkeypatch.setattr(inference.runner,'trial',measure)
    meta=json.loads((dest/'meta.json').read_text())
    result=pc.execute(cluster,meta,rid,b.latest_job(rid)['id'])
    assert result['status']==('partial' if intel=='mkl' else 'passed')
    detail=client.get(base+'/runs/'+rid).json()
    assert [g['optimized_samples'] for g in detail['groups']]==[2,2,0 if intel=='mkl' else 2]
    positive=detail['groups'][0]['change_pct']
    assert positive['output_tps']==25. and positive['ttft_ms']==pytest.approx(20.)
    if intel=='mkl':
        assert all(p is None for p in detail['groups'][2]['change_pct'].values())
    rows=list(csv.DictReader(client.get(base+'/runs/'+rid+'/export/csv').text.splitlines()))
    arm=[r for r in rows if r['vendor']=='ampere']
    assert [r['backend'] for r in arm]==['ggml','ampere','ampere','ggml']
    assert arm[1]['image']==inference.runner.paired.AMPERE and arm[1]['model_image']==IMG
    assert all(r['output_tps_gain_pct']=='25.0' for r in arm)
    assert all(r['output_tps_gain_pct']=='' for r in rows if r['vendor']=='mkl')
    if intel=='mkl':
        assert 'no measured GEMM' in client.get(base+'/runs/'+rid+'/export/html').text
        assert client.get(base+'/runs/'+rid+'/pools/2').json()['failure']['error']=='no measured GEMM'
    else:
        ir=[r for r in rows if r['vendor']=='openvino']
        assert [r['backend'] for r in ir]==['ggml','openvino','openvino','ggml']
        assert [r['image'] for r in ir]==[IMG,inference.runner.paired.OPENVINO,inference.runner.paired.OPENVINO,IMG]
        assert all(r['model_image']==IMG and r['status']=='passed' for r in ir)


def test_vendor_wave_cancel_and_review_drift(cluster,tmp_path,monkeypatch):
    f=form().model_copy(update={'mode':'vendor'})
    meta=pc.preview(cluster,f)
    changed=f.model_copy(update={'mode':'vendor-q8'})
    assert pc.preview(cluster,changed)['review'] != meta['review']
    calls=[]
    def stopped(): return bool(calls)
    def trial(kube,objects,c,row,path,rid):
        calls.append(c['pool'])
        return {k:1. for k in pc.METRICS}
    monkeypatch.setattr(inference.runner,'trial',trial)
    status=pc.pool_vendor.run(meta,'run',tmp_path,lambda *args:None,stopped,lambda indices:{1:'identity changed'},pc.wave)
    assert status=='cancelled' and len(calls)==1
    detail=pc.describe(tmp_path,meta,None)
    assert detail['groups'][1]['error']=='identity changed'
    assert detail['groups'][0]['change_pct']['output_tps'] is None
