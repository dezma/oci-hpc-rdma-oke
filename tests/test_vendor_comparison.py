import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def module(path):
    spec = importlib.util.spec_from_file_location('vendor_test_module', ROOT / path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def node(shape, arch):
    labels = {'kubernetes.io/hostname':'node1', 'hpc.oke.dev/network':'standard',
              'hpc.oke.dev/pool':'pilot', 'node.kubernetes.io/instance-type':shape}
    return {'metadata':{'labels':labels}, 'status':{'nodeInfo':{'architecture':arch}}}


BASE = 'ghcr.io/acme/benchmark@sha256:' + 'a'*64
TUNED = 'ghcr.io/acme/benchmark@sha256:' + 'b'*64


@pytest.mark.parametrize('shape,arch,vendor', [('VM.Standard.A4.Flex','arm64','ampere'),
    ('BM.Standard.E6.Ax.192','amd64','zendnn')])
def test_vendor_job_pairs_on_one_standard_worker(shape, arch, vendor):
    runner = module('provisioning/compare-vendor.py')
    job, engine = runner.render(node(shape, arch), BASE, TUNED, 4)
    spec = job['spec']['template']['spec']
    assert [c['name'] for c in spec['initContainers']] == ['weights', 'baseline', vendor]
    assert engine == vendor and spec['nodeSelector']['kubernetes.io/hostname'] == 'node1'
    assert all(c['volumeMounts'][0]['mountPath'] == '/trial' for c in spec['initContainers'])
    assert spec['automountServiceAccountToken'] is False


def test_refuses_management_worker_and_floating_images():
    runner = module('provisioning/compare-vendor.py')
    candidate = node('VM.Standard.E5.Flex','amd64')
    with pytest.raises(ValueError, match='digests'):
        runner.render(candidate, 'test:latest', TUNED, 4)
    candidate['metadata']['labels']['oke-hpc-role'] = 'operations'
    with pytest.raises(ValueError, match='workload worker'):
        runner.render(candidate, BASE, TUNED, 4)


def test_report_rejects_changed_benchmark_parameters(tmp_path, capsys):
    helper = module('workloads/vendor/prepare.py')
    helper.ROOT = tmp_path
    (tmp_path/'cpus').write_text('0,2')
    rows = [{'avg_ts':7.0, 'samples_ts':[6.0,7.0,8.0], 'n_threads':2, 'n_prompt':p,
             'n_gen':g, 'model_size':123} for p,g in ((128,0),(0,32))]
    for label in ('baseline','zendnn'):
        (tmp_path/(label+'.json')).write_text(json.dumps(rows))
    helper.summarize('zendnn')
    assert json.loads(capsys.readouterr().out)['quantization'] == 'Q8_0'
    rows[0]['model_size'] += 1
    (tmp_path/'zendnn.json').write_text(json.dumps(rows))
    with pytest.raises(ValueError, match='different workload'):
        helper.summarize('zendnn')
