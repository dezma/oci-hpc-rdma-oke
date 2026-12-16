variable "shared_storage" {
  type     = string
  default  = "Disabled"
  nullable = false
  validation {
    condition     = contains(["Disabled", "Use an existing export", "Create a new file system"], var.shared_storage)
    error_message = "Choose a supported shared file storage mode."
  }
}
variable "fss_existing_file_system_id" {
  type     = string
  default  = ""
  nullable = false
}
variable "fss_existing_mount_ip" {
  type     = string
  default  = ""
  nullable = false
}
variable "fss_existing_export_path" {
  type     = string
  default  = ""
  nullable = false
}

locals {
  fss_create   = var.shared_storage == "Create a new file system"
  fss_existing = var.shared_storage == "Use an existing export"
  fss_enabled  = local.fss_create || local.fss_existing
  fss_path     = local.fss_create ? "/benchmarks" : var.fss_existing_export_path
  fss_ip       = local.fss_create ? data.oci_core_private_ip.fss[0].ip_address : var.fss_existing_mount_ip
  fss_fs       = local.fss_create ? oci_file_storage_file_system.bench[0].id : var.fss_existing_file_system_id
  # Keep the operator independent of the export, whose admin rule uses the operator IP.
  fss_handle = "${local.fss_fs}:${local.fss_ip}:${local.fss_path}"
  fss_metadata = local.fss_enabled ? { oke_hpc_fss = jsonencode({
    cluster = oci_containerengine_cluster.this.id, namespace = var.workload_namespace, handle = local.fss_handle
  }) } : {}
  fss_binding       = templatefile("${path.module}/operator/shared-storage.yaml.tftpl", { namespace = var.workload_namespace, handle = local.fss_handle })
  fss_admin_binding = join("\n---\n", [local.fss_binding, templatefile("${path.module}/operator/fss-reader.yaml.tftpl", { namespace = var.workload_namespace, operator_group = local.operator_dynamic_group_id })])
  fss_ports = {
    rpc_tcp = { protocol = "6", min = 111, max = 111 }
    nfs_tcp = { protocol = "6", min = 2048, max = 2050 }
    rpc_udp = { protocol = "17", min = 111, max = 111 }
    nfs_udp = { protocol = "17", min = 2048, max = 2048 }
  }
  fss_ingress = local.fss_create ? merge(
    { for name, port in local.fss_ports : "workers-${name}" => merge(port, { source = var.worker_subnet_cidr, type = "CIDR_BLOCK" }) },
    { for name, port in local.fss_ports : "operator-${name}" => merge(port, { source = oci_core_network_security_group.operator.id, type = "NETWORK_SECURITY_GROUP" }) }
  ) : {}
}

resource "terraform_data" "existing_fss" {
  count = local.fss_existing ? 1 : 0
  input = local.fss_handle
  lifecycle {
    precondition {
      condition = (
        can(regex("^ocid1[.]filesystem[.][a-z0-9-]+[.][a-z0-9-]+[.][a-zA-Z0-9]+$", var.fss_existing_file_system_id)) &&
        can(cidrnetmask("${var.fss_existing_mount_ip}/32")) &&
        can(regex("^/([A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*)?$", var.fss_existing_export_path)) &&
        !contains(split("/", var.fss_existing_export_path), "..") && !contains(split("/", var.fss_existing_export_path), ".")
      )
      error_message = "Enter a file system OCID, a mount-target IPv4 address and an absolute export path. Each path component must use letters, digits, underscores, periods or hyphens."
    }
  }
}

resource "oci_file_storage_file_system" "bench" {
  count               = local.fss_create ? 1 : 0
  availability_domain = var.availability_domain
  compartment_id      = var.compartment_ocid
  display_name        = "${var.name_prefix}-benchmarks"
  freeform_tags       = local.tags
  lifecycle {
    prevent_destroy = true
  }
}

