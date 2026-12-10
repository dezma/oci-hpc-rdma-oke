"""Controller image selection and migration. Terraform CLI tests need no OCI account or providers."""
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
TF = (ROOT/'terraform/operations-pool.tf').read_text()
spec = importlib.util.spec_from_file_location('pool_overlay', ROOT/'provisioning/overlay-operations-pool.py')
overlay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(overlay)
AD = 'example:AD-1'
SHAPE = 'VM.Standard.E5.Flex'
STACK = 'ocid1.ormstack.oc1.example'


def source(n, name):
    return {'source_type': 'IMAGE', 'image_id': 'ocid1.image.oc1.example.'+str(n), 'source_name': name}


ol8 = source(1, 'Oracle-Linux-8.10-2026.09.18-0-OKE-1.36.4-99')
ol8_newer = source(2, 'Oracle-Linux-8.10-Gen2-2026.09.18-0-OKE-1.36.4-100')
ol8_incompatible = source(3, 'Oracle-Linux-8.10-2026.10.23-1-OKE-1.36.4-120')
ol9 = source(4, 'Oracle-Linux-9.8-2026.09.18-0-OKE-1.36.4-1923')
wrong_names = ['Oracle-Linux-8.10-2026.10.10-0', 'Oracle-Linux-8.10-aarch64-2026.10.10-0-OKE-1.36.4-200',
               'Oracle-Linux-8.10-Gen2-GPU-2026.10.10-0-OKE-1.36.4-200',
               'Oracle-Linux-8.10-2026.10.10-0-OKE-1.36.40-200', 'Custom-'+ol8['source_name']]


def state(image):
    data = {'id': image['image_id'], 'display_name': image['source_name']}
    pool = {'node_shape': SHAPE, 'kubernetes_version': 'v1.36.4',
            'node_config_details': [{'placement_configs': [{'availability_domain': AD}]}],
            'node_source_details': [{'image_id': image['image_id']}]}
    return {'version': 4, 'outputs': {'unrelated': 'DO_NOT_PACKAGE_THIS'}, 'resources': [
        {'mode': 'data', 'type': 'oci_core_image', 'name': 'operations', 'instances': [{'attributes': data}]},
        {'mode': 'managed', 'type': 'oci_containerengine_node_pool', 'name': 'operations',
         'instances': [{'index_key': 0, 'attributes': pool}]}]}


class ControllerImageTest(unittest.TestCase):
    def test_form_and_production_name_filter(self):
        form = yaml.safe_load((ROOT/'terraform/schema.yaml').read_text())['variables']
        self.assertEqual(form['operations_os_version']['enum'], ['Oracle Linux 8', 'Oracle Linux 9'])
        self.assertIs(form['operations_image_ocid']['visible'], False)
        pattern = re.search(r'operations_pattern\s*=\s*"(.+)"', TF)[1]
        pattern = pattern.replace('${local.operations_major}', '8').replace(
            '${replace(local.operations_patch, ".", "[.]")}', '1[.]36[.]4')
        self.assertEqual(re.fullmatch(pattern, ol8_newer['source_name']).groups(), ('-Gen2','2026.09.18','0','100'))
        for name in wrong_names+[ol9['source_name']]:
            with self.subTest(name=name):
                self.assertIsNone(re.fullmatch(pattern, name))

    def test_migration_from_recorded_pool_keeps_exact_pin_and_family(self):
        read = lambda args: state(ol9)
        seed = overlay.recorded_image(STACK, read)
        self.assertEqual(seed, {'os':'Oracle Linux 9', 'image_id':ol9['image_id'], 'name':ol9['source_name'],
                                'shape':SHAPE, 'ad':AD})
        with tempfile.TemporaryDirectory() as tmp:
            base, out = (Path(tmp)/n for n in ('old.zip','new.zip'))
            original_tf = b'known previous pool'
            old_form = {'variables':{k:{} for k in overlay.PREVIOUS_FIELDS}, 'version':'my-stack',
                        'variableGroups':[{'title':'Original label', 'variables':sorted(overlay.PREVIOUS_FIELDS)}]}
            with zipfile.ZipFile(base, 'w') as z:
                z.writestr(overlay.PAYLOAD, b'my-unmodified-payload')
                z.writestr(overlay.NEW, original_tf)
                z.writestr('versions.tf', '\n'.join(overlay.NEEDED))
                z.writestr('schema.yaml', yaml.safe_dump(old_form))
            with patch.object(overlay, 'PREVIOUS_POOL_SHA', hashlib.sha256(original_tf).hexdigest()), \
                 patch.object(overlay, 'recorded_image', return_value=seed):
                overlay.build(base, out, stack_id=STACK)
            with zipfile.ZipFile(out) as z:
                self.assertEqual(z.read(overlay.PAYLOAD), b'my-unmodified-payload')
                self.assertEqual(json.loads(z.read(overlay.SEED)), seed)
                self.assertEqual(yaml.safe_load(z.read('schema.yaml'))['variables']['operations_os_version']['default'],
                                 'Oracle Linux 9')
                self.assertFalse(any(b'DO_NOT_PACKAGE_THIS' in z.read(p) for p in z.namelist()))
            with self.assertRaisesRegex(ValueError, 'customized'):
                overlay.build(base, Path(tmp)/'custom.zip', stack_id=STACK)

    def test_empty_ambiguous_or_incompatible_state(self):
        self.assertIsNone(overlay.recorded_image(STACK, lambda _: {'version':4,'resources':[]}))
        with self.assertRaisesRegex(ValueError, 'stack-id'):
            overlay.recorded_image(None)
        st = state(ol8)
        st['resources'][1]['instances'] *= 2
        with self.assertRaisesRegex(ValueError, 'ambiguous'):
            overlay.recorded_image(STACK, lambda _:st)
        st = state(source(5, wrong_names[2]))
        with self.assertRaisesRegex(ValueError, 'supported'):
            overlay.recorded_image(STACK, lambda _:st)


