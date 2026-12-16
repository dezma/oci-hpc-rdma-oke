# OKE HPC documentation

For a new deployment, start with the [Resource Manager quickstart](../README.md). Once the stack is running, choose the [browser guide](UI.md) or the [operator VM guide](OPERATOR-VM.md).

## Shared setup

| When | Guide | What you need for the next step |
| --- | --- | --- |
| Before creating an RDMA pool | [Import Ubuntu HPC custom images](CUSTOM-IMAGES.md) | A regional Compute image OCID and its matching Ubuntu release |
| After the operator starts | [Connect through Bastion](ACCESS.md) | An operator shell and, for browser access, a local tunnel |
| When the stack uses restricted access | [Apply operator RBAC](IAM.md) | A cluster administrator to apply the generated manifest |
| Before running a workload with a private image | [Build, publish and configure pull secrets](IMAGE-PULL-SECRET.md) | A compatible container digest and a pull secret in the workload namespace |
| When workers need shared storage | [Configure OCI File Storage](FILE-STORAGE.md) | A bound claim, a verified mount and, for shared inference weights, a seeded model |

## Run and maintain workloads

| Task | Browser | Operator VM |
| --- | --- | --- |
| Run CPU inference | [First request](UI.md#run-one-inference-request) | [Measure inference](OPERATOR-VM.md#measure-inference) |
| Compare CPU pools | [Choose pools and runtimes](UI.md#compare-cpu-pools) | [Submit a comparison](OPERATOR-VM.md#compare-pools-at-the-same-time) |
| Run LAMMPS or OpenFOAM | [Science benchmarks](UI.md#run-lammps-or-openfoam) | [Measure copper and cavity](OPERATOR-VM.md#measure-copper-and-cavity) |
| Validate RDMA | [Check two workers](UI.md#validate-two-rdma-workers) | [Check hosts and test the pair](OPERATOR-VM.md#check-hosts-enable-dranet-and-test-the-pair) |
| Troubleshoot | [Browser checks](UI.md#if-a-step-stops) | [Operator checks](OPERATOR-VM.md#if-a-step-stops) |

For an existing deployment, review the [operator upgrade procedure](OPERATOR-VM.md#update-or-replace-the-operator) before editing the stack.
