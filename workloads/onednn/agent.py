"""Runs inside a benchmark pod. All inference and RPC listeners bind to loopback."""
import contextlib
import hashlib
import ipaddress
import json
import math
import os
import platform
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE=Path(__file__).resolve().parent
PROFILE=json.loads((HERE/'profile.json').read_text())
MODEL=Path('/opt/model')/next(iter(PROFILE['shards']))
ENGINES=Path('/opt/engines')
REQUIRED={'avx','avx2','fma','f16c','bmi2','avx512f','avx512dq','avx512bw','avx512vl','avx512_vnni'}
PROMPT=('Summarize the following synthetic HPC job log. Identify the failing stage and suggest a next check.\n'+
        '\n'.join(f'job={4130+i} stage=mesh worker={i%4} cells={32000+i*16} status=ready' for i in range(16))+
        '\njob=4146 stage=solver worker=2 status=timeout peer=3 after_seconds=30\nSummary:')
PROMPT_SHA=hashlib.sha256(PROMPT.encode()).hexdigest()

def cpu_info(threads):
    raw=Path('/proc/cpuinfo').read_text().split('\n\n')[0]
    cpu=dict(line.split(':',1) for line in raw.splitlines() if ':' in line)
    cpu={k.strip():v.strip() for k,v in cpu.items()}
    profile=(ENGINES/'ggml/cpu-profile').read_text().strip()
    machine=platform.machine()
    if profile=='x86-vnni':
        missing=REQUIRED-set(cpu.get('flags','').split())
        if machine!='x86_64' or missing:
            raise ValueError('Use the portable image for this CPU; missing x86 AVX-512/VNNI features: '+', '.join(sorted(missing)))
    elif (profile,machine) not in (('arm64','aarch64'),('x86-portable','x86_64')):
        raise ValueError('CPU architecture does not match the built GGML profile.')
    groups={}
    for i in sorted(os.sched_getaffinity(0)):
        p=Path('/sys/devices/system/cpu')/f'cpu{i}'
        numas=sorted(p.glob('node[0-9]*'))
        if not numas: raise ValueError('Cannot verify worker NUMA placement.')
        socket_id=(p/'topology/physical_package_id').read_text().strip()
        core_id=(p/'topology/core_id').read_text().strip()
        groups.setdefault(numas[0].name,{}).setdefault((socket_id,core_id),i)
    suitable=[(n,list(c.values())[:threads]) for n,c in sorted(groups.items()) if len(c)>=threads]
    if not suitable: raise ValueError(f'No allowed NUMA node has {threads} distinct physical cores. Reduce Threads.')
    numa,ids=suitable[0]
    return {'cpu':cpu.get('model name') or cpu.get('CPU part') or machine,'vendor':cpu.get('vendor_id',cpu.get('CPU implementer','')), 'arch':machine,'build_profile':profile,'kernel':platform.release(),'numa':numa,'cpus':ids,'features':sorted(REQUIRED) if profile=='x86-vnni' else sorted(set(cpu.get('Features',cpu.get('flags','')).split()))}

def preflight(threads):
    hw=cpu_info(threads)
    for name,sha in PROFILE['shards'].items():
        with (MODEL.parent/name).open('rb') as f:
            if hashlib.file_digest(f,'sha256').hexdigest()!=sha: raise ValueError('Bad GGUF shard: '+name)
    backends=['ggml']+(['mkl'] if hw['vendor']=='GenuineIntel' and (ENGINES/'mkl').is_dir() else [])
    for backend in backends:
        folder=ENGINES/backend
        cache=(folder/'CMakeCache.txt').read_text()
        expected=['GGML_NATIVE:BOOL=OFF',
                  'GGML_BLAS:BOOL='+('ON' if backend=='mkl' else 'OFF')]
        if hw['build_profile']=='x86-vnni': expected+=['GGML_AVX512:BOOL=ON','GGML_AVX512_VNNI:BOOL=ON']
        if hw['build_profile']=='x86-portable': expected+=['GGML_AVX:BOOL=OFF','GGML_AVX2:BOOL=OFF','GGML_AVX512:BOOL=OFF']
        if not all(x in cache.splitlines() for x in expected): raise ValueError('Unexpected build flags: '+backend)
        if backend=='mkl' and 'libmkl' not in (folder/'linked-mkl.txt').read_text(): raise ValueError('oneMKL link check failed')
        for name in ['llama-server','ggml-rpc-server']:
            if not os.access(folder/name,os.X_OK): raise ValueError('Missing benchmark executable: '+name)
    return dict(hw,backends=backends,profile=PROFILE,prompt_sha256=PROMPT_SHA,
                code_sha256={f:hashlib.sha256((HERE/f).read_bytes()).hexdigest() for f in ('agent.py','relay.py')})

