#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
CONTROL="$ROOT/control"
OUT="$ROOT/terraform/operator/payload/oke-hpc-control.tar.gz"
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/payload/vendor" "$STAGE/payload/science"
for name in import_results.py run.py case.py rank.sh worker.sh Dockerfile; do
  cp "$ROOT/workloads/science/$name" "$STAGE/payload/science/$name"
done
mkdir -p "$STAGE/payload/inference"
for name in Dockerfile Dockerfile.portable profile.json fetch.py build.sh ssh-worker.sh agent.py relay.py run.py submit.py paired.py paired_client.py ampere-server.sh profile-zendnn.json Dockerfile.zendnn build-zendnn.sh mark-zendnn.py publish-zendnn.sh publish-q8.sh seed-fss.py build-fss-runtime.sh aio_worker.py aio_model.py; do
  cp "$ROOT/workloads/inference/$name" "$STAGE/payload/inference/$name"
done
python3 "$ROOT/provisioning/package-release.py" --stage-project "$STAGE/payload/project"
# Use the staged sources so a local HTML report or log cannot enter the ORM runtime.
for name in app web validation bootstrap; do
  cp -R "$STAGE/payload/project/control/$name" "$STAGE/payload/"
done
# Large executables and wheels are downloaded on the operator, never embedded in ORM.
cp "$CONTROL/vendor/lock.json" "$CONTROL/vendor/README.md" \
  "$CONTROL/vendor/HELM-LICENSE" "$CONTROL/vendor/DRANET-LICENSE" \
  "$STAGE/payload/vendor/"
if [[ -f "$CONTROL/vendor/dranet-v1.5.0.tgz" ]]; then
  cp "$CONTROL/vendor/dranet-v1.5.0.tgz" "$STAGE/payload/vendor/"
fi
cp "$CONTROL/requirements.lock" "$CONTROL/runtime-requirements.lock" "$STAGE/payload/"
python3 - "$STAGE/payload" <<'PY'
import hashlib, pathlib, sys
root = pathlib.Path(sys.argv[1])
entries = [f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(root).as_posix()}'
           for p in sorted(root.rglob('*')) if p.is_file()]
(root/'PAYLOAD-SHA256SUMS').write_text('\n'.join(entries)+'\n')
PY
mkdir -p "$(dirname "$OUT")"
tar --mode=u+rwX,go+rX,go-w --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$STAGE/payload" -cf - . | gzip -n > "$OUT"
printf 'Wrote %s\n' "$OUT"
sha256sum "$OUT"
