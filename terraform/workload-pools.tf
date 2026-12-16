# Keys are Terraform identities. Growing or reordering this map does not renumber pools.
variable "additional_worker_pools" {
  type        = string
  default     = "{}"
  description = "Pool definitions keyed by name. Flex VMs require ocpus and memory_in_gbs per worker. RDMA requires a bare-metal shape and image_ocid."
  validation {
    condition = can(keys(jsondecode(var.additional_worker_pools))) && try(
      length(keys(jsondecode(var.additional_worker_pools))) <= 15 && alltrue([
        for key, p in jsondecode(var.additional_worker_pools) :
        can(regex("^[a-z][a-z0-9-]{0,30}[a-z0-9]$|^[a-z]$", key)) &&
        !contains(["primary", "standard", "operations", "rdma"], key) &&
        length(setsubtract(keys(p), ["type", "shape", "workers", "ad", "image_ocid", "ocpus", "memory_in_gbs"])) == 0 &&
        contains(["RDMA", "Non-RDMA"], p.type) &&
        (can(regex("^BM[.][A-Za-z0-9.]+$", p.shape)) || (p.type == "Non-RDMA" && can(regex("^VM[.](Standard|Optimized)[A-Za-z0-9.]+$", p.shape)) && !endswith(p.shape, ".Micro"))) &&
        (startswith(p.shape, "VM.") && endswith(p.shape, ".Flex") ?
          try(p.ocpus == tonumber(p.ocpus) && floor(p.ocpus) == p.ocpus && p.ocpus >= 1 &&
          p.memory_in_gbs == tonumber(p.memory_in_gbs) && floor(p.memory_in_gbs) == p.memory_in_gbs && p.memory_in_gbs >= 1, false) :
        !contains(keys(p), "ocpus") && !contains(keys(p), "memory_in_gbs")) &&
        p.workers == tonumber(p.workers) && floor(p.workers) == p.workers && p.workers >= 0 && p.workers <= 64 &&
        (try(p.ad, "") == "" || can(regex("^[A-Za-z0-9:-]+$", p.ad))) &&
        (p.type == "RDMA" ? can(regex("^ocid1[.]image[.][A-Za-z0-9.-]+$", p.image_ocid)) : !contains(keys(p), "image_ocid"))
    ]), false)
    error_message = "Use up to 15 named pools, RDMA or Non-RDMA, and 0–64 workers. Only a Non-RDMA Flex VM takes ocpus and memory_in_gbs; both must be positive whole numbers. RDMA requires a supported bare-metal shape and image_ocid."
  }
}

locals {
  cpu_shape_pattern = "^(BM[.][A-Za-z0-9.]+|VM[.](Standard|Optimized)[A-Za-z0-9.]+)$"
  # Keep the same resource addresses for pools already owned by this stack.
  legacy_pools = { for k, p in jsondecode(var.additional_worker_pools) : k => {
    rdma          = p.type == "RDMA"
    shape         = p.shape
    count         = p.workers
    ad            = coalesce(try(p.ad, ""), var.availability_domain)
    image         = try(p.image_ocid, "")
    ocpus         = try(p.ocpus, null)
    memory_in_gbs = try(p.memory_in_gbs, null)
  } }
  active_console_rows = [for i, p in local.console_pool_rows : p if i + 2 <= var.workload_pool_count]
  # Group before validation so a duplicate produces a clear error, never an overwritten pool.
  console_groups = { for p in local.active_console_rows : p.name => p... }
  console_pools = { for k, group in local.console_groups : k => {
    rdma          = group[0].type == "RDMA"
    shape         = group[0].shape
    count         = group[0].workers
    ad            = coalesce(group[0].ad, var.availability_domain)
    image         = group[0].type == "RDMA" ? group[0].image_ocid : ""
    ocpus         = group[0].ocpus
    memory_in_gbs = group[0].memory_in_gbs
  } if can(regex(local.cpu_shape_pattern, group[0].shape)) && !endswith(group[0].shape, ".Micro") && (group[0].type != "RDMA" || startswith(group[0].shape, "BM.")) }
  extra_pools = merge(local.legacy_pools, local.console_pools)
  # OCI Compute Clusters support these CPU shapes; also check live OKE, AD and image offerings.
  oke_fabric_shapes = ["BM.Optimized3.36", "BM.HPC2.36"]
  extra_fabric      = { for k, p in local.extra_pools : k => p if p.rdma }
  # Only older processor presets retain an explicit primary pin. Non-RDMA always uses OKE selection.
  auto_pools = merge(
    local.primary_auto_image ? { primary = { shape = local.primary_shape, ad = var.availability_domain } } : {},
    { for k, p in local.extra_pools : k => { shape = p.shape, ad = p.ad } if !p.rdma }
  )
  workload_arches = length(local.auto_pools) > 0 ? toset(["X86_64", "AARCH64"]) : toset([])
  # Platform, GPU and service images do not qualify. OKE sources and Compute image/shape compatibility determine architecture.
  image_pattern = "^Oracle-Linux-[89][.][0-9]+(-(Gen2|aarch64|ARM64))*-([0-9]{4}[.][0-9]{2}[.][0-9]{2})-([0-9]+)(-(Gen2|aarch64|ARM64))*-OKE-${replace(trimprefix(var.kubernetes_version, "v"), ".", "[.]")}-([0-9]+)(-(aarch64|ARM64))?$"
}

