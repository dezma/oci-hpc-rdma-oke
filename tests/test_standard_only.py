"""Exercise the same Console conditions, node reads and scaling guard used in a deployment."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from app.capacity import Capacity
from app.config import Settings
from app.provider import LiveProvider, ProviderError
from test_cpu_pools import node, E6, A4

ROOT = Path(__file__).resolve().parents[1]


def visible(expr, inputs):
    if isinstance(expr, str) and expr.startswith('${'):
        return inputs[expr[2:-1]]
    if not isinstance(expr, dict):
        return expr
    [(op, args)] = expr.items()
    assert op in {'eq', 'ge', 'and', 'or', 'not'}
    assert len(args) == (1 if op == 'not' else 2)  # OCI ORM Boolean grammar
    args = [visible(arg, inputs) for arg in args]
    if op == 'eq': return args[0] == args[1]
    if op == 'ge': return args[0] >= args[1]
    if op == 'and': return all(args)
    if op == 'or': return any(args)
    return not args[0]


def test_console_all_standard_and_mixed_pool_paths():
    schema = yaml.safe_load((ROOT/'terraform/schema.yaml').read_text())
    fields = schema['variables']
    data = {k: v.get('default') for k, v in fields.items()}
    def shown():
        return {key for g in schema['variableGroups'] if visible(g.get('visible', True), data)
                for key in g['variables'] if visible(fields[key].get('visible', True), data)}
    data.update(worker_profile='Non-RDMA', workload_pool_count=2, primary_manual_shape=True)
    active = shown()
    assert {'primary_shape_name', 'pool_02_shape'} <= active
    assert {'primary_ocpus','primary_memory_in_gbs','pool_02_ocpus','pool_02_memory_in_gbs'} <= active
    assert not {'node_shape', 'pool_02_shape_name', 'ubuntu_release', 'hpc_custom_image_ocid',
                'pool_02_image_ocid', 'create_nodepool_compute_cluster_policy',
                'create_capacity_compartment_policy', 'create_capacity_tenancy_policy'} & active
    for i in range(2, 17):
        p = f'pool_{i:02}'
        data.update(workload_pool_count=i)
        data[p+'_manual_shape'] = True
        active = shown()
        assert p+'_shape_name' in active and p+'_shape' not in active
        assert {p+'_ocpus',p+'_memory_in_gbs'} <= active
        assert 'ubuntu_release' not in active
        data[p+'_network'] = 'RDMA'
        assert {'ubuntu_release', 'create_nodepool_compute_cluster_policy', p+'_image_ocid'} <= shown()
        assert not ({p+'_ocpus',p+'_memory_in_gbs'} & shown())
        data['workload_pool_count'] = i-1
        assert 'ubuntu_release' not in shown()  # stale hidden row
        data[p+'_network'] = 'Non-RDMA'
    data.update(worker_profile='RDMA', primary_manual_shape=False)
    assert {'node_shape', 'ubuntu_release', 'hpc_custom_image_ocid'} <= shown()
    assert not {'primary_ocpus','primary_memory_in_gbs'} & shown()
    data.update(worker_profile='Non-RDMA', show_legacy_fabric_settings=True)
    assert 'ubuntu_release' not in shown()
    data['additional_worker_pools']='{"older":{"type":"RDMA"}}'
    assert 'ubuntu_release' in shown()
    for key in ['node_shape']+[f'pool_{i:02}_shape' for i in range(2,17)]:
        assert fields[key]['dependsOn'] == {'compartmentId': '${compartment_ocid}'}


def cpu_provider(monkeypatch, tmp_path, nodes, fabric=False):
    monkeypatch.setattr('app.provider.STATE_DIR', tmp_path)
    provider = LiveProvider(Settings(mode='live', cluster_id='cluster', fabric_configured=fabric,
                                     owning_stack_ocid='stack'))
    def get(args, **kw):
        # No ResourceClaim, DeviceClass, OCI or on-host tools available.
        assert args[:3] == ['get', 'nodes', '-l'] and args[4:] == ['-o', 'json'], args
        assert args[3] in ('oci-rdma=true', 'hpc.oke.dev/network=standard')
        result = nodes if args[3].endswith('=standard') else []
        return SimpleNamespace(stdout=json.dumps({'items':result}), stderr='', returncode=0)
    monkeypatch.setattr(provider, 'kubectl', get)
    return provider


def test_two_cpu_pools_need_no_fabric_for_inventory_or_readiness(monkeypatch, tmp_path):
    rows = [node('x86', E6), node('arm', A4)]
    provider = cpu_provider(monkeypatch, tmp_path, rows)
    env = provider.environment()
    assert env['standard_deployment'] and env['owning_stack_ocid']=='stack'
    assert {w['arch'] for w in env['standard_workers']} == {'amd64', 'arm64'}
    assert provider.preflight()['blocking']==0
    with pytest.raises(ProviderError, match='no RDMA workload pool'):
        provider.install_dranet()
    rows[0]['spec']['unschedulable']=True
    assert provider.preflight()['blocking']==1
    rows.clear()
    assert provider.environment()['standard_deployment'] and provider.preflight()['blocking']==1


def test_pending_mixed_pools_keep_fabric_workflow(monkeypatch, tmp_path):
    provider = cpu_provider(monkeypatch, tmp_path, [], fabric=True)
    assert not provider.environment()['standard_deployment']


def test_owning_stack_is_navigation_only_without_primary_rdma(monkeypatch, tmp_path):
    provider = cpu_provider(monkeypatch, tmp_path, [])
    cap = Capacity(provider, tmp_path, gateway=Mock())
    cap.connection.write_text(json.dumps({'stack_id': 'stale-stack'}))
    status=cap.status()
    assert not status['configured'] and status['stack_id']=='stack'
    with pytest.raises(ProviderError, match='no primary RDMA pool'):
        cap.verify_stack('stack')
    assert not cap.gateway.mock_calls
