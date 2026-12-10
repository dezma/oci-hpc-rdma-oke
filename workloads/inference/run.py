"""Operator-side inference trials. The CLI and web UI submit to the same durable queue."""
import csv
import html
import hashlib
import importlib.util
import ipaddress
import json
import math
import re
import statistics
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

HERE=Path(__file__).resolve().parent
PROFILE=json.loads((HERE/'profile.json').read_text())
_spec=importlib.util.spec_from_file_location('paired_trials', HERE/'paired.py')
paired=importlib.util.module_from_spec(_spec);_spec.loader.exec_module(paired)
APP='/opt/oke-inference'
FIELDS=('diagnostics','mode','nodes','selected','backend','transport','repeat','prefill_tps','decode_tps','ttft_ms',
        'requests_per_s','output_tps','prompt_tokens','output_tokens_per_request','status')

def schedule(c):
    n=len(c['nodes'])
    sizes=sorted({1,n,*[s for s in (2,4) if s<=n]})
    for size in sizes:
        for rep in range(1,c['repeats']+1):
            goal=c['goal']
            variants=([('ggml','local'),(c['vendor'] if goal=='paired' else 'mkl','local')] if goal in ('kernels','paired') else
                      ([('ggml','tcp')] if c.get('standard_only') else [('ggml','rdma'),('ggml','tcp')]) if goal=='shard' and size>1 else
                      [(c['backend'],'independent' if size>1 else 'local')])
            for backend,path in (variants if rep%2 else reversed(variants)):
                label=f'{goal}-{size}-{backend}-{path}-{rep}'
                row = {'diagnostics':label,'mode':goal,'nodes':size,'selected':' '.join(c['nodes'][:size]),
                       'backend':backend,'transport':path,'repeat':rep}
                if goal=='paired':
                    row['image']=c['optimized_image'] if backend in paired.EXTERNAL_SERVERS else c['image']
                    if backend in paired.EXTERNAL_SERVERS:row['llama_commit']=''
                yield row

def lane_proof(lines,transport,device):
    target=r'rc(?:_mlx5|_verbs)?' if transport=='rdma' else 'tcp'
    good=re.compile(r'\b'+target+'/'+re.escape(device)+r'(?=[\s,)]|$)')
    # UCX 1.13 endpoints have no inter-node label. Accept network-only tag lanes,
    # with worker placement, forced TLS/device, and nonzero timed remote graph traffic.
    matches=[]
    for line in lines:
        if ('inter-node cfg#' not in line and not re.search(r'\bep_cfg\[\d+\]:',line)): continue
        lanes=re.search(r'\btag\(([^)]*)\)',line)
        if not lanes:continue
        networks=re.findall(r'\b(?:rc(?:_mlx5|_verbs)?|tcp|ud(?:_mlx5|_verbs)?|dc(?:_mlx5|_verbs)?)/[^ ,)]+',lanes[1])
        if networks and not all(good.fullmatch(net) for net in networks):raise ValueError('Unexpected UCX network lane on '+device)
        if networks:matches.append(lanes[0])
    if not matches:raise ValueError('No confirmed '+transport+' UCX data lane on '+device)
    return sorted(set(matches))

def measured(data,row,nodes,c):
    workers=data['workers']
    if [(w['rank'],w['node']) for w in workers]!=list(enumerate(nodes)):raise ValueError('MPI rank placement differs from selected workers')
    sharded=row['transport'] in ('rdma','tcp')
    if sharded:
        for w in workers[1:]:
            if not w['remote_graph'] or not all(w['traffic'].get('0',{}).get(d,0)>0 for d in ('tx','rx')):
                raise ValueError(w['node']+': remote CPU graph or measured tensor traffic missing')
        if any(not all(workers[0]['traffic'].get(str(i),{}).get(k,0)>0 for k in ('rx','tx')) for i in range(1,len(nodes))):
            raise ValueError('Missing measured traffic at coordinator')
    samples=[w['metrics'] for w in workers if w['metrics']]
    if len(samples)!=(1 if sharded else len(nodes)):raise ValueError('Incomplete inference response count')
    if (len({s['prompt_tokens'] for s in samples})!=1 or not all(s['prompt_tokens']>0 and s['output_tokens']==c['tokens'] for s in samples)):
        raise ValueError('Workers did not process the same prompt and generation length')
    for v in [data['batch_seconds']]+[s[k] for s in samples for k in ('prefill_tps','decode_tps','ttft_ms')]:
        if not math.isfinite(v) or v<=0:raise ValueError('Invalid inference timing')
    return {k:statistics.median(s[k] for s in samples) for k in ('prefill_tps','decode_tps','ttft_ms')}|{
        'requests_per_s':len(samples)/data['batch_seconds'],'output_tps':len(samples)*c['tokens']/data['batch_seconds'],
        'output_tokens_per_request':c['tokens'],'prompt_tokens':samples[0]['prompt_tokens']}

