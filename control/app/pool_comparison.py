"""A queued comparison owns its workers and runs one warmed local request per pool per round."""
import csv
import fcntl
import hashlib
import html
import io
import json
import math
import shutil
import statistics
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from . import benchmarks as b, db, inference, pool_vendor, pool_storage
from .diagnostics import sanitize_output

PEER = Path(__file__).with_name('pool_peer.py')
METRICS = ('ttft_ms', 'prefill_tps', 'decode_tps', 'output_tps')
FIELDS = ('pool', 'shape', 'arch', 'worker', 'image', 'repeat', 'status', 'started', 'finished',
          'attempt','model','model_revision','quantization','threads','backend','model_source','shared_pvc',
          'prompt_sha256','cpu_ids','staging_s', 'clock_offset_min', 'clock_offset_max', 'prompt_tokens', 'output_tokens', *METRICS, 'error')


class Selection(BaseModel):
    model_config = ConfigDict(extra='forbid')
    node: str = Field(pattern='^' + b.NODE + '$', max_length=253)
    image: str = Field(pattern=b.IMAGE, max_length=512)


class Form(BaseModel):
    model_config = ConfigDict(extra='forbid')
    mode: Literal['ggml','vendor','vendor-q8'] = 'ggml'
    intel_runtime: Literal['mkl','openvino'] = 'mkl'
    selections: list[Selection] = Field(min_length=1, max_length=16)
    threads: int = Field(default=16, ge=1, le=32)
    tokens: int = Field(default=128, ge=8, le=128)
    baseline_quant: Literal['Q4_K_M','Q8_0'] = 'Q4_K_M'
    shared_pvc: str | None = Field(default=None, max_length=253, pattern=b.PVC_NAME)
    check_storage: bool = True
    image_budget_gib: int | None = Field(default=None,ge=1,le=1024)
    repeats: int = Field(default=3, ge=1, le=5)


class Launch(BaseModel):
    model_config = ConfigDict(extra='forbid')
    form: Form
    review: str = Field(pattern='^[a-f0-9]{64}$')
    confirmation: str = Field(min_length=1, max_length=128)


def worker_config(provider, form, entry, snapshot):
    paired = form.mode != 'ggml'
    sub = inference.Form(image=entry.image, goal='paired' if paired else 'replicas', nodes=[entry.node],
                         threads=form.threads, tokens=form.tokens, repeats=form.repeats, shared_pvc=form.shared_pvc)
    c = inference.preview(provider, sub, snapshot=snapshot, intel_runtime=form.intel_runtime)['config']
    if paired:
        c['pool_pair'] = True
        if form.mode == 'vendor-q8':
            c['profile'] = json.loads((inference.DIR/'profile-zendnn.json').read_text())
    if not paired and form.baseline_quant=='Q8_0':
        c['profile']=json.loads((inference.DIR/'profile-zendnn.json').read_text())
    return c


def preview(provider, form):
    if form.mode == 'ggml' and len(form.selections) < 2:
        raise ValueError('Select two different pools for a simultaneous GGML comparison.')
    provider.capacity_service().guard('benchmark_run')
    snapshot = b.catalog(provider)
    configs = []
    seen = set()
    for entry in form.selections:
        c = worker_config(provider, form, entry, snapshot)
        if c['pool'] in seen or any(w['workers'][0]['uid'] == c['workers'][0]['uid'] for w in configs):
            raise ValueError('Select one distinct, idle worker per pool. Each selection must come from different pools.')
        if not c['shape'] or c['arch'] not in ('arm64', 'amd64'):
            raise ValueError(entry.node + ': cannot identify worker shape or architecture.')
        seen.add(c['pool'])
        configs.append(c)
    config = dict(threads=form.threads, tokens=form.tokens, repeats=form.repeats, pools=configs,
                  peer_sha256=hashlib.sha256(PEER.read_bytes()).hexdigest())
    if form.mode != 'ggml':
        config['mode'] = form.mode
    review = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
    storage = [pool_storage.review(provider,c,form.image_budget_gib) for c in configs] if form.check_storage or form.shared_pvc else []
    return dict(config=config, review=review, storage=storage, total=len(configs)*form.repeats*(1 if form.mode == 'ggml' else 2))