@unittest.skipUnless(shutil.which('terraform'), 'requires Terraform CLI (no OCI connection needed)')
class TerraformPinTest(unittest.TestCase):
    def test_select_pin_scale_change_profile_and_empty_catalog(self):
        # Exercise the production HCL and real terraform_data lifecycle. Replace only OCI reads.
        module = re.sub(r'^(data "[^"]+" "[^"]+"|resource "oci_containerengine_node_pool" "operations"|output "operations_pool_id") \{\n.*?^\}\n',
                        '', TF, flags=re.M|re.S)
        for ref, stub in {
                'data.oci_containerengine_node_pool_option.operations[0].sources[*]':'var.sources[*]',
                'length(data.oci_core_shapes.operations_candidate[id].shapes) > 0':'contains(var.compatible_ids, id)',
                'data.oci_core_image.operations_saved[0].display_name':'var.saved_name'}.items():
            self.assertIn(ref,module)
            module = module.replace(ref,stub)
        module += '''
variable "sources" { type = list(object({source_name=string,image_id=string,source_type=string})) }
variable "compatible_ids" { type = list(string) }
variable "saved_name" { default = "" }
variable "availability_domain" { type = string }
variable "kubernetes_version" { type = string }
'''
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'main.tf').write_text(module)
            def cli(*args, code=0):
                p = subprocess.run(['terraform', *args], cwd=root, text=True, capture_output=True, timeout=60,
                                   env={**os.environ,'CHECKPOINT_DISABLE':'1','TF_IN_AUTOMATION':'1'})
                self.assertEqual(p.returncode,code,p.stdout+p.stderr)
                return p.stdout+p.stderr
            catalog = [ol8, ol8_newer, ol8_incompatible, ol9]+[source(10+i,n) for i,n in enumerate(wrong_names)]
            inputs = dict(create_operations_pool=False, operations_os_version='Oracle Linux 8', sources=catalog,
                          availability_domain=AD, kubernetes_version='v1.36.4',
                          compatible_ids=[s['image_id'] for s in catalog if s != ol8_incompatible])
            def configure(**changes):
                inputs.update(changes)
                (root/'test.auto.tfvars.json').write_text(json.dumps(inputs))
            configure()
            cli('init','-backend=false','-input=false','-no-color')
            cli('apply','-auto-approve','-input=false','-no-color')
            self.assertEqual(cli('output','-raw','operations_worker_image_id'),ol8_newer['image_id'])
            configure(operations_node_count=2,compatible_ids=[s['image_id'] for s in catalog])
            cli('plan','-detailed-exitcode','-input=false','-no-color')  # newer compatible build is now offered
            configure(sources=[])
            cli('plan','-detailed-exitcode','-input=false','-no-color')  # previous build is no longer listed
            configure(operations_os_version='Oracle Linux 9')
            self.assertIn('No matching x86 CPU OKE worker image',cli('plan','-no-color',code=1))
            configure(sources=catalog)
            cli('apply','-auto-approve','-no-color')
            self.assertEqual(cli('output','-raw','operations_worker_image_id'),ol9['image_id'])
            configure(operations_node_count=0)
            self.assertIn('Keep at least one management worker',cli('plan','-no-color',code=1))
            configure(operations_node_count=1)
            # Adopt an existing image even when a newer one is offered, then switch OS deliberately.
            (root/overlay.SEED).write_text(json.dumps(overlay.recorded_image(STACK,lambda _:state(ol8))))
            configure(operations_os_version='Oracle Linux 8',sources=catalog)
            cli('apply','-auto-approve','-no-color')
            self.assertEqual(cli('output','-raw','operations_worker_image_id'),ol8['image_id'])
