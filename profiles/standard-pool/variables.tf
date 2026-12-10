variable "compartment_ocid" {
  type = string
}
variable "region" {
  type = string
}
variable "cluster_id" {
  type = string
}
variable "availability_domain" {
  type = string
}
variable "worker_subnet_id" {
  type = string
}
variable "pod_subnet_id" {
  type = string
}
variable "worker_nsg_id" {
  type = string
}
variable "pod_nsg_id" {
  type = string
}
variable "worker_image_id" {
  type = string
  validation {
    condition     = startswith(var.worker_image_id, "ocid1.image.")
    error_message = "Choose a pinned OKE worker image OCID in this region."
  }
}
variable "candidate" {
  type    = string
  default = "BM.Standard.E6.Ax.192"
  validation {
    condition     = contains(["BM.Standard.E6.Ax.192", "BM.Standard.A4.Ax.48", "BM.Standard4.Ax.120", "Other CPU bare metal"], var.candidate)
    error_message = "Choose a listed CPU shape or Other CPU bare metal."
  }
}
variable "other_shape" {
  type    = string
  default = ""
}
variable "workers" {
  type    = number
  default = 0
  validation {
    condition     = var.workers >= 0 && var.workers <= 64 && var.workers == floor(var.workers)
    error_message = "Choose a whole worker count from 0 through 64."
  }
}
variable "pool_name" {
  type    = string
  default = "hpc-e6"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{0,28}[a-z0-9]$", var.pool_name))
    error_message = "Use 2 to 30 lowercase letters, digits or hyphens, ending in a letter or digit."
  }
}
variable "worker_boot_gb" {
  type    = number
  default = 100
}
variable "max_pods_per_node" {
  type    = number
  default = 31
}

variable "other_cpu_arch" {
  type        = string
  default     = "X86_64"
  description = "Instruction set for Other CPU bare metal. Presets set it automatically."
  validation {
    condition     = contains(["X86_64", "AARCH64"], var.other_cpu_arch)
    error_message = "Choose X86_64 or AARCH64."
  }
}