def launch(provider, req):
    from .jobs import validate_request
    validate_request(provider.s, 'benchmark_run', req.confirmation)
    plan = preview(provider, req.form)
    if plan['review'] != req.review:
        raise ValueError('A worker, image or setting changed. Review the comparison again.')
    rid = uuid.uuid4().hex
    dest = b.folder(rid)
    b.write(dest/'meta.json', dict(kind='pool-comparison', created=time.time(), imported=False,
                                   apps=['pool-comparison'], form=req.form.model_dump(), **plan))
    try:
        db.enqueue('benchmark_run', req.confirmation, {'benchmark_id': rid})
    except Exception:
        shutil.rmtree(dest)
        raise
    try: b.comparison_images(provider.s,remember=plan['config']['pools'])
    except OSError:
        import logging
        logging.getLogger(__name__).warning('Comparison queued, but runtime image preferences could not be saved.')
    return rid


def wave(executor, items, call):
    # Each thread needs the operator's explicit kubeconfig, not the shell default.
    tasks = {executor.submit(copy_context().run, call, key): key for key in items}
    good, bad = {}, {}
    for task in as_completed(tasks):
        key = tasks[task]
        try:
            good[key] = task.result()
        except Exception as exc:
            bad[key] = sanitize_output(str(exc), max_bytes=1800)[0]
    return good, bad


class Peer:
    def __init__(self, c, rid, index):
        self.c, self.rid, self.uid = c, rid, f'hpc-p-{rid[:20]}-{index}'
        self.name = self.uid + '-0'
        self.ns = c['namespace']
        self.source = PEER.read_text()

    def kube(self, *args, **kwargs):
        return b.engine.kube(self.ns, *args, **kwargs)

    def remote(self, *cmd, timeout=60):
        return self.kube('exec', self.name, '--', *cmd, timeout=timeout)

    def prepare(self):
        c = self.c
        a = SimpleNamespace(**dict(c, ranks=c['threads'], run_id=self.rid))
        pod, = b.engine.objects(a, self.uid, c['nodes'], 'local')
        container = pod['spec']['containers'][0]
        container.update(command=['python3', '-u', '-c', self.source, 'serve', str(c['threads'])],
                         securityContext={'runAsNonRoot': True, 'runAsUser': 65532, 'allowPrivilegeEscalation': False,
                                          'capabilities': {'drop': ['ALL']}, 'seccompProfile': {'type': 'RuntimeDefault'}},
                         readinessProbe={'exec': {'command': ['test', '-s', '/tmp/oke-pool-ready.json']}, 'periodSeconds': 3})
        for which in ('requests', 'limits'):
            container['resources'][which]['memory'] = '12Gi'
        if c.get('shared_pvc'):
            inference.runner.paired.shared_weights(pod,c)
        self.kube('create', '-f', '-', data=json.dumps(pod))
        if hasattr(self,'stage'):
            self.stage('Pulling image and loading GGML')
            inference.runner.wait_ready(b.engine.kube,self.ns,self.uid,[self.name],self.stage)
        else: inference.runner.wait_ready(b.engine.kube, self.ns, self.uid, [self.name])
        node = json.loads(self.kube('get', 'node', c['nodes'][0], '-o', 'json'))
        item = json.loads(self.kube('get', 'pod', self.name, '-o', 'json'))
        if (item['spec']['nodeName'] != c['nodes'][0] or node['metadata']['uid'] != c['workers'][0]['uid']
                or node['status']['nodeInfo']['bootID'] != c['workers'][0]['boot_id']):
            raise ValueError('Placement or worker identity changed.')
        hw = json.loads(self.remote('cat', '/tmp/oke-pool-ready.json'))
        if (hw['profile'] != c['profile'] or len(set(hw['cpus'])) != c['threads'] or 'ggml' not in hw['backends']
                or hw['arch'] != {'amd64':'x86_64', 'arm64':'aarch64'}[c['arch']]
                or hw['code_sha256'] != {f: hashlib.sha256((inference.DIR/f).read_bytes()).hexdigest() for f in ('agent.py','relay.py')}):
            raise ValueError('Model, CPU placement, architecture or image scripts differ from the reviewed profile.')
        self.prompt_hash=hw['prompt_sha256']
        self.cpus=','.join(map(str,hw['cpus']))
        self.staging_s=None
        if c.get('shared_pvc'):
            from datetime import datetime
            state=next(x['state']['terminated'] for x in item['status']['initContainerStatuses'] if x['name']=='weights')
            self.staging_s=(datetime.fromisoformat(state['finishedAt'].replace('Z','+00:00'))-
                            datetime.fromisoformat(state['startedAt'].replace('Z','+00:00'))).total_seconds()
        hw['image_id'] = item['status']['containerStatuses'][0]['imageID']
        # Bounds for (operator UTC - worker UTC) include exec transit and scheduling.
        before = time.time()
        remote_clock = float(json.loads(self.remote('python3', '-c', 'import json,time;print(json.dumps(time.time()))')))
        after = time.time()
        self.clock = (before-remote_clock, after-remote_clock)
        hw['clock_offset_bounds'] = self.clock
        return hw

    def measure(self, repeat):
        if hasattr(self,'stage'): self.stage(f"Measuring GGML · round {repeat}/{self.c['repeats']}")
        d = json.loads(self.remote('python3', '-c', self.source, 'sample', str(self.c['tokens']), timeout=240))
        if d['output_tokens'] != self.c['tokens'] or d['prompt_tokens'] <= 0:
            raise ValueError('Unexpected prompt or output token count.')
        for k in ('ttft_ms','prefill_tps','decode_tps','latency_s','started','finished'):
            if not math.isfinite(d[k]) or d[k] <= 0:
                raise ValueError('Invalid timing for ' + k)
        if d['finished'] <= d['started']:
            raise ValueError('Invalid worker measurement window.')
        return {k:d[k] for k in ('started','finished','prompt_tokens','output_tokens','prefill_tps','decode_tps','ttft_ms')} | {
            'prompt_sha256':self.prompt_hash,'cpu_ids':self.cpus,'staging_s':self.staging_s,
            'clock_offset_min':self.clock[0], 'clock_offset_max':self.clock[1], 'output_tps':d['output_tokens']/d['latency_s']}

    def diagnostics(self):
        result = {}
        for name, args in [('pod', ('get','pod',self.name,'-o','wide')), ('events', ('get','events','--field-selector','involvedObject.name='+self.name)),
                           ('log', ('logs',self.name,'--tail=30'))]:
            try: result[name] = sanitize_output(self.kube(*args, timeout=15), max_bytes=3000)[0]
            except Exception: pass
        return result

    def cleanup(self):
        inference.runner.delete_owned(b.engine.kube,self.ns,'pods','oke-hpc-benchmark='+self.rid+',experiment='+self.uid)


