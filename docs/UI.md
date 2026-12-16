# Use the Control Center in your browser

[Documentation index](README.md) · [RDMA worker images](CUSTOM-IMAGES.md) · [Operator access](ACCESS.md) · [Restricted permissions](IAM.md) · [Workload images and pull secrets](IMAGE-PULL-SECRET.md) · [Shared storage](FILE-STORAGE.md)

After [deploying the stack](../README.md), sign in and open **Benchmarks**. Choose CPU inference, OpenFOAM or LAMMPS, then choose a test. The form shows the pools and workers eligible for that test. Select the workload again to collapse its settings. Open **Results → Run history** to follow a run or download its report.

| Your pool | First result | Where to start |
| --- | --- | --- |
| Non-RDMA, one ready worker | Generate 32 tokens with a CPU model | Sign in, prepare the inference image, then [run one inference request](#run-one-inference-request). |
| RDMA, two ready workers | Bandwidth, latency and cleanup on one worker pair | Sign in, prepare the tools image and [validate the fabric](#validate-two-rdma-workers). |
| Several pools | Compare the same request across CPU shapes | Run one request first on each architecture, then [compare the pools together](#compare-cpu-pools). |

**Already running?** Go to [science benchmarks](#run-lammps-or-openfoam), [benchmark reports](#read-your-own-benchmark-reports), [scaling](#change-the-number-of-rdma-workers), [worker recovery](#diagnose-recover-or-replace-one-worker), [monitoring](#monitor-health-and-alerts) or [troubleshooting](#if-a-step-stops).

## Open the workspace

1. Use the [workstation and Bastion steps](ACCESS.md#connect-to-the-private-operator) to open the operator shell and start the browser tunnel. On the operator, `curl -fsS http://127.0.0.1:8000/health/ready` must succeed. On the workstation leave the forwarding session open and visit **http://127.0.0.1:18000**.
2. In the operator shell run `sudo cat /etc/oke-hpc-control/admin.token`. Paste the token into the browser's sign-in field and select **Open workspace**. Check the environment name. When prompted to confirm a change, type the displayed name or phrase exactly.
3. Open **Workers & scaling** to find the named pool and worker(s) you intend to use. If a newly created worker is absent, check its OKE **Node pool → Work requests** first. The management pool hosts controllers; leave those workers out of benchmarks.

## Prepare the image for this test

On a new deployment, [build the image, publish it and create the pull secret](IMAGE-PULL-SECRET.md#prepare-images-and-pull-secrets) on the operator: pick `tools` for fabric checks, `science` for simulations or the inference image for your worker CPU. The default OCIR repository is `hpc-benchmarks`. If the publisher reports a missing compartment or region, follow [Publish to an existing repository](IMAGE-PULL-SECRET.md#publish-to-an-existing-repository). Return here with the full image reference ending in `@sha256:…` and the secret **name** `ocir-pull`. You can reuse a suitable published digest and a working secret with read access to that repository. New deployments use `hpc-workloads` for all benchmarks; an existing cluster can keep `rdma-workloads`. If the pull fails, [check the exact image and pull secret](IMAGE-PULL-SECRET.md#if-a-worker-cannot-pull-its-image) before starting one new trial. Only clusters with RDMA need the host diagnostics namespace.

## Check worker storage for large model images

The main stack and the standalone standard-pool stack grow the Oracle Linux boot filesystem before a new standard worker joins OKE. The worker boot volume defaults to 100 GiB. The root filesystem also shares that disk with boot partitions and, on LVM images, other logical volumes. Budget for uncached runtime and model image layers during unpack, a local copy of each staged shard, concurrent pods, and kubelet's eviction reserve. A model PVC can supply the shards. The current staging path still uses worker disk. Size each worker for the largest combination of images and pods you plan to run there.

For an existing worker, inspect the **worker** over SSH or its console. Run these read-only checks there:

```bash
lsblk -o NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT
df -hT /var/lib/containers/storage /var/lib/kubelet
df -i /var/lib/containers/storage /var/lib/kubelet
```

If an idle Oracle Linux worker has a larger boot volume than its root partition can use, run `sudo /usr/libexec/oci-growfs -y` on that worker, then repeat the checks. If the failed pull filled the disk or growfs reports an error, investigate the layout before retrying. A separate filesystem for CRI-O or kubelet must have space of its own. Existing workers can also be cycled through the updated node pool during a planned maintenance window. A pool metadata update takes effect on newly created nodes.

The benchmark worker selector marks a worker unavailable when Kubernetes reports `DiskPressure=True`. After repair, use `kubectl wait --for=condition=DiskPressure=False node/<worker> --timeout=10m` on the operator. A clear condition describes current pressure. Check headroom for a first pull separately. On newly provisioned standard workers, cloud-init logs the root filesystem check in `/var/log/cloud-init-output.log`.

## Run one inference request

1. Go to **Benchmarks**. Choose **Test CPU inference → Scale independent model replicas**, then a workload pool. Choose **one worker**, set the inference image digest for that architecture, and set **8 threads**, **32 output tokens** and **1 repeat**. The form displays **GGML** as the runtime. On supported Intel workers, **Optional Intel replica runtime** also allows reproducing earlier oneMKL replica runs. Use an idle worker with enough physical cores; if the chosen pool is RDMA, first complete its host and device checks below.
2. Choose **Review inference experiment**. Check the worker, model image, core count, output length and number of trials. Choose **Start inference**, enter the environment name, and open **Run history**. Loading and warming the model happen before the timed request; follow the run's progress there.
3. Open the completed run. Look for a passing sample, **time to first token** and **decode tokens/s**. First-token latency measures the wait before text starts; decode rate measures generation after that. Download the HTML or CSV before changing the configuration.
4. For a comparison, try **16 threads, 128 tokens, 5 repeats** on workers with enough physical cores. For throughput, run independent replicas across the workers you select (three is valid). For one request split across workers, choose the sharding experiment on **two or four** workers of the same pool. A Non-RDMA pool uses TCP; a qualified RDMA pool can run both TCP and RDMA. For the tuned GGML/oneMKL comparison use a qualified Intel worker and the tuned inference image.

See [Compare CPU pools](#compare-cpu-pools) for cross-pool results, recovery, and runtime-only images.

## Compare baseline and optimized CPU inference

From **Benchmarks → Test CPU inference**, choose **Compare baseline and optimized** in the **Test** menu. Select individual pools or use **Select all eligible pools** to include every supported CPU. Each selected pool shows its worker and image settings. For one pool, the **Compare baseline and optimized on this pool** shortcut starts with its worker selected. Both routes use the same [settings, review, and CSV export](#compare-cpu-pools).

| CPU | Baseline | Default optimized runtime |
| --- | --- | --- |
| AMD E6 and E6.Ax | GGML | AMD ZenDNN |
| Ampere A4 | GGML | Ampere llama.cpp |
| Supported Intel bare metal | GGML | Intel OpenVINO. Choose Intel oneMKL for a oneMKL comparison. |

Each repeat measures both engines on the same worker. Expand **Runtime image → Prepare this image** in that pool’s row for the matching build instructions. A pool with no eligible worker or configured runtime shows its reason in the pool list. Direct Intel oneDNN and Ampere PyTorch use their own experiments and CSVs.

<a id="compare-cpu-pools-together"></a>

## Compare CPU pools

Open **Benchmarks → Test CPU inference**. Choose **Compare baseline and optimized** for a paired test on one or more pools, or **Compare GGML across pools** for a common baseline on at least two pools. Select one idle worker from each participating pool. The initial paired profile uses Qwen2.5-7B-Instruct Q8_0, one worker per pool, 16 physical cores on one NUMA node, 415 input tokens, 128 output tokens and three rounds. Five rounds are available. Each pool runs the two engines in alternating order. Setup shows the model, runtime digests, worker and disk estimate before launch. The operator recalls the previous image for the same architecture, runtime, quantization and storage mode on this cluster.

GGML end-to-end throughput counts generated tokens over the whole request. Prefill measures prompt processing, decode measures subsequent token generation, and first-token latency measures the delay until output begins. Vendor gains use the matched GGML control. The UI requires matching workload metadata for a cross-pool baseline ranking. A minimum–maximum range describes the passing repeats. A pinned OpenVINO CPU image alone does not establish direct oneDNN execution.

### Choose pools and runtimes

Choose the comparison to run and a supported worker from each pool.

| Comparison | What it measures | Images to enter |
| --- | --- | --- |
| GGML + vendor (vendor-specific precision) | Within-pool comparisons with the model weights each image already contains | E6 and E6.Ax use the instrumented GGML + ZenDNN Q8_0 image. A4 uses the Arm GGML Q4_K_M image. For Intel OpenVINO, enter the project x86 GGML Q4_K_M image. The operator selects the pinned Ampere and OpenVINO servers automatically. Intel oneMKL uses its dual-engine project image. |
| GGML + vendor (Q8_0 on every pool) | Within-pool comparisons and absolute rates across processors using identical weights | Supply the same Q8_0 model profile in each architecture's project image. The AMD image above already contains it. Intel OpenVINO and Ampere reuse their pinned server images with weights from the selected project images. |
| GGML only | Simultaneous requests on equally configured GGML servers | Select the GGML image for each worker's architecture. The results show how many timed rounds overlapped across all pools. |

1. Choose **Select all eligible pools** or select pools individually. Checking an Intel pool in a vendor comparison reveals **Runtime for selected Intel pools**. It defaults to **Intel OpenVINO**. Select **Intel oneMKL** to benchmark the BLAS-backed engine. Each pool shows the runtimes it will use. Enter one project image digest per pool, then choose physical cores, generated tokens and repeats. Entering a ZenDNN digest also fills empty ZenDNN fields. Each vendor repeat runs GGML and the vendor engine on the same worker, alternating which starts first across repeats.
2. Select **Review comparison** and check the worker, engines, model profile and digests. Enter your environment name and select **Run together**. Each vendor trial starts and warms a fresh server. Pools can progress concurrently. Capture startup and evidence failures under **Worker details**.
   The results table shows vendor-runtime medians across pools, with the quantization and number of passing samples on each row. Use matching quantizations for a direct throughput comparison. The Intel OpenVINO row measures the digest-pinned image with the CPU device selected and tracing disabled. Its CSV records oneDNN dense execution as unconfirmed.
3. Open **Run history**, select the comparison and choose **Download CSV**. Compare median prefill, decode, first-token latency and end-to-end output throughput. Positive percentages indicate faster throughput or shorter first-token latency. A percentage appears only after all repeats on both engines pass for that worker. The CSV includes raw trials, digests, quantization, CPU IDs and backend evidence. Measurements stay on the operator until you export them.

In image-backed mode each A4 trial starts a `weights` init container from the Arm baseline image. It copies the selected model shards to a disk-backed volume and verifies their SHA-256 checksums before the server and measurement client start. In **Worker details**, `weights.log` lists the verified shards when available after a failure. The A4 measurement covers the pinned Ampere llama.cpp distribution, including differences in its llama.cpp revision. E6 checks that ZenDNN performed Q8_0 prefill in the measured prompt. The Intel oneMKL option checks for oneMKL GEMM calls during the measured request. The OpenVINO option measures the pinned image with tracing disabled. Use common Q8_0 images for comparisons of absolute rates across these vendor builds.

For a common Q8_0 comparison, [prepare the matching images](IMAGE-PULL-SECRET.md#prepare-q8_0-images-on-the-operator), then select their digests below.

### Use existing images

Choose **Weights in image**. Enter immutable image digests for the selected architecture and weight format. The A4 and OpenVINO engines use their pinned vendor images with the project client. ZenDNN needs the dual-engine AMD image. Review disk estimates, confirm the environment, then start. The operator stores progress, results and exports privately.

To use shared weights, follow [File Storage setup and model staging](FILE-STORAGE.md), then return here to review the comparison.

### Recover and export

Open **Run progress** for the pool, current operation and elapsed stage time. **Stop after current trial** preserves completed trials. When a run is partial, cancelled, interrupted or failed, resolve the reported issue and choose **Retry failed or unfinished pools**. A retry uses the saved configuration, verifies identity and schedules missing measurements. Passed samples retain their attempt IDs. Simultaneous GGML overlap is reported only within one attempt. A different worker, model, image or changed recipe requires a fresh comparison.

### Optional runtime experiments

Choose **Benchmarks → Test CPU inference → Optional vendor experiments**. The option appears when a compatible worker is available. These tests have independent CSVs and timing boundaries. For Intel direct oneDNN, build the supplied runtime on an x86 operator with `bash workloads/onednn/build.sh "$REPO"`. Paste its digest and select an Intel worker. Supply a bundled Q8_0 model image or a seeded claim. The experiment checks direct oneDNN during prefill and uses the matched repacking-disabled GGML control. For Ampere PyTorch, select an A4 worker and available memory. The pinned AIO image downloads the native checkpoint, validates the model, and runs three FP32 pairs. The worker needs outbound HTTPS to PyPI and Hugging Face. Its timed request runs in process and does not share the GGUF ranking.



## Validate two RDMA workers

1. Open **Setup & validation → Set the workload configuration**. Enter the tools image digest and the secret **name** `ocir-pull`. For the reference `BM.Optimized3.36` profile, the RDMA interface is `ens800f0np0`, MTU `4220` and traffic class `41`. Use your planned child IPv4 range (default `10.208.0.0/12`); it must be separate from the VCN, pod, service and parent fabric networks. Click **Save configuration**.
2. Select **Check selected hosts** and confirm the environment name. Wait for the job in **Operations**. Each worker should have host inventory with an active RDMA interface, carrier, a parent IPv4 and shared RDMA mode. If a worker fails, open **Diagnose / recover this worker** to view its report before changing anything. Host results are reused for up to 24 hours and refreshed after a reboot.
3. In admin mode select **Install or verify Dranet**. Dranet publishes the worker interfaces as devices Kubernetes can allocate. Wait for the driver to be ready and at least **two free devices on different workers**. In restricted mode, use the administrator procedure below.
4. Choose **Quick pair check**, leave both endpoints on **Automatic**, and select **Run RDMA validation**. Open the job in **Operations**. A passing result includes bandwidth in **Gbit/s**, latency in **microseconds**, and cleanup of temporary pods and claims. If your browser disconnects, reopen Operations to find the job before starting another.

For restricted Kubernetes access, have a cluster administrator [install the driver from the reviewed settings](OPERATOR-VM.md#check-hosts-enable-dranet-and-test-the-pair), then return here for the pair check.

<details>
<summary>Choose a more detailed fabric test</summary>

In **Measure cross-node RDMA**, keep the same two free workers for a **Message-size sweep** or **Latency under concurrent RDMA traffic**. Choose **NUMA local versus remote placement** to compare CPU and memory placement near and far from the NIC on the same hardware; leave the BIOS settings as they are. Choose **MPI collectives** to time communication between ranks. For a larger cluster, **All free worker pairs** shows which direction and worker pair contributed each result. Blank cells mean that pair wasn't tested.
</details>

## Run an RDMA sample Pod

If all you need is a benchmark, skip this sample and keep both slots free. To try your own first Pod, choose **Download workload YAML** in Setup & validation. Inspect the generated image, namespace and claim. Follow [apply the sample and release its device](OPERATOR-VM.md#run-the-sample-pod-and-release-its-device) from the operator; it exports the same complete YAML locally, so you do not need to transfer the browser download.

## Run LAMMPS or OpenFOAM

**Example: compare RDMA and TCP with two workers.**

1. If you created the sample Pod, release it and its claim. If you already have a **science** image digest, use it. Otherwise use the [image preparation steps](IMAGE-PULL-SECRET.md#prepare-images-and-pull-secrets): `oke-hpc check science`, then `oke-hpc build science`. Wait for `oke-hpc status science` to say **built**. Publish with `oke-hpc publish science` using your registry login and keep the resulting digest. You can use the same private repository and pull secret.
2. In **Benchmarks**, choose **Test LAMMPS** or **Test OpenFOAM**, then **Does RDMA help this workload?**. Choose a pool with at least two RDMA-ready workers. Expand **Science image**, paste the digest and choose **Save image**. Both simulations use the saved image. Choose **Quick check**. To run both simulations together, use **Advanced settings → Simulation**.
3. Select two eligible workers and set the worker count to `2`. Choose **Review experiment**, check the workers and trial count, then **Start experiment** with the environment name. In **Run history**, open the run and download the HTML or CSV. A quick check should have passing times for both transports.
4. For a comparison, select **Performance comparison** and use the median of repeated trials. Divide the TCP time by the RDMA time at the **same worker count**. A ratio above one means the RDMA run took less time. To measure scaling, choose the fixed-problem or growing-problem experiment, select four free workers in order, and use worker counts `1, 2, 4`. **Strong** keeps the total problem fixed; **weak** keeps the problem per worker fixed.

**Standard CPU pools:** choose a local or scaling test, then select the standard pool and its native science digest. Use the same case, ranks per worker and number of repeats when comparing different pools. In **Compare two experiments**, choose a completed baseline and candidate; a ratio above 1 favours the candidate. Use comparable application versions when the image digests differ between architectures.

### Run the same science test on multiple pools

Choose **Test OpenFOAM** or **Test LAMMPS**, select the test, then choose **Compare pools (two or more)**. Select eligible pools and supply a science image for each selected architecture. Review the workers, paths, case sizes and trial counts before starting. Pools run sequentially. The combined CSV records each trial’s pool, shape, case scale and transport. Reopen a partial run to retry unfinished trials.

For weak scaling the one-worker local run uses the original mesh or atom count. With two workers the total case size doubles on both TCP and RDMA. For strong scaling the total case size stays fixed.

## Read your own benchmark reports

Benchmark CSV downloads include the test, shape, UTC run creation time and a short run ID. Multi-pool filenames include the pool count and up to two distinct shape names. The remaining shape count appears as `+Nmore`. Reopening a saved run uses the same export name. Imported runs use the import timestamp and show `shape-unknown` when the source has no recorded shape.


| What you want to learn | First test | What counts as success |
| --- | --- | --- |
| Is the fabric working? | Quick RDMA pair check on two different, idle RDMA workers. | Results identify both workers, show measured bandwidth and latency, and report test claim cleanup. |
| Will a simulation finish sooner? | LAMMPS copper or OpenFOAM cavity, fixed case, one local worker and two workers on both TCP and RDMA. | The same solver and case finish on each path. Compare median solver time in seconds; lower is better. |
| Can the cluster answer more inference requests? | Independent replicas: one model copy and one simultaneous request per worker. | Compare **aggregate** output tokens/s at the same prompt length, output length and thread count. One user need not see a faster answer. |
| Can one user get an answer sooner? | One model shared across workers: local baseline, then the same worker set on TCP and RDMA where supported. | Compare **time to first token** for streaming and **time to full answer** for completion. These can favour different worker counts. |

For a non-RDMA pool, use local or supported TCP tests. Compare x86 and Arm only with an image built for each architecture and the same model, quantization, input, output length and thread policy. Record the backend used on each CPU. Intel oneMKL results from an x86 pool aren't an Arm baseline.

1. Start with a short run on one worker. Confirm the image pulls and the application produces a measurement. Then run a short pair test before starting a long sweep.
2. Record the **exact worker names**, image digest and settings. For a transport comparison keep those workers fixed. For strong scaling keep the case fixed as you add workers; for weak scaling increase the case size with the number of workers. Keep the pool stable while tests run.
3. For a comparison run five repeats per configuration when practical. Download the report for each run, keep failed rows with their diagnostics, and calculate medians per configuration. A failed run has no measured rate; don't count it as zero. If a browser connection drops, check the original operation before submitting another job.
4. Use a meaningful baseline. For the same simulation, percent less time is `100 × (1 − test seconds / baseline seconds)`. For output rate, percent higher is `100 × (test tokens/s / baseline tokens/s − 1)`. Label the baseline, worker count and unit when you share a result.

## Change the number of RDMA workers

1. In **Workers & scaling → Stack connection**, verify the OCID of the Resource Manager stack that owns this pool. An OCID is the resource identifier on the stack's details page. If scaling is not configured, set **Owning Resource Manager stack OCID** in that stack's variables and review the generated scaling policies with the stack owner. Existing grants can be reused.
2. Enter the desired **total** (for example, enter `4` to grow from two to four). Choose **Check capacity and scaling prerequisites**. For scale-up, the operator asks OCI for the worker shape's availability in the node pool's compartment and availability domain. A returned count is a point-in-time estimate; OCI can omit it or later run out of suitable hosts. For scale-down, pause the controllers creating application pods, preserve needed local data, stop their workloads and release their claims and claim templates. Inspect `kubectl get resourceclaims,resourceclaimtemplates -A`; do not bulk-delete someone else's reservations. If the only blocker is a template, use the [save and restore procedure](OPERATOR-VM.md#plan-and-apply-a-primary-rdma-resize).
3. Select **Generate scale plan**. This updates the stack's target variable; Apply changes the infrastructure. Review the exact plan: only the RDMA pool size should change. If the plan changes an image, a policy, the operator or a network, stop. On the operator the read-only command `sudo /opt/oke-hpc-control/venv/bin/python /opt/oke-hpc-control/project/provisioning/explain-capacity-plan.py --recorded` shows the fields that blocked the plan.
4. Select **Review and apply plan**, type the displayed confirmation, then wait for registration and RDMA verification. To test a new worker, open **Setup & validation → Quick pair check**, select it and a second free worker, then **Run RDMA validation**. Look for passing bandwidth, latency and cleanup. OKE chooses which workers leave on scale-down. Target `0` stops RDMA capacity; the operator and management pool stay up.

**If the change stops:** Before Apply, use **Discard target** for a plan you will not apply. After submission, **Resume recorded operation** checks the same job. If OCI reports a terminal failed/canceled Apply, inspect the OCI job and work request, then use **Acknowledge failed apply**. Compare requested, provisioned, registered and Ready counts. For example, if a 3 → 6 request stops at five, do not assume nothing changed: once the survivors are stable and the pool is idle, set the target to five (or fewer), **Check capacity and scaling prerequisites → Generate reconciliation plan**, review and apply. Acknowledging alone does not undo the two new workers. Keep the operation journal and avoid simultaneous resizes from the Console.

**Which pool?** The UI changes only its configured primary RDMA pool. For other pools edit the worker count in the existing Resource Manager stack, then [review its plan and capacity](../README.md#4-create-the-stack-and-review-the-plan). In Resource Manager the worker-count field can be labelled **RDMA workers**. If the underlying `node_count` variable is absent, the stack can be using its default; trust the reviewed pool target and OCI membership, not a missing variable by itself.

## Diagnose, recover or replace one worker

1. Open its **Details** in **Workers & scaling**, or **Diagnose / recover this worker** in **Setup & validation**. Run the full support bundle. Empty `facts` means collection failed: check the diagnostic pod's events, secret and image digest before treating the worker as defective.
2. For a collected report, check the selected physical interface, carrier, MTU 4220, parent IPv4, and Oracle Cloud Agent status. A healthy management interface or an unused port being down tells you little about the selected RDMA link. Don't invent a parent address. Save the report with the node name, instance identity and time.
3. For an agent problem, **Assess recovery** or **Preview Oracle Cloud Agent restart**. Review the exact worker and blockers. Stop the identified workloads and release claims first. In live admin mode, `RECOVER <environment>` restarts the fixed agent once and checks readiness. If interrupted, inspect the attempt; **Finish recorded recovery** releases recorded protections without replaying the restart. A manually finished node stays cordoned for health review.
4. If the problem persists, compare image, placement and link state with a healthy peer before **Preview worker replacement**. Replacement requires an idle target, cleared claim/template blockers, a free peer for verification, and pool-scoped `manage cluster-node-pools` limited to `request.operation = 'DeleteNode'` plus compartment-scoped `read cluster-work-requests` and the existing capacity IAM. Review the identity and impact, then type `REPLACE <environment>`. The desired count stays the same. Resume an interrupted operation to inspect its work request; don't submit another deletion. Success includes a new worker identity, device publication and a passing pair test. An image or placement problem can affect the replacement too.

<details>
<summary>A replacement preview passed, but the worker is still there</summary>

1. Open **Workers & scaling** and read the replacement card for the selected worker. A preview checks the instance and blockers. **Review replacement** and the `REPLACE` confirmation start the operation.
2. If the card shows **REVIEW_REQUIRED**, **NOT_SENT** and no work request ID, OCI did not receive a deletion request. Under **Replacement checks and timeline**, check which dry run failed and the reply from Kubernetes. The app checks the Pod, scheduler binding, RDMA claim and claim template, plus the legacy binding route if available. It waits up to 30 seconds for the policy to take effect. An accepted dry run, a missing resource or an unrelated denial stops replacement.
3. For **NOT_SENT**, select **Close for manual review** and type the displayed `CLOSE` phrase. Wait for **CLOSED**. This removes the attempt's temporary admission rules; the cordoned worker stays out of scheduling. Address the reported check, then create a fresh preview for the same worker.
4. For **UNKNOWN** or an existing OKE work request, use **Resume / verify replacement** and inspect that request in OKE. Resume checks the existing operation. Finish and verify the first worker with a healthy, free peer before replacing a second.

To read the same record on the operator VM:

```bash
oke-hpc-api GET /api/v1/environment | jq '.replacement | {node_name,phase,submission,work_request_id,guard_removed,guard_checks,error}'
```

</details>

## Keep batch controllers off RDMA workers

The separate **management node pool**, not the operator VM, is the home for optional Kueue and MPI Operator controllers. In **Benchmarks → Workers → Check controller placement**, check whether any installed controllers share your selected workers. If they do, use the [placement preview and move procedure](OPERATOR-VM.md#keep-batch-controllers-off-rdma-workers). Neither optional controller is required for the built-in benchmarks.

## Monitor health and alerts

1. After a passing two-worker test, open **Maintenance → Monitoring & drift → Run health sweep**. Open a healthy worker's profile and approve it as the reference. This records the kernel, firmware, driver and RDMA settings used for comparisons.
2. Enable scheduled monitoring, choose an interval and save with the environment name. **Refresh idle host-check results** refreshes at most one worker per sweep. **Nightly quick pair test** adds test traffic on free workers; choose a UTC hour if you want it. The operator continues after you close the browser.
3. For notifications, in the OCI Console open **Notifications → Topics → Create topic** in the project compartment and region (or open a suitable topic). Choose **Create subscription**, select **Email**, enter the recipient and confirm the subscription using the message sent to that address. Grant the operator dynamic group `read ons-topics` and `use ons-topics` limited to `request.operation = 'PublishMessage'` in that compartment. Paste the topic OCID into the form, save and check delivery. A claim-age alert is a reason to inspect its owner before removing anything.

For private Prometheus access see [collect metrics](OPERATOR-VM.md#collect-private-metrics).

## Stop workloads or remove the environment

To **pause compute**, stop application controllers, release their claims, then use the reviewed scale-down flow above with total `0`. The OKE cluster, management pool, operator and storage remain. To **remove Dranet only**, use **Maintenance → Preview RDMA reset**, review the affected resources and confirm only after all workloads are stopped. To **remove the deployment permanently**, back up data and results, verify the owning Resource Manager stack's OCID, compartment and resources, then choose **Destroy** in that stack. Closing the browser or Bastion session leaves OCI resources running.

## If a step stops

| What you see | Check first | When to retry |
| --- | --- | --- |
| Browser blank, “failed to fetch”, or a tunnel with no prompt | Test `/health/ready` on the operator and then on the workstation's forwarded port. Check the session type, local port and target IP in the [connection steps](ACCESS.md#connect-to-the-private-operator). | After both requests work; reopen the same run in **Operations** or **Run history**. |
| Worker missing from the picker | In **Workers & scaling**, check its pool, readiness, cordon/taints, active workloads and claims. A pool at size zero has no candidates. For a standard pool verify its workload label and architecture; for RDMA check recent host readiness, driver setup and a free published device. | When the intended worker is eligible. New workers do not join a benchmark that's already running. |
| Host report has `facts: {}` and several red checks | Inventory didn't complete. Read that diagnostic run's text report and pod events. Check the tools image digest and `ocir-pull` in **oke-rdma-diagnostics** before investigating hardware. | Once the diagnostic pod can start and collect facts. |
| Inventory exists, but the published interface lacks carrier, IPv4 or MTU 4220 | Check the selected **physical interface** against a healthy worker in the same Compute Cluster. An active management port doesn't establish RDMA fabric health. Save the report and use [single-worker diagnosis](#diagnose-recover-or-replace-one-worker). | After the selected port meets all checks. If multiple new workers show the same symptom, check the shared image and placement first. |
| `FailedToRetrieveImagePullSecret`, `ImagePullBackOff`, or `exec format error` | Check the failing pod's namespace, secret name, repository read access, digest **and worker architecture**. [Registry steps](IMAGE-PULL-SECRET.md#prepare-images-and-pull-secrets) explain how to fix each. | Start with one short trial using the corrected image. |
| MPI can't reach a peer on port 2222 | Open that trial's failure diagnostics. Check the source and destination worker, pod readiness, job-specific SSH logs, pod-subnet security rules and NetworkPolicies. A connection timeout and `Permission denied (publickey)` have different causes. | Retry on the same idle pair after connectivity or job-key setup is fixed. |
| A long run looks stalled or a pool comparison is partial | Reopen **Run history**, inspect the named worker's failure and individual trial counts. Warm-up needs a compatible image, model and enough free physical cores on every selected worker. | Save the CSV and fix the named pool. Review a new comparison; don't combine partial runs into one concurrent measurement. |

For commands, see [terminal diagnostics](OPERATOR-VM.md#if-a-step-stops). For repeated measurements, keep the worker list, image digests and settings with the report.
