"""Pair complete managed measurements without conflating different systems with a fabric A/B."""
def compare(first, second):
    if first['id']==second['id']:
        raise ValueError('Choose two different completed experiments.')
    for d in (first,second):
        if d.get('imported') or d.get('state')!='Completed' or not d.get('config',{}).get('shape'):
            raise ValueError('Choose completed runs from this release with recorded worker and workload settings.')
    infer=first.get('kind')=='inference'
    if infer!=(second.get('kind')=='inference'):
        raise ValueError('Compare two inference runs or two science runs.')
    a,b=first['config'],second['config']
    keys=(('goal','threads','tokens','profile','recipe_sha256') if infer else
          ('ranks','steps','modes','binding','partition','case_sha256','engine_digest','tcp_interface','traffic_class'))
    mismatch=[k for k in keys if a.get(k) is None or a.get(k)!=b.get(k)]
    if bool(a.get('include_batch_controllers'))!=bool(b.get('include_batch_controllers')): mismatch.append('controller sharing')
    if bool(a.get('shared_pvc')) != bool(b.get('shared_pvc')): mismatch.append('input staging')
    if mismatch: raise ValueError('Run again with matching settings: '+', '.join(mismatch)+'.')
    def header(c):
        return {k:c.get(k) for k in ('pool','shape','arch','network','image','nodes','repeats')}
    rows=[]
    for x in first['groups']:
        for y in second['groups']:
            if (x['nodes']!=y['nodes'] or x['samples']!=a['repeats'] or y['samples']!=b['repeats'] or
                any(x.get(k)!=y.get(k) for k in (('backend',) if infer else ('app','mode')))):
                continue
            n=x['nodes']; ta,tb=x['transport'],y['transport']
            if ta!=tb and {ta,tb}!={'rdma','tcp'}: continue
            metric=(('ttft_ms','First token (ms)',False),('decode_tps','Decode (tokens/s)',True),
                    ('output_tps','Total output (tokens/s)',True)) if infer else (('median','Solver time (s)',False),)
            ids=lambda c:[(w['uid'],w['boot_id']) for w in c['workers'][:n]]
            same=(ids(a)==ids(b) and a['cluster_id']==b['cluster_id'] and a['image']==b['image'] and
                  a.get('network')==b.get('network')=='rdma' and a.get('shape')==b.get('shape'))
            for field,label,higher in metric:
                left,right=x[field],y[field]
                rows.append(dict(case=x.get('app') or x['backend'],nodes=n,baseline_path=ta,candidate_path=tb,
                    metric=label,baseline=left,candidate=right,ratio=right/left if higher else left/right,
                    scope='Same workers, different transport' if same and {ta,tb}=={'rdma','tcp'} else 'System comparison',
                    samples=[x['samples'],y['samples']]))
    if not rows: raise ValueError('No matching completed groups. Use the same worker counts, cases and CPU library.')
    return dict(baseline=header(a),candidate=header(b),rows=rows)
