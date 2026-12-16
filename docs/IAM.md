# Configure restricted Kubernetes access

Use this procedure when the stack uses restricted Kubernetes access. The administrator applies the generated manifest once for both operating interfaces.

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

[Documentation index](README.md) · [Browser workflow](UI.md) · [Operator VM workflow](OPERATOR-VM.md)
