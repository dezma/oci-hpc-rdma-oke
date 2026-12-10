"""Exercise paired UI jobs, CSV provenance, image selection and missing dispatch evidence."""
import csv
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest
from app import benchmark_api, benchmarks, cpu_pools, db, inference
from app.main import app
from test_web_benchmarks import Cluster

IMAGE='registry.example/team/inference@sha256:'+'a'*64
run=inference.runner


@pytest.mark.parametrize('shape,arch,vendor,quantization', [
    ('VM.Standard.E6.Ax.Flex','amd64','zendnn','Q8_0'),
    ('BM.Standard.E6.192','amd64','zendnn','Q8_0'),
    ('VM.Standard.A4.Ax.Flex','arm64','ampere','Q4_K_M'),
    ('BM.Standard4.Ax.120','amd64','mkl','Q4_K_M')])
def test_review_queue_and_export(monkeypatch,shape,arch,vendor,quantization):
    cluster=Cluster()
    inventory=cluster.inventory
    def nodes():
        data=inventory()
        for n in data['nodes']:n.update(shape=shape,arch=arch)
        return data
    cluster.inventory=nodes
    monkeypatch.setattr(benchmark_api,'get_provider',lambda _:cluster)
    monkeypatch.setattr(benchmark_api,'load_settings',lambda:cluster.s)
    db.init_db()
    client=TestClient(app,headers={'Authorization':'Bearer demo'})
    api='/api/v1/benchmarks'
    workers=client.get(api+'/catalog').json()['workers']
    assert workers[0]['paired_backend']==vendor
    form=dict(image=IMAGE,goal='paired',nodes=['worker-a'],repeats=2,threads=4,tokens=32)
    def review(f):
        return client.post(api+'/inference/preview',json=f)
    assert review({**form,'nodes':['worker-a','worker-b']}).status_code>=400
    assert review({**form,'optimized_image':IMAGE}).status_code>=400
    preview=review(form).json()
    cfg=preview['config']
    assert cfg['profile']['quantization']==quantization and preview['total']==4
    assert cfg['vendor']==vendor
    launch=client.post(api+'/inference/runs',json=dict(form=form,review=preview['review'],confirmation=cluster.s.environment_name))
    assert launch.status_code==200,launch.text
    rid=launch.json()['id']
    expected=['ggml',vendor,vendor,'ggml']
    assert [r['backend'] for r in run.schedule(cfg)]==expected
    rows=[]
    def measurement(kube,objects,c,row,dest,run_id):
        assert row['selected']=='worker-a' and c['threads']==4 and c['tokens']==32 and run_id==rid
        dest.mkdir()
        rows.append(row['backend'])
        return dict(prefill_tps=2.,decode_tps=1.,ttft_ms=4.,requests_per_s=.5,output_tps=16.,
                    output_tokens_per_request=32,prompt_tokens=415,cpu_ids='0,1,2,3',numa='node0',
                    output_sha256='0'*64,prompt_sha256='1'*64,llama_commit='a'*9,
                    backend_evidence='fixture',zendnn_q8_prefill_verified=(row['backend']=='zendnn') if vendor=='zendnn' else '')
    monkeypatch.setattr(run,'trial',measurement)
    assert run.experiment(SimpleNamespace(kube=None,objects=None),cfg,benchmarks.folder(rid),rid,
                          lambda *a:None,lambda:False,lambda:None)=='passed'
    detail=client.get(api+'/runs/'+rid).json()
    assert rows==expected and len(detail['comparisons'])==4
    download=client.get(api+'/runs/'+rid+'/export/csv')
    result=list(csv.DictReader(io.StringIO(download.text)))
    assert [r['backend'] for r in result]==expected
    assert {r['quantization'] for r in result}=={quantization}
    if vendor=='ampere':
        assert [r['image'] for r in result]==[IMAGE,run.paired.AMPERE,run.paired.AMPERE,IMAGE]
    assert all(r['cpu_ids']=='0,1,2,3' for r in result)
    assert quantization in client.get(api+'/runs/'+rid+'/export/html').text


