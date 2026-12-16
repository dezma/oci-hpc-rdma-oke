"""Science experiments run by the operator's durable worker."""
from __future__ import annotations

import csv
import importlib.util
import io
import hashlib
import json
import math
import re
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import benchmark_workers, db
from .benchmark_setup import workload_access
from .release_images import read_images

ROOT = Path(__file__).resolve().parents[1]
SCIENCE = ROOT / 'science'
if not SCIENCE.is_dir():
    SCIENCE = ROOT.parent / 'workloads' / 'science'
spec = importlib.util.spec_from_file_location('benchmark_engine', SCIENCE / 'run.py')
engine = importlib.util.module_from_spec(spec)
spec.loader.exec_module(engine)

IMAGE = r'^[a-z0-9][a-z0-9.-]*(?::[0-9]+)?/[a-z0-9][a-z0-9._/-]*@sha256:[a-f0-9]{64}$'
NODE = r'[a-z0-9][a-z0-9.-]{0,252}'
FIELDS = ('app','mode','nodes','selected','ranks_per_worker','repeat','transport','seconds','status','diagnostics')


from . import cpu_pools

PVC_NAME = r'^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?(\.[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?)*$'

class Form(BaseModel):
    shared_pvc: str | None = Field(default=None, max_length=253, pattern=PVC_NAME)
    model_config = ConfigDict(extra='forbid')
    nodes: list[str] = Field(min_length=1,max_length=16)
    sizes: list[int] = Field(min_length=1,max_length=16)
    apps: list[Literal['copper','cavity']] = Field(min_length=1,max_length=2)
    mode: Literal['strong','weak']
    ranks: int = Field(default=2,ge=2,le=32)
    steps: int = Field(default=100,ge=1,le=10000)
    repeats: int = Field(default=1,ge=1,le=10)
    port: int = Field(default=1,ge=1,le=255)
    tcp_interface: str = Field(default='eth0',pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}$')
    binding: Literal['none','core'] = 'none'
    partition: Literal['stripes','balanced'] = 'stripes'
    paths: Literal['auto','tcp'] = 'auto'
    include_batch_controllers: bool = Field(default=False, strict=True)


class Image(BaseModel):
    image: str = Field(max_length=512,pattern=IMAGE)


class Launch(BaseModel):
    form: Form
    review: str = Field(pattern='^[a-f0-9]{64}$')
    confirmation: str = Field(max_length=128)


class Imported(BaseModel):
    csv_text: str = Field(min_length=1,max_length=1_000_000)


def root():
    return db.DB_PATH.parent / 'benchmarks'


def folder(run_id):
    if not re.fullmatch('[0-9a-f]{32}',run_id):
        raise ValueError('Invalid experiment ID.')
    return root() / run_id


