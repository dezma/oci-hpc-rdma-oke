"""Contracts for standard CPU pools and the Optimized3 control, without an OCI account."""
import copy
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app import benchmarks as b, cpu_pools as cp, inference
from app.provider import LiveProvider
from app.shape_comparison import compare
from test_web_benchmarks import Cluster

ROOT=Path(__file__).resolve().parents[1]
E6,A4,I4,CONTROL=cp.PILOT
IMG='registry.example/ns/hpc-benchmarks@sha256:'+'a'*64

def science_form(**kw):
    return b.Form(**({'apps':['cavity'],'mode':'strong'}|kw))

def node(name,shape,**extra):
    labels={cp.POOL_LABEL:shape.split('.')[1].lower()+'-'+shape.split('.')[-1],cp.NETWORK_LABEL:'standard',
            'node.kubernetes.io/instance-type':shape,'topology.kubernetes.io/zone':'ad1',**extra}
    return {'metadata':{'name':name,'uid':'u-'+name,'labels':labels},'spec':{},
            'status':{'conditions':[{'type':'Ready','status':'True'}],'nodeInfo':{
                'architecture':cp.PILOT.get(shape,('', 'amd64',''))[1],'operatingSystem':'linux','bootID':'b-'+name}}}

@pytest.fixture
def cluster(monkeypatch):
    c=Cluster(); c.node_names=()
    c.cpu_nodes=[node(n,s) for n,s in [('amd1',E6),('amd2',E6),('amd3',E6),('arm1',A4),('intel1',I4)]]
    c.standard_workers=lambda:[cp.standard_row(n) for n in c.cpu_nodes]
    monkeypatch.setattr(b,'settings_image',lambda:IMG)
    return c

def test_discovery_excludes_gpus_management_nodes_and_missing_enrollment(cluster):
    workers=b.catalog(cluster)['workers']
    assert {x['name'] for x in workers if x['eligible']}=={'amd1','amd2','amd3','arm1','intel1'}
    assert next(x['arch'] for x in workers if x['name']=='arm1')=='arm64'
    for shape,label in [('VM.Standard.E6.Flex',{'oke-hpc-role':'operations'}),('VM.GPU.A10.1',{}),
            ('VM.Standard.E2.1.Micro',{}),('BM.GPU.A100.8',{}),(E6,{'oke-hpc-role':'operations'}),(A4,{'oci-rdma':'true'})]:
        assert cp.standard_row(node('excluded',shape,**label)) is None
    n=node('unlabeled',E6);n['metadata']['labels'].pop(cp.POOL_LABEL);assert cp.standard_row(n) is None
    n=node('bad-arch',A4);n['status']['nodeInfo']['architecture']='amd64'
    assert cp.standard_row(n)['issues']
    n=node('tainted',E6);n['spec']['taints']=[{'effect':'NoSchedule'}];assert cp.standard_row(n)['issues']

def test_fresh_cpu_only_deployment_never_reads_the_dra_apis():
    c=SimpleNamespace(s=SimpleNamespace(node_pool_id=''),_rdma_nodes=lambda:[],_json=Mock(side_effect=AssertionError('DRA read')))
    assert LiveProvider.inventory(c)['nodes']==[]
    c._json.assert_not_called()


def test_x86_and_arm_flex_workers_reach_the_same_inference_comparison(cluster):
    from app import pool_comparison as pc
    candidates = []
    for name,shape,arch in [('x86','VM.Standard.E6.Ax.Flex','amd64'),('arm','VM.Standard.A4.Ax.Flex','arm64')]:
        n=node(name,shape,**{cp.POOL_LABEL:name}); n['status']['nodeInfo']['architecture']=arch
        candidates.append(n)
        unlabelled=copy.deepcopy(n); unlabelled['metadata']['labels'].pop(cp.NETWORK_LABEL)
        assert cp.standard_row(unlabelled) is None
    cluster.cpu_nodes=candidates
    form=pc.Form(selections=[{'node':n,'image':IMG} for n in ('x86','arm')],threads=8)
    plans=pc.preview(cluster,form)['config']['pools']
    assert {(x['pool'],x['arch'],x['network'],x['standard_only']) for x in plans} == {
        ('x86','amd64','standard',True),('arm','arm64','standard',True)}

