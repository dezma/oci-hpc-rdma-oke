"""Exercise pool placement at plan time using only Terraform's built-in provider."""
import json
from pathlib import Path
import re
import shutil
import subprocess

import pytest


@pytest.mark.skipif(shutil.which("terraform") is None, reason="requires the Terraform CLI")
def test_adding_rdma_pools_preserves_standard_pool_placement(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "terraform/workload-pools.tf").read_text()
    placement = re.search(r"^\s*compute_cluster_id\s*=\s*(.+)$", source, re.MULTILINE)[1]
    # Model the OCI provider's ForceNew placement attribute with triggers_replace.
    # The new Compute Cluster ID is unknown until its first apply.
    # Make the collection unavailable at plan time when a cluster is added,
    # as in the Resource Manager plan that marked the standard IDs unknown.
    placement = placement.replace("oci_core_compute_cluster.workload", "terraform_data.directory.output")
    config = """
variable "rdma_pools" { type = set(string) }
locals {
  pools = merge({ standard_a = { rdma = false }, standard_b = { rdma = false } },
                { for k in var.rdma_pools : k => { rdma = true } })
}
resource "terraform_data" "cluster" { for_each = var.rdma_pools }
resource "terraform_data" "directory" {
  input = { for k, cluster in terraform_data.cluster : k => { id = cluster.id } }
}
resource "terraform_data" "pool" {
  for_each = local.pools
  triggers_replace = { cluster_id = PLACEMENT }
}
"""
    (tmp_path / "main.tf").write_text(config.replace("PLACEMENT", placement))

    def terraform(*args):
        result = subprocess.run(["terraform", *args], cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result.stdout

    terraform("init", "-input=false", "-no-color")
    terraform("apply", "-auto-approve", "-input=false", "-var=rdma_pools=[]")
    terraform("plan", "-input=false", "-out=preview", '-var=rdma_pools=["fabric"]')
    changes = json.loads(terraform("show", "-json", "preview"))["resource_changes"]
    by_address = {r["address"]: r["change"] for r in changes}
    for pool in ("standard_a", "standard_b"):
        assert by_address[f'terraform_data.pool["{pool}"]']["actions"] == ["no-op"]
    assert by_address['terraform_data.cluster["fabric"]']["actions"] == ["create"]
    fabric = by_address['terraform_data.pool["fabric"]']
    assert fabric["actions"] == ["create"]
    assert fabric["after_unknown"]["triggers_replace"]["cluster_id"] is True