def test_vendor_pod_placement_and_resources():
    cfg=dict(profile=run.PROFILE,vendor='ampere',threads=8,pull_secret='private',optimized_pull_secret='private',image=IMAGE)
    a=SimpleNamespace(namespace='test',ranks=8,image=IMAGE,run_id='test')
    pod,=benchmarks.engine.objects(a,'test',['chosen-worker'],'local')
    spec=pod['spec']; run.paired.setup_pod(spec,cfg,{'image':run.paired.AMPERE,'backend':'ampere'})
    assert len(spec['containers'])==2
    server,client=spec['containers']
    assert server['image']==run.paired.AMPERE and client['image']==IMAGE
    assert server['resources']['requests']['cpu']=='7950m'
    assert spec['imagePullSecrets']==[{'name':'private'}]
    assert spec['affinity']['nodeAffinity']['requiredDuringSchedulingIgnoredDuringExecution']['nodeSelectorTerms'][0]['matchFields'][0]['values']==['chosen-worker']
    assert not cpu_pools.vendor_for('VM.Standard.E6.Flex','arm64')
    assert not cpu_pools.vendor_for('VM.Standard.A1.Flex','arm64')


@pytest.mark.parametrize('marker,passes',[('OKE_Q8_PREFILL_MATMUL_OK batch=415',True),
                                         ('OKE_Q8_PREFILL_MATMUL_OK batch=2',False),('',False)])
def test_zendnn_requires_timed_prefill_and_verbose_log(tmp_path,monkeypatch,marker,passes):
    from contextlib import contextmanager
    spec=importlib.util.spec_from_file_location('paired_client',inference.DIR/'paired_client.py')
    peer=importlib.util.module_from_spec(spec);spec.loader.exec_module(peer)
    gate=tmp_path/'oke-zendnn-measured'
    log=tmp_path/'oke-infer-server-0.log'
    maps=tmp_path/'maps';maps.write_text('/opt/libzendnnl.so')
    monkeypatch.setattr(peer,'Path',lambda p:maps if p=='/proc/42/maps' else tmp_path/Path(p).name)
    monkeypatch.setattr(peer.os,'sched_getaffinity',lambda pid:{2,3})
    @contextmanager
    def proc(cmd,path):
        assert peer.os.environ['LLAMA_ARG_LOG_VERBOSITY']=='4' and cmd[2]=='2,3'
        path.write_text('');yield SimpleNamespace(pid=42)
    def request(n,warm=False):
        assert gate.exists()!=warm
        with log.open('a') as stream:
            stream.write(('OKE_Q8_PREFILL_MATMUL_OK batch=415' if warm else marker)+'\n')
        return {'prompt_tokens':415}
    agent=SimpleNamespace(cpu_info=lambda t:dict(vendor='AuthenticAMD',numa='node0',cpus=[2,3]),
                          ENGINES=tmp_path,MODEL=tmp_path/'model',PROFILE={'llama_commit':'a'},
                          process=proc,await_service=lambda *a:None,request_tokens=request)
    config=dict(vendor='zendnn',backend='zendnn',threads=2,tokens=32)
    with patch.dict(peer.os.environ):
        if passes:assert peer.x86_request(agent,config)[-1]=='measured Q8_0 prefill matmul'
        else:
            with pytest.raises(ValueError,match='evidence mismatch'):peer.x86_request(agent,config)
    assert not gate.exists()


def test_a4_runner_checks_real_trial_identity_and_core_drift(tmp_path):
    cfg=dict(vendor='ampere',goal='paired',threads=2,tokens=32,namespace='test',shape='VM.Standard.A4.Flex',
             network='standard',node_selector={'hpc.oke.dev/pool':'example'},image=IMAGE,optimized_image=run.paired.AMPERE,
             optimized_pull_secret='',pull_secret='',workers=[dict(name='selected-worker',uid='uid',boot_id='boot')],
             profile=run.PROFILE,repeats=1,nodes=['selected-worker'],backend='ggml')
    masks=[[1,2],[1,3]]
    def kube(ns,*args,data=None,timeout=120):
        if args[0]=='create':
            pod.update(json.loads(data))
            return ''
        if args[:2]==('get','node'):
            return json.dumps(dict(metadata={'uid':'uid'},status={'nodeInfo':{'bootID':'boot'}}))
        if args[:2] in [('get','pod'),('get','pods')]:
            item=deepcopy(pod)
            item['spec']['nodeName']='selected-worker'
            item['status']=dict(phase='Running',podIP='192.0.2.1',containerStatuses=[dict(name=b['name'],imageID=b['image']) for b in item['spec']['containers']],conditions=[dict(type='Ready',status='True')])
            return json.dumps({'items':[item]} if args[1]=='pods' else item)
        if args[0]=='exec' and '-i' in args:
            assert args[args.index('-c')+1]=='client'
            opts=json.loads(args[-1])
            return 'OKE_PAIRED_RESULT='+json.dumps(dict(metrics=dict(prompt_tokens=415,output_tokens=32,prefill_tps=2.,decode_tps=1.,ttft_ms=5.,
                                                latency_s=2.,output_sha256='a'*64),cpus=masks.pop(0),numa='node0',
                                   prompt_sha256='b'*64,llama_commit='a'*9,backend_evidence=opts['backend']))
        return ''
    pod={}
    baseline,optimized=run.schedule(cfg)
    first=run.trial(kube,benchmarks.engine.objects,cfg,baseline,tmp_path/'baseline','sample')
    assert first['cpu_ids']=='1,2' and first['output_tps']==16.
    with pytest.raises(ValueError,match='CPU placement changed'):
        run.trial(kube,benchmarks.engine.objects,cfg,optimized,tmp_path/'optimized','sample')
    assert (tmp_path/'optimized'/'error.txt').is_file()


