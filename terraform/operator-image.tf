# Look up the saved OCID directly so publishing a newer image cannot change the pin.
data "oci_core_image" "operator_pinned" {
  image_id = var.operator_image_ocid

  lifecycle {
    postcondition {
      condition = (
        self.operating_system == "Oracle Linux" &&
        can(regex("^9([.][0-9]+)*$", self.operating_system_version))
      )
      error_message = "The operator needs Oracle Linux 9. Selected image '${coalesce(self.display_name, var.operator_image_ocid)}' reports '${coalesce(self.operating_system, "unknown OS")} ${coalesce(self.operating_system_version, "unknown version")}'. In Advanced operator VM, select an Oracle Linux 9 build under Approved operator image override. For an existing operator, review the image change in a separate plan before applying."
    }
  }
}
