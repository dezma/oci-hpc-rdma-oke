# OKE takes a node_shape_config only for a flexible VM. Never use sizing left
# in the Console when a pool switches to a fixed shape or to RDMA.
locals {
  workload_flex = { for key, p in merge({
    primary = {
      shape = local.primary_shape, ad = var.availability_domain, rdma = local.rdma_enabled,
      ocpus = var.primary_ocpus, memory_in_gbs = var.primary_memory_in_gbs
    }
    }, local.extra_pools) : key => {
    shape = p.shape, ad = p.ad, ocpus = p.ocpus, memory_in_gbs = p.memory_in_gbs
  } if !p.rdma && startswith(p.shape, "VM.") && endswith(p.shape, ".Flex") }
}

# This query uses only stack inputs. It can reject an invalid size during Plan
# even on a new cluster with no node pools, image pins or cluster OCID yet.
data "oci_core_shapes" "workload_flex_limits" {
  for_each            = local.workload_flex
  compartment_id      = var.compartment_ocid
  availability_domain = each.value.ad
  shape               = each.value.shape

  lifecycle {
    precondition {
      condition = try(each.value.ocpus >= 1 && floor(each.value.ocpus) == each.value.ocpus &&
      each.value.memory_in_gbs >= 1 && floor(each.value.memory_in_gbs) == each.value.memory_in_gbs, false)
      error_message = "Pool ${each.key} (${each.value.shape}): set both OCPUs per Flex VM and Memory per Flex VM (GB) to positive whole numbers."
    }
    postcondition {
      condition = try(length(self.shapes) == 1 && self.shapes[0].name == each.value.shape &&
        self.shapes[0].is_flexible && self.shapes[0].gpus == 0 &&
        each.value.ocpus >= self.shapes[0].ocpu_options[0].min && each.value.ocpus <= self.shapes[0].ocpu_options[0].max &&
        each.value.memory_in_gbs >= self.shapes[0].memory_options[0].min_in_gbs &&
        each.value.memory_in_gbs <= self.shapes[0].memory_options[0].max_in_gbs &&
        each.value.memory_in_gbs >= each.value.ocpus * coalesce(self.shapes[0].memory_options[0].min_per_ocpu_in_gbs, 0) &&
        (coalesce(self.shapes[0].memory_options[0].max_per_ocpu_in_gbs, 0) == 0 ||
      each.value.memory_in_gbs <= each.value.ocpus * coalesce(self.shapes[0].memory_options[0].max_per_ocpu_in_gbs, 0)), false)
      error_message = "Pool ${each.key}: ${each.value.shape} requires a compatible CPU Flex size in ${each.value.ad}. ${try(format("Requested %g OCPUs / %g GB per worker. Catalog: %g–%g OCPUs, %g–%g GB total, %g–%g GB per OCPU.", each.value.ocpus, each.value.memory_in_gbs, self.shapes[0].ocpu_options[0].min, self.shapes[0].ocpu_options[0].max, self.shapes[0].memory_options[0].min_in_gbs, self.shapes[0].memory_options[0].max_in_gbs, self.shapes[0].memory_options[0].min_per_ocpu_in_gbs, self.shapes[0].memory_options[0].max_per_ocpu_in_gbs), "Compute did not return a complete sizing range. Check this shape in the selected AD.")}"
    }
  }
}
