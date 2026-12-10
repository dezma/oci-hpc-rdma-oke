# OKE HPC Control Center

Deploy a private Oracle Kubernetes Engine (OKE) cluster to run CPU inference, LAMMPS and OpenFOAM. Standard workers support local and multi-node TCP tests. Supported bare-metal RDMA workers can run the same workload over TCP and RDMA.

For a **new deployment**, build the Resource Manager ZIP in step 3, then follow steps 4 and 5 to deploy and sign in. The default workload pool has one VM.Standard.E5.Flex worker with 16 OCPUs and 128 GB of memory. The stack also provisions an operator VM and a separate management pool.

For an **existing v2.10.0 deployment**, follow [Upgrade a v2.10.0 deployment](docs/OPERATOR-VM.md#upgrade-a-v2100-deployment) before editing the stack. For a running v2.19.0 deployment, use the [browser guide](docs/UI.md) or the [operator guide](docs/OPERATOR-VM.md).

![Private OKE cluster, operator and Bastion access; RDMA workers use an OCI Compute Cluster](docs/oci-hpc-arc.png)

## 1. Choose what to provision

| First goal | Workload pools to create | What you need |
| --- | --- | --- |
| Run one CPU inference request | **Non-RDMA**, one worker | A compatible OKE worker image is selected and pinned automatically. No HPC image, RDMA device or Dranet setup. |
| Compare two CPU shapes, including x86 and Arm | Two **Non-RDMA** pools, one worker per pool | Use the release GGML image or matching private inference digests. Compare the same model, threads and tokens. |
| Compare RDMA with TCP | **RDMA**, two workers in one pool | An approved Ubuntu HPC image for that region and shape. Both workers must be free in the same Compute Cluster. |
| Run both kinds of test | One RDMA pool plus one or more Non-RDMA pools, in the **same main stack** | Supply HPC images only for RDMA pools. Choose the pools separately for each experiment. |

A **pool** is a group of workers with one shape and configuration. **Three workers in one pool** is different from **three pools**. The operator VM hosts the web app and build tools. The separate **management node pool** runs Kubernetes controllers; leave it out of workload counts. Start with one management worker; two provide a second place to schedule controllers during maintenance. Running workers, the operator and storage can incur charges. To pause a workload pool later, keep its name and shape and set its count to zero in its owning stack.

### Compare vendor inference engines on a standard CPU worker

In **Benchmarks → Test CPU inference**, choose **Compare baseline and optimized**. The form lists every enrolled workload pool. Choose one or more eligible pools. E6 uses GGML and AMD ZenDNN, A4 uses GGML and Ampere llama.cpp, and supported Intel workers use GGML and OpenVINO or oneMKL. The common Q8_0 profile uses the same model, core count, prompt, output length and repeats across processors. See the [UI guide](docs/UI.md#compare-baseline-and-optimized-cpu-inference) for image selection and CSV export.

From a shell, run `provisioning/compare-pools.py --mode vendor-q8` with one `--worker NODE IMAGE_DIGEST` per pool. To use shared model weights, configure [OCI File Storage](docs/UI.md#configure-file-storage-in-resource-manager).

## 2. Gather inputs and access

| Input | How to get it |
| --- | --- |
| Region, compartment and AD | Select the region at the top of the OCI Console. Search for **Compartments**, open your deployment compartment, and copy its **OCID** (the resource's unique ID). In the stack choose the full availability domain (AD) where the workers will run. Get the tenancy OCID from **Tenancy details**. |
| Environment name and network | Use 3–24 lowercase letters, digits or hyphens, starting with a letter; the UI asks for this exact text before changes. The API, operator, worker, pod, load balancer and Bastion subnets must be distinct **inside** the VCN. Keep the separate Kubernetes Service range and the RDMA networks outside that VCN and away from each other and any connected networks. If your network team approves the defaults, leave them unchanged. For **Administrator source CIDR**, use your workstation's public egress IPv4 with `/32` or your approved company range. Use the address seen after connecting to your VPN, if applicable. |
| SSH key | On your workstation, use an existing approved key or run `ssh-keygen -t rsa -b 3072 -f ~/.ssh/oke-hpc`. Create the `.ssh` directory first if needed. Don't overwrite an existing key. The `.pub` file is the part you give OCI; the private file stays with the workstation. |
| Worker and operator OS images | **Non-RDMA:** pick the OKE patch, shape and AD; leave worker OS image selection to the stack. **RDMA:** import the HPC image below. **Operator VM:** choose the approved Oracle Linux 9 image **by name** in its dropdown and keep that selection when resizing. Container image digests are built later; they are not VM image OCIDs. |
| Who provisions and who runs jobs | Your Resource Manager identity needs access to provision in this compartment. The operator authenticates separately through its dynamic group. Use the IAM choices in step 4; your personal Console access does not automatically give the operator the same permissions. |

### Import an Ubuntu HPC image for RDMA workers

Before creating an RDMA pool, import one of the CPU HPC images into the region where the workers will run. If that region already contains the matching custom image, use its existing OCID.

| Worker image | Object Storage import URL | Resource Manager release |
| --- | --- | --- |
| Ubuntu 24.04 HPC (CPU) | [Ubuntu 24.04 .oci image](https://idxzjcdglx2s.objectstorage.eu-frankfurt-1.oci.customer-oci.com/p/ZPwaXxeidz3BPrdzEQt_9r-CnrWWOUR_DQ7sB60j3-lqq5bXhLL0LF43J-QYGaua/n/idxzjcdglx2s/b/oci-hpc-image-builds/o/images/2026.07.16/Canonical-Ubuntu-24.04-2026.02.28-0-KERNEL-ORACLE-6.8-DOCA-OFED-3.3.0-2026.07.16-0.oci) | `ubuntu-noble` |
| Ubuntu 22.04 HPC (CPU) | [Ubuntu 22.04 .oci image](https://idxzjcdglx2s.objectstorage.eu-frankfurt-1.oci.customer-oci.com/p/ZPwaXxeidz3BPrdzEQt_9r-CnrWWOUR_DQ7sB60j3-lqq5bXhLL0LF43J-QYGaua/n/idxzjcdglx2s/b/oci-hpc-image-builds/o/images/2026.07.16/Canonical-Ubuntu-22.04-2026.02.28-0-KERNEL-ORACLE-6.8-DOCA-OFED-3.3.0-2026.07.16-0.oci) | `ubuntu-jammy` |

1. Copy the link address for the Ubuntu release you want. OCI can import directly from that URL.
2. In the OCI Console, select the deployment region. Open **Compute → Custom Images → Import image**, choose the target compartment, and enter a name for the image.
3. Select **Linux**, **Import from an Object Storage URL**, and the **OCI** image format. Paste the full URL and start the import.
4. Wait for the image to become **Available**, open it, and copy its **OCID**. In Resource Manager, select **RDMA** for the workload pool, enter the custom image OCID, and select the matching Ubuntu release from the table. Keep the same image OCID when changing only the worker count.

## 3. Build the Resource Manager ZIP

On an x86-64 Linux or WSL build host, install Git, Bash, Python 3.11 or later, GNU tar, gzip and the GNU core utilities. If you already have the v2.19.0 source, open its root directory and start with the version check.

```bash
git clone https://github.com/dezma/oci-hpc-rdma-oke.git
cd oci-hpc-rdma-oke
cat VERSION
bash provisioning/build-orm.sh
```

For this release, `VERSION` is `2.19.0`. The script verifies its outputs. Upload **`dist/oci-oke-hpc-quickstart-orm-v2.19.0.zip`** to Resource Manager. A prebuilt main ORM archive from the same release can be uploaded directly. Use the separate standard-pool archive only for a pool managed by a companion stack.

The source checkout ships with an empty workload image catalog. [Build and publish workload images](docs/OPERATOR-VM.md#prepare-images-and-pull-secrets) or supply a compatible published digest. A maintainer can populate the catalog using the [release workflow](.github/workflows/public-quickstart.yml). For RDMA in an environment without access to the chart registry, run `bash control/bootstrap/fetch-vendor.sh` on the connected build host before building the ORM archive. The operator still needs HTTPS access to OCI, operating system packages and its pinned tools.

## 4. Create the stack and review the plan

1. In the Console, search for **Resource Manager → Stacks**, select your compartment, and choose **Create stack → My configuration → Zip file**. Upload the **main ORM ZIP**. Set the name and choose a service-supported Terraform version **1.5.7 or newer**. On **Configure variables**, enter the region, compartment, AD, environment name and access settings from step 2.
2. Under **Workload node pools**, select an exact **OKE Kubernetes version** and the **Number of workload node pools** (1–16, excluding management). For **each numbered pool** select its network, shape and **worker count in that pool**. Give additional pools unique, stable names. For a Non-RDMA Flex VM enter OCPUs and memory in GB **per worker**; leave those fields empty on fixed shapes. For example, two standard pools with one worker each and different shapes produce two CPU comparison targets. The optional AD on an additional pool overrides the main AD. Each RDMA pool gets its own Compute Cluster.
3. Review **Management node pool** and **Advanced operator VM**. Choose the operator shape, then pick a named build from **Approved operator image override**. The list is limited to Oracle Linux 9 images for that shape. Terraform checks the selected image's OS metadata during Plan, including for saved values and CLI inputs. Keep the operator boot volume at least **100 GiB** for local builds. Under **Private access**, `iam_admin` lets the operator administer this cluster; choose `least_privilege_rbac` if an administrator will install the generated role and Dranet for you. **IAM policies and operator identity** controls who creates the necessary grants; the Compute Cluster policy switch appears under **Shared RDMA settings** when RDMA is selected. See the IAM example below.
4. Create the stack **without running Apply**. If you want browser scaling for the primary RDMA pool, copy **this stack's** OCID from its details, choose **Edit → Configure variables**, fill in **Owning Resource Manager stack OCID**, review the scaling IAM options and save. Standard and other named pools are resized in their owning Resource Manager stack.
5. Run **Plan**. In **Jobs → your Plan → Logs / Changes to Outputs** review `workload_pool_targets` and `workload_pool_image_options`: worker counts, shape, Flex size, AD and image pin for each pool. Inspect all proposed resource changes. For an existing deployment, stop if the plan would replace an operator, cluster or worker pool you meant to keep. Check capacity for increases as shown below.
6. Choose **Apply** using the plan you just reviewed. Wait for **Succeeded**. Open **Outputs** and record `cluster_id`, `operator_private_ip`, `bastion_id` and `workload_pools`. Under **Kubernetes Clusters → your cluster → Node pools**, match the names, shapes and counts. The operator may still be installing after the infrastructure job succeeds.

Under **Shared file storage**, choose **Disabled**, **Use an existing export**, or **Create a new file system**. The choice applies to the cluster. Follow the [File Storage guide](docs/UI.md#configure-file-storage-in-resource-manager) to bind a claim, check a mount and stage model weights.

**If your operator uses Oracle Linux 10 or another OS:** the new Plan rejects that saved image. Uploading the ORM or running Plan leaves the live VM alone. To migrate it, back up the operator's settings and results, choose a specific Oracle Linux 9 build under **Advanced operator VM → Approved operator image override**, and review the operator and related changes before Apply. Keep worker counts and worker images unchanged for this migration.

**Adding pools to a running stack?** Keep existing pool names, images and advanced JSON-defined entries unchanged; their counts and the numbered pools together are limited to 16 pools. Workload pools already owned by a separate stack stay in that stack. If a standard-only installation gains its first RDMA pool, fetch the pinned driver chart on the operator with `sudo bash /opt/oke-hpc-control/bootstrap/fetch-vendor.sh` before driver installation. RDMA pools share the configured physical interface and MTU; keep a fabric test within one Compute Cluster.

<details>
<summary>IAM: choose stack-created policies or use an existing operator identity</summary>

* **Stack-managed:** leave **Create operator dynamic group** and **Create baseline operator policy** enabled if your provisioning identity can create them. A dynamic group lets a VM call OCI as itself. RDMA also needs the separate grant for the **OKE node-pool** identity to launch into its Compute Cluster.
* **Administrator-managed:** obtain the OCID of the existing operator dynamic group. Clear **Create operator dynamic group**, enter the OCID, and clear only the policy switches supplied outside this stack. Ask the IAM owner to open the Plan's `iam_configuration` and `capacity_management_policy` outputs for the statements and scopes and apply the equivalent grants. In the Console the owner can search for **Policies**, select the correct compartment, choose **Create policy → Show manual editor**, enter the reviewed statements and save. Any IDs generated by the Apply must match the actual resources. Under **Identity & Security → Domains → your domain → Dynamic groups** (or **Identity → Dynamic groups**), check that the matching rule includes the new operator. For a grant restricted to an existing single VM, use `instance.id = '<operator_instance_id>'` with the OCID from this stack, not its display name. A rule tied to a replaced instance's OCID must be updated.
* **No tenancy administrator access:** have the IAM owner handle group creation and any tenancy-scoped discovery needed for managed scaling. Capacity reporting itself can be granted in the **project compartment**. A private-repository push also needs a registry user authorised to write; this is separate from the operator's permission to create a repository.
* **Restricted Kubernetes access** (`least_privilege_rbac`): provision the cluster first; a cluster administrator then applies the full `operator_rbac_manifest` output. Follow [grant the operator restricted access](docs/OPERATOR-VM.md#grant-the-operator-restricted-access). Driver installation and secret creation need the authorised Kubernetes identity indicated in that guide.
* **Missing policy fields:** check that you uploaded the main ORM, not the source or standalone-pool ZIP. Reopen the stack's **Configure variables** and expand **IAM policies and operator identity**; select the intended network before looking for the RDMA-only options. Don't fix an access problem by opening the operator's web port publicly.

</details>

<details>
<summary>Check capacity before creating or growing worker pools</summary>

Open OCI Cloud Shell in the deployment region and change to the root of the same source checkout. Copy the OCID of the successful **Plan job** from Resource Manager.

```bash
read -rp 'Resource Manager Plan job OCID: ' PLAN_JOB
read -rp 'Project compartment OCID: ' COMPARTMENT
read -rp 'Region: ' REGION
set -o pipefail
oci resource-manager job get-job-tf-plan --job-id "$PLAN_JOB" \
  --region "$REGION" --tf-plan-format JSON --file - |
  python3 provisioning/review-pool-capacity.py --plan - --region "$REGION" --compartment "$COMPARTMENT"
```

On the provisioned operator you can use the same commands from `/opt/oke-hpc-control/project`: add `--auth instance_principal` to **both** the OCI and Python commands. The helper checks increases by shape, AD and Flex size; it stops on a deletion or replacement. Exit 1 means insufficient hosts, exit 2 means capacity wasn't confirmed. Where OCI returns a count, it is a snapshot, not a reservation. Review **Limits, Quotas and Usage** for available cores and memory for that family and AD too. If a previous Apply partly succeeded, verify live pool members before planning another change.

</details>

<details>
<summary>Shape dropdown failed or Plan found no compatible OKE image</summary>

From the root of the checkout in Cloud Shell, run the lookup below. Use the **full AD name** including its tenancy prefix and the exact patch including `v`. If the shape dropdown itself fails, first list shapes with the OCI command, then choose **Enter the shape name manually** and paste an exact name into that pool's row.

```bash
read -rp 'Region: ' REGION
read -rp 'Project compartment OCID: ' COMPARTMENT
read -rp 'Full OKE patch (for example v1.36.4): ' PATCH
oci ce node-pool-options get --node-pool-option-id all --compartment-id "$COMPARTMENT" \
  --region "$REGION" --node-pool-k8s-version "$PATCH" --should-list-all-patch-versions true --query 'data.shapes'
read -rp 'Exact worker shape: ' SHAPE
read -rp 'Full availability domain: ' AD
python3 provisioning/pool-options.py --images-only --cluster all --region "$REGION" \
  --compartment "$COMPARTMENT" --ad "$AD" --kubernetes-version "$PATCH" --shape "$SHAPE"
```

For an existing cluster use its OCID instead of `all`. `matched` lists compatible Oracle Linux CPU **OKE** images for the chosen architecture, patch, shape and AD; the first successful Apply pins the image. `shape_not_offered`: check spelling and OKE patch. `no_oke_image_for_patch`: select a supported patch for a new stack. `no_image_for_shape_in_ad`: check the AD or choose another shape. `ambiguous_architecture`: stop and resolve the offering instead of guessing an image. Changing worker count should keep existing pins.

</details>

## 5. Sign in and run your first test

1. In **Bastions → your bastion → Sessions → Create session**, create a **Managed SSH** session to the operator instance, user `opc`, port **22**, with your workstation's public key. Wait for **Active**, copy its SSH command, replace its private-key placeholders, and run it on your workstation.
2. At the operator prompt, run `sudo cloud-init status --wait --long`, then `oke-hpc check` and `curl -fsS http://127.0.0.1:8000/health/ready`. Continue when cloud-init is **done** without errors and the API says **ready**. If the API doesn't listen, see [operator bootstrap and the artifact-bucket 404](docs/OPERATOR-VM.md#if-the-ui-service-never-appears).
3. For browser access, create a **second** Bastion session of type **SSH port forwarding** to `operator_private_ip`, target port **8000**. Run its copied SSH command in another terminal **on the computer that hosts your browser**, using the same private key. Set the local port to **18000**. Leave this terminal open.
4. Visit **http://127.0.0.1:18000**. On the operator run `sudo cat /etc/oke-hpc-control/admin.token`, enter the token in **Open workspace**, and check the environment name. For shell-only work you can skip the second session. [Connection examples and fixes](docs/OPERATOR-VM.md#connect-to-the-private-operator) cover Windows, expired sessions and empty replies.

**Next:** For the browser, open [Start in the web UI](docs/UI.md). For shell-only operation use [Start on the operator VM](docs/OPERATOR-VM.md). A Non-RDMA user can start with local inference; an RDMA user should first complete the two-worker fabric check. For a private or source-only build, follow the [image and pull-secret walkthrough](docs/OPERATOR-VM.md#prepare-images-and-pull-secrets) for the default `hpc-benchmarks` repository. If you already have a repository or the operator can't determine the project compartment, [publish using its full OCIR path](docs/OPERATOR-VM.md#publish-to-an-existing-repository).
