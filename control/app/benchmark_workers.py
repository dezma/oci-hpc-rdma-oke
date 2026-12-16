"""Identify pods sharing a benchmark worker using live Kubernetes owner references."""
from collections import defaultdict
from functools import lru_cache
from subprocess import TimeoutExpired

from .provider_base import ProviderError


# The exception is per experiment and applies only to these two Deployment identities.
from .controller_placement import BATCH_DEPLOYMENTS


def controller_ref(obj, kind):
    owners = [r for r in obj.get('metadata', {}).get('ownerReferences', []) if r.get('controller') is True]
    if len(owners) == 1:
        ref = owners[0]
        if ref.get('apiVersion') == 'apps/v1' and ref.get('kind') == kind and ref.get('name') and ref.get('uid'):
            return ref
    return {}


def matches_ref(obj, namespace, ref):
    meta = obj.get('metadata', {})
    return (bool(ref) and obj.get('apiVersion') == 'apps/v1' and obj.get('kind') == ref['kind']
            and meta.get('namespace') == namespace and meta.get('name') == ref['name']
            and meta.get('uid') == ref['uid'] and not meta.get('deletionTimestamp'))


def controller_spec(spec):
    """Recognize a single management process, including registry mirrors in its Deployment."""
    containers = spec.get('containers', [])
    if (len(containers) != 1 or spec.get('initContainers') or spec.get('ephemeralContainers') or
            spec.get('resourceClaims') or any(spec.get(k) for k in ('hostNetwork', 'hostPID', 'hostIPC'))):
        return None
    c = containers[0]
    resources = c.get('resources', {})
    if (not c.get('image') or not c.get('name') or resources.get('claims') or
            any('/' in key for field in ('requests', 'limits') for key in resources.get(field, {}))):
        return None
    return (spec.get('serviceAccountName') or 'default', c['name'], c['image'], c.get('command', []), c.get('args', []))


def occupants(provider, pods, worker_names):
    """Return blockers and verified controllers per node; cache reads only within this snapshot."""
    by_node = defaultdict(lambda: {'blockers': [], 'controllers': []})

    @lru_cache(maxsize=128)
    def lookup(namespace, kind, name):
        try:
            return provider._json(['-n', namespace, 'get', kind + '.apps', name])
        except (ProviderError, OSError, TimeoutExpired, ValueError):
            return {}

    for pod in pods:
        meta, spec, status = pod.get('metadata', {}), pod.get('spec', {}), pod.get('status', {})
        node, ns = spec.get('nodeName'), meta.get('namespace', '')
        if node not in worker_names or ns == 'kube-system' or status.get('phase') in ('Succeeded', 'Failed'):
            continue
        row = by_node[node]
        name = meta.get('name') or '(unnamed pod)'
        deployment_name = BATCH_DEPLOYMENTS.get(ns)
        rs_ref = controller_ref(pod, 'ReplicaSet')
        if not deployment_name or not rs_ref or not rs_ref['name'].startswith(deployment_name + '-'):
            row['blockers'].append(f'Workload pod: {ns}/{name}.')
            continue
        rs = lookup(ns, 'replicaset', rs_ref['name'])
        dep_ref = controller_ref(rs, 'Deployment')
        if not matches_ref(rs, ns, rs_ref) or dep_ref.get('name') != deployment_name:
            row['blockers'].append(f'Cannot verify the controller for {ns}/{name}. Check ReplicaSet ownership and read access in {ns}.')
            continue
        dep = lookup(ns, 'deployment', deployment_name)
        if not matches_ref(dep, ns, dep_ref):
            row['blockers'].append(f'Cannot verify {ns}/{deployment_name} for pod {name}. Check Deployment ownership and read access in {ns}.')
            continue
        signature = controller_spec(spec)
        templates = [x.get('spec', {}).get('template', {}).get('spec', {}) for x in (rs, dep)]
        if (not meta.get('uid') or meta.get('deletionTimestamp') or status.get('phase') != 'Running'
                or not any(x.get('type') == 'Ready' and x.get('status') == 'True' for x in status.get('conditions', []))
                or not signature or any(controller_spec(t) != signature for t in templates)):
            row['blockers'].append(f'Pod {ns}/{name} is not a Ready, single-container controller matching its current Deployment.')
            continue
        row['controllers'].append({'namespace': ns, 'deployment': deployment_name, 'deployment_uid': dep_ref['uid'],
                                   'pod': name, 'pod_uid': meta['uid'], 'image': spec['containers'][0]['image']})
    for row in by_node.values():
        row['blockers'].sort()
        row['controllers'].sort(key=lambda c: (c['namespace'], c['pod']))
    return by_node