def summary(meta, rows):
    pools = meta['config']['pools']
    groups = []
    for c in pools:
        mine = [r for r in rows if r['pool'] == c['pool']]
        passed = [r for r in mine if r['status'] == 'passed']
        groups.append(dict(pool=c['pool'], shape=c['shape'], arch=c['arch'], node=c['nodes'][0], samples=len(passed),
                           output_range=[min(r['output_tps'] for r in passed),max(r['output_tps'] for r in passed)] if passed else [],
                           error=next((r['error'] for r in reversed(mine) if r.get('error')), ''),
                           **{k:statistics.median(r[k] for r in passed) if passed else None for k in METRICS}))
    overlaps = []
    for rep in range(1, meta['config']['repeats']+1):
        rr = [r for r in rows if r['repeat'] == rep and r['status'] == 'passed']
        if len(rr) != len(pools) or len({r.get('attempt','') for r in rr}) != 1:
            overlaps.append(None)
        else:
            overlaps.append(max(0.0, min(r['finished']+r['clock_offset_min'] for r in rr) -
                                max(r['started']+r['clock_offset_max'] for r in rr)))
    return groups, overlaps


def persist(dest, meta, rows):
    def atomic(name, data):
        tmp = dest/('.'+name+'.tmp'); tmp.write_text(data); tmp.replace(dest/name)
    groups, overlap = summary(meta, rows)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, FIELDS); writer.writeheader(); writer.writerows(rows)
    atomic('runs.csv', buf.getvalue())
    cells = lambda values: ''.join('<td>'+html.escape(str(v if v is not None else '—'))+'</td>' for v in values)
    header = ('Pool','Shape','Architecture','Worker','Passing samples','First token (ms)','Decode (tok/s)','Total output (tok/s)','Error')
    body = ''.join('<tr>'+cells([g[k] for k in ('pool','shape','arch','node','samples','ttft_ms','decode_tps','output_tps','error')])+'</tr>' for g in groups)
    atomic('report.html','<!doctype html><meta charset="utf-8"><title>CPU pool comparison</title><h1>CPU pool comparison</h1><p>One warmed local GGML request per pool per round. Values are medians of passing samples.</p><p>Requested repeats: '+str(meta['config']['repeats'])+'; rounds with confirmed overlap: '+str(sum(bool(v) for v in overlap))+'</p><table><tr>'+''.join('<th>'+h+'</th>' for h in header)+'</tr>'+body+'</table>')
    b.write(dest/'rows.json', rows)


