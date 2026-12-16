# Every cluster gets a non-RDMA management node pool. Keep the original resource
# address and role label so an existing controller pool stays in place.
variable "create_operations_pool" {
  type        = bool
  default     = true
  description = "Retired input accepted for saved ORM variables. The management pool is always provisioned."
}

variable "operations_node_count" {
  type        = number
  default     = 1
  description = "Managed Kubernetes workers for cluster services; independent of RDMA worker count."
  validation {
    condition     = contains([1, 2], var.operations_node_count)
    error_message = "Keep at least one management worker. Choose 1 or 2."
  }
}

variable "operations_shape" {
  type        = string
  default     = "VM.Standard.E5.Flex"
  description = "x86 VM shape for controllers. Each VM uses 2 OCPUs and 16 GiB."
  validation {
    condition     = contains(["VM.Standard.E4.Flex", "VM.Standard.E5.Flex"], var.operations_shape)
    error_message = "Choose VM.Standard.E4.Flex or VM.Standard.E5.Flex."
  }
}

variable "operations_os_version" {
  type        = string
  default     = null
  description = "Oracle Linux family for batch controllers. New pools default to Oracle Linux 8."
  validation {
    condition     = var.operations_os_version == null ? true : contains(["Oracle Linux 8", "Oracle Linux 9"], var.operations_os_version)
    error_message = "Select Oracle Linux 8 or Oracle Linux 9."
  }
}

variable "operations_image_ocid" {
  type        = string
  default     = ""
  description = "Compatibility input for stacks with a saved controller image. New deployments select operations_os_version."
  validation {
    condition     = var.operations_image_ocid == "" || can(regex("^ocid1[.]image[.][^ ]+$", var.operations_image_ocid))
    error_message = "A saved controller image must be an image OCID. New deployments leave this compatibility input empty."
  }
}

locals {
  # Written only by the existing-stack overlay, from the pool recorded in that stack.
  operations_seed_path = "${path.module}/operations-image-seed.json"
  operations_seed      = fileexists(local.operations_seed_path) ? jsondecode(file(local.operations_seed_path)) : null
  operations_os        = coalesce(var.operations_os_version, try(local.operations_seed.os, null), "Oracle Linux 8")
  operations_major     = trimprefix(local.operations_os, "Oracle Linux ")
  operations_patch     = trimprefix(var.kubernetes_version, "v")
  operations_profile   = join("/", [local.operations_major, local.operations_patch, var.operations_shape, var.availability_domain])
  # Ordinary CPU OKE images, including the x86 Gen2 variant. Match patch boundaries literally.
  operations_pattern   = "^Oracle-Linux-${local.operations_major}[.][0-9]+(-Gen2)?-([0-9]{4}[.][0-9]{2}[.][0-9]{2})-([0-9]+)-OKE-${replace(local.operations_patch, ".", "[.]")}-([0-9]+)$"
  operations_use_seed  = try(local.operations_seed.shape == var.operations_shape && local.operations_seed.ad == var.availability_domain && can(regex(local.operations_pattern, local.operations_seed.name)), false)
  operations_use_saved = local.operations_seed == null && var.operations_image_ocid != ""
}

data "oci_core_image" "operations_saved" {
  count    = local.operations_use_saved ? 1 : 0
  image_id = var.operations_image_ocid
}

data "oci_containerengine_node_pool_option" "operations" {
  count                          = !local.operations_use_seed && !local.operations_use_saved ? 1 : 0
  node_pool_option_id            = "all"
  compartment_id                 = var.compartment_ocid
  node_pool_k8s_version          = var.kubernetes_version
  node_pool_os_arch              = "X86_64"
  should_list_all_patch_versions = true
}

locals {
  operations_candidates = {
    for s in toset(try(data.oci_containerengine_node_pool_option.operations[0].sources[*], [])) : s.image_id => {
      name  = s.source_name
      parts = regex(local.operations_pattern, s.source_name)
    } if s.source_type == "IMAGE" && try(length(s.image_id) > 0, false) && can(regex(local.operations_pattern, s.source_name))
  }
}

data "oci_core_shapes" "operations_candidate" {
  for_each            = local.operations_candidates
  compartment_id      = var.compartment_ocid
  availability_domain = var.availability_domain
  shape               = var.operations_shape
  image_id            = each.key
}

