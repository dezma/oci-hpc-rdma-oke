#!/usr/bin/env python3
"""Package only explicit source inputs and a separately verified ORM payload."""
from __future__ import annotations
import argparse
import hashlib
import json
import shutil
from pathlib import Path
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
GUIDES = (
    'docs/README.md', 'docs/CUSTOM-IMAGES.md', 'docs/ACCESS.md', 'docs/IAM.md',
    'docs/IMAGE-PULL-SECRET.md', 'docs/FILE-STORAGE.md', 'docs/UI.md', 'docs/OPERATOR-VM.md',
)
SOURCE_PATTERNS = (
    'README.md', 'CONTRIBUTING.md', 'SECURITY.md', 'VERSION',
    'RELEASE.json', 'LICENSE', 'NOTICE', 'Makefile', 'package.json', 'package-lock.json', '.gitignore',
    '.github/workflows/*.yml', '.github/workflows/*.yaml', *GUIDES, 'docs/oci-hpc-arc.png',
    'docs/benchmark-controller-reader.yaml', 'docs/fss-existing.yaml', 'docs/fss-reader.yaml', 'docs/fss-seed-model.yaml', 'docs/fss-dynamic.yaml',
    'provisioning/*.sh', 'provisioning/*.py', 'provisioning/operator-update.json', 'provisioning/release-images.json', 'tests/*.py', 'tests/*.cjs',
    'control/app/*.py', 'control/validation/*.py', 'control/web/index.html', 'control/web/pools.html',
    'control/web/*.js', 'control/web/*.css', 'control/requirements.lock',
    'control/runtime-requirements.lock', 'control/bootstrap/*.sh', 'control/bootstrap/*.py', 'control/systemd/*.service',
    'control/systemd/README.md', 'control/vendor/README.md',
    'control/vendor/*-LICENSE', 'control/vendor/lock.json',
    'terraform/*.tf', 'terraform/schema.yaml', 'terraform/.terraform.lock.hcl',
    'terraform/operator-image-tests/*.tftest.hcl',
    'terraform/terraform.tfvars.example', 'terraform/operator/*.tftpl',
    'workloads/science/Dockerfile', 'workloads/science/case.py', 'workloads/science/run.py',
    'workloads/science/import_results.py', 'workloads/science/rank.sh', 'workloads/science/worker.sh',
    *('workloads/inference/'+name for name in ('Dockerfile','Dockerfile.portable','profile.json','fetch.py','build.sh','ssh-worker.sh','agent.py','relay.py','run.py','submit.py','paired.py','paired_client.py','ampere-server.sh','profile-zendnn.json','Dockerfile.zendnn','build-zendnn.sh','mark-zendnn.py','publish-zendnn.sh','publish-q8.sh','seed-fss.py','build-fss-runtime.sh','aio_worker.py','aio_model.py')),
    'workloads/onednn/Containerfile', 'workloads/onednn/build.sh', 'workloads/onednn/agent.py', 'workloads/onednn/profile.json', 'workloads/onednn/worker.py', 'workloads/onednn/integrate.py', 'workloads/onednn/compute.inc', 'workloads/onednn/q8.hpp', 'workloads/onednn/selftest.cpp',
    'workloads/vendor/Dockerfile', 'workloads/vendor/*.py', 'profiles/standard-pool/*.tf', 'profiles/standard-pool/*.tftpl', 'profiles/standard-pool/.terraform.lock.hcl', 'profiles/standard-pool/schema.yaml', 'workloads/standard-namespace.yaml',
    'workloads/dranet/*.yaml', 'workloads/rdma-tools/Dockerfile',
)
ORM_PATTERNS = (
    '*.tf', 'schema.yaml', '.terraform.lock.hcl', 'terraform.tfvars.example',
    'operator/*.tftpl', 'operator/payload/oke-hpc-control.tar.gz',
)
# Conservative budget below Resource Manager's documented 11 MB stack ZIP limit.
MAX_ORM_BYTES = 10_000_000

DENIED_NAMES = {'override.tf', 'override.tf.json'}


