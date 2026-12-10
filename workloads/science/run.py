"""Run selected-worker CPU application experiments from the operator VM."""
import argparse
import collections
import csv
import hashlib
import html
import ipaddress
import json
import math
from contextvars import ContextVar
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time
import uuid


KUBECONFIG = ContextVar("benchmark_kubeconfig",default=None)


def kube(ns, *args, data=None, timeout=120):
    cmd = ['kubectl', *(['--kubeconfig',KUBECONFIG.get()] if KUBECONFIG.get() else []), '-n', ns, *args]
    p = subprocess.run(cmd, input=data, text=True, stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f'kubectl {args[0]} failed:\n{p.stdout}')
    return p.stdout


def objects(args, uid, nodes, transport):
    for i, node in enumerate(nodes):
        name = f'{uid}-{i}'
        meta = {'name': name, 'namespace': args.namespace, 'labels': {'experiment': uid}}
        if getattr(args, 'run_id', ''):
            meta['labels']['oke-hpc-benchmark'] = args.run_id
        is_rdma = transport == 'rdma'
        if is_rdma:
            if getattr(args,'standard_only',False) or getattr(args,'network','rdma')=='standard':
                raise ValueError('RDMA requires a verified RDMA pool.')
            selector = 'device.driver == "dra.net" && has(device.attributes["dra.net"].ifName) && device.attributes["dra.net"].ifName == '+json.dumps(args.pf)+' && device.attributes["dra.net"].rdma == true && has(device.attributes["dra.net"].ipv4) && device.attributes["dra.net"].ipv4.matches("^10[.]2(2[4-9]|3[0-9])[.]")'
            yield {'apiVersion':'resource.k8s.io/v1','kind':'ResourceClaim','metadata':meta,
                   'spec':{'devices':{'requests':[{'name':'rdma','exactly':{'deviceClassName':'dra.net','selectors':[{'cel':{'expression':selector}}]}}]}}}
        resources = {'requests':{'cpu':str(args.ranks),'memory':'1Gi'}, 'limits':{'cpu':str(args.ranks),'memory':'4Gi'}}
        container = {'name':'worker','image':args.image, 'command':['/opt/science/worker.sh'],
                     'resources':resources,'securityContext':{'runAsUser':0,'allowPrivilegeEscalation':False,
                     'capabilities':{'drop':['ALL'],'add':['IPC_LOCK','SETUID','SETGID','SYS_CHROOT','CHOWN','DAC_OVERRIDE','FOWNER','KILL']}},
                     'env':[{'name':'BENCH_NODE','valueFrom':{'fieldRef':{'fieldPath':'spec.nodeName'}}}],
                     'readinessProbe':{'tcpSocket':{'port':2222},'periodSeconds':2}}
        spec = {'containers':[container],'restartPolicy':'Never','activeDeadlineSeconds':3600,
                'automountServiceAccountToken':False,'imagePullSecrets':([{'name':getattr(args,'pull_secret','ocir-pull')}] if getattr(args,'pull_secret','ocir-pull') else []),
                'nodeSelector':getattr(args,'node_selector',{'oci-rdma':'true','oke-rdma-mode':'dranet'}),
                'affinity':{'nodeAffinity':{'requiredDuringSchedulingIgnoredDuringExecution':{'nodeSelectorTerms':[
                    {'matchFields':[{'key':'metadata.name','operator':'In','values':[node]}]}]}}}}
        if is_rdma:
            spec['resourceClaims']=[{'name':'rdma','resourceClaimName':name}]
            resources['claims']=[{'name':'rdma'}]
        yield {'apiVersion':'v1','kind':'Pod','metadata':meta,'spec':spec}


