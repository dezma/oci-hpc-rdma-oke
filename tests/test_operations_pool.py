"""Exercise controller placement, the retained stack payload, and RDMA-only capacity boundaries."""
from contextlib import redirect_stdout
from copy import deepcopy
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import zipfile

import yaml
from app import controller_placement as place, capacity
from app.provider_base import BaseProvider, ProviderError
from app.replacement import Replacement

ROOT = Path(__file__).resolve().parents[1]
READY = {'conditions': [{'type': 'Ready', 'status': 'True'}]}


def node(name, ops=True):
    labels = ({place.ROLE: place.OPS, 'node.kubernetes.io/instance-type': 'VM.Standard.E5.Flex'} if ops
              else {'oci-rdma': 'true', 'oke-rdma-mode': 'dranet', 'node.kubernetes.io/instance-type': 'BM.Optimized3.36'})
    return {'metadata': {'name': name, 'labels': {**labels, 'kubernetes.io/arch': 'amd64'}},
            'spec': {'providerID': 'oci://ocid1.instance.test.' + name}, 'status': deepcopy(READY)}


def ref(kind, name, uid):
    return {'apiVersion': 'apps/v1', 'kind': kind, 'name': name, 'uid': uid, 'controller': True}


class FakeKube:
    def __init__(self):
        self.nodes = [node('vm1'), node('rdma1', False)]
        self.controllers, self.calls = {}, []
        self.fail_dry = self.pending = None
        for ns, name in place.BATCH_DEPLOYMENTS.items():
            self.controllers[ns] = {'metadata': {'name': name, 'namespace': ns, 'uid': name+'-uid', 'resourceVersion': '1'},
                'spec': {'replicas': 1, 'selector': {'matchLabels': {'app': name}},
                         'template': {'spec': {'nodeSelector': {'kubernetes.io/arch': 'amd64'}}}}}

    def read(self, args, optional=False):
        if args == ['get', 'nodes']:
            return {'items': self.nodes}
        ns, resource = args[1], args[3]
        dep = self.controllers.get(ns)
        if resource == 'deployment.apps':
            return deepcopy(dep) if dep else {}
        name = dep['metadata']['name']
        if resource == 'pods':
            pin = dep['spec']['template']['spec']['nodeSelector'].get(place.ROLE)
            where = 'vm1' if pin == place.OPS else 'rdma1'
            return {'items': [{'metadata': {'name': name+s, 'ownerReferences': [ref('ReplicaSet', name+s, s)]},
                               'spec': {'nodeName': where}, 'status': READY} for s in ('-real', '-unrelated')]}
        if resource == 'replicaset.apps':
            suffix = args[4][len(name):]
            return {'metadata': {'uid': suffix, 'ownerReferences': [
                ref('Deployment', name, name+'-uid' if suffix == '-real' else 'another-deployment-uid')]}}
        raise AssertionError(args)

    def run(self, args, timeout=42):
        self.calls.append(args)
        ns = args[1]
        if 'patch' in args:
            if '--dry-run=server' in args:
                if ns == self.fail_dry:
                    raise RuntimeError('dry-run denied')
                return
            body = json.loads(args[args.index('-p')+1])
            dep = self.controllers[ns]
            assert body['metadata']['resourceVersion'] == dep['metadata']['resourceVersion']
            dep['metadata']['resourceVersion'] = '2'
            value = body['spec']['template']['spec']['nodeSelector'][place.ROLE]
            selector = dep['spec']['template']['spec']['nodeSelector']
            if value is None:
                selector.pop(place.ROLE)
            else:
                selector[place.ROLE] = value
        elif 'rollout' in args and ns == self.pending:
            raise RuntimeError('rollout timed out')