def members(root: Path, patterns: tuple[str, ...]) -> list[Path]:
    candidates = {p for pattern in patterns for p in root.glob(pattern)}
    result = []
    for p in sorted(candidates):
        if p.is_symlink():
            raise ValueError(f'Symlinks are not release inputs: {p}')
        if not p.is_file() or p.name in DENIED_NAMES or p.name.endswith(('_override.tf', '_override.tf.json')):
            continue
        result.append(p)
    return result


def project_inputs(root: Path) -> list[Path]:
    # RELEASE.json contains this payload's eventual digest and cannot describe itself.
    return [p for p in members(root, SOURCE_PATTERNS) if p != root / 'RELEASE.json']


def stage_project(root: Path, destination: Path) -> None:
    destination.mkdir(exist_ok=False)
    for p in project_inputs(root):
        installed = destination / p.relative_to(root)
        installed.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, installed)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_payload(root: Path) -> Path:
    payload = root / 'terraform/operator/payload/oke-hpc-control.tar.gz'
    allowed_dirs = {'app', 'web', 'validation', 'vendor', 'bootstrap', 'science', 'inference', 'project'}
    with tarfile.open(payload, 'r:gz') as archive:
        files = {}
        for item in archive.getmembers():
            name = item.name.removeprefix('./')
            path = Path(name)
            if path.is_absolute() or '..' in path.parts or item.issym() or item.islnk():
                raise ValueError(f'Unsafe payload member: {name}')
            if not item.isfile():
                continue
            if path.parts[0] not in allowed_dirs and name not in {'requirements.lock', 'runtime-requirements.lock', 'PAYLOAD-SHA256SUMS'}:
                raise ValueError(f'Unexpected payload member: {name}')
            if '__pycache__' in path.parts or path.suffix in {'.pyc', '.db', '.log'}:
                raise ValueError(f'Runtime state in payload: {name}')
            if name == 'vendor/helm' or path.suffix == '.whl':
                raise ValueError(f'Large runtime dependency must be downloaded at bootstrap: {name}')
            if name == 'vendor/dranet-v1.5.0.tgz':
                lock=json.loads((root/'control/vendor/lock.json').read_text())
                raw=archive.extractfile(item).read()
                if hashlib.sha256(raw).hexdigest()!=lock['files']['dranet-v1.5.0.tgz']:
                    raise ValueError('Unexpected Dranet chart checksum in operator payload')
            if name in files:
                raise ValueError(f'Duplicate payload member: {name}')
            files[name] = archive.extractfile(item).read()
        inputs = project_inputs(root)
        # The installed runtime uses the same public inputs as the source archive.
        for folder in ('app', 'web', 'validation', 'vendor', 'bootstrap'):
            expected = {p.relative_to(root / 'control').as_posix(): p.read_bytes()
                        for p in inputs if p.is_relative_to(root / 'control' / folder)}
            actual = {name: data for name, data in files.items()
                      if name.startswith(folder + '/') and name != 'vendor/dranet-v1.5.0.tgz'}
            if expected != actual:
                raise ValueError(f'Payload {folder} differs from approved release sources')
        project = {'project/'+p.relative_to(root).as_posix(): p.read_bytes() for p in inputs}
        if project != {k:v for k,v in files.items() if k.startswith('project/')}:
            raise ValueError('Installed operator project differs from approved release sources')
        science = {'science/'+name: (root/'workloads/science'/name).read_bytes()
                   for name in ('import_results.py','run.py','case.py','rank.sh','worker.sh','Dockerfile')}
        if science != {k:v for k,v in files.items() if k.startswith('science/')}:
            raise ValueError('Science payload does not match the benchmark runner and image build context')
        infer = {str(p.relative_to(root/'workloads')):p.read_bytes() for p in members(root, SOURCE_PATTERNS)
                 if p.parent == root/'workloads/inference'}
        if not infer or infer != {k:v for k,v in files.items() if k.startswith('inference/')}:
            raise ValueError('Inference payload differs from the source build context')
        for name in ('requirements.lock', 'runtime-requirements.lock'):
            if files.get(name) != (root / 'control' / name).read_bytes():
                raise ValueError(f'Payload requirements out of date: {name}')
        checksums = {}
        for line in files['PAYLOAD-SHA256SUMS'].decode().splitlines():
            expected, name = line.split('  ', 1)
            checksums[name] = expected
            if hashlib.sha256(files[name]).hexdigest() != expected:
                raise ValueError(f'Payload checksum mismatch: {name}')
        if set(checksums) != set(files) - {'PAYLOAD-SHA256SUMS'}:
            raise ValueError('Every payload file must be covered by the checksum manifest')
    return payload