def result(log, app, transport, nodes, ranks, steps, factor, requested_device=None):
    placement = re.findall(r'^BENCH_RANK (\d+) (\S+)\s*$', log, re.M)
    if (sorted(int(r) for r,_ in placement) != list(range(len(nodes)*ranks))
        or collections.Counter(n for _,n in placement) != {n:ranks for n in nodes}):
        raise ValueError('MPI ranks did not match requested placement')
    lanes = [line for line in log.splitlines() if 'inter-node' in line and 'cfg' in line]
    # UCX 1.13 logs ep_cfg without an inter-node label. Accept its network-only
    # tag lanes after verifying rank placement and forcing a single network path.
    family = r'rc(?:_mlx5|_verbs)?' if transport == 'rdma' else 'tcp'
    lane = family + r'/[^()\s,]+'
    legacy = r'\bep_cfg\[\d+\]:\s+tag\(' + lane + r'(?:\s+' + lane + r')*\)'
    lanes += [line for line in log.splitlines() if re.search(legacy, line)]
    expected=r'\b'+family+'/'+(re.escape(requested_device)+r'(?=[,\s)]|$)' if requested_device else r'[^()\s,]+')
    if len(nodes)>1 and not any(re.search(expected,line) for line in lanes):
        raise ValueError('No confirming inter-node UCX lane in solver log')
    if app=='copper':
        m = re.search(r'Loop time of ([\d.eE+-]+) on \d+ procs for (\d+) steps with (\d+) atoms', log)
        if not m or (int(m[2]),int(m[3]))!=(steps,4*24**3*factor):
            raise ValueError('Copper atom count or completed steps mismatch')
        seconds=float(m[1])
    else:
        times=re.findall(r'^Time = ([\d.eE+-]+)',log,re.M)
        clocks=re.findall(r'^BENCH_SOLVER_SECONDS (\d+) ([\d.eE+-]+)$',log,re.M)
        if not times or sorted(int(r) for r,_ in clocks)!=list(range(len(nodes)*ranks)) or not math.isclose(float(times[-1]),steps*0.0005) or not re.search(r'^End\s*$',log,re.M):
            raise ValueError('Cavity solver did not reach requested end time')
        seconds=max(float(s) for _,s in clocks)
    if not math.isfinite(seconds) or seconds<=0:
        raise ValueError('Invalid solver timing; increase --steps')
    return seconds


def verify_binding(metrics):
    used=collections.defaultdict(set)
    for rank,node in metrics['ranks']:
        allowed=metrics['cpu_lists'].get(rank)
        if not allowed: raise ValueError('CPU placement was not reported. Build the current science image to verify core binding.')
        cpus=set()
        for interval in allowed.split(','):
            first,_,last=interval.partition('-')
            cpus.update(range(int(first),int(last or first)+1))
        if not cpus or cpus & used[node]:
            raise ValueError(f'Ranks on {node} do not have distinct allowed CPU sets.')
        used[node].update(cpus)


def probe_peers(exe, leader, pods, ips, nodes):
    # Use the same validated host keys and SSH identities as the following mpirun.
    for pod,ip,node in zip(pods[1:],ips[1:],nodes[1:]):
        try:
            exe(leader,'ssh','-p','2222','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes',
                '-o','ConnectTimeout=5','-o','ConnectionAttempts=3',ip,'true',timeout=25)
        except (RuntimeError,subprocess.TimeoutExpired) as exc:
            raise ValueError(f'MPI startup: {leader} on {nodes[0]} cannot SSH to {pod} on {node} ({ip}:2222). Check pod network rules, the listener and the job key. No solver timing was recorded. {str(exc)[-480:]}') from exc


def bound_claim(claim, ns, name):
    spec = claim.get('spec', {})
    meta = claim.get('metadata', {})
    if not meta.get('uid') or not spec.get('volumeName') or meta.get('deletionTimestamp') or claim.get('status', {}).get('phase') != 'Bound':
        raise ValueError(f'Choose a bound PVC in {ns}. Check {ns}/{name} and operator read access.')
    if 'ReadWriteMany' not in spec.get('accessModes', []) or spec.get('volumeMode', 'Filesystem') != 'Filesystem':
        raise ValueError(f'{ns}/{name} must be a ReadWriteMany filesystem claim.')
    return {'uid': meta['uid'], 'volume': spec['volumeName']}


def case_archive(a, folder, app, factor, ranks):
    # Keep the trusted digest on the operator. Each experiment owns its cache.
    settings = [a.shared_pvc, getattr(a, 'storage_identity', None), a.image, app, factor,
                ranks, a.steps, getattr(a, 'partition', 'stripes')]
    key = hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()
    directory = folder.parent / 'shared-cases'
    directory.mkdir(exist_ok=True)
    return directory / (key + '.json')


def prepare_case(exe, pod, app, factor, ranks, steps, partition):
    balanced = app == 'cavity' and partition == 'balanced'
    log = exe(pod, 'python3', '/opt/science/case.py', app, str(factor), str(ranks),
              str(steps), *(['balanced'] if balanced else []), timeout=300)
    if balanced and 'BENCH_PARTITION balanced' not in log:
        raise ValueError('This image does not support balanced mesh partitions. Build the current science image.')
    return log