def delete_owned(kube, ns, kind, selector):
    try:
        kube(ns,'delete',kind,'-l',selector,'--ignore-not-found','--wait=true','--timeout=90s')
    except (RuntimeError, TimeoutError, subprocess.TimeoutExpired):
        if json.loads(kube(ns,'get',kind,'-l',selector,'-o','json',timeout=20))['items']:
            raise


def wait_ready(kube,ns,uid,names,stage=None):
    deadline=time.monotonic()+600; reason='waiting for worker pods'
    next_events=time.monotonic()+25
    while time.monotonic()<deadline:
        items=json.loads(kube(ns,'get','pods','-l','experiment='+uid,'-o','json'))['items']
        ready=set()
        for p in items:
            name=p['metadata']['name'];status=p.get('status',{})
            if status.get('reason')=='Evicted':raise ValueError(name+' evicted: '+status.get('message',''))
            init=status.get('initContainerStatuses',[])
            if stage and any(c.get('name')=='weights' and 'running' in c.get('state',{}) for c in init):
                stage('Staging and verifying model shards')
            for c in init+status.get('containerStatuses',[]):
                stopped=c.get('state',{}).get('terminated')
                if stopped:
                    if c in init and stopped['exitCode']==0:continue
                    raise ValueError(f"{name}: {c['name']} exited before readiness (code {stopped['exitCode']}, {stopped.get('reason','unknown')}). "+stopped.get('message','')[-500:])
                w=c.get('state',{}).get('waiting',{})
                message=(w.get('message') or '').lower()
                if c.get('name') == 'weights' and w.get('reason') in {'CreateContainerConfigError','CreateContainerError','RunContainerError'}:
                    raise ValueError(f"{name}: model staging could not start. Check the model directory, PVC mount and its permissions. " + w.get('message', ''))
                if w.get('reason') in {'ErrImagePull','ImagePullBackOff'}:
                    if 'no space left on device' in message or 'disk quota exceeded' in message:
                        worker=p.get('spec',{}).get('nodeName') or 'the selected worker'
                        raise ValueError(f"{name}: image pull failed on {worker}: {w['message']}. Check free bytes, inodes and quotas on the CRI-O filesystem.")
                    if 'anonymous' in message:
                        raise ValueError(f'{name}: {w["reason"]}: registry rejected an anonymous pull. Check the pod imagePullSecrets in {ns} and that its registry host matches the image.')
                    if 'unauthorized' in message or 'unable to retrieve auth token' in message or 'authentication required' in message:
                        raise ValueError(f'{name}: {w["reason"]}: registry authorization failed. Verify the OCIR username/domain, its auth token and read access to this exact image. Refresh the pull secret in {ns}, then start one trial.')
                if w.get('reason') in {'ImageInspectError','ImagePullBackOff','ErrImagePull','InvalidImageName','CreateContainerConfigError','RunContainerError','CrashLoopBackOff'}:
                    raise ValueError(name+': '+w['reason']+' '+(w.get('message') or '')+'. Check the inference digest and the workload namespace pull secret.')
            if status.get('phase') in ('Failed','Succeeded'):raise ValueError(name+' stopped before inference began: '+str(status.get('message','')))
            for condition in status.get('conditions',[]):
                if condition['type']=='Ready' and condition['status']=='True':ready.add(name)
                if condition['type']=='PodScheduled' and condition['status']=='False':reason=condition.get('message','unschedulable')
        if ready==set(names):return
        if stage and time.monotonic()>=next_events:
            next_events=time.monotonic()+30
            for name in set(names)-ready:
                try:
                    events=json.loads(kube(ns,'get','events','--field-selector','involvedObject.kind=Pod,involvedObject.name='+name,'-o','json',timeout=8)).get('items',[])
                except (RuntimeError,ValueError,subprocess.TimeoutExpired):
                    continue
                if events:
                    event=max(events,key=lambda e:e.get('lastTimestamp') or e.get('eventTime') or e.get('metadata',{}).get('creationTimestamp',''))
                    if event.get('reason') in ('FailedMount','FailedScheduling','Pulling'):
                        reason=event.get('message') or event['reason']
                        stage(event['reason']+' · '+reason[:200])
        time.sleep(3)
    raise ValueError('Worker pods did not become Ready in 10 minutes: '+reason)

