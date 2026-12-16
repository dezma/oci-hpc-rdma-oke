from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
import json
import subprocess
import pytest
from app.config import Settings
from app.provider_base import ProviderError
from app.replacement import Replacement, OKEGateway
from app import replacement_guard
from app.recovery import Recovery
from app.jobs import validate_request

class FakeGateway:
    def __init__(self):
        self.pool_data={'id':'pool','cluster_id':'cluster','lifecycle_state':'ACTIVE','node_config_details':{'size':2},'node_source_details':{'image_id':'image'},'nodes':[{'id':'old','lifecycle_state':'ACTIVE'},{'id':'peer','lifecycle_state':'ACTIVE'}]}
        self.calls=[];self.error=None;self.status='SUCCEEDED'
    def pool(self,_):return deepcopy(self.pool_data),'etag'
    def replace(self,*args):
        self.calls.append(args)
        if self.error:raise self.error
        return 'work'
    def work(self,_):return {'status':self.status}

@pytest.fixture
def service(tmp_path,monkeypatch):
    stack={'variables':{'hpc_custom_image_ocid':'image','node_count':'2'}}
    cap=SimpleNamespace(root=tmp_path,pending=lambda:None,stack_id=lambda:'stack',verify_stack=lambda _: (deepcopy(stack),'tag'),verify_image_pin=lambda *_:None,no_active=lambda _:None)
    n={'metadata':{'name':'n1','uid':'uid1','resourceVersion':'1','labels':{'oci-rdma':'true','oke-rdma-mode':'dranet'}},'instance':'old','spec':{},'status':{'nodeInfo':{'bootID':'boot'},'conditions':[{'type':'Ready','status':'True'}]}}
    class Provider:
        s=replace(Settings(),cluster_id='cluster',node_pool_id='pool')
        nodes=[n];validations=0;host_pass=True;deny=True
        def capacity_service(self):return cap
        def _node_instance_id(self,n):return n['instance']
        def _rdma_nodes(self):return deepcopy(self.nodes)
        def _json(self,args):
            if args[:2]==['get','node']:return deepcopy(next(n for n in self.nodes if n['metadata']['name']==args[2]))
            return {'items':[]}
        def __init__(self):
            self.calls=[];self.legacy=True
        def kubectl(self,args,**kwargs):
            self.calls.append((args,kwargs))
            code=0;out='';err=''
            if args==['get','--raw','/api/v1']:
                names=['pods','pods/binding']+(['bindings'] if self.legacy else [])
                out=json.dumps({'kind':'APIResourceList','groupVersion':'v1','resources':[{'name':n,'verbs':['create']} for n in names]})
            elif args[:2]==['create','--raw']:
                if self.deny:
                    policy=self.policy['metadata']['name'];msg=self.policy['spec']['validations'][0]['message']
                    code=1;err=f"Error from server (Forbidden): ValidatingAdmissionPolicy '{policy}' with binding '{policy}' denied request: {msg}"
            elif args==['create','-f','-']:
                doc=json.loads(kwargs['stdin'])
                if doc['kind']=='ValidatingAdmissionPolicy':self.policy=doc
            elif args[:2]==['patch','node']:
                self.nodes[0]['spec']['unschedulable']=json.loads(args[-1])[-1]['value']
            return subprocess.CompletedProcess(args,code,out,err)
        def report_progress(self,*_):pass
        def check_hosts(self,names):return {'status':'passed' if self.host_pass else 'blocked','hosts':[]}
        def inventory(self):return {'driver_ready':True,'nodes':[{'name':n['metadata']['name'],'mode':'dranet','ready':True,'cordoned':False,'devices':[{'valid':True,'allocated':False}]} for n in self.nodes]}
        def rdma_validation(self,*args):self.validations+=1;return {'status':'passed'}
    p=Provider();g=FakeGateway();s=Replacement(p,g)
    clock=[0.]
    monkeypatch.setattr(replacement_guard,'monotonic',lambda:clock[0])
    monkeypatch.setattr(replacement_guard,'sleep',lambda seconds:clock.__setitem__(0,clock[0]+seconds))
    monkeypatch.setattr(Recovery,'authorize',lambda _:None)
    monkeypatch.setattr(Recovery,'idle',lambda *_:None)
    return s,p,g,stack

