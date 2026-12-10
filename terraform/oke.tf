moved {
  from = oci_core_compute_cluster.rdma
  to   = oci_core_compute_cluster.rdma[0]
}

data "oci_containerengine_node_pool_option" "standard" {
  count                          = local.primary_legacy_pin ? 1 : 0
  node_pool_option_id            = oci_containerengine_cluster.this.id
  node_pool_os_arch              = local.primary_shape == "BM.Standard.A4.Ax.48" ? "AARCH64" : (contains(["BM.Standard.E6.Ax.192", "BM.Standard4.Ax.120"], local.primary_shape) ? "X86_64" : var.other_cpu_arch)
  should_list_all_patch_versions = true
  node_pool_k8s_version          = var.kubernetes_version
}

resource "oci_core_compute_cluster" "rdma" {
  count               = local.rdma_enabled ? 1 : 0
  availability_domain = var.availability_domain
  compartment_id      = var.compartment_ocid
  display_name        = "${var.name_prefix}-compute-cluster"
  freeform_tags       = local.tags
}

resource "oci_identity_policy" "nodepool_compute_cluster" {
  count          = (local.rdma_enabled || length(local.extra_fabric) > 0) && var.create_nodepool_compute_cluster_policy ? 1 : 0
  compartment_id = var.compartment_ocid
  name           = "${var.name_prefix}-nodepool-compute-cluster"
  description    = "Allow this OKE managed node pool resource principal to launch workers into its OCI Compute Cluster."
  freeform_tags  = local.tags

  statements = concat(local.nodepool_compute_cluster_statements, values(local.extra_fabric_grants))
}

resource "oci_containerengine_cluster" "this" {
  depends_on         = [terraform_data.preflight]
  compartment_id     = var.compartment_ocid
  kubernetes_version = var.kubernetes_version
  name               = "${var.name_prefix}-oke"
  type               = "ENHANCED_CLUSTER"
  vcn_id             = oci_core_vcn.this.id
  freeform_tags      = local.tags

  cluster_pod_network_options {
    cni_type = "OCI_VCN_IP_NATIVE"
  }

  endpoint_config {
    is_public_ip_enabled = false
    subnet_id            = oci_core_subnet.private["api"].id
    nsg_ids = [
      oci_core_network_security_group.oke_internal.id,
      oci_core_network_security_group.api_operator.id,
    ]
  }

  options {
    service_lb_subnet_ids = [oci_core_subnet.private["services"].id]

    add_ons {
      is_kubernetes_dashboard_enabled = false
      is_tiller_enabled               = false
    }

    kubernetes_network_config {
      services_cidr = var.services_cidr
    }
  }
}

resource "oci_containerengine_node_pool" "rdma" {
  depends_on = [oci_identity_policy.nodepool_compute_cluster, data.oci_core_shapes.workload_flex_limits]

  cluster_id         = oci_containerengine_cluster.this.id
  compartment_id     = var.compartment_ocid
  kubernetes_version = var.kubernetes_version
  name               = local.rdma_enabled ? "${var.name_prefix}-rdma" : "${var.name_prefix}-standard"
  node_shape         = local.primary_shape
  freeform_tags      = local.tags

  dynamic "node_shape_config" {
    for_each = lookup(local.workload_flex, "primary", null)[*]
    content {
      ocpus         = node_shape_config.value.ocpus
      memory_in_gbs = node_shape_config.value.memory_in_gbs
    }
  }

  node_source_details {
    source_type             = "IMAGE"
    image_id                = local.primary_image
    boot_volume_size_in_gbs = var.node_boot_volume_gbs
  }

  node_metadata = {
    user_data = local.rdma_enabled ? base64encode(local.managed_node_cloud_init) : local.standard_worker_user_data
  }

  # Optional break-glass access only. Existing nodes receive an updated key only
  # through the OKE node-pool cycling/replacement lifecycle.
  ssh_public_key = trimspace(var.worker_ssh_public_key) != "" ? trimspace(var.worker_ssh_public_key) : null

  node_config_details {
    size               = var.node_count
    compute_cluster_id = try(oci_core_compute_cluster.rdma[0].id, null)
    nsg_ids            = [oci_core_network_security_group.oke_internal.id]

    placement_configs {
      availability_domain = var.availability_domain
      subnet_id           = oci_core_subnet.private["workers"].id
      # Do not set fault domains when a Compute Cluster is used.
    }

    node_pool_pod_network_option_details {
      cni_type          = "OCI_VCN_IP_NATIVE"
      max_pods_per_node = var.max_pods_per_node
      pod_subnet_ids    = [oci_core_subnet.private["pods"].id]
      pod_nsg_ids       = [oci_core_network_security_group.oke_internal.id]
    }
  }

  dynamic "initial_node_labels" {
    for_each = local.rdma_enabled ? [1] : []
    content {
      key   = "oci-rdma"
      value = "true"
    }
  }

  dynamic "initial_node_labels" {
    for_each = local.rdma_enabled ? [1] : []
    content {
      key   = "oke-rdma-mode"
      value = "dranet"
    }
  }

  dynamic "initial_node_labels" {
    for_each = local.rdma_enabled ? {} : { "hpc.oke.dev/network" = "standard", "hpc.oke.dev/pool" = "${var.name_prefix}-standard" }
    content {
      key   = initial_node_labels.key
      value = initial_node_labels.value
    }
  }

  lifecycle {
    precondition {
      condition     = local.rdma_enabled ? contains(data.oci_containerengine_node_pool_option.fabric[0].shapes, local.primary_shape) : (local.primary_auto_image ? local.cluster_compatible["primary"] : contains(data.oci_containerengine_node_pool_option.standard[0].shapes, local.primary_shape))
      error_message = "OKE does not offer the selected primary shape and image for this cluster/version."
    }
    precondition {
      condition     = local.primary_legacy_pin ? contains([for source in data.oci_containerengine_node_pool_option.standard[0].sources : source.image_id if source.source_type == "IMAGE" && can(regex(local.image_pattern, source.source_name))], var.hpc_custom_image_ocid) : true
      error_message = "This saved non-RDMA pool requires an Oracle Linux CPU OKE worker image for the exact cluster patch. Check the pinned image with provisioning/pool-options.py --images-only."
    }
  }

  node_eviction_node_pool_settings {
    eviction_grace_duration              = "PT60M"
    is_force_delete_after_grace_duration = false
  }

  node_pool_cycling_details {
    is_node_cycling_enabled = false
    maximum_surge           = "1"
    maximum_unavailable     = "0"
  }

  timeouts {
    create = "90m"
    update = "90m"
    delete = "90m"
  }
}

locals {
  nodepool_compute_cluster_statements = local.rdma_enabled ? [
    "allow any-user to {COMPUTE_CLUSTER_LAUNCH_INSTANCE} in compartment id ${var.compartment_ocid} where all {request.principal.type = 'nodepool', target.resource.id = '${oci_core_compute_cluster.rdma[0].id}'}"
  ] : []
}