data "oci_containerengine_node_pool_option" "workload_regional" {
  for_each                       = local.workload_arches
  node_pool_option_id            = "all"
  compartment_id                 = var.compartment_ocid
  node_pool_os_arch              = each.key
  node_pool_k8s_version          = var.kubernetes_version
  should_list_all_patch_versions = true
}

locals {
  candidates = { for c in flatten([
    for k, p in local.auto_pools : [
      for arch, opt in data.oci_containerengine_node_pool_option.workload_regional : [
        for s in opt.sources : {
          pool = k, arch = arch, id = s.image_id, name = s.source_name, shape = p.shape, ad = p.ad
        } if contains(opt.shapes, p.shape) && s.source_type == "IMAGE" && try(length(s.image_id) > 0, false) && can(regex(local.image_pattern, s.source_name)) && (arch != "X86_64" || !can(regex("(?i)-(aarch64|arm64)(-|$)", s.source_name)))
      ]
    ]
  ]) : "${c.pool}/${c.arch}/${c.id}" => c }
}

data "oci_core_shapes" "workload_candidate" {
  for_each            = local.candidates
  compartment_id      = var.compartment_ocid
  availability_domain = each.value.ad
  shape               = each.value.shape
  image_id            = each.value.id
}

locals {
  compatible = { for k, p in local.auto_pools : k => [
    for id, c in local.candidates : c if c.pool == k && anytrue([
      # ListShapes accepts `shape`; the Terraform provider exposes each result's shape as `name`.
      for s in data.oci_core_shapes.workload_candidate[id].shapes : s.name == p.shape && s.gpus == 0
    ])
  ] }
  offered_arches = { for k, p in local.auto_pools : k => [
    for arch, opt in data.oci_containerengine_node_pool_option.workload_regional : arch if contains(opt.shapes, p.shape)
  ] }
  image_lookup_reason = { for k, p in local.auto_pools : k => (
    length(local.offered_arches[k]) == 0 ? "OKE does not list this shape for either CPU architecture at this Kubernetes patch." :
    !anytrue([for c in values(local.candidates) : c.pool == k]) ? "OKE lists the shape but returned no eligible Oracle Linux CPU OKE image for this exact patch and architecture." :
    length(local.compatible[k]) == 0 ? "OKE returned CPU worker images, but Compute lists none for this shape and image in this AD." :
    length(distinct([for c in local.compatible[k] : c.arch])) != 1 ? "Compatible candidates span multiple CPU architectures; the stack cannot choose safely." :
    "The previously pinned image is no longer among the compatible OKE images. Review the pool before changing its image."
  ) }
  candidates_by_rank = { for k, matches in local.compatible : k => {
    for c in matches : format("%s|%010d|%010d|%s|%s", regex(local.image_pattern, c.name)[2],
    tonumber(regex(local.image_pattern, c.name)[3]), tonumber(regex(local.image_pattern, c.name)[6]), c.arch, c.id) => c
  } }
  image_choice = { for k, options in local.candidates_by_rank : k =>
    try(options[reverse(sort(keys(options)))[0]], { id = "", name = "", arch = "", pool = k, shape = local.auto_pools[k].shape, ad = local.auto_pools[k].ad })
  }
}