def trial(kube,objects,c,row,dest,run_id):
    uid='hpc-i-'+uuid.uuid4().hex[:12]; ns=c['namespace']; nodes=row['selected'].split()
    rdma=row['transport']=='rdma'; multi=len(nodes)>1
    vendor_client=c.get('goal')=='paired' and (c['vendor'] in ('ampere','zendnn') or c.get('pool_pair',False))
    a=SimpleNamespace(**{**c,'ranks':c['threads'],'run_id':run_id})
    manifests=list(objects(a,uid,nodes,'rdma' if rdma else 'local'))
    pods=[m for m in manifests if m['kind']=='Pod']
    for p in pods:
        spec=p['spec']; box=spec['containers'][0]
        spec['activeDeadlineSeconds']=2700
        box['command']=['/bin/bash',APP+'/ssh-worker.sh'] if multi else ['sleep','infinity']
        if not multi:
            box.pop('readinessProbe',None)
            box['securityContext']={'runAsUser':65532,'runAsNonRoot':True,'allowPrivilegeEscalation':False,
                                    'capabilities':{'drop':['ALL']}}
        box['imagePullPolicy']='IfNotPresent'
        box['resources']['requests']['memory']='12Gi'; box['resources']['limits']['memory']='12Gi'
        if vendor_client:paired.setup_pod(spec,c,row)
        if c.get('shared_pvc'): paired.shared_weights(p,c)
    names=[p['metadata']['name'] for p in pods]
    dest.mkdir(); (dest/'manifests.json').write_text(json.dumps(manifests,indent=2))
    def exe(p,*args,data=None,timeout=120):
        return kube(ns,'exec',*(['-i'] if data is not None else []),p,'--',*args,data=data,timeout=timeout)
    try:
        for obj in manifests:kube(ns,'create','-f','-',data=json.dumps(obj))
        if c.get('_stage'):
            wait_ready(kube,ns,uid,names,c['_stage'])
            c['_stage'](f"Loading model · {row['backend']} · round {row['repeat']}/{c['repeats']}")
        else: wait_ready(kube,ns,uid,names)
        hosts=[]; checks={}
        expected={w['name']:w for w in c['workers']}
        for name,node in zip(names,nodes):
            identity=json.loads(kube(ns,'get','node',node,'-o','json'))
            if (identity['metadata']['uid'],identity['status']['nodeInfo']['bootID'])!=(expected[node]['uid'],expected[node]['boot_id']):
                raise ValueError(node+': identity changed after review')
            item=json.loads(kube(ns,'get','pod',name,'-o','json'))
            if item['spec']['nodeName']!=node:raise ValueError('Pod bound to unexpected worker')
            hosts.append(str(ipaddress.IPv4Address(item['status']['podIP'])))
            if vendor_client:
                checks[node]={'node_uid':identity['metadata']['uid'],'boot_id':identity['status']['nodeInfo']['bootID'],
                              'images':{s['name']:s.get('imageID','') for s in item['status']['containerStatuses']}}
                continue
            try:
                checks[node]=json.loads(exe(name,'python3',APP+'/agent.py','info',str(c['threads']),timeout=240))
            except (ValueError,RuntimeError) as exc:
                raise ValueError(f'{node}: inference image preflight failed on {c.get("arch") or "selected architecture"}. Use the inference digest, not the science image. {str(exc)[-650:]}') from exc
            available=checks[node].get('backends', ['ggml','mkl'])
            if row['backend'] not in available: raise ValueError(node+': image lacks '+row['backend']+'; publish the correct image for this CPU.')
            checks[node]['image_id']=item['status']['containerStatuses'][0].get('imageID','')
            if checks[node].get('code_sha256')!={f:hashlib.sha256((HERE/f).read_bytes()).hexdigest() for f in ('agent.py','relay.py')}:
                raise ValueError('Inference image scripts differ from this operator. Build from the current inference recipe.')
            if checks[node]['profile']!=PROFILE:raise ValueError('Image does not match the release model, engine or CPU build profile')
        (dest/'hardware.json').write_text(json.dumps(checks,indent=2)); lead=names[0]
        cmd=['python3',APP+'/agent.py','trial',row['mode'] if multi else 'kernels',row['backend'],str(c['threads']),str(c['tokens'])]
        if multi:
            exe(lead,'ssh-keygen','-q','-t','ed25519','-N','','-f','/root/.ssh/id_ed25519')
            pub=exe(lead,'cat','/root/.ssh/id_ed25519.pub'); known=[]
            for p,ip in zip(names,hosts):
                exe(p,'sh','-c','umask 077; cat > /run/bench/authorized_keys',data=pub)
                known.append(f'[{ip}]:2222 '+exe(p,'cat','/run/bench/host.pub').strip())
            exe(lead,'tee','/root/.ssh/known_hosts',data='\n'.join(known)+'\n')
            exe(lead,'tee','/run/bench/hosts',data=''.join(f'{ip} slots=1\n' for ip in hosts))
            if c.get('_probe'): c['_probe'](exe,lead,names,hosts,nodes)
            device=c['rdma_device'] if rdma else 'eth0'
            mpi=['mpirun','--allow-run-as-root','-np',str(len(nodes)),'--hostfile','/run/bench/hosts','--map-by','ppr:1:node','--bind-to','none',
                 '--mca','plm_rsh_agent','ssh -p 2222 -o BatchMode=yes -o StrictHostKeyChecking=yes','--mca','plm_rsh_no_tree_spawn','1',
                 '--mca','pml','ucx','-x','UCX_TLS='+('rc,self,sm' if rdma else 'tcp,self,sm'),'-x','UCX_NET_DEVICES='+device,
                 '-x','UCX_IB_TRAFFIC_CLASS=24','-x','UCX_LOG_LEVEL=info','-x','UCX_LOG_FILE=/tmp/infer-ucx-%p.log']
            if not rdma:mpi+=['--mca','pml_ucx_tls','any','--mca','pml_ucx_devices','any']
            cmd=mpi+cmd
        if vendor_client:
            data=paired.measure(kube,ns,lead,c,row)
        else:
            log=exe(lead,'timeout','780',*cmd,timeout=810)
            (dest/'solver.log').write_text(log)
            lines=[v.split('=',1)[1] for v in log.splitlines() if v.startswith('OKE_INFERENCE_RESULT=')]
            if len(lines)!=1:raise ValueError('Inference runner did not return exactly one measurement')
            data=json.loads(lines[0])
            if any(h['prompt_sha256']!=data['prompt_sha256'] for h in checks.values()):raise ValueError('Prompt differs from preflight')
        if row['transport'] in ('tcp','rdma'):
            data['lanes']={}
            for p,node in zip(names,nodes):
                log=exe(p,'sh','-c',"grep -hE 'inter-node cfg#|ep_cfg\\[' /tmp/infer-ucx-*.log | tail -60")
                data['lanes'][node]=lane_proof(log.splitlines(),row['transport'],device)
        values=measured(data,row,nodes,c)
        (dest/'metrics.json').write_text(json.dumps(data,indent=2))
        # Compare the actual timed CPU masks, not just requested thread counts.
        masks={w['node']:{k:w['hardware'][k] for k in ('cpu','numa','cpus')} for w in data['workers']}
        ref=dest.parent/'cpu-placement.json'
        previous=json.loads(ref.read_text()) if ref.is_file() else {}
        if any(node in previous and previous[node]!=mask for node,mask in masks.items()):
            raise ValueError('CPU placement changed between trials. Start a new comparison on idle workers.')
        tmp=ref.with_suffix('.tmp');tmp.write_text(json.dumps(previous|masks));tmp.replace(ref)
        if c.get('goal')=='paired':
            metrics=data['workers'][0]['metrics']
            if metrics['prompt_tokens']!=415:
                raise ValueError('Prompt token count differs from the paired workload.')
            values.update(numa=masks[nodes[0]]['numa'],cpu_ids=','.join(map(str,masks[nodes[0]]['cpus'])),
                          prompt_sha256=data['prompt_sha256'],output_sha256=metrics['output_sha256'],
                          llama_commit=data.get('llama_commit',c['profile']['llama_commit']),
                          backend_evidence=data.get('backend_evidence','oneMKL mapped' if row['backend']=='mkl' else 'GGML; oneMKL absent'),
                          zendnn_q8_prefill_verified=(row['backend']=='zendnn') if c['vendor']=='zendnn' else '')
        return values
    except Exception as exc:
        (dest/'error.txt').write_text(str(exc)[-48000:])
        for name,args in [('placement',['get',('pods,resourceclaims' if rdma else 'pods'),'-l','experiment='+uid,'-o','wide']),('describe',['describe','pods','-l','experiment='+uid])]:
            try:(dest/(name+'.txt')).write_text(kube(ns,*args)[-48000:])
            except Exception:pass
        for pod in names:
            if c.get('vendor') in paired.EXTERNAL_SERVERS or c.get('shared_pvc'):
                log_name = 'weights.log' if len(names)==1 else pod+'-weights.log'
                try:(dest/log_name).write_text(kube(ns,'logs',pod,'-c','weights','--tail=12',timeout=15)[-3000:])
                except Exception:pass
            if vendor_client:
                try:(dest/'solver.log').write_text(kube(ns,'logs',pod,'-c','worker','--tail=100')[-12000:])
                except Exception:pass
            try:(dest/(pod+'.log')).write_text(exe(pod,'sh','-c','tail -n 30 /tmp/oke-infer-server-*.log /tmp/infer-ucx-*.log 2>/dev/null || true')[-12000:])
            except Exception:pass
        raise
    finally:
        errs=[]
        for kind in (('pods','resourceclaims') if rdma else ('pods',)):
            try:delete_owned(kube,ns,kind,'experiment='+uid)
            except Exception as e:errs.append(str(e))
        if errs:raise ValueError('Inference cleanup incomplete; inspect trial resources: '+'; '.join(errs))

