"""Inspect or move the two optional batch controllers. Uses kubectl from the operator VM."""
import argparse
import json
import subprocess
import sys

ROLE = 'oke-hpc-role'
OPS = 'operations'
BATCH_DEPLOYMENTS = {'kueue-system': 'kueue-controller-manager', 'mpi-operator': 'mpi-operator'}
NAMES = {'kueue': 'kueue-system', 'mpi': 'mpi-operator'}


def ready(obj):
    return any(c.get('type') == 'Ready' and c.get('status') == 'True'
               for c in obj.get('status', {}).get('conditions', []))


def node_info(node):
    meta, spec = node['metadata'], node.get('spec', {})
    labels = meta.get('labels', {})
    shape = labels.get('node.kubernetes.io/instance-type') or labels.get('beta.kubernetes.io/instance-type', '')
    rdma = labels.get('oci-rdma') == 'true' or labels.get('oke-rdma-mode') == 'dranet'
    problems = []
    if rdma:
        problems.append('has RDMA worker labels')
    if not shape.startswith('VM.Standard.') or labels.get('kubernetes.io/arch') != 'amd64':
        problems.append('expected an amd64 VM.Standard worker')
    if not ready(node) or spec.get('unschedulable') or meta.get('deletionTimestamp'):
        problems.append('not Ready and schedulable')
    return {'name': meta['name'], 'role': labels.get(ROLE, ''), 'rdma': rdma,
            'shape': shape, 'problems': problems}


def owner(obj, kind):
    refs = [o for o in obj['metadata'].get('ownerReferences', []) if o.get('controller')]
    return refs[0] if (len(refs) == 1 and refs[0].get('kind') == kind
                       and refs[0].get('apiVersion') == 'apps/v1' and refs[0].get('uid')) else {}


def observed(read, dep, nodes):
    """Follow Pod -> ReplicaSet -> exact Deployment UID, ignoring similarly named workloads."""
    meta = dep['metadata']
    ns, name = meta['namespace'], meta['name']
    spec = dep['spec']
    selector = spec['selector'].get('matchLabels', {})
    args = ['-n', ns, 'get', 'pods']
    if selector:
        args += ['-l', ','.join(f'{k}={v}' for k, v in sorted(selector.items()))]
    pods, rs_cache = [], {}
    for pod in read(args).get('items', []):
        ref = owner(pod, 'ReplicaSet')
        if not ref or pod['metadata'].get('deletionTimestamp') or pod.get('status', {}).get('phase') in ('Succeeded', 'Failed'):
            continue
        key = (ref['name'], ref['uid'])
        if key not in rs_cache:
            rs = read(['-n', ns, 'get', 'replicaset.apps', key[0]], optional=True)
            parent = owner(rs, 'Deployment') if rs else {}
            rs_cache[key] = (rs and rs['metadata']['uid'] == key[1] and parent.get('uid') == meta['uid']
                             and parent.get('name') == name)
        if not rs_cache[key]:
            continue
        node = pod.get('spec', {}).get('nodeName', '')
        info = nodes.get(node, {})
        pool = ('RDMA' if info.get('rdma') else 'operations' if info.get('role') == OPS
                and not info['problems'] else 'other' if node else 'pending')
        pods.append({'name': pod['metadata']['name'], 'node': node, 'pool': pool, 'ready': ready(pod)})
    pin = spec['template']['spec'].get('nodeSelector', {}).get(ROLE)
    desired = spec.get('replicas', 1)
    verified = (pin == OPS and desired > 0 and len(pods) == desired
                and all(p['ready'] and p['pool'] == 'operations' for p in pods))
    return {'namespace': ns, 'deployment': name, 'pin': pin, 'desired': desired,
            'state': 'Verified on operations VMs' if verified else 'Pinned; check pods' if pin == OPS
                     else 'Shared scheduling' if pin is None else 'Custom selector',
            'verified': verified, 'pods': sorted(pods, key=lambda p: p['name'])}


def placement_status(read, namespaces=None, errors=(RuntimeError,)):
    raw = read(['get', 'nodes'])['items']
    nodes = {n['metadata']['name']: node_info(n) for n in raw}
    controllers = []
    for ns in namespaces or BATCH_DEPLOYMENTS:
        name = BATCH_DEPLOYMENTS[ns]
        item = {'namespace': ns, 'deployment': name, 'pods': [], 'verified': False}
        try:
            dep = read(['-n', ns, 'get', 'deployment.apps', name], optional=True)
            if dep:
                item = observed(read, dep, nodes)
            else:
                item['state'] = 'Not installed'
        except errors:
            item['state'] = 'Unknown: check read access or API connection'
        controllers.append(item)
    return {'operations_nodes': [n for n in sorted(nodes.values(), key=lambda x: x['name']) if n['role'] == OPS],
            'controllers': controllers}


def tolerates(spec, taint):
    return any((not t.get('effect') or t['effect'] == taint['effect']) and
               ((t.get('operator') == 'Exists' and (not t.get('key') or t['key'] == taint['key'])) or
                (t.get('operator', 'Equal') == 'Equal' and t.get('key') == taint['key']
                 and t.get('value', '') == taint.get('value', '')))
               for t in spec.get('tolerations', []))


