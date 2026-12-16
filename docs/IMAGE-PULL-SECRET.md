# Build and publish workload images

Use this guide for containers pulled by Kubernetes. For the operating system image used to provision an RDMA worker, see [Custom images](CUSTOM-IMAGES.md).

Run the commands on the [operator VM](ACCESS.md) unless the step specifies your workstation, an Arm builder or a cluster administrator.

- [Build the workload image](#1-build-the-image-on-the-operator)
- [Sign in and publish to OCIR](#2-sign-in-to-oci-container-registry-ocir-and-publish)
- [Configure the pull secret](#3-give-kubernetes-permission-to-pull)
- [Prepare Q8_0 images for inference comparisons](#prepare-q8_0-images-on-the-operator)

## Prepare images and pull secrets

Do this once for the type of worker and workload you want to test. **Already have the right digest?** Skip the build and publish steps. Check the pull secret in step 3. A digest looks like `registry/namespace/repository@sha256:…`; a VM image OCID or a local Podman image ID won't work here.

| What will run | Image to prepare | Which builder |
| --- | --- | --- |
| Host checks and RDMA pair validation | `tools` | Provisioned x86 operator |
| LAMMPS copper or OpenFOAM cavity | `science` | Build for the workers' architecture |
| llama.cpp on supported Intel AVX-512 workers; compare GGML and oneMKL | `inference` | Provisioned x86 operator |
| Native GGML inference on other x86 or Arm CPUs | `inference-portable` on an x86 operator; `inference` with the native build script on Arm | Match the worker architecture; use GGML on Arm |

### 1. Build the image on the operator

For an RDMA first run, choose `tools`; for a first CPU-only test choose the appropriate inference image. Run these in the operator's Bash shell:

```bash
read -rp 'Image profile (tools, science, inference or inference-portable): ' PROFILE
oke-hpc check "$PROFILE" && oke-hpc status "$PROFILE"
```

If it says **not built** and the space check passed, run `oke-hpc build "$PROFILE"`, then `oke-hpc logs "$PROFILE"`. For example, `oke-hpc build tools` builds the host-check image. The build runs as a service: after a disconnect, enter the profile again and use `oke-hpc status "$PROFILE"`. Continue when it says **built**. If space is low, run `df -h /var/lib/containers/storage /var/tmp` and `sudo podman system df -v`. When both paths share a filesystem the build allowances are 8 GiB for tools, 16 GiB for science, and 40 GiB for inference. Check whether a prior build is still active before starting another or removing its layers.

### 2. Sign in to OCI Container Registry (OCIR) and publish

The default private repository for tools, simulations and inference is **`hpc-benchmarks`**. The user who pushes needs write access there; workers pulling the image need read access. If you use another repository, enter its full image reference in the UI.

| Credential | Where to find it / what to enter |
| --- | --- |
| **Registry host** | On a configured operator, `oke-hpc registry` prints the regional host. You can also copy the hostname at the start of the repository path in the OCI Console. For Frankfurt it is `fra.ocir.io`. Omit `https://` and the repository path. |
| **Registry username** | Open **OCI Console → profile menu → Tenancy details** and copy the **Object Storage namespace**. Add `/` and the username from your OCI profile. If the profile shows `domain/username`, copy both parts exactly. For example, `exampleteam/Default/alice@example.org` uses the tenancy namespace `exampleteam`. |
| **Registry auth token/password** | In that user's profile, choose **My profile / User settings → Tokens and keys → Auth tokens → Generate token**. Give it a description, generate it and store it while visible. At the hidden password prompt use this token; the Console sign-in password won't work. |

On the operator, enter the registry host from your repository path or `oke-hpc registry`. Use that host for both the login and the push.

```bash
read -rp 'Registry host: ' REG_HOST &&
  read -rp 'Registry username (namespace/[domain/]username): ' REG_USER &&
  sudo podman login --username "$REG_USER" "$REG_HOST"
```

Paste the OCI auth token at the hidden password prompt. Continue after **Login Succeeded!** If it says `invalid username/password`, check the tenancy namespace, the exact profile username and the token from that same account. Always supply the regional host; a bare `sudo podman login` can contact a different registry.

**On a configured operator**, run `oke-hpc publish "$PROFILE"`. For example, `oke-hpc publish tools` finds or creates the private default repository in the project compartment and pushes the tools image. Automatic repository setup uses the operator dynamic group's `REPOSITORY_INSPECT` and `REPOSITORY_CREATE` permissions in that compartment. The profile determines the tag: `tools` → `tools`, `science` → `benchmark`, `inference` → `cpu`, `inference-portable` → `cpu-portable`. If you see **A project compartment and region must be configured** or already have a repository, use the following path instead.

#### Publish to an existing repository

1. In the OCI Console select your deployment region, search for **Container Registry** and open the **project compartment**. Confirm `hpc-benchmarks` is a **private, standard** repository there. If it doesn't exist and you have permission, select **Create repository**, choose the project compartment, enter `hpc-benchmarks`, select **Standard** and **Private**, and create it. Otherwise ask the compartment owner to create it and grant your publishing user write access.
2. On the operator, after the login above, run this example for a completed **inference** build. The OCI CLI reads the operator tenancy's Object Storage namespace. Podman uses your registry login for the push.

```bash
read -rp 'OCI region for the repository: ' REGION &&
  read -rp 'Registry host used for login: ' REG_HOST &&
  OCIR_NS=$(oci os ns get --auth instance_principal --region "$REGION" \
  --query data --raw-output) &&
  oke-hpc publish inference "$REG_HOST/$OCIR_NS/hpc-benchmarks"
```

3. Save the whole reference ending in `@sha256:…` from the last line. Paste it into the matching image field in the UI. To retrieve it later, run `oke-hpc status inference`. For another profile, substitute `tools`, `science` or `inference-portable` for `inference`. To push to a different existing repository, change only the repository name at the end of the path.

A full path (`host/namespace/repository`, without a tag or digest) skips the operator's repository lookup and creation. A short name still requires a configured project compartment and region. If the namespace command fails, copy **Object Storage namespace** from **Tenancy details**, enter it with `read -rp 'Object Storage namespace: ' OCIR_NS`, and run just the `oke-hpc publish` line. If the push returns **403** after a successful login, confirm your user can write to that specific repository. Correct the issue and retry the push; the completed local build can be reused.

<details>
<summary>Build a private Arm image using a native Arm builder</summary>

Start in Bash as `opc` on your configured OKE HPC operator. Type every command below there. Commands beginning with `ssh` run the quoted part on a separate native ARM64 Linux VM. The operator keeps its current architecture and continues to manage your cluster.

This builds the project's **GGML inference baseline** or its **science** container, publishes it to your private OCI Container Registry (OCIR) repository, and returns the digest to the operator. If your release already supplies a compatible published digest, use it and start at step 5. Ampere's vendor-optimized llama.cpp is a separate benchmark image.

#### 1. Check the operator and choose what to build

Start a persistent terminal before setting the variables. If your Bastion session expires, reconnect to the same operator and run `tmux attach -t arm-build`.

```bash
tmux new -s arm-build
```

Inside tmux, choose `inference` for llama.cpp or change the first line to `KIND=science` for LAMMPS/OpenFOAM. Keep this Bash session for all steps.

```bash
KIND=inference
PROJECT=/opt/oke-hpc-control/project
SSH=(ssh)
set -o pipefail
test -r "$PROJECT/provisioning/build-native-image.sh" &&
  test -d "$PROJECT/workloads/$KIND" &&
  curl -fsS http://127.0.0.1:8000/health/ready &&
  printf '\nOperator ready\n'
```

Continue after **Operator ready**. To detach from tmux, press **Ctrl-b**, then **d**. If the recipe is missing or readiness fails, check `sudo tail -n 60 /var/log/oke-hpc-control-bootstrap.log` and complete operator bootstrap first.

Find the regional registry and prepare the default repository. Confirm the helper reports **private**. If you use another private repository, substitute its name wherever `hpc-benchmarks` appears.

```bash
REGISTRY=$(oke-hpc registry) &&
  oke-hpc repo hpc-benchmarks --create
```

Enter your OCIR publishing username, including the tenancy's Object Storage namespace and, where applicable, the identity domain. For example, the format is `namespace/Default/username`. Use an identity allowed to push to the repository. You will enter its OCI auth token at a hidden prompt in step 4.

```bash
read -rp 'OCIR push username (namespace/[domain/]username): ' PUSH_USER
REPO="$REGISTRY/${PUSH_USER%%/*}/hpc-benchmarks"
printf 'Destination: %s\n' "$REPO"
```

#### 2. Connect to a native ARM builder

Use a dedicated ARM64 Linux VM reachable over SSH from the operator. Ubuntu uses the login `ubuntu`; Oracle Linux typically uses `opc`. The builder needs sudo, DNS, outbound access to the base image registry, OS package mirrors, GitHub, Hugging Face (inference), and OCIR. The helper requires **40 GiB free for inference** or **16 GiB for science** on both the Podman storage filesystem and `/var/tmp`.

**Already have a builder?** Enter the real SSH destination. If it requires a specific identity already authorized on the builder, set `SSH=(ssh -i "$HOME/.ssh/your-builder-key" -o IdentitiesOnly=yes)` first. An existing SSH config alias also works.

```bash
read -rp 'ARM builder SSH destination (user@private-IP or SSH alias): ' BUILDER
```

**Need a builder?** Use the optional OCI launch instructions at the end of this guide. They set `SSH` and `BUILDER`. Then continue here.

```bash
"${SSH[@]}" "$BUILDER" 'hostname; uname -m; id -un'
```

Verify the SSH host fingerprint on first connection. The architecture must read **aarch64**. A timeout points to routing or TCP 22 access between the operator and builder. For `Permission denied (publickey)`, verify the login user and the public key authorized on that VM.

#### 3. Prepare the builder and copy the installed recipe

On an Ubuntu builder, run this once. An Oracle Linux builder can use `sudo dnf install -y podman tar gzip` inside the SSH command instead. If the tools are already installed, go straight to the disk check.

```bash
"${SSH[@]}" -t "$BUILDER" 'sudo apt-get update && sudo apt-get install -y podman tar gzip'
```

```bash
"${SSH[@]}" -t "$BUILDER" 'store=$(sudo podman info --format "{{.Store.GraphRoot}}") && sudo df -h "$store" /var/tmp'
```

Copy only the native helper and your chosen workload directory from the running operator. The new directory on the builder keeps this run and its digest together.

```bash
BUILD_DIR=$("${SSH[@]}" "$BUILDER" 'mktemp -d "$HOME/oke-hpc-arm.XXXXXXXX"') &&
  tar -C "$PROJECT" -czf - provisioning/build-native-image.sh "workloads/$KIND" |
    "${SSH[@]}" "$BUILDER" "tar -xzf - -C '$BUILD_DIR'" &&
  printf 'Builder directory: %s\n' "$BUILD_DIR"
```

#### 4. Build, push, and retrieve the digest

The remote build command checks for `aarch64` again before invoking the native helper. Log in **on the builder** using the publishing user's OCIR auth token at Podman's password prompt. The helper uses rootful Podman, so the login also uses `sudo podman`. Run the build after the login succeeds.

```bash
printf -v LOGIN_CMD 'sudo podman login --username %q %q' "$PUSH_USER" "$REGISTRY"
printf -v BUILD_CMD 'test "$(uname -m)" = aarch64 && cd %q && bash provisioning/build-native-image.sh %q %q' "$BUILD_DIR" "$KIND" "$REPO"
"${SSH[@]}" -t "$BUILDER" "$LOGIN_CMD" &&
  "${SSH[@]}" -t "$BUILDER" "$BUILD_CMD"
```

Expect **Native arm64 build** and a final line ending in `@sha256:…`. The helper saves it in `$BUILD_DIR/inference-arm64.image` or `$BUILD_DIR/science-arm64.image` on the builder. Fetch and validate it before saving the reference on the operator:

```bash
IMAGE=$("${SSH[@]}" "$BUILDER" "cat '$BUILD_DIR/$KIND-arm64.image'") &&
  [[ "$IMAGE" == "$REPO"@sha256:* && ${IMAGE##*@sha256:} =~ ^[[:xdigit:]]{64}$ ]] &&
  printf '%s\n' "$IMAGE" | tee "$HOME/$KIND-arm64.image"
```

If only the push failed, fix the OCIR login or repository write permission. Reuse the built local tag on the builder:

```bash
"${SSH[@]}" -t "$BUILDER" "cd '$BUILD_DIR' && sudo podman push --digestfile pushed.digest '$REPO:$KIND-arm64' && { printf '%s@' '$REPO'; cat pushed.digest; } > '$KIND-arm64.image'"
```

Run the retry only after the helper reported a successful local build and a failed push. Then repeat the digest retrieval above. If you reconnect later, the saved operator file contains the reference needed for the test.

#### 5. Give the ARM worker access and run one test

On the operator, confirm the context, workload namespace and ARM worker. Choose a Ready node in the intended pool.

```bash
kubectl config current-context
WORK_NS=$(oke-hpc namespace)
printf 'Workload namespace: %s\n' "$WORK_NS"
kubectl get nodes -l kubernetes.io/arch=arm64 -L hpc.oke.dev/pool,node.kubernetes.io/instance-type
kubectl -n "$WORK_NS" get secret ocir-pull -o name
```

Reuse a working `ocir-pull` secret with read access to this repository. For a new namespace or secret, run the block below using an identity authorized for that namespace. The helper verifies access to the **exact digest** with the worker's read credentials before writing the secret. For a shared namespace, use credentials covering its other workload images too. This example covers the workload namespace used for the ARM test.

```bash
IMAGE=$(cat "$HOME/$KIND-arm64.image") &&
  kubectl create namespace "$WORK_NS" --dry-run=client -o yaml |
    kubectl apply --server-side -f - &&
  python3.11 "$PROJECT/provisioning/create-pull-secrets.py" \
    --workload-only --namespace "$WORK_NS" --verify-image "$IMAGE" &&
  kubectl -n "$WORK_NS" get secret ocir-pull -o name
```

If Kubernetes reports `Forbidden`, have the cluster administrator run that setup with the workload namespace printed above. The hidden password prompt takes an **OCIR auth token**.

- **Inference:** In **Benchmarks**, choose **Test CPU inference → Scale independent model replicas**, select the Arm pool and worker, and enter the published inference digest. Use secret `ocir-pull`, **GGML**, one Ready worker, 8 threads, 32 output tokens, and one repeat. Choose a worker with at least eight available physical cores. A passing trial with a reported output token rate verifies the worker pulled and executed the image.
- **Science:** In **Benchmarks → Test LAMMPS**, choose **Run a one-worker baseline**, select the Arm pool and one worker, then save the digest under **Science image**. Review and start the quick check.

#### Optional: Create a private builder from the operator shell

Use this path only if you need a new VM and have authorization to incur its compute and storage charges. The example launches a standalone Ubuntu ARM VM with 4 OCPUs, 24 GB RAM and a 100 GB boot volume. It requires a compatible shape and available capacity in the chosen availability domain. Use a private subnet with outbound internet access and SSH ingress from the operator; its security rules must also allow package downloads. The default operator IAM policy does not grant general instance launch permissions. Where necessary, an authorized Compute administrator can launch the same VM with your generated **public** key and give you its private IP.

**A. Create an SSH identity on the operator** if you do not already have an appropriate one. Keep the private key there. The following reuses this named key on repeat visits.

```bash
mkdir -p -m 700 "$HOME/.ssh"
KEY="$HOME/.ssh/oke-hpc-arm-builder"
if [[ ! -e "$KEY" && ! -e "$KEY.pub" ]]; then
  ssh-keygen -t rsa -b 3072 -f "$KEY" -C oke-hpc-arm-builder
fi
SSH=(ssh -i "$KEY" -o IdentitiesOnly=yes)
cat "$KEY.pub"
```

**B. Select placement and an ARM-compatible image.** These commands use the operator's instance principal if it has launch permissions. The availability domain and subnet must be valid for your builder. For an existing routed setup that requires an NSG, include its OCID using `--nsg-ids` when launching.

```bash
CFG=/etc/oke-hpc-control/config.json
REGION=$(sudo jq -er .region "$CFG")
COMPARTMENT=$(sudo jq -er .compartment_id "$CFG")
OCI=(oci --auth instance_principal --region "$REGION")
SHAPE=VM.Standard.A1.Flex
read -rp 'Full availability-domain name for the builder: ' AD
read -rp 'Private builder subnet OCID: ' SUBNET
"${OCI[@]}" compute image list --compartment-id "$COMPARTMENT" \
  --shape "$SHAPE" --operating-system 'Canonical Ubuntu' --operating-system-version '24.04' \
  --all --sort-by TIMECREATED --sort-order DESC \
  --query 'data[:5].{Image:"display-name",OCID:id}' --output table
```

**C. Launch one VM.** Choose an Ubuntu ARM64 image from the returned list. If there are no images, verify regional availability before continuing. Record the instance OCID printed by this command. If a previous launch timed out, look for the instance in Compute before retrying.

```bash
read -rp 'ARM64 image OCID from the list: ' IMAGE_ID
BUILDER_ID=$("${OCI[@]}" compute instance launch \
  --compartment-id "$COMPARTMENT" --availability-domain "$AD" \
  --display-name oke-hpc-arm-builder --shape "$SHAPE" \
  --shape-config '{"ocpus":4,"memoryInGBs":24}' \
  --image-id "$IMAGE_ID" --subnet-id "$SUBNET" --assign-public-ip false \
  --boot-volume-size-in-gbs 100 --ssh-authorized-keys-file "$KEY.pub" \
  --wait-for-state RUNNING --query data.id --raw-output) &&
  printf 'Builder instance: %s\n' "$BUILDER_ID"
```

**D. Get its private address and return to step 2.** SSH may take a moment to start after the instance reaches RUNNING.

```bash
PRIVATE_IP=$("${OCI[@]}" compute instance list-vnics --instance-id "$BUILDER_ID" \
  --query 'data[0]."private-ip"' --raw-output) &&
  BUILDER="ubuntu@$PRIVATE_IP" &&
  printf 'Builder SSH destination: %s\n' "$BUILDER"
```

When the image is published and the worker test passes, you can retire a dedicated temporary builder by its recorded OCID through OCI Compute. Check whether you want to retain its boot volume and build cache. The published digest remains in OCIR.

[OCI CLI launch reference](https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/compute/instance/launch.html) · [OCI CLI VNIC lookup](https://docs.oracle.com/en-us/iaas/tools/oci-cli/latest/oci_cli_docs/cmdref/compute/instance/list-vnics.html)

</details>

### 3. Give Kubernetes permission to pull

On the operator, run `kubectl config current-context` and `oke-hpc namespace`. New deployments use `hpc-workloads`; existing deployments can still use `rdma-workloads`. Both CPU and RDMA benchmarks run in the configured workload namespace. Podman on the operator and Kubernetes on a worker use separate credentials. For workers, choose a registry user with **read** access to the image.

Use one of the commands below. Enter the digest printed by **publish** (including the host), then the three registry fields from step 2. The helper reads the manifest from OCIR with those credentials **before** it writes the secret. It does not download the image layers. On an updated VM that lacks Skopeo, install it once with `sudo dnf install -y skopeo`.

**Standard pools only**:

```bash
WORK_NS=$(oke-hpc namespace) &&
  kubectl create namespace "$WORK_NS" --dry-run=client -o yaml | kubectl apply --server-side -f - &&
  read -rp 'Published image (full path including @sha256 digest): ' IMAGE &&
  python3.11 /opt/oke-hpc-control/project/provisioning/create-pull-secrets.py --workload-only --namespace "$WORK_NS" --verify-image "$IMAGE" &&
  kubectl -n "$WORK_NS" get secret ocir-pull -o name
```

**RDMA or mixed pools** (also sets up credentials for host diagnostics):

```bash
WORK_NS=$(oke-hpc namespace) &&
  kubectl create namespace "$WORK_NS" --dry-run=client -o yaml | kubectl apply --server-side -f - &&
  kubectl create namespace oke-rdma-diagnostics --dry-run=client -o yaml | kubectl apply --server-side -f - &&
  read -rp 'Published image (full path including @sha256 digest): ' IMAGE &&
  python3.11 /opt/oke-hpc-control/project/provisioning/create-pull-secrets.py --namespace "$WORK_NS" --verify-image "$IMAGE" &&
  kubectl -n "$WORK_NS" get secret ocir-pull -o name &&
  kubectl -n oke-rdma-diagnostics get secret ocir-pull -o name
```

Expect `Read the image manifest with these credentials` followed by `secret/ocir-pull`. Enter the **secret name** `ocir-pull` in the UI. If your tools and inference images live in different repositories, grant the pull identity read access to both. With restricted Kubernetes access, have the cluster administrator run these steps with the authorised kubeconfig, the helper from this project and the namespace printed by the operator. The administrator can set `WORK_NS` to that name directly.

#### If a worker cannot pull its image

Read the newest failed trial. If its pod still exists, run `kubectl -n "$WORK_NS" get pod POD_NAME -o jsonpath='{.spec.imagePullSecrets[*].name}{"\n"}'`. If the runner removed it, use the pod spec in that trial's diagnostics. Check the secret type with `kubectl -n "$WORK_NS" get secret ocir-pull -o jsonpath='{.type}{"\n"}'`; expect `kubernetes.io/dockerconfigjson`. To see which registry host it covers without displaying credentials:

```bash
kubectl -n "$WORK_NS" get secret ocir-pull -o json |
  jq -r '.data[".dockerconfigjson"] | @base64d | fromjson | .auths | keys[]'
```

| Worker error | What to do |
| --- | --- |
| `namespace … not found` / `FailedToRetrieveImagePullSecret` | Check the active cluster and workload namespace. Create the secret there with step 3. |
| `Anonymous users are only allowed read access on public repos` | Check that the pod references `ocir-pull` and that its host matches the first part of the image (e.g. `fra.ocir.io`). On an older RDMA installation, save `ocir-pull` in **Setup & validation → Existing image pull secret**. Keep the repository private. |
| `unable to retrieve auth token … Unauthorized` | Open your OCI profile and copy the exact username, including the identity domain if shown. Use that user's **OCI auth token**. Verify access to the exact digest; a login can succeed while permission to read a particular repository is missing. Rerun step 3 to replace the saved credentials. |
| `manifest unknown` / `exec format error` | For the former, copy the full published path and digest from `oke-hpc status`. For the latter, select an image built for the worker architecture. |

**On an operator that has not been updated:** keep its current namespace, usually `rdma-workloads`. Its older secret helper cannot verify a digest. Use this instead to verify credentials and save exactly what worked. First run `command -v skopeo || sudo dnf install -y skopeo`. Then run:

```bash
(
  set -eo pipefail
  umask 077
  WORK_NS=rdma-workloads
  read -rp 'Full private image including @sha256 digest: ' IMAGE
  HOST=${IMAGE%%/*}
  read -rp 'OCIR username (namespace/[domain/]username): ' OCIR_USER
  read -rsp 'OCI auth token: ' TOKEN; printf '\n'
  DIR=$(mktemp -d); trap 'rm -rf -- "$DIR"' EXIT
  printf '%s' "$TOKEN" | skopeo login --authfile "$DIR/auth.json" --username "$OCIR_USER" --password-stdin "$HOST"
  unset TOKEN
  skopeo inspect --raw --tls-verify=true --authfile "$DIR/auth.json" "docker://$IMAGE" >/dev/null
  kubectl -n "$WORK_NS" create secret generic ocir-pull --type=kubernetes.io/dockerconfigjson \
    --from-file=.dockerconfigjson="$DIR/auth.json" --dry-run=client -o json |
    kubectl apply --server-side --field-manager=rdma-registry-setup -f -
)
```

Start one new trial on one idle worker after the check succeeds. Use **Check workers and continue missing trials** only after verifying that the saved run uses the right image and pull-secret name.

## Prepare Q8_0 images on the operator

The Q8_0 profile uses the same Qwen2.5-7B-Instruct revision on all workers. If you already have matching Q8_0 images for the pools you selected, enter those digests directly. To build from this checkout:

1. [Sign in to your registry](#prepare-images-and-pull-secrets) on the x86 operator. Run `bash workloads/inference/publish-zendnn.sh REGISTRY/NAMESPACE/REPOSITORY` from `/opt/oke-hpc-control/project`, using your repository path. Save the digest printed by the script. This image contains both AMD engines and the pinned Q8_0 weights.
2. For an Intel pool, build and publish the `inference` profile on the x86 operator. For an A4 pool, follow [the native Arm build steps](#1-check-the-operator-and-choose-what-to-build) to publish the portable Arm image. Save the resulting digest for each architecture you plan to test.
3. On the x86 operator, copy the Q8_0 weights into each required architecture image. The helper uses image-layer copies and can assemble the Arm image after the native build. Run only the lines for the pools you selected.

```bash
cd /opt/oke-hpc-control/inference
read -rp 'Instrumented GGML + ZenDNN image@sha256: ' zen
read -rp 'Destination registry/namespace/repository: ' repo

# A4
read -rp 'Portable Arm GGML image@sha256: ' arm
bash publish-q8.sh arm64 "$arm" "$zen" "$repo"

# Intel
read -rp 'Tuned Intel GGML + oneMKL image@sha256: ' intel
bash publish-q8.sh amd64 "$intel" "$zen" "$repo"
```

Use the final digest printed by each command in the matching pool. Both engines on A4 read the Q8_0 shards from the Arm image. Q8_0 workers request 20 GiB for the server and A4 also needs space for a working copy of the weights. Start with one repeat to verify all image profiles and backend evidence, then use the default three timed rounds for the comparison.

[Documentation index](README.md) · [Browser workflow](UI.md) · [Operator VM workflow](OPERATOR-VM.md)
