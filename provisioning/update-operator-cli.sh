#!/usr/bin/env bash
# Update only the VM's root-owned oke-hpc command. No OCI or Kubernetes calls.
set -euo pipefail
umask 077
if (( EUID != 0 )); then echo 'Run this installer with sudo bash.' >&2; exit 1; fi
source_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
target=/usr/local/bin/oke-hpc
state=/var/lib/oke-hpc-builds
expected=b583d9ed63fa29ee3b0696d0154cf5c5c6eab1dd1fc4ff68bebb431496a829d1
if [[ ! -d "$state" || ! -f "$target" || -L "$target" || "$(stat -c %u "$target")" != 0 ]]; then
  echo 'Expected the provisioned, root-owned oke-hpc command and its build directory.' >&2; exit 1
fi
exec 9>>"$state/image.lock"
flock -n 9 || { echo 'A build or push is active. Wait for it to finish, then retry.' >&2; exit 1; }
old=$(sha256sum "$target"); old=${old%% *}
case "$old" in
  "$expected") echo 'The release version of oke-hpc is already installed.'; exit 0 ;;
  384d188867f7f083ab4e6cd2597e2ad2360d874104816e89b2dccd8886d41010|acb1b4c9e7dc1da5605d2c373005b981066275499678673860e2c315b53aa1e2|e81516089312312f452740a8f5a070f536ad47a9fa29b583cd6264209134f0c8|76bd44e8ba832be5ae5d7dda7a7bcf1521368b841fe167dbcb1fb6ca095deddf) ;;
  *) echo 'Unrecognized installed oke-hpc command; no changes made.' >&2; exit 1 ;;
esac
stage=$(mktemp /usr/local/bin/.oke-hpc-update.XXXXXXXX)
trap 'rm -f -- "$stage"' EXIT
install -o root -g root -m 0755 "$source_dir/control/bootstrap/operator_workspace.py" "$stage"
printf '%s  %s\n' "$expected" "$stage" | sha256sum --check --status || {
  echo 'Update file checksum mismatch; no changes made.' >&2; exit 1
}
backup=$(mktemp "$state/oke-hpc-before-update.XXXXXXXX")
install -o root -g root -m 0700 "$target" "$backup"
mv -fT -- "$stage" "$target"
printf 'Updated %s. Previous command: %s\nNext: oke-hpc status tools\n' "$target" "$backup"
