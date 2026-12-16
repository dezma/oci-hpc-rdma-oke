"""Bind stack-selected OCI File Storage on the private cluster using the operator identity."""
import http.client
import ipaddress
import json
import re

from .config import load_settings
from .provider import get_provider


def desired_storage():
    # Fetch only this public configuration key. Older stacks omit it.
    connection = http.client.HTTPConnection('169.254.169.254', timeout=2)
    try:
        connection.request('GET', '/opc/v2/instance/metadata/oke_hpc_fss',
                           headers={'Authorization': 'Bearer Oracle'})
        response = connection.getresponse()
        if response.status == 404:
            return None
        if response.status != 200:
            raise ValueError(f'OCI instance metadata returned HTTP {response.status}')
        return json.loads(response.read(4096))
    finally:
        connection.close()


def binding(settings, desired):
    if desired.get('cluster') != settings.cluster_id or desired.get('namespace') != settings.workload_namespace:
        raise ValueError('Stack storage belongs to a different cluster or workload namespace')
    handle = desired['handle']
    filesystem, ip, path = handle.split(':', 2)
    ipaddress.IPv4Address(ip)
    if (not re.fullmatch(r'ocid1\.filesystem\.[a-z0-9-]+\.[a-z0-9-]+\.[A-Za-z0-9]+', filesystem)
            or not re.fullmatch(r'/([A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*)?', path)
            or {'..', '.'}.intersection(path.split('/'))):
        raise ValueError('Invalid OCI File Storage handle in stack configuration')
    claim = {'namespace': settings.workload_namespace, 'name': 'hpc-fss'}
    common = {'storageClassName': '', 'accessModes': ['ReadWriteMany'], 'volumeMode': 'Filesystem'}
    capacity = {'storage': '50Gi'}
    pv = {'apiVersion': 'v1', 'kind': 'PersistentVolume', 'metadata': {'name': 'oke-hpc-fss'},
          'spec': {**common, 'capacity': capacity, 'persistentVolumeReclaimPolicy': 'Retain',
                   'claimRef': claim, 'csi': {'driver': 'fss.csi.oraclecloud.com', 'volumeHandle': handle}}}
    pvc = {'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': claim,
           'spec': {**common, 'volumeName': pv['metadata']['name'], 'resources': {'requests': capacity}}}
    return pv, pvc


def matches(expected, live):
    # Kubernetes adds defaults, a UID to claimRef and binding metadata.
    if isinstance(expected, dict):
        return isinstance(live, dict) and all(matches(v, live.get(k)) for k, v in expected.items())
    return expected == live


def reconcile(provider, desired):
    pv, pvc = binding(provider.s, desired)
    existing = []
    for item in (pv, pvc):
        meta = item['metadata']
        scope = ['-n', meta['namespace']] if 'namespace' in meta else []
        raw = provider.kubectl([*scope, 'get', item['kind'].lower(), meta['name'],
                                '--ignore-not-found', '-o', 'json'], timeout=12).stdout
        current = json.loads(raw) if raw.strip() else None
        if current and (current['metadata'].get('deletionTimestamp')
                        or current.get('status', {}).get('phase') in ('Lost', 'Released', 'Failed')
                        or not matches(item, current)):
            raise ValueError(f"{item['kind']} {meta['name']} already exists with a conflicting binding or state")
        existing.append(current)
    if existing[0]:
        uid = existing[0]['spec']['claimRef'].get('uid')
        if uid and (not existing[1] or existing[1]['metadata']['uid'] != uid):
            raise ValueError('Persistent volume is reserved for a previous claim UID')
    for item, current in zip((pv, pvc), existing):
        if current is None:
            provider.kubectl(['create', '-f', '-'], stdin=json.dumps(item), timeout=12)


def sync():
    settings = load_settings()
    if settings.mode != 'live' or settings.operator_kubernetes_access_mode != 'iam_admin':
        return
    desired = desired_storage()
    if desired is not None:
        reconcile(get_provider(settings), desired)
