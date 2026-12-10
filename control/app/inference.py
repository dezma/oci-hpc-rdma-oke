"""Review and dispatch CPU inference through the existing benchmark job queue."""
import hashlib
import importlib.util
import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from . import benchmarks as b, db

DIR=b.SCIENCE.parent/'inference'
spec=importlib.util.spec_from_file_location('inference_trials',DIR/'run.py')
runner=importlib.util.module_from_spec(spec);spec.loader.exec_module(runner)

class Form(BaseModel):
    model_config=ConfigDict(extra='forbid')
    image:str=Field(pattern=b.IMAGE,max_length=512)
    shared_pvc: str | None = Field(default=None, max_length=253, pattern=b.PVC_NAME)
    paths:Literal['auto','tcp']='auto'
    optimized_image:str | None=Field(default=None,pattern=b.IMAGE,max_length=512)
    goal:Literal['kernels','replicas','shard','paired']='kernels'
    nodes:list[str]=Field(min_length=1,max_length=4)
    backend:Literal['ggml','mkl']='ggml'
    threads:int=Field(default=8,ge=1,le=32)
    tokens:int=Field(default=32,ge=8,le=128)
    repeats:int=Field(default=1,ge=1,le=5)

class Launch(BaseModel):
    form:Form
    review:str=Field(pattern='^[a-f0-9]{64}$')
    confirmation:str=Field(min_length=1,max_length=128)

def preview(provider,form,*,snapshot=None,intel_runtime='mkl'):
    provider.capacity_service().guard('benchmark_run')
    count=len(form.nodes)
    if (not 1<=count<=4 or len(set(form.nodes))!=count or
        any(not re.fullmatch(b.NODE,n) for n in form.nodes)):
        raise ValueError('Choose one to four distinct workers.')
    if form.goal=='kernels' and count!=1: raise ValueError('Select one worker for the GGML and oneMKL comparison.')
    if form.goal=='shard' and (count not in (2,4) or form.backend!='ggml'):raise ValueError('Sharding requires 2 or 4 workers and the GGML CPU backend.')
    if form.goal=='kernels' and form.backend!='ggml':raise ValueError('The CPU library comparison includes both builds.')
    data=b.catalog(provider) if snapshot is None else snapshot
    if not data['live'] or not provider.s.cluster_id:raise ValueError('Live OKE worker access is required.')
    workers={w['name']:w for w in data['workers']}; chosen=[]
    picked=[workers[n] for n in form.nodes if n in workers]
    if len(picked)!=count: raise ValueError('Worker unavailable; refresh the worker list.')
    pool,shape,arch,network,_=b.cpu_pools.cohort(picked)
    intel=shape in b.cpu_pools.INTEL
    vendor=b.cpu_pools.vendor_for(shape,arch) if form.goal=='paired' else ''
    if vendor == 'mkl' and intel_runtime == 'openvino':
        vendor = 'openvino'
    if form.goal=='paired' and (not vendor or count!=1 or form.backend!='ggml'):
        raise ValueError('Choose one supported E6, A4, or Intel worker and the GGML baseline.')
    if form.optimized_image and vendor!='ampere':
        raise ValueError('Only the A4 pair accepts a separate vendor image. AMD and Intel use a dual-engine image.')
    if vendor=='ampere':
        optimized=form.optimized_image or runner.paired.AMPERE
        if optimized.split('@')[-1]!=runner.paired.AMPERE.split('@')[-1] or form.image.split('@')[-1]==optimized.split('@')[-1]:
            raise ValueError('Use the Arm GGML baseline and the pinned Ampere distribution (or its digest-preserving mirror).')
    if vendor=='openvino':
        optimized=runner.paired.OPENVINO
        if form.image.split('@')[-1]==optimized.split('@')[-1]:
            raise ValueError('Enter the project x86 GGML image containing the model. The operator selects the OpenVINO server.')
    if vendor in ('mkl','zendnn') and form.image==b.read_images().get('inference'):
        raise ValueError('This pair needs the dual-engine image. Paste its immutable registry digest.')
    if (form.goal=='kernels' or form.backend=='mkl') and shape and not intel:
        raise ValueError('The oneMKL profile requires a qualified Intel worker. Choose Independent replicas and GGML for this CPU.')
    if (form.goal == 'kernels' or form.backend == 'mkl') and form.image == b.read_images().get('inference'):
        raise ValueError('The release inference image provides GGML. Select the tuned Intel image for oneMKL.')
    tcp_only=network=='standard' or form.paths=='tcp' or form.goal=='paired'
    need_fabric=form.goal=='shard' and not tcp_only
    for n in form.nodes:
        w=workers.get(n)
        if not w or not w['eligible' if need_fabric else 'cpu_eligible'] or not w['uid'] or not w['boot_id']:
            raise ValueError(n+': '+('; '.join(w['reasons']) if w and w['reasons'] else 'Worker identity or availability changed.'))
        chosen.append({k:w[k] for k in b.WORKER_IDENTITY}|{'device':w['device'] if need_fabric else ''})
    if need_fabric and len({w['device'] for w in chosen})!=1:raise ValueError('Choose workers with the same published RDMA device for sharding.')
    settings=provider.s
    files=sorted(f for f in DIR.iterdir() if f.is_file() and f.name in {'agent.py','relay.py','run.py','build.sh','profile.json','Dockerfile','Dockerfile.portable','fetch.py','ssh-worker.sh'})
    if form.shared_pvc and not vendor: files.append(DIR/'paired.py')
    if vendor:
        files+=sorted(DIR/name for name in ('paired.py','paired_client.py','ampere-server.sh','profile-zendnn.json'))
    access_cache=snapshot.setdefault('_checked_access', set()) if snapshot is not None else None
    pull_secret=b.workload_access(provider, form.image, network, access_cache)
    config=dict(form.model_dump(exclude_none=True),workers=chosen,namespace=settings.workload_namespace,pull_secret=pull_secret,
                cluster_id=settings.cluster_id,pf=settings.rdma_pf_name,rdma_device=chosen[0]['device']+':1' if need_fabric else '',profile=runner.PROFILE,
                standard_only=tcp_only,network=network,pool=pool,shape=shape,arch=arch,node_selector=b.cpu_pools.pod_selector(pool,network),
                recipe_sha256=hashlib.sha256(b''.join(f.name.encode()+b'\0'+f.read_bytes() for f in files)).hexdigest())
    if vendor:
        config['vendor']=vendor
        if vendor=='zendnn':
            config['profile']=json.loads((DIR/'profile-zendnn.json').read_text())
        if vendor in ('ampere','openvino'):
            config['optimized_image']=optimized
            config['optimized_pull_secret']=b.workload_access(provider,optimized,network,access_cache)
    if form.shared_pvc: config['storage_identity'] = b.check_shared_pvc(provider, form.shared_pvc)
    signature=hashlib.sha256(json.dumps(config,sort_keys=True).encode()).hexdigest()
    return {'config':config,'total':len(list(runner.schedule(config))),'review':signature}

