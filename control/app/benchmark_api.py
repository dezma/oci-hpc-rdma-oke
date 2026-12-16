"""Authenticated endpoints for the benchmark workspace."""
from html import escape
import json
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, ConfigDict, Field
from . import benchmarks as bench, benchmark_imports, db, inference, pool_comparison, runtime_experiments
from .auth import require_token
from .config import load_settings
from .provider import get_provider
from .diagnostics import sanitize_output

router=APIRouter(prefix='/api/v1/benchmarks',dependencies=[Depends(require_token)])


@router.get('/catalog')
def catalog():
    return bench.catalog(get_provider(load_settings()))


@router.post('/runtime-experiments/preview')
def preview_runtime(req: runtime_experiments.Form):
    return runtime_experiments.preview(get_provider(load_settings()),req)


@router.post('/runtime-experiments/runs')
def launch_runtime(req: runtime_experiments.Launch):
    return {'id':runtime_experiments.launch(get_provider(load_settings()),req)}


@router.post('/pool-comparisons/preview')
def preview_pool_comparison(req: pool_comparison.Form):
    return pool_comparison.preview(get_provider(load_settings()), req)


@router.post('/pool-comparisons/runs')
def launch_pool_comparison(req: pool_comparison.Launch):
    return {'id': pool_comparison.launch(get_provider(load_settings()), req)}


@router.post('/inference/preview')
def preview_inference(req: inference.Form):
    return inference.preview(get_provider(load_settings()),req)


@router.post('/inference/runs')
def launch_inference(req: inference.Launch):
    return {'id':inference.launch(get_provider(load_settings()),req)}


@router.get('/controller-placement')
def controller_placement():
    from .controller_placement import placement_status
    from subprocess import SubprocessError
    settings = load_settings()
    if settings.mode != 'live':
        return {'live': False, 'operations_nodes': [], 'controllers': []}
    provider = get_provider(settings)
    return {'live': True, **placement_status(provider._json, errors=(RuntimeError, OSError, SubprocessError, ValueError))}


@router.put('/image')
def save_image(req: bench.Image):
    with db.idle_guard():
        bench.write(bench.root()/'image.json',req.model_dump())
    return {'image':req.image}


@router.post('/preview')
def preview(req: bench.Form):
    return bench.preview(get_provider(load_settings()),req)


@router.get('/compare')
def compare(baseline:str=Query(pattern='^[a-f0-9]{32}$'),candidate:str=Query(pattern='^[a-f0-9]{32}$')):
    from .shape_comparison import compare as compare_runs
    return compare_runs(lookup(baseline),lookup(candidate))

@router.get('/runs')
def runs():
    return {'items':bench.history()}


@router.post('/runs')
def launch(req: bench.Launch):
    return {'id':bench.enqueue_run(get_provider(load_settings()),req)}


@router.post('/imports')
def import_run(req: bench.Imported):
    return {'id':bench.import_csv(req.csv_text)}


class SharedFolder(BaseModel):
    model_config = ConfigDict(extra='forbid')
    directory: str = Field(default='', max_length=1024)


class SharedImport(SharedFolder):
    sha256: str = Field(pattern='^[0-9a-f]{64}$')


@router.get('/imports/operator')
def shared_folders(directory: str = Query(default='', max_length=1024)):
    return benchmark_imports.browse(directory)


@router.post('/imports/operator/preview')
def preview_shared(req: SharedFolder):
    return benchmark_imports.preview(req.directory)


@router.post('/imports/operator')
def import_shared(req: SharedImport):
    return {'id':benchmark_imports.import_reviewed(req.directory,req.sha256)}


def lookup(rid):
    try: return bench.describe(rid)
    except FileNotFoundError: raise HTTPException(404,'Experiment not found.')


@router.get('/runs/{rid}')
def detail(rid: str):
    return lookup(rid)


@router.post('/runs/{rid}/stop')
def stop(rid: str):
    data=lookup(rid); job=bench.latest_job(rid)
    if data['imported'] or not job or job['state'] not in ('QUEUED','RUNNING'):
        raise ValueError('This experiment is not active.')
    (bench.folder(rid)/('stop-'+job['id'])).touch()
    return {'status':'stopping'}


