"""Review peak local storage before scheduling model downloads."""
import json
from subprocess import TimeoutExpired
from .provider_base import ProviderError

GIB = 1 << 30


def review(provider, config, image_gib=None, stage_gib=None):
    node = config['nodes'][0]
    try:
        result = provider.kubectl(['get', '--raw', f'/api/v1/nodes/{node}/proxy/stats/summary'], timeout=15)
        stats = json.loads(result.stdout)['node']
        nodefs, imagefs = stats['fs'], stats['runtime']['imageFs']
        available = [fs['availableBytes'] / GIB for fs in (nodefs, imagefs)]
        if any(fs['capacityBytes']<=0 or fs['availableBytes']<0 for fs in (nodefs,imagefs)):
            raise ValueError(f'{node}: kubelet reported invalid filesystem capacity.')
        reserve = max(5, *(fs['capacityBytes'] / GIB * .15 for fs in (nodefs, imagefs)))
        if any(fs.get('inodesFree') == 0 for fs in (nodefs, imagefs)):
            raise ValueError(f'{node}: filesystem has no free inodes.')
    except (ProviderError, OSError, TimeoutExpired, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError(f'{node}: unable to verify kubelet nodefs and imagefs capacity. Check access to node stats. {exc}') from exc
    q8 = config['profile']['quantization'] == 'Q8_0'
    stage = (9 if q8 else 6) if config.get('shared_pvc') or config.get('vendor') in ('openvino','ampere') else 0
    # Kubelet does not reliably expose a mount identity. Budget both uses together.
    images = image_gib or (10 if config.get('shared_pvc') else 22 if q8 else 16)
    if stage_gib is not None: stage = stage_gib
    required = stage + images + reserve
    detail = dict(node=node, node_free_gib=round(available[0],1), image_free_gib=round(available[1],1),
                  required_gib=round(required,1), image_budget_gib=images, staging_gib=stage, reserve_gib=round(reserve,1))
    if min(available) < required:
        raise ValueError(f'{node}: need an estimated {required:.1f} GiB including staging and reserve. '
                         f'Node filesystem has {available[0]:.1f} GiB and image filesystem {available[1]:.1f} GiB.')
    return detail