def test_standard_plan_is_tcp_only_claim_free_and_frozen(cluster):
    form=science_form(nodes=['amd1','amd2'],sizes=[1,2],apps=['copper','cavity'],repeats=1)
    review=b.preview(cluster,form); conf=review['config']; a=SimpleNamespace(**conf)
    assert conf['shape']==E6 and conf['arch']=='amd64' and conf['standard_only'] and not conf['rdma_device']
    assert review['total']==4
    for row in b.engine.schedule(a):
        assert row['transport']==('local' if row['nodes']==1 else 'tcp')
        for p in b.engine.objects(a,'test',a.nodes[:row['nodes']],row['transport']):
            assert p['kind']=='Pod' and 'resourceClaims' not in p['spec']
            assert p['spec']['nodeSelector']=={cp.NETWORK_LABEL:'standard',cp.POOL_LABEL:conf['pool']}
    with pytest.raises(ValueError,match='RDMA requires'):
        list(b.engine.objects(a,'test',a.nodes,'rdma'))
    cluster.cpu_nodes[0]['status']['nodeInfo']['bootID']='replacement'
    assert b.preview(cluster,form)['review']!=review['review']

@pytest.mark.parametrize('nodes',[['amd1','arm1'],['intel1','amd1']])
def test_cannot_mix_shapes(cluster,nodes):
    with pytest.raises(ValueError,match='one pool'):
        b.preview(cluster,science_form(nodes=nodes,sizes=[2]))
    with pytest.raises(ValueError,match='one pool'):
        inference.preview(cluster,inference.Form(image=IMG,goal='replicas',nodes=nodes))

def test_cannot_mix_domains_or_pools_even_on_the_same_shape(cluster):
    form=science_form(nodes=['amd1','amd2'],sizes=[1,2])
    for label in (cp.POOL_LABEL,'topology.kubernetes.io/zone'):
        labels=cluster.cpu_nodes[0]['metadata']['labels']; old=labels[label]
        labels[label]='other'
        with pytest.raises(ValueError,match='one pool'): b.preview(cluster,form)
        labels[label]=old

def test_odd_replica_count_shard_paths_and_cpu_libraries(cluster):
    def plan(goal,nodes,backend='ggml'):
        return inference.preview(cluster,inference.Form(goal=goal,image=IMG,nodes=nodes,backend=backend))['config']
    replicas=plan('replicas',['amd1','amd2','amd3'])
    assert {(row['nodes'],row['transport']) for row in inference.runner.schedule(replicas)}=={(1,'local'),(2,'independent'),(3,'independent')}
    assert {row['transport'] for row in inference.runner.schedule(plan('shard',['amd1','amd2']))}=={'local','tcp'}
    with pytest.raises(ValueError,match='2 or 4'):plan('shard',['amd1','amd2','amd3'])
    for worker in ('arm1','amd1'):
        with pytest.raises(ValueError,match='oneMKL'):plan('replicas',[worker],'mkl')
        assert plan('replicas',[worker])['rdma_device']==''
    assert {r['backend'] for r in inference.runner.schedule(plan('kernels',['intel1']))}=={'ggml','mkl'}

def test_catalog_and_plan_do_not_ignore_user_workloads(cluster):
    cluster.pods=[{'metadata':{'name':'simulation','namespace':'customer'},'spec':{'nodeName':'amd1'},'status':{'phase':'Running'}}]
    with pytest.raises(ValueError,match='customer/simulation'):
        b.preview(cluster,science_form(nodes=['amd1','amd2'],sizes=[1,2]))

