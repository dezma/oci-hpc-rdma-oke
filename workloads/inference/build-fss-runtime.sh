#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
kind=${1:?Usage: build-fss-runtime.sh portable|intel|zendnn Q8_0|Q4_K_M registry/repository}
quant=${2:?Supply quantization}
repo=${3:?Supply registry/repository}
[[ $repo =~ ^[a-z0-9][a-z0-9.:-]*/[a-z0-9._/-]+$ ]] || exit 2
case $(uname -m) in x86_64) arch=amd64;; aarch64) arch=arm64;; *) exit 2;; esac
case $quant in Q8_0) profile=profile-zendnn.json;; Q4_K_M) profile=profile.json;; *) exit 2;; esac
case $kind in
 portable) recipe=Dockerfile.portable;;
 intel) [[ $arch == amd64 ]]; recipe=Dockerfile;;
 zendnn) [[ $arch == amd64 && $quant == Q8_0 ]]; recipe=Dockerfile.zendnn;;
 *) exit 2;;
esac
tag="$repo:fss-$kind-$arch-${quant,,}"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
sudo podman build --target runtime-only --build-arg "RUNTIME_PROFILE=$profile" -f "$recipe" -t "$tag" .
sudo podman run --rm --entrypoint sh "$tag" -ec 'test -z "$(find /opt/model -name "*.gguf" 2>/dev/null)" && test -x /opt/engines/ggml/llama-server'
sudo podman push --digestfile "$tmp/digest" "$tag"
digest=$(sudo cat "$tmp/digest")
[[ $digest =~ ^sha256:[a-f0-9]{64}$ ]]
printf '%s@%s\n' "$repo" "$digest"
