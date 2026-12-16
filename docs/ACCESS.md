# Connect to the operator

Open an SSH session from your workstation. For the browser interface, also open the port-forwarding tunnel described below.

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

After the read succeeds, check the bootstrap status and local readiness URL again. Bootstrap tries up to 120 times, with 30 seconds between unsuccessful downloads. If it is still waiting, leave it running. If it already ended in failure, retain the stage, failed operation and request ID, fix and verify the cause, then follow [replace only the operator](OPERATOR-VM.md#update-or-replace-the-operator) if this new installation needs reprovisioning. Review the plan before applying it.

[Documentation index](README.md) · [Browser workflow](UI.md) · [Operator VM workflow](OPERATOR-VM.md)