@pytest.mark.parametrize('trace,passed', [('MKL_VERBOSE SGEMM(N,T,415,4,4)',True),('MKL_VERBOSE Intel(R) oneMKL',False),('',False)])
def test_intel_pool_pair_requires_measured_gemm(tmp_path,monkeypatch,trace,passed):
    from contextlib import contextmanager
    spec=importlib.util.spec_from_file_location('paired_client',inference.DIR/'paired_client.py')
    peer=importlib.util.module_from_spec(spec);spec.loader.exec_module(peer)
    maps=tmp_path/'maps';maps.write_text('/opt/mkl/lib/libmkl_rt.so')
    monkeypatch.setattr(peer,'Path',lambda p:maps if p=='/proc/42/maps' else tmp_path/Path(p).name)
    monkeypatch.setattr(peer.os,'sched_getaffinity',lambda pid:{2,3})
    log=tmp_path/'oke-infer-server-0.log'
    @contextmanager
    def proc(cmd,path):
        assert cmd[:3]==['stdbuf','-oL','-eL'] and peer.os.environ['MKL_VERBOSE']=='1'
        path.write_text('');yield SimpleNamespace(pid=42)
    def request(n,warm=False):
        with log.open('a') as stream:
            stream.write(('MKL_VERBOSE SGEMM(N,T,2,4,4)' if warm else trace)+'\n')
        return {'prompt_tokens':415}
    agent=SimpleNamespace(cpu_info=lambda t:dict(vendor='GenuineIntel',numa='node0',cpus=[2,3]),
                          ENGINES=tmp_path,MODEL=tmp_path/'model',PROFILE={'llama_commit':'a'},
                          process=proc,await_service=lambda *a:None,request_tokens=request)
    config=dict(vendor='mkl',backend='mkl',threads=2,tokens=32)
    with patch.dict(peer.os.environ):
        if passed: assert peer.x86_request(agent,config)[0]['measured_mkl_gemm_calls']==1
        else:
            with pytest.raises(ValueError,match='dispatch evidence'):peer.x86_request(agent,config)


@pytest.mark.parametrize('quantization,count,memory', [('Q4_K_M',2,'12Gi'), ('Q8_0',3,'20Gi')])
@pytest.mark.parametrize('backend', ['ggml','ampere'])
def test_arm_weights_stage_precedes_both_engines(tmp_path,quantization,count,memory,backend):
    import hashlib
    import subprocess
    source=tmp_path/'model'; source.mkdir()
    shared=tmp_path/'trial'; shared.mkdir()
    shards={}
    for i in range(count):
        shard=source/f'model-{i}.gguf'
        shard.write_bytes(bytes([i])*4096)
        shards[shard.name]=hashlib.sha256(shard.read_bytes()).hexdigest()
    cfg=dict(profile={'quantization':quantization,'shards':shards},vendor='ampere',threads=4,
             pull_secret='auth',optimized_pull_secret='auth',image=IMAGE)
    a=SimpleNamespace(namespace='test',ranks=4,image=IMAGE,run_id='trial')
    pod,=benchmarks.engine.objects(a,'trial',['arm'],'local')
    server_image=IMAGE if backend=='ggml' else run.paired.AMPERE
    spec=pod['spec']
    run.paired.setup_pod(spec,cfg,{'backend':backend,'image':server_image})
    weights,=spec['initContainers']
    server,client=spec['containers']
    assert weights['image']==client['image']==IMAGE and server['image']==server_image
    assert weights['resources']['limits']['memory']==weights['resources']['requests']['memory']==memory
    assert client['resources']['limits']['memory']=='512Mi'
    assert weights['volumeMounts']==server['volumeMounts']==client['volumeMounts']
    assert 'medium' not in spec['volumes'][0]['emptyDir']
    command=weights['command'].copy()
    command[2]=command[2].replace('/opt/model',str(source)).replace('/trial',str(shared))
    subprocess.run(command,check=True)
    assert all(hashlib.sha256((shared/name).read_bytes()).hexdigest()==digest for name,digest in shards.items())
    shard.write_bytes(b'bad')
    assert subprocess.run(command,capture_output=True).returncode!=0


