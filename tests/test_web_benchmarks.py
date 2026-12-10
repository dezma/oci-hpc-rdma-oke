"""Exercise the benchmark workflow against isolated operator state."""
import csv
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from fastapi.testclient import TestClient
from app import benchmarks as bench, benchmark_api, db
from app.config import Settings
from app.provider_base import ProviderError


class Cluster:
    def __init__(self):
        self.s=Settings(mode='live',cluster_id='test-cluster',environment_name='test-environment',rdma_image_pull_secret='test-pull')
        self.boot='boot-a'
        self.pods=[]
        self.guards=[]
        self.node_names=('worker-a','worker-b')
        self.allocated=set()
        self.owners={}
    def kubectl(self,args,**kwargs):
        if args[:2]==['get','--raw'] and args[2].endswith('/proxy/stats/summary'):
            fs={'capacityBytes':100*2**30,'availableBytes':80*2**30}
            return SimpleNamespace(stdout=json.dumps({'node':{'fs':fs,'runtime':{'imageFs':fs}}}))
        if args[:3]==['get','namespace',self.s.workload_namespace] and args[-1]=='jsonpath={.status.phase}':
            return SimpleNamespace(returncode=0,stdout='Active')
        if args[:4]==['-n',self.s.workload_namespace,'get','secret'] and args[-1]=='jsonpath={.type}':
            return SimpleNamespace(returncode=0,stdout='kubernetes.io/dockerconfigjson')
        raise AssertionError(args)
    def capacity_service(self):
        return SimpleNamespace(guard=self.guards.append)
    def _json(self,args):
        if args==['get','pods','-A']: return {'items':self.pods}
        if len(args)==5 and args[0]=='-n' and args[2]=='get' and args[3] in ('replicaset.apps','deployment.apps'):
            obj=self.owners.get((args[1],args[3],args[4]))
            if obj is None: raise ProviderError('Forbidden or missing')
            return obj
        raise AssertionError(args)
    def inventory(self):
        return {'device_class':True,'issues':[],'nodes':[{'name':n,'uid':'uid-'+n,'boot_id':self.boot,
                'ready':True,'mode':'dranet','dranet_ready':True,'devices':[{'valid':True,'allocated':n in self.allocated,
                'attributes':{'dra.net/rdmaDevice':'test_rdma'}}]} for n in self.node_names]}

    def controller(self,node,ns,deploy):
        def ref(kind,name):
            return {'kind':kind,'apiVersion':'apps/v1','name':name,'uid':'uid-'+name,'controller':True}
        def obj(kind,name,parent=None):
            return {'apiVersion':'v1' if kind=='Pod' else 'apps/v1','kind':kind,
                    'metadata':{'namespace':ns,'name':name,'uid':'uid-'+name,'ownerReferences':[parent] if parent else []}}
        spec={'serviceAccountName':deploy,'containers':[{'name':'manager','image':'example.invalid/controller:1'}]}
        dep=obj('Deployment',deploy);rs=obj('ReplicaSet',deploy+'-test',ref('Deployment',deploy))
        for item in (dep,rs):
            item['spec']={'template':{'spec':deepcopy(spec)}}
            self.owners[ns,item['kind'].lower()+'.apps',item['metadata']['name']]=item
        pod=obj('Pod',deploy+'-test-pod',ref('ReplicaSet',rs['metadata']['name']))
        pod.update(spec=dict(spec,nodeName=node),status={'phase':'Running','conditions':[{'type':'Ready','status':'True'}]})
        self.pods.append(pod)
        return pod,rs,dep


