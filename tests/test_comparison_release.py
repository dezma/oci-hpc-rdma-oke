import csv
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from app import benchmark_api, benchmarks as bench, cpu_pools, db, inference, pool_comparison, pool_storage, runtime_experiments
from app.main import app
from test_cpu_pools import IMG, cluster, node

ROOT=Path(__file__).resolve().parents[1]
BASE='/api/v1/benchmarks'


def setup_cluster(cluster,mp,free_gib=80):
    kubectl, get_json=cluster.kubectl,cluster._json
    def cli(args,**kw):
        if args[:2]==['get','--raw']:
            fs={'availableBytes':free_gib*2**30,'capacityBytes':100*2**30,'inodesFree':250000}
            return SimpleNamespace(stdout=json.dumps({'node':{'fs':fs,'runtime':{'imageFs':fs}}}))
        return kubectl(args,**kw)
    def read(args,**kw):
        if args[:2]==['get','pvc']:
            return {'metadata':{'name':args[2],'namespace':args[4],'uid':'claim-uid'},
                    'status':{'phase':'Bound'},'spec':{'volumeName':'fss-vol','accessModes':['ReadWriteMany']}}
        return get_json(args,**kw)
    mp.setattr(cluster,'kubectl',cli)
    mp.setattr(cluster,'_json',read)
    mp.setattr(benchmark_api,'get_provider',lambda _:cluster)
    mp.setattr(benchmark_api,'load_settings',lambda:cluster.s)
    db.init_db()
    return TestClient(app,headers={'Authorization':'Bearer demo'})

@pytest.mark.parametrize('worker,engine',[('amd1','zendnn'),('arm1','ampere'),('intel1','openvino')])
def test_single_pool_uses_matched_vendor_protocol(cluster,monkeypatch,worker,engine):
    client=setup_cluster(cluster,monkeypatch)
    url=BASE+'/pool-comparisons'
    form=dict(mode='vendor-q8',intel_runtime='openvino',selections=[dict(node=worker,image=IMG)])
    response=client.post(url+'/preview',json=form)
    assert response.status_code==200,response.text
    plan=response.json()
    pool,=plan['config']['pools']
    assert (pool['vendor'],pool['profile']['quantization'],pool['threads'],pool['tokens'])==(engine,'Q8_0',16,128)
    assert plan['total']==6 and len(plan['storage'])==1
    assert [r['backend'] for r in inference.runner.schedule(pool)]==['ggml',engine,engine,'ggml','ggml',engine]
    assert client.post(url+'/preview',json={**form,'mode':'ggml'}).status_code>=400
    launch=client.post(url+'/runs',json=dict(form=form,review=plan['review'],confirmation=cluster.s.environment_name))
    assert launch.status_code==200,launch.text


