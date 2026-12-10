"""Benchmark enrollment. A Kubernetes management node never becomes a CPU worker by inference."""
import re

POOL_LABEL = 'hpc.oke.dev/pool'
NETWORK_LABEL = 'hpc.oke.dev/network'
PILOT = {
    'BM.Standard.E6.Ax.192': ('AMD E6 Acceleron', 'amd64', 'amd'),
    'BM.Standard.A4.Ax.48': ('Arm A4 Acceleron', 'arm64', 'arm'),
    'BM.Standard4.Ax.120': ('Intel Standard4 Acceleron', 'amd64', 'intel'),
    'BM.Optimized3.36': ('Intel Optimized3', 'amd64', 'intel'),
}

INTEL = {'BM.Optimized3.36','BM.Standard4.Ax.120','BM.Standard3.64','BM.Standard2.52','BM.HPC2.36'}
def vendor_for(shape, arch):
    if arch == 'amd64' and re.fullmatch(r'(?:BM|VM)\.Standard\.E6\.[A-Za-z0-9.]+', shape):
        return 'zendnn'
    if arch == 'arm64' and re.fullmatch(r'(?:BM|VM)\.Standard\.A4\.[A-Za-z0-9.]+', shape):
        return 'ampere'
    if shape in INTEL and arch in ('amd64',''):
        return 'mkl'
    return ''


def disk_pressure(node):
    return any(condition.get('type') == 'DiskPressure' and condition.get('status') == 'True'
               for condition in node.get('status', {}).get('conditions', []))


def standard_row(node):
    meta=node['metadata']; labels=meta.get('labels',{}); info=node.get('status',{}).get('nodeInfo',{})
    pool=labels.get(POOL_LABEL,''); shape=labels.get('node.kubernetes.io/instance-type','')
    if (labels.get(NETWORK_LABEL)!='standard' or not pool or
            not re.fullmatch(r'(?:BM\.[A-Za-z0-9.]+|VM\.(?:Standard|Optimized)[A-Za-z0-9.]+)',shape) or
            'gpu' in shape.lower() or shape.endswith('.Micro')
            or labels.get('oci-rdma')=='true' or labels.get('oke-rdma-mode')=='dranet'
            or labels.get('oke-hpc-role')=='operations'):
        return None
    arch=info.get('architecture',''); problems=[]
    if arch not in ('amd64','arm64') or info.get('operatingSystem')!='linux':
        problems.append('Select a Linux amd64 or arm64 worker.')
    expected = (PILOT[shape][1] if shape in PILOT else
                'arm64' if re.match(r'^VM\.Standard\.A\d+\.', shape) else
                'amd64' if re.match(r'^VM\.Standard\.E\d+\.', shape) else labels.get('kubernetes.io/arch'))
    if expected and arch!=expected:
        problems.append('Worker architecture disagrees with the selected shape.')
    if not meta.get('uid') or not info.get('bootID'):
        problems.append('Worker identity is incomplete.')
    if any(t.get('effect') in ('NoSchedule','NoExecute') for t in node.get('spec',{}).get('taints',[])):
        problems.append('Worker has a scheduling taint. Choose an available worker.')
    return dict(name=meta['name'],uid=meta.get('uid',''),boot_id=info.get('bootID',''),
                shape=shape,kernel=info.get('kernelVersion',''),zone=labels.get('topology.kubernetes.io/zone',''),
                arch=arch,pool=pool,network='standard',mode='standard',devices=[],issues=problems,
                disk_pressure=disk_pressure(node),
                ready=any(c.get('type')=='Ready' and c.get('status')=='True' for c in node.get('status',{}).get('conditions',[])),
                cordoned=bool(node.get('spec',{}).get('unschedulable') or meta.get('deletionTimestamp')))

def cohort(workers):
    keys={(w.get('pool','rdma'), w.get('shape',''), w.get('arch',''), w.get('network','rdma'), w.get('zone','')) for w in workers}
    if len(keys)!=1:
        raise ValueError('Select workers from one pool, shape, architecture and availability domain. Compare separate runs for different shapes.')
    return next(iter(keys))

def pod_selector(pool, network):
    if network=='rdma':
        return {'oci-rdma':'true','oke-rdma-mode':'dranet'} | ({POOL_LABEL: pool} if pool and pool != 'rdma' else {})
    if network!='standard' or not re.fullmatch(r'[a-z0-9](?:[-a-z0-9.]{0,61}[a-z0-9])?',pool or ''):
        raise ValueError('A labeled standard pool is required.')
    return {POOL_LABEL:pool, NETWORK_LABEL:'standard'}


def pool_counts(provider, pool_id):
    """Read only the requested OKE pool; report unknown instead of guessing on OCI failure."""
    import json
    if provider.s.mode != 'live':
        raise ValueError('Connect a live OKE cluster to inspect pool capacity.')
    response = provider.oci(['ce','node-pool','get','--node-pool-id',pool_id,'--output','json'], timeout=50)
    pool = json.loads(response.stdout)['data']
    if pool.get('id') != pool_id or pool.get('cluster-id') != provider.s.cluster_id or pool.get('compartment-id') != provider.s.compartment_id:
        raise ValueError('This managed pool does not belong to the configured cluster and compartment.')
    members = [m for m in pool.get('nodes') or [] if m.get('lifecycle-state') not in ('DELETED','DELETING')]
    active = [m for m in members if m.get('lifecycle-state') == 'ACTIVE']
    ids = {m['id'] for m in members if m.get('id')}
    ips = {m['private-ip'] for m in members if m.get('private-ip')}
    registered = []
    for n in provider._json(['get','nodes']).get('items',[]):
        ident=provider._node_instance_id(n)
        if (ident in ids if ident else provider._node_internal_ip(n) in ips):
            registered.append(n)
    size=pool.get('node-shape-config') or {}
    return {'name':pool['name'],'id':pool_id,'shape':pool['node-shape'],'requested':pool['node-config-details']['size'],
            'ocpus':size.get('ocpus'),'memory_in_gbs':size.get('memory-in-gbs'),
            'provisioned':len(active),'registered':len(registered),
            'ready':sum(any(c['type']=='Ready' and c['status']=='True' for c in n.get('status',{}).get('conditions',[])) for n in registered)}