def plan(read, namespaces, mode):
    nodes = read(['get', 'nodes'])['items']
    ops = [n for n in nodes if n['metadata'].get('labels', {}).get(ROLE) == OPS]
    if mode == OPS:
        for n in ops:
            info = node_info(n)
            if info['rdma'] or not info['shape'].startswith('VM.Standard.') or n['metadata']['labels'].get('kubernetes.io/arch') != 'amd64':
                raise ValueError(f"Conflicting operations label on {info['name']}: {', '.join(info['problems'])}")
        if not any(not node_info(n)['problems'] for n in ops):
            raise ValueError('No Ready, schedulable operations VM. Check the VM pool and its labels.')
    result = []
    for ns in namespaces:
        name = BATCH_DEPLOYMENTS[ns]
        dep = read(['-n', ns, 'get', 'deployment.apps', name], optional=True)
        if not dep:
            if len(namespaces) == 1:
                raise ValueError(f'{ns}/{name} is not installed.')
            continue
        spec = dep['spec']['template']['spec']
        selector = spec.get('nodeSelector', {})
        if selector.get(ROLE) not in (None, OPS):
            raise ValueError(f'{ns}/{name} already has a different {ROLE} selector. Review the installation.')
        if dep['spec'].get('paused') or dep['spec'].get('replicas', 1) < 1:
            raise ValueError(f'{ns}/{name} is paused or scaled to zero. Restore it before moving it.')
        if mode == OPS:
            if spec.get('nodeName'):
                raise ValueError(f'{ns}/{name} sets nodeName; review the installation before moving it.')
            if not any(not node_info(n)['problems']
                       and all(n['metadata']['labels'].get(k) == v for k, v in selector.items())
                       and all(tolerates(spec, t) for t in n.get('spec', {}).get('taints', [])
                               if t.get('effect') in ('NoSchedule', 'NoExecute')) for n in ops):
                raise ValueError(f'No Ready operations VM matches the existing selectors and hard taints for {ns}/{name}.')
        value = OPS if mode == OPS else None
        change = selector.get(ROLE) != value
        # An optimistic concurrency check prevents overwriting a Deployment changed after review.
        patch = {'metadata': {'resourceVersion': dep['metadata']['resourceVersion']},
                 'spec': {'template': {'spec': {'nodeSelector': {ROLE: value}}}}} if change else None
        result.append((ns, name, patch))
    if not result:
        raise ValueError('Neither optional controller is installed. Install the controllers you need, then run placement.')
    return result


class Client:
    def __init__(self, context):
        self.context = context

    def run(self, args, timeout=42):
        limit = 190 if timeout > 180 else 30
        p = subprocess.run(['kubectl', '--context', self.context, f'--request-timeout={limit}s', *args],
                           text=True, capture_output=True, timeout=timeout, check=False)
        if p.returncode:
            raise RuntimeError((p.stderr or p.stdout or 'kubectl failed').strip()[-1500:])
        return p.stdout

    def read(self, args, optional=False):
        text = self.run([*args, *(['--ignore-not-found=true'] if optional else []), '-o', 'json'])
        return json.loads(text) if text.strip() else {}


def apply(client, items, mode):
    def patch(ns, name, body, dry=False):
        client.run(['-n', ns, 'patch', 'deployment.apps', name, '--type=merge', '-p', json.dumps(body),
                    *(['--dry-run=server'] if dry else []), '-o', 'name'])
    for ns, name, body in items:
        if body:
            patch(ns, name, body, dry=True)
    for ns, name, body in items:
        if body:
            patch(ns, name, body)
        print(f'Checking rollout: {ns}/{name}', flush=True)
        client.run(['-n', ns, 'rollout', 'status', 'deployment/'+name, '--timeout=180s'], timeout=200)
        detail = placement_status(client.read, [ns])['controllers'][0]
        live = detail['pods']
        if mode == OPS and not detail['verified'] or mode == 'shared' and (
                detail['state'] != 'Shared scheduling' or not live or len(live) != detail.get('desired') or not all(p['ready'] for p in live)):
            raise ValueError(f'{ns}/{name}: placement could not be verified; run --mode status and inspect events.')
        print('Ready:', ', '.join(f"{p['name']} on {p['node']}" for p in live), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['status', OPS, 'shared'], default='status')
    parser.add_argument('--controller', choices=['all', *NAMES], default='all')
    parser.add_argument('--context', help='Kubernetes context (defaults to current context)')
    parser.add_argument('--apply', action='store_true', help='Apply and verify the previewed placement')
    args = parser.parse_args()
    if args.apply and args.mode == 'status':
        parser.error('--apply requires --mode operations or --mode shared')
    selected = list(BATCH_DEPLOYMENTS) if args.controller == 'all' else [NAMES[args.controller]]
    try:
        context = args.context or subprocess.check_output(['kubectl', 'config', 'current-context'],
                                                          text=True, timeout=10).strip()
        if not context:
            raise ValueError('No active Kubernetes context.')
        print('Kubernetes context:', context, flush=True)
        client = Client(context)
        if args.mode == 'status':
            print(json.dumps(placement_status(client.read, selected), indent=2))
            return
        items = plan(client.read, selected, args.mode)
        for ns in selected:
            if not any(n == ns for n, _, _ in items):
                print(f'{ns}/{BATCH_DEPLOYMENTS[ns]}: not installed; skipped.')
        for ns, name, body in items:
            print(f"{ns}/{name}: " + ('unchanged' if not body else
                  f'set {ROLE}={OPS}' if args.mode == OPS else f'remove {ROLE}'), flush=True)
        if args.apply:
            apply(client, items, args.mode)
        else:
            print('Preview only. Repeat with --apply to change placement.')
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError) as exc:
        sys.exit(f'Placement stopped: {exc}')


if __name__ == '__main__':
    main()
