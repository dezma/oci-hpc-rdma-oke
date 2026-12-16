import gzip
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("capacity_report", ROOT/"provisioning/review-pool-capacity.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def test_console_exposes_a_separate_shape_and_count_for_each_selected_node_pool():
    subprocess.run([sys.executable, ROOT/"provisioning/generate-pool-form.py", "--check"], check=True)
    schema = yaml.safe_load((ROOT/"terraform/schema.yaml").read_text())
    groups = schema["variableGroups"]
    fields = schema["variables"]
    assert fields["workload_pool_count"]["default"] == 1
    assert all(fields[f]["type"] == "oci:core:instanceshape:name" for f in
               ["node_shape"]+[f"pool_{i:02}_shape" for i in range(2,17)])
    for count in (1, 2, 3, 16):
        selected = [g for g in groups if g["title"].startswith("Workload node pool ") and
                    (not g.get("visible") or g["visible"]["ge"][1] <= count)]
        assert len(selected) == count
        assert "node_shape" in selected[0]["variables"]
        for i, group in enumerate(selected[1:], 2):
            p=f"pool_{i:02}"
            assert group["visible"]["ge"] == ["${workload_pool_count}",i]
            assert {p+"_name",p+"_network",p+"_workers",p+"_shape",p+"_image_ocid"} <= set(group["variables"])
            assert fields[p+"_network"]["enum"] == ["RDMA","Non-RDMA"]
            assert fields[p+"_image_ocid"]["visible"] == {"eq":["${"+p+"_network}", "RDMA"]}
    hcl=(ROOT/"terraform/workload-pools.tf").read_text().split('resource "oci_containerengine_node_pool" "workload"')[1]
    assert re.search(r"for_each\s*= local\.extra_pools", hcl)
    assert re.search(r"node_shape\s*= each\.value\.shape", hcl)
    assert re.search(r"size\s*= each\.value\.count", hcl)
    assert re.search(r"cluster_id\s*= oci_containerengine_cluster\.this\.id", hcl)


def pool(name, shape, count, *, before=None, action="create"):
    def obj(n):
        return {"node_shape":shape,"compartment_id":"c","node_config_details":[{"size":n,
                "placement_configs":[{"availability_domain":"AD1"}]}]}
    return {"type":"oci_containerengine_node_pool","mode":"managed",
            "address":"oci_containerengine_node_pool."+name, "change":{"actions":[action],
            "before":obj(before) if before is not None else None, "after":obj(count)}}


def test_plan_review_counts_three_distinct_shapes_and_skips_controllers():
    changes=[pool("rdma","BM.Previous",2,before=2,action="no-op"),
             pool('workload["test-x86"]',"BM.X86",2), pool('workload["test-arm"]',"BM.Arm",1),
             pool("operations[0]","VM.Flex",1)]
    raw=gzip.compress(json.dumps({"resource_changes":changes}).encode())
    target, old, rows=report.plan_targets(report.read_plan(io.BytesIO(raw)), "c")
    assert [(r["pool"],r["shape"],r["workers"]) for r in rows]==[
        ("primary","BM.Previous",2),("test-x86","BM.X86",2),("test-arm","BM.Arm",1)]
    assert report.demand(target,old,None)=={("AD1","BM.X86"):2,("AD1","BM.Arm"):1}
    with pytest.raises(ValueError, match="compartment"):
        report.plan_targets({"resource_changes":changes}, "other")
    changes[0]["change"]["actions"]=["delete","create"]
    with pytest.raises(ValueError, match="deletes or replaces"):
        report.plan_targets({"resource_changes":changes}, "c")


def test_direct_cli_plans_use_the_actual_pool_fields(tmp_path):
    """Exercise the real Terraform input mapping without contacting OCI when Terraform is installed."""
    tf=shutil.which("terraform") or shutil.which("tofu")
    if not tf: pytest.skip("requires Terraform or OpenTofu CLI for local plan simulation")
    base=ROOT/"terraform"
    (tmp_path/"form.tf").write_bytes((base/"node-pool-form.tf").read_bytes())
    rest=(base/"workload-pools.tf").read_text()
    # The same expressions and validation conditions that feed the managed node pool.
    config=rest.split('  # OCI Compute Clusters support')[0]+'}\n'
    prec=(base/"locals.tf").read_text().split('  lifecycle {\n',1)[1].split('    # Primary pool checks',1)[0]
    (tmp_path/"main.tf").write_text(config+'\nvariable "availability_domain" { default = "AD1" }\n'
        +'resource "terraform_data" "preflight" {\n lifecycle {\n'+prec+' }\n}\n'
        +'resource "terraform_data" "pool" {\n for_each = local.extra_pools\n input = each.value\n}\n')
    def run(*args, ok=True):
        res=subprocess.run([tf,*args],cwd=tmp_path,text=True,capture_output=True,timeout=45)
        if ok: assert res.returncode==0, res.stderr
        return res
    inputs={"workload_pool_count":2, "pool_02_name":"x86","pool_02_shape":"BM.X86","pool_02_workers":2}
    def save(): (tmp_path/"terraform.tfvars.json").write_text(json.dumps(inputs))
    save();run("init","-backend=false","-input=false");run("apply","-input=false","-auto-approve")
    inputs.update(workload_pool_count=3,pool_03_name="arm",pool_03_manual_shape=True,
                  pool_03_shape_name=" BM.Arm ",pool_03_shape="BM.Stale",pool_03_workers=1)
    save();run("plan","-out=plan","-input=false")
    changes={c["address"]:c["change"] for c in json.loads(run("show","-json","plan").stdout)["resource_changes"]}
    assert changes['terraform_data.pool["x86"]']["actions"]==["no-op"]
    assert changes['terraform_data.pool["arm"]']["actions"]==["create"]
    assert changes['terraform_data.pool["arm"]']["after"]["input"]["rdma"] is False
    assert changes['terraform_data.pool["arm"]']["after"]["input"]["shape"]=="BM.Arm"
    inputs["pool_03_name"]="x86";save()
    assert "unique name" in run("plan","-no-color",ok=False).stderr
    inputs.update(pool_03_name="fabric",pool_03_network="RDMA");save()
    assert "HPC image" in run("plan","-no-color",ok=False).stderr


def test_capacity_uses_the_size_of_each_flex_worker_and_rejects_an_unmatched_report():
    shape='VM.Standard.E6.Ax.Flex'
    changes=[pool('rdma',shape,1),pool('workload["small"]',shape,2),pool('workload["fixed"]','BM.X86',1)]
    for change,cpu in zip(changes,(20,10)):
        change['change']['after']['node_shape_config']=[{'ocpus':cpu,'memory_in_gbs':32}]
    targets,before,rows=report.plan_targets({'resource_changes':changes},'c')
    assert report.demand(targets,before,None)=={('AD1',shape,20,32):1,('AD1',shape,10,32):2,('AD1','BM.X86'):1}
    assert rows[0]['ocpus']==20 and rows[1]['memory_in_gbs']==32
    response={'availability-domain':'AD1','shape-availabilities':[{'instance-shape':shape,'availability-status':'AVAILABLE',
        'available-count':5,'instance-shape-config':{'ocpus':10,'memory-in-gbs':32}}]}
    assert report.assess(response,'AD1',shape,2,(10,32))==('AVAILABLE',5)
    assert report.assess(response,'AD1',shape,1,(20,32))==('UNKNOWN',None)
    del changes[0]['change']['after']['node_shape_config']
    with pytest.raises(ValueError,match='Missing VM size'):
        report.plan_targets({'resource_changes':changes},'c')


def test_flex_node_blocks_use_only_the_selected_pool_configuration(tmp_path):
    tf=shutil.which('terraform') or shutil.which('tofu')
    if not tf: pytest.skip('requires Terraform or OpenTofu CLI, no OCI credentials or provider')
    base=ROOT/'terraform'
    flex=(base/'workload-flex.tf').read_text().split('data "oci_core_shapes"',1)[0]
    extra=(base/'workload-pools.tf').read_text().split('  # OCI Compute Clusters support',1)[0]+'}\n'
    (tmp_path/'form.tf').write_bytes((base/'node-pool-form.tf').read_bytes())
    (tmp_path/'main.tf').write_text(extra+flex+
        '\nvariable "availability_domain" { default="AD1" }\nvariable "primary_ocpus" { default=20 }\n'
        'variable "primary_memory_in_gbs" { default=32 }\n'
        'locals {\n primary_shape="VM.Standard.E6.Ax.Flex"\n rdma_enabled=false\n}\n')
    values={'workload_pool_count':4,'pool_02_name':'arm','pool_02_shape':'VM.Standard.A4.Ax.Flex','pool_02_ocpus':10,'pool_02_memory_in_gbs':32,
        'pool_03_name':'fixed','pool_03_shape':'BM.Optimized3.36','pool_03_ocpus':99,'pool_03_memory_in_gbs':1,
        'pool_04_name':'fabric','pool_04_shape':'BM.Optimized3.36','pool_04_network':'RDMA','pool_04_ocpus':4,
        'pool_05_shape':'VM.Standard.A4.Ax.Flex','pool_05_ocpus':44,'pool_05_memory_in_gbs':64}
    (tmp_path/'terraform.tfvars.json').write_text(json.dumps(values))
    expressions=['lookup(local.workload_flex, "primary", null)[*]','lookup(local.workload_flex, each.key, null)[*]']
    for f,expr in zip(['oke.tf','workload-pools.tf'],expressions):
        block=(base/f).read_text().split('dynamic "node_shape_config"',1)[1].split('\n  }',1)[0]
        assert expr in block and 'node_shape_config.value.ocpus' in block and 'node_shape_config.value.memory_in_gbs' in block
    line='jsonencode({for k in ["primary","arm","fixed","fabric","test-05"] : k => [for s in '+expressions[1].replace('each.key','k')+' : [s.ocpus,s.memory_in_gbs]]})'
    res=subprocess.run([tf,'console','-no-color'],cwd=tmp_path,input=line+'\n',text=True,capture_output=True,timeout=45)
    assert res.returncode==0,res.stderr
    assert json.loads(json.loads(res.stdout))=={'primary':[[20,32]],'arm':[[10,32]],'fixed':[],'fabric':[],'test-05':[]}
