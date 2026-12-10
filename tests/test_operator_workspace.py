import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys

import pytest
import yaml

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('workspace_helper',ROOT/'control/bootstrap/operator_workspace.py')
ws=importlib.util.module_from_spec(spec)
spec.loader.exec_module(ws)


def test_shared_disk_accounts_for_staging_and_layers(tmp_path,monkeypatch):
    layers,staging=tmp_path/'layers',tmp_path/'temp'
    layers.mkdir(); staging.mkdir()
    monkeypatch.setattr(ws,'checked',lambda *args: json.dumps({'store':{'graphRoot':str(layers),'imageCopyTmpDir':str(staging)}}))
    monkeypatch.setattr(ws.shutil,'disk_usage',lambda path:SimpleNamespace(free=39*ws.GIB))
    with pytest.raises(ValueError,match='Insufficient build space'):
        ws.disk_check('inference')
    ws.disk_check('science')


@pytest.mark.parametrize('repository', ['hpc-benchmarks', 'hpc-science'])
def test_current_build_id_and_digest_only_after_success(tmp_path,monkeypatch,repository):
    monkeypatch.setattr(ws,'STATE',tmp_path/'state')
    monkeypatch.setattr(ws,'PROJECT',ROOT)
    monkeypatch.setattr(ws,'CONFIG',tmp_path/'missing-config.json')
    monkeypatch.setattr(ws,'checked',lambda *_: pytest.fail('An explicit repository should not call the OCI CLI'))
    monkeypatch.setattr(ws,'disk_check',lambda profile:None)
    monkeypatch.setattr(ws,'boot_id',lambda:'boot')
    target='fra.ocir.io/lab/'+repository
    built='sha256:'+'a'*64; manifest='sha256:'+'b'*64; calls=[]
    def fake_run(args,**kwargs):
        calls.append(args)
        if args[1]=='build':
            Path(args[args.index('--iidfile')+1]).write_text(built)
        elif args[1]=='push':
            assert args[-2:] == [built,'docker://'+target+':cpu']
            Path(args[args.index('--digestfile')+1]).write_text(manifest)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(ws.subprocess,'run',fake_run)
    ws.run_build('inference')
    ws.publish('inference',target)
    folder=ws.STATE/'inference'
    assert ws.read(folder/'published.json')['reference']==target+'@'+manifest
    def no_space(kind): raise ValueError('low space')
    monkeypatch.setattr(ws,'disk_check',no_space)
    with pytest.raises(ValueError,match='low space'): ws.run_build('inference')
    with pytest.raises(ValueError,match='No successful current build'): ws.publish('inference',target)
    assert [c[1] for c in calls]==['build','run','image','login','push']
    assert '/opt/oke-inference/agent.py' in calls[1][-1]


def test_concurrent_build_leaves_active_job_alone(tmp_path,monkeypatch):
    monkeypatch.setattr(ws,'STATE',tmp_path);monkeypatch.setattr(ws,'boot_id',lambda:'boot')
    with ws.exclusive():
        with pytest.raises(ValueError,match='Another managed image'): ws.run_build('science')
    assert ws.read(tmp_path/'science/status.json')['state']=='failed'


def test_repo_only_creates_on_confirmed_project_absence(monkeypatch):
    cfg={'region':'eu-frankfurt-1','compartment_id':'ocid1.compartment.oc1..project'}
    monkeypatch.setattr(ws,'read',lambda _: cfg)
    calls=[]
    def lookup(*command):
        calls.append(command)
        if 'list' in command: return '{"data":{"items":[]}}'
        return json.dumps({'data': repo_row()})
    monkeypatch.setattr(ws,'checked',lookup)
    with pytest.raises(ValueError,match='No such repository'): ws.ensure_repo('hpc-benchmarks',False)
    ws.ensure_repo('hpc-benchmarks',True)
    create=[cmd for cmd in calls if 'create' in cmd]
    assert len(create)==1 and create[0][-2:]==('--is-public','false') and cfg['compartment_id'] in create[0]
    def denied(*cmd):
        assert 'create' not in cmd
        raise subprocess.CalledProcessError(1,cmd)
    monkeypatch.setattr(ws,'checked',denied)
    with pytest.raises(ValueError,match='Cannot list project repositories'): ws.ensure_repo('hpc-benchmarks',True)
    cfg['compartment_id']='ocid1.tenancy.oc1..root'
    with pytest.raises(ValueError,match='project compartment'): ws.ensure_repo('hpc-benchmarks',True)


