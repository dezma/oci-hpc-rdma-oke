#!/usr/bin/env bash
set -euo pipefail
repo=${1:?Supply the registry repository (host/namespace/name)}
[[ "$repo" =~ ^[a-z0-9][a-z0-9.:-]*/[a-z0-9._/-]+$ ]] || { echo 'Expected registry/namespace/repository' >&2; exit 2; }
[[ $(uname -m) == x86_64 ]] || { echo 'Build this image on the x86 operator.' >&2; exit 2; }
ctx=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
tag="$repo:zendnn-q8"
sudo podman build -f "$ctx/Dockerfile.zendnn" -t "$tag" "$ctx"
sudo podman push --digestfile "$out/digest" "$tag"
digest=$(sudo cat "$out/digest")
[[ $digest =~ ^sha256:[a-f0-9]{64}$ ]]
printf '%s@%s\n' "$repo" "$digest"