class BenchmarksTest(unittest.TestCase):
    def setUp(self):
        ctx=tempfile.TemporaryDirectory();self.addCleanup(ctx.cleanup)
        base=Path(ctx.name)
        for obj,name,val in [(db,'DB_PATH',base/'control.db')]:
            p=patch.object(obj,name,val);p.start();self.addCleanup(p.stop)
        env=patch.dict(os.environ,{'HPC_CONTROL_CONFIG':str(base/'config.json'),'HPC_CONTROL_RDMA_CONFIG':str(base/'rdma.json'),'HPC_CONTROL_DEMO_TOKEN':'test-token'})
        env.start();self.addCleanup(env.stop)
        db.init_db()
        from app.main import app
        self.client=TestClient(app);self.client.headers.update({'Authorization':'Bearer test-token'})
        self.c=Cluster()
        self.form=bench.Form(nodes=['worker-a','worker-b'],sizes=[1,2],apps=['copper'],mode='strong',repeats=2)
        self.image='example.invalid/team/science@sha256:'+'a'*64
        self.base='/api/v1/benchmarks'
        self.assertEqual(self.client.put(self.base+'/image',json={'image':self.image}).status_code,200)

    def request(self):
        preview=bench.preview(self.c,self.form)
        return bench.Launch(form=self.form,review=preview['review'],confirmation='test-environment')

    def test_controller_placement_is_authenticated_read_only_and_distinguishes_demo(self):
        from test_operations_pool import FakeKube
        kube=FakeKube()
        endpoint='/api/v1/benchmarks/controller-placement'
        self.assertEqual(self.client.get(endpoint, headers={'Authorization':'Bearer wrong'}).status_code,401)
        self.assertFalse(self.client.get(endpoint).json()['live'])
        with patch.object(benchmark_api,'load_settings',return_value=self.c.s), patch.object(benchmark_api,'get_provider',
                     return_value=SimpleNamespace(_json=kube.read)):
            data=self.client.get(endpoint).json()
            self.assertEqual([n['name'] for n in data['operations_nodes']],['vm1'])
            self.assertEqual(len(data['controllers']),2)
            self.assertTrue(all(c['pods'][0]['pool']=='RDMA' for c in data['controllers']))
        self.assertEqual(self.client.post(endpoint).status_code,405)
        self.assertFalse(kube.calls)

    def test_preview_requires_a_saved_image_without_queuing_work(self):
        (bench.root()/'image.json').unlink()
        with patch.object(benchmark_api,'get_provider',return_value=self.c):
            self.assertEqual(self.client.get(self.base+'/catalog').json()['image'],'')
            denied=self.client.post(self.base+'/preview',json=self.form.model_dump())
            self.assertEqual(denied.status_code,409)
            self.assertIn('science image',denied.json()['detail'])
            self.assertEqual(self.client.put(self.base+'/image',json={'image':self.image}).status_code,200)
            approved=self.client.post(self.base+'/preview',json=self.form.model_dump())
            self.assertEqual(approved.status_code,200)
            self.assertEqual(approved.json()['config']['image'],self.image)
            self.assertEqual(db.list_jobs(),[])

    def test_review_stales_and_busy_workers_are_explained(self):
        req=self.request();self.c.boot='new-boot'
        with self.assertRaisesRegex(ValueError,'changed'):
            bench.enqueue_run(self.c,req)
        self.c.pods=[{'metadata':{'namespace':'application','name':'solver'},'spec':{'nodeName':'worker-a'},'status':{'phase':'Running'}}]
        self.assertFalse(bench.catalog(self.c)['workers'][0]['eligible'])
        with self.assertRaisesRegex(ValueError,'application/solver'):
            bench.preview(self.c,self.form)
        with self.assertRaisesRegex(ValueError,'exact environment'):
            bench.enqueue_run(self.c,req.model_copy(update={'confirmation':'wrong'}))
        self.assertEqual(db.list_jobs(),[])

    def test_controller_sharing_four_workers_preview_queue_and_trial_recheck(self):
        self.c.node_names=('worker-a','worker-b','worker-c','worker-d')
        first,_,_=self.c.controller('worker-a','kueue-system','kueue-controller-manager')
        self.c.controller('worker-b','mpi-operator','mpi-operator')
        body=self.form.model_dump()|{'nodes':list(self.c.node_names),'sizes':[1,2,4],'apps':['copper','cavity'],'repeats':5}
        url=self.base
        with patch.object(benchmark_api,'get_provider',return_value=self.c):
            workers=self.client.get(url+'/catalog').json()['workers']
            self.assertEqual([w['name'] for w in workers if w['eligible']],['worker-c','worker-d'])
            self.assertTrue(all(w['eligible_with_controllers'] for w in workers))
            self.assertIn('kueue-system/kueue-controller-manager',workers[0]['reasons'][0])
            self.assertEqual(self.client.post(url+'/preview',json=body).status_code,409)
            self.assertEqual(self.client.post(url+'/preview',json=body|{'include_batch_controllers':'yes'}).status_code,422)
            body['include_batch_controllers']=True
            preview=lambda:self.client.post(url+'/preview',json=body)
            plan=preview().json()
            self.assertEqual(plan['total'],50)
            self.assertEqual(plan['config']['workers'][1]['controllers'][0]['deployment'],'mpi-operator')
            launch=lambda r:self.client.post(url+'/runs',json={'form':body,'review':r,'confirmation':'test-environment'})
            first['metadata']['uid']='replacement-pod'
            self.assertEqual(launch(plan['review']).status_code,409)
            self.assertEqual(db.list_jobs(),[])
            rid=launch(preview().json()['review']).json()['id']
        job=db.claim_next()
        calls=[]
        def trial(*args):
            calls.append(args[-1])
            self.c.pods.append({'metadata':{'namespace':'mpi-operator','name':'user-launcher'},
                                'spec':{'nodeName':'worker-b'},'status':{'phase':'Running'}})
            return 1.
        with patch.object(bench,'image_check'),patch.object(bench.engine,'trial',side_effect=trial):
            with self.assertRaisesRegex(ValueError,'mpi-operator/user-launcher'):
                bench.execute(self.c,rid,job['id'])
        self.assertEqual(calls,['local'])
        self.assertEqual(len(bench.describe(rid)['rows']),1)
        exported=self.client.get(url+'/runs/'+rid+'/export/html')
        self.assertEqual(exported.status_code,200)
        self.assertIn('Batch controller sharing enabled',exported.text)
        self.assertIn('worker-b: mpi-operator/mpi-operator',exported.text)

    def test_controller_exception_fails_closed(self):
        form=self.form.model_copy(update={'include_batch_controllers':True})
        def replace(m):return lambda p,r,d:m(p['spec']['containers'][0])
        for label,change in [
                ('unknown owner',lambda p,r,d:p['metadata']['ownerReferences'].clear()),
                ('another namespace',lambda p,r,d:p['metadata'].update(namespace='user-jobs')),
                ('changed ReplicaSet UID',lambda p,r,d:r['metadata'].update(uid='other')),
                ('wrong Deployment',lambda p,r,d:r['metadata']['ownerReferences'][0].update(name='something-else')),
                ('unreadable Deployment',lambda p,r,d:self.c.owners.pop(('mpi-operator','deployment.apps','mpi-operator'))),
                ('unready',lambda p,r,d:p['status']['conditions'].clear()),
                ('unverified image',replace(lambda c:c.update(image='example.invalid/solver:1'))),
                ('extra container',lambda p,r,d:p['spec']['containers'].append({'name':'solver','image':'example.invalid/solver:1'})),
                ('pod requests a claim',lambda p,r,d:p['spec'].update(resourceClaims=[{'name':'rdma'}])),
                ('allocated NIC',lambda p,r,d:self.c.allocated.add('worker-a'))]:
            with self.subTest(label):
                self.c=Cluster()
                change(*self.c.controller('worker-a','mpi-operator','mpi-operator'))
                w=bench.catalog(self.c)['workers'][0]
                self.assertFalse(w['eligible_with_controllers'])
                with self.assertRaisesRegex(ValueError,'worker-a'):bench.preview(self.c,form)

    def test_stop_resume_and_compare_with_fixed_identity(self):
        with patch.object(benchmark_api,'get_provider',return_value=self.c):
            form=self.form.model_dump()
            path=self.base
            review=self.client.post(path+'/preview',json=form).json()
            self.assertEqual(review['total'],6)
            self.assertEqual(review['config']['rdma_device'],'test_rdma:1')
            body={'form':form,'review':review['review'],'confirmation':'test-environment'}
            rid=self.client.post(path+'/runs',json=body).json()['id']
            self.assertEqual(self.client.post(path+'/runs',json=body).status_code,409)
        job=db.claim_next()
        observed=[]
        def first(a,folder,nodes,app,mode,t):
            observed.append((len(nodes),t))
            self.assertEqual(bench.engine.KUBECONFIG.get(),self.c.s.kubeconfig)
            self.assertEqual(self.client.post(self.base+'/runs/'+rid+'/stop').status_code,200)
            return 10.
        with patch.object(bench,'image_check'),patch.object(bench,'reconcile'),patch.object(bench.engine,'trial',side_effect=first):
            db.complete(job['id'],bench.execute(self.c,rid,job['id']))
        self.assertEqual(bench.describe(rid)['state'],'Cancelled')
        self.assertEqual(len(bench.describe(rid)['rows']),1)
        with patch.object(benchmark_api,'load_settings',return_value=self.c.s),patch.object(benchmark_api,'get_provider',return_value=self.c):
            response=self.client.post(self.base+'/runs/'+rid+'/continue',json={'confirmation':'test-environment'})
            self.assertEqual(response.status_code,200,response.text)
        job=db.claim_next()
        def rest(a,folder,nodes,app,mode,t):
            observed.append((len(nodes),t));return {'local':10.,'tcp':8.,'rdma':5.}[t]
        with patch.object(bench,'image_check'),patch.object(bench,'reconcile'),patch.object(bench.engine,'trial',side_effect=rest):
            db.complete(job['id'],bench.execute(self.c,rid,job['id']))
        result=self.client.get(self.base+'/runs/'+rid).json()
        self.assertEqual((result['state'],result['total'],len(observed)),('Completed',6,6))
        group=next(g for g in result['groups'] if g['transport']=='rdma')
        self.assertEqual((group['samples'],group['scaling_ratio'],group['tcp_ratio'],group['worker_seconds']),(2,2.,1.6,10.))
        self.assertEqual(bench.history()[0]['state'],'Completed')
        self.assertEqual(self.client.get(self.base+'/runs/'+rid+'/export/csv').status_code,200)

    def test_import_is_read_only_without_cluster_access(self):
        buf=io.StringIO();w=csv.DictWriter(buf,fieldnames=bench.FIELDS);w.writeheader()
        rows=list(bench.engine.schedule(SimpleNamespace(nodes=['worker-a'],sizes=[1],modes=['weak'],apps=['cavity'],ranks=2,repeats=2)))
        rows[0].update(status='passed',seconds=4)
        w.writerows(rows)
        raw=buf.getvalue()
        with patch.object(benchmark_api,'get_provider',side_effect=AssertionError('must not contact cluster')):
            for unsafe in [raw.replace('cavity-weak-1-1-local','../log'),raw.replace(',4,passed',',nan,passed'),raw+raw]:
                self.assertEqual(self.client.post(self.base+'/imports',json={'csv_text':unsafe}).status_code,409)
            rid=self.client.post(self.base+'/imports',json={'csv_text':raw}).json()['id']
            path=self.base+'/runs/'+rid
            data=self.client.get(path).json()
            self.assertEqual((data['state'],len(data['rows']),data['groups'][0]['samples']),('Imported',2,1))
            self.assertEqual(self.client.post(path+'/stop').status_code,409)
            self.assertEqual(self.client.post(path+'/continue',json={'confirmation':'oke-hpc-demo'}).status_code,409)
            self.assertEqual(self.client.get(path+'/trial/cavity-weak-1-1-local').status_code,404)
            self.assertIn('4.0',self.client.get(path+'/export/html').text)
            self.assertEqual(db.list_jobs(),[])
        self.client.headers.pop('Authorization')
        self.assertEqual(self.client.get(path).status_code,401)
        self.assertEqual(self.client.post(self.base+'/imports',json={'csv_text':raw}).status_code,401)

    def test_operator_folder_snapshots_and_access(self):
        share=Path(db.DB_PATH).parent/'shared'
        other=Path(db.DB_PATH).parent/'outside'
        other.mkdir(); share.mkdir()
        chosen=share/'set A'/'comparison'
        chosen.mkdir(parents=True)
        (share/'ignore.txt').write_text('not a result')
        (share/'.private').mkdir()
        (share/'linked').symlink_to(other,target_is_directory=True)
        path=chosen/'runs.csv'
        buf=io.StringIO();w=csv.DictWriter(buf,fieldnames=bench.FIELDS);w.writeheader()
        r=next(bench.engine.schedule(SimpleNamespace(nodes=['worker-a'],sizes=[1],modes=['strong'],apps=['copper'],ranks=2,repeats=1)))
        r.update(seconds=5,status='passed');w.writerow(r);raw=buf.getvalue()
        path.write_text(raw)
        base=self.base+'/imports/operator'
        with patch.dict(os.environ,{'HPC_CONTROL_BENCHMARK_IMPORT_DIR':str(share)}),patch.object(benchmark_api,'get_provider',side_effect=AssertionError('imports must stay offline')):
            listing=self.client.get(base).json()
            self.assertEqual(listing['folders'],['set A'])
            self.assertIsNone(listing['file'])
            self.assertEqual(listing['root'],str(share))
            ref={'directory':'set A/comparison'}
            self.assertEqual(self.client.get(base,params=ref).json()['file']['bytes'],path.stat().st_size)
            preview=self.client.post(base+'/preview',json=ref).json()
            self.assertEqual((preview['trials'],preview['passed'],preview['apps']),(1,1,['copper']))
            approve={**ref,'sha256':preview['sha256']}
            path.write_text(raw.replace(',5,passed',',8,passed'))
            self.assertEqual(self.client.post(base,json=approve).status_code,409)
            path.write_text(raw)
            before=path.stat().st_mtime_ns
            rid=self.client.post(base,json=approve).json()['id']
            self.assertEqual(self.client.post(base,json=approve).json()['id'],rid)
            self.assertEqual(bench.describe(rid)['state'],'Imported')
            self.assertEqual(bench.describe(rid)['source']['directory'],ref['directory'])
            self.assertEqual((before,raw.encode()),(path.stat().st_mtime_ns,path.read_bytes()))
            self.assertEqual(len(bench.history()),1)
            self.assertEqual(db.list_jobs(),[])
            for bad in ('/etc','../outside','.private','linked','set A//comparison'):
                self.assertEqual(self.client.get(base,params={'directory':bad}).status_code,409)
            path.unlink()
            outside=other/'data.csv';outside.write_text(raw)
            path.symlink_to(outside)
            self.assertIsNone(self.client.get(base,params=ref).json()['file'])
            self.assertEqual(self.client.post(base,json=approve).status_code,409)
            path.unlink();os.link(outside,path)
            self.assertEqual(self.client.post(base+'/preview',json=ref).status_code,409)
            path.unlink();os.mkfifo(path)
            self.assertEqual(self.client.post(base+'/preview',json=ref).status_code,409)
            path.unlink();path.write_bytes(b'x'*1_000_001)
            self.assertIsNone(self.client.get(base,params=ref).json()['file'])
            path.write_text('hello,world');self.assertEqual(self.client.post(base+'/preview',json=ref).status_code,409)
            self.client.headers.pop('Authorization')
            for method,url,kw in [('get',base,{}),('post',base+'/preview',{'json':ref}),('post',base,{'json':approve})]:
                self.assertEqual(getattr(self.client,method)(url,**kw).status_code,401)

    def test_timer_calibrates_against_login_time(self):
        import time
        t=time.time()
        data=self.client.post('/api/v1/session').json()
        self.assertTrue(t<=data['server_time']<=time.time())
        self.assertIsNone(data['ui_target'])

    def test_cleanup_is_scoped_and_preflight_checks_pull_errors(self):
        config=bench.preview(self.c,self.form)['config']
        args=SimpleNamespace(**config,run_id='b'*32)
        ops=[]
        def kube(ns,*cmd,**kw):
            ops.append((ns,cmd,kw))
            if cmd[0]=='get':
                return json.dumps({'items':[{'metadata':{'name':'probe'},'spec':{'nodeName':'worker-a'},'status':{'containerStatuses':[{'state':{'waiting':{'reason':'ErrImagePull'}}}]}}]})
            return ''
        with patch.object(bench.engine,'kube',side_effect=kube):
            with self.assertRaisesRegex(ValueError,'worker-a: image pull failed'):
                bench.image_check(args,lambda:False)
            bench.reconcile(config,args.run_id)
        probes=[json.loads(kw['data']) for _,cmd,kw in ops if cmd[0]=='create']
        self.assertEqual(len(probes),2)
        self.assertEqual(probes[0]['spec']['imagePullSecrets'],[{'name':'test-pull'}])
        self.assertTrue(all(p['metadata']['labels']['oke-hpc-benchmark']==args.run_id for p in probes))
        self.assertTrue(all(cmd[cmd.index('-l')+1].startswith(('experiment=hpc-check-','oke-hpc-benchmark='+args.run_id)) for _,cmd,_ in ops if cmd[0]=='delete'))
        self.assertEqual({ns for ns,_,_ in ops},{self.c.s.workload_namespace})


if __name__=='__main__': unittest.main()