class ContinueRequest(BaseModel):
    confirmation: str = Field(max_length=128)


@router.post('/runs/{rid}/continue')
def continue_run(rid: str, req: ContinueRequest):
    settings=load_settings()
    from .jobs import validate_request
    validate_request(settings,'benchmark_run',req.confirmation)
    data=lookup(rid)
    if data.get('kind')=='runtime-experiment': raise ValueError('Review a new matched optional experiment to keep all six timings together.')
    recoverable=('Cancelled','Interrupted','Failed','Partial') if data.get('kind')=='pool-comparison' else ('Cancelled','Interrupted','Failed')
    if data['state'] not in recoverable:
        raise ValueError('Only stopped live experiments can continue.')
    get_provider(settings).capacity_service().guard('benchmark_run')
    return db.enqueue('benchmark_run',req.confirmation,{'benchmark_id':rid})


@router.get('/runs/{rid}/export/{kind}')
def export(rid: str,kind: str):
    directory=bench.folder(rid)
    path=directory/{'csv':'runs.csv','html':'report.html','config':'meta.json'}.get(kind,'')
    if not path.is_file(): raise HTTPException(404,'Report not available.')
    if kind=='html':
        config=json.loads((directory/'meta.json').read_text()).get('config') or {}
        if config.get('include_batch_controllers'):
            hosts=[escape(f"{w['name']}: {c['namespace']}/{c['deployment']} (pod {c['pod']})")
                   for w in config['workers'] for c in w.get('controllers',[])]
            detail=('<ul>'+''.join('<li>'+h+'</li>' for h in hosts)+'</ul><p>Controller activity can affect timings.</p>'
                    if hosts else '<p>No batch controllers were present on the selected workers at review.</p>')
            return HTMLResponse(path.read_text()+'<h2>Batch controller sharing enabled</h2>'+detail,
                                headers={'Content-Disposition':f'attachment; filename="benchmark-{rid}-report.html"'})
    return FileResponse(path,filename='benchmark-'+rid+'-'+path.name)


@router.get('/runs/{rid}/trial/{label}')
def diagnostics(rid: str,label: str):
    data=lookup(rid)
    if data['imported'] or data.get('kind') == 'pool-comparison' or label not in {r['diagnostics'] for r in data['rows']}:
        raise HTTPException(404,'No trial diagnostics available.')
    d=bench.folder(rid)/label
    files={}
    names=['error.txt','placement.txt','describe.txt','solver.log','metrics.json','storage.json','weights.log','hardware.json']
    if data.get('kind')=='inference':
        names.extend(p.name for p in sorted(d.glob('hpc-i-*.log')) if re.fullmatch(r'hpc-i-[0-9a-f]{12}-[0-3](?:-weights)?\.log',p.name))
    for name in names:
        p=d/name
        if p.is_file():
            with p.open('rb') as stream:
                stream.seek(max(0,p.stat().st_size-48_000))
                files[name]=sanitize_output(stream.read().decode(errors='replace'),max_bytes=48_000)[0]
    return files


@router.get('/runs/{rid}/pools/{index}')
def pool_diagnostics(rid: str, index: int):
    data = lookup(rid)
    if data.get('kind') != 'pool-comparison' or not 0 <= index < len(data['config']['pools']):
        raise HTTPException(404, 'Pool not found in this comparison.')
    root = bench.folder(rid)
    result = {'pool': data['config']['pools'][index]['pool']}
    for stem in ('hardware', 'failure'):
        p = root / f'{stem}-{index}.json'
        if p.is_file(): result[stem] = json.loads(p.read_text())
    return result


@router.get('/pool-status')
def named_pool_status(pool_id: str = Query(pattern='^ocid1[.]nodepool[.][A-Za-z0-9._-]+$',max_length=256)):
    from .cpu_pools import pool_counts
    return pool_counts(get_provider(load_settings()),pool_id)
