"""Queue standalone, matched vendor experiments and retain their separate timing boundary."""
import csv
import fcntl
import hashlib
import io
import json
import math
import statistics
import time
import uuid
import shutil
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from . import benchmarks as b, db, inference, pool_storage

AIO_IMAGE='docker.io/amperecomputingai/pytorch@sha256:12b2425b30d320a26d53ecf2fa04781aeec3e9c04c57cb9900a841901054760f'


class Form(BaseModel):
    model_config=ConfigDict(extra='forbid')
    experiment: Literal['direct-onednn','ampere-pytorch']
    node: str=Field(pattern='^'+b.NODE+'$',max_length=253)
    runtime_image: str | None=Field(default=None,pattern=b.IMAGE,max_length=512)
    model_image: str | None=Field(default=None,pattern=b.IMAGE,max_length=512)
    shared_pvc: str | None=Field(default=None,pattern=b.PVC_NAME,max_length=253)
    memory_gib: int=Field(default=96,ge=32,le=1024)


class Launch(BaseModel):
    form: Form
    review: str=Field(pattern='^[a-f0-9]{64}$')
    confirmation: str=Field(min_length=1,max_length=128)


def preview(provider,form):
    provider.capacity_service().guard('benchmark_run')
    catalog=b.catalog(provider)
    w=next((w for w in catalog['workers'] if w['name']==form.node and w['cpu_eligible']),None)
    aio=form.experiment=='ampere-pytorch'
    if not w or not catalog['live'] or w['network']!='standard' or w['paired_backend']!=('ampere' if aio else 'mkl'):
        raise ValueError('Choose an idle, supported worker for this experiment.')
    if not aio and w['shape']!='BM.Standard4.Ax.120':
        raise ValueError('Direct oneDNN has been qualified on BM.Standard4.Ax.120.')
    if aio and (form.model_image or form.shared_pvc or form.runtime_image):
        raise ValueError('The PyTorch experiment uses its pinned runtime and native FP32 checkpoint path.')
    if not aio and (not form.runtime_image or not (form.shared_pvc or form.model_image)):
        raise ValueError('Supply the direct oneDNN runtime and a Q8_0 model image or a seeded claim.')
    image=AIO_IMAGE if aio else form.runtime_image
    s=provider.s
    profile=({'model':'Qwen/Qwen2.5-7B-Instruct','model_revision':'a09a35458c702b33eeacc393d103063234e8bc28','quantization':'FP32'}
             if aio else json.loads((inference.DIR/'profile-zendnn.json').read_text()))
    c=dict(form.model_dump(),image=image,nodes=[form.node],pool=w['pool'],shape=w['shape'],uid=w['uid'],
           boot=w['boot_id'],arch=w['arch'],namespace=s.workload_namespace,cluster=s.cluster_id,
           pull_secret=b.workload_access(provider,image,'standard'),profile=profile)
    if form.model_image: c['model_secret']=b.workload_access(provider,form.model_image,'standard')
    if form.shared_pvc: c['storage_identity']=b.check_shared_pvc(provider,form.shared_pvc)
    c['recipe']=hashlib.sha256(b''.join((inference.DIR/n).read_bytes() for n in ('aio_worker.py','aio_model.py'))).hexdigest() if aio else image
    storage=pool_storage.review(provider,c,image_gib=12 if aio else None,stage_gib=24 if aio else 9)
    return dict(config=c,review=hashlib.sha256(json.dumps(c,sort_keys=True).encode()).hexdigest(),total=6,storage=[storage])


def launch(provider,req):
    from .jobs import validate_request
    validate_request(provider.s,'benchmark_run',req.confirmation)
    plan=preview(provider,req.form)
    if plan['review']!=req.review: raise ValueError('Worker or settings changed. Review again.')
    rid=uuid.uuid4().hex
    dest=b.folder(rid)
    b.write(dest/'meta.json',dict(kind='runtime-experiment',created=time.time(),imported=False,
                                apps=[req.form.experiment],form=req.form.model_dump(),**plan))
    try: db.enqueue('benchmark_run',req.confirmation,{'benchmark_id':rid})
    except Exception:
        shutil.rmtree(dest)
        raise
    return rid