class ControllerPlacementTest(unittest.TestCase):
    def setUp(self):
        self.kube = FakeKube()
        self.both = list(place.BATCH_DEPLOYMENTS)

    def planned(self, mode='operations'):
        return place.plan(self.kube.read, self.both, mode)

    def applying(self, mode='operations'):
        with redirect_stdout(io.StringIO()):
            place.apply(self.kube, self.planned(mode), mode)

    def test_preview_no_writes_apply_both_verify_exact_owners_and_rollback(self):
        k = self.kube
        items = self.planned()
        self.assertFalse(k.calls)
        self.assertEqual([p['spec']['template']['spec'] for _, _, p in items],
                         [{'nodeSelector': {place.ROLE: 'operations'}}]*2)
        before = place.placement_status(k.read)
        self.assertEqual([c['pods'][0]['pool'] for c in before['controllers']], ['RDMA']*2)
        self.applying()
        statuses = place.placement_status(k.read)
        self.assertTrue(all(x['verified'] and len(x['pods']) == 1 for x in statuses['controllers']))
        self.assertEqual([n['name'] for n in statuses['operations_nodes']], ['vm1'])
        self.assertTrue(all(body is None for _, _, body in self.planned()))
        self.applying('shared')
        for d in k.controllers.values():
            self.assertEqual(d['spec']['template']['spec']['nodeSelector'], {'kubernetes.io/arch': 'amd64'})

    def test_dry_run_all_before_first_write_and_stop_if_rollout_fails(self):
        self.kube.fail_dry = self.both[1]
        with self.assertRaisesRegex(RuntimeError, 'dry-run denied'):
            self.applying()
        self.assertTrue(all('--dry-run=server' in c for c in self.kube.calls))
        self.kube.fail_dry = None
        self.kube.pending = self.both[0]
        with self.assertRaisesRegex(RuntimeError, 'rollout timed out'):
            self.applying()
        self.assertNotIn(place.ROLE, self.kube.controllers[self.both[1]]['spec']['template']['spec']['nodeSelector'])

    def test_refuse_bad_labels_no_target_and_taint_mismatch(self):
        self.kube.nodes[1]['metadata']['labels'][place.ROLE] = place.OPS
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            self.planned()
        self.kube.nodes = self.kube.nodes[:1]
        self.kube.nodes[0]['spec']['unschedulable'] = True
        with self.assertRaisesRegex(ValueError, 'No Ready'):
            self.planned()
        self.kube.nodes[0]['spec']['unschedulable'] = False
        self.kube.nodes[0]['spec']['taints'] = [{'key':'dedicated', 'effect':'NoSchedule', 'value':'other'}]
        with self.assertRaisesRegex(ValueError, 'hard taints'):
            self.planned()
        self.assertFalse(self.kube.calls)

    def test_does_not_overwrite_other_role_or_pretend_missing_means_denied(self):
        self.kube.controllers.pop(self.both[0])
        self.assertEqual(len(self.planned()),1)
        self.assertEqual(place.placement_status(self.kube.read)['controllers'][0]['state'], 'Not installed')
        with self.assertRaisesRegex(ValueError, 'not installed'):
            place.plan(self.kube.read, self.both[:1], 'operations')
        spec = self.kube.controllers[self.both[1]]['spec']['template']['spec']
        spec['nodeSelector'][place.ROLE] = 'other'
        with self.assertRaisesRegex(ValueError, 'different'):
            self.planned('shared')
        def restricted(args, optional=False):
            if 'deployment.apps' in args:
                raise RuntimeError('Forbidden')
            return self.kube.read(args, optional)
        self.assertTrue(all(c['state'].startswith('Unknown') for c in place.placement_status(restricted)['controllers']))

    def test_rdma_inventory_scale_to_zero_and_wrong_pool_id(self):
        provider = BaseProvider(SimpleNamespace())
        rdma, vm = self.kube.nodes[1], self.kube.nodes[0]
        provider.kubectl = Mock(return_value=SimpleNamespace(stdout=json.dumps({'items':[rdma]})))
        cap = object.__new__(capacity.Capacity)
        cap.p = provider
        self.assertEqual(cap.members({'nodes':[]}), [])
        self.assertEqual(cap.members({'nodes':[{'id':'ocid1.instance.test.rdma1','lifecycle_state':'ACTIVE'}]}), [rdma])
        self.assertEqual(cap.members({'nodes':[{'id':'ocid1.instance.test.vm1','private_ip':'rdma1'}]}), [])
        provider.kubectl.assert_called_with(['get','nodes','-l','oci-rdma=true','-o','json'])
        vm['metadata']['labels']['oci-rdma'] = 'true'
        provider.kubectl.return_value.stdout = json.dumps({'items':[rdma,vm]})
        with self.assertRaisesRegex(ProviderError, 'Conflicting'):
            cap.members({'nodes':[]})
        replace = object.__new__(Replacement)
        replace.p = SimpleNamespace(_json=lambda _:vm)
        with self.assertRaisesRegex(ProviderError, 'managed Dranet'):
            replace.selected('vm1', {'nodes':[]})
        with self.assertRaises(ProviderError):
            capacity.validate_plan({'resource_changes':[{'address':'oci_containerengine_node_pool.operations[0]',
                'change':{'actions':['update']}}]}, 'ocid1.nodepool.test.rdma', 2, 0)

    def test_scale_in_protects_controllers_on_rdma_but_allows_operations_vm(self):
        cap = object.__new__(capacity.Capacity)
        rdma = self.kube.nodes[1]
        pod = {'metadata': {'name':'mpi-controller', 'namespace':'mpi-operator'},
               'spec': {'nodeName':'vm1'}, 'status':{'phase':'Running'}}
        cap.members = Mock(return_value=[rdma])
        cap.no_active_oke = Mock()
        cap.partial_reconciliation = Mock(return_value=False)
        def read(args):
            return {'items': [pod] if 'pods' in args else []}
        cap.p = SimpleNamespace(inventory=lambda:{'claims':[]}, _json=read)
        pool = {'lifecycle_state':'ACTIVE', 'node_config_details':{'size':1},
                'node_eviction_node_pool_settings':{'eviction_grace_duration':'PT60M',
                    'is_force_delete_after_grace_duration':False}}
        self.assertEqual(cap.checks(pool,0),[rdma])
        pod['spec']['nodeName']='rdma1'
        with self.assertRaisesRegex(ProviderError, 'idle RDMA pool'):
            cap.checks(pool,0)

    def test_schema_default_and_independent_pool_bindings(self):
        schema = yaml.safe_load((ROOT/'terraform/schema.yaml').read_text())
        self.assertIs(schema['variables']['create_operations_pool']['visible'], False)
        self.assertEqual(schema['variables']['operations_node_count']['minimum'], 1)
        self.assertNotIn('visible', schema['variables']['operations_node_count'])
        ops = (ROOT/'terraform/operations-pool.tf').read_text()
        self.assertIn('size    = var.operations_node_count', ops)
        self.assertRegex(ops, r'resource "oci_containerengine_node_pool" "operations" \{\s*(?:#[^\n]+\n\s*)?count\s*=\s*1\s*\n')
        self.assertNotIn('var.create_operations_pool', ops)
        for field in ('var.node_count','compute_cluster_id','managed_node_cloud_init','hpc_custom_image_ocid'):
            self.assertNotIn(field, ops)
        for field in ('oci-rdma', 'oke-rdma-mode'):
            self.assertNotIn('key   = "'+field+'"', ops)
        self.assertRegex((ROOT/'terraform/operator.tf').read_text(), r'node_pool_id\s+= local\.rdma_enabled \? oci_containerengine_node_pool\.rdma\.id : ""')

    def test_overlay_preserves_every_other_file_and_old_schema_values(self):
        spec = spec_from_file_location('ops_overlay', ROOT/'provisioning/overlay-operations-pool.py')
        mod = module_from_spec(spec); spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as directory:
            base, output = (Path(directory)/x for x in ('before.zip','after.zip'))
            baseline = {'schemaVersion':'1.1.0', 'variables':{'node_count':{'title':'RDMA workers'}},
                        'variableGroups':[{'title':'Workers','variables':['node_count']}], 'version':'local-build'}
            original = {'schema.yaml':yaml.safe_dump(baseline).encode(),'versions.tf':b'',
                        'infra.tf':'\n'.join(mod.NEEDED).encode(), mod.PAYLOAD:b'private-existing-payload',
                        'operator/cloud-init.sh.tftpl':b'original operator bootstrap'}
            with zipfile.ZipFile(base, 'w') as z:
                for k,v in original.items(): z.writestr(k,v)
            proof = mod.build(base,output)
            self.assertEqual(proof['preserved_payload_sha256'],sha256(original[mod.PAYLOAD]).hexdigest())
            with zipfile.ZipFile(output) as z:
                self.assertEqual(set(z.namelist()),set(original)|{mod.NEW})
                for k,v in original.items():
                    if k!='schema.yaml': self.assertEqual(z.read(k),v)
                s=yaml.safe_load(z.read('schema.yaml'))
                for k in s['variableGroups'].pop()['variables']: del s['variables'][k]
                self.assertEqual(set(s.pop('outputs')), set(mod.IMAGE_OUTPUTS))
                self.assertEqual(baseline,s)
            legacy='operator/payload/oke-rdma-control.tar.gz'
            for both in (False,True):
                other=Path(directory)/('ambiguous.zip' if both else 'legacy.zip')
                target=other.with_suffix('.out.zip')
                with zipfile.ZipFile(other,'w') as z:
                    for k,v in original.items():
                        if k!=mod.PAYLOAD or both:z.writestr(k,v)
                    z.writestr(legacy,original[mod.PAYLOAD])
                if both:
                    with self.assertRaisesRegex(ValueError,'operator payload'):mod.build(other,target)
                    self.assertFalse(target.exists())
                else:
                    self.assertEqual(mod.build(other,target)['preserved_payload_sha256'],proof['preserved_payload_sha256'])
                    with zipfile.ZipFile(target) as z:
                        self.assertIn(legacy,z.namelist());self.assertNotIn(mod.PAYLOAD,z.namelist())
            with self.assertRaisesRegex(ValueError, 'new output'):
                mod.build(base, output)
            with self.assertRaisesRegex(ValueError, 'existing operations pool'):
                mod.build(output,Path(directory)/'duplicate.zip')
