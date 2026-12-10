"""Prepare one shared model and a physical CPU list for both benchmark containers."""
import hashlib
import json
import math
import os
import sys
import subprocess
import urllib.request
from pathlib import Path

MODEL = 'Qwen/Qwen2.5-7B-Instruct-GGUF'
REVISION = 'bb5d59e06d9551d752d08b292a50eb208b07ab1f'
HASHES = [
    '26e30cb4559f0d9e9e11f34d351292af6f42199ce3fa742b5e7c5af4bc35b0f0',
    'e93856ce0cb05d5abd698eb439c0fea3acd412d9040f5ab7d2d4d088add5287d',
    '8f29c0e4173d4d92d35c52a7c5807c34a3edfe6bb078ea785d145b7d88c16e44',
]
ROOT = Path('/trial')


def prepare(vendor, threads):
    cpuinfo = Path('/proc/cpuinfo').read_text()
    if vendor == 'zendnn' and 'AuthenticAMD' not in cpuinfo:
        raise ValueError('ZenDNN requires an AMD worker.')
    by_numa = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        folder = Path(f'/sys/devices/system/cpu/cpu{cpu}')
        numa = next(folder.glob('node[0-9]*')).name
        topology = folder / 'topology'
        key = tuple((topology / name).read_text().strip() for name in ('physical_package_id', 'core_id'))
        by_numa.setdefault(numa, {}).setdefault(key, cpu)
    selected = next((list(cores.values())[:threads] for cores in by_numa.values() if len(cores) >= threads), None)
    if not selected:
        raise ValueError(f'Need {threads} physical cores in one allowed NUMA node.')
    (ROOT / 'cpus').write_text(','.join(map(str, selected)))
    mask = (ROOT / 'cpus').read_text()
    affinity = subprocess.check_output(['taskset', '-c', mask, 'sh', '-c', 'taskset -pc $$'], text=True)
    (ROOT / 'canonical-cpus').write_text(affinity.rsplit(': ', 1)[1].strip())
    for index, expected in enumerate(HASHES, 1):
        name = f'qwen2.5-7b-instruct-q8_0-{index:05d}-of-00003.gguf'
        signature = hashlib.sha256()
        with urllib.request.urlopen(f'https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}', timeout=90) as src, (ROOT / name).open('wb') as dst:
            while chunk := src.read(4 * 1024 * 1024):
                signature.update(chunk)
                dst.write(chunk)
        if signature.hexdigest() != expected:
            raise ValueError(f'Model digest mismatch for {name}.')


def summarize(vendor):
    report = {}
    threads = len((ROOT / 'cpus').read_text().split(','))
    baseline_signature = None
    for label in ('baseline', vendor):
        rows = json.loads((ROOT / (label + '.json')).read_text())
        for row in rows:
            samples = row.get('samples_ts') or row.get('samples_ns', [])
            if (not math.isfinite(row['avg_ts']) or row['avg_ts'] <= 0 or len(samples) != 3 or
                    any(not math.isfinite(s) or s <= 0 for s in samples) or int(row['n_threads']) != threads):
                raise ValueError(f'Missing repeated throughput measurements for {label}.')
        signature = [(r['n_prompt'], r['n_gen'], int(r['n_threads']), r['model_size']) for r in rows]
        if len(signature) != 2 or {(p, g) for p, g, _, _ in signature} != {(128, 0), (0, 32)}:
            raise ValueError(f'Unexpected trials for {label}.')
        if label != 'baseline' and signature != baseline_signature:
            raise ValueError('The two engines reported different workload settings.')
        if label == 'baseline':
            baseline_signature = signature
        report[label] = rows
    print(json.dumps(dict(model=MODEL, revision=REVISION, quantization='Q8_0', shard_sha256=HASHES,
                          cpus=(ROOT / 'cpus').read_text(), transport='single-node', measurements=report)))


if __name__ == '__main__':
    if sys.argv[1] == 'prepare':
        prepare(sys.argv[2], int(sys.argv[3]))
    else:
        summarize(sys.argv[2])