def manifest(c,rid):
    aio=c['experiment']=='ampere-pytorch'
    sec=dict(runAsNonRoot=True,runAsUser=65532,allowPrivilegeEscalation=False,capabilities={'drop':['ALL']},
             seccompProfile={'type':'RuntimeDefault'})
    res={'cpu':'16','memory':str(c['memory_gib'] if aio else 32)+'Gi'}
    box=dict(name='measure',image=c['image'],securityContext=sec,resources={'requests':dict(res),'limits':dict(res)})
    vol='24Gi' if aio else '10Gi'
    box['resources']['requests']['ephemeral-storage']=vol
    box['volumeMounts']=[dict(name='trial',mountPath='/work' if aio else '/opt/model',readOnly=not aio)]
    spec=dict(automountServiceAccountToken=False,restartPolicy='Never',activeDeadlineSeconds=10800 if aio else 3600,
              securityContext={'fsGroup':65532},nodeSelector={'kubernetes.io/arch':c['arch'],'hpc.oke.dev/pool':c['pool']},
              affinity={'nodeAffinity':{'requiredDuringSchedulingIgnoredDuringExecution':{'nodeSelectorTerms':[
                  {'matchFields':[dict(key='metadata.name',operator='In',values=c['nodes'])]}]}}},
              volumes=[dict(name='trial',emptyDir={'sizeLimit':vol})],containers=[box])
    secrets={c.get('pull_secret'),c.get('model_secret')}-{None,''}
    if secrets: spec['imagePullSecrets']=[dict(name=s) for s in sorted(secrets)]
    if aio:
        scripts={n:(inference.DIR/p).read_text() for n,p in [('worker.py','aio_worker.py'),('model_run.py','aio_model.py')]}
        boot=("import os,sys\nfrom pathlib import Path\nos.chdir('/work')\n"
              "for n,v in "+repr(scripts)+".items(): Path(n).write_text(v)\n"
              "for n in ('home','tmp'): Path(n).mkdir(exist_ok=True)\nos.execv(sys.executable,[sys.executable,'-u','/work/worker.py'])")
        box['command']=['python3','-uc',boot]
        box['env']=[dict(name='HOME',value='/work/home'),dict(name='TMPDIR',value='/work/tmp')]
    else:
        stage=inference.runner.paired.weights_init(dict(c,image=c['model_image'] or c['runtime_image']),sec)
        if c['shared_pvc']:
            spec['volumes'].append(dict(name='model-source',persistentVolumeClaim=dict(claimName=c['shared_pvc'],readOnly=True)))
            stage['volumeMounts'].append(dict(name='model-source',mountPath='/opt/model',readOnly=True,
                    subPath='models/'+c['profile']['model_revision']+'/Q8_0'))
        spec['initContainers']=[stage]
    return dict(apiVersion='v1',kind='Pod',metadata=dict(name='hpc-x-'+rid[:24],namespace=c['namespace'],
                labels={'oke-hpc-benchmark':rid}),spec=spec)


def save_results(dest,logs,c,complete):
    def collect(tag): return [json.loads(line[len(tag)+1:]) for line in logs.splitlines() if line.startswith(tag+' ')]
    aio=c['experiment']=='ampere-pytorch'
    rows=collect('ROW')
    proofs=collect('PROOF')
    gate=collect('QUALIFIED') if aio else proofs
    end='FULL_MODEL_COMPLETE' if aio else 'QUALIFIED_AND_TIMED'
    if complete and (len(rows)!=6 or len(proofs)!=(2 if aio else 1) or len(gate)!=1 or end not in logs.splitlines()
          or {(r['mode'] if aio else r['backend'],r['repeat']) for r in rows}!={(k,n) for k in ((0,1) if aio else ('ggml','onednn')) for n in (1,2,3)}):
        raise ValueError('Incomplete repeats or missing runtime qualification.')
    for row in rows:
        tokens=row.get('output_tokens',row.get('output_tokens_per_request'))
        if row.get('prompt_tokens')!=415 or tokens!=128 or any(not math.isfinite(row[k]) or row[k]<=0 for k in ('prefill_tps','decode_tps','ttft_ms','output_tps')):
            raise ValueError('Invalid token count or timing in experiment output.')
        row.update(pool=c['pool'],shape=c['shape'],worker=c['node'],image=c['image'],profile=c['experiment'],
                   status='passed',model=c['profile']['model'],model_revision=c['profile']['model_revision'],
                   quantization=c['profile']['quantization'],shared_pvc=c.get('shared_pvc') or '',model_image=c.get('model_image') or '')
        if aio: row['backend_evidence']='Separate full-model prefill and decode qualification'
    if rows:
        buf=io.StringIO()
        writer=csv.DictWriter(buf,fieldnames=list(rows[0]));writer.writeheader();writer.writerows(rows)
        tmp=dest/'runs.partial';tmp.write_text(buf.getvalue());tmp.replace(dest/'runs.csv')
    b.write(dest/'rows.json',rows)
    b.write(dest/'qualification.json',dict(proofs=proofs,gate=gate))