SCOPE={'region':'eu-frankfurt-1','compartment_id':'ocid1.compartment.oc1..project'}

def repo_row(**changes):
    return {'display-name':'hpc-benchmarks','compartment-id':SCOPE['compartment_id'],'namespace':'testns',
            'is-public':False,'lifecycle-state':'AVAILABLE',**changes}


@pytest.mark.parametrize(('profile','tag','new'), [('tools','tools',True),('science','benchmark',False),('inference','cpu',False),('inference-portable','cpu-portable',False)])
def test_automatic_publish_without_input(tmp_path,monkeypatch,profile,tag,new):
    import builtins
    monkeypatch.setattr(builtins,'input',lambda *a:pytest.fail('publish asked for input'))
    monkeypatch.setattr(ws,'STATE',tmp_path)
    monkeypatch.setattr(ws,'project_config',lambda:SCOPE)
    monkeypatch.setattr(ws,'registry_hosts',lambda cfg:('fra.ocir.io','eu-frankfurt-1.ocir.io'))
    iid='sha256:'+'1'*64; digest='sha256:'+'b'*64
    folder=tmp_path/profile; folder.mkdir(); ws.record(folder/'status.json',{'state':'built','image':iid})
    cli=[]; pushes=[]
    def oci(*args):
        assert args[:4]==(ws.OCI,'artifacts','container','repository')
        assert args[args.index('--compartment-id')+1]==SCOPE['compartment_id']
        assert args[args.index('--region')+1]==SCOPE['region'] and 'instance_principal' in args
        cli.append(args[4])
        if args[4]=='create':
            assert args[args.index('--is-public')+1]=='false'
            return json.dumps({'data':repo_row()})
        return json.dumps({'data':{'items':[] if new else [repo_row()]}})
    def podman(args,**kwargs):
        if args[1]=='push':
            pushes.append(args[-1]); assert args[-2]==iid
            Path(args[args.index('--digestfile')+1]).write_text(digest)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(ws,'checked',oci); monkeypatch.setattr(ws.subprocess,'run',podman)
    ws.publish(profile)
    assert cli==(['list','create'] if new else ['list'])
    assert pushes==['docker://fra.ocir.io/testns/hpc-benchmarks:'+tag]
    assert ws.read(folder/'published.json')['reference']=='fra.ocir.io/testns/hpc-benchmarks@'+digest


@pytest.mark.parametrize('problem',['unbuilt','failed','pruned','signed-out'])
def test_build_and_login_precede_remote_changes(tmp_path,monkeypatch,problem):
    monkeypatch.setattr(ws,'STATE',tmp_path)
    monkeypatch.setattr(ws,'registry_hosts',lambda cfg:('fra.ocir.io',))
    monkeypatch.setattr(ws,'project_config',lambda:SCOPE)
    monkeypatch.setattr(ws,'checked',lambda *_:pytest.fail('Unexpected OCI command'))
    folder=tmp_path/'tools'; folder.mkdir()
    if problem!='unbuilt':
        ws.record(folder/'status.json',{'state':'failed' if problem=='failed' else 'built','image':'a'*64})
    def run(args,**kwargs):
        assert problem not in ('unbuilt','failed') and args[1] in ('image','login')
        return SimpleNamespace(returncode=int((problem=='pruned' and args[1]=='image') or args[1]=='login'))
    monkeypatch.setattr(ws.subprocess,'run',run)
    with pytest.raises(ValueError,match='oke-hpc build tools|sudo podman login'): ws.publish('tools')
    assert not (folder/'published.json').exists()


