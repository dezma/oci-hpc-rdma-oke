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
  operator_image_ocid = "ocid1.image.oc1.uk-london-1.example"
}

run "accept_platform_major_version" {
  command = plan
  plan_options { target = [data.oci_core_image.operator_pinned] }
  override_data {
    target = data.oci_core_image.operator_pinned
    values = { operating_system = "Oracle Linux", operating_system_version = "9" }
  }
  assert {
    condition     = data.oci_core_image.operator_pinned.image_id == var.operator_image_ocid
    error_message = "The lookup must use the selected OCID."
  }
}

run "accept_minor_version_metadata" {
  command = plan
  plan_options { target = [data.oci_core_image.operator_pinned] }
  override_data {
    target = data.oci_core_image.operator_pinned
    values = { operating_system = "Oracle Linux", operating_system_version = "9.8" }
  }
}

run "reject_ol10_even_if_named_like_ol9" {
  command = plan
  plan_options { target = [data.oci_core_image.operator_pinned] }
  override_data {
    target = data.oci_core_image.operator_pinned
    values = { display_name = "Approved Oracle Linux 9", operating_system = "Oracle Linux", operating_system_version = "10.2" }
  }
  expect_failures = [data.oci_core_image.operator_pinned]
}

run "reject_another_os_with_matching_version" {
  command = plan
  plan_options { target = [data.oci_core_image.operator_pinned] }
  override_data {
    target = data.oci_core_image.operator_pinned
    values = { operating_system = "Rocky Linux", operating_system_version = "9" }
  }
  expect_failures = [data.oci_core_image.operator_pinned]
}
