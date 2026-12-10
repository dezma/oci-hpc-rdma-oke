"""Exercise the generated RDMA manifests and the actual staging commands on private test directories."""
from hashlib import sha256
import subprocess
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from app import benchmarks, inference, main
from app.config import Settings
from test_web_benchmarks import Cluster

engine = benchmarks.engine
image = 'registry.example/team/workloads@sha256:' + 'a'*64


def test_export_combines_pvc_and_device_claim(monkeypatch):
    monkeypatch.setattr(main, 'load_settings', lambda: Settings(rdma_tools_image=image))
    client = TestClient(main.app, headers={'Authorization':'Bearer demo'})
    url = '/api/v1/exports/workload'
    for query, read_only in [({},None), ({'shared_pvc':'fss.inputs'},True),
                             ({'shared_pvc':'fss.inputs','writable':'true'},False)]:
        response = client.get(url, params=query)
        assert response.is_success
        ns, device, claim, pod = yaml.safe_load_all(response.text)
        spec = pod['spec']
        assert spec['resourceClaims'][0]['resourceClaimName'] == claim['metadata']['name']
        assert spec['containers'][0]['resources']['claims'] == [{'name':'rdma'}]
        if read_only is None:
            assert 'volumes' not in spec
        else:
            assert spec['volumes'][0]['persistentVolumeClaim'] == {'claimName':'fss.inputs','readOnly':read_only}
            assert spec['containers'][0]['volumeMounts'][0]['readOnly'] is read_only
    for query in ({'shared_pvc':'wrong/ns'}, {'shared_pvc':'x'*64}, {'writable':'true'}):
        assert client.get(url, params=query).status_code >= 400


def test_benchmark_review_binds_claim_identity(monkeypatch):
    cluster = Cluster()
    claim = {'metadata':{'uid':'first'}, 'status':{'phase':'Bound'},
             'spec':{'volumeName':'pv-1','accessModes':['ReadWriteMany']}}
    original = cluster._json
    def objects(args, **kwargs):
        if args == ['get','pvc','dataset','-n',cluster.s.workload_namespace]:
            return claim
        return original(args)
    monkeypatch.setattr(cluster, '_json', objects)
    monkeypatch.setattr(benchmarks,'settings_image',lambda:image)
    form = benchmarks.Form(nodes=['worker-a','worker-b'],sizes=[2],mode='strong',apps=['copper'],shared_pvc='dataset')
    def review():
        return benchmarks.preview(cluster, form)
    initial = review()
    assert initial['config']['storage_identity'] == {'uid':'first','volume':'pv-1'}
    claim['metadata']['uid'] = 'replacement'
    assert review()['review'] != initial['review']
    claim['spec']['accessModes'] = ['ReadWriteOnce']
    with pytest.raises(ValueError,match='ReadWriteMany'): review()
    claim['status']['phase'] = 'Pending'
    with pytest.raises(ValueError,match='bound PVC'): review()


def test_science_reuses_verified_case_and_rejects_tampered_copy(tmp_path):
    share = tmp_path/'share'
    share.mkdir()
    args = SimpleNamespace(ranks=2, steps=10, image=image, shared_pvc='dataset')
    prepared = []
    def exe(pod, *args, timeout):
        work = tmp_path/pod
        if args[0] == 'python3':
            prepared.append(pod)
            (work/'case').mkdir()
            (work/'case'/'input').write_text('fixture')
            return 'prepared\n'
        shell = args[2].replace('/tmp/',str(work)+'/').replace('/mnt/shared',str(share))
        result = subprocess.run(['sh', '-ec', shell, *args[3:]], text=True, capture_output=True, check=True)
        return result.stdout.replace(str(work)+'/','/tmp/')
    def leg(label):
        folder = tmp_path/label
        folder.mkdir()
        pods = [label+'-a',label+'-b']
        for pod in pods: (tmp_path/pod).mkdir()
        record = engine.case_archive(args, folder, 'copper', 1, 4)
        meta = engine.stage_cases(exe, pods, folder, args, 'copper', 1, record)
        for pod in pods: assert (tmp_path/pod/'case'/'input').read_text() == 'fixture'
        return meta
    first, second = leg('rdma'), leg('tcp')
    assert prepared == ['rdma-a'] and first['reused'] is False and second['reused'] is True
    assert first['case_archive'] == second['case_archive']
    (share/first['case_archive']['directory']/'case.tar').write_bytes(b'bad')
    with pytest.raises(subprocess.CalledProcessError): leg('retry')
    assert not (tmp_path/'retry-a/case').exists()


@pytest.mark.parametrize('vendor',['','ampere'])
def test_pinned_weights_staged_with_device_claim_and_corruption_rejected(tmp_path, vendor):
    args = SimpleNamespace(namespace='work', ranks=2, image=image,pf='pf')
    _, pod = engine.objects(args,'job',['worker'],'rdma')
    source, local = tmp_path/'models', tmp_path/'local'
    source.mkdir()
    local.mkdir()
    (source/'a.gguf').write_bytes(b'model')
    profile = dict(quantization='Q4_K_M', model_revision='pinned',shards={'a.gguf':sha256(b'model').hexdigest()})
    c = dict(profile=profile,image=image,shared_pvc='models',threads=2,vendor=vendor,pull_secret='',optimized_pull_secret='')
    if vendor: inference.runner.paired.setup_pod(pod['spec'],c,dict(image=image,backend='ampere'))
    inference.runner.paired.shared_weights(pod,c)
    spec=pod['spec']
    weights, = spec['initContainers']
    assert spec['containers'][0]['resources']['claims']==[{'name':'rdma'}]
    assert weights['volumeMounts'][-1]['readOnly'] and weights['volumeMounts'][-1]['subPath']=='models/pinned/Q4_K_M'
    assert all(m['name']!='model-source' for box in spec['containers'] for m in box['volumeMounts'])
    assert spec['volumes'][-1]['persistentVolumeClaim'] == {'claimName':'models','readOnly':True}
    shell=weights['command'][2].replace('/opt/model',str(source)).replace('/trial',str(local))
    def copy():
        return subprocess.run(['sh','-ec',shell,*weights['command'][3:]], capture_output=True)
    assert copy().returncode == 0 and (local/'a.gguf').read_bytes()==b'model'
    (source/'a.gguf').write_bytes(b'corrupt')
    assert copy().returncode != 0