def launch(s):
    preview=s.preview('n1');s.start(preview['id']);return s.operation()

def replace_topology(p,g):
    g.pool_data['nodes'][0]['id']='new'
    n=deepcopy(p.nodes[0]);n['metadata'].update(name='new-node',uid='uid-new');n['instance']='new';n['spec']={}
    peer=deepcopy(n);peer['metadata'].update(name='peer-node',uid='uid-peer');peer['instance']='peer'
    p.nodes=[n,peer]

def test_exact_target_and_never_resubmit_on_resume(service):
    s,p,g,_=service;op=launch(s)
    assert g.calls==[('pool','old','etag','rdma-replacement-'+op['id'])]
    s.resume(op['id']);s.resume(op['id']);assert len(g.calls)==1
    assert s.operation()['phase']!='COMPLETE'

def test_unknown_submission_retains_lock_and_cannot_close(service):
    s,p,g,_=service;g.error=TimeoutError('lost response');preview=s.preview('n1')
    with pytest.raises(ProviderError,match='second deletion'):s.start(preview['id'])
    op=s.operation();assert op['submission']=='UNKNOWN'
    with pytest.raises(ProviderError,match='pending'):s.guard('capacity_plan')
    s.resume(op['id']);assert len(g.calls)==1
    with pytest.raises(ProviderError,match='unknown'):s.close(op['id'])

def test_empty_work_request_after_call_is_unknown_not_unsent(service):
    s,p,g,_=service;g.replace=lambda *args:g.calls.append(args) or ''
    with pytest.raises(ProviderError,match='without a work request ID'):launch(s)
    op=s.operation()
    assert op['phase']=='REVIEW_REQUIRED' and op['submission']=='UNKNOWN'
    s.resume(op['id'])
    assert len(g.calls)==1
    with pytest.raises(ProviderError,match='unknown'):s.close(op['id'])

@pytest.mark.parametrize('changed',['uncordoned','rebooted'])
def test_worker_must_remain_cordoned_and_on_the_same_boot_before_submission(service,monkeypatch,changed):
    s,p,g,_=service;prove=replacement_guard.prove
    def change_after_proof(*args):
        prove(*args)
        if changed=='uncordoned':p.nodes[0]['spec']['unschedulable']=False
        else:p.nodes[0]['status']['nodeInfo']['bootID']='other-boot'
    monkeypatch.setattr(replacement_guard,'prove',change_after_proof)
    with pytest.raises(ProviderError,match='uncordoned or rebooted'):launch(s)
    assert not g.calls and s.operation()['submission']=='NOT_SENT'

def test_denial_must_be_proven_before_submission(service):
    s,p,g,_=service;p.deny=False;preview=s.preview('n1')
    with pytest.raises(ProviderError,match='Admission denial'):s.start(preview['id'])
    op=s.operation()
    assert not g.calls and op['submission']=='NOT_SENT' and not op['work_request_id']
    assert op['guard_checks']['checks']['Pod']['status']=='admitted'
    assert 1 < op['guard_checks']['attempts'] <= 16
    with pytest.raises(ProviderError,match='No deletion'):s.resume(op['id'])
    assert s.close(preview['id'])['replacement']['phase']=='CLOSED'
    assert p.nodes[0]['spec']['unschedulable'] and s.operation()['guard_removed']
    assert [args[2] for args,_ in p.calls if args[0]=='delete']==[op['guard'],op['guard']]

