#!/usr/bin/env bash
# Run inside the full quickstart source, or pass the extracted project directory.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if (( $# > 1 )); then echo "Usage: bash build-orm.sh [project-directory]" >&2; exit 2; fi
if (( $# == 1 )); then
  root=$(cd "$1" && pwd)
elif [[ -f "$here/package-release.py" ]]; then
  root=$(dirname "$here")
else
  root=$PWD
fi
if [[ ! -f "$root/provisioning/build-operator-payload.sh" || ! -f "$root/terraform/schema.yaml" ]]; then
  echo "Pass the extracted full quickstart project directory." >&2
  exit 2
fi
bash "$root/provisioning/build-operator-payload.sh"
python3 "$root/provisioning/package-release.py" --mode orm
(cd "$root/dist" && sha256sum -c SHA256SUMS)
