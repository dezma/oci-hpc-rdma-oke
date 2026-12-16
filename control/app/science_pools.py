"""Run the same science case on several pools under one durable operator job."""
import csv
import hashlib
import io
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import benchmarks as bench
from .diagnostics import sanitize_output
from .jobs import validate_request


class Pool(BaseModel):
    model_config = ConfigDict(extra='forbid')
    nodes: list[str] = Field(min_length=1, max_length=16)
    image: str = Field(max_length=512, pattern=bench.IMAGE)
    paths: Literal['auto', 'tcp'] = 'tcp'


class Form(BaseModel):
    model_config = ConfigDict(extra='forbid')
    app: Literal['cavity', 'copper']
    goal: Literal['local', 'strong', 'weak', 'transport']
    workers_per_pool: int = Field(ge=1, le=16)
    ranks: int = Field(ge=2, le=32)
    repeats: int = Field(ge=1, le=10)
    steps: int = Field(ge=1, le=10000)
    partition: Literal['stripes', 'balanced'] = 'stripes'
    binding: Literal['none', 'core'] = 'none'
    tcp_interface: str = Field(default='eth0', pattern=r'^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}$')
    port: int = Field(default=1, ge=1, le=255)
    shared_pvc: str | None = Field(default=None, max_length=253, pattern=bench.PVC_NAME)
    pools: list[Pool] = Field(min_length=2, max_length=16)


class Launch(BaseModel):
    form: Form
    review: str = Field(pattern='^[0-9a-f]{64}$')
    confirmation: str = Field(max_length=128)


def preview(provider, form):
    count = form.workers_per_pool
    if (form.goal == 'local') != (count == 1):
        raise ValueError('Use one worker per pool for local, or at least two for scaling and transport.')
    sizes = [count] if form.goal in ('local', 'transport') else [1, count]
    inventory = bench.catalog(provider)
    plans, names = [], set()
    for pool in form.pools:
        if len(pool.nodes) != count:
            raise ValueError('Select the same number of workers in every pool.')
        single = bench.Form(**form.model_dump(include={'ranks','steps','repeats','partition','binding','tcp_interface','port','shared_pvc'}),
                            nodes=pool.nodes, sizes=sizes, apps=[form.app], paths=pool.paths,
                            mode='weak' if form.goal == 'weak' else 'strong')
        plan = bench.preview(provider, single, inventory=inventory, image=pool.image)
        config = plan['config']
        if config['pool'] in names:
            raise ValueError('Select each workload pool only once.')
        if form.goal == 'transport' and config['standard_only']:
            raise ValueError('A transport comparison requires RDMA-ready workers in every selected pool.')
        names.add(config['pool'])
        plans.append(dict(form=single.model_dump(), **plan))
    total = sum(plan['total'] for plan in plans)
    if total > 400:
        raise ValueError('Reduce the comparison to at most 400 trials.')
    review = hashlib.sha256(json.dumps([form.goal, [p['review'] for p in plans]]).encode()).hexdigest()
    return dict(total=total, review=review, config={'goal':form.goal,'pools':plans})


def launch(provider, request):
    validate_request(provider.s, 'benchmark_run', request.confirmation)
    plan = preview(provider, request.form)
    if plan['review'] != request.review:
        raise ValueError('Workers or settings changed. Review the comparison again.')
    return bench.enqueue_reviewed(dict(kind='science-pools', apps=[request.form.app], **plan), request.confirmation)


def pool_rows(directory):
    path = directory/'runs.csv'
    return bench.parse_rows(path.read_text()) if path.is_file() else []


def execute(provider, meta, rid, job_id):
    root = bench.folder(rid)
    failures = []
    for index, plan in enumerate(meta['config']['pools']):
        if (root/('stop-'+job_id)).exists():
            return {'status':'cancelled'}
        dest = root/f'pool-{index}'
        dest.mkdir(exist_ok=True)
        if (dest/'complete').exists():
            continue
        config = plan['config']
        error_path = dest/'failure.json'
        try:
            result = bench.run_science(provider, plan, dest, f'{rid}-{index}', job_id, stop_dir=root,
                                       image=config['image'], pool_label=config['pool']+' · ')
            if result['status'] == 'cancelled':
                return result
            (dest/'complete').touch()
            error_path.unlink(missing_ok=True)
        except Exception as exc:
            message = sanitize_output(str(exc), max_bytes=4000)[0]
            bench.write(error_path, {'message':message})
            failures.append(config['pool'])
    return {'status':'partial' if failures else 'passed', 'failed_pools':failures}


def describe(root, meta, job):
    rows, groups, pools = [], [], []
    for index, plan in enumerate(meta['config']['pools']):
        config = plan['config']
        dest = root/f'pool-{index}'
        samples = pool_rows(dest)
        failure = dest/'failure.json'
        try:
            error = json.loads(failure.read_text())['message']
        except FileNotFoundError:
            error = ''
        pools.append(dict(pool=config['pool'], total=plan['total'], complete=(dest/'complete').exists(),
                          passed=sum(r['status']=='passed' for r in samples),
                          error=error))
        attrs = {k:config[k] for k in ('pool','shape','arch','network','image','steps','partition','binding','case_sha256','engine_digest','tcp_interface','rdma_device','repeats')}
        attrs['shared_pvc'] = config.get('shared_pvc','')
        for row in samples:
            rows.append({**attrs, **row, 'total_mpi_ranks':int(row['nodes']) * int(row['ranks_per_worker']),
                         'case_scale':int(row['nodes']) if row['mode']=='weak' else 1,
                         'diagnostics':f"{index}:{row['diagnostics']}"})
        for group in bench.summary(samples):
            groups.append({**group,'pool':config['pool'],'expected':config['repeats']})
    return {**meta, 'id':root.name, 'state':bench.status(root,job), 'rows':rows, 'groups':groups,
            'pools':pools,'progress':job and job.get('progress'),'error':job and job.get('error')}


def export_csv(root, meta):
    rows = describe(root, meta, None)['rows']
    if not rows:
        raise ValueError('No trials have been recorded yet.')
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()
