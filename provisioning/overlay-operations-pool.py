#!/usr/bin/env python3
"""Add or upgrade the required management pool in a deployed project ORM, keeping its operator payload."""
import argparse
import json
import os
from hashlib import sha256
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile
import zipfile

import yaml

ROOT = Path(__file__).resolve().parents[1] / 'terraform'
BUDGET = 10_000_000
NEW = 'operations-pool.tf'
PAYLOAD = 'operator/payload/oke-hpc-control.tar.gz'
SEED = 'operations-image-seed.json'
PREVIOUS_POOL_SHA = 'e4094f497170136727ce3a19bd313880790ea3474fa6d409eb892208e818c1f5'
PREVIOUS_FIELDS = {'create_operations_pool', 'operations_node_count', 'operations_shape', 'operations_image_ocid'}
IMAGE_OUTPUTS = ('operations_worker_image_name', 'operations_worker_image_id')
# The add-on uses only these existing root resource addresses/inputs.
NEEDED = ('resource "oci_containerengine_cluster" "this"', 'resource "oci_containerengine_node_pool" "rdma"',
          'resource "oci_core_subnet" "private"', 'resource "oci_core_network_security_group" "oke_internal"',
          'variable "compartment_ocid"', 'variable "availability_domain"', 'variable "name_prefix"',
          'variable "kubernetes_version"')


def cli_json(args):
    # State can contain secrets. Keep it in memory; don't print or package the response.
    proc = subprocess.run(['oci', *args], capture_output=True, timeout=120)
    if proc.returncode:
        raise ValueError('OCI lookup failed. Check the selected region, stack OCID and read permissions. No overlay was written.')
    return json.loads(proc.stdout)


def recorded_image(stack_id, read=cli_json):
    if not stack_id or not re.fullmatch(r'ocid1[.]ormstack[.][a-zA-Z0-9._-]+', stack_id):
        raise ValueError('Upgrading an existing operations pool needs --stack-id for the stack that supplied this ZIP.')
    state = read(['resource-manager', 'stack', 'get-stack-tf-state', '--stack-id', stack_id, '--file', '-'])
    if state.get('version') != 4 or not isinstance(state.get('resources'), list):
        raise ValueError('Expected Terraform state v4 with a resource list. No overlay was written.')

    def instances(mode, kind):
        return [i for r in state['resources'] if not r.get('module') and
                (r.get('mode'), r.get('type'), r.get('name')) == (mode, kind, 'operations')
                for i in r.get('instances', [])]

    pools = instances('managed', 'oci_containerengine_node_pool')
    if not pools:
        return None
    if len(pools) != 1 or pools[0].get('index_key') != 0 or pools[0].get('deposed'):
        raise ValueError('The recorded controller pool is ambiguous. Resolve pending pool changes first.')
    pool = pools[0]['attributes']
    sources = pool.get('node_source_details') or []
    placements = (pool.get('node_config_details') or [{}])[0].get('placement_configs') or []
    image_id = sources[0].get('image_id', '') if len(sources) == 1 else ''
    if not re.fullmatch(r'ocid1[.]image[.][a-zA-Z0-9._-]+', image_id) or len(placements) != 1:
        raise ValueError('Cannot identify one controller image and availability domain in the recorded pool.')
    names = {i['attributes']['display_name'] for i in instances('data', 'oci_core_image')
             if i.get('attributes', {}).get('id') == image_id and i['attributes'].get('display_name')}
    name = names.pop() if len(names) == 1 else read([
        'compute', 'image', 'get', '--image-id', image_id, '--query', 'data."display-name"', '--output', 'json'])
    match = re.fullmatch(r'Oracle-Linux-([89])[.][0-9]+(?:-Gen2)?-\d{4}[.]\d{2}[.]\d{2}-\d+-OKE-(\d+[.]\d+[.]\d+)-\d+', str(name))
    if not match or match[2] != str(pool.get('kubernetes_version', '')).removeprefix('v'):
        raise ValueError('The recorded image does not match a supported Oracle Linux CPU OKE build and the pool patch. No overlay was written.')
    return {'os': 'Oracle Linux '+match[1], 'name': name, 'image_id': image_id,
            'shape': pool['node_shape'], 'ad': placements[0]['availability_domain']}


