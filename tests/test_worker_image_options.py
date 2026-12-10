import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pool_images", ROOT/"provisioning/pool-options.py")
images = importlib.util.module_from_spec(spec)
spec.loader.exec_module(images)
SHAPE = 'BM.Standard.A4.Ax.48'
ARM = 'Oracle-Linux-9.8-aarch64-2026.10.16-0-OKE-1.36.4-2067'
X86 = 'Oracle-Linux-8.10-Gen2-2026.10.16-0-OKE-1.36.4-2067'
PATCH = 'v1.36.4'

def src(name, image='id', kind='IMAGE'):
    return {'source-type':kind, 'source-name':name, 'image-id':image}

def opt(sources, shapes=(SHAPE,)):
    return {'shapes':list(shapes), 'sources':sources}

def shape_rows(image):
    return [{'shape':SHAPE, 'gpus':0}]

def test_tool_and_both_terraform_stacks_agree_on_worker_name_eligibility():
    pat = images.worker_pattern(PATCH)
    for path in (ROOT/'terraform/workload-pools.tf', ROOT/'profiles/standard-pool/main.tf'):
        line = next(s for s in path.read_text().splitlines() if s.strip().startswith('image_pattern = '))
        pattern = re.sub(r'\$\{replace\(trimprefix\(.*?, "v"\), "\.", "\[\.\]"\)\}', '1[.]36[.]4', line.split(' = "',1)[1][:-1])
        for name, expected in [(ARM,True),(X86,True),(X86.replace('Gen2','GPU'),False),
                               (ARM.replace('1.36.4-','1.36.40-'),False),(X86.split('-OKE')[0],False)]:
            assert bool(re.fullmatch(pattern,name)) == bool(pat.fullmatch(name)) == expected

def test_oke_exact_patch_arch_and_ad_only_and_rank_numeric_builds():
    opts = {'AARCH64':opt([src(ARM,'old'), src(ARM.replace('2067','30000'),'new'),
                           src(ARM,'wrong-ad'),src(ARM.replace('1.36.4-','1.36.40-'),'other-patch'),
                           src(ARM.split('-OKE')[0],'platform'),src(ARM,'wrong-source','CUSTOM'),
                           src(ARM.replace('aarch64','GPU'),'gpu'),src(ARM,None)]),
            'X86_64':opt([src(ARM,'old'),src(X86,'x86-on-other-shape')], ('BM.X86',))}
    looked = []
    def lookup(image):
        looked.append(image)
        return shape_rows(image) if image != 'wrong-ad' else [{'shape':'BM.Other','gpus':0},{'shape':SHAPE,'gpus':1}]
    result=images.image_catalog(opts,SHAPE,PATCH,lookup)
    assert result['status']=='matched' and result['shape_offered_for']==['AARCH64']
    assert [(r['image_id'],r['arch']) for r in result['image_options']]==[('new','AARCH64'),('old','AARCH64')]
    assert set(looked)=={'new','old','wrong-ad'}

@pytest.mark.parametrize('options,lookup,status',[
    ({'AARCH64':opt([src(ARM)],[])},shape_rows,'shape_not_offered'),
    ({'AARCH64':opt([src(ARM.split('-OKE')[0])])},shape_rows,'no_oke_image_for_patch'),
    ({'X86_64':opt([src(ARM)])},shape_rows,'no_oke_image_for_patch'),
    ({'AARCH64':opt([src(ARM)])},lambda _: [],'no_image_for_shape_in_ad'),
    ({'AARCH64':opt([src(ARM)]),'X86_64':opt([src(X86,'another')])},shape_rows,'ambiguous_architecture'),
])
def test_no_unusable_image_is_reported(options,lookup,status):
    result=images.image_catalog(options,SHAPE,PATCH,lookup)
    assert result['status']==status and result['image_options']==[]

