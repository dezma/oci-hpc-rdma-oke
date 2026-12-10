"""Configure one-worker comparisons using the same streamed request on both engines."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import threading
from contextvars import copy_context

HERE = Path(__file__).resolve().parent
AMPERE = 'docker.io/amperecomputingai/llama.cpp@sha256:5268dbbddc586389016a56d4a6ff8bc9ad16380b12f019b27cff19aacc83a4d4'
OPENVINO = 'ghcr.io/ggml-org/llama.cpp@sha256:2df6bae9669042e271820ced24e04acd4015ed711be2d145bf30c8f304b0d6d5'
EXTERNAL_SERVERS = ('ampere', 'openvino')
LABELS = {'zendnn':'AMD ZenDNN', 'ampere':'Ampere llama.cpp', 'mkl':'Intel oneMKL', 'openvino':'Intel OpenVINO'}
CSV_FIELDS = ('numa','cpu_ids','output_sha256','prompt_sha256','backend_evidence','zendnn_q8_prefill_verified')


def weights_init(config, security):
    q8 = config['profile']['quantization'] == 'Q8_0'
    storage = '9Gi' if q8 else '6Gi'
    stage_script = """set -eu
cd /trial
while [ "$#" -gt 0 ]; do
    cp -- "/opt/model/$1" "./$1"
    printf '%s  %s\\n' "$2" "$1" | sha256sum -c -
    shift 2