def describe(dest, meta, job):
    rows = json.loads((dest/'rows.json').read_text()) if (dest/'rows.json').is_file() else []
    if meta['config'].get('mode','ggml') == 'ggml':
        groups, overlap = summary(meta, rows)
    else:
        groups, overlap = pool_vendor.summary(meta['config'], rows), []
    stages=[json.loads(p.read_text()) for p in sorted(dest.glob('stage-*.json'))]
    if b.status(dest,job)=='Running':
        for stage in stages: stage['elapsed_s']=max(0,int(time.time()-stage['since']))
    return dict(meta, id=dest.name, rows=rows, groups=groups, overlap=overlap, state=b.status(dest,job),
                pool_stages=stages,
                progress=(job or {}).get('progress'), error=(job or {}).get('error'))


def run_rounds(peers, meta, rid, dest, jid, progress, stopped):
    pools = meta['config']['pools']
    rows = saved_samples(dest) if meta.get('resuming') else []
    completed={(r['pool'],r['repeat']) for r in rows}
    def row(key, rep, status, **details):
        c = pools[key]
        rows.append(dict(pool=c['pool'], shape=c['shape'], arch=c['arch'], worker=c['nodes'][0],
                         image=c['image'],repeat=rep,status=status,attempt=jid,backend='ggml',threads=c.get('threads'),
                         model_source='pvc' if c.get('shared_pvc') else 'image',shared_pvc=c.get('shared_pvc',''),
                         **{k:c.get('profile',{}).get(k) for k in ('model','model_revision','quantization')},**details))
    keys = [i for i,c in enumerate(pools) if any((c['pool'],r) not in completed for r in range(1,meta['config']['repeats']+1))]
    if not keys: return 'passed'
    with ThreadPoolExecutor(max_workers=len(keys)) as ex:
        try:
            if stopped(): return 'cancelled'
            progress('Loading models and warming all pools', 0)
            ready, errors = wave(ex, keys, lambda k: peers[k].prepare())
            for k, result in ready.items(): b.write(dest/f'hardware-{k}.json', result)
            if errors or len({r.get('prompt_sha256') for r in ready.values()}) != 1:
                for k in keys:
                    row(k,0,'failed' if k in errors else 'not started',
                        error=errors.get(k, 'The comparison could not start on every selected pool.'))
                persist(dest,meta,rows)
                for k in errors: b.write(dest/f'failure-{k}.json',peers[k].diagnostics())
                raise ValueError('Warm-up did not pass in all pools: '+('; '.join(pools[k]['pool']+': '+v for k,v in errors.items()) or 'Prompt mismatch'))
            active = list(keys)
            for rep in range(1,meta['config']['repeats']+1):
                if stopped(): return 'cancelled'
                progress('Measuring round '+str(rep), len(rows))
                pending=[k for k in active if (pools[k]['pool'],rep) not in completed]
                good, bad = wave(ex,pending,lambda k: peers[k].measure(rep))
                for k in pending:
                    if k in bad:
                        row(k,rep,'failed',error=bad[k])
                        b.write(dest/f'failure-{k}.json',peers[k].diagnostics())
                    else:
                        observed=good[k]
                        previous=[r for r in rows if r['pool']==pools[k]['pool'] and r['status']=='passed']
                        if any(r.get(m) and r[m]!=observed.get(m) for r in previous for m in ('cpu_ids','prompt_sha256')):
                            bad[k]='CPU placement or prompt differs from an earlier sample.'
                            row(k,rep,'failed',error=bad[k])
                        else: row(k,rep,'passed',**observed)
                persist(dest,meta,rows)
                active = [k for k in active if k not in bad]
                if not active: break
            passed = sum(r['status']=='passed' for r in rows)
            if not passed: raise ValueError('All pools failed. Review the per-pool errors.')
            return 'passed' if passed == meta['total'] else 'partial'
        finally:
            _, errors = wave(ex, keys, lambda k: peers[k].cleanup())
            if errors: raise ValueError('Benchmark pod cleanup incomplete: '+'; '.join(errors.values()))


