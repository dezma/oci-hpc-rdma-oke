# Import an Ubuntu HPC custom image

Complete this step in the deployment region before creating an RDMA worker pool. Standard pools use the OKE worker image selected by the stack.

## Import an Ubuntu HPC image for RDMA workers

Before creating an RDMA pool, import one of the CPU HPC images into the region where the workers will run. If that region already contains the matching custom image, use its existing OCID.

| Worker image | Object Storage import URL | Resource Manager release |
| --- | --- | --- |
| Ubuntu 24.04 HPC (CPU) | [Ubuntu 24.04 .oci image](https://idxzjcdglx2s.objectstorage.eu-frankfurt-1.oci.customer-oci.com/p/ZPwaXxeidz3BPrdzEQt_9r-CnrWWOUR_DQ7sB60j3-lqq5bXhLL0LF43J-QYGaua/n/idxzjcdglx2s/b/oci-hpc-image-builds/o/images/2026.07.16/Canonical-Ubuntu-24.04-2026.02.28-0-KERNEL-ORACLE-6.8-DOCA-OFED-3.3.0-2026.07.16-0.oci) | `ubuntu-noble` |
| Ubuntu 22.04 HPC (CPU) | [Ubuntu 22.04 .oci image](https://idxzjcdglx2s.objectstorage.eu-frankfurt-1.oci.customer-oci.com/p/ZPwaXxeidz3BPrdzEQt_9r-CnrWWOUR_DQ7sB60j3-lqq5bXhLL0LF43J-QYGaua/n/idxzjcdglx2s/b/oci-hpc-image-builds/o/images/2026.07.16/Canonical-Ubuntu-22.04-2026.02.28-0-KERNEL-ORACLE-6.8-DOCA-OFED-3.3.0-2026.07.16-0.oci) | `ubuntu-jammy` |

1. Copy the link address for the Ubuntu release you want. OCI can import directly from that URL.
2. In the OCI Console, select the deployment region. Open **Compute → Custom Images → Import image**, choose the target compartment, and enter a name for the image.
3. Select **Linux**, **Import from an Object Storage URL**, and the **OCI** image format. Paste the full URL and start the import.
4. Wait for the image to become **Available**, open it, and copy its **OCID**. In Resource Manager, select **RDMA** for the workload pool, enter the custom image OCID, and select the matching Ubuntu release from the table. Keep the same image OCID when changing only the worker count.

Continue with [Build the Resource Manager ZIP](../README.md#3-build-the-resource-manager-zip).

[Documentation index](README.md) · [Browser workflow](UI.md) · [Operator VM workflow](OPERATOR-VM.md)
