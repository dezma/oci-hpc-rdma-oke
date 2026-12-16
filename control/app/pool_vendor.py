"""Measure a baseline and a vendor build on the same worker in each pool."""
import csv
import html
import io
import json
import statistics
import uuid
from concurrent.futures import ThreadPoolExecutor

from . import benchmarks as b, inference
from .diagnostics import sanitize_output

METRICS = ('prefill_tps', 'decode_tps', 'ttft_ms', 'output_tps')
FIELDS = ('pool', 'shape', 'arch', 'worker', 'vendor', 'backend', 'repeat', 'status', 'image',
          'model_image', 'model', 'model_revision', 'quantization', 'threads', 'numa', 'cpu_ids',
          'prompt_tokens', 'output_tokens_per_request', *METRICS, 'requests_per_s', 'llama_commit',
          'prompt_sha256', 'output_sha256', 'backend_evidence', 'attempt', 'model_source', 'shared_pvc', 'claim_uid', 'staging_s', 'preparation_s', 'error')
GAIN = {k: ('ttft_reduction_pct' if k == 'ttft_ms' else k + '_gain_pct') for k in METRICS}


def summary(config, rows):
    groups = []
    for pool in config['pools']:
        mine = [r for r in rows if r['pool'] == pool['pool']]
        group = dict(pool=pool['pool'], shape=pool['shape'], arch=pool['arch'], node=pool['nodes'][0],
                     vendor=pool['vendor'], quantization=pool['profile']['quantization'],
                     error=next((r['error'] for r in reversed(mine) if r.get('error')), ''))
        for key, backend in [('baseline', 'ggml'), ('optimized', pool['vendor'])]:
            passed = [r for r in mine if r['backend'] == backend and r['status'] == 'passed']
            group[key+'_range'] = {metric: [min(r[metric] for r in passed), max(r[metric] for r in passed)] if passed else [] for metric in METRICS}
            group[key+'_samples'] = len(passed)
            group[key] = {metric: statistics.median(r[metric] for r in passed) if passed else None
                          for metric in METRICS}
        complete = group['baseline_samples'] == group['optimized_samples'] == config['repeats']
        workloads={(r.get('model_revision'),r.get('quantization'),r.get('prompt_sha256'),r.get('cpu_ids'),
                    r.get('prompt_tokens'),r.get('output_tokens_per_request')) for r in mine if r.get('status')=='passed'}
        complete=complete and len(workloads)==1
        group['change_pct'] = {}
        for metric in METRICS:
            change = None
            if complete:
                ratio = group['optimized'][metric] / group['baseline'][metric]
                change = 100 * (1 - ratio if metric == 'ttft_ms' else ratio - 1)
            group['change_pct'][metric] = change
        groups.append(group)
    signatures = {(r.get('model_revision'),r.get('quantization'),r.get('prompt_sha256'),r.get('threads'),
                   r.get('prompt_tokens'),r.get('output_tokens_per_request')) for r in rows if r.get('status')=='passed'}
    comparable = len(signatures)==1 and all(next(iter(signatures))) and len({g['quantization'] for g in groups})==1
    for g in groups:
        g['rankable'] = comparable and g['baseline_samples']==config['repeats']
    return groups


def persist(dest, config, rows):
    groups = summary(config, rows)
    gains = {g['pool']: {GAIN[k]: v for k, v in g['change_pct'].items()} for g in groups}
    buf = io.StringIO()
    writer = csv.DictWriter(buf, (*FIELDS, *GAIN.values()), extrasaction='ignore')
    writer.writeheader()
    writer.writerows(row | gains[row['pool']] for row in rows)
    table = []
    for group in groups:
        for metric in METRICS:
            values = (group['pool'], group['shape'], group['vendor'], group['quantization'], metric,
                      group['baseline'][metric], group['optimized'][metric], group['change_pct'][metric],
                      f"{group['baseline_samples']}/{group['optimized_samples']}", group['error'])
            table.append('<tr>' + ''.join('<td>' + html.escape('—' if v is None else
                         format(v,'.3f') if isinstance(v,float) else str(v)) + '</td>' for v in values) + '</tr>')
    headings = ('Pool','Shape','Vendor engine','Quantization','Metric','GGML median','Vendor median',
                'Improvement (%)','Samples (GGML/vendor)','Error')
    notes = ''
    if len({g['quantization'] for g in groups}) > 1:
        notes += '<p>Model quantizations differ. Compare absolute rates within each quantization.</p>'
    if any(g['vendor']=='openvino' for g in groups):
        notes += '<p>Intel OpenVINO measures the pinned CPU image. oneDNN dense execution is unconfirmed.</p>'
    report = ('<!doctype html><meta charset="utf-8"><title>Vendor improvement</title><h1>Vendor improvement by pool</h1>'
              '<p>Positive values indicate higher throughput or lower first-token latency. '
              'Percentages require every planned repeat on both engines.</p>' + notes + '<table><tr>' +
              ''.join('<th>'+h+'</th>' for h in headings) + '</tr>' + ''.join(table) + '</table>')
    for name, data in [('runs.csv',buf.getvalue()), ('report.html',report)]:
        tmp = dest/(name+'.tmp')
        tmp.write_text(data)
        tmp.replace(dest/name)
    b.write(dest/'rows.json', rows)