def stage_cases(exe, pods, folder, a, app, factor, record):
    ranks = a.ranks * len(pods)
    partition = getattr(a, 'partition', 'stripes')
    if record is None:
        for pod in pods:
            log = prepare_case(exe, pod, app, factor, ranks, a.steps, partition)
            (folder / (pod + '-prep.log')).write_text(log)
        return {}
    start = time.monotonic()
    reused = record.is_file()
    if reused:
        meta = json.loads(record.read_text())
    else:
        lead = pods[0]
        log = prepare_case(exe, lead, app, factor, ranks, a.steps, partition)
        (folder / (lead + '-prep.log')).write_text(log)
        name = 'oke-case-' + uuid.uuid4().hex
        # Hash locally before publishing. The directory is exclusively created.
        publish = """set -eu
umask 077
tar -C /tmp/case -cf /tmp/source.tar .
sha256sum /tmp/source.tar
mkdir "/mnt/shared/$1"
cp /tmp/source.tar "/mnt/shared/$1/case.tar"
rm -r /tmp/case
rm /tmp/source.tar"""
        output = exe(lead, 'sh', '-ec', publish, 'publish', name, timeout=600)
        digest = re.search(r'^([a-f0-9]{64})  /tmp/source[.]tar$', output, re.M)
        if not digest:
            raise ValueError('Missing checksum for the prepared case archive.')
        meta = {'directory':name, 'sha256':digest[1]}
        tmp = record.with_suffix('.tmp')
        tmp.write_text(json.dumps(meta))
        tmp.replace(record)
    if not re.fullmatch(r'oke-case-[a-f0-9]{32}', meta['directory']) or not re.fullmatch(r'[a-f0-9]{64}', meta['sha256']):
        raise ValueError('Invalid shared case record on the operator.')
    restore = """set -eu
cp "/mnt/shared/$1/case.tar" /tmp/input.tar
printf '%s  /tmp/input.tar\n' "$2" | sha256sum -c -
mkdir /tmp/case
tar -C /tmp/case -xf /tmp/input.tar
rm /tmp/input.tar"""
    for pod in pods:
        log = exe(pod, 'sh', '-ec', restore, 'restore', meta['directory'], meta['sha256'], timeout=600)
        with (folder / (pod + '-prep.log')).open('a') as f:
            f.write(log)
    return {'shared_pvc':a.shared_pvc, 'case_archive':meta, 'reused':reused,
            'case_setup_seconds':time.monotonic()-start}