resource "terraform_data" "workload_image" {
  for_each         = local.auto_pools
  input            = local.image_choice[each.key]
  triggers_replace = [each.value.shape, each.value.ad, var.kubernetes_version]
  lifecycle {
    ignore_changes = [input]
    postcondition {
      condition     = self.input.id != "" && length(distinct([for c in local.compatible[each.key] : c.arch])) == 1 && anytrue([for c in local.compatible[each.key] : c.id == self.input.id && c.arch == self.input.arch])
      error_message = "Pool ${each.key} (${each.value.shape}, ${each.value.ad}, ${var.kubernetes_version}): ${local.image_lookup_reason[each.key]} Run provisioning/pool-options.py --images-only for the same inputs; see the image lookup in step 4 of README.md."
    }
  }
}

data "oci_containerengine_node_pool_option" "workload_cluster" {
  for_each                       = local.auto_pools
  node_pool_option_id            = oci_containerengine_cluster.this.id
  node_pool_os_arch              = terraform_data.workload_image[each.key].input.arch
  node_pool_k8s_version          = var.kubernetes_version
  should_list_all_patch_versions = true
}

locals {
  primary_image = contains(keys(local.auto_pools), "primary") ? terraform_data.workload_image["primary"].input.id : var.hpc_custom_image_ocid
  extra_image   = { for k, p in local.extra_pools : k => p.rdma ? p.image : terraform_data.workload_image[k].input.id }
  cluster_compatible = { for k, opt in data.oci_containerengine_node_pool_option.workload_cluster : k =>
    contains(opt.shapes, local.auto_pools[k].shape) && contains([for s in opt.sources : s.image_id if s.source_type == "IMAGE" && can(regex(local.image_pattern, s.source_name))], terraform_data.workload_image[k].input.id)
  }
}

data "oci_core_shapes" "extra_pinned" {
  for_each            = local.extra_pools
  compartment_id      = var.compartment_ocid
  availability_domain = each.value.ad
  shape               = each.value.shape
  image_id            = local.extra_image[each.key]
}

data "oci_containerengine_node_pool_option" "fabric" {
  count                          = local.rdma_enabled || length(local.extra_fabric) > 0 ? 1 : 0
  node_pool_option_id            = oci_containerengine_cluster.this.id
  node_pool_k8s_version          = var.kubernetes_version
  should_list_all_patch_versions = true
}

resource "oci_core_compute_cluster" "workload" {
  for_each            = local.extra_fabric
  availability_domain = each.value.ad
  compartment_id      = var.compartment_ocid
  display_name        = "${var.name_prefix}-${each.key}"
  freeform_tags       = local.tags
}

locals {
  extra_fabric_grants = { for k, cc in oci_core_compute_cluster.workload : k =>
    "allow any-user to {COMPUTE_CLUSTER_LAUNCH_INSTANCE} in compartment id ${var.compartment_ocid} where all {request.principal.type = 'nodepool', target.resource.id = '${cc.id}'}"
  }
}

resource "oci_containerengine_node_pool" "workload" {
  for_each           = local.extra_pools
  depends_on         = [oci_identity_policy.nodepool_compute_cluster, data.oci_core_shapes.workload_flex_limits]
  cluster_id         = oci_containerengine_cluster.this.id
  compartment_id     = var.compartment_ocid
  kubernetes_version = var.kubernetes_version
  name               = "${var.name_prefix}-${each.key}"
  node_shape         = each.value.shape
  freeform_tags      = local.tags
  ssh_public_key     = trimspace(var.worker_ssh_public_key) != "" ? trimspace(var.worker_ssh_public_key) : null
  node_metadata = {
    user_data = each.value.rdma ? base64encode(local.managed_node_cloud_init) : local.standard_worker_user_data
  }
  dynamic "node_shape_config" {
    for_each = lookup(local.workload_flex, each.key, null)[*]
    content {
      ocpus         = node_shape_config.value.ocpus
      memory_in_gbs = node_shape_config.value.memory_in_gbs
    }
  }
  node_source_details {
    source_type             = "IMAGE"
    image_id                = local.extra_image[each.key]
    boot_volume_size_in_gbs = var.node_boot_volume_gbs
  }
  dynamic "initial_node_labels" {
    for_each = merge({ "hpc.oke.dev/pool" = each.key, "hpc.oke.dev/network" = each.value.rdma ? "rdma" : "standard" },
    each.value.rdma ? { "oci-rdma" = "true", "oke-rdma-mode" = "dranet" } : {})
    content {
      key   = initial_node_labels.key
      value = initial_node_labels.value
    }
  }
  node_config_details {
    size               = each.value.count
    compute_cluster_id = each.value.rdma ? oci_core_compute_cluster.workload[each.key].id : null
    nsg_ids            = [oci_core_network_security_group.oke_internal.id]
    placement_configs {
      availability_domain = each.value.ad
      subnet_id           = oci_core_subnet.private["workers"].id
    }
    node_pool_pod_network_option_details {
      cni_type          = "OCI_VCN_IP_NATIVE"
      max_pods_per_node = var.max_pods_per_node
      pod_subnet_ids    = [oci_core_subnet.private["pods"].id]
      pod_nsg_ids       = [oci_core_network_security_group.oke_internal.id]
    }
  }
  node_eviction_node_pool_settings {
    eviction_grace_duration              = "PT60M"
    is_force_delete_after_grace_duration = false
  }
  timeouts {
    create = "90m"
    update = "90m"
    delete = "90m"
  }
  lifecycle {
    precondition {
      condition     = each.key != "${var.name_prefix}-standard" && try(data.oci_core_shapes.extra_pinned[each.key].shapes[0].gpus == 0, false)
      error_message = "Use a distinct pool name and a CPU worker shape compatible with this image and AD."
    }
    precondition {
      condition     = each.value.rdma ? (try(data.oci_core_shapes.extra_pinned[each.key].shapes[0].rdma_ports > 0, false) && contains(local.oke_fabric_shapes, each.value.shape) && contains(data.oci_containerengine_node_pool_option.fabric[0].shapes, each.value.shape)) : local.cluster_compatible[each.key]
      error_message = "OKE does not support this pool's shape/image for the selected network and Kubernetes patch."
    }
  }
}