def get(url,timeout=2,port=8080):
    return urllib.request.urlopen(f'http://127.0.0.1:{port}'+url,timeout=timeout)

def request_tokens(count,warm=False,port=8080):
    body={'prompt':('Test.' if warm else PROMPT),'n_predict':count,'temperature':0,'seed':1234,
          'stream':True,'id_slot':0,'cache_prompt':False,'ignore_eos':True,'return_tokens':True}
    req=urllib.request.Request(f'http://127.0.0.1:{port}/completion',data=json.dumps(body).encode(),headers={'Content-Type':'application/json'})
    start=time.monotonic(); first=None; final=None; output=hashlib.sha256()
    with urllib.request.urlopen(req,timeout=180) as resp:
        for line in resp:
            if not line.startswith(b'data:'): continue
            payload=line[5:].strip()
            if payload==b'[DONE]': break
            part=json.loads(payload)
            if part.get('error'): raise ValueError('Inference request failed: '+str(part['error']))
            if not part.get('stop') and (part.get('tokens') or part.get('content')):
                if first is None: first=time.monotonic()-start
                output.update(part.get('content','').encode())
            if part.get('stop'): final=part
    elapsed=time.monotonic()-start
    timings=(final or {}).get('timings',{})
    if first is None or timings.get('predicted_n')!=count or timings.get('prompt_n',0)<=0:
        raise ValueError('Incomplete streamed generation: expected token count and prompt timings.')
    rates=[timings.get(k) for k in ('prompt_per_second','predicted_per_second')]
    if any(not isinstance(v,(int,float)) or not math.isfinite(v) or v<=0 for v in rates): raise ValueError('Invalid server token rates')
    return dict(prompt_tokens=timings['prompt_n'],output_tokens=count,prefill_tps=rates[0],decode_tps=rates[1],
                ttft_ms=first*1000,latency_s=elapsed,output_sha256=output.hexdigest())

@contextlib.contextmanager
def process(cmd,log):
    with log.open('wb') as stream:
        p=subprocess.Popen(cmd,stdout=stream,stderr=subprocess.STDOUT)
        try: yield p
        finally:
            if p.poll() is None:
                p.terminate()
                try: p.wait(10)
                except subprocess.TimeoutExpired: p.kill(); p.wait()

def await_service(proc,rpc,log,port=8080):
    limit=time.monotonic()+240
    while time.monotonic()<limit and proc.poll() is None:
        try:
            if rpc:
                # Avoid consuming an upstream single-client RPC session as a readiness probe.
                if 'Listening for incoming connections' in log.read_text(errors='replace') or 'Starting RPC server' in log.read_text(errors='replace'):
                    with socket.create_connection(('127.0.0.1',rpc),timeout=.5): pass
                    return
            else:
                with get('/health',port=port) as r:
                    if r.status==200:return
        except OSError: pass
        time.sleep(.25)
    raise RuntimeError('Inference process did not start: '+log.read_text(errors='replace')[-3000:])

