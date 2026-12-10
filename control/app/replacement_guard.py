"""Verify this replacement's admission protection using server-side dry runs."""
import json
import subprocess
from time import monotonic, sleep

from .diagnostics import sanitize_output
from .provider_base import ProviderError

NAMESPACE = 'oke-rdma-diagnostics'
TIMEOUT = 30


def denial_message(guard):
    return f'OKE_RDMA_REPLACEMENT_GUARD: {guard} is protecting this worker'


def _probes(op, image, legacy_binding):
    core = f'/api/v1/namespaces/{NAMESPACE}'
    dra = f'/apis/resource.k8s.io/v1/namespaces/{NAMESPACE}'
    name = 'rdma-probe-' + op['id'][:16]
    meta = {'name': name, 'namespace': NAMESPACE}
    binding = {'apiVersion': 'v1', 'kind': 'Binding', 'metadata': meta,
               'target': {'apiVersion': 'v1', 'kind': 'Node', 'name': op['node_name']}}
    claim = {'devices': {'requests': [{'name': 'rdma', 'exactly': {'deviceClassName': 'dra.net'}}]}}
    pod = {'apiVersion': 'v1', 'kind': 'Pod', 'metadata': meta,
           'spec': {'nodeName': op['node_name'], 'automountServiceAccountToken': False,
                    'securityContext': {'runAsNonRoot': True, 'seccompProfile': {'type': 'RuntimeDefault'}},
                    'containers': [{'name': 'probe', 'image': image or 'registry.k8s.io/pause:3.10',
                                    'securityContext': {'allowPrivilegeEscalation': False, 'capabilities': {'drop': ['ALL']}}}]}}
    probes = [('Pod', core + '/pods', pod),
              ('Pod binding', f'{core}/pods/{name}/binding', binding),
              ('ResourceClaim', dra + '/resourceclaims', {'apiVersion': 'resource.k8s.io/v1', 'kind': 'ResourceClaim', 'metadata': meta, 'spec': claim}),
              ('ResourceClaimTemplate', dra + '/resourceclaimtemplates', {'apiVersion': 'resource.k8s.io/v1', 'kind': 'ResourceClaimTemplate', 'metadata': meta, 'spec': {'spec': claim}})]
    if legacy_binding:
        probes.append(('Legacy binding', core + '/bindings', binding))
    return probes


def _detail(value):
    return sanitize_output(value.strip() or 'No error detail returned by Kubernetes.', max_bytes=700)[0]


def _legacy_binding(provider, timeout):
    res = provider.kubectl(['get', '--raw', '/api/v1'], timeout=timeout, check=False)
    if res.returncode:
        raise ProviderError(_detail(res.stderr))
    data = json.loads(res.stdout)
    if not isinstance(data, dict) or data.get('kind') != 'APIResourceList' or data.get('groupVersion') != 'v1' or not isinstance(data.get('resources'), list):
        raise ProviderError('Kubernetes did not return the core v1 resource list.')
    creates = {r['name'] for r in data['resources'] if 'create' in r['verbs']}
    if not {'pods', 'pods/binding'} <= creates:
        raise ProviderError('Kubernetes did not advertise CREATE on pods and pods/binding.')
    return 'bindings' in creates


def _probe(provider, guard, path, doc, timeout):
    # Raw POSTs bypass kubectl's discovery choice for Binding. The API server
    # receives dryRun=All on every POST, including the scheduler subresource.
    res = provider.kubectl(['create', '--raw', path + '?dryRun=All', '-f', '-'],
                           stdin=json.dumps(doc), timeout=timeout, check=False)
    if not res.returncode:
        return 'admitted', 'Kubernetes accepted the dry run.'
    errors = [line for line in res.stderr.splitlines() if not line.lstrip().startswith('Warning:')]
    expected = f"ValidatingAdmissionPolicy '{guard}' with binding '{guard}' denied request: {denial_message(guard)}"
    if any(expected in line.replace('"', "'") for line in errors):
        return 'verified', 'Denied by this replacement policy.'
    return 'unverified', _detail('\n'.join(errors))


def prove(provider, op, save):
    deadline = monotonic() + TIMEOUT
    checks = {}
    report = op['guard_checks'] = {'attempts': 0, 'checks': checks}
    probes = None
    while monotonic() < deadline:
        report['attempts'] += 1
        if probes is None:
            try:
                legacy = _legacy_binding(provider, min(5, max(0.01, deadline - monotonic())))
                probes = _probes(op, provider.s.rdma_tools_image, legacy)
                checks.pop('API discovery', None)
                checks.update({name: {'status': 'pending'} for name, _, _ in probes})
            except (ProviderError, OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
                checks['API discovery'] = {'status': 'unverified', 'detail': _detail(str(exc))}
        checked = set()
        for name, path, doc in probes or ():
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            try:
                status, detail = _probe(provider, op['guard'], path, doc, min(5, remaining))
            except (OSError, subprocess.TimeoutExpired, ProviderError) as exc:
                status, detail = 'unverified', _detail(str(exc))
            checks[name] = {'status': status, 'detail': detail}
            checked.add(name)
        for name, _, _ in probes or ():
            if name not in checked and checks[name]['status'] == 'verified':
                checks[name] = {'status': 'pending', 'detail': 'Time expired before this check in the final pass.'}
        save(op)
        if probes and len(checked) == len(probes) and all(row['status'] == 'verified' for row in checks.values()):
            return
        remaining = deadline - monotonic()
        if remaining > 0:
            sleep(min(2, remaining))
    failures = [f"{name}: {row.get('detail', 'time expired before this check')}" for name, row in checks.items()
                if row['status'] != 'verified']
    raise ProviderError('Admission denial not proven. ' + (failures[0] if failures else 'Timed out checking the policy.'))
