#!/bin/bash
set -euo pipefail
repo=${1:?Usage: bash build.sh ocir-host/namespace/repository}
[[ $(uname -m) == x86_64 && $repo =~ ^[a-z0-9.-]+\.[a-z0-9.-]+/[a-z0-9._/-]+$ ]] || { echo 'Use an amd64 builder and an untagged registry repository.' >&2; exit 2; }
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'sudo rm -rf -- "$tmp"' EXIT
sudo podman build --platform linux/amd64 --iidfile "$tmp/id" -f Containerfile .
id=$(sudo cat "$tmp/id")
sudo podman push --digestfile "$tmp/digest" "$id" "docker://$repo:onednn-q8-candidate-${id: -12}"
digest=$(sudo cat "$tmp/digest")
[[ $digest =~ ^sha256:[0-9a-f]{64}$ ]]
echo "$repo@$digest" > runtime.image.tmp
mv runtime.image.tmp runtime.image
cat runtime.image
