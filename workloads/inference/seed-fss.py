"""Render a complete seeding Job that streams verified shards directly into an FSS claim."""
import argparse
import json
from pathlib import Path
import re

def copy_model(profile):
    import errno
    import hashlib
    import os
    import shutil
    import tempfile
    import urllib.request
    parent = Path('/shared/models') / profile['model_revision']
    parent.mkdir(parents=True, exist_ok=True)
    target = parent / profile['quantization']
    def verify(folder):
        for name,digest in profile['shards'].items():
            with (folder/name).open('rb') as source:
                if hashlib.file_digest(source,'sha256').hexdigest() != digest:
                    raise ValueError('Checksum mismatch for '+name)
    if target.exists():
        verify(target)
        return
    temp = Path(tempfile.mkdtemp(dir=parent))
    try:
        for name in profile['shards']:
            url = 'https://huggingface.co/'+profile['model']+'/resolve/'+profile['model_revision']+'/'+name
            with urllib.request.urlopen(url,timeout=90) as stream, (temp/name).open('wb') as output:
                shutil.copyfileobj(stream,output,1024*1024)
            (temp/name).chmod(0o644)
        verify(temp)
        temp.chmod(0o755)
        try: os.rename(temp,target)
        except OSError as exc:
            if exc.errno not in (errno.EEXIST,errno.ENOTEMPTY): raise
            verify(target)
    finally:
        if temp.exists(): shutil.rmtree(temp)

if __name__=='__main__':
    import inspect
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ('namespace','claim','image'): parser.add_argument('--'+arg,required=True)
    parser.add_argument('--quant',choices=['Q4_K_M','Q8_0'],default='Q8_0')
    parser.add_argument('--arch',choices=['amd64','arm64'],default='amd64')
    parser.add_argument('--pull-secret')
    a=parser.parse_args()
    if not re.fullmatch(r'[a-z0-9][a-z0-9./:_-]+@sha256:[0-9a-f]{64}',a.image): parser.error('Use an image by digest')
    profile=json.loads(Path(__file__).with_name('profile-zendnn.json' if a.quant=='Q8_0' else 'profile.json').read_text())
    code='from pathlib import Path\n'+inspect.getsource(copy_model)+'\ncopy_model('+repr(profile)+')\nprint("Model verified")'
    box=dict(name='seed',image=a.image,command=['python3','-c',code],volumeMounts=[dict(name='models',mountPath='/shared')],
             securityContext=dict(runAsNonRoot=True,runAsUser=65532,allowPrivilegeEscalation=False,capabilities={'drop':['ALL']}))
    pod=dict(restartPolicy='Never',automountServiceAccountToken=False,nodeSelector={'kubernetes.io/arch':a.arch},
             containers=[box],volumes=[dict(name='models',persistentVolumeClaim=dict(claimName=a.claim))])
    if a.pull_secret: pod['imagePullSecrets']=[dict(name=a.pull_secret)]
    print(json.dumps(dict(apiVersion='batch/v1',kind='Job',metadata=dict(generateName='oke-hpc-seed-',namespace=a.namespace),
                     spec=dict(backoffLimit=2,activeDeadlineSeconds=7200,template=dict(spec=pod))),indent=2))