def saved_samples(dest):
    path=dest/'rows.json'
    rows=json.loads(path.read_text()) if path.exists() else []
    # Per-trial checkpoints also cover a worker-process restart before the wave finished.
    passed={(r['pool'],r.get('backend'),r['repeat']):r for r in rows if r['status']=='passed'}
    for path in sorted(dest.glob('pool-*/sample-*.json')):
        r=json.loads(path.read_text())
        passed.setdefault((r['pool'],r['backend'],r['repeat']),r)
    return list(passed.values())


def execute(provider, meta, rid, jid):
    dest=b.folder(rid)
    pools=meta['config']['pools']
    if provider.s.mode != 'live' or any(c['cluster_id']!=provider.s.cluster_id or c['namespace']!=provider.s.workload_namespace for c in pools):
        raise ValueError('The cluster or workload namespace changed.')
    with (dest/'run.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        attempted=(dest/'attempted').exists()
        if attempted:
            inference.runner.delete_owned(b.engine.kube,provider.s.workload_namespace,'pods','oke-hpc-benchmark='+rid)
        form=Form(**meta['form'])
        saved=saved_samples(dest) if attempted else []
        paired=meta['config'].get('mode','ggml')!='ggml'
        wanted=form.repeats*(2 if paired else 1)
        active=[i for i,c in enumerate(pools) if sum(r['pool']==c['pool'] for r in saved)<wanted]
        def validate(indices):
            if not indices: return {}
            snapshot=b.catalog(provider,own_run=rid) if form.shared_pvc else b.catalog(provider)
            errors={}
            for i in indices:
                try:
                    if worker_config(provider,form,form.selections[i],snapshot)!=pools[i]:
                        raise ValueError('The reviewed worker, recipe, storage or image changed. Start a new comparison.')
                except ValueError as exc:
                    errors[i]=sanitize_output(str(exc),max_bytes=1800)[0]
            return errors
        if not attempted and preview(provider,form)['review']!=meta['review']:
            raise ValueError('A worker or image changed. Review a new comparison.')
        if attempted:
            errors=validate(active)
            if errors: raise ValueError(' '.join(errors.values()))
            if form.check_storage or form.shared_pvc:
                for i in active: pool_storage.review(provider,pools[i],form.image_budget_gib)
        meta=dict(meta,resuming=attempted,attempt=jid)
        (dest/'attempted').touch()
        def progress(label,n): db.progress(jid,label,n,meta['total'],'Comparing CPU pools')
        def stopped(): return (dest/('stop-'+jid)).exists()
        if paired:
            result=pool_vendor.run(meta,rid,dest,progress,stopped,validate,wave)
        else:
            if not attempted: persist(dest,meta,[])
            peers=[Peer(c,rid,i) for i,c in enumerate(pools)]
            for i,peer in enumerate(peers):
                peer.stage = stage_reporter(dest,i,pools[i]['pool'])
            result=run_rounds(peers,meta,rid,dest,jid,progress,stopped)
        return {'status':result,'benchmark_id':rid}


def stage_reporter(dest,i,pool):
    last=None
    def report(message):
        nonlocal last
        if message!=last:
            b.write(dest/f'stage-{i}.json',dict(pool=pool,stage=message,since=time.time()))
            last=message
    return report