@pytest.mark.parametrize('interruption',['failure','stop'])
def test_four_pool_fss_resume_from_api_preserves_passing_rows(cluster,monkeypatch,interruption):
    client=setup_cluster(cluster,monkeypatch)
    cluster.cpu_nodes.append(node('standard-e6','VM.Standard.E6.Flex',**{cpu_pools.POOL_LABEL:'standard-e6'}))
    names=('standard-e6','amd1','intel1','arm1')
    form=dict(mode='vendor-q8',intel_runtime='openvino',selections=[dict(node=n,image=IMG) for n in names],
              shared_pvc='models',check_storage=True)
    payload=client.post(BASE+'/pool-comparisons/preview',json=form).json()
    assert payload['total']==24 and len(payload['storage'])==4
    body=dict(form=form,review=payload['review'],confirmation=cluster.s.environment_name)
    rid=client.post(BASE+'/pool-comparisons/runs',json=body).json()['id']
    pods={};starts=Counter();samples=Counter();fail_once=[True]
    def kube(ns,*args,data=None,**kw):
        if args[0]=='create':
            pod=json.loads(data); spec=pod['spec'];name=pod['metadata']['name']
            worker=spec['affinity']['nodeAffinity']['requiredDuringSchedulingIgnoredDuringExecution']['nodeSelectorTerms'][0]['matchFields'][0]['values'][0]
            starts[worker]+=1
            spec['nodeName']=worker;pod['metadata']['uid']=str(starts[worker])+name
            init,=spec['initContainers']
            assert init['name']=='weights' and init['volumeMounts'][1]['readOnly']
            assert init['volumeMounts'][1]['subPath'].endswith('/Q8_0')
            assert spec['securityContext']['fsGroup']==65532
            assert sum('emptyDir' in vol for vol in spec['volumes'])==1
            pod['status']={'phase':'Running','podIP':'192.0.2.1','conditions':[{'type':'Ready','status':'True'}],
                           'initContainerStatuses':[{'name':'weights','state':{'terminated':{'exitCode':0,'startedAt':'2026-01-01T00:00:00Z','finishedAt':'2026-01-01T00:00:03Z'}}}],
                           'containerStatuses':[dict(name=c['name'],imageID=c['image']) for c in spec['containers']]}
            pods[name]=pod
            return '{}'
        if args[:2]==('get','pods'):
            return json.dumps({'items':[p for p in pods.values() if args[3]=='experiment='+p['metadata']['labels']['experiment']]})
        if args[:2]==('get','node'):
            return json.dumps(next(n for n in cluster.cpu_nodes if n['metadata']['name']==args[2]))
        if args[:2]==('get','pod'): return json.dumps(pods[args[2]])
        if args[0] in ('exec','logs','describe'): return ''
        if args[0]=='delete':
            for k,p in list(pods.items()):
                if args[3] in [label+'='+v for label,v in p['metadata']['labels'].items()]: del pods[k]
            return ''
        raise AssertionError(args)
    monkeypatch.setattr(bench.engine,'kube',kube)
    def measure(kube,ns,pod,c,row):
        w=row['selected'];key=(w,row['backend'],row['repeat'])
        samples[key]+=1
        if interruption=='stop' and w=='arm1' and fail_once:
            fail_once.pop()
            (bench.folder(rid)/('stop-'+bench.latest_job(rid)['id'])).touch()
        if interruption=='failure' and w=='arm1' and row['repeat']==2 and fail_once:
            fail_once.pop();raise ValueError('Simulated failure')
        metrics=dict(prompt_tokens=415,output_tokens=128,output_sha256='a'*64,ttft_ms=1000.,prefill_tps=100.,decode_tps=20.)
        return dict(workers=[dict(rank=0,node=w,hardware=dict(cpu=c['shape'],numa='node0',cpus=list(range(16))),metrics=metrics)],
                    batch_seconds=8.,llama_commit='sample',backend_evidence='fixture',prompt_sha256='c'*64)
    monkeypatch.setattr(inference.runner.paired,'measure',measure)
    def execute():
        job=db.claim_next()
        result=bench.execute(cluster,rid,job['id'])
        db.complete(job['id'],result)
        return result['status']
    assert execute()==('partial' if interruption=='failure' else 'cancelled') and not pods
    run=BASE+'/runs/'+rid
    before=client.get(run).json()
    assert before['state']==('Partial' if interruption=='failure' else 'Cancelled') and len(before['pool_stages'])==4
    old={(r['worker'],r['backend'],r['repeat']):r['attempt'] for r in before['rows'] if r['status']=='passed'}
    assert client.post(run+'/continue',json={'confirmation':cluster.s.environment_name}).status_code==200
    assert execute()=='passed' and not pods
    after=client.get(run).json()
    assert all(g['rankable'] for g in after['groups']) and after['state']=='Completed'
    rows=list(csv.DictReader(client.get(run+'/export/csv').text.splitlines()))
    assert len(rows)==len({(r['worker'],r['backend'],r['repeat']) for r in rows})==24
    assert starts==(dict.fromkeys(names,1)|{'arm1':2} if interruption=='failure' else dict.fromkeys(names,2))
    for r in rows:
        key=(r['worker'],r['backend'],int(r['repeat']))
        assert r['shared_pvc']=='models' and float(r['staging_s'])==3
        if key in old: assert samples[key]==1 and r['attempt']==old[key]


