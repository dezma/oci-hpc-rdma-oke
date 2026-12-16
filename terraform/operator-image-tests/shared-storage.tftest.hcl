mock_provider "oci" {
  override_during = plan
}
mock_provider "random" {}

variables {
  tenancy_ocid        = "ocid1.tenancy.oc1..example"
  compartment_ocid    = "ocid1.compartment.oc1..example"
  region              = "uk-london-1"
  availability_domain = "example:UK-LONDON-1-AD-1"
  kubernetes_version  = "v1.36.4"
  bastion_client_cidr = "192.0.2.1/32"
}

run "disabled_has_no_storage" {
  command = plan
  plan_options {
    target = [oci_file_storage_file_system.bench, oci_file_storage_mount_target.bench, terraform_data.existing_fss, oci_core_network_security_group_security_rule.fss]
  }
  assert {
    condition     = length(oci_file_storage_file_system.bench) == 0 && length(oci_file_storage_mount_target.bench) == 0 && length(oci_core_network_security_group_security_rule.fss) == 0 && length(terraform_data.existing_fss) == 0
    error_message = "Disabled must leave storage and FSS network rules absent."
  }
}

run "existing_uses_exact_handle_without_creating_storage" {
  command = plan
  plan_options {
    target = [terraform_data.existing_fss, oci_file_storage_file_system.bench, oci_file_storage_mount_target.bench]
  }
  variables {
    shared_storage              = "Use an existing export"
    workload_namespace          = "rdma-workloads"
    fss_existing_file_system_id = "ocid1.filesystem.oc1.test.example"
    fss_existing_mount_ip       = "192.0.2.10"
    fss_existing_export_path    = "/shared/benchmarks"
  }
  assert {
    condition     = terraform_data.existing_fss[0].input == "ocid1.filesystem.oc1.test.example:192.0.2.10:/shared/benchmarks" && length(oci_file_storage_file_system.bench) == 0 && length(oci_file_storage_mount_target.bench) == 0
    error_message = "An external export must remain outside the stack's managed storage resources."
  }
}

run "reject_missing_existing_target" {
  command = plan
  plan_options {
    target = [terraform_data.existing_fss]
  }
  variables {
    shared_storage = "Use an existing export"
  }
  expect_failures = [terraform_data.existing_fss]
}

run "create_has_one_mount_target" {
  command = plan
  plan_options {
    target = [oci_file_storage_file_system.bench, oci_file_storage_mount_target.bench, oci_core_network_security_group_security_rule.fss]
  }
  variables {
    shared_storage = "Create a new file system"
  }
  assert {
    condition     = length(oci_file_storage_file_system.bench) == 1 && length(oci_file_storage_mount_target.bench) == 1 && length(oci_core_network_security_group_security_rule.fss) == 8
    error_message = "Create should provision one file system, one mount target and only its scoped NFS rules."
  }
}