def trial(a, folder, nodes, app, mode, transport):
    uid = 'hpc-b-'+uuid.uuid4().hex[:12]
    folder.mkdir(exist_ok=True)
    ns = a.namespace
    manifests=list(objects(a,uid,nodes,transport))
    factor = len(nodes) if mode == 'weak' else 1
    record = None
    if getattr(a, 'shared_pvc', None):
        record = case_archive(a, folder, app, factor, a.ranks*len(nodes))
        workers = [obj['spec'] for obj in manifests if obj['kind'] == 'Pod']
        for i, spec in enumerate(workers):
            read_only = i > 0 or record.is_file()
            spec['volumes'] = [{'name':'shared', 'persistentVolumeClaim':{'claimName':a.shared_pvc,'readOnly':read_only}}]
            spec['containers'][0]['volumeMounts'] = [{'name':'shared','mountPath':'/mnt/shared','readOnly':read_only}]
    (folder/'manifests.json').write_text(json.dumps(manifests,indent=2))
    pods=[x['metadata']['name'] for x in manifests if x['kind']=='Pod']
    def exe(pod,*args,data=None,timeout=120):
        return kube(ns,'exec',*(['-i'] if data is not None else []),pod,'--',*args,data=data,timeout=timeout)
    try:
        for obj in manifests:
            kube(ns,'create','-f','-',data=json.dumps(obj))
        kube(ns,'wait','--for=condition=Ready','pod','-l','experiment='+uid,'--timeout=360s',timeout=380)
        ips=[]
        for pod,node in zip(pods,nodes):
            info=json.loads(kube(ns,'get','pod',pod,'-o','json'))
            if info['spec']['nodeName']!=node: raise ValueError('Pod placement mismatch')
            expected=next((w for w in getattr(a,'workers',[]) if w['name']==node),None)
            if expected:
                actual=json.loads(kube(ns,'get','node',node,'-o','json'))
                if (actual['metadata']['uid'],actual['status']['nodeInfo']['bootID'])!=(expected['uid'],expected['boot_id']):
                    raise ValueError(node+': worker was replaced or rebooted. Review a new cohort.')
            ips.append(str(ipaddress.IPv4Address(info['status']['podIP'])))
        storage = stage_cases(exe, pods, folder, a, app, factor, record)
        if storage:
            (folder/'storage.json').write_text(json.dumps(storage))
        lead=pods[0]
        exe(lead,'ssh-keygen','-q','-t','ed25519','-N','','-f','/root/.ssh/id_ed25519')
        pub=exe(lead,'cat','/root/.ssh/id_ed25519.pub')
        known=[]
        for pod,ip in zip(pods,ips):
            exe(pod,'sh','-c','umask 077; cat >/run/bench/authorized_keys',data=pub)
            known.append(f'[{ip}]:2222 '+exe(pod,'cat','/run/bench/host.pub').strip())
        exe(lead,'tee','/root/.ssh/known_hosts',data='\n'.join(known)+'\n')
        exe(lead,'tee','/run/bench/hosts',data=''.join(f'{ip} slots={a.ranks}\n' for ip in ips))
        if len(nodes)>1: probe_peers(exe,lead,pods,ips,nodes)
        flags={'rdma':('rc,self,sm',a.rdma_device),'tcp':('tcp,self,sm',a.tcp_interface),'local':('sm,self',None)}
        tls,dev=flags[transport]
        cmd=['mpirun','--allow-run-as-root','--hostfile','/run/bench/hosts','--map-by',f'ppr:{a.ranks}:node','--bind-to',getattr(a,'binding','none'),
             '-np',str(a.ranks*len(nodes)),'--mca','plm_rsh_agent','ssh -p 2222 -o BatchMode=yes -o StrictHostKeyChecking=yes',
             '--mca','plm_rsh_no_tree_spawn','1','--mca','pml','ucx','-x','OMP_NUM_THREADS=1','-x','UCX_LOG_LEVEL=info','-x','UCX_TLS='+tls]
        if transport in ('local', 'tcp'):
            cmd += ['--mca', 'pml_ucx_tls', 'any', '--mca', 'pml_ucx_devices', 'any']
        if dev: cmd+=['-x','UCX_NET_DEVICES='+dev]
        if transport=='rdma': cmd+=['-x','UCX_IB_TRAFFIC_CLASS='+str(getattr(a,'traffic_class',24))]
        log=exe(lead,'timeout','1800',*cmd,'/opt/science/rank.sh',app,timeout=1830)
        (folder/'solver.log').write_text(log)
        timing = result(log,app,transport,nodes,a.ranks,a.steps,factor,dev)
        metrics = {'cpu_lists': dict(re.findall(r'^BENCH_AFFINITY (\d+) ([0-9,-]+)$',log,re.M)),
                   'ranks': re.findall(r'^BENCH_RANK (\d+) (\S+)', log, re.M),
                   'lanes': sorted(set(re.findall(r'(?:ep_cfg\[\d+\]:|inter-node cfg#\d+) tag\([^\n)]*\)',log)))[:64]}
        if storage: metrics['storage'] = storage
        if getattr(a,'binding','none')=='core':
            verify_binding(metrics)
        for section,avg in re.findall(r'^\s*(Pair|Comm)\s*\|[^|]*\|\s*([\d.eE+-]+)', log, re.M):
            value=float(avg)
            if math.isfinite(value): metrics[section.lower()+'_seconds']=value
        (folder/'metrics.json').write_text(json.dumps(metrics))
        return timing
    except BaseException as error:
        (folder/'error.txt').write_text(str(error))
        for name,args in [('placement',['get',('pods,resourceclaims' if transport=="rdma" else 'pods'),'-l','experiment='+uid,'-o','wide']),
                          ('describe',['describe','pods','-l','experiment='+uid]),
                          *[(n+'-events',['get','events','--field-selector','involvedObject.name='+n,'--sort-by=.lastTimestamp']) for n in pods]]+[(p,['logs',p,'--tail=150']) for p in pods]:
            try: (folder/(name+'.txt')).write_text(kube(ns,*args))
            except Exception as exc: (folder/(name+'.txt')).write_text(str(exc))
        raise
    finally:
        for kind in (('pods','resourceclaims') if transport=='rdma' else ('pods',)):
            kube(ns,'delete',kind,'-l','experiment='+uid,'--ignore-not-found','--wait=true','--timeout=90s')


