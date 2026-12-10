#!/usr/bin/env python3
"""Render or run a single-node baseline/vendor comparison on an enrolled OKE CPU worker."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import time

PROJECT = Path(__file__).resolve().parents[1]
IMAGE = re.compile(r'[a-z0-9][a-z0-9.:-]*/[a-z0-9._/-]+@sha256:[0-9a-f]{64}')
BENCH = r'''
set -eu
tool="$1"
if [ "$tool" = auto ]; then
  tool=$(command -v llama-bench || find /opt /app /usr/local /llama.cpp -type f -name llama-bench 2>/dev/null | head -1)
fi
test -n "$tool" && test -x "$tool" || { echo "llama-bench missing in selected image" >&2; exit 2; }
cpus=$(cat /trial/cpus)
actual=$(taskset -c "$cpus" sh -c 'taskset -pc $$')
# Linux may silently intersect a requested mask with the assigned container cpuset.
test "${actual##*: }" = "$(cat /trial/canonical-cpus)" || { echo "Container CPU allocation changed" >&2; exit 2; }
taskset -c "$cpus" "$tool" -m /trial/*00001-of-00003.gguf -v -p 128 -n 32 -t "$2" -r 3 -o json >"/trial/$3.json" 2>"/trial/$3.log" || { tail -40 "/trial/$3.log" >&2; exit 1; }
if [ "$3" = zendnn ]; then
  grep -q OKE_ZENDNN_MATMUL_OK /trial/zendnn.log || { echo "No successful ZenDNN matmul recorded" >&2; exit 2; }
fi
'''


def render(node, baseline, optimized, threads, secret=None, executable='auto'):
    labels = node['metadata']['labels']
    shape = labels.get('node.kubernetes.io/instance-type', '')
    arch = node['status']['nodeInfo']['architecture']
    if labels.get('hpc.oke.dev/network') != 'standard' or not labels.get('hpc.oke.dev/pool') or labels.get('oke-hpc-role') == 'operations':
        raise ValueError('Choose an enrolled standard workload worker.')
    if arch == 'amd64' and re.fullmatch(r'(?:VM|BM)\.Standard\.E\d+\.[.\w]+', shape):
        vendor = 'zendnn'
    elif arch == 'arm64' and re.fullmatch(r'(?:VM|BM)\.Standard\.A\d+\.[.\w]+', shape):
        vendor = 'ampere'
    else:
        raise ValueError(f'No matched vendor trial for {shape} ({arch}).')
    if not 1 <= threads <= 128 or not all(IMAGE.fullmatch(ref) for ref in (baseline, optimized)) or baseline == optimized:
        raise ValueError('Supply distinct registry image digests and 1–128 threads.')
    helper = (PROJECT / 'workloads/vendor/prepare.py').read_text()
    memory = '12Gi'
    def container(name, image, command):
        return dict(name=name, image=image, command=command,
                    securityContext=dict(allowPrivilegeEscalation=False, capabilities={'drop': ['ALL']}),
                    resources=dict(requests={'cpu': str(threads), 'memory': memory, 'ephemeral-storage': '10Gi'},
                                   limits={'cpu': str(threads), 'memory': memory, 'ephemeral-storage': '12Gi'}),
                    volumeMounts=[dict(name='trial', mountPath='/trial')])
    init = [container('weights', baseline, ['python3', '-c', helper, 'prepare', vendor, str(threads)]),
            container('baseline', baseline, ['sh', '-c', BENCH, 'bench', '/opt/oke/bin/llama-bench', str(threads), 'baseline']),
            container(vendor, optimized, ['sh', '-c', BENCH, 'bench', executable if vendor == 'ampere' else '/opt/oke/bin/llama-bench', str(threads), vendor])]
    init[-1]['env'] = [{'name':'ZENDNNL_MATMUL_ALGO','value':'1'}] if vendor == 'zendnn' else []
    spec = dict(automountServiceAccountToken=False, restartPolicy='Never', nodeSelector={
        'kubernetes.io/hostname': labels['kubernetes.io/hostname'], 'hpc.oke.dev/pool': labels['hpc.oke.dev/pool'],
        'hpc.oke.dev/network': 'standard'}, initContainers=init,
        containers=[container('report', baseline, ['python3', '-c', helper, 'report', vendor])],
        securityContext=dict(runAsNonRoot=True, runAsUser=1000, runAsGroup=1000, fsGroup=1000, seccompProfile={'type':'RuntimeDefault'}),
        volumes=[dict(name='trial', emptyDir={'sizeLimit':'10Gi'})])
    if secret:
        spec['imagePullSecrets'] = [{'name': secret}]
    return dict(apiVersion='batch/v1', kind='Job', metadata={'generateName':'oke-vendor-'},
                spec=dict(activeDeadlineSeconds=3600, ttlSecondsAfterFinished=3600, backoffLimit=0,
                          template={'spec':spec})), vendor


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node', required=True)
    parser.add_argument('--baseline', help='Matching architecture baseline image digest')
    parser.add_argument('--optimized', help='AMD or Ampere image digest')
    parser.add_argument('--catalog', type=Path, help='vendor-images.json from the native vendor build workflow')
    parser.add_argument('--threads', type=int, default=4)
    parser.add_argument('--pull-secret')
    parser.add_argument('--ampere-binary', default='auto', help='Absolute llama-bench path in the Ampere image')
    parser.add_argument('--namespace', default='hpc-workloads')
    parser.add_argument('--run', action='store_true', help='Submit the Job and print its JSON result; default prints the manifest')
    args = parser.parse_args()
    def kubectl(*cmd, data=None):
        return subprocess.check_output(['kubectl', '-n', args.namespace, *cmd], text=True, input=data)
    node = json.loads(kubectl('get', 'node', args.node, '-o', 'json'))
    catalog = json.loads(args.catalog.read_text()) if args.catalog else {}
    arch = node['status']['nodeInfo']['architecture']
    baseline = args.baseline or catalog.get('baseline-' + arch, '')
    optimized = args.optimized or catalog.get('ampere' if arch == 'arm64' else 'zendnn', '')
    job, vendor = render(node, baseline, optimized, args.threads, args.pull_secret, args.ampere_binary)
    if not args.run:
        print(json.dumps(job, indent=2))
        return
    name = json.loads(kubectl('create', '-f', '-', '-o', 'json', data=json.dumps(job)))['metadata']['name']
    print(f'Job {args.namespace}/{name}', file=sys.stderr, flush=True)
    while True:
        state = json.loads(kubectl('get', 'job', name, '-o', 'json')).get('status', {})
        if state.get('succeeded'):
            break
        if any(c['type'] == 'Failed' and c['status'] == 'True' for c in state.get('conditions', [])):
            raise SystemExit(f'Job failed. Inspect kubectl -n {args.namespace} describe job {name} and the weights, baseline, {vendor} and report container logs.')
        time.sleep(6)
    result = json.loads(kubectl('logs', 'job/' + name, '-c', 'report'))
    labels = node['metadata']['labels']
    result.update(node=args.node, node_uid=node['metadata']['uid'], shape=labels['node.kubernetes.io/instance-type'],
                  pool=labels['hpc.oke.dev/pool'], arch=node['status']['nodeInfo']['architecture'], threads=args.threads,
                  engines={'baseline':baseline,vendor:optimized}, vendor=vendor,
                  vendor_evidence='successful ZenDNN matmul' if vendor == 'zendnn' else 'Ampere distribution; kernel use unverified')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
