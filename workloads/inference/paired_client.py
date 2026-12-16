"""Measurement client sent to the selected pod. Timings are taken on the worker."""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time

SHARED = Path('/trial')


def cpu_list(value):
    ids = []
    for item in value.strip().split(','):
        bounds = item.split('-')
        ids.extend(range(int(bounds[0]), int(bounds[-1]) + 1))
    return ids


def wait_for(check, description, timeout=240, interval=.25):
    end = time.monotonic() + timeout
    failure = SHARED / 'failed'
    while time.monotonic() < end:
        if failure.is_file():
            detail = failure.read_text(errors='replace').strip()[:400]
            raise ValueError(detail or 'Server startup failed. Inspect the worker container log.')
        if check():
            return
        time.sleep(interval)
    raise ValueError(f'Timed out waiting for {description} after {timeout}s')


def check_server_threads(cpus):
    pid = int((SHARED / 'server.pid').read_text())
    allowed = set(cpus)
    for thread in Path(f'/proc/{pid}/task').iterdir():
        try:
            mask = os.sched_getaffinity(int(thread.name))
        except ProcessLookupError:
            continue
        if not mask.issubset(allowed):
            raise ValueError('Server thread affinity exceeds the reviewed physical cores.')


def external_request(agent, config):
    # The separate client uses the project image on both legs.
    intel = config['vendor'] == 'openvino'
    if intel and 'GenuineIntel' not in Path('/proc/cpuinfo').read_text():
        raise ValueError('The Intel OpenVINO comparison requires an Intel CPU.')
    wait_for((SHARED / 'allowed').is_file, 'the server CPU allocation')
    allowed = cpu_list((SHARED / 'allowed').read_text())
    groups = {}
    for cpu in sorted(allowed):
        folder = Path(f'/sys/devices/system/cpu/cpu{cpu}')
        numa, = folder.glob('node[0-9]*')
        core = tuple((folder / 'topology' / key).read_text().strip() for key in ('physical_package_id', 'core_id'))
        groups.setdefault(numa.name, {}).setdefault(core, cpu)
    threads = config['threads']
    candidates = [(n, list(cores.values())[:threads]) for n, cores in sorted(groups.items()) if len(cores) >= threads]
    if not candidates:
        raise ValueError('Insufficient physical cores on one NUMA node in the server container.')
    numa, cpus = candidates[0]
    if intel and (SHARED / 'pin-from-client').exists():
        os.sched_setaffinity(int((SHARED / 'server.pid').read_text()), cpus)
    temp = SHARED / 'mask.tmp'
    temp.write_text(','.join(map(str, cpus)))
    temp.replace(SHARED / 'mask')
    def ready():
        try:
            with agent.get('/health') as response:
                return response.status == 200
        except OSError:
            return False
    started = time.monotonic()
    if 'model_ready_timeout_s' in config:
        wait_for(ready, 'the Ampere Q8_0 model server', timeout=config['model_ready_timeout_s'], interval=2)
    else:
        wait_for(ready, 'the loopback model server')
    ready_seconds = time.monotonic() - started
    print(f'Model ready after {ready_seconds:.1f}s', flush=True)
    if sorted(cpu_list((SHARED / 'actual').read_text())) != sorted(cpus):
        raise ValueError('The server did not receive the reviewed physical CPU mask.')
    version = (SHARED / 'version').read_text()
    if config['backend'] == 'openvino':
        match = re.search(r'(?im)^.*?version[^\n]*?\b([0-9a-f]{7,40})\b', version)
        commit = match.group(1) if match else 'unknown'
        evidence = 'Pinned OpenVINO CPU image; graph and oneDNN dense execution unconfirmed'
    else:
        expected = agent.PROFILE['llama_commit'] if config['backend']=='ggml' else '943aee2ee'
        commits = re.findall(r'(?<![0-9a-f])[0-9a-f]{7,40}(?![0-9a-f])', version.lower())
        commit = next((sha for sha in commits if expected.startswith(sha) or sha.startswith(expected)),None)
        if not commit:
            raise ValueError('Server version differs from the pinned build: ' + version[:400])
        evidence = 'pinned Ampere distribution' if config['backend']=='ampere' else 'pinned GGML server'
    agent.request_tokens(2, warm=True)
    if intel:
        check_server_threads(cpus)
    if config.get('report_stage'): Path('/tmp/oke-measuring').touch()
    metrics = agent.request_tokens(config['tokens'])
    metrics['model_ready_wait_s'] = ready_seconds
    if intel:
        check_server_threads(cpus)
    return metrics, numa, cpus, commit, evidence


