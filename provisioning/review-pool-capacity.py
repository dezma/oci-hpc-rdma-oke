#!/usr/bin/env python3
"""Check additional workers by AD, shape and VM size. Runs no Terraform or OKE changes."""
import argparse
import collections
import gzip
import io
import json
import re
import subprocess
import sys
from pathlib import Path


def demand(target, current, default_ad):
    def read(pool):
        n=pool['workers']
        shape = pool['shape']
        if (type(n) is not int or not 0 <= n <= 64 or not isinstance(shape, str) or
                not re.fullmatch(r'(?:BM\.[A-Za-z0-9.]+|VM\.(?:Standard|Optimized)[A-Za-z0-9.]+)',shape)
                or 'GPU' in shape.upper() or shape.endswith('.Micro')):
            raise ValueError('Each pool needs a supported CPU worker shape and a worker count from 0 through 64.')
        ad=pool.get('ad') or default_ad
        if not isinstance(ad,str) or not ad.strip():raise ValueError('Supply the tenancy-prefixed availability domain.')
        if shape.startswith('VM.') and shape.endswith('.Flex'):
            size = tuple(pool.get(key) for key in ('ocpus','memory_in_gbs'))
            if not all(type(v) in (int,float) and v >= 1 and int(v) == v for v in size):
                raise ValueError('Supply known positive whole ocpus and memory_in_gbs per worker for '+shape+'.')
            return (ad, shape, *map(int, size)), n
        return (ad,shape),n
    out=collections.Counter()
    for key,pool in target.items():
        group,want=read(pool)
        same,old=read(current[key]) if key in current else (None,0)
        add=max(0,want-(old if group==same else 0))
        if add:out[group]+=add
    return out


def assess(data, ad, shape, needed, size=()):
    if data.get('availability-domain')!=ad:raise ValueError('OCI returned a different availability domain.')
    rows=[r for r in data.get('shape-availabilities',[]) if r.get('instance-shape')==shape and not r.get('fault-domain')
          and (not size or tuple((r.get('instance-shape-config') or {}).get(k) for k in ('ocpus','memory-in-gbs')) == tuple(size))]
    if len(rows)!=1: return 'UNKNOWN',None
    status=rows[0].get('availability-status')
    count=rows[0].get('available-count')
    if count is not None and (type(count) is not int or count<0):return 'UNKNOWN',None
    if status in ('OUT_OF_HOST_CAPACITY','UNAVAILABLE') or (count is not None and count<needed):return 'INSUFFICIENT',count
    if status!='AVAILABLE' or count is None:return 'UNKNOWN',count
    return 'AVAILABLE',count


def read_plan(source):
    """The plan can contain sensitive values: only return selected pool fields to the caller."""
    limit = 20_000_000
    raw = source.read(limit + 1)
    if raw.startswith(b'\x1f\x8b') and len(raw) <= limit:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as file:
            raw = file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Plan exceeds 20 MB.')
    try:
        return json.loads(raw)
    except (ValueError, UnicodeError):
        raise ValueError('Supply the JSON output of a successful Terraform plan.') from None


def plan_targets(doc, compartment):
    changes = doc.get('resource_changes') if isinstance(doc, dict) else None
    if not isinstance(changes, list) or doc.get('errored') or doc.get('complete') is False:
        raise ValueError('An error-free, complete Terraform plan is required.')
    gone = [r['address'] for r in changes if r.get('mode') == 'managed'
            and 'delete' in r['change']['actions']]
    if gone:
        raise ValueError('This plan deletes or replaces resources. Review it separately: ' + ', '.join(gone))
    targets, before, rows = {}, {}, []
    for r in changes:
        if r.get('mode') != 'managed' or r.get('type') != 'oci_containerengine_node_pool':
            continue
        key = None
        if r['address'] == 'oci_containerengine_node_pool.rdma':
            key = 'primary'
        else:
            m = re.fullmatch(r'oci_containerengine_node_pool\.workload\["([a-z][a-z0-9-]*)"\]', r['address'])
            if m:
                key = m[1]
        if key is None:  # Exclude the management/controller pool.
            continue
        def details(value):
            config = value['node_config_details']
            if value.get('compartment_id') != compartment or len(config)!=1:
                raise ValueError('Check the compartment and node configuration for ' + key)
            placements = config[0]['placement_configs']
            if len(placements)!=1 or not placements[0].get('availability_domain'):
                raise ValueError('Missing a single known AD for ' + key)
            pool = {'shape':value['node_shape'], 'ad':placements[0]['availability_domain'], 'workers':config[0]['size']}
            if pool['shape'].startswith('VM.') and pool['shape'].endswith('.Flex'):
                cfg = value.get('node_shape_config') or []
                if len(cfg)!=1: raise ValueError('Missing VM size in the plan for '+key)
                pool.update(ocpus=cfg[0].get('ocpus'),memory_in_gbs=cfg[0].get('memory_in_gbs'))
            demand({key:pool}, {}, None)  # validate even for unchanged or empty pools
            return pool
        change = r['change']
        targets[key] = details(change['after'])
        if change.get('before'):
            before[key] = details(change['before'])
        rows.append({'pool':key, **targets[key], 'action':','.join(change['actions'])})
    if 'primary' not in targets:
        raise ValueError('No primary workload pool in this plan. Use the complete main stack plan.')
    return targets, before, rows