def test_arm_measurement_client_never_opens_model_weights(tmp_path,monkeypatch,capsys):
    import hashlib
    import sys
    spec=importlib.util.spec_from_file_location('arm_client',inference.DIR/'paired_client.py')
    client=importlib.util.module_from_spec(spec); spec.loader.exec_module(client)
    (tmp_path/'agent.py').write_bytes(b'fixture')
    profile={'shards':{'absent.gguf':'f'*64}}
    fake=SimpleNamespace(PROFILE=profile,MODEL=tmp_path/'absent.gguf',PROMPT_SHA='a'*64)
    monkeypatch.setitem(sys.modules,'agent',fake)
    monkeypatch.setattr(sys,'path',sys.path.copy())
    monkeypatch.setattr(client,'Path',lambda _:tmp_path)
    monkeypatch.setattr(client,'external_request',lambda *_:({'prompt_tokens':415,'output_tokens':32},'node0',[1],'abc','verified'))
    client.main(dict(vendor='ampere',tokens=32,agent_sha256=hashlib.sha256(b'fixture').hexdigest(),profile=profile))
    assert 'OKE_PAIRED_RESULT=' in capsys.readouterr().out


def test_failed_weights_init_reports_container_and_reason():
    pod={'metadata':{'name':'arm'},'status':{'phase':'Failed','initContainerStatuses':[
        {'name':'weights','state':{'terminated':{'exitCode':137,'reason':'OOMKilled'}}}]}}
    with pytest.raises(ValueError,match='weights.*137.*OOMKilled'):
        run.wait_ready(lambda *_:json.dumps({'items':[pod]}),'ns','trial',['arm'])
    pod['status'].update(phase='Running',conditions=[{'type':'Ready','status':'True'}])
    pod['status']['initContainerStatuses'][0]['state']['terminated']={'exitCode':0,'reason':'Completed'}
    run.wait_ready(lambda *_:json.dumps({'items':[pod]}),'ns','trial',['arm'])


def test_exec_137_preserves_available_container_status():
    cfg=dict(vendor='ampere',profile=run.PROFILE,threads=4,tokens=32)
    def kube(ns,*args,**kwargs):
        if args[0]=='exec': raise RuntimeError('command terminated with exit code 137')
        return json.dumps({'status':{'containerStatuses':[{'name':'client','state':{'terminated':{'exitCode':137,'reason':'OOMKilled'}}}]}})
    with pytest.raises(RuntimeError,match='client: OOMKilled'):
        run.paired.measure(kube,'ns','pod',cfg,{'backend':'ggml'})


@pytest.mark.parametrize('vendor,backend', [('ampere','ggml'), ('ampere','ampere'),
                                             ('openvino','ggml'), ('openvino','openvino')])
