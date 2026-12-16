"""Keep one verified local model copy per selected worker for an FSS comparison."""
import json
import time
import subprocess
from types import SimpleNamespace
from . import benchmarks as b, inference

runner = inference.runner


class Session:
    def __init__(self, config, run_id, index, stage):
        self.config = config
        self.run_id = run_id
        self.uid = 'hpc-s-' + run_id[:20] + '-' + str(index)
        self.stage = stage
        self.name = self.uid + '-0'
        self.staged_s = None
        self.uid_at_start = None

    def kube(self, *args, **kwargs):
        return b.engine.kube(self.config['namespace'], *args, **kwargs)

    def manifest(self):
        c = self.config
        args = SimpleNamespace(**dict(c, ranks=c['threads'], run_id=self.run_id))
        pod, = b.engine.objects(args, self.uid, c['nodes'], 'local')
        spec = pod['spec']
        box = spec['containers'][0]
        box['command'] = ['sleep','infinity']
        box.pop('readinessProbe',None)
        sec = dict(runAsNonRoot=True,runAsUser=65532,allowPrivilegeEscalation=False,
                   capabilities={'drop':['ALL']},seccompProfile={'type':'RuntimeDefault'})
        box.update(securityContext=sec,imagePullPolicy='IfNotPresent')
        spec['activeDeadlineSeconds'] = max(3600, c['repeats']*2400)
        spec['securityContext'] = {'fsGroup':65532}
        external = c.get('vendor') in runner.paired.EXTERNAL_SERVERS
        if external:
            runner.paired.setup_pod(spec,c,{'backend':c['vendor'],'image':c['optimized_image']})
            spec['shareProcessNamespace'] = True
            # Only one engine runs at a time. Both containers may use the reviewed cores.
            for container in spec['containers']:
                container['command'] = ['/bin/sh','-c','while :; do sleep 3600; done']
                container['resources']['requests'].update(cpu=f"{500*c['threads']}m",memory='12Gi')
                container['resources']['limits'].update(cpu=str(c['threads']),memory='24Gi')
        else:
            for kind in ('requests','limits'):
                box['resources'][kind]['memory']='20Gi'
        runner.paired.shared_weights(pod,c)
        # All comparators use an unprivileged reader. The init container alone stages files.
        return pod

    def identity(self):
        c = self.config
        node = json.loads(self.kube('get','node',c['nodes'][0],'-o','json'))
        pod = json.loads(self.kube('get','pod',self.name,'-o','json'))
        worker = c['workers'][0]
        if (node['metadata']['uid'] != worker['uid'] or node['status']['nodeInfo']['bootID'] != worker['boot_id']
                or pod['spec']['nodeName'] != c['nodes'][0]
                or self.uid_at_start and self.uid_at_start != pod['metadata']['uid']):
            raise ValueError('Worker or staging pod identity changed.')
        self.uid_at_start = pod['metadata']['uid']
        return pod

    def start(self):
        self.stage('Pulling runtime images')
        start = time.monotonic()
        pod = self.manifest()
        self.name = pod['metadata']['name']
        self.kube('create','-f','-',data=json.dumps(pod))
        runner.wait_ready(b.engine.kube,self.config['namespace'],self.uid,[self.name],self.stage)
        pod = self.identity()
        self.prepare_s = time.monotonic()-start
        from datetime import datetime
        term = next(box['state']['terminated'] for box in pod['status']['initContainerStatuses'] if box['name']=='weights')
        self.staged_s = (datetime.fromisoformat(term['finishedAt'].replace('Z','+00:00')) -
                         datetime.fromisoformat(term['startedAt'].replace('Z','+00:00'))).total_seconds()

    def sample(self, row, folder):
        c = self.config
        if self.staged_s is None:
            self.start()
        pod = self.identity()
        folder.mkdir()
        hardware = {c['nodes'][0]:dict(node_uid=c['workers'][0]['uid'],boot_id=c['workers'][0]['boot_id'],
                       images={s['name']:s.get('imageID','') for s in pod['status']['containerStatuses']})}
        b.write(folder/'hardware.json',hardware)
        self.stage(f"Loading model · {row['backend']} · round {row['repeat']}/{c['repeats']}")
        external = c['vendor'] in runner.paired.EXTERNAL_SERVERS
        if external:
            box = 'client' if row['backend']=='ggml' else 'worker'
            # Use the shared trial directory as a handshake with the existing measurement client.
            start = """set -eu
origin=$PWD
cd /trial
rm -f allowed actual mask failed server.pid pin-from-client launcher.pid
cat > launcher.sh
cd "$origin"
nohup /bin/bash /trial/launcher.sh "$1" "$2" "$3" </dev/null >/trial/server.log 2>&1 &
echo $! >/trial/launcher.pid"""
            # Keep the image's working directory for OpenVINO's shared libraries.
            self.kube('exec','-i',self.name,'-c',box,'--','/bin/sh','-c',start,'launch',
                      row['backend'],str(c['threads']),next(iter(c['profile']['shards'])),
                      data=(inference.DIR/'ampere-server.sh').read_text(),timeout=45)
        try:
            data = runner.paired.measure(b.engine.kube,c['namespace'],self.name,dict(c,_stage=self.stage),row)
        except Exception:
            if external:
                try: (folder/'solver.log').write_text(self.kube('exec',self.name,'-c',box,'--','tail','-100','/trial/server.log'))
                except RuntimeError: pass
            raise
        finally:
            if external:
                self.kube('exec',self.name,'-c',box,'--','sh','-ec',
                          'p=$(cat /trial/launcher.pid); kill "$p" 2>/dev/null || :; '
                          'for i in $(seq 1 100); do [ ! -d "/proc/$p" ] && exit 0; '
                          'grep -q "^State:.*Z" "/proc/$p/status" && exit 0; sleep .1; done; exit 1')
        self.stage(f"Measured {row['backend']} · round {row['repeat']}/{c['repeats']}")
        b.write(folder/'metrics.json',data)
        hw=data['workers'][0]['hardware']
        return runner.measured(data,row,c['nodes'],c) | dict(numa=hw['numa'],cpu_ids=','.join(map(str,hw['cpus'])),
                prompt_sha256=data['prompt_sha256'], output_sha256=data['workers'][0]['metrics']['output_sha256'],
                llama_commit=data['llama_commit'],backend_evidence=data['backend_evidence'],
                staging_s=self.staged_s, preparation_s=round(self.prepare_s,3), shared_pvc=c['shared_pvc'])

    def diagnostics(self,folder):
        folder.mkdir(exist_ok=True)
        for filename,args in [('describe.txt',('describe','pod',self.name)),
                              ('weights.log',('logs',self.name,'-c','weights','--tail=30'))]:
            try: (folder/filename).write_text(self.kube(*args,timeout=15)[-12000:])
            except (RuntimeError,OSError,subprocess.TimeoutExpired): pass

    def close(self):
        runner.delete_owned(b.engine.kube,self.config['namespace'],'pods','experiment='+self.uid)