@pytest.mark.parametrize('legacy',[False,True])
def test_guard_checks_the_served_routes_without_persisting_any_probe(service,legacy):
    s,p,g,_=service;p.legacy=legacy;op=launch(s)
    posts={args[2]:json.loads(kw['stdin']) for args,kw in p.calls if args[:2]==['create','--raw']}
    name='rdma-probe-'+op['id'][:16]
    core='/api/v1/namespaces/oke-rdma-diagnostics/'
    dra='/apis/resource.k8s.io/v1/namespaces/oke-rdma-diagnostics/'
    expected={core+'pods',core+'pods/'+name+'/binding',dra+'resourceclaims',dra+'resourceclaimtemplates'}
    if legacy:expected.add(core+'bindings')
    assert set(posts)=={path+'?dryRun=All' for path in expected}
    binding=posts[core+'pods/'+name+'/binding?dryRun=All']
    assert binding['metadata']['name']==name and binding['target']['name']=='n1'
    assert posts[core+'pods?dryRun=All']['spec']['nodeName']=='n1'
    assert posts[dra+'resourceclaims?dryRun=All']['spec']==posts[dra+'resourceclaimtemplates?dryRun=All']['spec']['spec']
    assert {json.loads(k['stdin'])['kind'] for a,k in p.calls if a==['create','-f','-']}=={'ValidatingAdmissionPolicy','ValidatingAdmissionPolicyBinding'}
    assert all(r['status']=='verified' for r in op['guard_checks']['checks'].values()) and len(g.calls)==1

@pytest.mark.parametrize('reply,detail',[
    ('Error from server (Forbidden): missing permission for pods/binding','missing permission'),
    ('Error from server (NotFound): pod not found','pod not found'),
    ("ValidatingAdmissionPolicy 'other' with binding 'other' denied request: {message}", 'other'),
    ("Warning: ValidatingAdmissionPolicy '{guard}' with binding '{guard}' denied request: {message}\nError from server: service unavailable", 'service unavailable')])
def test_wrong_denial_reports_binding_without_submitting(service,reply,detail):
    s,p,g,_=service;k=p.kubectl
    def kubectl(args,**kw):
        if args[:2]==['create','--raw'] and '/binding?' in args[2]:
            guard=p.policy['metadata']['name']
            return subprocess.CompletedProcess(args,1,'',reply.format(guard=guard,message=p.policy['spec']['validations'][0]['message']))
        return k(args,**kw)
    p.kubectl=kubectl
    ident=s.preview('n1')['id']
    with pytest.raises(ProviderError,match='Pod binding'):s.start(ident)
    op=s.operation()
    assert op['phase']=='REVIEW_REQUIRED' and op['submission']=='NOT_SENT' and not g.calls
    assert detail in op['guard_checks']['checks']['Pod binding']['detail']

def test_delayed_guard_retries_only_dry_runs_and_submits_exactly_once(service):
    s,p,g,_=service;k=p.kubectl;template_attempts=[]
    def kubectl(args,**kw):
        if args[:2]==['create','--raw'] and 'resourceclaimtemplates?' in args[2]:
            template_attempts.append(1)
            if len(template_attempts)==1:
                assert not g.calls
                return subprocess.CompletedProcess(args,0,'{}','')
        return k(args,**kw)
    p.kubectl=kubectl;op=launch(s)
    assert op['guard_checks']['attempts']==2 and len(g.calls)==1
    assert sum(1 for a,_ in p.calls if a[0]=='patch')==1 and sum(1 for a,_ in p.calls if a==['create','-f','-'])==2

def test_unknown_core_discovery_blocks_before_submission(service):
    s,p,g,_=service;k=p.kubectl
    p.kubectl=lambda args,**kw: subprocess.CompletedProcess(args,0,'{}','') if args[:2]==['get','--raw'] else k(args,**kw)
    with pytest.raises(ProviderError,match='API discovery'):launch(s)
    assert not g.calls and s.operation()['submission']=='NOT_SENT'

