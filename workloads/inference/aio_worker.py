"""Stage pinned inputs once, then run the A4 pair sequentially."""
import array
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import urllib.request

WORK = Path('/work')
MODEL = WORK/'model'
REPO = 'Qwen/Qwen2.5-7B-Instruct'
REV = 'a09a35458c702b33eeacc393d103063234e8bc28'
BASE = 'https://huggingface.co/'+REPO+'/resolve/'+REV+'/'
GIB = 2**30


def meta():
    url='https://huggingface.co/api/models/'+REPO+'/revision/'+REV+'?blobs=true'
    with urllib.request.urlopen(url,timeout=45) as response:
        data=json.load(response)
    if data['sha']!=REV:
        raise ValueError('Unexpected checkpoint revision.')
    return {v['rfilename']: v for v in data['siblings']}


def fetch(name, info):
    if Path(name).name!=name:
        raise ValueError('Unexpected checkpoint filename.')
    target=MODEL/name
    record=info[name]
    lfs=record.get('lfs')
    expected=lfs['sha256'] if lfs else record['blobId']
    size=record['size']
    for attempt in range(3):
        try:
            digest=hashlib.sha256() if lfs else hashlib.sha1(('blob '+str(size)+'\0').encode())
            temp=target.with_suffix(target.suffix+'.part')
            print('Downloading',name,'(%0.2f GiB)'%(size/GIB),flush=True)
            with urllib.request.urlopen(BASE+name,timeout=90) as source, temp.open('wb') as dest:
                while True:
                    chunk=source.read(4*1024*1024)
                    if not chunk: break
                    dest.write(chunk)
                    digest.update(chunk)
            if temp.stat().st_size!=size or digest.hexdigest()!=expected:
                raise ValueError('Checkpoint checksum or length mismatch for '+name)
            temp.replace(target)
            return
        except (OSError,ValueError):
            if attempt==2: raise
            time.sleep(3*(attempt+1))


def execute(stage, mode, repeat=None):
    env=dict(os.environ, AIO_PROCESS_MODE=str(mode), AIO_DEBUG_MODE='0',
             AIO_CPU_BIND='0',AIO_MEM_BIND='0',AIO_NUM_THREADS='16',OMP_NUM_THREADS='16',
             OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='16',HF_HUB_OFFLINE='1',
             TOKENIZERS_PARALLELISM='false', PYTHONPATH=str(WORK/'libs'),
             AIO_IMPLICIT_FP16_TRANSFORM_FILTER='^__disabled__$',AIO_QUANTIZE_INT8_FILTER='^__disabled__$')
    cmd=[sys.executable,'-u',str(WORK/'model_run.py'),stage]
    if repeat is not None: cmd.append(str(repeat))
    print('Stage',stage,'AIO',mode,'repeat',repeat,flush=True)
    records=[]
    with subprocess.Popen(cmd,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          text=True,errors='replace',bufsize=1) as child:
        for line in child.stdout:
            print(line,end='',flush=True)
            if line.startswith(('PROOF ','ROW ')):
                records.append(json.loads(line.split(' ',1)[1]))
        if child.wait():
            raise RuntimeError(f'{stage} failed for AIO={mode}, child exit {child.returncode}')
    if stage!='smoke':
        if len(records)!=1 or records[0]['mode']!=mode: raise ValueError('Missing trial record.')
        return records[0]


def logit_errors(phase):
    vectors=[]
    for mode in (0,1):
        data=array.array('f')
        data.frombytes((WORK/f'qual-{mode}-{phase}.f32').read_bytes())
        vectors.append(data)
    a,b=vectors
    if len(a)!=152064 or len(b)!=len(a):
        raise ValueError('Unexpected vocabulary size.')
    mse=sum((x-y)**2 for x,y in zip(a,b))
    norm=math.sqrt(mse/max(1e-30,sum(x*x for x in a)))
    return dict(relative_l2=norm,max_abs=max(abs(x-y) for x,y in zip(a,b)))


def qualify(off,on):
    if any(off[k] != on[k] for k in ('cpu_ids','numa','prompt_ids_sha256')):
        raise ValueError('Hardware placement or prompt token IDs changed between modes.')
    if off['prefill_events'] or off['decode_events']:
        raise ValueError('The AIO-off control recorded an AIO event.')
    if not (on['prefill_events'] or on['decode_events']):
        raise ValueError('No AIO execution observed during full-model qualification.')
    errors={phase:logit_errors(phase) for phase in ('prefill','decode')}
    print('LOGIT_CHECK '+json.dumps(errors),flush=True)
    if any(not math.isfinite(v['relative_l2']) or v['relative_l2']>.01 for v in errors.values()):
        raise ValueError('Relative L2 logit difference exceeds the 1% sanity threshold.')
    print('QUALIFIED '+json.dumps(dict(prefill_events=on['prefill_events'],decode_events=on['decode_events'],
          errors=errors,prefill_top1_agrees=off['prefill_logits']==on['prefill_logits'],
          decode_top1_agrees=off['decode_logits']==on['decode_logits'])),flush=True)


def main():
    MODEL.mkdir()
    info=meta()
    small=['config.json','tokenizer.json','tokenizer_config.json','vocab.json','merges.txt','model.safetensors.index.json']
    for name in small:
        fetch(name,info)
    index=json.loads((MODEL/small[-1]).read_text())
    shards=sorted(set(index['weight_map'].values()))
    if not shards or any(not n.endswith('.safetensors') for n in shards):
        raise ValueError('Checkpoint is not sharded safetensors.')
    weight_bytes=sum(info[n]['size'] for n in shards)
    disk=shutil.disk_usage(WORK)
    # Eviction reserve plus dependencies, small files and runtime scratch.
    if disk.free < weight_bytes + 3*GIB + max(4*GIB, .15*disk.total):
        raise ValueError(f'Worker filesystem has {disk.free/GIB:.1f} GiB free. Checkpoint requires '
                         f'{weight_bytes/GIB:.1f} GiB plus scratch and eviction headroom.')
    print(f'Worker filesystem free {disk.free/GIB:.1f} GiB; checkpoint {weight_bytes/GIB:.1f} GiB.',flush=True)
    # Install the HF frontend in emptyDir. These wheels do not depend on torch.
    subprocess.run([sys.executable,'-m','pip','install','--disable-pip-version-check','--no-cache-dir',
        '--only-binary=:all:','--target',str(WORK/'libs'),'transformers==4.44.2','tokenizers==0.19.1',
        'safetensors==0.4.5','huggingface-hub==0.25.2','numpy==1.26.4'],check=True)
    if (WORK/'libs/torch').exists(): raise RuntimeError('Unexpected replacement PyTorch.')
    deps={d.metadata['Name']:d.version for d in importlib.metadata.distributions(path=[str(WORK/'libs')])}
    print('STAGED_DEPS '+json.dumps(deps),flush=True)
    for mode in (0,1):
        execute('smoke',mode)
    for name in shards:
        fetch(name,info)
    off=execute('qualify',0)
    on=execute('qualify',1)
    qualify(off,on)
    for repeat in range(1,4):
        for mode in ((0,1) if repeat%2 else (1,0)):
            row=execute('timing',mode,repeat)
            if any(row[k]!=on[k] for k in ('cpu_ids','numa','prompt_ids_sha256')):
                raise ValueError('Placement or prompt changed during timing.')
    print('FULL_MODEL_COMPLETE',flush=True)


if __name__=='__main__':
    main()
