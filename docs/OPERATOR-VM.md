# Use the Control Center from the operator VM

[Documentation index](README.md) · [RDMA worker images](CUSTOM-IMAGES.md) · [Operator access](ACCESS.md) · [Restricted permissions](IAM.md) · [Workload images and pull secrets](IMAGE-PULL-SECRET.md) · [Shared storage](FILE-STORAGE.md)

A v2.19.0 operator installs the project in `/opt/oke-hpc-control/project` with `oke-hpc`, `oke-hpc-api`, `kubectl`, Podman and tmux. Run the shell examples as `opc` in Bash after bootstrap completes. Steps that run on your workstation, Cloud Shell, an Arm builder or as a cluster administrator are marked.

Start with [deployment](../README.md) for a new stack or [the v2.10.0 upgrade procedure](#upgrade-a-v2100-deployment) for an existing operator.

| Task | Follow these sections, in order |
| --- | --- |
| First CPU inference result on a standard pool | [Connect](ACCESS.md#connect-to-the-private-operator) → [check workers](#check-the-workspace-and-workers) → [prepare the inference image and pull secret](IMAGE-PULL-SECRET.md#prepare-images-and-pull-secrets) → [submit inference](#measure-inference). |
| First RDMA result | [Connect](ACCESS.md#connect-to-the-private-operator) → [check workers](#check-the-workspace-and-workers) → [prepare the tools image](IMAGE-PULL-SECRET.md#prepare-images-and-pull-secrets) → [save the fabric settings](#save-the-rdma-workload-settings) and [validate the pair](#check-hosts-enable-dranet-and-test-the-pair). |
| Compare applications or CPU pools | [Inference](#measure-inference), [compare pools at the same time](#compare-pools-at-the-same-time), or [measure copper and cavity](#measure-copper-and-cavity); then [retrieve the results](#retrieve-a-run-after-disconnecting). |
| Operate an existing cluster | [Scale](#plan-and-apply-a-primary-rdma-resize), [diagnose or replace](#diagnose-and-recover-one-worker-from-ssh), [update](#update-or-replace-the-operator) or [stop](#stop-workloads-or-remove-the-environment). |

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

A new VM can say **not built** for all image profiles: recipes are installed, images are built on demand. To work across reconnects, run `oke-hpc session`, then set your variables inside tmux. Detach with **Ctrl-b, d**; reconnect to the same VM and run `oke-hpc session` again. For a missing service or HTTP 503, run `oke-hpc-doctor` and follow the [bootstrap checks](ACCESS.md#if-the-ui-service-never-appears). Use the installed `oke-hpc-api` command in a fresh shell; there's no `api` function to define.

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

1. If you used the sample, release its claim first. Reuse a published **science image** digest, or run `oke-hpc check science` and `oke-hpc build science`. When `oke-hpc status science` says **built**, log in and publish as in [image preparation](IMAGE-PULL-SECRET.md#prepare-images-and-pull-secrets), using `oke-hpc publish science`. Keep the new digest.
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
5. Once Apply succeeds, use the new operator IP to create [Bastion sessions](ACCESS.md#connect-to-the-private-operator). Update any dynamic-group rule tied to the old instance OCID. On the new operator, run the checks below. For restricted Kubernetes access, have a cluster administrator apply the new [RBAC manifest](IAM.md#grant-the-operator-restricted-access). Re-enter deployment-specific application settings as needed, then verify worker inventory and run a single test before scheduling a comparison.

```bash
sudo cloud-init status --wait --long
oke-hpc check
oke-hpc namespace
kubectl get nodes -L hpc.oke.dev/pool
curl -fsS http://127.0.0.1:8000/health/ready
```

### Maintain a v2.19.0 operator

Changes to pool size or File Storage belong in the stack that owns those resources. Keep the operator bootstrap generation unchanged for a storage-only edit. Check the [claim and workload mount](FILE-STORAGE.md#configure-file-storage-in-resource-manager) after Apply. Application-only and CLI-only update archives patch the named components on compatible installations. They do not provision a complete operator workspace.

## Stop workloads or remove the environment

To **pause compute**, stop application controllers, release their claims, then use [the reviewed resize procedure](#plan-and-apply-a-primary-rdma-resize) with total `0`. The OKE cluster, management pool, operator and storage remain. To **remove Dranet only**, use **Maintenance → Preview RDMA reset**, review the affected resources and confirm only after all workloads are stopped. To **remove the deployment permanently**, back up data and results, verify the owning Resource Manager stack's OCID, compartment and resources, then choose **Destroy** in that stack. Closing the browser or Bastion session leaves OCI resources running.

## If a step stops

Set `WORK_NS=$(oke-hpc namespace)` before running the workload commands below. For registry errors start with [If a worker cannot pull its image](IMAGE-PULL-SECRET.md#if-a-worker-cannot-pull-its-image).

| If you see | Check next |
| --- | --- |
| `A project compartment and region must be configured` during publish | Use [Publish to an existing repository](IMAGE-PULL-SECRET.md#publish-to-an-existing-repository). It shows the namespace command and full OCIR path; you can use the image you already built. |
| `FailedToRetrieveImagePullSecret` or `ImagePullBackOff` | Run `kubectl -n oke-rdma-diagnostics get events --sort-by=.metadata.creationTimestamp` (use the namespace from `oke-hpc namespace` for workload pods). Missing secret: check its name and namespace. `unauthorized`: check host, username/domain, token and repository read permission. `manifest unknown`: check the pushed digest. |
| Host report has `facts: {}` and lists several failures | Inventory did not complete. Read the diagnostic pod's events and report first. If facts are present, check the **selected** physical interface, carrier, parent IPv4 and MTU 4220. Other ports may be down. |
| Pod pending or no free workers | Run `kubectl get resourceclaims -A` and `kubectl -n "$WORK_NS" get pods -o wide`. Find the claim's consumer; stop only your own completed workload before releasing its claim. |
| `no space left on device` during a build | Run `oke-hpc status`, `oke-hpc check tools` (or `science` / `inference`), and `sudo podman system df -v`. Check the layer store and `/var/tmp` before retrying. An SSH timeout does not cancel a managed build. |
| Node ports 2222 time out during MPI startup | Open the trial diagnostics. Match source/destination pod and worker to `kubectl -n "$WORK_NS" get pods -o wide`. Check peer readiness and the pod-subnet rules/NetworkPolicies for that pair. Retry a short run with the same workers after correcting the cause. |
| Two active mlx5 links or only the management port is active | Compare the **selected fabric PF** on both workers; do not select the first active link. Run `rdma link show`, `ip -br address show dev INTERFACE` and `ls /sys/class/net/INTERFACE/device/infiniband` on the worker if break-glass worker SSH was enabled, or use the full support bundle from the operator without worker SSH. Match its RDMA device and port on both workers. |
| Application update reports a pending capacity operation | Read `oke-hpc-api GET /api/v1/capacity`, including its operation and live counts, then [resume or reconcile the recorded operation](#plan-and-apply-a-primary-rdma-resize). |
