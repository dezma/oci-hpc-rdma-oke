#!/usr/bin/env python3
"""List OKE CPU worker boot images for a pool and, on request, check Compute capacity."""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ARCHES = ('X86_64', 'AARCH64')
# Same supported Oracle Linux CPU worker name format and ranking as terraform/workload-pools.tf.
# Architecture comes from the OKE query, confirmed by Compute compatibility with the selected shape.
IMAGE_PATTERN = r'^Oracle-Linux-[89][.][0-9]+(-(Gen2|aarch64|ARM64))*-([0-9]{4}[.][0-9]{2}[.][0-9]{2})-([0-9]+)(-(Gen2|aarch64|ARM64))*-OKE-@PATCH@-([0-9]+)(-(aarch64|ARM64))?$'


def worker_pattern(version):
    if not re.fullmatch(r'v?[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('Use the full OKE Kubernetes patch, for example v1.36.4.')
    return re.compile(IMAGE_PATTERN.replace('@PATCH@', re.escape(version.lstrip('v'))))


def cpu_name(shape):
    return bool(re.fullmatch(r'(?:BM\.[A-Za-z0-9.]+|VM\.(?:Standard|Optimized)[A-Za-z0-9.]+)', shape)
                and 'GPU' not in shape.upper() and not shape.endswith('.Micro'))


def cpu_shapes(rows):
    return {s['shape']: s for s in rows if cpu_name(s.get('shape', '')) and s.get('gpus') == 0}


def catalog(options, shapes, all_shapes=False):
    # With --all keep OKE candidates visible even when Compute has no match in this AD.
    compute = cpu_shapes(shapes)
    offered = {s for s in options['shapes'] if cpu_name(s)}
    names = sorted(offered if all_shapes else offered.intersection(compute))
    return [dict(shape=n, oke_offered=True, compute_image_ad_match=n in compute,
                 ocpus=compute.get(n, {}).get('ocpus')) for n in names]


def image_catalog(options, shape, version, lookup):
    """lookup(image OCID) returns Compute shapes for that image, compartment and AD."""
    pattern = worker_pattern(version)
    offered = [a for a in options if shape in options[a]['shapes']]
    candidates = {}
    for arch in offered:
        for s in options[arch]['sources']:
            name, image = s.get('source-name') or '', s.get('image-id')
            match = pattern.fullmatch(name)
            if not image or s.get('source-type') != 'IMAGE' or not match:
                continue
            if arch == 'X86_64' and re.search(r'-(aarch64|arm64)(?:-|$)', name, re.I):
                continue
            candidates[arch, image] = (name, (match[3], int(match[4]), int(match[7]), arch, image))
    checks = {image: shape in cpu_shapes(lookup(image)) for image in sorted({i for _, i in candidates})}
    options_out = [dict(name=name, image_id=image, arch=arch)
                   for (arch, image), (name, rank) in sorted(candidates.items(), key=lambda x: x[1][1], reverse=True)
                   if checks[image]]
    if not offered:
        reason = 'shape_not_offered'
    elif not candidates:
        reason = 'no_oke_image_for_patch'
    elif not options_out:
        reason = 'no_image_for_shape_in_ad'
    elif len({row['arch'] for row in options_out}) != 1:
        reason = 'ambiguous_architecture'
    else:
        reason = 'matched'
    return dict(status=reason, shape_offered_for=offered, oke_candidate_count=len(candidates),
                image_options=options_out if reason == 'matched' else [])


def capacity(row, shape, sizing=None):
    matches = [s for s in row.get('shape-availabilities', [])
               if s.get('instance-shape') == shape and not s.get('fault-domain')
               and (not sizing or all((s.get('instance-shape-config') or {}).get(k) == n for k,n in sizing.items()))]
    if len(matches) != 1:
        return {'status':'UNKNOWN', 'available_count':None}
    return {'status':matches[0].get('availability-status') or 'UNKNOWN',
            'available_count':matches[0].get('available-count')}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for key in ('cluster', 'compartment', 'region', 'ad', 'image', 'shape', 'reference-pool', 'kubernetes-version'):
        p.add_argument('--' + key)
    p.add_argument('--arch', choices=ARCHES, help='Limit the lookup to one OKE CPU architecture')
    p.add_argument('--all', action='store_true', help='Also show OKE shapes without a Compute match in this AD')
    p.add_argument('--images-only', action='store_true', help='Print the compatible image list, without network or capacity details')
    p.add_argument('--capacity', action='store_true', help='Request a separate AD capacity report for --shape')
    p.add_argument('--ocpus', type=int, help='OCPUs per Flex VM for the capacity report')
    p.add_argument('--memory-in-gbs', type=int, help='GB of memory per Flex VM for the capacity report')
    p.add_argument('--auth', choices=['instance_principal','api_key','security_token','instance_obo_user'],
                   help='Default: instance principal on the operator, otherwise the current OCI CLI authentication')
    args = p.parse_args()
    if (args.images_only or args.capacity or args.image) and not args.shape:
        p.error('Use --shape to check images or capacity.')
    if args.images_only and args.capacity:
        p.error('Run the read-only --images-only lookup separately from --capacity.')
    flex = bool(args.shape and args.shape.startswith('VM.') and args.shape.endswith('.Flex'))
    if flex and args.capacity:
        if min(args.ocpus or 0, args.memory_in_gbs or 0) < 1:
            p.error('Flex capacity requires --ocpus and --memory-in-gbs per worker.')
    elif args.ocpus is not None or args.memory_in_gbs is not None:
        p.error('Sizing options are for --capacity with a Flex VM.')
    path = Path('/etc/oke-hpc-control/config.json')
    cfg = json.loads(path.read_text()) if path.is_file() else {}
    region = args.region or cfg.get('region')
    comp = args.compartment or cfg.get('compartment_id')
    cluster = args.cluster or cfg.get('cluster_id') or ('all' if args.kubernetes_version else None)
    if not (region and comp and cluster):
        p.error('Supply --region, --compartment and --cluster (use "all" before a cluster exists).')
    if cluster == 'all' and not args.kubernetes_version:
        p.error('--cluster all requires --kubernetes-version, including the patch.')
    if args.kubernetes_version:
        worker_pattern(args.kubernetes_version)
    auth = args.auth or ('instance_principal' if cfg else None)

    def oci(*cmd):
        flags = ['--auth', auth] if auth else []
        proc = subprocess.run(['oci', *cmd, *flags, '--region', region, '--output', 'json', '--no-retry'],
                              text=True, capture_output=True, timeout=90)
        if proc.returncode:
            raise ValueError('OCI ' + ' '.join(cmd[:3]) + ' failed: ' + proc.stderr.strip()[-1200:])
        return json.loads(proc.stdout)['data']

    ref = args.reference_pool or (cfg.get('node_pool_id') if cluster == cfg.get('cluster_id') else None)
    out = {}; ad = args.ad
    if ref and (not args.images_only or not ad):
        pool = oci('ce','node-pool','get','--node-pool-id',ref)
        if pool['cluster-id'] != cluster:
            raise ValueError('Reference pool belongs to a different cluster.')
        n = pool['node-config-details']; places = n.get('placement-configs') or []
        if not ad and len({x.get('availability-domain') for x in places}) == 1:
            ad = places[0]['availability-domain']
        out['reference_network'] = {'placement':places, 'worker_nsg_ids':n.get('nsg-ids'),
                                    'pod_network':n.get('node-pool-pod-network-option-details')}
    if not ad:
        p.error('Supply --ad with the full tenancy-prefixed availability domain shown on your stack.')
    version = args.kubernetes_version if cluster == 'all' else oci('ce','cluster','get','--cluster-id',cluster)['kubernetes-version']
    if args.kubernetes_version and version.lstrip('v') != args.kubernetes_version.lstrip('v'):
        p.error('--kubernetes-version differs from the existing cluster patch.')
    version = 'v' + version.lstrip('v')
    arches = [args.arch] if args.arch else ARCHES
    opts = {a: oci('ce','node-pool-options','get','--node-pool-option-id',cluster,
                   '--compartment-id',comp,'--node-pool-k8s-version',version,'--should-list-all-patch-versions','true',
                   '--node-pool-os-arch',a) for a in arches}
    cache = {}
    def lookup(image):
        if image not in cache:
            cache[image] = oci('compute','shape','list','--compartment-id',comp,'--availability-domain',ad,
                               '--all', *(['--image-id',image] if image else []))
        return cache[image]
    out.update(region=region, cluster=cluster, compartment=comp, availability_domain=ad, kubernetes=version)
    if args.shape:
        out.update(shape=args.shape, **image_catalog(opts,args.shape,version,lookup))
        if args.image:
            out['image_listed_by_oke'] = any(x['image_id'] == args.image for x in out['image_options'])
    if not args.images_only:
        names = {s for o in opts.values() for s in o['shapes']}
        if args.shape:
            shapes = cpu_shapes(lookup(args.image))
            out['shape_catalog'] = [dict(shape=args.shape, oke_offered=args.shape in names,
                                         compute_image_ad_match=args.shape in shapes, ocpus=shapes.get(args.shape,{}).get('ocpus'))]
        else:
            out['shape_catalog'] = catalog({'shapes':names}, lookup(None), args.all)
    if args.capacity:
        request = {'instanceShape':args.shape}
        sizing = None
        if flex:
            request['instanceShapeConfig'] = {'ocpus':args.ocpus, 'memoryInGBs':args.memory_in_gbs}
            sizing = {'ocpus':args.ocpus, 'memory-in-gbs':args.memory_in_gbs}
        try:
            report = oci('compute','compute-capacity-report','create','--compartment-id',comp,'--availability-domain',ad,
                         '--shape-availabilities',json.dumps([request]))
            out['capacity'] = capacity(report,args.shape,sizing)
        except (ValueError, subprocess.TimeoutExpired) as exc:
            out['capacity'] = {'status':'UNKNOWN', 'available_count':None, 'detail':str(exc)}
        out['capacity_note'] = 'Snapshot for this shape and AD; does not reserve hosts or check placement or quota.'
    print(json.dumps(out,indent=2))
    if (args.images_only and out['status'] != 'matched') or (args.image and not out['image_listed_by_oke']):
        return 2
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        sys.exit(str(e))
