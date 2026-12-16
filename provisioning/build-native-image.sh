#!/usr/bin/env bash
# Run on a native build host with Podman. The model and engine have the same pins on each architecture.
set -euo pipefail
kind=${1:-}; repo=${2:-}
[[ "$kind" == science || "$kind" == inference ]] || { echo 'Usage: bash provisioning/build-native-image.sh science|inference REGISTRY/NAMESPACE/REPOSITORY'; exit 2; }
[[ "$repo" =~ ^[a-z0-9.-]+\.[a-z0-9-]+/[a-z0-9._/-]+/[a-z0-9._/-]+$ ]] || { echo 'Supply an existing repository path without tag, digest or https://.'; exit 2; }
case "$(uname -m)" in aarch64) arch=arm64;; x86_64) arch=amd64;; *) echo 'Use an Arm64 or AMD64 Linux host.'; exit 1;; esac
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ctx="$root/workloads/$kind"
tag="$repo:$kind-$arch"
host=${repo%%/*}
elevate=(); if (( EUID!=0 )); then elevate=(sudo); fi
runner=("${elevate[@]}" podman)
"${runner[@]}" login --get-login "$host" >/dev/null || { echo "Run sudo podman login $host then retry."; exit 1; }
store=$("${runner[@]}" info --format '{{.Store.GraphRoot}}')
minimum=16
base=docker.io/library/debian:bookworm-slim; recipe=Dockerfile
if [[ "$kind" == inference ]]; then minimum=40; base=docker.io/library/ubuntu:24.04; recipe=Dockerfile.portable; fi
for path in "$store" /var/tmp; do
  space=$("${elevate[@]}" df -Pk "$path" | awk 'NR==2 {print $4}')
  (( space >= minimum*1024*1024 )) || { echo "$path needs at least $minimum GiB free for this build. Check df -h and sudo podman system df."; exit 1; }
done
base=${BASE_IMAGE:-$base}
"${runner[@]}" pull --platform "linux/$arch" "$base"
actual=$("${runner[@]}" image inspect --format '{{.Architecture}}' "$base")
[[ "$actual" == "$arch" ]] || { echo "Expected $arch; pulled $actual."; exit 1; }
digest=$("${runner[@]}" image inspect --format '{{index .RepoDigests 0}}' "$base")
[[ "$digest" == *@sha256:* ]] || { echo 'Could not pin the base image.'; exit 1; }
printf 'Native %s build; base: %s\n' "$arch" "$digest"
"${runner[@]}" build --build-arg "BASE_IMAGE=$digest" --platform "linux/$arch" -f "$ctx/$recipe" -t "$tag" "$ctx"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
if ! "${runner[@]}" push --digestfile "$scratch/digest" "$tag"; then
  echo "Built $tag locally. Correct the registry login or push permission, then push that tag without rebuilding." >&2
  exit 1
fi
hash=$(cat "$scratch/digest"); [[ "$hash" =~ ^sha256:[0-9a-f]{64}$ ]]
printf '%s@%s\n' "$repo" "$hash" | tee "$kind-$arch.image"