def groups(rows):
    series={}
    for row in rows:
        if row['status']=='passed':
            series.setdefault((row['nodes'],row['backend'],row['transport']),[]).append(row)
    return [dict(nodes=n,backend=b,transport=p,samples=len(rr),**{k:statistics.median(float(r[k]) for r in rr)
           for k in ['prefill_tps','decode_tps','ttft_ms','requests_per_s','output_tps']}) for (n,b,p),rr in series.items()]

def comparisons(groups_,config):
    complete={(int(g['nodes']),g['backend'],g['transport']):g for g in groups_ if g['samples']==config['repeats']}
    pairs=[]
    def ratio(caption,x,y,key):
        if x and y:pairs.append({'label':caption,'ratio':x[key]/y[key]})
    for (n,backend,path),g in complete.items():
        if path=='rdma':
            tcp=complete.get((n,backend,'tcp'))
            ratio(f'{n} workers: RDMA / TCP decode rate',g,tcp,'decode_tps')
            ratio(f'{n} workers: RDMA / TCP end-to-end output rate',g,tcp,'output_tps')
        if config['goal']=='paired' and backend==config['vendor']:
            plain=complete.get((1,'ggml','local'))
            name=paired.LABELS[backend]
            ratio(name+' / GGML prompt rate',g,plain,'prefill_tps')
            ratio(name+' / GGML decode rate',g,plain,'decode_tps')
            ratio('GGML / '+name+' first-token latency',plain,g,'ttft_ms')
            ratio(name+' / GGML output rate',g,plain,'output_tps')
        if config['goal']=='kernels' and backend=='mkl':
            plain=complete.get((1,'ggml','local'))
            ratio('oneMKL / GGML prompt rate',g,plain,'prefill_tps')
            ratio('oneMKL / GGML decode rate',g,plain,'decode_tps')
        if config['goal']=='replicas' and n>1:
            ratio(f'{n} replicas / one worker: total output rate',g,complete.get((1,backend,'local')),'output_tps')
    return pairs