def test_comparison_direction_scope_and_match_quality(cluster):
    def run(i,name):
        form=science_form(nodes=[name],sizes=[1],apps=['cavity'],repeats=5)
        cfg=b.preview(cluster,form)['config']
        return {'id':i,'state':'Completed','groups':[{'app':'cavity','mode':'strong','nodes':1,'transport':'local','samples':5,'median':2.0}],
                'config':cfg}
    left,right=run('a','intel1'),run('b','arm1')
    right['groups'][0]['median']=1.
    assert compare(left,right)['rows'][0]['ratio']==2
    assert compare(left,right)['rows'][0]['scope']=='System comparison'
    with pytest.raises(ValueError,match='two different'): compare(left,left)
    different=copy.deepcopy(right);different['config']['steps']+=1
    with pytest.raises(ValueError,match='matching settings'):compare(left,different)
    right['groups'][0]['samples']=4
    with pytest.raises(ValueError,match='No matching completed'):compare(left,right)
    left['config']['network']='rdma';left['groups'][0]['transport']='rdma'
    right=copy.deepcopy(left);right['id']='b';right['groups'][0]['transport']='tcp'
    assert compare(left,right)['rows'][0]['scope']=='Same workers, different transport'
    right['config']['workers'][0]['boot_id']='new boot'
    assert compare(left,right)['rows'][0]['scope']=='System comparison'
    def inf(i,name):
        cfg=inference.preview(cluster,inference.Form(image=IMG,goal='replicas',nodes=[name],repeats=2))['config']
        return {'kind':'inference','id':i,'state':'Completed','config':cfg,'groups':[{'backend':'ggml','nodes':1,'transport':'local',
                'samples':2,'ttft_ms':100,'decode_tps':20,'output_tps':15}]}
    left,right=inf('a','amd1'),inf('b','arm1')
    right['groups'][0].update(ttft_ms=50,decode_tps=40,output_tps=30)
    assert [x['ratio'] for x in compare(left,right)['rows']]==[2,2,2]

def test_capacity_helper_distinguishes_disclosed_zero_unknown_and_other_shapes():
    spec=importlib.util.spec_from_file_location('shape_options',ROOT/'provisioning/pool-options.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    custom='BM.Standard.A9.64'
    rows=module.catalog({'shapes':[E6,A4,custom,'VM.Standard.X.Flex','BM.GPU.Test']},
        [{'shape':s,'gpus':g} for s,g in [(E6,0),(custom,0),('VM.Standard.X.Flex',0),('BM.GPU.Test',1)]],True)
    assert {custom,'VM.Standard.X.Flex'} <= {r['shape'] for r in rows} and not any('GPU' in r['shape'] for r in rows)
    assert next(r for r in rows if r['shape']==A4)['compute_image_ad_match'] is False
    for count in (None,0,22):
        assert module.capacity({'shape-availabilities':[{'instance-shape':A4,'availability-status':'AVAILABLE','available-count':count}]},A4)['available_count']==count
    assert module.capacity({'shape-availabilities':[]},A4)=={'status':'UNKNOWN','available_count':None}


def test_disk_pressure_blocks_work_even_before_a_taint_appears(cluster):
    condition = {'type': 'DiskPressure', 'status': 'True'}
    cluster.cpu_nodes[0]['status']['conditions'].append(condition)
    worker = next(w for w in b.catalog(cluster)['workers'] if w['name'] == 'amd1')
    assert not any(worker[key] for key in ('cpu_eligible', 'eligible', 'cpu_with_controllers', 'eligible_with_controllers'))
    with pytest.raises(ValueError, match='DiskPressure'):
        inference.preview(cluster, inference.Form(image=IMG, goal='replicas', nodes=['amd1']))
    condition['status'] = 'False'
    assert next(w for w in b.catalog(cluster)['workers'] if w['name'] == 'amd1')['cpu_eligible']