def test_changed_worker_or_image_invalidates_preview(service):
    s,p,g,_=service;preview=s.preview('n1');p.nodes[0]['metadata']['uid']='changed'
    with pytest.raises(ProviderError,match='changed'):s.start(preview['id'])
    assert not g.calls
    g.pool_data['node_source_details']['image_id']='new-image'
    with pytest.raises(ProviderError,match='Pin the worker image'):s.preview('n1')

def test_no_ip_fallback_for_destructive_target(service):
    s,p,g,_=service;p.nodes[0]['instance']='unknown'
    with pytest.raises(ProviderError,match='IP-only'):s.preview('n1')
    assert not g.calls

def test_host_failure_is_not_completed_and_does_not_loop(service):
    s,p,g,_=service;op=launch(s);replace_topology(p,g);p.host_pass=False
    result=s.resume(op['id']);assert result['replacement']['phase']=='RDMA_FAILED'
    assert p.validations==0 and len(g.calls)==1
    s.resume(op['id']);assert len(g.calls)==1
    s.close(op['id']);assert s.operation()['phase']=='CLOSED'

def test_completion_requires_new_identity_host_device_and_cross_node_pass(service):
    s,p,g,_=service;op=launch(s);replace_topology(p,g)
    result=s.resume(op['id']);assert result['replacement']['phase']=='COMPLETE'
    assert result['status']=='passed' and p.validations==1
    s.resume(op['id']);assert p.validations==1 and len(g.calls)==1

def test_no_peer_is_explicitly_pending(service):
    s,p,g,_=service;op=launch(s);replace_topology(p,g);p.nodes=p.nodes[:1]
    result=s.resume(op['id']);assert result['replacement']['phase']=='FUNCTIONAL_TEST_PENDING'
    assert p.validations==0

def test_claim_guard_blocks_preview_and_start(service,monkeypatch):
    s,p,g,_=service
    monkeypatch.setattr(Recovery,'idle',lambda *_: (_ for _ in ()).throw(ProviderError('claims exist')))
    preview=s.preview('n1');assert not preview['eligible'] and preview['blockers']==['claims exist']
    with pytest.raises(ProviderError):s.start(preview['id'])
    assert not g.calls

def test_failed_work_cannot_be_marked_success(service):
    s,p,g,_=service;op=launch(s);g.status='FAILED'
    assert s.resume(op['id'])['replacement']['phase']=='OCI_FAILED'
    assert s.close(op['id'])['replacement']['phase']=='CLOSED'

def test_oke_submission_uses_safe_options_and_no_retry():
    import oci
    g=object.__new__(OKEGateway);g.oci=oci;seen={}
    def delete(*args,**kwargs):seen.update(kwargs);seen['args']=args;return SimpleNamespace(headers={'opc-work-request-id':'work'})
    g.client=SimpleNamespace(delete_node=delete)
    assert g.replace('pool','instance','etag','request')=='work'
    assert seen['args']==('pool','instance') and seen['is_decrement_size'] is False
    assert seen['is_force_deletion_after_override_grace_duration'] is False
    assert seen['override_eviction_grace_duration']=='PT60M' and seen['if_match']=='etag'
    assert isinstance(seen['retry_strategy'],oci.retry.NoneRetryStrategy)

def test_confirmation_is_explicit():
    s=Settings(environment_name='demo')
    with pytest.raises(ValueError):validate_request(s,'replacement_run','demo')
    validate_request(s,'replacement_run','REPLACE demo')


def test_consumed_preview_cannot_be_reused(service):
    s,p,g,_=service;g.error=type('Rejected',(Exception,),{'status':403})('denied')
    preview=s.preview('n1')
    with pytest.raises(ProviderError):s.start(preview['id'])
    s.close(preview['id'])
    with pytest.raises(ProviderError,match='already used'):s.start(preview['id'])
    assert len(g.calls)==1


def test_configuration_drift_blocks_resume_without_deletion(service):
    s,p,g,stack=service;op=launch(s);stack['variables']['unrelated']='changed'
    with pytest.raises(ProviderError,match='changed during'):s.resume(op['id'])
    assert len(g.calls)==1
