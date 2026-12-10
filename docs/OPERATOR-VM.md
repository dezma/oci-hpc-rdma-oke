# Use the Control Center from the operator VM

A v2.19.0 operator installs the project in `/opt/oke-hpc-control/project` with `oke-hpc`, `oke-hpc-api`, `kubectl`, Podman and tmux. Run the shell examples as `opc` in Bash after bootstrap completes. Steps that run on your workstation, Cloud Shell, an Arm builder or as a cluster administrator are marked.

Start with [deployment](../README.md) for a new stack or [the v2.10.0 upgrade procedure](#upgrade-a-v2100-deployment) for an existing operator.

| Task | Follow these sections, in order |
| --- | --- |
| First CPU inference result on a standard pool | [Connect](#connect-to-the-private-operator) → [check workers](#check-the-workspace-and-workers) → [prepare the inference image and pull secret](#prepare-images-and-pull-secrets) → [submit inference](#measure-inference). |
| First RDMA result | [Connect](#connect-to-the-private-operator) → [check workers](#check-the-workspace-and-workers) → [prepare the tools image](#prepare-images-and-pull-secrets) → [save the fabric settings](#save-the-rdma-workload-settings) and [validate the pair](#check-hosts-enable-dranet-and-test-the-pair). |
| Compare applications or CPU pools | [Inference](#measure-inference), [compare pools at the same time](#compare-pools-at-the-same-time), or [measure copper and cavity](#measure-copper-and-cavity); then [retrieve the results](#retrieve-a-run-after-disconnecting). |
| Operate an existing cluster | [Scale](#plan-and-apply-a-primary-rdma-resize), [diagnose or replace](#diagnose-and-recover-one-worker-from-ssh), [update](#update-or-replace-the-operator) or [stop](#stop-workloads-or-remove-the-environment). |

## Connect to the private operator

Use the computer where you will open the browser. A tunnel opened in OCI Cloud Shell listens in Cloud Shell, not on your laptop. You will need two terminals: leave the browser tunnel running in one; use the other to sign in to the operator.

1. **On your workstation**, make a key for this environment if you don't already have one. In a Bash terminal (Linux, macOS or WSL), run the lines below. If the file already exists, use that key or choose a different name; don't overwrite it. Enter a passphrase when prompted.

   ```bash
   mkdir -p "$HOME/.ssh"
   ssh-keygen -t rsa -b 3072 -f "$HOME/.ssh/oke-hpc"
   cat "$HOME/.ssh/oke-hpc.pub"
   ```

   In Windows PowerShell, use `ssh-keygen -t rsa -b 3072 -f "$HOME\.ssh\oke-hpc"` and `Get-Content "$HOME\.ssh\oke-hpc.pub"`. Only the public key (the single line beginning with `ssh-rsa`) goes in OCI. Keep the matching private file on your workstation.

2. **In OCI**, open the successful Resource Manager stack's outputs. Note the operator's private IP, instance OCID and Bastion OCID. From the Console search bar open **Bastions**, select the correct compartment and bastion, then **Sessions → Create session**. For shell access choose **Managed SSH session**, select the operator instance, enter **opc** as the OS username and port **22**, and paste your public key. Wait for **Active**. From the session's actions choose **Copy SSH command**. In the copied command, replace every private-key placeholder with the path to your workstation key. Run it in terminal A. Success looks like an `opc@…` prompt. Keep it for the next step.

3. **On the operator** in terminal A, check whether the application is ready:

   ```bash
   sudo cloud-init status --long
   curl --noproxy '*' -fsS --max-time 5 http://127.0.0.1:8000/health/ready
   ```

   An HTTP success means the service answered. If the connection is refused, diagnose bootstrap below before opening the browser. Use `sudo` for cloud-init; an unprivileged read of `/run/cloud-init/cloud.cfg` can raise a permission error even when bootstrap is running.

4. For the **browser**, create a second session on the same bastion. Choose **SSH port forwarding**, target the operator's **private IP**, and enter target port **8000** and the same public key. Wait for **Active**, then copy this session's SSH command. On the workstation in terminal B, keep the session OCID, bastion hostname, operator IP and target port from that command. Substitute your private key and set the local port to **18000**. The forwarding argument will have the form `-L 127.0.0.1:18000:<operator-private-IP>:8000`. A command with `-N` stays connected without printing a shell prompt.

5. In a third workstation terminal run `curl --noproxy '*' --max-time 5 http://127.0.0.1:18000/health/ready`; on Windows use `curl.exe --noproxy "*" --max-time 5 http://127.0.0.1:18000/health/ready`. When it succeeds, open **http://127.0.0.1:18000** in that workstation's browser. In terminal A run `sudo cat /etc/oke-hpc-control/admin.token` and enter the token in the sign-in form. Check the displayed environment name before you make changes.

| What you see | What to do |
| --- | --- |
| Port already in use on your workstation | Use another local port, for example 18001, in both the SSH command and the browser. Keep the operator port at 8000. |
| Browser says “failed to fetch” or curl gets an empty reply | Test the operator's loopback URL in terminal A first. If it works there, compare the tunnel's target IP and port with this stack's outputs, check that the forwarding session is Active, and make sure your browser uses the same local port as `-L`. |
| Bastion stops the connection after a while | Create a new session and use its newly generated SSH command. The bastion OCID identifies the service; the SSH username in the copied command is the **session** OCID. An expired tunnel does not require another VM or stack. |
| SSH to the bastion times out | Check this bastion's client CIDR allowlist against the workstation's current public egress IP (including any VPN) and verify that the client can make an outbound SSH connection. |
| Managed SSH reports “Plugin Bastion not present,” but the browser tunnel works | On the **operator** instance, check **Details → Image details** and the **Bastion** row under **Management**. Managed SSH needs that plugin running; port forwarding works independently. If an older stack launched an operator on a different OS, [plan the operator image change](../README.md#4-create-the-stack-and-review-the-plan). If already on Oracle Linux 9, check the plugin status and message before changing images. |

### If the UI service never appears

Run these on the operator. They read the installation status and logs without changing the host:

```bash
sudo cat /var/lib/oke-hpc-control/bootstrap-status.json
sudo systemctl status oke-hpc-control-api.service --no-pager -l
sudo ss -ltnp 'sport = :8000'
sudo tail -n 40 /var/log/oke-hpc-control-bootstrap.log
```

If the stage is **identity**, no process listens on 8000, and systemd says **unit not found**, installation hasn't reached the API yet. For a failure while downloading the operator package, also run `sudo tail -n 40 /tmp/oke-hpc-object-get.log`. Look for the operation, HTTP status, region, bucket, object key and request ID.

For a `head_object` 404, check **both** the uploaded object and the operator's access. In the region from the error, open **Object Storage → Buckets**, select the stack's compartment and artifact bucket, then open **Objects**. Compare the full key under `releases/` with the exact key in the error. In the request URL, `%2F` represents a slash. If the specified object is missing, check the Resource Manager Apply job's object-upload resource and the package used for this stack. A different release hash is a different object. If the exact object exists, check that the operator instance matches the intended dynamic group and that its policy grants object reads for that bucket. Seeing the object as your Console user tests a different identity.

Have the operator use its own identity for a read-only check. Enter the values from the failing request:

```bash
read -rp 'OCI region (for example eu-frankfurt-1): ' REGION
read -rp 'Object Storage namespace: ' OS_NAMESPACE
read -rp 'Artifact bucket name: ' ARTIFACT_BUCKET
read -rp 'Full object key (including releases/): ' OBJECT_KEY
sudo /opt/oke-hpc-bootstrap/venv/bin/oci os object head --auth instance_principal --region "$REGION" \
  --namespace-name "$OS_NAMESPACE" --bucket-name "$ARTIFACT_BUCKET" \
  --name "$OBJECT_KEY"
```

After the read succeeds, check the bootstrap status and local readiness URL again. Bootstrap tries up to 120 times, with 30 seconds between unsuccessful downloads. If it is still waiting, leave it running. If it already ended in failure, retain the stage, failed operation and request ID, fix and verify the cause, then follow [replace only the operator](#update-or-replace-the-operator) if this new installation needs reprovisioning. Review the plan before applying it.

## Check the workspace and workers

```bash
sudo cloud-init status --wait --long
oke-hpc check
oke-hpc status
curl --noproxy '*' -fsS http://127.0.0.1:8000/health/ready
kubectl config current-context
kubectl get nodes -o wide -L hpc.oke.dev/network,hpc.oke.dev/pool,kubernetes.io/arch
oke-hpc-api GET /api/v1/environment | jq -r .environment_name
```

Continue when cloud-init is **done** without errors, the health response says **ready**, and the expected workload nodes are **Ready**. Check the pool name, architecture and count against the stack's `workload_pools` output. The primary RDMA pool can have an empty pool label; list its fabric-labelled workers with `kubectl get nodes -l 'oci-rdma=true,oke-rdma-mode=dranet' -o wide`. For standard pools use `kubectl get nodes -l hpc.oke.dev/network=standard -L hpc.oke.dev/pool,kubernetes.io/arch`. Management workers use `oke-hpc-role=operations`.

A new VM can say **not built** for all image profiles: recipes are installed, images are built on demand. To work across reconnects, run `oke-hpc session`, then set your variables inside tmux. Detach with **Ctrl-b, d**; reconnect to the same VM and run `oke-hpc session` again. For a missing service or HTTP 503, run `oke-hpc-doctor` and check bootstrap above. Use the installed `oke-hpc-api` command in a fresh shell; there's no `api` function to define.

## Grant the operator restricted access

Skip this task if the stack uses its administrator access mode. For `least_privilege_rbac`, an existing **cluster administrator** applies the stack-generated permissions once. Signing in as `opc` or using `sudo` does not grant Kubernetes administrator rights.

1. Open the deployed stack's **Outputs** in OCI. Copy the complete multi-document YAML **value** of `operator_rbac_manifest` into `operator-rbac.yaml` on the administrator's workstation or private admin host. Retain all YAML documents and the dynamic group OCID; omit any surrounding JSON quotation marks. The YAML grants a role to the operator identity, not to the person applying it.
2. On an administrator's host that can reach the cluster's private API, use Bash and an OCI CLI login authorised for **this** OKE cluster. If there is already a working admin kubeconfig, keep it and check the context. Otherwise create a dedicated one:

```bash
read -rp 'OKE cluster OCID from this stack: ' CLUSTER_ID
read -rp 'Deployment region: ' REGION
ADMIN_DIR=$(mktemp -d "$HOME/oke-hpc-admin-XXXXXX")
export KUBECONFIG="$ADMIN_DIR/config"
oci ce cluster create-kubeconfig --cluster-id "$CLUSTER_ID" --region "$REGION" \
  --file "$KUBECONFIG" --token-version 2.0.0 --kube-endpoint PRIVATE_ENDPOINT
```

<details>
<summary>The admin workstation cannot reach the private Kubernetes API</summary>

On the stack's bastion create a **port-forwarding** session to the cluster's **private API IP** and port **6443**, using the workstation public key. The stack output `operator_rbac_bastion_session_create_command` also creates this session from an authorised OCI CLI. As in the operator connection steps, copy the active session's SSH command, use the matching private key and keep it open in another terminal. Use **16443** as the local port. This is a separate tunnel from the browser tunnel; keep both sessions distinct.

In the administrator shell, use the dedicated kubeconfig just generated. Keep its original CA and TLS server name while pointing it to the local tunnel:

```bash
KUBE_CLUSTER=$(kubectl config view --minify -o jsonpath='{.clusters[0].name}') &&
  API_HOST=$(kubectl config view --minify -o jsonpath='{.clusters[0].cluster.server}' |
    python3 -c 'import sys,urllib.parse; print(urllib.parse.urlparse(sys.stdin.read()).hostname)') &&
  kubectl config set-cluster "$KUBE_CLUSTER" --server=https://127.0.0.1:16443 --tls-server-name="$API_HOST"
```

</details>

3. In the same administrator shell, confirm the context and your administrator permission, then apply the reviewed manifest. It creates the namespaces before their namespaced roles:

```bash
kubectl config current-context
kubectl get nodes
kubectl auth can-i create clusterrolebindings.rbac.authorization.k8s.io
# Continue only in the intended cluster after the previous command says yes.
kubectl apply -f operator-rbac.yaml
```

4. In the **operator's normal** session run `kubectl auth can-i list nodes` and `kubectl get nodes`. Expect `yes` and this cluster's nodes. If you get `Forbidden`, compare the group OCID in the binding with the stack's `operator_dynamic_group_id` output. Restricted access leaves cluster-level Dranet installation and writing pull secrets to an authorised administrator. Use that person's kubeconfig only for those steps, then return to the normal operator identity.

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

## Measure inference

Begin with a single idle worker, an image built for its CPU and the private pull secret already configured. On a standard pool skip the RDMA-specific sections. On RDMA workers complete host and driver setup first.

```bash
cd /opt/oke-hpc-control/project
python3.11 workloads/inference/submit.py --workers
read -rp 'Worker node name from that list: ' NODE
read -rp 'Inference image including @sha256: digest: ' IMAGE
ARGS=(--goal replicas --nodes "$NODE" --image "$IMAGE" --backend ggml --threads 8 --tokens 32 --repeats 1)
python3.11 workloads/inference/submit.py "${ARGS[@]}"
```

Check the worker and trial count in the review. To start, type the environment name shown by `oke-hpc-api GET /api/v1/environment`:

```bash
read -rp 'Environment name: ' ENV_NAME
python3.11 workloads/inference/submit.py "${ARGS[@]}" --confirm "$ENV_NAME"
read -rp 'Run ID returned above: ' RUN_ID
python3.11 workloads/inference/submit.py --status "$RUN_ID"
```

The job continues on the operator when SSH disconnects. For a comparison, repeat at 16 threads, 128 output tokens and five repeats on workers with enough physical cores. For a tuned Intel worker, `--goal kernels` compares the CPU libraries; choose the tuned inference image. For two independent replicas, pass both worker names to `--nodes`. For model sharding, use `--goal shard` and two or four workers in the same pool. The API chooses TCP on a standard pool and both paths on a verified RDMA pool.

## Compare pools at the same time

Run these commands from the project on your operator. Pick one idle worker per pool; the two image digests can differ between CPU architectures. The command saves the settings you reviewed. You can check the run after reconnecting.

```bash
cd /opt/oke-hpc-control/project
read -rp 'First worker name: ' N1
read -rp 'Native inference digest for first worker: ' I1
read -rp 'Second worker name: ' N2
read -rp 'Native inference digest for second worker: ' I2
python3.11 provisioning/compare-pools.py --worker "$N1" "$I1" --worker "$N2" "$I2" \
  --threads 16 --tokens 128 --repeats 3 --save "$HOME/pool-review.json"
```

Check the printed pool names, images and trial count. Add another `--worker NODE IMAGE_DIGEST` during review for each additional pool.

```bash
read -rp 'Operator environment name: ' ENV_NAME
python3.11 provisioning/compare-pools.py --start "$HOME/pool-review.json" --confirm "$ENV_NAME"
read -rp 'Run ID returned above: ' RUN_ID
python3.11 provisioning/compare-pools.py --status "$RUN_ID"
```

## Measure copper and cavity

The web UI and the operator API use the same durable queue. First register the native science image, then submit a plan for two workers from one pool. Run this block in Bash on the operator:

```bash
read -rp 'Science image including @sha256: digest: ' SCIENCE_IMAGE
read -rp 'First node: ' N1
read -rp 'Second node from the same pool: ' N2
oke-hpc-api PUT /api/v1/benchmarks/image "$(jq -n --arg i "$SCIENCE_IMAGE" '{image:$i}')"
FORM=$(jq -n --arg a "$N1" --arg b "$N2" '{nodes:[$a,$b],sizes:[1,2],apps:["copper","cavity"],mode:"strong",ranks:2,steps:500,repeats:5}')
PLAN=$(oke-hpc-api POST /api/v1/benchmarks/preview "$FORM") &&
  jq '{trials:.total,shape:.config.shape,workers:.config.nodes,network:.config.network,tcp_only:.config.standard_only}' <<< "$PLAN"
```

After reviewing the plan, start it:

```bash
read -rp 'Environment name: ' ENV_NAME
BODY=$(jq -n --argjson form "$FORM" --arg review "$(jq -er .review <<< "$PLAN")" --arg env "$ENV_NAME" '{form:$form,review:$review,confirmation:$env}')
oke-hpc-api POST /api/v1/benchmarks/runs "$BODY"
oke-hpc-api GET /api/v1/benchmarks/runs
```

For a one-worker smoke, select one node with `sizes:[1]`, 100 steps and one repeat. Switch to the other pool's image and select its nodes to repeat. To compare two completed managed runs:

```bash
read -rp 'Baseline run ID: ' BASE
read -rp 'Candidate run ID: ' CAND
oke-hpc-api GET "/api/v1/benchmarks/compare?baseline=$BASE&candidate=$CAND" > comparison.json &&
  jq -r '.rows[] | [.case,.nodes,.baseline_path,.candidate_path,.metric,.baseline,.candidate,.ratio,.scope] | @tsv' comparison.json
```

The direct `workloads/science/run.py` also accepts `--standard-pool NAME`. Its CSV can be opened independently. Use the managed API or browser for the **Compare two experiments** table; a bare CSV does not contain the worker identities and case settings needed for that comparison.

## Retrieve a run after disconnecting

For a **managed run** submitted from the web or API, sign back into the same operator and list registered runs with `oke-hpc-api GET /api/v1/benchmarks/runs`. Find yours by time, workload and workers. A benchmark run ID is different from a queue job ID; use the benchmark run ID for exports. To check progress and save reports:

```bash
read -rp 'Benchmark run ID: ' RUN_ID
oke-hpc-api GET "/api/v1/benchmarks/runs/$RUN_ID" | jq '{id,state,progress,error}'
```

After completion, these commands write into a new results folder. A 404 on an export means that file is not available yet; check the run's state and error first.

```bash
RESULTS=$(mktemp -d "$HOME/oke-results-XXXXXX") &&
  oke-hpc-api GET "/api/v1/benchmarks/runs/$RUN_ID/export/csv" > "$RESULTS/runs.csv" &&
  oke-hpc-api GET "/api/v1/benchmarks/runs/$RUN_ID/export/html" > "$RESULTS/report.html" &&
  oke-hpc-api GET "/api/v1/benchmarks/runs/$RUN_ID/export/config" > "$RESULTS/config.json" &&
  printf 'Saved results in %s\n' "$RESULTS"
```

For a **direct science runner**, use the path given to `--output`. In the direct example below, `OUT=$(cat "$HOME/science-last-example")` restores the exact directory after reconnecting. Check `cat "$OUT/runs.csv"`, `ls "$OUT"` and the failed row's `diagnostics` folder. A single passing row can be a partial run; compare the number of rows and transports with the reviewed plan before reporting results. In the browser use **Benchmarks → Run history → HTML / CSV** for managed runs.

## Save the RDMA workload settings

Confirm the environment name and current settings:

```bash
oke-hpc-api GET /api/v1/environment | jq -r .environment_name
oke-hpc-api GET /api/v1/rdma/config | jq .config
```

The example below uses the `BM.Optimized3.36` reference interface, MTU, traffic class and child IPv4 range. Check the interface against your workers and make sure the child range does not overlap your VCN, pods, services or parent fabric. If an existing installation uses different values, retain them. For a public image use an empty secret name.

```bash
read -rp 'Full tools image ending in @sha256:…: ' TOOLS_IMAGE
oke-hpc-api PUT /api/v1/rdma/config "$(jq -nc --arg img "$TOOLS_IMAGE" \
  '{rdma_tools_image:$img,rdma_image_pull_secret:"ocir-pull",rdma_pf_name:"ens800f0np0",
    rdma_mtu:4220,rdma_child_cidr:"10.208.0.0/12",rdma_tos:41}')"
```

Look for `"saved": true`. If the API reports locked network fields, leave the installed interface, MTU and CIDR unchanged. Change the image or secret independently.

## Check hosts, enable Dranet and test the pair

1. Type the environment name that you just checked. Define this short command in the current shell and send the host check:

```bash
read -rp 'Environment name to confirm: ' HPC_ENV
submit_step() {
  oke-hpc-api POST /api/v1/jobs "$(jq -nc --arg a "$1" --arg e "$HPC_ENV" \
    '{action:$a,confirmation:$e}')"
}
submit_step check_hosts
```

2. Each submission returns an `id`. Copy it and run the following check again until the state changes from `QUEUED` or `RUNNING`. **Wait for `SUCCEEDED` after each step**. On `FAILED`, read `error` and `result`. After a disconnect use `oke-hpc-api GET /api/v1/jobs` to find the existing job before submitting another one.

```bash
read -rp 'Job ID returned by the last command: ' JOB_ID
oke-hpc-api GET "/api/v1/jobs/$JOB_ID" | jq '{state,error,result}'
```

3. Host results must show the selected interface, carrier, parent IPv4 and MTU on both workers. Run `oke-hpc-api GET /api/v1/preflight` and clear any blockers. In admin mode submit `submit_step install_dranet` and check its job ID as above. In restricted mode use the administrator steps below. Confirm `kubectl get deviceclass dra.net`, `kubectl get resourceslices` and `oke-hpc-api GET /api/v1/rdma/discovery` show the driver and free devices.
4. Run `submit_step rdma_validation`. It selects two free workers automatically. Check its job ID. Look for bandwidth in Gbit/s, latency in microseconds, and cleanup completed. If a host diagnostic failed, use the exact report path returned under `result`, for example `oke-hpc-api GET /api/v1/diagnostics/reports/REPORT_ID/text`. The diagnostic report ID can differ from the parent job ID.

<details>
<summary>If the stack uses restricted Kubernetes access</summary>

After both hosts pass, export the saved settings on the operator:

```bash
oke-hpc-api GET /api/v1/exports/values > dranet-values.yaml
```

Review the interface and child CIDR. Use an authorised cluster-admin context with access to the private cluster. The chart and manifests below are on the operator. If your administrator works from another host, copy `dranet-values.yaml`, `vendor/dranet-v1.5.0.tgz` and the two `workloads/dranet/` manifests there from `/opt/oke-hpc-control` (the manifests are under `project/`); use their copied paths and the bundled Helm client from `/opt/oke-hpc-control/vendor/helm` on x86-64 Linux. With the files on the operator, run:

```bash
helm upgrade --install dranet /opt/oke-hpc-control/vendor/dranet-v1.5.0.tgz \
  --namespace kube-system --values dranet-values.yaml --wait --timeout 3m &&
  kubectl apply --server-side --field-manager=oke-rdma-bootstrap \
    -f /opt/oke-hpc-control/project/workloads/dranet/deviceclass.yaml \
    -f /opt/oke-hpc-control/project/workloads/dranet/namespaces.yaml
```

Check `kubectl get deviceclass dra.net` and `kubectl get resourceslices`. The supplied namespaces manifest permits privileged host diagnostics **only in the dedicated `oke-rdma-diagnostics` namespace**. Restrict who can create pods there and leave ordinary application namespaces at their intended policy. Return to the normal operator context for validation.
</details>

## Run the sample Pod and release its device

On the operator, export the complete saved example into a new working directory:

```bash
WORK_NS=$(oke-hpc namespace) &&
  EXAMPLE_DIR=$(mktemp -d "$HOME/rdma-example-XXXXXX") &&
  cd "$EXAMPLE_DIR" &&
  oke-hpc-api GET /api/v1/exports/workload > rdma-workload.yaml &&
  cat rdma-workload.yaml
```

The file includes the namespace, device class, a **ResourceClaim** (one RDMA slot), and a Pod named `rdma-example` that sleeps until you remove it. Check the image and namespace. Run `kubectl -n "$WORK_NS" get pod/rdma-example resourceclaim/rdma-example --ignore-not-found -o name`. Continue only if it succeeds and prints nothing.

```bash
kubectl apply --dry-run=server -f rdma-workload.yaml &&
  kubectl apply -f rdma-workload.yaml
kubectl -n "$WORK_NS" get pods,resourceclaims -o wide
```

Wait for the Pod to be **Running** and the claim allocated. To release the slot used by this example, remove its Pod first, then its claim:

```bash
kubectl -n "$WORK_NS" delete pod rdma-example --wait=true --timeout=120s &&
  kubectl -n "$WORK_NS" delete resourceclaim rdma-example
```

Keep the shared namespace and DeviceClass. For your own application, set the Pod's image and command and give each independently scheduled RDMA Pod its own claim.

## Run the science script directly

1. If you used the sample, release its claim first. Reuse a published **science image** digest, or run `oke-hpc check science` and `oke-hpc build science`. When `oke-hpc status science` says **built**, log in and publish as in [image preparation](#prepare-images-and-pull-secrets), using `oke-hpc publish science`. Keep the new digest.
2. In `oke-hpc session`, run `oke-hpc-api GET /api/v1/benchmarks/catalog | jq '.workers[] | {name,device,eligible,reasons}'`. Choose two eligible nodes with the same RDMA device. Verify the port for the selected physical interface on both workers (for example `mlx5_2:1` when `mlx5_2/1` is the active link on that interface).
3. Start this **strong scaling** sample. It holds the copper simulation size fixed. The one-worker trial runs locally; the pair runs once over RDMA and once over TCP.

```bash
read -rp 'Full science image digest: ' SCIENCE_IMAGE
read -rp 'First eligible node name: ' NODE_A
read -rp 'Second eligible node name: ' NODE_B
read -rp 'Verified RDMA device:port: ' DEVICE_PORT
OUT="$HOME/science-copper-$(date +%Y%m%d-%H%M%S)"
printf '%s\n' "$OUT" > "$HOME/science-last-example"
python3.11 /opt/oke-hpc-control/science/run.py \
  --namespace "$(oke-hpc namespace)" --image "$SCIENCE_IMAGE" --nodes "$NODE_A" "$NODE_B" --sizes 1 2 \
  --apps copper --modes strong --ranks 2 --steps 100 --repeats 1 \
  --rdma-device "$DEVICE_PORT" --output "$OUT"
```

4. After reconnecting, `OUT=$(cat "$HOME/science-last-example")` restores the path. Read `cat "$OUT/runs.csv"`. Expect three passing rows; `report.html` is in the same folder. For the browser's run history, import the completed CSV with `sudo python3 /opt/oke-hpc-control/science/import_results.py "$OUT/runs.csv"`. To test OpenFOAM pass `--apps cavity` and a new output directory. Use five repeats and compare medians before choosing a transport. With four eligible workers, supply all four names and use `--sizes 1 2 4`.

## Plan and apply a primary RDMA resize

On the operator, inspect the connection and a proposed **total** before changing anything:

```bash
oke-hpc-api GET /api/v1/capacity
read -rp 'Desired total RDMA workers (0-64): ' TARGET
oke-hpc-api GET "/api/v1/capacity/readiness?target=$TARGET"
```

If connection is missing, use `oke-hpc-api PUT /api/v1/capacity/connection` with JSON fields `stack_id` and `confirmation` (the exact environment name). A blocked report requires the operator dynamic group to be able to `manage compute-capacity-reports in compartment id <node-pool-compartment-ocid>`. Terraform discovery permissions are separate. The stack's `capacity_management_policy` output gives the full required statements.

After a passing review, request a plan:

```bash
read -rp 'Type the environment name: ' HPC_ENV
oke-hpc-api POST /api/v1/jobs "$(jq -nc --arg e "$HPC_ENV" --argjson t "$TARGET" \
  '{action:"capacity_plan",target_node_count:$t,confirmation:$e}')"
```

Read the returned job with `oke-hpc-api GET /api/v1/jobs/JOB_ID` (replace `JOB_ID`). When it succeeds, run `oke-hpc-api GET /api/v1/capacity`, review the plan and copy **operation.operation_id**. To apply **only that plan**, submit:

```bash
read -rp 'Reviewed capacity operation ID: ' OP_ID
read -rp 'Type SCALE followed by the environment name: ' CONFIRM
oke-hpc-api POST /api/v1/jobs "$(jq -nc --arg id "$OP_ID" --arg c "$CONFIRM" \
  '{action:"capacity_apply",capacity_operation_id:$id,confirmation:$c}')"
```

Poll the returned job and capacity state. For a pending operation use the same jobs endpoint and `capacity_operation_id`: `capacity_discard` requires `DISCARD <environment>` **before** Apply; `capacity_resume` uses the environment name after submission; `capacity_close` requires `CLOSE <environment>` after reviewing a terminal failure. Choose only the action appropriate to the recorded phase.

After a partial Apply, the target can differ from the provisioned, registered or Ready counts. Run `oke-hpc-api GET /api/v1/capacity` and check those counts and OCI work requests before another action. If your 3 → 6 request stopped at five, acknowledge the terminal failed Apply, then plan the stable total (five or fewer) and review it before applying. [What to check at each phase](UI.md#change-the-number-of-rdma-workers). A pending phase can block an application update until reconciled.

<details>
<summary>Scale-down says a claim template is blocking the change, but there are no claims</summary>

List the cluster objects and their namespaces with `kubectl get resourceclaims,resourceclaimtemplates -A`. A template can be used to create future claims. Ask its owner to pause submissions, check for pending workloads and establish how to restore the template. The project's guard checks templates as well as allocated claims.

For a template **you own**, restore from your original manifest or save its last-applied configuration first. The following refuses to delete it if no usable saved configuration exists. Enter the namespace and name from the listing:

```bash
read -rp 'Namespace: ' NS
read -rp 'Idle claim template you own: ' TEMPLATE
BACKUP=$(mktemp "$HOME/claim-template-XXXXXX.yaml") &&
  kubectl -n "$NS" apply view-last-applied "resourceclaimtemplate/$TEMPLATE" -o yaml > "$BACKUP" &&
  test -s "$BACKUP" &&
  kubectl -n "$NS" apply --dry-run=server -f "$BACKUP" &&
  kubectl -n "$NS" delete resourceclaimtemplate "$TEMPLATE"
```

With a server-side-only template the last-applied annotation can be absent. Leave the template in place until its owner has the original manifest. Repeat readiness and review the scale plan. When capacity is ready again, restore the named template with `kubectl -n "$NS" apply -f "$BACKUP"` (or the owner's original manifest), then resume submissions.

</details>

## Diagnose and recover one worker from SSH

On the operator, run `kubectl get nodes -l oci-rdma=true` and `oke-hpc-api GET /api/v1/diagnostics/profiles`. For the selected worker, submit a fixed diagnostic and copy the returned job ID:

```bash
read -rp 'Exact worker node name: ' NODE
read -rp 'Environment name: ' HPC_ENV
oke-hpc-api POST /api/v1/diagnostics/runs "$(jq -nc --arg n "$NODE" --arg e "$HPC_ENV" \
  '{node_name:$n,profile:"dranet-readiness",confirmation:$e}')"
```

Read `oke-hpc-api GET /api/v1/jobs/JOB_ID`, replacing `JOB_ID` with that ID; retrieve the text report using the path in the result. To preview a restart, submit the following; for replacement, use `replacement_preview` as the action instead:

```bash
oke-hpc-api POST /api/v1/jobs "$(jq -nc --arg n "$NODE" --arg e "$HPC_ENV" \
  '{action:"recovery_restart_assess",node_name:$n,confirmation:$e}')"
```

Poll the new job, review its target and blockers, and use the **preview ID inside its result**, not the job ID. Only after review, POST to the same jobs endpoint with `action: recovery_run`, `recovery_preview_id` and `confirmation: RECOVER <environment>`; for replacement send `action: replacement_run`, `replacement_id` and `confirmation: REPLACE <environment>`. Wait for the operation and verify the new host result and pair test.

If a restart or replacement is interrupted, inspect the recorded state first. See [recoveries and the replacement timeline](UI.md#diagnose-recover-or-replace-one-worker) for the meaning of NOT_SENT and UNKNOWN.

## Keep batch controllers off RDMA workers

1. Check `kubectl get nodes -l oke-hpc-role=operations -o wide` for Ready management workers. The stack always provisions this pool; Kueue and MPI Operator are optional, separately installed controllers. Skip this task if neither is installed.
2. In an authorized operator shell, run `python3 /opt/oke-hpc-control/app/controller_placement.py --mode status`, then repeat with `--mode operations` to **preview**. Review the exact Deployments. When they can restart, run `python3 /opt/oke-hpc-control/app/controller_placement.py --mode operations --apply`.
3. Check **Benchmarks → Workers → Check controller placement**. Expect **Verified on operations VMs** (the management pool) for installed controllers. If Helm or GitOps owns a controller, set its Pod template's `nodeSelector` key `oke-hpc-role` to `operations` in that source as well. Leave RDMA workload selectors on the RDMA pool.

<details>
<summary>A running stack has no management pool</summary>

Get the full project and open its root on a machine with the OCI CLI, Python and PyYAML. Finish any pending scale/replacement first. Download the **existing** stack configuration and generate an overlay for that stack:

```bash
read -rp 'Existing owning stack OCID: ' STACK
oci resource-manager stack get-stack-tf-config --stack-id "$STACK" --file deployed-stack.zip &&
  python3 provisioning/overlay-operations-pool.py deployed-stack.zip stack-with-operations.zip --stack-id "$STACK"
```

In the same stack upload `stack-with-operations.zip`. Keep the pinned images, placement, counts and bootstrap generation unchanged. Review Plan: adding the management pool or recording its image pin should preserve the existing operator, RDMA pool and cluster. Stop on unrelated replacement. Apply the reviewed change before moving controllers. If the placement status is `Unknown`, check controller read access; [the complete controller reader manifest](benchmark-controller-reader.yaml) is the complete optional namespace-scoped RBAC example. Replace its group placeholder with the existing operator group OCID before applying only in the controller namespaces that exist.
</details>

## Collect private metrics

On the operator create a separate read-only metrics token. This command refuses to overwrite one already present:

```bash
sudo python3.11 - <<'PY'
import os, pwd, secrets
path = '/etc/oke-hpc-control/metrics.token'
with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as f:
    f.write(secrets.token_urlsafe(32) + '\n')
    user = pwd.getpwnam('opc')
    os.fchown(f.fileno(), user.pw_uid, user.pw_gid)
PY
```

Transfer the token through your approved secret channel to a file readable by Prometheus. With an SSH tunnel running **on the scraper host** from port 18000 to operator port 8000, this minimal `prometheus.yml` scrapes the private endpoint:

```yaml
global:
  scrape_interval: 60s
scrape_configs:
  - job_name: oke-hpc
    metrics_path: /metrics
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/oke-hpc-metrics.token
    static_configs:
      - targets: ["127.0.0.1:18000"]
```

Check `up{job="oke-hpc"}` and snapshot timestamps before interpreting free slots or pair performance.

## Update or replace the operator

### Upgrade a v2.10.0 deployment

The v2.10.0 operator installs the RDMA application in `/opt/oke-rdma-control`. Its bootstrap predates the `oke-hpc` CLI and the installed project workspace. Updating the Git checkout or uploading a new ORM archive leaves that installation in place. To install the complete workspace on an existing cluster, plan an operator VM replacement during a maintenance window.

1. Let active jobs finish and resolve pending scaling, recovery or replacement operations. Record the current stack variables, outputs and worker image IDs. Export any reports you need and make a protected backup **outside the operator VM** of its boot volume or application configuration and state. On v2.10.0 those directories are `/etc/oke-rdma-control` and `/var/lib/oke-rdma-control`. Include local workload files you need to retain. A replacement operator starts with a new local workspace and history.
2. [Build the v2.19.0 main ORM archive](../README.md#3-build-the-resource-manager-zip). Edit the **same Resource Manager stack** and upload that archive. Keep the existing environment name (`oke-rdma` was the default), workload namespace (`rdma-workloads` on v2.10.0), Kubernetes version, network ranges, IAM settings and placement. Set the first workload pool to **RDMA** for an existing RDMA pool and enter its deployed shape, image OCID, AD and worker count. The new-stack defaults describe a standard CPU pool.
3. Review the separate management pool, its shape and worker count. v2.19.0 provisions this pool for cluster services. Select an approved Oracle Linux 9 operator image and at least 100 GiB of operator boot storage for image builds. Increase **Operator bootstrap generation** to request the operator replacement. Leave **Shared file storage** disabled unless you also intend to configure an export.
4. Run **Plan**. Check the management pool, operator replacement, operator payload and IAM changes. Inspect every proposed deletion or replacement. If the cluster, a Compute Cluster or a workload pool would be replaced unexpectedly, keep the running stack and reconcile the saved variables before applying. Apply only the plan you reviewed.
5. Once Apply succeeds, use the new operator IP to create [Bastion sessions](#connect-to-the-private-operator). Update any dynamic-group rule tied to the old instance OCID. On the new operator, run the checks below. For restricted Kubernetes access, have a cluster administrator apply the new [RBAC manifest](#grant-the-operator-restricted-access). Re-enter deployment-specific application settings as needed, then verify worker inventory and run a single test before scheduling a comparison.

```bash
sudo cloud-init status --wait --long
oke-hpc check
oke-hpc namespace
kubectl get nodes -L hpc.oke.dev/pool
curl -fsS http://127.0.0.1:8000/health/ready
```

### Maintain a v2.19.0 operator

Changes to pool size or File Storage belong in the stack that owns those resources. Keep the operator bootstrap generation unchanged for a storage-only edit. Check the [claim and workload mount](UI.md#configure-file-storage-in-resource-manager) after Apply. Application-only and CLI-only update archives patch the named components on compatible installations. They do not provision a complete operator workspace.

## Stop workloads or remove the environment

To **pause compute**, stop application controllers, release their claims, then use [the reviewed resize procedure](#plan-and-apply-a-primary-rdma-resize) with total `0`. The OKE cluster, management pool, operator and storage remain. To **remove Dranet only**, use **Maintenance → Preview RDMA reset**, review the affected resources and confirm only after all workloads are stopped. To **remove the deployment permanently**, back up data and results, verify the owning Resource Manager stack's OCID, compartment and resources, then choose **Destroy** in that stack. Closing the browser or Bastion session leaves OCI resources running.

## If a step stops

Set `WORK_NS=$(oke-hpc namespace)` before running the workload commands below. For registry errors start with [If a worker cannot pull its image](#if-a-worker-cannot-pull-its-image).

| If you see | Check next |
| --- | --- |
| `A project compartment and region must be configured` during publish | Use [Publish to an existing repository](#publish-to-an-existing-repository). It shows the namespace command and full OCIR path; you can use the image you already built. |
| `FailedToRetrieveImagePullSecret` or `ImagePullBackOff` | Run `kubectl -n oke-rdma-diagnostics get events --sort-by=.metadata.creationTimestamp` (use the namespace from `oke-hpc namespace` for workload pods). Missing secret: check its name and namespace. `unauthorized`: check host, username/domain, token and repository read permission. `manifest unknown`: check the pushed digest. |
| Host report has `facts: {}` and lists several failures | Inventory did not complete. Read the diagnostic pod's events and report first. If facts are present, check the **selected** physical interface, carrier, parent IPv4 and MTU 4220. Other ports may be down. |
| Pod pending or no free workers | Run `kubectl get resourceclaims -A` and `kubectl -n "$WORK_NS" get pods -o wide`. Find the claim's consumer; stop only your own completed workload before releasing its claim. |
| `no space left on device` during a build | Run `oke-hpc status`, `oke-hpc check tools` (or `science` / `inference`), and `sudo podman system df -v`. Check the layer store and `/var/tmp` before retrying. An SSH timeout does not cancel a managed build. |
| Node ports 2222 time out during MPI startup | Open the trial diagnostics. Match source/destination pod and worker to `kubectl -n "$WORK_NS" get pods -o wide`. Check peer readiness and the pod-subnet rules/NetworkPolicies for that pair. Retry a short run with the same workers after correcting the cause. |
| Two active mlx5 links or only the management port is active | Compare the **selected fabric PF** on both workers; do not select the first active link. Run `rdma link show`, `ip -br address show dev INTERFACE` and `ls /sys/class/net/INTERFACE/device/infiniband` on the worker if break-glass worker SSH was enabled, or use the full support bundle from the operator without worker SSH. Match its RDMA device and port on both workers. |
| Application update reports a pending capacity operation | Read `oke-hpc-api GET /api/v1/capacity`, including its operation and live counts, then [resume or reconcile the recorded operation](#plan-and-apply-a-primary-rdma-resize). |