def launch(provider,req):
    from .jobs import validate_request
    validate_request(provider.s,'benchmark_run',req.confirmation)
    reviewed=preview(provider,req.form)
    if reviewed['review']!=req.review:raise ValueError('Workers or settings changed. Review inference again.')
    rid=uuid.uuid4().hex; dest=b.folder(rid)
    b.write(dest/'meta.json',dict(kind='inference',imported=False,created=time.time(),apps=['inference'],form=req.form.model_dump(),**reviewed))
    try:db.enqueue('benchmark_run',req.confirmation,{'benchmark_id':rid})
    except ValueError:shutil.rmtree(dest);raise
    return rid

def describe(dest,meta,job):
    rows=json.loads((dest/'rows.json').read_text()) if (dest/'rows.json').is_file() else []
    grouped=runner.groups(rows)
    return dict(meta,id=dest.name,state=b.status(dest,job),rows=rows,groups=grouped,comparisons=runner.comparisons(grouped,meta['config']),
                progress=job and job.get('progress'),error=job and job.get('error'))

def execute(provider,meta,rid,jid):
    import fcntl
    dest=b.folder(rid);c=meta['config']
    if provider.s.mode!='live' or c['cluster_id']!=provider.s.cluster_id or c['namespace']!=provider.s.workload_namespace:
        raise ValueError('The cluster or workload namespace changed.')
    def check():
        if preview(provider,Form(**meta['form']))['review']!=meta['review']:raise ValueError('Worker identity or settings changed. Start a new inference experiment.')
    with (dest/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (dest/'attempted').exists():b.reconcile(c,rid)
        check();(dest/'attempted').touch()
        done=runner.experiment(b.engine,c,dest,rid,lambda stage,i,n:db.progress(jid,stage,i,n,'Measuring an inference trial'),
                               lambda:(dest/('stop-'+jid)).exists(),check)
        return {'status':done,'benchmark_id':rid}
