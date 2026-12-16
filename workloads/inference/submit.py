"""Use the Control Center queue from a fresh operator login. No shell helpers needed."""
import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

BASE='http://127.0.0.1:8000/api/v1/benchmarks'
def api(path,data=None):
    token=Path('/etc/oke-hpc-control/admin.token').read_text().strip()
    req=urllib.request.Request(BASE+path,data=json.dumps(data).encode() if data is not None else None,
                               headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    try:
        with urllib.request.urlopen(req,timeout=150) as r:return json.load(r)
    except urllib.error.HTTPError as e:raise SystemExit(e.read().decode()) from None

def main():
    p=argparse.ArgumentParser(description=__doc__)
    g=p.add_mutually_exclusive_group();g.add_argument('--workers',action='store_true');g.add_argument('--status',metavar='RUN_ID')
    p.add_argument('--image');p.add_argument('--nodes',nargs='+')
    p.add_argument('--goal',choices=['kernels','replicas','shard','paired'],default='kernels')
    p.add_argument('--optimized-image',help='Optional digest-preserving registry mirror of the A4 vendor image')
    p.add_argument('--shared-pvc', help='Existing model input PVC in the workload namespace')
    p.add_argument('--backend',choices=['ggml','mkl'],default='ggml')
    p.add_argument('--threads',type=int,default=8);p.add_argument('--tokens',type=int,default=32)
    p.add_argument('--repeats',type=int,default=1);p.add_argument('--confirm',help='Exact environment name; without this only review the plan.')
    p.add_argument('--paths',choices=['auto','tcp'],default='auto',help='Auto adds an RDMA leg only on an RDMA pool')
    a=p.parse_args()
    if a.workers:result=api('/catalog')['workers']
    elif a.status:
        if not re.fullmatch('[a-f0-9]{32}',a.status):p.error('Invalid run ID')
        s=api('/runs/'+a.status);result={k:s.get(k) for k in ('id','state','progress','groups','error')}
    else:
        if not a.image or not a.nodes:p.error('Specify --image and --nodes')
        form={k:getattr(a,k) for k in ('image','nodes','goal','backend','threads','tokens','repeats','paths')}
        if a.shared_pvc:form['shared_pvc']=a.shared_pvc
        if a.optimized_image:form['optimized_image']=a.optimized_image
        r=api('/inference/preview',form)
        result=({'review':r['review'],'trials':r['total'],'form':form} if a.confirm is None else
                api('/inference/runs',{'form':form,'review':r['review'],'confirmation':a.confirm}))
    print(json.dumps(result,indent=2))
if __name__=='__main__':
    try:main()
    except (OSError,ValueError) as exc:sys.exit(str(exc))