locals {
  # Highest numeric OKE build, then newest base date/revision, then OCID for stable ties.
  operations_ranked = sort([
    for id, c in local.operations_candidates :
    format("%020d|%s|%020d|%s", tonumber(c.parts[3]), c.parts[1], tonumber(c.parts[2]), id)
    if length(data.oci_core_shapes.operations_candidate[id].shapes) > 0
  ])
  operations_best_id = try(split("|", reverse(local.operations_ranked)[0])[3], "")
  operations_choice = local.operations_use_seed ? {
    image_id = local.operations_seed.image_id, name = local.operations_seed.name
    } : local.operations_use_saved ? {
    image_id = var.operations_image_ocid, name = try(data.oci_core_image.operations_saved[0].display_name, "")
    } : {
    image_id = local.operations_best_id, name = try(local.operations_candidates[local.operations_best_id].name, "")
  }
}

# The pin belongs to a profile, not to a worker count or the current catalog order.
# Reading .input also makes the concrete OCID available for review during the first Plan.
resource "terraform_data" "operations_image_pin" {
  for_each = toset([local.operations_profile])
  input    = local.operations_choice
  lifecycle {
    ignore_changes = [input]
    precondition {
      condition     = local.operations_seed == null || var.operations_image_ocid == "" || try(var.operations_image_ocid == local.operations_seed.image_id, false)
      error_message = "The saved controller image differs from the existing pool's migration record. Reconcile the existing stack before applying."
    }
    postcondition {
      condition     = self.input.image_id != "" && can(regex(local.operations_pattern, self.input.name))
      error_message = "No matching x86 CPU OKE worker image for ${local.operations_os}, Kubernetes ${local.operations_patch}, ${var.operations_shape} in ${var.availability_domain}. Check the regional OKE node pool options or choose another Oracle Linux version. For an old explicit pin, use the existing-stack overlay."
    }
  }
}

locals {
  operations_pinned = terraform_data.operations_image_pin[local.operations_profile].input
}

data "oci_core_shapes" "operations_pinned" {
  compartment_id      = var.compartment_ocid
  availability_domain = var.availability_domain
  shape               = var.operations_shape
  image_id            = local.operations_pinned.image_id
}

resource "oci_containerengine_node_pool" "operations" {
  # Preserve operations[0] for previously deployed stacks.
  count              = 1
  cluster_id         = oci_containerengine_cluster.this.id
  compartment_id     = var.compartment_ocid
  kubernetes_version = var.kubernetes_version
  name               = "${var.name_prefix}-operations"
  node_shape         = var.operations_shape
  freeform_tags      = local.tags

  node_shape_config {
    ocpus         = 2
    memory_in_gbs = 16
  }

  node_source_details {
    source_type = "IMAGE"
    image_id    = local.operations_pinned.image_id
  }

  initial_node_labels {
    key   = "oke-hpc-role"
    value = "operations"
  }

  node_config_details {
    size    = var.operations_node_count
    nsg_ids = [oci_core_network_security_group.oke_internal.id]
    # Leave fault_domains unset so OKE distributes VMs across the AD's fault domains.
    placement_configs {
      availability_domain = var.availability_domain
      subnet_id           = oci_core_subnet.private["workers"].id
    }
    node_pool_pod_network_option_details {
      cni_type          = "OCI_VCN_IP_NATIVE"
      max_pods_per_node = 31
      pod_subnet_ids    = [oci_core_subnet.private["pods"].id]
      pod_nsg_ids       = [oci_core_network_security_group.oke_internal.id]
    }
  }

  node_eviction_node_pool_settings {
    eviction_grace_duration              = "PT60M"
    is_force_delete_after_grace_duration = false
  }

  lifecycle {
    precondition {
      condition     = length(data.oci_core_shapes.operations_pinned.shapes) > 0
      error_message = "The pinned controller image is no longer compatible with this shape in this availability domain. Review an image change before scaling."
    }
  }
}

output "operations_pool_id" {
  description = "OCID of the required management node pool. Capacity and replacement in the UI use the separate RDMA pool."
  value       = one(oci_containerengine_node_pool.operations[*].id)
}

output "operations_worker_image_name" {
  description = "Oracle Linux OKE build pinned for batch controller workers."
  value       = local.operations_pinned.name
}

output "operations_worker_image_id" {
  description = "Exact regional image OCID used by the managed batch controller node pool."
  value       = local.operations_pinned.image_id
}