def describe(dest,meta,job):
    rows=json.loads((dest/'rows.json').read_text()) if (dest/'rows.json').exists() else []
    groups={}
    for row in rows:
        name=str(row.get('backend',row.get('mode')))
        groups.setdefault(name,[]).append(row)
    evidence=json.loads((dest/'qualification.json').read_text()) if (dest/'qualification.json').is_file() else {}
    return dict(meta,id=dest.name,qualification=evidence,state=b.status(dest,job),progress=(job or {}).get('progress'),error=(job or {}).get('error'),
                rows=rows,groups={k:{m:statistics.median(r[m] for r in g) for m in ('prefill_tps','decode_tps','ttft_ms','output_tps')} for k,g in groups.items()})


def execute(provider,meta,rid,jid):
    dest=b.folder(rid)
    c=meta['config']
    with (dest/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if preview(provider,Form(**meta['form']))['review']!=meta['review']: raise ValueError('Worker or settings changed.')
        pod=manifest(c,rid)
        ns=c['namespace']; name=pod['metadata']['name']
        b.write(dest/'pod.json',pod)
        try:
            b.engine.kube(ns,'create','-f','-',data=json.dumps(pod))
            deadline=time.monotonic()+pod['spec']['activeDeadlineSeconds']+120
            while time.monotonic()<deadline:
                if (dest/('stop-'+jid)).exists(): return {'status':'cancelled','benchmark_id':rid}
                obj=json.loads(b.engine.kube(ns,'get','pod',name,'-o','json'))
                status=obj.get('status',{});phase=status.get('phase','Pending')
                for box in status.get('initContainerStatuses',[])+status.get('containerStatuses',[]):
                    wait=box.get('state',{}).get('waiting',{})
                    if wait.get('reason') in ('ErrImagePull','ImagePullBackOff','CreateContainerConfigError'):
                        raise ValueError(wait.get('message') or wait['reason'])
                for cond in status.get('conditions',[]):
                    if cond.get('reason')=='Unschedulable': raise ValueError(cond.get('message','Insufficient schedulable worker resources.'))
                log=''
                if phase in ('Running','Succeeded','Failed'):
                    try: log=b.engine.kube(ns,'logs',name,'-c','measure')
                    except RuntimeError:
                        if phase=='Succeeded': raise
                    if log:
                        (dest/'worker.log').write_text(log)
                        save_results(dest,log,c,phase=='Succeeded')
                if phase=='Failed': raise ValueError(status.get('message') or ('Experiment failed. '+log[-800:]))
                if phase=='Succeeded':
                    n=provider._json(['get','node',c['node']])
                    if not log or obj['spec']['nodeName']!=c['node'] or (n['metadata']['uid'],n['status']['nodeInfo']['bootID'])!=(c['uid'],c['boot']):
                        raise ValueError('Missing results or worker identity changed.')
                    return {'status':'passed','benchmark_id':rid}
                steps=[x[:180] for x in log.splitlines() if x.startswith(('Running','Downloading','Loading FP32','Preparing','Stage ','QUALIFIED'))]
                db.progress(jid,steps[-1] if steps else phase,log.count('\nROW '),6,'Vendor experiment')
                time.sleep(5)
            raise ValueError('Experiment deadline exceeded.')
        finally:
            inference.runner.delete_owned(b.engine.kube,ns,'pods','oke-hpc-benchmark='+rid)