def test_kubelet_expanded_server_command_pins_real_pid(tmp_path, vendor, backend, monkeypatch):
    import os
    import re
    import subprocess

    a = SimpleNamespace(namespace='test', ranks=1, image=IMAGE, run_id='test')
    pod, = benchmarks.engine.objects(a, 'test', ['worker'], 'local')
    cfg = dict(vendor=vendor, profile=run.PROFILE, threads=1, image=IMAGE,
               optimized_pull_secret='', pull_secret='')
    run.paired.setup_pod(pod['spec'], cfg, dict(backend=backend, image=IMAGE))
    command = pod['spec']['containers'][0]['command'].copy()
    # In Pod command/args, $$ is an escaped dollar; unresolved $(name) stays literal.
    expanded = re.sub(r'\$\$|\$\(([^)]*)\)', lambda m: '$' if m[0]=='$$' else
                      os.environ.get(m[1], m[0]), command[2])
    assert expanded == (inference.DIR/'ampere-server.sh').read_text()
    stage = tmp_path/'trial'
    stage.mkdir()
    model = next(iter(run.PROFILE['shards']))
    (stage/model).touch()
    cpu = str(min(os.sched_getaffinity(0)))
    (stage/'mask').write_text(cpu)
    server = tmp_path/'llama-server'
    server.write_text('#!/bin/bash\ncase "$1" in --version|--help) exit 0;; esac\n'
                      'awk \'/^Cpus_allowed_list:/ {print $2}\' /proc/self/status\n')
    server.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path)+':'+os.environ['PATH'])
    command[2] = expanded.replace('trial=/trial', 'trial='+str(stage)).replace('/opt/engines/ggml/llama-server',str(server))
    child = subprocess.Popen(command, cwd=tmp_path, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    output, error = child.communicate(timeout=15)
    assert child.returncode == 0, error
    assert (stage/'server.pid').read_text().strip() == str(child.pid)
    assert (stage/'actual').read_text().strip() == output.splitlines()[-1] == cpu
    assert not (stage/'failed').exists()

    (stage/'mask').write_text('invalid-cpu')
    failed = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert failed.returncode
    spec = importlib.util.spec_from_file_location('client',inference.DIR/'paired_client.py')
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    monkeypatch.setattr(client, 'SHARED', stage)
    with pytest.raises(ValueError, match='applying the selected CPU affinity'):
        client.wait_for(lambda: False, 'the server')


@pytest.mark.parametrize('vendor,backend,quant,readiness,outer_timeout', [
    ('ampere','ampere','Q8_0',600,1410), ('ampere','ampere','Q4_K_M',None,1050),
    ('ampere','ggml','Q8_0',None,1050), ('openvino','openvino','Q8_0',None,1050)])
def test_model_readiness_budget_by_engine(vendor,backend,quant,readiness,outer_timeout):
    cfg = dict(vendor=vendor, profile={'quantization':quant}, threads=16, tokens=128)
    def kube(ns,*args,data,timeout):
        options = json.loads(args[-1])
        assert options.get('model_ready_timeout_s') == readiness
        assert timeout == outer_timeout
        raise RuntimeError('end of dispatch fixture')
    with pytest.raises(RuntimeError,match='end of dispatch fixture'):
        run.paired.measure(kube,'ns','pod',cfg,{'backend':backend})


@pytest.mark.parametrize('ready_at,passes', [(310,True), (700,False)])
def test_ampere_delayed_readiness_before_warmup(tmp_path,monkeypatch,ready_at,passes):
    from contextlib import nullcontext
    spec = importlib.util.spec_from_file_location('ampere_client',inference.DIR/'paired_client.py')
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    cpu = '0'
    sys_cpu = tmp_path/'cpu0'
    (sys_cpu/'node0').mkdir(parents=True)
    (sys_cpu/'topology').mkdir()
    for prop in ('physical_package_id','core_id'):
        (sys_cpu/'topology'/prop).write_text('0')
    monkeypatch.setattr(client,'Path',lambda path: sys_cpu if path=='/sys/devices/system/cpu/cpu0' else Path(path))
    for name,text in [('allowed',cpu), ('actual',cpu), ('version','version 943aee2ee')]:
        (tmp_path/name).write_text(text)
    elapsed = 0
    requests = []
    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds
    def get(url):
        assert url == '/health'
        if elapsed < ready_at:
            raise OSError('model loading')
        return nullcontext(SimpleNamespace(status=200))
    def request(count,warm=False):
        requests.append((elapsed,count,warm))
        return {'latency_s':1.0}
    agent = SimpleNamespace(get=get,request_tokens=request)
    monkeypatch.setattr(client,'time',SimpleNamespace(monotonic=lambda: elapsed,sleep=sleep))
    monkeypatch.setattr(client,'SHARED',tmp_path)
    cfg = dict(vendor='ampere',backend='ampere',threads=1,tokens=128,model_ready_timeout_s=600)
    if passes:
        metrics,*_ = client.external_request(agent,cfg)
        assert requests == [(310,2,True),(310,128,False)]
        assert metrics == {'latency_s':1.0,'model_ready_wait_s':310}
    else:
        with pytest.raises(ValueError,match='Ampere Q8_0 model server after 600s'):
            client.external_request(agent,cfg)
        assert elapsed == 600 and not requests