locals {
  workload_pool_inventory = merge({ primary = {
    id             = oci_containerengine_node_pool.rdma.id, shape = local.primary_shape, workers = var.node_count,
    ocpus          = try(local.workload_flex["primary"].ocpus, null), memory_in_gbs = try(local.workload_flex["primary"].memory_in_gbs, null),
    type           = local.rdma_enabled ? "RDMA" : "Non-RDMA", image = local.primary_image, ad = var.availability_domain,
    oke_image_name = try(terraform_data.workload_image["primary"].input.name, null),
    architecture   = try(terraform_data.workload_image["primary"].input.arch, null)
    } }, { for k, p in oci_containerengine_node_pool.workload : k => {
    id             = p.id, shape = local.extra_pools[k].shape, workers = local.extra_pools[k].count,
    ocpus          = try(local.workload_flex[k].ocpus, null), memory_in_gbs = try(local.workload_flex[k].memory_in_gbs, null),
    type           = local.extra_pools[k].rdma ? "RDMA" : "Non-RDMA", image = local.extra_image[k], ad = local.extra_pools[k].ad,
    oke_image_name = try(terraform_data.workload_image[k].input.name, null),
    architecture   = try(terraform_data.workload_image[k].input.arch, null)
  } })
}

output "workload_pools" {
  description = "Managed workload pools, requested counts and pinned images, keyed by stable pool name."
  value       = local.workload_pool_inventory
}

output "workload_pool_review" {
  description = "Copyable workload pool inventory for the Resource Manager console."
  value       = jsonencode(local.workload_pool_inventory)
}

output "workload_pool_targets" {
  description = "Requested workload node pools and counts. Available at Plan, before OCI assigns pool IDs."
  value = merge({
    primary = { shape = local.primary_shape, workers = var.node_count, network = local.rdma_enabled ? "RDMA" : "Non-RDMA", ad = var.availability_domain, ocpus = try(local.workload_flex["primary"].ocpus, null), memory_in_gbs = try(local.workload_flex["primary"].memory_in_gbs, null) }
  }, { for k, p in local.extra_pools : k => { shape = p.shape, workers = p.count, network = p.rdma ? "RDMA" : "Non-RDMA", ad = p.ad, ocpus = try(local.workload_flex[k].ocpus, null), memory_in_gbs = try(local.workload_flex[k].memory_in_gbs, null) } })
}

output "workload_pool_image_options" {
  description = "Compatible regional CPU OKE boot images per automatic non-RDMA pool, newest first, with the Terraform pin. OKE rechecks the pin for the cluster."
  value = { for k, ranked in local.candidates_by_rank : k => {
    shape  = local.auto_pools[k].shape, ad = local.auto_pools[k].ad, kubernetes = var.kubernetes_version
    pinned = { name = terraform_data.workload_image[k].input.name, image_id = terraform_data.workload_image[k].input.id, arch = terraform_data.workload_image[k].input.arch }
    image_options = [for key in reverse(sort(keys(ranked))) : {
      name = ranked[key].name, image_id = ranked[key].id, arch = ranked[key].arch
    }]
  } }
}
