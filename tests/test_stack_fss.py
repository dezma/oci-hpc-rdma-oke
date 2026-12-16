"""Keep the stack-admin and automatic bindings identical and exercise partial upgrades."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from app import shared_storage as storage
from app.config import Settings

ROOT = Path(__file__).resolve().parents[1]
HANDLE = 'ocid1.filesystem.oc1.test.example:192.0.2.10:/benchmarks'


class Cluster:
    def __init__(self, namespace='hpc-workloads'):
        self.s = Settings(cluster_id='cluster', workload_namespace=namespace)
        self.objects = {}
        self.writes = []
        self.desired = dict(cluster='cluster', namespace=namespace, handle=HANDLE)

    def kubectl(self, args, **kwargs):
        if args[0] == 'create':
            obj = json.loads(kwargs['stdin'])
            key = obj['kind'].lower()
            assert key not in self.objects
            obj['metadata']['uid'] = key+'-uid'
            self.objects[key] = obj
            self.writes.append(key)
            return SimpleNamespace(stdout='')
        kind = args[args.index('get')+1]
        if kind == 'persistentvolumeclaim':
            assert args[:2] == ['-n', self.s.workload_namespace]
        return SimpleNamespace(stdout=json.dumps(self.objects[kind]) if kind in self.objects else '')


@pytest.mark.parametrize('namespace',['hpc-workloads','rdma-workloads'])
def test_fresh_partial_and_bound_storage(namespace):
    cluster = Cluster(namespace)
    pv, pvc = storage.binding(cluster.s, cluster.desired)
    source = (ROOT/'terraform/operator/shared-storage.yaml.tftpl').read_text()
    admin = list(yaml.safe_load_all(source.replace('${namespace}', namespace)
                                    .replace('${jsonencode(handle)}', json.dumps(HANDLE))))
    assert admin == [pv, pvc]
    storage.reconcile(cluster, cluster.desired)
    assert cluster.writes == ['persistentvolume','persistentvolumeclaim']
    del cluster.objects['persistentvolumeclaim']
    storage.reconcile(cluster, cluster.desired)
    cluster.objects['persistentvolume']['spec']['claimRef']['uid'] = 'persistentvolumeclaim-uid'
    storage.reconcile(cluster, cluster.desired)
    assert cluster.writes == ['persistentvolume','persistentvolumeclaim','persistentvolumeclaim']


@pytest.mark.parametrize('change', ['handle', 'pvc', 'released', 'old-uid', 'terminating'])
def test_preserves_other_or_retired_bindings(change):
    c = Cluster()
    storage.reconcile(c, c.desired)
    if change == 'handle':
        c.desired['handle'] = HANDLE.replace('/benchmarks','/other')
    if change == 'pvc':
        del c.objects['persistentvolume']
        c.objects['persistentvolumeclaim']['spec']['volumeName'] = 'existing-volume'
    if change == 'released':
        c.objects['persistentvolume']['status'] = {'phase':'Released'}
    if change == 'old-uid':
        c.objects['persistentvolume']['spec']['claimRef']['uid'] = 'stale'
    if change == 'terminating':
        c.objects['persistentvolumeclaim']['metadata']['deletionTimestamp'] = 'now'
    before = deepcopy(c.objects)
    with pytest.raises(ValueError):
        storage.reconcile(c, c.desired)
    assert c.objects == before and len(c.writes) == 2


@pytest.mark.parametrize('desired', [dict(cluster='other'), dict(namespace='other'),
    dict(handle=HANDLE.replace('192.0.2.10','999.1.1.1')), dict(handle=HANDLE+'/../other')])
def test_rejects_wrong_target(desired):
    c = Cluster()
    with pytest.raises(ValueError):
        storage.reconcile(c, {**c.desired, **desired})
    assert not c.objects


def test_no_writes_in_demo_restricted_and_unconfigured_stacks(monkeypatch):
    def unexpected(*args):
        pytest.fail('Unexpected external request')
    monkeypatch.setattr(storage,'get_provider',unexpected)
    monkeypatch.setattr(storage,'desired_storage',unexpected)
    for settings in (Settings(mode='demo'), Settings(operator_kubernetes_access_mode='least_privilege_rbac')):
        monkeypatch.setattr(storage, 'load_settings', lambda: settings)
        storage.sync()
    monkeypatch.setattr(storage, 'load_settings', lambda: Settings())
    monkeypatch.setattr(storage,'desired_storage',lambda: None)
    storage.sync()


def test_form_modes_and_reader():
    s=yaml.safe_load((ROOT/'terraform/schema.yaml').read_text())
    choices=s['variables']['shared_storage']
    assert choices['default']=='Disabled'
    assert choices['enum']==['Disabled','Use an existing export','Create a new file system']
    for k in ['file_system_id','mount_ip','export_path']:
        assert s['variables']['fss_existing_'+k]['visible']=={'eq':['${shared_storage}',choices['enum'][1]]}
    role, binding = yaml.safe_load_all((ROOT/'terraform/operator/fss-reader.yaml.tftpl').read_text())
    assert role['rules']==[dict(apiGroups=[''],resources=['persistentvolumeclaims'],resourceNames=['hpc-fss'],verbs=['get'])]
    assert binding['subjects'][0]['name']=='${operator_group}'


def test_new_export_keeps_operator_launch_metadata_independent():
    import hcl2

    from hcl2.utils import SerializationOptions

    document = hcl2.loads((ROOT / 'terraform/operator.tf').read_text(),
                          serialization_options=SerializationOptions(strip_string_quotes=True))
    instance = next(resource['oci_core_instance']['operator'] for resource in document['resource']
                    if 'oci_core_instance' in resource)
    assert set(instance['metadata']) == {'user_data'}
    assert 'fss_' not in instance['metadata']['user_data']
    assert instance['extended_metadata'] == '${local.fss_metadata}'