done"""
    shard_args = [value for pair in config['profile']['shards'].items() for value in pair]
    stage_resources = {'cpu':'1','memory':'20Gi' if q8 else '12Gi'}
    weights = dict(name='weights', image=config['image'], imagePullPolicy='IfNotPresent',
                   command=['/bin/sh','-c',stage_script,'weights',*shard_args],
                   resources={'requests':stage_resources | {'ephemeral-storage':storage},
                              'limits':stage_resources}, securityContext=security,
                   terminationMessagePolicy='FallbackToLogsOnError')
    weights['volumeMounts'] = [{'name':'trial','mountPath':'/trial'}]
    return weights


def shared_weights(pod, config):
    spec = pod['spec']
    spec.setdefault('securityContext',{}).setdefault('fsGroup',65532)
    worker = spec['containers'][0]
    q8 = config['profile']['quantization'] == 'Q8_0'
    source = {'name':'model-source', 'mountPath':'/opt/model', 'readOnly':True,
              'subPath':'models/' + config['profile']['model_revision'] + '/' + config['profile']['quantization']}
    if not spec.get('initContainers'):
        security = {'runAsUser':65532, 'runAsNonRoot':True, 'allowPrivilegeEscalation':False,
                    'capabilities':{'drop':['ALL']}}
        spec['initContainers'] = [weights_init(config, security)]
        spec.setdefault('volumes', []).append({'name':'trial','emptyDir':{'sizeLimit':'10Gi' if q8 else '8Gi'}})
        worker.setdefault('volumeMounts', []).append({'name':'trial','mountPath':'/opt/model','readOnly':True})
        worker['resources']['requests']['ephemeral-storage'] = '9Gi' if q8 else '6Gi'
    weights = next(c for c in spec['initContainers'] if c['name']=='weights')
    weights['volumeMounts'].append(source)
    spec['volumes'].append({'name':'model-source','persistentVolumeClaim':{'claimName':config['shared_pvc'],'readOnly':True}})
    pod['metadata'].setdefault('annotations', {})['kubectl.kubernetes.io/default-container'] = 'worker'


def setup_pod(spec, config, row):
    q8 = config.get('profile',{}).get('quantization') == 'Q8_0'
    if config['vendor'] == 'zendnn' or q8:
        worker=spec['containers'][0]
        for category in ('requests','limits'):
            worker['resources'][category]['memory']='20Gi'
    if config['vendor'] not in EXTERNAL_SERVERS:
        return
    # Stage the same weights and use the same measurement client on both legs.
    worker = spec['containers'][0]
    if config['vendor'] == 'openvino':
        spec['shareProcessNamespace'] = True
        for category in ('requests','limits'):
            worker['resources'][category]['memory']='24Gi'
    client = dict(name='client', image=config['image'], command=['sleep','infinity'],
                  securityContext=worker['securityContext'], imagePullPolicy='IfNotPresent',
                  resources={'requests':{'cpu':'50m','memory':'128Mi'},'limits':{'cpu':'1','memory':'512Mi'}})
    worker['resources']['requests']['cpu'] = f"{1000*config['threads']-50}m"
    storage = '9Gi' if q8 else '6Gi'
    worker['resources']['requests']['ephemeral-storage'] = storage
    # Stage weights before either server starts. File-cache charges from copying the
    # model must stay out of the small measurement client's memory cgroup.
    weights = weights_init(config, worker['securityContext'])
    worker['image'] = row['image']
    # The kubelet expands container commands before exec. Escape dollar signs
    # at the manifest boundary so Bash receives the launcher verbatim.
    launcher = (HERE/'ampere-server.sh').read_text().replace('$', '$$')
    worker['command'] = ['/bin/bash','-ec',launcher,'bench',row['backend'],str(config['threads']),next(iter(config['profile']['shards']))]
    for box in (weights,worker,client):
        box['volumeMounts'] = [{'name':'trial','mountPath':'/trial'}]
    spec.setdefault('initContainers',[]).append(weights)
    spec['containers'].append(client)
    spec['volumes'] = [{'name':'trial','emptyDir':{'sizeLimit':'10Gi' if q8 else '8Gi'}}]
    spec['securityContext'] = {'fsGroup':65532}
    spec['imagePullSecrets'] = [{'name':name} for name in dict.fromkeys(
        [config['pull_secret'],config['optimized_pull_secret']]) if name]


def measure(kube, ns, pod, config, row):
    container = 'client' if config['vendor'] in EXTERNAL_SERVERS else 'worker'
    options = {k:config[k] for k in ('vendor','profile','threads','tokens')}
    options.update(backend=row['backend'], agent_sha256=hashlib.sha256((HERE/'agent.py').read_bytes()).hexdigest())
    exec_timeout = 1050
    if row['backend'] == 'ampere' and config['profile'].get('quantization') == 'Q8_0':
        options['model_ready_timeout_s'] = 600
        exec_timeout += options['model_ready_timeout_s'] - 240
    done = threading.Event()
    watcher = None
    if config.get('_stage'):
        options['report_stage']=True
        kube(ns,'exec',pod,'-c',container,'--','rm','-f','/tmp/oke-measuring',timeout=20)
        def monitor():
            while not done.wait(3):
                try:
                    kube(ns,'exec',pod,'-c',container,'--','test','-f','/tmp/oke-measuring',timeout=8)
                except (RuntimeError, subprocess.TimeoutExpired):
                    continue
                config['_stage'](f"Measuring {row['backend']} · round {row['repeat']}/{config['repeats']}")
                return
        watcher=threading.Thread(target=copy_context().run,args=(monitor,),daemon=True)
        watcher.start()
    try:
        out = kube(ns,'exec','-i',pod,'-c',container,'--','python3','-',json.dumps(options),
                   data=(HERE/'paired_client.py').read_text(),timeout=exec_timeout)
    except RuntimeError as exc:
        if config['vendor'] != 'ampere' or 'exit code 137' not in str(exc):
            raise
        message = 'A4 measurement client exited with code 137.'
        try:
            status = json.loads(kube(ns,'get','pod',pod,'-o','json',timeout=15))['status']
            for box in status.get('containerStatuses',[]):
                end = box.get('state',{}).get('terminated',{})
                if end.get('reason'):
                    message += f" {box['name']}: {end['reason']} (exit {end.get('exitCode')})."
            if status.get('reason'):
                message += ' Pod: '+status['reason']+' '+status.get('message','')
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            pass
        raise RuntimeError(message+' Check the saved pod description and node kernel log.') from exc
    finally:
        done.set()
        if watcher: watcher.join()
    records = [line.removeprefix('OKE_PAIRED_RESULT=') for line in out.splitlines() if line.startswith('OKE_PAIRED_RESULT=')]
    if len(records)!=1:
        raise ValueError('Expected one measured paired inference response.')
    record = json.loads(records[0])
    metrics = record['metrics']
    if row['backend']=='mkl' and metrics.get('measured_mkl_gemm_calls',0)<1:
        raise ValueError('No oneMKL GEMM during the measured request.')
    if row['backend']=='zendnn' and not any(isinstance(n,int) and 128<=n<=415 for n in metrics.get('measured_q8_prefill_batches',[])):
        raise ValueError('The measured ZenDNN request returned no Q8_0 prefill evidence.')
    if (not re.fullmatch('[0-9a-f]{64}',record['prompt_sha256']) or metrics['prompt_tokens']!=415 or metrics['output_tokens']!=config['tokens'] or
            len(set(record['cpus']))!=config['threads'] or
            not re.fullmatch('[0-9a-f]{64}',metrics['output_sha256'])):
        raise ValueError('Incomplete paired inference measurement.')
    hw = {'cpu':config['shape'],'numa':record['numa'],'cpus':record['cpus']}
    return dict(workers=[dict(rank=0,node=row['selected'],hardware=hw,metrics=metrics)],
                batch_seconds=metrics['latency_s'],prompt_sha256=record['prompt_sha256'],
                llama_commit=record['llama_commit'],backend_evidence=record['backend_evidence'])
