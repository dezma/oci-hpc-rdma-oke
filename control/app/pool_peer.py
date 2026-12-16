"""Sent to the local inference container; its packaged agent and pinned model are reused."""
import json
import os
import sys
import time
from pathlib import Path


def main(action, value):
    sys.path.insert(0, '/opt/oke-inference')
    import agent
    tmp = Path('/tmp/oke-pool-ready.json')
    if action == 'clock':
        print(json.dumps({'clock': time.time()}))
    elif action == 'serve':
        hw = agent.preflight(value)
        folder = agent.ENGINES / 'ggml'
        os.environ.update(OMP_NUM_THREADS=str(value), GGML_RPC_NO_RDMA='1', GGML_RPC_NO_COMM='1')
        cmd = ['taskset', '-c', ','.join(map(str, hw['cpus'])), str(folder / 'llama-server'),
               '-m', str(agent.MODEL), '--host', '127.0.0.1', '--port', '8080', '-np', '1', '-c', '2048',
               '-b', '512', '-ub', '512', '-t', str(value), '-tb', str(value), '--cache-ram', '0', '--no-webui', '-ngl', '0']
        log = Path('/tmp/oke-pool-server.log')
        with agent.process(cmd, log) as proc:
            agent.await_service(proc, None, log)
            if 'libmkl' in Path(f'/proc/{proc.pid}/maps').read_text():
                raise RuntimeError('The GGML comparison unexpectedly loaded oneMKL.')
            agent.request_tokens(2, warm=True)
            tmp.with_suffix('.tmp').write_text(json.dumps(hw))
            tmp.with_suffix('.tmp').replace(tmp)
            proc.wait()
            raise RuntimeError('Model server stopped: ' + log.read_text(errors='replace')[-600:])
    elif action == 'sample':
        started = time.time()
        metrics = agent.request_tokens(value)
        finished = time.time()
        print(json.dumps(dict(started=started, finished=finished, **metrics)))
    else:
        raise ValueError('Unknown pool benchmark action')


if __name__ == '__main__':
    main(sys.argv[1], int(sys.argv[2]))
