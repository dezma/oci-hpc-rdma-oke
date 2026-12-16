#!/usr/bin/env python3
"""Review, launch or read a parallel CPU comparison from the operator VM."""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'workloads/inference'))
from submit import api


def main():
    p=argparse.ArgumentParser(description=__doc__)
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument('--worker',nargs=2,action='append',metavar=('NODE','IMAGE_DIGEST'),help='Repeat once per selected pool')
    group.add_argument('--start',type=Path,help='Reviewed launch JSON from --save')
    group.add_argument('--status',metavar='RUN_ID')
    p.add_argument('--confirm',help='Exact operator environment name, required for --start')
    p.add_argument('--threads',default=16,type=int);p.add_argument('--tokens',default=128,type=int);p.add_argument('--repeats',default=3,type=int)
    p.add_argument('--mode',choices=['ggml','vendor','vendor-q8'],default='ggml',help='Use vendor-q8 for matched vendor runs on all pools')
    p.add_argument('--quant',choices=['Q4_K_M','Q8_0'],default='Q4_K_M')
    p.add_argument('--intel-runtime',choices=['mkl','openvino'],default='openvino')
    p.add_argument('--shared-pvc')
    p.add_argument('--image-budget-gib',type=int)
    p.add_argument('--save',type=Path,help='Save the reviewed form and signature before launch')
    a=p.parse_args()
    if a.worker:
        if a.confirm: p.error('--confirm is only used with --start.')
        if a.mode=='ggml' and len(a.worker)<2: p.error('Select two or more pools for a simultaneous GGML comparison.')
        form={'selections':[{'node':n,'image':img} for n,img in a.worker],
              'threads':a.threads,'tokens':a.tokens,'repeats':a.repeats,'check_storage':True,
              'mode':a.mode,'intel_runtime':a.intel_runtime,'baseline_quant':a.quant,'shared_pvc':a.shared_pvc,'image_budget_gib':a.image_budget_gib}
        review=api('/pool-comparisons/preview',form)
        result={'total':review['total'],'storage':review['storage'],'pools':[{'pool':c['pool'],'node':c['nodes'][0],'shape':c['shape'],'arch':c['arch'],'image':c['image']} for c in review['config']['pools']],
                'form':form,'review':review['review']}
        if a.save:a.save.write_text(json.dumps(result,indent=2)+'\n')
    elif a.start:
        if not a.confirm:p.error('--start requires --confirm with the environment name.')
        reviewed=json.loads(a.start.read_text()); result=api('/pool-comparisons/runs',
            {'form':reviewed['form'],'review':reviewed['review'],'confirmation':a.confirm})
    else:
        if not re.fullmatch('[a-f0-9]{32}',a.status):p.error('Invalid run ID.')
        detail=api('/runs/'+a.status)
        if detail.get('kind')!='pool-comparison':p.error('Run ID is not a pool comparison.')
        result={k:detail.get(k) for k in ('id','state','progress','groups','overlap','error')}
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    try:main()
    except (OSError,ValueError,KeyError) as exc:sys.exit(str(exc))