@pytest.mark.parametrize('row',[repo_row(**{'is-public':True}),repo_row(**{'lifecycle-state':'DELETING'}),
                                repo_row(**{'compartment-id':'ocid1.compartment.oc1..other'}),
                                repo_row(**{'namespace':''}),repo_row(**{'repository-type':'PULL_THROUGH_CACHE'}),{}])
def test_wrong_public_or_incomplete_match_is_not_used_or_created(monkeypatch,row):
    def lookup(*args):
        assert args[4]=='list'
        return json.dumps({'data':{'items':[row]}})
    monkeypatch.setattr(ws,'checked',lookup)
    with pytest.raises(ValueError): ws.ensure_repo('hpc-benchmarks',True,cfg=SCOPE,private_only=True)


@pytest.mark.parametrize('concurrent',[True,False])
def test_create_conflict_requires_exact_private_match_on_recheck(monkeypatch,concurrent):
    calls=[]
    def lookup(*args):
        calls.append(args[4])
        if args[4]=='create': raise subprocess.CalledProcessError(1,args)
        return json.dumps({'data':{'items':[repo_row()] if len(calls)>1 and concurrent else []}})
    monkeypatch.setattr(ws,'checked',lookup)
    if concurrent:
        assert ws.ensure_repo('hpc-benchmarks',True,cfg=SCOPE,private_only=True)['namespace']=='testns'
    else:
        with pytest.raises(ValueError,match='Nothing was pushed'): ws.ensure_repo('hpc-benchmarks',True,cfg=SCOPE,private_only=True)
    assert calls==['list','create','list']


def test_named_private_repo_and_failed_push_are_retryable(tmp_path,monkeypatch):
    monkeypatch.setattr(ws,'STATE',tmp_path); monkeypatch.setattr(ws,'project_config',lambda:SCOPE)
    monkeypatch.setattr(ws,'registry_hosts',lambda cfg:('fra.ocir.io',))
    folder=tmp_path/'tools'; folder.mkdir()
    ws.record(folder/'status.json',{'state':'built','image':'a'*64})
    def repo(name,create,*,cfg,private_only):
        assert (name,create,cfg,private_only)==('my-project-images',True,SCOPE,True)
        return repo_row(**{'display-name':name})
    monkeypatch.setattr(ws,'ensure_repo',repo)
    def podman(args,**kwargs):
        if args[1]=='push':
            assert args[-1]=='docker://fra.ocir.io/testns/my-project-images:tools'
            raise subprocess.CalledProcessError(125,args)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(ws.subprocess,'run',podman)
    with pytest.raises(ValueError,match='without rebuilding'): ws.publish('tools','my-project-images')
    assert not (folder/'published.json').exists() and ws.read(folder/'status.json')['state']=='built'


def test_host_derived_from_operator_region_and_existing_regional_login(monkeypatch):
    info={'regionKey':'FRA','realmKey':'oc1','regionIdentifier':'eu-frankfurt-1'}
    class Conn:
        def __init__(self,*args,**kwargs): assert args==('169.254.169.254',) and kwargs['timeout']<=5
        def request(self,m,p,headers):
            assert (m,p,headers)==('GET','/opc/v2/instance/regionInfo',{'Authorization':'Bearer Oracle'})
        def getresponse(self): return SimpleNamespace(status=200,read=lambda _:json.dumps(info).encode())
        def close(self): pass
    monkeypatch.setattr(ws.http.client,'HTTPConnection',Conn)
    hosts=ws.registry_hosts(SCOPE)
    assert hosts==('fra.ocir.io','eu-frankfurt-1.ocir.io','ocir.eu-frankfurt-1.oci.oraclecloud.com')
    monkeypatch.setattr(ws.subprocess,'run',lambda args,**kwargs:SimpleNamespace(returncode=int(args[-1]!=hosts[1])))
    assert ws.logged_in_host(hosts)==hosts[1]
    info['regionIdentifier']='us-ashburn-1'
    with pytest.raises(ValueError,match='regional OCIR'): ws.registry_hosts(SCOPE)