def build(base, destination, root=ROOT, stack_id=None):
    if destination.exists() or destination.resolve() == base.resolve():
        raise ValueError('Choose a new output filename. The original stack ZIP must be kept.')
    if base.stat().st_size > BUDGET:
        raise ValueError('Original ZIP exceeds the project ORM budget.')
    with zipfile.ZipFile(base) as z:
        members = z.infolist()
        if sum(x.file_size for x in members) > BUDGET or len(members) > 300:
            raise ValueError('Original configuration exceeds the supported size or file count.')
        files = {}
        for entry in members:
            name = entry.filename
            if (PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts or
                    chr(92) in name or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError('Unsafe archive member.')
            if entry.is_dir():
                continue
            if name != PurePosixPath(name).as_posix() or name in files:
                raise ValueError('Noncanonical or duplicate archive member.')
            files[name] = z.read(entry)
    candidates={PAYLOAD, 'operator/payload/oke-rdma-control.tar.gz'} & files.keys()
    if len(candidates) != 1 or not {'schema.yaml', 'versions.tf'}.issubset(files):
        raise ValueError('Expected the deployed ORM ZIP with schema.yaml and its operator payload at the stack root.')
    payload=candidates.pop()
    upgrading = NEW in files
    if SEED in files or (upgrading and sha256(files[NEW]).hexdigest() != PREVIOUS_POOL_SHA):
        raise ValueError('An existing operations pool configuration is already current or customized; it was not overwritten.')
    config = '\n'.join(v.decode() for k, v in files.items() if k.endswith('.tf') and '/' not in k and k != NEW)
    new_tf = (root/NEW).read_bytes()
    template = yaml.safe_load((root/'schema.yaml').read_text())
    pool_groups = [g for g in template['variableGroups'] if 'create_operations_pool' in g.get('variables', [])]
    if len(pool_groups) != 1:
        raise ValueError('Expected one controller node pool group in the project schema.')
    group = pool_groups[0]
    keys = group['variables']
    old = yaml.safe_load(files['schema.yaml'])
    if any(m not in config for m in NEEDED):
        raise ValueError('The original stack does not contain the expected OKE cluster, subnet, NSG or inputs; no overlay was written.')
    if upgrading:
        old_groups = [g for g in old['variableGroups'] if 'create_operations_pool' in g.get('variables', [])]
        if len(old_groups) != 1 or set(old_groups[0]['variables']) != PREVIOUS_FIELDS or not PREVIOUS_FIELDS <= old['variables'].keys():
            raise ValueError('The existing controller form has been customized. Review the change manually.')
        old['variableGroups'].remove(old_groups[0])
        for k in PREVIOUS_FIELDS:
            del old['variables'][k]
    if (any(k in old['variables'] or f'variable "{k}"' in config for k in keys)
            or any(g.get('title') == group['title'] or set(keys).intersection(g.get('variables', []))
                   for g in old['variableGroups'])
            or any(o in old.get('outputs', {}) or f'output "{o}"' in config for o in IMAGE_OUTPUTS)
            or 'resource "terraform_data" "operations_image_pin"' in config
            or 'resource "oci_containerengine_node_pool" "operations"' in config):
        raise ValueError('An operations-pool configuration already exists; review the original stack.')
    seed = recorded_image(stack_id) if upgrading else None
    if seed:
        template['variables']['operations_os_version']['default'] = seed['os']
    old['variableGroups'].append(group)
    old['variables'].update({k:template['variables'][k] for k in keys})
    old.setdefault('outputs', {}).update({k:template['outputs'][k] for k in IMAGE_OUTPUTS})
    # Retain every other schema setting, including original display names, version and defaults.
    replacement = yaml.safe_dump(old, sort_keys=False, allow_unicode=True).encode()
    updated = {**files, 'schema.yaml': replacement, NEW: new_tf}
    if seed:
        updated[SEED] = (json.dumps(seed, indent=2)+'\n').encode()
    if sum(map(len, updated.values())) > BUDGET:
        raise ValueError('Expanded configuration exceeds the project ORM budget.')
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        staged = Path(tmp)/'candidate.zip'
        with zipfile.ZipFile(staged, 'w', zipfile.ZIP_DEFLATED) as out:
            for k, v in updated.items():
                out.writestr(k, v)
        with zipfile.ZipFile(staged) as out:
            if (staged.stat().st_size > BUDGET or out.testzip() or set(out.namelist()) != set(updated)
                    or any(out.read(k) != v for k, v in updated.items())):
                raise ValueError('Output archive verification failed.')
        # Link in the same directory atomically without overwriting an existing file.
        os.link(staged, destination)
    return {'output': str(destination), 'controller_configuration': 'upgraded' if upgrading else 'added',
            'recorded_image': seed, 'updated': 'schema.yaml',
            'preserved_payload_sha256': sha256(files[payload]).hexdigest()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('deployed_orm', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--stack-id', help='Existing Resource Manager stack OCID; read its recorded controller image when upgrading an existing pool definition.')
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.deployed_orm, args.output, stack_id=args.stack_id), indent=2))
    except (OSError, KeyError, ValueError, subprocess.TimeoutExpired, zipfile.BadZipFile, yaml.YAMLError) as exc:
        parser.exit(1, f'Overlay not created: {exc}\n')