def save(dest,rows,config):
    # JSON is the durable record. CSV and HTML can be regenerated after a restart.
    def replace(name,body):
        tmp=dest/(name+'.tmp');tmp.write_text(body);tmp.replace(dest/name)
    import io
    profile = config.get('profile') or PROFILE
    context = {key: config.get(key, '') for key in ('pool', 'shape', 'arch', 'network', 'threads', 'image')}
    if config.get('shared_pvc'): context['shared_pvc'] = config['shared_pvc']
    context.update({key: profile.get(key, '') for key in ('model', 'model_revision', 'quantization', 'llama_commit')})
    buf = io.StringIO()
    writer = csv.DictWriter(buf, [*FIELDS, *context, *(paired.CSV_FIELDS if config['goal']=='paired' else ())])
    writer.writeheader()
    writer.writerows({**context, **row} for row in rows)
    replace('rows.json',json.dumps(rows,allow_nan=False));replace('runs.csv',buf.getvalue())
    title='CPU inference · Qwen2.5 7B '+html.escape(profile['quantization'])
    def table(fields,data):
        cell=lambda t,x:'<'+t+'>'+html.escape(str(round(x,3) if isinstance(x,float) else x))+'</'+t+'>'
        return '<table><tr>'+''.join(cell('th',k) for k in fields)+'</tr>'+''.join('<tr>'+''.join(cell('td',r.get(k,'')) for k in fields)+'</tr>' for r in data)+'</table>'
    totals=groups(rows)
    replace('report.html','<!doctype html><meta charset=utf-8><title>'+title+'</title><style>body{font:16px system-ui;margin:2rem}th,td{padding:.5rem;border-bottom:1px solid #ccc}</style><h1>'+title+'</h1><p>Warm requests. Per-request rates in tokens/s; first token in milliseconds. Output throughput includes prompt processing. Replicas serve separate requests; a sharded model serves one.</p><h2>Median of passing trials</h2>'+table(list(totals[0]) if totals else [],totals)+'<h2>Completed comparisons</h2>'+table(['label','ratio'],comparisons(totals,config))+'<h2>All attempts</h2>'+table(FIELDS,rows))

def experiment(engine,c,dest,run_id,progress,cancelled,recheck):
    path=dest/'rows.json'; rows=json.loads(path.read_text()) if path.exists() else []
    # Rebuild derived exports even if interrupted between atomic replacements.
    if rows:save(dest,rows,c)
    plan=list(schedule(c))
    for r in plan:
        label=r['diagnostics']
        if any(x['diagnostics']==label and x['status']=='passed' for x in rows):continue
        if cancelled():return 'cancelled'
        recheck();progress(label,sum(x['status']=='passed' for x in rows),len(plan))
        d=dest/label
        if d.exists():d.rename(dest/(label+'-attempt-'+uuid.uuid4().hex[:8]))
        rows=[x for x in rows if x['diagnostics']!=label]
        r['status']='failed'
        try:r.update(trial(engine.kube,engine.objects,{**c,'_probe':getattr(engine,'probe_peers',None)},r,d,run_id));r['status']='passed'
        finally:rows.append(r);save(dest,rows,c)
    return 'passed'