def write_zip(output: Path, root: Path, paths: list[Path], prefix: str = '') -> None:
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for p in paths:
            entry = zipfile.ZipInfo(prefix + p.relative_to(root).as_posix(), (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (0o100755 if p.stat().st_mode & 0o111 else 0o100644) << 16
            archive.writestr(entry, p.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    with zipfile.ZipFile(output) as archive:
        if archive.testzip() is not None:
            raise ValueError(f'Archive failed integrity check: {output}')


def write_orm_zip(output: Path, root: Path, paths: list[Path]) -> None:
    expanded_size = sum(p.stat().st_size for p in paths)
    if expanded_size > MAX_ORM_BYTES:
        raise ValueError(f'ORM configuration exceeds the {MAX_ORM_BYTES:,}-byte build budget before compression')
    temporary = output.with_suffix('.zip.partial')
    try:
        write_zip(temporary, root, paths)
        if temporary.stat().st_size > MAX_ORM_BYTES:
            raise ValueError(f'ORM ZIP exceeds the {MAX_ORM_BYTES:,}-byte build budget')
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


def write_operator_zip(output: Path, root: Path) -> None:
    """Ship exactly the files the in-place installer verifies and copies."""
    root = root.resolve()
    manifest_path = root / 'provisioning/operator-update.json'
    manifest = json.loads(manifest_path.read_text())
    if set(manifest['replacement']) != set(manifest['installed']):
        raise ValueError('Installer targets and replacement checksums differ')
    approved = set(members(root, SOURCE_PATTERNS))
    paths = [manifest_path, root / 'provisioning/update-operator.sh', root / 'README.md',
             *members(root, GUIDES), root / 'docs/oci-hpc-arc.png']
    if 'app/controller_placement.py' in manifest['replacement']:
        paths.append(root / 'docs/benchmark-controller-reader.yaml')
    if 'app/dranet.py' in manifest['replacement']:
        paths.extend(root/'docs'/name for name in ('fss-existing.yaml','fss-reader.yaml','fss-seed-model.yaml'))
    if 'app/pool_storage.py' in manifest['replacement']:
        paths.append(root/'docs/fss-dynamic.yaml')
    paths.extend(p for p in approved if p.parent==root/'workloads/onednn')
    for relative, checksum in manifest['replacement'].items():
        parts = Path(relative).parts
        if len(parts) != 2 or parts[0] not in {'app', 'web', 'validation', 'science', 'inference'} or '/'.join(parts) != relative:
            raise ValueError(f'Unexpected operator update target: {relative}')
        base = 'workloads' if relative.startswith(('science/','inference/')) else 'control'
        path = root / base / relative
        if path not in approved or path.resolve() != path or digest(path) != checksum:
            raise ValueError(f'Unverified operator update input: {relative}')
        paths.append(path)
    if not set(paths).issubset(approved):
        raise ValueError('Missing operator update input')
    temporary = output.with_suffix('.zip.partial')
    try:
        write_zip(temporary, root, sorted(paths), output.stem + '/')
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


def build(root: Path, output: Path, mode: str = 'all') -> list[Path]:
    version = (root / 'VERSION').read_text().strip()
    app_version = json.loads((root / 'provisioning/operator-update.json').read_text()).get('control_center_version', version)
    output.mkdir(parents=True, exist_ok=True)
    artifacts = []
    if mode in {'workspace', 'all'}:
        cli = output / f'oke-hpc-cli-update-v{version}.zip'
        installer = root / 'provisioning/update-operator-cli.sh'
        helper = root / 'control/bootstrap/operator_workspace.py'
        if not {installer, helper}.issubset(members(root, SOURCE_PATTERNS)) or f'expected={digest(helper)}' not in installer.read_text().splitlines():
            raise ValueError('Operator CLI installer and source checksum differ')
        temporary = cli.with_suffix('.zip.partial')
        try:
            write_zip(temporary, root, [installer, helper], cli.stem + '/')
            temporary.replace(cli)
        finally:
            temporary.unlink(missing_ok=True)
        artifacts.append(cli)
        if mode == 'workspace':
            cli.with_suffix('.zip.sha256').write_text(f'{digest(cli)}  {cli.name}\n')
            return artifacts
    if mode in {'operator', 'all'}:
        operator = output / f'oke-hpc-operator-update-v{app_version}.zip'
        write_operator_zip(operator, root)
        artifacts.append(operator)
        # Building an updater alone should not replace the ORM checksums or RELEASE.json.
        if mode == 'operator':
            operator.with_suffix('.zip.sha256').write_text(f'{digest(operator)}  {operator.name}\n')
            return artifacts
    lock = json.loads((root / 'control/vendor/lock.json').read_text())
    release = {'version': version, 'control_center_version': app_version, 'network_profile': 'CPU VMs and bare metal: standard TCP; supported bare metal: Dranet OKE IPvlan',
               'dranet': lock['dranet_version'], 'helm': lock['helm_version'],
               'deployment_guide': 'README.md',
               'runtime_dependencies': 'checksum-verified bootstrap downloads',
               'orm_build_budget_bytes': MAX_ORM_BYTES}
    if mode in {'orm', 'all'}:
        if (root/'docs/fss-dynamic.yaml').is_file():
            addon=output/f'oke-hpc-fss-addon-v{version}.zip'
            paths=members(root, ('docs/fss-*.yaml', *GUIDES))
            paths.extend(p for p in members(root,SOURCE_PATTERNS) if p.parent==root/'workloads/inference')
            write_zip(addon,root,paths,addon.stem+'/')
            artifacts.append(addon)
        pilot = output / f'oke-hpc-add-standard-pool-orm-v{version}.zip'
        pilot_root = root / 'profiles/standard-pool'
        pilot_paths = members(pilot_root, ('main.tf','variables.tf','schema.yaml','.terraform.lock.hcl','managed-oracle-worker.sh.tftpl'))
        if len(pilot_paths)!=5: raise ValueError('Missing standard-pool stack source files')
        write_orm_zip(pilot,pilot_root,pilot_paths)
        artifacts.append(pilot)
        payload = verify_payload(root)
        orm = output / f'oci-oke-hpc-quickstart-orm-v{version}.zip'
        write_orm_zip(orm, root / 'terraform', members(root / 'terraform', ORM_PATTERNS))
        release.update(payload_sha256=digest(payload), orm_sha256=digest(orm), orm_bytes=orm.stat().st_size)
        artifacts.append(orm)
    (root / 'RELEASE.json').write_text(json.dumps(release, indent=2) + '\n')
    if mode in {'source', 'all'}:
        source = output / f'oci-oke-hpc-quickstart-v{version}.zip'
        write_zip(source, root, members(root, SOURCE_PATTERNS), f'oci-oke-hpc-quickstart-v{version}/')
        artifacts.append(source)
    checksums = output / 'SHA256SUMS'
    checksums.write_text(''.join(f'{digest(p)}  {p.name}\n' for p in artifacts))
    return artifacts


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=('source', 'orm', 'operator', 'workspace', 'all'), default='all')
    parser.add_argument('--output-dir', type=Path, default=ROOT / 'dist')
    parser.add_argument('--stage-project', type=Path, help='Copy approved operator sources to a new directory')
    args = parser.parse_args()
    if args.stage_project:
        stage_project(ROOT, args.stage_project)
        raise SystemExit(0)
    for item in build(ROOT, args.output_dir, args.mode):
        print(item)