resource "oci_core_network_security_group" "fss" {
  count          = local.fss_create ? 1 : 0
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.this.id
  display_name   = "${var.name_prefix}-fss"
  freeform_tags  = local.tags
}
resource "oci_core_network_security_group_security_rule" "fss" {
  for_each                  = local.fss_ingress
  network_security_group_id = oci_core_network_security_group.fss[0].id
  direction                 = "INGRESS"
  source                    = each.value.source
  source_type               = each.value.type
  protocol                  = each.value.protocol
  stateless                 = false

  dynamic "tcp_options" {
    for_each = each.value.protocol == "6" ? [each.value] : []
    content {
      destination_port_range {
        min = tcp_options.value.min
        max = tcp_options.value.max
      }
    }
  }
  dynamic "udp_options" {
    for_each = each.value.protocol == "17" ? [each.value] : []
    content {
      destination_port_range {
        min = udp_options.value.min
        max = udp_options.value.max
      }
    }
  }
}
resource "oci_file_storage_mount_target" "bench" {
  count               = local.fss_create ? 1 : 0
  availability_domain = var.availability_domain
  compartment_id      = var.compartment_ocid
  subnet_id           = oci_core_subnet.private["services"].id
  nsg_ids             = [oci_core_network_security_group.fss[0].id]
  display_name        = "${var.name_prefix}-benchmarks"
  freeform_tags       = local.tags
}
data "oci_core_private_ip" "fss" {
  count         = local.fss_create ? 1 : 0
  private_ip_id = tolist(oci_file_storage_mount_target.bench[0].private_ip_ids)[0]
}
resource "oci_file_storage_export" "bench" {
  count          = local.fss_create ? 1 : 0
  export_set_id  = oci_file_storage_mount_target.bench[0].export_set_id
  file_system_id = oci_file_storage_file_system.bench[0].id
  path           = local.fss_path

  # Only the operator host can prepare POSIX directory ownership for the seed job.
  export_options {
    source                         = "${oci_core_instance.operator.private_ip}/32"
    access                         = "READ_WRITE"
    identity_squash                = "NONE"
    require_privileged_source_port = true
  }
  export_options {
    source                         = var.worker_subnet_cidr
    access                         = "READ_WRITE"
    identity_squash                = "ROOT"
    anonymous_uid                  = 65534
    anonymous_gid                  = 65534
    require_privileged_source_port = false
  }
}

output "shared_storage_binding" {
  description = "Complete static storage manifest for a cluster administrator. Operators using iam_admin also create these objects automatically."
  value       = local.fss_enabled ? local.fss_binding : null
  depends_on  = [terraform_data.existing_fss, oci_file_storage_export.bench]
}

output "shared_storage_check" {
  description = "Verify the cluster binding after Apply. The first consuming pod tests the NFS mount."
  value       = local.fss_enabled ? "kubectl -n ${var.workload_namespace} get pvc hpc-fss -o wide" : null
}

output "shared_storage_prepare" {
  description = "Run once on the operator to prepare a NEW benchmark export for the model seed job and science case publisher."
  value = (local.fss_create ? <<-EOT
    sudo unshare --mount --propagation private bash -eu <<'FSS'
    command -v mount.nfs >/dev/null || dnf -y install nfs-utils
    dir=$(mktemp -d)
    trap 'if mountpoint -q "$dir"; then umount "$dir"; fi; rmdir "$dir"' EXIT
    mount -t nfs -o vers=3,proto=tcp,resvport,nosuid,nodev,noexec '${local.fss_ip}:/benchmarks' "$dir"
    # Sticky group-writable root for squash-mapped science workers. Keep models owned by the seeder.
    if mkdir -m 0755 "$dir/models"; then
      chown -h 65532:65532 "$dir/models"
    else
      test ! -L "$dir/models" && test -d "$dir/models" && test "$(stat -c %u "$dir/models")" = 65532 || exit 1
    fi
    chgrp 65534 "$dir"
    chmod 1775 "$dir"
    FSS
  EOT
  : null)
  depends_on = [oci_file_storage_export.bench]
}
