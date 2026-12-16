# Contributing

For a bug report, include the component version, shape, image family, Kubernetes version, action and redacted error. Keep tokens, kubeconfigs, private keys, Terraform state and raw host logs out of issues and commits.

## Test a change

Use Linux x86_64, Python 3.11+, Node.js 22, Terraform 1.5.7 or later, curl, tar and sha256sum. From the project root:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r control/requirements.lock pytest httpx python-hcl2==8.2.0
npm ci
./provisioning/fetch-vendor.sh
./provisioning/build-operator-payload.sh
make validate-orm
./provisioning/validate.sh
npm run test:ui
```

For changes to the operator image picker or validation, run `make test-operator-image` with Terraform 1.11 or newer. The test uses mocked OCI responses for Oracle Linux 9, Oracle Linux 10 and another OS. It never calls OCI. The deployment minimum is still 1.5.7.

Use isolated OCI resources for live infrastructure tests. For a local UI preview, use these settings in two terminals in the same checkout:

```bash
export PYTHONPATH="$PWD/control" HPC_CONTROL_DEMO_TOKEN=demo
export HPC_CONTROL_STATE_DIR="$PWD/.demo" HPC_CONTROL_CONFIG="$PWD/.demo/missing-config.json"
export HPC_CONTROL_DB="$PWD/.demo/control.db" HPC_CONTROL_RDMA_CONFIG="$PWD/.demo/rdma.json"
export HPC_CONTROL_REPORT_DIR="$PWD/.demo/reports"
```

Leave `missing-config.json` absent to use demo mode. Run `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000` in one terminal and `python -m app.worker` in the other. Open `http://127.0.0.1:8000` with the demo token.

## Package a release

Run `./provisioning/build-release.sh` and then `(cd dist && sha256sum -c SHA256SUMS)`. It produces a source ZIP, a Resource Manager ZIP with Terraform and the verified operator payload, and an application-only updater. Upload only the ORM ZIP to Resource Manager. The operator's installed project is built from the same sources. Keep runtime dependencies pinned and hash-verified and keep generated payloads and local results out of Git.

## Change a guide

Keep provisioning in the root [README](README.md). List shared procedures in the [documentation index](docs/README.md) and link to the same page from the browser and operator guides. Keep interface-specific steps in the corresponding guide. Include the starting point, copyable steps, expected result and a fix for the most likely error. Keep the [image and secret commands](docs/IMAGE-PULL-SECRET.md#prepare-images-and-pull-secrets) in one place and link to them from the other paths. Use example identities and complete generated manifests. Verify links, headings and shell examples with `python -m pytest -q tests/test_guides.py`.

Use synthetic data in tests and examples. Keep real benchmark measurements, result screenshots, CSVs and reports on the operator or in private storage. Publishing a benchmark result on GitHub requires explicit approval from the project owner for that result and destination.
