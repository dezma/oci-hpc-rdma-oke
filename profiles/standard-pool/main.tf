terraform {
  required_version = ">= 1.5.7"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 9.9.0"
    }
  }
}

provider "oci" {
  region = var.region
}

# One stack owns one standard pool. The existing cluster and RDMA pool are read-only.
data "oci_containerengine_cluster" "target" {
  cluster_id = var.cluster_id
}

locals {
  image_pattern = "^Oracle-Linux-[89][.][0-9]+(-(Gen2|aarch64|ARM64))*-([0-9]{4}[.][0-9]{2}[.][0-9]{2})-([0-9]+)(-(Gen2|aarch64|ARM64))*-OKE-${replace(trimprefix(data.oci_containerengine_cluster.target.kubernetes_version, "v"), ".", "[.]")}-([0-9]+)(-(aarch64|ARM64))?$"
  shape         = var.candidate == "Other CPU bare metal" ? trimspace(var.other_shape) : var.candidate
}

data "oci_containerengine_node_pool_option" "target" {
  node_pool_option_id            = var.cluster_id
  compartment_id                 = var.compartment_ocid
  node_pool_os_arch              = local.shape == "BM.Standard.A4.Ax.48" ? "AARCH64" : (contains(["BM.Standard.E6.Ax.192", "BM.Standard4.Ax.120"], local.shape) ? "X86_64" : var.other_cpu_arch)
  should_list_all_patch_versions = true
  node_pool_k8s_version          = data.oci_containerengine_cluster.target.kubernetes_version
}

data "oci_core_shapes" "compatible" {
  compartment_id      = var.compartment_ocid
  availability_domain = var.availability_domain
  image_id            = var.worker_image_id
  shape               = local.shape
}

resource "oci_containerengine_node_pool" "pilot" {
  compartment_id     = var.compartment_ocid
  cluster_id         = var.cluster_id
  kubernetes_version = data.oci_containerengine_cluster.target.kubernetes_version
  name               = var.pool_name
  node_shape         = local.shape
  node_metadata      = { user_data = filebase64("${path.module}/managed-oracle-worker.sh.tftpl") }

  node_source_details {
    source_type             = "IMAGE"
    image_id                = var.worker_image_id
    boot_volume_size_in_gbs = var.worker_boot_gb
  }

  initial_node_labels {
    key   = "hpc.oke.dev/pool"
    value = var.pool_name
  }
  initial_node_labels {
    key   = "hpc.oke.dev/network"
    value = "standard"
  }

  node_config_details {
    size    = var.workers
    nsg_ids = [var.worker_nsg_id]
    placement_configs {
      availability_domain = var.availability_domain
      subnet_id           = var.worker_subnet_id
    }
    node_pool_pod_network_option_details {
      cni_type          = "OCI_VCN_IP_NATIVE"
      pod_subnet_ids    = [var.pod_subnet_id]
      pod_nsg_ids       = [var.pod_nsg_id]
      max_pods_per_node = var.max_pods_per_node
    }
  }

  node_eviction_node_pool_settings {
    eviction_grace_duration              = "PT60M"
    is_force_delete_after_grace_duration = false
  }

  lifecycle {
    precondition {
      condition     = contains(data.oci_containerengine_node_pool_option.target.shapes, local.shape)
      error_message = "OKE does not offer the selected shape for this cluster/version. Check the cluster-specific catalog."
    }
    precondition {
      condition     = startswith(local.shape, "BM.") && !can(regex("(?i)GPU", local.shape)) && length(data.oci_core_shapes.compatible.shapes) == 1 && try(data.oci_core_shapes.compatible.shapes[0].gpus == 0, false)
      error_message = "Select a CPU-only bare-metal shape with a compatible pinned worker image in this AD."
    }
    precondition {
      condition     = contains([for s in data.oci_containerengine_node_pool_option.target.sources : s.image_id if s.source_type == "IMAGE" && can(regex(local.image_pattern, s.source_name))], var.worker_image_id)
      error_message = "Choose an Oracle Linux CPU OKE worker image for this exact cluster patch. See provisioning/pool-options.py --images-only."
    }
    precondition {
      condition     = contains([for o in data.oci_containerengine_cluster.target.cluster_pod_network_options : o.cni_type], "OCI_VCN_IP_NATIVE")
      error_message = "This stack requires an existing OKE cluster using VCN-native pod networking."
    }
  }
  timeouts {
    create = "90m"
    update = "90m"
    delete = "90m"
  }
}

output "pool_id" {
  value = oci_containerengine_node_pool.pilot.id
}
output "next_step" {
  value = "kubectl get nodes -l hpc.oke.dev/pool=${var.pool_name} -o wide"
}