def test_disk_budget_rejects_low_disk_before_pod_creation(cluster,monkeypatch):
    setup_cluster(cluster,monkeypatch,12)
    with pytest.raises(ValueError,match='12.0 GiB'):
        pool_storage.review(cluster,dict(nodes=['worker'],profile={'quantization':'Q8_0'},shared_pvc='models'))


def test_cleanup_timeout_rechecks_owner_selector():
    def kube(ns,*args,**kw):
        if args[0]=='delete': raise RuntimeError('timed out waiting')
        assert args==('get','pods','-l','experiment=mine','-o','json')
        return json.dumps({'items':remaining})
    remaining=[]
    inference.runner.delete_owned(kube,'ns','pods','experiment=mine')
    remaining.append({})
    with pytest.raises(RuntimeError,match='timed out'): inference.runner.delete_owned(kube,'ns','pods','experiment=mine')


@pytest.mark.parametrize('kind,node_name',[('ampere-pytorch','arm1'),('direct-onednn','intel1')])
def test_optional_runtime_api_manifest_and_qualification(cluster,monkeypatch,tmp_path,kind,node_name):
    client=setup_cluster(cluster,monkeypatch);aio=kind=='ampere-pytorch'
    form=dict(experiment=kind,node=node_name)
    if not aio: form.update(runtime_image=IMG,shared_pvc='models')
    plan=client.post(BASE+'/runtime-experiments/preview',json=form).json()
    assert plan['total']==6
    pod=runtime_experiments.manifest(plan['config'],'a'*32)['spec']
    if aio: assert 'model_run.py' in pod['containers'][0]['command'][2]
    else: assert pod['initContainers'][0]['volumeMounts'][1]['readOnly']
    cfg=plan['config']
    logs=['PROOF {}']+(['PROOF {}','QUALIFIED {}'] if aio else [])
    for n in range(1,4):
        for k,engine in enumerate(('off','on') if aio else ('ggml','onednn')):
            logs.append('ROW '+json.dumps(dict(mode=k,backend=engine,repeat=n,prompt_tokens=415,output_tokens=128,
                          ttft_ms=100.,output_tps=5.,prefill_tps=50.,decode_tps=6.)))
    with pytest.raises(ValueError,match='qualification'):
        runtime_experiments.save_results(tmp_path,'\n'.join(logs),cfg,True)
    logs.append('FULL_MODEL_COMPLETE' if aio else 'QUALIFIED_AND_TIMED')
    runtime_experiments.save_results(tmp_path,'\n'.join(logs),cfg,True)
    assert len(list(csv.DictReader((tmp_path/'runs.csv').open())))==6


def test_fss_seed_job_and_runtime_targets():
    p=ROOT/'workloads/inference'
    job=json.loads(subprocess.check_output([sys.executable,str(p/'seed-fss.py'),'--namespace','samples','--claim','models','--image',IMG]))
    spec=job['spec']['template']['spec']
    assert spec['volumes']==[{'name':'models','persistentVolumeClaim':{'claimName':'models'}}]
    code=spec['containers'][0]['command'][2]
    compile(code,'seed','exec')
    assert 'Q8_0' in code and 'https://huggingface.co/' in code
    for name in ('Dockerfile','Dockerfile.portable','Dockerfile.zendnn'):
        lines=(p/name).read_text().split('AS runtime-only')[1]
        stage,bundled=lines.split('FROM runtime-base AS bundled')
        assert 'COPY --from=weights' not in stage and 'COPY --from=weights' in bundled