def x86_request(agent, config):
    hw = agent.cpu_info(config['threads'])
    amd = config['vendor'] == 'zendnn'
    expected_cpu = 'AuthenticAMD' if amd else 'GenuineIntel'
    if hw['vendor'] != expected_cpu:
        raise ValueError('Unexpected CPU vendor for ' + config['vendor'])
    backend = config['backend']
    folder = agent.ENGINES / backend
    threads = str(config['threads'])
    cpus = hw['cpus']
    os.environ['OMP_NUM_THREADS'] = threads
    if amd:
        os.environ.update(LD_LIBRARY_PATH=str(folder/'lib'), GGML_ZENDNN_ADAPTIVE_FALLBACK='1',
                          ZENDNNL_MATMUL_ALGO='1', LLAMA_ARG_LOG_VERBOSITY='4')
    else:
        os.environ.update(MKL_NUM_THREADS=threads, MKL_VERBOSE='1')
    command = ['taskset','-c',','.join(map(str,cpus)),str(folder/'llama-server'),'-m',str(agent.MODEL),
               '--host','127.0.0.1','--port','8080','-np','1','-c','2048','-b','512','-ub','512',
               '-t',threads,'-tb',threads,'-ngl','0','--cache-ram','0','--no-webui']
    log = Path('/tmp/oke-infer-server-0.log')
    gate = Path('/tmp/oke-zendnn-measured')
    if amd:
        gate.unlink(missing_ok=True)
    else:
        command = ['stdbuf','-oL','-eL',*command]
    with agent.process(command, log) as server:
        agent.await_service(server, None, log)
        if os.sched_getaffinity(server.pid) != set(cpus):
            raise ValueError('Server CPU affinity differs from the requested physical cores.')
        library = 'libzendnnl.so' if amd else 'libmkl'
        linked = library in Path(f'/proc/{server.pid}/maps').read_text()
        if linked != (backend != 'ggml'):
            raise ValueError('Loaded math library differs from the reviewed backend.')
        agent.request_tokens(2, warm=True)
        offset = log.stat().st_size
        if amd:
            gate.touch()
        try:
            if config.get('report_stage'): Path('/tmp/oke-measuring').touch()
            metrics = agent.request_tokens(config['tokens'])
        finally:
            if amd:
                gate.unlink(missing_ok=True)
    with log.open('rb') as stream:
        stream.seek(offset)
        trace = stream.read()
    if not amd:
        calls = len(re.findall(rb'(?im)^\s*(?:one)?MKL_VERBOSE\s+\w*GEMM\w*\(', trace))
        if bool(calls) != (backend=='mkl'):
            raise ValueError('oneMKL GEMM dispatch evidence mismatch during the measured request. Check the tuned Intel image.')
        metrics['measured_mkl_gemm_calls'] = calls
        return metrics, hw['numa'], cpus, agent.PROFILE['llama_commit'], ('measured oneMKL GEMM' if calls else 'GGML; oneMKL absent')
    sizes = [int(n) for n in re.findall(rb'OKE_Q8_PREFILL_MATMUL_OK batch=(\d+)\b', trace)]
    if (backend=='zendnn' and not any(128 <= n <= metrics['prompt_tokens'] for n in sizes)) or (backend=='ggml' and sizes):
        raise ValueError('Q8_0 dispatch evidence mismatch during the measured prompt. Check the instrumented ZenDNN image.')
    metrics['measured_q8_prefill_batches']=sizes
    evidence = 'measured Q8_0 prefill matmul' if linked else 'GGML; ZenDNN absent'
    return metrics, hw['numa'], cpus, agent.PROFILE['llama_commit'], evidence


def main(config):
    external = config['vendor'] in ('ampere','openvino')
    directory = Path('/recipe' if config['vendor']=='zendnn' else '/opt/oke-inference')
    if hashlib.sha256((directory/'agent.py').read_bytes()).hexdigest() != config['agent_sha256']:
        raise ValueError('Image measurement client differs from this operator.')
    sys.path.insert(0, str(directory))
    import agent
    if agent.PROFILE != config['profile']:
        raise ValueError('Wrong model revision or quantization in the comparison image.')
    # Separate servers consume the files verified by the weights init container.
    if not external:
        for name, digest in agent.PROFILE['shards'].items():
            with (agent.MODEL.parent / name).open('rb') as source:
                signature = hashlib.file_digest(source, 'sha256')
            if signature.hexdigest() != digest:
                raise ValueError('Incorrect model shard: ' + name)
    metrics, numa, cpus, commit, evidence = (external_request if external else x86_request)(agent, config)
    if metrics['prompt_tokens'] != 415 or metrics['output_tokens'] != config['tokens']:
        raise ValueError('Measured prompt or generation length differs from the experiment.')
    print('OKE_PAIRED_RESULT='+json.dumps(dict(metrics=metrics, numa=numa, cpus=cpus, llama_commit=commit,
                          prompt_sha256=agent.PROMPT_SHA, backend_evidence=evidence)), flush=True)


if __name__ == '__main__':
    main(json.loads(sys.argv[1]))