def write(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_name('.'+uuid.uuid4().hex+'.tmp')
    try:
        tmp.write_text(json.dumps(data,allow_nan=False))
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def settings_image():
    path=root() / 'image.json'
    return json.loads(path.read_text())['image'] if path.is_file() else read_images().get('science', '')


def parse_rows(body):
    if len(body.encode('utf-8'))>1_000_000: raise ValueError('CSV exceeds 1 MB.')
    reader=csv.DictReader(io.StringIO(body.lstrip('\ufeff')))
    if set(reader.fieldnames or []) != set(FIELDS) or len(reader.fieldnames)!=len(FIELDS):
        raise ValueError('Choose the runs.csv exported by the science benchmark.')
    seen=set(); rows=[]
    for r in reader:
        if len(rows)>=5000 or set(r)!=set(FIELDS) or None in r.values():
            raise ValueError('Unsupported trial data.')
        try:
            n,rep,ranks=[int(r[k]) for k in ('nodes','repeat','ranks_per_worker')]
            workers=r['selected'].split()
            valid=(r['app'] in ('copper','cavity') and r['mode'] in ('strong','weak') and
                   r['transport'] in (('local',) if n==1 else ('tcp','rdma')) and
                   0<n<=64 and len(workers)==len(set(workers))==n and
                   all(re.fullmatch(NODE,x) for x in workers) and 0<rep<=1000 and 0<ranks<=1024)
            key=f"{r['app']}-{r['mode']}-{n}-{rep}-{r['transport']}"
            seconds=float(r['seconds']) if r['status']=='passed' else None
            if not valid or key in seen or r['diagnostics']!=key or r['status'] not in ('passed','failed') or (seconds is not None and not (math.isfinite(seconds) and 0<seconds<=1e9)):
                raise ValueError()
        except (TypeError,ValueError,OverflowError):
            raise ValueError(f'Invalid or duplicate benchmark trial on CSV line {reader.line_num}.') from None
        seen.add(key)
        rows.append(dict(zip(FIELDS,[r['app'],r['mode'],n,' '.join(workers),ranks,rep,r['transport'],seconds if seconds is not None else '',r['status'],key])))
    if not rows: raise ValueError('No trials found in the CSV.')
    # A single comparison must use nested worker sets and one rank count.
    longest=max(rows,key=lambda r:r['nodes'])
    if any(r['ranks_per_worker']!=longest['ranks_per_worker'] or r['selected'].split()!=longest['selected'].split()[:r['nodes']] for r in rows):
        raise ValueError('Import one experiment at a time; worker placement or rank counts differ.')
    return rows


summary = engine.summaries
WORKER_IDENTITY = ('name','uid','boot_id','shape','kernel','zone')




def catalog(provider, *, own_run=None):
    inv=provider.inventory()
    live=provider.s.mode=='live'
    pods=provider._json(['get','pods','-A']).get('items',[]) if live else []
    if own_run:
        pods=[p for p in pods if not (p.get('metadata',{}).get('namespace')==provider.s.workload_namespace and
             p.get('metadata',{}).get('labels',{}).get('oke-hpc-benchmark')==own_run)]
    members=[n for n in inv['nodes'] if n.get('mode')=='dranet']
    if live and hasattr(provider,'standard_workers'):
        members+=provider.standard_workers()
    occupants=benchmark_workers.occupants(provider,pods,{n['name'] for n in members})
    driver_issues=[i['message'] for i in inv.get('issues',[]) if i.get('node') in ('Driver','Cluster')]
    workers=[]
    for node in sorted(members,key=lambda n:(n.get('pool','rdma'),n['name'])):
        standard=node.get('mode')=='standard'
        occ=occupants[node['name']]
        common=list(occ['blockers'])
        if not node['ready'] or node.get('cordoned'): common.append('Worker is unavailable for scheduling.')
        if node.get('disk_pressure'):
            common.append('Kubernetes reports DiskPressure. Check free space and inodes on the worker filesystems for CRI-O and kubelet.')
        if standard: common.extend(node.get('issues',[]))
        if any(d.get('allocated') for d in node.get('devices',[])): common.append('A claim is using a published RDMA device.')
        reasons=list(common)
        device=''
        if not standard:
            reasons+=driver_issues+list(node.get('issues',[]))+list(node.get('host_issues',[]))
            free=[d for d in node['devices'] if d.get('valid') and not d.get('allocated')]
            device=free[0]['attributes'].get('dra.net/rdmaDevice','') if len(free)==1 else ''
            if not re.fullmatch(r'[A-Za-z0-9_]+',str(device)): reasons.append('A free, published RDMA device is required.')
            if not inv.get('device_class') or not node.get('dranet_ready'): reasons.append('Complete Dranet setup.')
        controllers=occ['controllers']
        notes=['Hosts controller '+c['namespace']+'/'+c['deployment']+' (pod '+c['pod']+').' for c in controllers]
        workers.append({k:node.get(k,'') for k in WORKER_IDENTITY}|
                       {'device':device,'reasons':reasons+notes,'eligible':live and not reasons and not controllers,
                        'eligible_with_controllers':live and not reasons,'controllers':controllers,
                        'paired_backend':cpu_pools.vendor_for(node.get('shape') or '',node.get('arch') or ''),
                        'cpu_reasons':common+notes,'cpu_eligible':live and not common and not controllers,
                        'cpu_with_controllers':live and not common,'network':'standard' if standard else 'rdma',
                        'pool':node.get('pool','rdma'),'arch':node.get('arch','')})
    return {'comparison_images':comparison_images(provider.s),'workers':workers,'live':live,'image':settings_image(),'release_images':read_images(),'namespace':provider.s.workload_namespace}


def comparison_images(settings, *, remember=()):
    # A private catalogue belongs to one cluster and workload namespace.
    import fcntl
    identity=(settings.cluster_id or '')+'\0'+settings.workload_namespace
    location=root()/'image-catalog'/hashlib.sha256(identity.encode()).hexdigest()
    path=location/'profiles.json'
    if path.is_file() and not remember:
        return json.loads(path.read_text())
    location.mkdir(parents=True,exist_ok=True)
    def key(c):
        return '/'.join((c['arch'],c.get('vendor','ggml'),c['profile']['quantization'],
                         'fss' if c.get('shared_pvc') else 'image'))
    with (location/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if path.is_file():
            images=json.loads(path.read_text())
        else:
            images={}
            for record in sorted(root().glob('*/meta.json')):
                try: meta=json.loads(record.read_text())
                except FileNotFoundError: continue
                if meta.get('kind')!='pool-comparison': continue
                for c in meta.get('config',{}).get('pools',[]):
                    if c.get('cluster_id')==settings.cluster_id and c.get('namespace')==settings.workload_namespace:
                        k=key(c)
                        stamp=meta.get('created',0)
                        if k not in images or stamp>images[k][0]: images[k]=(stamp,c['image'])
            images={k:v[1] for k,v in images.items()}
        for c in remember: images[key(c)]=c['image']
        write(path,images)
        return images


def check_shared_pvc(provider, name):
    ns = provider.s.workload_namespace
    claim = provider._json(['get', 'pvc', name, '-n', ns], optional=True)
    return engine.bound_claim(claim, ns, name)


def preview(provider, form, *, inventory=None, image=None):
    s=provider.s
    provider.capacity_service().guard('benchmark_run')
    data=catalog(provider) if inventory is None else inventory
    image = data['image'] if image is None else image
    if not data['live'] or not s.cluster_id: raise ValueError('Live cluster access is required to launch a benchmark.')
    if not image: raise ValueError('Register a science image by digest first.')
    if any(len(v)!=len(set(v)) for v in (form.apps,form.sizes,form.nodes)) or any(not re.fullmatch(NODE,x) for x in form.nodes):
        raise ValueError('Choose distinct workers, workloads and worker counts.')
    if sorted(form.sizes)!=form.sizes or min(form.sizes)<1 or max(form.sizes)!=len(form.nodes):
        raise ValueError('Worker counts must increase and end at the number of selected workers.')
    if 'cavity' in form.apps and form.partition=='stripes' and form.mode=='strong' and max(form.sizes)*form.ranks>128:
        raise ValueError('Use fewer ranks or a balanced partition for this cavity mesh.')
    workers={w['name']:w for w in data['workers']}
    selected=[]
    picked=[workers[name] for name in form.nodes if name in workers]
    if len(picked)!=len(form.nodes): raise ValueError('Worker unavailable; refresh the worker list.')
    pool,shape,arch,network,_=cpu_pools.cohort(picked)
    tcp_only=network=='standard' or form.paths=='tcp' or max(form.sizes)==1
    for name in form.nodes:
        w=workers.get(name)
        if not w or not (w['cpu_eligible' if tcp_only else 'eligible'] or form.include_batch_controllers and w['cpu_with_controllers' if tcp_only else 'eligible_with_controllers']):
            raise ValueError(f"{name}: "+('; '.join(w['reasons']) if w else 'Worker unavailable.'))
        # Keep strict-mode plan fingerprints compatible with previously reviewed runs.
        identity={k:w[k] for k in WORKER_IDENTITY}|{'device':'' if tcp_only else w['device'],'reasons':[],'eligible':True}
        if w['controllers']: identity['controllers']=w['controllers']
        selected.append(identity)
    devices={w['device'] for w in selected}
    if any(not w['uid'] or not w['boot_id'] for w in selected): raise ValueError('Worker identity is incomplete; refresh worker inventory.')
    if not tcp_only and len(devices)!=1: raise ValueError('Choose workers with the same RDMA device name for this run.')
    config=form.model_dump(exclude_none=True,exclude={'mode','port','include_batch_controllers'})
    if form.shared_pvc: config['storage_identity'] = check_shared_pvc(provider, form.shared_pvc)
    if form.include_batch_controllers: config['include_batch_controllers']=True
    config.update(image=image,modes=[form.mode],pf=s.rdma_pf_name,rdma_device='' if tcp_only else f'{devices.pop()}:{form.port}',
                  standard_only=tcp_only,pool=pool,shape=shape,arch=arch,network=network,node_selector=cpu_pools.pod_selector(pool,network),
                  namespace=s.workload_namespace,pull_secret=workload_access(provider, image, network),cluster_id=s.cluster_id,
                  case_sha256=hashlib.sha256(b''.join((SCIENCE/name).read_bytes() for name in ('case.py','rank.sh'))).hexdigest(),
                  traffic_class=24,workers=selected, engine_digest=hashlib.sha256((SCIENCE/'run.py').read_bytes()).hexdigest())
    total=len(list(engine.schedule(SimpleNamespace(**config))))
    if total>400: raise ValueError('Reduce the plan to at most 400 trials.')
    signature=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    return {'config':config,'total':total,'review':signature}


def latest_job(run_id):
    with db._connect() as c:
        row=c.execute("""SELECT * FROM jobs WHERE action='benchmark_run' AND json_extract(payload_json,'$.benchmark_id')=? ORDER BY requested_at DESC LIMIT 1""",(run_id,)).fetchone()
    return db._row_to_job(row) if row else None


def status(folder, job):
    if (folder/'import.json').exists(): return 'Imported'
    if not job: return 'Preparing'
    if job['state'] in ('RUNNING','QUEUED'):
        return 'Stopping after trial' if (folder/('stop-'+job['id'])).exists() else job['state'].capitalize()
    if job.get('result',{} ) and job['result'].get('status')=='cancelled': return 'Cancelled'
    if (job.get('result') or {}).get('status')=='partial': return 'Partial'
    if job['state']=='SUCCEEDED': return 'Completed'
    return 'Interrupted' if 'Worker interrupted' in (job['error'] or '') else 'Failed'


def describe(run_id):
    dest=folder(run_id)
    if not (dest/'meta.json').is_file(): raise FileNotFoundError()
    meta=json.loads((dest/'meta.json').read_text())
    job=latest_job(run_id); path=dest/'runs.csv'
    if meta.get('kind')=='science-pools':
        from .science_pools import describe as comparison_detail
        return comparison_detail(dest, meta, job)
    if meta.get('kind')=='runtime-experiment':
        from .runtime_experiments import describe as experimental_detail
        return experimental_detail(dest,meta,job)
    if meta.get('kind')=='pool-comparison':
        from .pool_comparison import describe as comparison_detail
        return comparison_detail(dest,meta,job)
    if meta.get('kind')=='inference':
        from .inference import describe as inference_detail
        return inference_detail(dest,meta,job)
    rows=parse_rows(path.read_text()) if path.is_file() else []
    out=dict(meta,id=run_id,state=status(dest,job),rows=rows,groups=summary(rows),
             progress=job and job.get('progress'),error=job and job.get('error'))
    out['measurements']={}
    if not meta['imported']:
        for r in rows:
            p=dest/r['diagnostics']/'metrics.json'
            if p.is_file(): out['measurements'][r['diagnostics']]=json.loads(p.read_text())
    return out


def history():
    metas=sorted(root().glob('*/meta.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:100]
    if not metas: return []
    ids={p.parent.name for p in metas}
    jobs={}
    with db._connect() as connection:
        marks=','.join('?' for _ in ids)
        for record in connection.execute(
            f"""SELECT *,json_extract(payload_json,'$.benchmark_id') AS rid FROM jobs
                WHERE action='benchmark_run' AND json_extract(payload_json,'$.benchmark_id') IN ({marks})
                ORDER BY requested_at DESC""", tuple(ids)):
            if record['rid'] not in jobs:
                jobs[record['rid']]=db._row_to_job(record)
    result=[]
    for p in metas:
        m=json.loads(p.read_text()); c=m.get('config',{})
        result.append(dict(id=p.parent.name,**{k:m[k] for k in ('created','apps','total','imported') if k in m},
                           kind=m.get('kind','science'),shape=c.get('shape',''),pool=c.get('pool',''),vendor=c.get('vendor',''),
                           comparison_mode=c.get('mode','ggml') if m.get('kind')=='pool-comparison' else '',
                           state=status(p.parent,jobs.get(p.parent.name))))
    return result


def import_csv(body, *, source=None):
    import errno
    import tempfile
    rows=parse_rows(body)
    rid=(hashlib.sha256(('shared-csv:'+json.dumps(source,sort_keys=True)).encode()).hexdigest()[:32]
         if source is not None else uuid.uuid4().hex)
    dest=folder(rid)
    staging=root()/'.imports'
    staging.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging) as work:
        pending=Path(work)/'result'
        pending.mkdir()
        engine.report(pending,rows)
        write(pending/'import.json',True)
        meta={'imported':True,'created':time.time(),'apps':sorted({r['app'] for r in rows}),'total':None}
        if source is not None: meta['source']=source
        write(pending/'meta.json',meta)
        try: pending.rename(dest)
        except OSError as e:
            if (e.errno not in (errno.EEXIST,errno.ENOTEMPTY) or source is None or not (dest/'import.json').is_file()
                or json.loads((dest/'meta.json').read_text()).get('source')!=source): raise
    return rid


def enqueue_run(provider, request):
    from .jobs import validate_request
    validate_request(provider.s,'benchmark_run',request.confirmation)
    approved=preview(provider,request.form)
    if approved['review']!=request.review: raise ValueError('Cluster or settings changed. Review the plan again.')
    return enqueue_reviewed({'apps':request.form.apps,'form':request.form.model_dump(),**approved}, request.confirmation)


def enqueue_reviewed(meta, confirmation):
    import shutil
    rid=uuid.uuid4().hex; dest=folder(rid)
    write(dest/'meta.json',{'imported':False,'created':time.time(),**meta})
    try: db.enqueue('benchmark_run',confirmation,{'benchmark_id':rid})
    except Exception:
        shutil.rmtree(dest)
        raise
    return rid


def reconcile(config, rid):
    # Only web-owned resources in the original namespace carry this label.
    for kind in (('pods',) if config.get('standard_only') or config.get('network')=='standard' else ('pods','resourceclaims')):
        engine.kube(config['namespace'],'delete',kind,'-l','oke-hpc-benchmark='+rid,
                    '--ignore-not-found','--wait=true','--timeout=90s')


def image_check(a,cancelled):
    uid='hpc-check-'+uuid.uuid4().hex[:12]
    pods=list(engine.objects(a,uid,a.nodes,'local'))
    try:
        import shlex
        checks='; '.join('echo '+shlex.quote(hashlib.sha256((SCIENCE/f).read_bytes()).hexdigest()+'  /opt/science/'+f)+' | sha256sum -c -' for f in ('case.py','rank.sh'))
        for obj in pods:
            c=obj['spec']['containers'][0]
            c.update(imagePullPolicy='Always',command=['/bin/sh','-ec','command -v lmp; command -v icoFoam; command -v mpirun; test -s /usr/share/lammps/potentials/Cu_u3.eam; test -x /opt/science/rank.sh; test -x /opt/science/worker.sh; ompi_info --param pml ucx | grep -w ucx; '+checks])
            c.pop('readinessProbe'); c['securityContext']={'allowPrivilegeEscalation':False,'runAsNonRoot':True,'runAsUser':65534,'capabilities':{'drop':['ALL']}}
            obj['spec']['activeDeadlineSeconds']=300
            engine.kube(a.namespace,'create','-f','-',data=json.dumps(obj))
        deadline=time.monotonic()+300
        while time.monotonic()<deadline:
            if cancelled(): return
            items=json.loads(engine.kube(a.namespace,'get','pods','-l','experiment='+uid,'-o','json'))['items']
            for pod in items:
                node=pod['spec'].get('nodeName') or pod['metadata']['name']
                why=[c.get('state',{}).get('waiting',{}).get('reason') for c in pod.get('status',{}).get('containerStatuses',[])]
                if any(v in ('ErrImagePull','ImagePullBackOff','InvalidImageName','ImageInspectError','CreateContainerError','RunContainerError') for v in why):
                    raise ValueError(f'{node}: image pull failed. Verify the digest, worker architecture and namespace pull credentials.')
                if pod.get('status',{}).get('phase')=='Failed':
                    raise ValueError(f'{node}: science image check failed. Verify installed solvers, MPI and UCX.')
            if len(items)==len(pods) and all(p.get('status',{}).get('phase')=='Succeeded' for p in items): return
            time.sleep(2)
        raise ValueError('Image check timed out. Check worker scheduling, registry access and available CPU.')
    finally:
        engine.kube(a.namespace,'delete','pods','-l','experiment='+uid,'--ignore-not-found','--wait=true','--timeout=90s')


def execute(provider,rid,job_id):
    token=engine.KUBECONFIG.set(provider.s.kubeconfig)
    try:
        return _execute(provider,rid,job_id)
    except Exception as exc:
        from .diagnostics import sanitize_output
        raise ValueError(sanitize_output(str(exc),max_bytes=4000)[0]) from exc
    finally: engine.KUBECONFIG.reset(token)


def _execute(provider,rid,job_id):
    dest=folder(rid); meta=json.loads((dest/'meta.json').read_text())
    if meta['imported']: raise ValueError('Imported results are read-only.')
    if meta.get('kind')=='runtime-experiment':
        from .runtime_experiments import execute as experimental_run
        return experimental_run(provider,meta,rid,job_id)
    if meta.get('kind')=='pool-comparison':
        from .pool_comparison import execute as compare
        return compare(provider,meta,rid,job_id)
    if meta.get('kind')=='inference':
        from .inference import execute as infer
        return infer(provider,meta,rid,job_id)
    if meta.get('kind')=='science-pools':
        from .science_pools import execute as compare_science
        return compare_science(provider, meta, rid, job_id)
    return run_science(provider, meta, dest, rid, job_id)


def run_science(provider, meta, dest, rid, job_id, *, stop_dir=None, image=None, pool_label=''):
    import fcntl
    conf=meta['config']
    if provider.s.mode!='live' or not provider.s.cluster_id or conf['cluster_id']!=provider.s.cluster_id or conf['namespace']!=provider.s.workload_namespace:
        raise ValueError('The configured cluster or namespace has changed.')
    with (dest/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        cancelled=lambda:((stop_dir or dest)/('stop-'+job_id)).exists()
        if cancelled(): return {'status':'cancelled'}
        attempted=dest/'attempted'
        if attempted.exists():
            reconcile(conf,rid)
        def reviewed():
            form = Form(**meta['form'])
            plan = preview(provider, form) if image is None else preview(provider, form, image=image)
            return plan['review'] == meta['review']
        if not reviewed():
            raise ValueError('Workers or settings changed since review. Start a new comparison.')
        a=SimpleNamespace(**conf,output=dest,run_id=rid)
        path=dest/'runs.csv'
        rows=parse_rows(path.read_text()) if path.exists() else []
        total=meta['total']
        def callback(row,done,count):
            if not reviewed():
                raise ValueError('Worker identity or settings changed. Start a new comparison.')
            db.progress(job_id,pool_label+row['diagnostics'],done,count,'Measuring solver time')
        db.progress(job_id,pool_label+'Checking the science image on selected workers',sum(r['status']=='passed' for r in rows),total)
        attempted.touch()
        image_check(a,cancelled)
        outcome=engine.experiment(a,rows,on_step=callback,cancelled=cancelled)
        return {'status':outcome,'benchmark_id':rid,'message':'Experiment complete.' if outcome=='passed' else 'Stopped at a trial boundary.'}