def trial(mode,backend,threads,tokens):
    from mpi4py import MPI
    world=MPI.COMM_WORLD; rank=world.rank; n=world.size
    from relay import Relays
    hw=cpu_info(threads); mask=','.join(map(str,hw['cpus']))
    prefix=['taskset','-c',mask]; folder=ENGINES/backend
    os.environ.update(OMP_NUM_THREADS=str(threads),MKL_NUM_THREADS=str(threads),GGML_RPC_NO_RDMA='1',GGML_RPC_NO_COMM='1')
    if mode=='shard' and (n not in (2,4) or backend!='ggml'):raise ValueError('Choose 2 or 4 workers and GGML for model sharding.')
    if mode=='kernels' and n!=1: raise ValueError('The CPU library comparison uses one worker.')
    results=[]; metrics=None; graph=False; relay=None; traffic={}
    log=Path('/tmp')/f'oke-infer-server-{rank}.log'
    with contextlib.ExitStack() as stack:
        if mode=='shard':
            if rank:
                rpc_port=47090+rank
                rpc=stack.enter_context(process(prefix+[str(folder/'ggml-rpc-server'),'-H','127.0.0.1','-p',str(rpc_port),'-d','CPU','-t',str(threads)],log))
                await_service(rpc,rpc_port,log)
            world.Barrier()
            relay=Relays(world.Dup(),rpc_port if rank else None)
        if not rank or mode!='shard':
            local_port=8080+rank
            command=prefix+[str(folder/'llama-server'),'-m',str(MODEL),'--host','127.0.0.1','--port',str(local_port),
                            '-np','1','-c','2048','-b','512','-ub','512','-t',str(threads),'-tb',str(threads),'--cache-ram','0','--no-webui']
            if mode=='shard':
                endpoints=relay.endpoints
                command+=['--rpc',','.join(endpoints),'-dev',','.join('RPC'+str(i) for i in range(n-1)),
                          '-ngl',str(PROFILE['layers']*(n-1)//n),'-sm','layer','-ts',','.join('1' for _ in endpoints)]
            else: command+=['-ngl','0']
            server=stack.enter_context(process(command,log))
            await_service(server,None,log,local_port)
            maps=Path(f'/proc/{server.pid}/maps').read_text()
            if ('libmkl' in maps)!=(backend=='mkl'):raise ValueError('Loaded math library differs from the reviewed backend.')
            request_tokens(2,warm=True,port=local_port)
        world.Barrier()
        before={k:dict(v) for k,v in relay.traffic.items()} if relay else {}
        world.Barrier(); start=MPI.Wtime()
        if not rank or mode!='shard': metrics=request_tokens(tokens,port=local_port)
        if relay:
            if rank==0:
                elapsed=MPI.Wtime()-start
                for peer in range(1,n): world.Send([b'D',MPI.BYTE],dest=peer,tag=190)
            else:
                # Let the relay threads progress while the coordinator runs inference.
                while not world.Iprobe(source=0,tag=190): time.sleep(.005)
                world.Recv([bytearray(1),MPI.BYTE],source=0,tag=190)
                elapsed=None
        else:
            elapsed=world.allreduce(MPI.Wtime()-start,op=MPI.MAX)
        if relay:
            traffic={k:{d:v[d]-before[k][d] for d in ('tx','rx')} for k,v in relay.traffic.items()}
            # Close the client before waiting for peer forwarding threads.
            if not rank: server.terminate();server.wait(timeout=20)
            world.Barrier(); relay.close()
            if rank:graph='OKE_RPC_CPU_GRAPH_OK' in log.read_text(errors='replace')
    results=world.gather(dict(rank=rank,node=Path('/run/bench/node').read_text().strip() if Path('/run/bench/node').exists() else os.environ['BENCH_NODE'],hardware=hw,metrics=metrics,traffic=traffic,remote_graph=graph),root=0)
    if not rank:
        print('OKE_INFERENCE_RESULT='+json.dumps({'workers':results,'batch_seconds':elapsed,'prompt_sha256':PROMPT_SHA}),flush=True)

if __name__=='__main__':
    try:
        if sys.argv[1]=='info': print(json.dumps(preflight(int(sys.argv[2]))))
        elif sys.argv[1]=='trial': trial(sys.argv[2],sys.argv[3],int(sys.argv[4]),int(sys.argv[5]))
        else: raise ValueError('Unknown action')
    except Exception as error:
        print(str(error),file=sys.stderr,flush=True)
        if os.environ.get('OMPI_COMM_WORLD_SIZE','1')!='1':
            from mpi4py import MPI
            MPI.COMM_WORLD.Abort(2)
        raise