def summaries(rows):
    groups=collections.defaultdict(list)
    for r in rows:
        if r['status']=='passed':
            groups[r['app'],r['mode'],r['nodes'],r['transport']].append(r['seconds'])
    med={k:statistics.median(v) for k,v in groups.items()}
    out=[]
    for (app,mode,n,t),times in sorted(groups.items()):
        m=statistics.median(times)
        smaller=[s for a,b,s,p in groups if (a,b)==(app,mode) and s<n and p in ('local',t)]
        prev=max(smaller,default=None)
        before=med.get((app,mode,prev,'local' if prev==1 else t))
        out.append(dict(app=app,mode=mode,nodes=n,transport=t,samples=len(times),median=m,
                        minimum=min(times),maximum=max(times),worker_seconds=n*m,
                        tcp_ratio=med[app,mode,n,'tcp']/m if t=='rdma' and (app,mode,n,'tcp') in med else None,
                        previous_nodes=prev,scaling_ratio=before/m if before else None))
    return out



def report(folder,rows):
    cols=list(rows[0])
    with (folder/'runs.csv.tmp').open('w',newline='') as f:
        w=csv.DictWriter(f,cols); w.writeheader(); w.writerows(rows)
    (folder/'runs.csv.tmp').replace(folder/'runs.csv')
    groups=summaries(rows)
    base_times={(g['app'],g['mode']):g['median'] for g in groups if g['nodes']==1}
    cells=[]
    for g in groups:
        n,m=g['nodes'],g['median']
        base=base_times.get((g['app'],g['mode']))
        cells.append([g['app'],g['mode'],n,g['transport'],g['samples'],round(m,3),
                      f"{100*base/m/(n if g['mode']=='strong' else 1):.1f}%" if base else '—',
                      f"{g['tcp_ratio']:.2f}×" if g['tcp_ratio'] else '—',
                      f"{g['minimum']:.3f}–{g['maximum']:.3f}",round(g['worker_seconds'],3),
                      f"{g['previous_nodes']} → {n}: {g['scaling_ratio']:.2f}×" if g['scaling_ratio'] else '—'])
    def table(data):
        return ''.join('<tr>'+''.join('<td>'+html.escape(str(x))+'</td>' for x in row)+'</tr>' for row in data)
    (folder/'report.html.tmp').write_text('<meta charset=utf-8><title>OKE CPU benchmarks</title><style>body{font:16px system-ui;margin:2rem}td{padding:.5rem;border-bottom:1px solid #ccc}</style><h1>CPU application performance</h1><p>Medians and ratios use the passing samples shown. Compare the sample counts before interpreting a partial run. Worker-seconds exclude setup.</p><table>'+table([['Case','Scaling','Workers','Path','Passing samples','Median seconds','Scaling efficiency','RDMA speedup over TCP','Range (s)','Worker-seconds','Time ratio from fewer workers']]+cells)+'</table><h2>Trials</h2><table>'+table([cols]+[list(r.values()) for r in rows])+'</table>')
    (folder/'report.html.tmp').replace(folder/'report.html')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key,kw in [('image',{'required':True}),('nodes',{'nargs':'+','required':True}),('sizes',{'nargs':'+','type':int,'required':True}),('output',{'type':Path,'required':True}),('ranks',{'type':int,'default':2}),('steps',{'type':int,'default':100}),('repeats',{'type':int,'default':5}),('namespace',{'default':'hpc-workloads'}),('rdma-device',{}),('tcp-interface',{'default':'eth0'}),('pf',{'default':'ens800f0np0'}),('apps',{'choices':['copper','cavity'],'nargs':'+','default':['copper','cavity']}),('modes',{'choices':['strong','weak'],'nargs':'+','default':['strong','weak']})]:
        p.add_argument('--'+key,**kw)
    p.add_argument('--binding',choices=('none','core'),default='none')
    p.add_argument('--partition',choices=('stripes','balanced'),default='stripes')
    p.add_argument('--shared-pvc', help='Bound ReadWriteMany PVC for sharing prepared cases')
    p.add_argument('--pull-secret',default='ocir-pull')
    p.add_argument('--standard-pool',help='Exact enrolled standard pool label; uses local or TCP only')
    p.add_argument('--tcp-only',action='store_true',help='Use TCP on a known RDMA pool without a claim')
    a=p.parse_args()
    a.standard_only=bool(a.standard_pool or a.tcp_only)
    if not a.standard_only and max(a.sizes)>1 and not a.rdma_device: p.error('Specify --rdma-device for a fabric comparison, or select --standard-pool / --tcp-only')
    a.network='standard' if a.standard_pool else 'rdma'
    a.node_selector={'hpc.oke.dev/pool':a.standard_pool,'hpc.oke.dev/network':'standard'} if a.standard_pool else {'oci-rdma':'true','oke-rdma-mode':'dranet'}
    if not re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}',a.image): p.error('Pin the pushed image by digest')
    if any(len(set(v))!=len(v) for v in (a.apps,a.sizes,a.modes)): p.error('Duplicate experiment settings')
    if len(set(a.nodes))!=len(a.nodes) or any(n<1 or n>len(a.nodes) for n in a.sizes): p.error('Choose distinct workers and sizes within that pool')
    if a.ranks<2 or a.steps<1 or a.repeats<1: p.error('Use at least two MPI ranks per worker and positive steps/repeats')
    if 'cavity' in a.apps and 'strong' in a.modes and a.partition=='stripes' and max(a.sizes)*a.ranks>128: p.error('Strong cavity mesh has only 128 x cells')
    if a.shared_pvc:
        if len(a.shared_pvc)>253 or not all(re.fullmatch(r'[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?', part) for part in a.shared_pvc.split('.')):
            p.error('Enter a valid Kubernetes PVC name.')
        claim=json.loads(kube(a.namespace,'get','pvc',a.shared_pvc,'-o','json'))
        a.storage_identity=bound_claim(claim, a.namespace, a.shared_pvc)
    a.output.mkdir(parents=True,exist_ok=False)
    a.workers=[]
    for node in a.nodes:
        info=json.loads(kube(a.namespace,'get','node',node,'-o','json'))
        labels=info['metadata']['labels']; hw=info['status']['nodeInfo']
        if any(labels.get(k)!=v for k,v in a.node_selector.items()): raise SystemExit('Worker is outside the requested pool: '+node)
        shape=labels.get('node.kubernetes.io/instance-type','')
        if not shape.startswith('BM.') or 'gpu' in shape.lower(): raise SystemExit('Choose CPU bare-metal workers: '+node)
        a.workers.append(dict(name=node,uid=info['metadata']['uid'],boot_id=hw['bootID'],shape=shape,arch=hw['architecture'],zone=labels.get('topology.kubernetes.io/zone','')))
        if info['spec'].get('unschedulable') or not any(x['type']=='Ready' and x['status']=='True' for x in info['status']['conditions']):
            raise SystemExit(f'Worker unavailable: {node}')
    if len({(w['shape'],w['arch'],w['zone']) for w in a.workers})!=1: p.error('Choose workers with the same shape, architecture and AD.')
    a.shape,a.arch=a.workers[0]['shape'],a.workers[0]['arch']
    a.pool=a.standard_pool or 'rdma'
    (a.output/'config.json').write_text(json.dumps(vars(a),default=str,indent=2))
    experiment(a, on_step=lambda row,done,total: print(row['diagnostics'],flush=True))