def run(meta, rid, dest, progress, stopped, validate, wave):
    config = meta['config']
    pools = config['pools']
    active = list(range(len(pools)))
    plans = [list(inference.runner.schedule(c)) for c in pools]
    from .pool_comparison import saved_samples, stage_reporter
    from .pool_session import Session
    rows=saved_samples(dest) if meta.get('resuming') else []
    done={(r['pool'],r['backend'],r['repeat']) for r in rows}
    persist(dest,config,rows)
    stages=[stage_reporter(dest,i,c['pool']) for i,c in enumerate(pools)]
    sessions={}
    for i in active: (dest/f'pool-{i}').mkdir(exist_ok=True)
    try:
        with ThreadPoolExecutor(max_workers=len(active)) as executor:
            for leg in range(2*config['repeats']):
                if stopped(): return 'cancelled'
                pending=[i for i in active if (pools[i]['pool'],plans[i][leg]['backend'],plans[i][leg]['repeat']) not in done]
                if not pending: continue
                progress(f"Round {leg//2+1} of {config['repeats']} · engine {leg%2+1} of 2",len(rows))
                errors=validate(pending)
                def sample(i):
                    c=pools[i]
                    trial=plans[i][leg]
                    root=dest/f'pool-{i}'
                    folder=root/trial['diagnostics']
                    if folder.exists():
                        previous=root/('prior-'+uuid.uuid4().hex+'-'+folder.name)
                        folder.rename(previous)
                    if i not in sessions: stages[i](f"Pulling images · {trial['backend']} · round {trial['repeat']}/{config['repeats']}")
                    if c.get('shared_pvc'):
                        if i not in sessions: sessions[i]=Session(c,rid,i,stages[i])
                        try: values=sessions[i].sample(trial,folder)
                        except Exception:
                            sessions[i].diagnostics(folder)
                            raise
                    else:
                        values=inference.runner.trial(b.engine.kube,b.engine.objects,dict(c,_stage=stages[i]),trial,folder,rid)
                    data=record(i,trial) | dict(status='passed',**values)
                    for old in rows:
                        if old['pool']==c['pool'] and old['status']=='passed' and any(old.get(k)!=data.get(k) for k in ('cpu_ids','numa','prompt_sha256')):
                            raise ValueError('CPU placement or prompt changed since the previous trial.')
                    b.write(root/f"sample-{leg}.json",data)
                    return data
                def record(i,trial):
                    c=pools[i]
                    return dict(trial,pool=c['pool'],shape=c['shape'],arch=c['arch'],worker=trial['selected'],
                                vendor=c['vendor'],threads=c['threads'],model_image='' if c.get('shared_pvc') else c['image'],
                                model_source='pvc' if c.get('shared_pvc') else 'image',shared_pvc=c.get('shared_pvc',''),
                                claim_uid=c.get('storage_identity',{}).get('uid',''),attempt=meta.get('attempt',''),
                                **{k:c['profile'][k] for k in ('model','model_revision','quantization')})
                results,failed=wave(executor,[i for i in pending if i not in errors],sample)
                errors.update(failed)
                for i in pending:
                    trial=plans[i][leg]
                    folder=dest/f'pool-{i}'/trial['diagnostics']
                    if (folder/'hardware.json').exists(): b.write(dest/f'hardware-{i}.json',json.loads((folder/'hardware.json').read_text()))
                    if i in errors:
                        data=record(i,trial)|dict(status='failed',error=errors[i])
                        details={'trial':trial['diagnostics'],'error':errors[i]}
                        for name in ('placement.txt','describe.txt','weights.log','solver.log'):
                            if (folder/name).is_file(): details[name]=sanitize_output((folder/name).read_text(),max_bytes=3000)[0]
                        b.write(dest/f'failure-{i}.json',details)
                        stages[i]('Failed · '+errors[i])
                    else:
                        data=results[i]
                        (dest/f'failure-{i}.json').unlink(missing_ok=True)
                        stages[i](f"Completed {trial['backend']} · round {trial['repeat']}/{config['repeats']}")
                    rows.append(data)
                persist(dest,config,rows)
                active=[i for i in active if i not in errors]
        passed=sum(r['status']=='passed' for r in rows)
        if not passed: raise ValueError('Every selected pool failed. Open worker details for the first failing trial.')
        return 'passed' if passed==meta['total'] else 'partial'
    finally:
        cleanup=[]
        for i,session in sessions.items():
            try: session.close()
            except Exception as exc: cleanup.append(pools[i]['pool']+' '+str(exc))
        if cleanup: raise ValueError('Staging pod cleanup incomplete: '+'; '.join(cleanup))
