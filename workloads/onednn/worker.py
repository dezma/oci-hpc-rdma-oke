"""Runs inside the private test pod. Both binaries share the model and measurement client."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import agent

GATE=Path('/tmp/oke-onednn-measured')
PROFILE='bb5d59e06d9551d752d08b292a50eb208b07ab1f'
PROMPT='d215f0a4f7ec9692858f1f53ed19722a9f9759d3695bf83ec7ed5f2273029d0e'
PATTERN=re.compile(r'^OKE_ONEDNN_Q8_OK m=415 k=(\d+) n=(\d+) weight=(\S+) impl=(.+)$',re.M)


def trial(backend, repeat, qualify, hw):
    threads='16'
    folder=Path('/opt/engines')/backend
    trace=Path('/tmp')/f'engine-{backend}-{repeat}.log'
    os.environ['OKE_Q8_PROOF']='1' if qualify else '0'
    GATE.unlink(missing_ok=True)
    cmd=[str(folder/'llama-server'),'-m',str(agent.MODEL),'--host','127.0.0.1','--port','8080',
         '-np','1','-c','2048','-b','512','-ub','512','-t',threads,'-tb',threads,
         '-ngl','0','--no-repack','--cache-ram','0','--no-webui']
    print(f'Running {backend} '+('qualification' if qualify else f'timing repeat {repeat}'),flush=True)
    try:
        with agent.process(cmd,trace) as server:
            agent.await_service(server,None,trace)
            if os.sched_getaffinity(server.pid)!=set(hw['cpus']):
                raise ValueError('Unexpected worker CPU mask')
            agent.request_tokens(2,warm=True)
            offset=trace.stat().st_size
            if qualify: GATE.touch()
            try:
                metrics=agent.request_tokens(128)
            finally:
                GATE.unlink(missing_ok=True)
            if (metrics['prompt_tokens'],metrics['output_tokens'])!=(415,128):
                raise ValueError('Unexpected prompt or output length')
    except BaseException:
        if trace.is_file():
            print(trace.read_text(errors='replace')[-6000:],file=sys.stderr,flush=True)
        raise
    with trace.open('rb') as f:
        f.seek(offset)
        matches=PATTERN.findall(f.read().decode(errors='replace'))
    if qualify:
        if len(matches)!=1:
            raise ValueError('Request completed; measured Q8_0 prefill dispatch unconfirmed. Timing skipped.')
        k,n,name,impl=matches[0]
        if 'ref' in impl.lower() or not name.startswith('blk.') or '.weight' not in name:
            raise ValueError('Projection or optimized implementation unconfirmed: '+repr(matches))
        print('PROOF '+json.dumps(dict(m=415,k=int(k),n=int(n),tensor=name,implementation=impl,
              prompt_sha256=PROMPT,output_sha256=metrics['output_sha256'])),flush=True)
    else:
        if matches: raise ValueError('Unexpected tracing during timing')
        print('ROW '+json.dumps(dict(backend=backend,repeat=repeat,**metrics,
              status='passed',output_tokens_per_request=metrics['output_tokens'],
              backend_evidence=('separate successful measured prefill qualification' if backend=='onednn' else 'GGML baseline'),
              output_tps=128/metrics['latency_s'],requests_per_s=1/metrics['latency_s'],
              model=agent.PROFILE['model'],model_revision=PROFILE,quantization='Q8_0',
              llama_commit=agent.PROFILE['llama_commit'],threads=16,numa=hw['numa'],
              cpu_ids=','.join(map(str,hw['cpus'])),prompt_sha256=PROMPT)),flush=True)


def main():
    hw=agent.cpu_info(16)
    if hw['vendor']!='GenuineIntel' or agent.PROMPT_SHA!=PROMPT or agent.PROFILE['model_revision']!=PROFILE:
        raise ValueError('Unexpected worker CPU or measurement profile')
    os.sched_setaffinity(0,hw['cpus'])
    print('CPU '+json.dumps(hw),flush=True)
    subprocess.run(['/opt/engines/onednn-selftest'],check=True)
    trial('onednn',0,True,hw)
    for rep in range(1,4):
        for backend in (('ggml','onednn') if rep%2 else ('onednn','ggml')):
            trial(backend,rep,False,hw)
    print('QUALIFIED_AND_TIMED',flush=True)


if __name__=='__main__': main()