def test_registry_iam_and_workspace_only_update(tmp_path):
    import hashlib,zipfile
    policy=(ROOT/'terraform/iam.tf').read_text()
    repo_statements=[line for line in policy.splitlines() if 'REPOSITORY_' in line]
    assert len(repo_statements)==1 and 'in compartment id ${var.compartment_ocid}' in repo_statements[0]
    assert '{REPOSITORY_INSPECT, REPOSITORY_CREATE}' in repo_statements[0]
    assert "'ListContainerRepositories'" in repo_statements[0] and "'CreateContainerRepository'" in repo_statements[0]
    subprocess.run([sys.executable,str(ROOT/'provisioning/package-release.py'),'--mode','workspace','--output-dir',str(tmp_path)],check=True)
    (archive,)=tmp_path.glob('*.zip')
    with zipfile.ZipFile(archive) as z:
        entries={p.removeprefix(archive.stem+'/'):z.read(p) for p in z.namelist()}
    assert set(entries)=={'provisioning/update-operator-cli.sh','control/bootstrap/operator_workspace.py'}
    assert 'expected='+hashlib.sha256(entries['control/bootstrap/operator_workspace.py']).hexdigest() in entries['provisioning/update-operator-cli.sh'].decode().splitlines()


def test_operator_default_and_cloud_init_entrypoints():
    schema=yaml.safe_load((ROOT/'terraform/schema.yaml').read_text())['variables']
    assert schema['operator_boot_volume_gbs']['default']==100
    block=(ROOT/'terraform/variables.tf').read_text().split('variable "operator_boot_volume_gbs"',1)[1].split('\nvariable ',1)[0]
    import re
    assert re.search(r'default\s*=\s*100\b',block)
    cloud=(ROOT/'terraform/operator/cloud-init.sh.tftpl').read_text()
    command=[i for i in cloud.splitlines() if i.startswith('dnf -y install ')][0].split()
    assert {'tmux','podman','oci-utils','unzip','openssh-clients'}<=set(command)
    assert 'install -o root -g root -m 0755 "$APP_DIR/project/control/bootstrap/operator_workspace.py" /usr/local/bin/oke-hpc' in cloud
    assert 'chown root:opc "$APP_DIR"' in cloud
    assert 'ExecStart=/usr/local/bin/oke-hpc _run %i' in (ROOT/'control/systemd/oke-hpc-image-build@.service').read_text()


def test_client_never_follows_redirect_with_token(monkeypatch):
    spec=importlib.util.spec_from_file_location('localapi',ROOT/'control/bootstrap/local_api.py')
    client=importlib.util.module_from_spec(spec);spec.loader.exec_module(client)
    contacts=[]
    class Conn:
        def __init__(self,host,port,timeout): contacts.append((host,port))
        def close(self): pass
        def request(self,*_,**kwargs): assert kwargs['headers']['Authorization']=='Bearer secret'
        def getresponse(self): return SimpleNamespace(status=302,read=lambda: b'redirect')
    monkeypatch.setattr(client,'HTTPConnection',Conn);monkeypatch.setattr(client.Path,'read_text',lambda _: 'secret')
    with pytest.raises(SystemExit,match='HTTP 302'): client.main(['GET','/api/v1/environment'])
    assert contacts==[('127.0.0.1',8000)]


def test_reconnect_reports_live_and_interrupted_builds(tmp_path,monkeypatch,capsys):
    monkeypatch.setattr(ws,'STATE',tmp_path);monkeypatch.setattr(ws,'boot_id',lambda:'newboot')
    folder=tmp_path/'science';folder.mkdir()
    state=folder/'status.json'
    ws.record(state,dict(state='building',boot='newboot'))
    monkeypatch.setattr(ws.subprocess,'run',lambda *args,**kwargs:SimpleNamespace(stdout='activating\n'))
    ws.status('science')
    assert 'science: building' in capsys.readouterr().out
    ws.record(state,dict(state='building',boot='oldboot'))
    monkeypatch.setattr(ws.subprocess,'run',lambda *args,**kwargs:SimpleNamespace(stdout='inactive\n'))
    ws.status('science')
    assert 'science: interrupted' in capsys.readouterr().out
