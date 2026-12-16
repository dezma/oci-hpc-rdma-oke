# Use OCI File Storage with OKE workloads

Choose a storage configuration, verify the mount, then follow the section for inference weights or RDMA workloads.

## Configure File Storage in Resource Manager

In the main stack, open **Configure variables → Shared file storage**. For an existing v2.19.0 stack, keep the workload namespace and operator bootstrap generation at their deployed values when changing storage. For v2.10.0, first follow the [operator upgrade guide](OPERATOR-VM.md#upgrade-a-v2100-deployment).

| Choice | What Apply does |
| --- | --- |
| Disabled (default) | A deployment that starts in this mode creates no File Storage resources. |
| Use an existing export | Enter the file system OCID, mount target IPv4 address and exact export path. The export owner controls worker-subnet access, routing and POSIX permissions. |
| Create a new file system | Provisions one file system, a private mount target in the services subnet, a worker-subnet export and scoped NFS rules. The operator host has a separate privileged-source-port rule to prepare directories. |

Run **Plan** before **Apply**. Changing only this storage setting on a v2.19.0 stack updates operator metadata in place. Investigate any proposed operator or worker replacement before proceeding. The principal running Apply needs permission to manage File Storage and the mount target's associated network resources. When managing capacity IAM outside the stack, include File Storage read access for subsequent full-stack refreshes (the capacity policy helper accepts `--stack-created-fss`). See Oracle's [mount target prerequisites](https://docs.oracle.com/en-us/iaas/Content/File/Tasks/managingmounttargets.htm).

With **iam_admin**, the updated operator reads the stack configuration at idle intervals of one minute and creates a reserved PV and ReadWriteMany PVC. For **least_privilege_rbac**, have a cluster administrator apply the updated `operator_rbac_manifest` output. It includes the binding and grants the operator read access to this one claim. A cluster administrator can also save the `shared_storage_binding` output as YAML and apply it with `kubectl apply -f`. Use the stack's existing workload namespace. A conflicting PV or PVC requires review before using the new export.

On the operator, check the claim in the configured workload namespace after Apply.

```bash
ns=$(oke-hpc namespace)
kubectl -n "$ns" get pvc hpc-fss -o wide
```

Look for **Bound**, volume **oke-hpc-fss** and access **RWX**. While the updated worker is idle it retries incomplete creation. Inspect `sudo journalctl -u oke-hpc-control-worker --since '10 minutes ago'` if the claim is missing. A cluster administrator can check that `kubectl get csidriver fss.csi.oraclecloud.com` succeeds. The mount happens on each consuming pod's worker over the VCN.

For a **new file system**, run the **shared_storage_prepare** stack output once on the operator. It briefly mounts the dedicated export and prepares its model directory for UID 65532 and its root for the squash-mapped science publisher. Existing exports keep the permissions set by their owner. Follow **Add OCI File Storage** below to seed and verify the desired model. A completed seed Job tests a read/write mount, and its logs confirm model verification. To check another pool before running inference, use the read-only pod below with a worker of the matching architecture and a pinned project runtime image that includes Python. Set its namespace, hostname, image and registry pull secret to your deployment before applying it.

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: fss-read-check
  namespace: hpc-workloads
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  nodeSelector:
    kubernetes.io/hostname: REPLACE_WITH_WORKER_HOSTNAME
  imagePullSecrets:
    - name: ocir-pull
  containers:
    - name: check
      image: REPLACE_WITH_COMPATIBLE_RUNTIME_IMAGE_BY_DIGEST
      command: ["python3", "-c", "import os; print('Mounted models:', os.listdir('/shared/models'))"]
      securityContext:
        runAsNonRoot: true
        runAsUser: 65532
        allowPrivilegeEscalation: false
        capabilities:
          drop: ["ALL"]
      volumeMounts:
        - name: share
          mountPath: /shared
          readOnly: true
  volumes:
    - name: share
      persistentVolumeClaim:
        claimName: hpc-fss
        readOnly: true
```

Save as `fss-read-check.yaml`, then run:

```bash
kubectl create -f fss-read-check.yaml
kubectl -n "$ns" wait --for=jsonpath='{.status.phase}'=Succeeded pod/fss-read-check --timeout=5m
kubectl -n "$ns" logs fss-read-check
kubectl -n "$ns" delete pod fss-read-check
```

A new stack-owned file system has Terraform destruction protection. Switching it to Disabled or destroying that stack requires an explicit storage-retirement decision. To **retain** data through a stack teardown, arrange a reviewed Terraform state handoff of the file system to its new owner first and plan continued export access. The Kubernetes PV uses **Retain**. Disabling the automatic binding does not remove Kubernetes objects, reclaim data or move an existing claim to another export. Existing external exports remain owned by their original administrator.

## Add OCI File Storage

1. If Resource Manager provided a bound claim, use it and continue with the runtime images in step 2. For a separately managed claim, follow [Connect the operator to an existing claim](#connect-the-operator-to-an-existing-claim). Use an existing bound ReadWriteMany PVC or edit and apply the complete static PV/PVC manifest in [fss-existing.yaml](fss-existing.yaml). Configure worker-subnet access to the mount target and appropriate POSIX permissions. The seed writer runs as UID 65532 and needs write access under the export. Benchmark pods mount the model source read-only.
   To provision a new file system on an existing mount target, edit the complete [dynamic StorageClass and PVC](fss-dynamic.yaml) and explicitly apply it with `kubectl apply -f docs/fss-dynamic.yaml`. Supply the mount target, AD and worker source CIDR. The CSI driver needs the [OCI IAM and mount-target networking prerequisites](https://docs.oracle.com/en-us/iaas/Content/ContEng/Tasks/contengcreatingpersistentvolumeclaim_Provisioning_PVCs_on_FSS.htm). This creates billable storage and retains it when the claim is removed. An administrator can create a writable `models` directory for UID 65532 from an authorized mount.

2. On a native builder for the intended architecture, log into your registry and build the smaller runtime. From the root of the project on the builder, set your target repository and run the command for its CPU and runtime. Each command returns an immutable digest.

   ```bash
   read -rp 'Registry/repository: ' REPO
   sudo podman login "${REPO%%/*}"
   # A4 baseline or portable x86 GGML for the external OpenVINO server
   bash workloads/inference/build-fss-runtime.sh portable Q8_0 "$REPO"
   # On x86, AMD GGML + ZenDNN
   bash workloads/inference/build-fss-runtime.sh zendnn Q8_0 "$REPO"
   # On x86, Intel GGML + oneMKL
   bash workloads/inference/build-fss-runtime.sh intel Q8_0 "$REPO"
   ```

3. Seed each precision once. Run on the operator using the arch and digest of one runtime from step 2. The Job streams the pinned shards directly to FSS and verifies SHA-256 before publishing. Existing verified models can be reused. The job needs HTTPS access to Hugging Face and its download hosts.

   ```bash
   cd /opt/oke-hpc-control/project
   ns=$(oke-hpc namespace)
   read -rp 'Seeder architecture (amd64 or arm64): ' ARCH
   read -rp 'Seeded claim name: ' CLAIM
   read -rp 'Seeder runtime digest: ' IMAGE
   python3 workloads/inference/seed-fss.py --namespace "$ns" --claim "$CLAIM" \
     --arch "$ARCH" --quant Q8_0 --image "$IMAGE" --pull-secret ocir-pull > seed-model.json
   job=$(kubectl -n "$ns" create -f seed-model.json -o name)
   kubectl -n "$ns" wait --for=condition=complete "$job" --timeout=2h
   kubectl -n "$ns" logs "$job"
   ```

4. Select **OCI File Storage**, enter the seeded claim and use the runtime-only digests. Each participating worker copies and verifies the weights in a disk-backed emptyDir before timing. In paired pool comparisons this directory lives for the worker's whole attempt. CSV columns record staging and preparation seconds separately. They repeat across rows sharing the same staged copy. An interrupted attempt stages again on its next pod. Concurrent pods can mount the same source on different architectures. Local disk is still required for runtime image layers, temporary unpack space, local staging and kubelet headroom.
5. The operator reads kubelet summary statistics before launch. The default image budget is a planning estimate. Use **Advanced storage settings** to supply the measured peak pull/unpack budget for your actual images. Summary statistics may describe a shared filesystem, so the check conservatively budgets staging and image pulls together with a 15% reserve (minimum 5 GiB). A free-space snapshot does not reserve storage. Avoid simultaneous large downloads on benchmark workers.

The File Storage mount target uses the VCN. For a multiworker RDMA experiment, inter-worker MPI and tensor traffic use the configured RDMA path. OpenFOAM and LAMMPS support an optional shared case claim. See [the RDMA workload mount and access checks](#use-oci-file-storage-with-rdma-workloads).

## Use OCI File Storage with RDMA workloads

Use an existing OCI File Storage (FSS) persistent volume claim from the workload namespace. The worker accesses the mount target over its VCN network. Dranet allocates the RDMA device for inter-worker traffic. In the managed benchmarks, staging finishes before solver or inference timing begins.

### Connect the operator to an existing claim

1. On the operator, change to `/opt/oke-hpc-control/project`. Confirm the cluster context and workload namespace. The examples use a claim named `hpc-fss`. Set the namespace in any example manifest to the value printed for your deployment.

   ```bash
   kubectl config current-context
   ns=$(oke-hpc namespace)
   kubectl get ns "$ns"
   kubectl get csidriver fss.csi.oraclecloud.com
   ```

2. If you already have a bound ReadWriteMany FSS claim in that namespace, use it. To bind an existing export, first confirm the RDMA worker subnets can reach its mount target, including the required VCN security rules. Edit the file system OCID, mount target IP, export path and workload namespace in the complete [static PV and PVC manifest](fss-existing.yaml). Run these commands with a cluster administrator's kubeconfig. The example reserves the PV for this claim and uses the Retain reclaim policy.

   ```bash
   kubectl apply -f docs/fss-existing.yaml
   kubectl -n "$ns" get pvc hpc-fss -o wide
   ```

3. The operator checks the named claim during benchmark review. Check access using the operator's kubeconfig.

   ```bash
   kubectl auth can-i get persistentvolumeclaims/hpc-fss -n "$ns"
   ```

   If the answer is `no`, have a cluster administrator edit the group OCID and workload namespace in the [single-claim reader role and binding](fss-reader.yaml), then apply it. Change `resourceNames` if you chose another claim name.

   ```bash
   kubectl apply -f docs/fss-reader.yaml
   ```

4. For science, use a dedicated benchmark export or claim whose root lets the export-mapped science worker identity create directories. Keep root squashing enabled when configured. Grant the mapped identity access through the export's POSIX ownership or group. Every selected node needs the same export mapping. Inference workers need read access to model files and traversal on parent directories. The optional inference seeding job runs as UID 65532 and needs write access to the models directory.

### Run a two-worker science check

1. In **Benchmarks**, choose **Test OpenFOAM** or **Test LAMMPS**, then **Does RDMA help this workload?**. Choose a verified RDMA pool with two idle workers and use **Quick check**.
2. Select two workers. Under **Advanced settings**, enter your claim name in **Shared case PVC**. Keep the pool's automatic network paths.
3. Review the claim and worker names, then start the experiment. The leader prepares each distinct case once per experiment and writes its archive to a unique directory on the claim. The operator records the original SHA-256. Every worker copies the archive to local disk, verifies that digest, then runs the solver. Subsequent trials with the same case configuration reuse the archive across TCP and RDMA. Only the publishing worker needs write access during the initial trial.
4. Check for a passing two-worker trial for each path. In the trial diagnostics, inspect rank placement and the UCX lane for the selected RDMA device or TCP interface. The operator keeps a per-trial `storage.json` beside the solver log and a `shared-cases/*.json` index under the experiment directory. It records the claim, archive checksum and case setup time separately from solver time. The CSV and report stay on the operator. The science CLI accepts `--shared-pvc hpc-fss` with the usual options.
5. Case archives persist across retries of the same experiment. Retain them while a run can be resumed. Once finished, a storage administrator can remove the individual `oke-case-<id>` directories referenced by that run's index. An interruption during publication may leave an unreferenced directory. Check run activity and ownership before reclaiming it.

### Run sharded inference

1. Seed the model once. Edit the complete [model seeding Job](fss-seed-model.yaml). Enter the image **by digest** containing the project's model shards, its worker architecture, PVC, namespace and any registry pull secret. For sharding, use the portable GGML Q4_K_M image. The Job copies the pinned shards and verifies their SHA-256 hashes before publishing the directory. If it already exists, the Job verifies its contents.

   ```bash
   ns=$(oke-hpc namespace)
   seed_job=$(kubectl create -f docs/fss-seed-model.yaml -o name)
   kubectl -n "$ns" wait --for=condition=complete "$seed_job" --timeout=20m
   kubectl -n "$ns" logs "$seed_job"
   ```

2. In **Benchmarks → Test CPU inference**, choose **Split one model across workers**, choose a qualified RDMA pool and select two or four eligible workers, and enter the claim under **Model storage**. Review and start the run. The single-worker control and all multi-worker legs stage the same profile. The job reads `models/<model_revision>/<quantization>/<shard>` from the claim into disk-backed local storage on each worker. Each init container checks every shard against the release profile. The application loads the local files. The inference CLI also accepts `--shared-pvc hpc-fss`. The CPU pool comparison has its own model storage selector.
3. Inspect the two-worker RDMA and TCP rows and download the inference CSV and settings from the UI. A missing directory, checksum mismatch or failed mount prevents a passing trial. For a mount failure, use the pod events to check export reachability and permissions. For a staging failure, inspect the weights init container log. The current images still include their model weights.

### Attach the volume to your own RDMA job

Under **Setup & validation → Ready to run your workload?**, open **Attach shared file storage**, enter a PVC name and download the complete workload YAML. The pod mounts it at `/mnt/shared` read-only by default. Choose **Allow writes** for shared checkpoints or job outputs. The manifest references the existing claim in the configured workload namespace. An MPI deployment needs a mount on every pod that accesses the files, plus a distinct RDMA device claim per worker. For comparable timings, stage inputs locally before starting MPI and copy outputs after the timed section.

For a new example deployment, review the full YAML on the operator before applying it. An existing pod's volume spec is immutable. Use a fresh pod and matching ResourceClaim name if you already have a running example. Clean up only your example pod and its RDMA ResourceClaim. The full export includes a namespace and a shared DeviceClass.

```bash
kubectl apply --dry-run=server -f rdma-workload.yaml
kubectl apply -f rdma-workload.yaml
ns=$(oke-hpc namespace)
kubectl -n "$ns" wait --for=condition=Ready pod/rdma-example --timeout=5m
kubectl -n "$ns" exec rdma-example -- ls -ld /mnt/shared
```

[Oracle's OKE File Storage provisioning and network prerequisites](https://docs.oracle.com/en-us/iaas/Content/ContEng/Tasks/contengcreatingpersistentvolumeclaim_Provisioning_PVCs_on_FSS.htm)

[Documentation index](README.md) · [Browser workflow](UI.md) · [Operator VM workflow](OPERATOR-VM.md)