def main():
    p=argparse.ArgumentParser(description=__doc__)
    src=p.add_mutually_exclusive_group(required=True)
    src.add_argument('--plan',help='Terraform plan JSON path, or - to read from OCI CLI via stdin')
    src.add_argument('--pools',type=Path,help='Advanced: JSON map of additional pools')
    p.add_argument('--current',type=Path,help='Current map with provisioned worker counts. Same format as --pools.')
    p.add_argument('--primary-shape');p.add_argument('--primary-target',type=int);p.add_argument('--primary-current',type=int,default=0)
    p.add_argument('--primary-ocpus',type=int);p.add_argument('--primary-memory-in-gbs',type=int)
    p.add_argument('--compartment',required=True);p.add_argument('--region',required=True);p.add_argument('--ad')
    p.add_argument('--auth',choices=['instance_principal','api_key','security_token','instance_obo_user'],default=None,
                   help='Omit to use the configured OCI CLI authentication, including Cloud Shell.')
    a=p.parse_args()
    rows=[]
    if a.plan:
        if any(x is not None for x in (a.primary_shape, a.primary_target, a.primary_ocpus, a.primary_memory_in_gbs)) or a.primary_current:p.error('The plan already includes the primary pool.')
        if a.plan=='-': doc=read_plan(sys.stdin.buffer)
        else:
            with open(a.plan,'rb') as stream: doc=read_plan(stream)
        target,current,rows=plan_targets(doc,a.compartment)
        if a.current:
            counts=json.loads(a.current.read_text())
            if not isinstance(counts,dict) or set(counts)-set(target):p.error('Observed overrides must refer to named pools in the plan.')
            current.update(counts)
    else:
        if not a.ad:p.error('--ad is required with --pools.')
        target=json.loads(a.pools.read_text()); current=json.loads(a.current.read_text()) if a.current else {}
        if 'primary' in target or 'primary' in current:p.error('Use the primary options to include the first pool.')
        if a.primary_shape or a.primary_target is not None:
            if not a.primary_shape or a.primary_target is None:p.error('Supply both --primary-shape and --primary-target.')
            target['primary']={'shape':a.primary_shape,'workers':a.primary_target}
            current['primary']={'shape':a.primary_shape,'workers':a.primary_current}
            if a.primary_ocpus is not None or a.primary_memory_in_gbs is not None:
                if not (a.primary_shape.startswith('VM.') and a.primary_shape.endswith('.Flex')):
                    p.error('Primary sizing is only for a Flex VM.')
                for pools in (target,current):
                    pools['primary'].update(ocpus=a.primary_ocpus,memory_in_gbs=a.primary_memory_in_gbs)
    results=[]
    for (ad,shape,*size),needed in sorted(demand(target,current,a.ad).items()):
        request={'instanceShape':shape}
        if size:request['instanceShapeConfig']={'ocpus':size[0],'memoryInGBs':size[1]}
        args=['oci','compute','compute-capacity-report','create','--region',a.region,'--compartment-id',a.compartment,
              '--availability-domain',ad,'--shape-availabilities',json.dumps([request]),'--output','json','--no-retry']
        if a.auth:args+=['--auth',a.auth]
        row={'ad':ad,'shape':shape,'additional_workers':needed}
        if size:row.update(ocpus=size[0],memory_in_gbs=size[1])
        try:
            cmd=subprocess.run(args,capture_output=True,text=True,timeout=90)
            if cmd.returncode:raise ValueError(cmd.stderr.strip()[-1000:] or 'OCI CLI reported an error.')
            data=json.loads(cmd.stdout)['data']
            if data.get('compartment-id')!=a.compartment:raise ValueError('Unexpected report compartment.')
            status,count=assess(data,ad,shape,needed,size)
            row.update(status=status,available_count=count,checked_at=data.get('time-created'))
        except (KeyError,ValueError,OSError,subprocess.TimeoutExpired) as exc:row.update(status='UNKNOWN',available_count=None,detail=str(exc))
        results.append(row)
    print(json.dumps({'workload_node_pools':rows,'reports':results,'note':'AD snapshots do not reserve hosts or confirm Compute Cluster placement or quota.'},indent=2))
    return 1 if any(r['status']=='INSUFFICIENT' for r in results) else 2 if any(r['status']=='UNKNOWN' for r in results) else 0


if __name__=='__main__':
    try:sys.exit(main())
    except (ValueError,OSError,KeyError,TypeError,EOFError) as exc:sys.exit(str(exc))