def test_regional_cli_requires_no_cluster_or_reference_pool_and_no_capacity_call(monkeypatch,capsys):
    cmds=[]
    def oci(cmd, **kwargs):
        cmds.append(cmd)
        assert '--auth' not in cmd and cmd[cmd.index('--region')+1]=='eu-frankfurt-1'
        assert cmd[cmd.index('--compartment-id')+1]=='comp'
        if cmd[1:4]==['ce','node-pool-options','get']:
            assert cmd[cmd.index('--node-pool-option-id')+1]=='all'
            assert cmd[cmd.index('--node-pool-k8s-version')+1]==PATCH
            arch=cmd[cmd.index('--node-pool-os-arch')+1]
            val=opt([src(ARM,'valid'),src(ARM.split('-OKE')[0],'plain')]) if arch=='AARCH64' else opt([],[])
        else:
            assert cmd[1:4]==['compute','shape','list'] and cmd[cmd.index('--availability-domain')+1]=='AD-1'
            assert cmd[cmd.index('--image-id')+1]=='valid'
            val=shape_rows('valid')
        return SimpleNamespace(returncode=0,stdout=json.dumps({'data':val}))
    monkeypatch.setattr(images.subprocess,'run',oci)
    monkeypatch.setattr(sys,'argv',['pool-options','--images-only','--cluster','all','--ad','AD-1',
                         '--region','eu-frankfurt-1','--compartment','comp','--kubernetes-version',PATCH,'--shape',SHAPE,'--image','plain'])
    assert images.main()==2
    out=json.loads(capsys.readouterr().out)
    assert len(cmds)==3 and out['status']=='matched' and out['image_listed_by_oke'] is False
    assert out['image_options']==[dict(name=ARM,image_id='valid',arch='AARCH64')]

def test_api_error_is_not_an_empty_catalog():
    def unavailable(_):
        raise ValueError('NotAuthorizedOrNotFound')
    with pytest.raises(ValueError,match='NotAuthorizedOrNotFound'):
        images.image_catalog({'AARCH64':opt([src(ARM)])},SHAPE,PATCH,unavailable)


def test_terraform_and_cli_read_their_respective_shape_record():
    # OCI CLI ListShapes JSON uses "shape". The locked Terraform provider flattens
    # that SDK field as "name". A CLI-shaped fixture cannot test the Terraform side.
    tf = (ROOT/'terraform/workload-pools.tf').read_text()
    binding = re.search(r'for\s+(\w+)\s+in\s+data\.oci_core_shapes\.workload_candidate\[id\]\.shapes\s*:\s*([^\n]+)', tf)
    assert binding, 'Find the provider-record predicate before checking its field contract'
    refs = set(re.findall(r'\b' + re.escape(binding[1]) + r'\.(\w+)', binding[2]))
    tf_record = {'name': SHAPE, 'gpus': 0}
    assert refs and refs <= tf_record.keys(), f'Unsupported OCI Terraform shape fields: {refs - tf_record.keys()}'
    assert SHAPE in images.cpu_shapes([{'shape': SHAPE, 'gpus': 0}])


@pytest.mark.skipif(not (shutil.which('terraform') or shutil.which('tofu')), reason='requires Terraform or OpenTofu CLI; no OCI account or provider download needed')
def test_terraform_filters_typed_provider_shape_records(tmp_path):
    # Exercise the real Terraform expression, rather than the CLI JSON implementation above.
    # oracle/oci 9.9.0: the nested shapes record contains name and gpus; shape is a query argument.
    tf = (ROOT/'terraform/workload-pools.tf').read_text()
    block = tf[tf.index('  compatible = '):tf.index('  offered_arches = ')]
    lookup = 'data.oci_core_shapes.workload_candidate[id].shapes'
    assert block.count(lookup) == 1
    (tmp_path/'main.tf').write_text(
        'variable "shape_results" { type = map(list(object({name=string, gpus=number}))) }\n'
        'variable "candidates" { type = map(object({pool=string, id=string})) }\n'
        'variable "pools" { type = map(object({shape=string})) }\n'
        'locals {\n  candidates = var.candidates\n  auto_pools = var.pools\n'
        + block.replace(lookup, 'var.shape_results[id]') + '}\n')
    arm, x86 = SHAPE, 'BM.Standard.E6.Ax.192'
    pools = {k: {'shape': s} for k, s in [('arm', arm), ('x86', x86), ('unavailable', arm)]}
    rows = [('arm-ok', 'arm', [(arm, 0)]), ('x86-ok', 'x86', [(x86, 0)]),
            ('gpu', 'arm', [(arm, 2)]), ('other', 'arm', [(x86, 0)]), ('empty', 'unavailable', [])]
    (tmp_path/'catalog.auto.tfvars.json').write_text(json.dumps({
        'pools': pools, 'candidates': {k: {'pool':pool, 'id':k} for k,pool,_ in rows},
        'shape_results': {k:[{'name':n, 'gpus':g} for n,g in records] for k,_,records in rows}}))
    result = subprocess.run([shutil.which('terraform') or shutil.which('tofu'), 'console', '-no-color'], cwd=tmp_path,
                            input='jsonencode({for k, v in local.compatible : k => [for c in v : c.id]})\n',
                            text=True, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert json.loads(json.loads(result.stdout)) == {'arm':['arm-ok'], 'x86':['x86-ok'], 'unavailable':[]}
