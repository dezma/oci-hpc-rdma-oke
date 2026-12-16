#!/usr/bin/env bash
# Reuse the native engines and copy the pinned model from the instrumented AMD image.
set -euo pipefail
if [[ $# != 4 ]]; then
    echo "Usage: bash $0 amd64|arm64 engine-image@sha256:... zendnn-image@sha256:... destination-repository" >&2
    exit 2
fi
arch=$1
engine=$2
weights=$3
repo=$4
[[ $arch == amd64 || $arch == arm64 ]] || { echo 'Expected amd64 or arm64' >&2; exit 2; }
image_pattern='^[a-z0-9][a-z0-9.:-]*/[a-z0-9._/-]+@sha256:[a-f0-9]{64}$'
[[ $engine =~ $image_pattern && $weights =~ $image_pattern ]] || { echo 'Both source images require registry digests' >&2; exit 2; }
[[ $repo =~ ^[a-z0-9][a-z0-9.:-]*/[a-z0-9._/-]+$ ]] || { echo 'Expected a destination registry/repository without a tag' >&2; exit 2; }
ctx=$(mktemp -d)
trap 'rm -rf "$ctx"' EXIT
cp "$(dirname "$0")/profile-zendnn.json" "$ctx/profile.json"
cat > "$ctx/Containerfile" <<EOF
FROM --platform=linux/amd64 $weights AS weights
FROM --platform=linux/$arch $engine
COPY --from=weights /opt/model/qwen2.5-7b-instruct-q8_0-*.gguf /opt/model/
COPY profile.json /opt/oke-inference/profile.json
EOF
sudo podman build --platform "linux/$arch" --iidfile "$ctx/image-id" -f "$ctx/Containerfile" "$ctx"
id=$(sudo cat "$ctx/image-id")
tag="q8-$arch-${engine##*:}"
sudo podman push --digestfile "$ctx/pushed" "$id" "docker://$repo:$tag"
digest=$(sudo cat "$ctx/pushed")
[[ $digest =~ ^sha256:[a-f0-9]{64}$ ]]
printf '%s@%s\n' "$repo" "$digest"