def schedule(a):
    for app in a.apps:
        for mode in a.modes:
            for n in a.sizes:
                for rep in range(1,a.repeats+1):
                    for t in (['local'] if n==1 else ['tcp'] if getattr(a,'standard_only',False) else (['rdma','tcp'] if rep%2 else ['tcp','rdma'])):
                        label=f'{app}-{mode}-{n}-{rep}-{t}'
                        row=dict(app=app,mode=mode,nodes=n,selected=' '.join(a.nodes[:n]),ranks_per_worker=a.ranks,repeat=rep,transport=t,seconds='',status='failed',diagnostics=label)
                        yield row


def experiment(a, rows=None, on_step=lambda row,done,total: None, cancelled=lambda:False):
    rows = [] if rows is None else list(rows)
    passed = {r['diagnostics'] for r in rows if r['status']=='passed'}
    plan = list(schedule(a))
    for row in plan:
        if row['diagnostics'] in passed:
            continue
        if cancelled(): return 'cancelled'
        label = row['diagnostics']
        on_step(row,len(passed),len(plan))
        folder = a.output / label
        if folder.exists():
            folder.rename(a.output / (label+'-attempt-'+uuid.uuid4().hex[:8]))
        rows = [r for r in rows if r['diagnostics'] != label]
        try:
            row['seconds'] = trial(a,folder,a.nodes[:row['nodes']],row['app'],row['mode'],row['transport'])
            row['status'] = 'passed'
            passed.add(label)
        finally:
            rows.append(row)
            report(a.output,rows)
    return 'passed'


if __name__=='__main__':
    main()
