#!/usr/bin/python3.11
"""Operator console for local, reconnectable image builds. No cluster credentials needed to build."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

APP = Path('/opt/oke-hpc-control')
if not APP.is_dir() and Path('/opt/oke-rdma-control').is_dir():
    APP = Path('/opt/oke-rdma-control')  # CLI-only update on an existing VM.
PROJECT = APP / 'project'
STATE = Path('/var/lib/oke-hpc-builds')
CONFIG = Path('/etc/oke-hpc-control/config.json')
if not CONFIG.is_file() and Path('/etc/oke-rdma-control/config.json').is_file():
    CONFIG = Path('/etc/oke-rdma-control/config.json')
OCI = str(APP / 'venv/bin/oci')
DEFAULT_REPO = 'hpc-benchmarks'
PROFILES = {'tools': ('rdma-tools', 'tools', 6, 2), 'science': ('science', 'benchmark', 12, 4),
            'inference': ('inference', 'cpu', 32, 8), 'inference-portable': ('inference', 'cpu-portable', 32, 8)}
REPO = re.compile(r'(?=.{1,255}$)(?:[a-z0-9]+(?:-[a-z0-9]+)*\.)+[a-z0-9-]+(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*){2,}')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
ADMIN = [] if os.geteuid() == 0 else ['sudo']
GIB = 1024**3


def checked(*args):
    return subprocess.check_output(args, text=True).strip()


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def record(path, data):
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as tmp:
        json.dump(data, tmp); tmp.write('\n')
    os.chmod(tmp.name, 0o644)
    os.replace(tmp.name, path)


def read(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def unit(profile):
    return f'oke-hpc-image-build@{profile}.service'


def boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def fs_checks(store, temp, profile):
    rows = {}
    for path, allowance in ((store, PROFILES[profile][2]), (temp, PROFILES[profile][3])):
        existing = path
        while not existing.exists() and existing != existing.parent:
            existing = existing.parent
        dev = existing.stat().st_dev
        volume = rows.setdefault(dev, {'path': existing, 'paths': [], 'gib': 0})
        volume['paths'].append(str(path))
        volume['gib'] += allowance
    return rows.values()


def disk_check(profile):
    # Both the service and this check use rootful Podman with a predictable TMPDIR.
    info = json.loads(checked(*ADMIN, 'env', 'TMPDIR=/var/tmp', 'podman', 'info', '--format', 'json'))['store']
    store = Path(info['graphRoot'])
    temp = Path(info.get('imageCopyTmpDir') or '/var/tmp')
    if not store.is_absolute() or not temp.is_absolute():
        raise ValueError('Podman returned a non-absolute storage path.')
    # Paths below /var/lib/containers may only be traversable by root.
    for volume in fs_checks(store, temp, profile):
        existing, limit = volume['path'], volume['gib']
        print('  '+', '.join(volume['paths']))
        free = shutil.disk_usage(existing).free
        stat = os.statvfs(existing)
        print(f'    {free/GIB:.1f} GiB free; {limit} GiB required here to start a {profile} build')
        if free < limit*GIB or (stat.f_files and stat.f_favail < 1024):
            raise ValueError(f'Insufficient build space or inodes on {existing}. Inspect df -h, df -i and sudo podman system df -v. No images were removed.')


@contextmanager
def exclusive():
    STATE.mkdir(mode=0o755, parents=True, exist_ok=True)
    with (STATE/'image.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Another managed image build or push is active. Run oke-hpc status.') from None
        yield


def run_build(profile):
    folder = STATE/profile
    folder.mkdir(exist_ok=True, parents=True)
    status = folder/'status.json'
    data = dict(state='building', started=timestamp(), boot=boot_id())
    # The system manager serializes starts of the same template instance.
    record(status, data)
    try:
        with exclusive():
            disk_check(profile)
            recipe = PROJECT/'workloads'/PROFILES[profile][0]
            if not (recipe/'Dockerfile').is_file():
                raise ValueError(f'Missing build context: {recipe}')
            with tempfile.TemporaryDirectory(dir=folder) as working:
                iid = Path(working)/'iid'
                import platform
                arch={'x86_64':'amd64','aarch64':'arm64'}.get(platform.machine())
                if not arch or (profile in ('inference','tools') and arch!='amd64'):
                    raise ValueError('Use the portable inference profile on a native Arm64 builder.')
                dockerfile='Dockerfile.portable' if profile=='inference-portable' else 'Dockerfile'
                subprocess.run(['podman','build','--layers','--platform','linux/'+arch,'-f',str(recipe/dockerfile),'--iidfile',str(iid),
                                '-t',f'localhost/oke-hpc-{profile}:build',str(recipe)], check=True)
                image = iid.read_text().strip()
                if not re.fullmatch(r'(?:sha256:)?[0-9a-f]{64}', image):
                    raise ValueError('Podman did not return a valid image ID.')
                if profile == 'tools':
                    subprocess.run(['podman','run','--rm','--entrypoint','/bin/sh',image,'-ec',
                                    'for t in numactl mpirun ssh sshd ssh-keygen usermod ucx_info; do command -v "$t"; done; python3 -c "from mpi4py import MPI; print(MPI.Get_version())"'], check=True)
                if profile.startswith('inference'):
                    subprocess.run(['podman','run','--rm','--entrypoint','/bin/sh',image,'-ec',
                        'test -s /opt/oke-inference/agent.py && test -x /opt/engines/ggml/llama-server && test -s /opt/engines/ggml/cpu-profile && test -s /opt/model/qwen2.5-7b-instruct-q4_k_m-00001-of-00002.gguf'],check=True)
                data.update(state='built', image=image,arch=arch)
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        data.update(state='failed', error=str(err))
        raise
    finally:
        data.update(finished=timestamp()); record(status, data)


def project_config():
    cfg = read(CONFIG)
    if not isinstance(cfg, dict) or not str(cfg.get('compartment_id', '')).startswith('ocid1.compartment.') or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)+', str(cfg.get('region', ''))):
        raise ValueError('A project compartment and region must be configured. No repository was created. '
                         'To publish a completed build to an existing private repository, use '
                         'oke-hpc publish PROFILE HOST/NAMESPACE/REPOSITORY. '
                         "Use the tenancy's Object Storage namespace and omit the tag or digest.")
    return cfg


def registry_hosts(cfg):
    # IMDSv2 returns the operator's region key without a tenancy-wide IAM lookup.
    # Connect to the fixed local metadata address; do not follow redirects or proxies.
    conn = http.client.HTTPConnection('169.254.169.254', timeout=3)
    try:
        conn.request('GET', '/opc/v2/instance/regionInfo', headers={'Authorization': 'Bearer Oracle'})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('IMDS returned HTTP '+str(response.status))
        info = json.loads(response.read(4096))
        if not isinstance(info, dict) or info.get('regionIdentifier') != cfg['region']:
            raise ValueError('Region does not match the project')
        short = str(info.get('regionKey', '')).lower()
        if str(info.get('realmKey', '')).lower() != 'oc1' or not re.fullmatch(r'[a-z0-9]{3}', short):
            raise ValueError('No supported short registry domain in this realm')
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise ValueError('Cannot determine the regional OCIR host from this operator. For an existing repository, pass its full path to oke-hpc publish.') from exc
    finally:
        conn.close()
    region = cfg['region']
    return (short+'.ocir.io', region+'.ocir.io', 'ocir.'+region+'.oci.oraclecloud.com')


def ensure_repo(name, create, *, cfg=None, private_only=False):
    if not re.fullmatch(r'[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)*', name):
        raise ValueError(f'Enter a repository name such as {DEFAULT_REPO}, without a registry address or tag.')
    cfg = project_config() if cfg is None else cfg
    compartment=cfg['compartment_id']
    base=[OCI,'artifacts','container','repository']
    scope=['--auth','instance_principal','--region',cfg['region'],'--compartment-id',compartment,
           '--display-name',name,'--output','json','--no-retry']

    def verify(row):
        if not isinstance(row, dict) or row.get('display-name') != name or row.get('compartment-id') != compartment:
            raise ValueError('OCIR did not confirm the repository name and project compartment. Nothing was pushed.')
        if row.get('lifecycle-state') != 'AVAILABLE':
            raise ValueError('Repository is not available. Check its state in Container Registry and retry.')
        if not isinstance(row.get('is-public'), bool) or (private_only and row['is-public']):
            raise ValueError('Automatic publishing requires a confirmed private repository. Nothing was pushed.')
        if private_only and row.get('repository-type') not in (None, 'STANDARD'):
            raise ValueError('Automatic publishing requires a standard writable repository. Check its type in Container Registry.')
        if not isinstance(row.get('namespace'), str) or not re.fullmatch(r'[a-z0-9]+(?:[._-]+[a-z0-9]+)*', row['namespace']):
            raise ValueError('OCIR did not return a usable tenancy namespace. Nothing was pushed.')
        return row

    def find():
        try:
            rows = json.loads(checked(*base,'list',*scope,'--all'))['data']['items']
            if not isinstance(rows, list) or len(rows) > 1:
                raise TypeError('Unexpected repository list')
        except (subprocess.CalledProcessError, KeyError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError('Cannot list project repositories. Check the operator instance principal has REPOSITORY_INSPECT in the project compartment. Nothing was pushed.') from exc
        return verify(rows[0]) if rows else None

    row = find()
    if row is None:
        if not create:
            raise ValueError(f'No such repository in the configured compartment. To create it privately: oke-hpc repo {name} --create')
        print(f'Creating private repository {name} in the project compartment ({cfg["region"]}).', flush=True)
        try:
            raw = checked(*base,'create',*scope,'--is-public','false')
        except subprocess.CalledProcessError as exc:
            # A concurrent create or a dropped response can look like a failed create.
            # Proceed only if the exact private repository is visible in our compartment.
            row = find()
            if row is None:
                raise ValueError(f'Cannot confirm {name} in the project compartment. Check REPOSITORY_CREATE and whether the name is taken in another compartment. Nothing was pushed; retry publish after resolving this.') from exc
        else:
            try:
                row = verify(json.loads(raw)['data'])
            except (KeyError, TypeError, json.JSONDecodeError) as exc:
                raise ValueError('OCI accepted the request but did not confirm the repository. Retry publish to check it; nothing was pushed.') from exc
    print(f"Using {name} in {cfg['region']} ({'public' if row['is-public'] else 'private'}).", flush=True)
    return row


def logged_in_host(hosts):
    for host in hosts:
        # Inspect only the presence of a rootful login. Podman handles all credentials.
        if subprocess.run(['podman','login','--get-login',host], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=15).returncode == 0:
            return host
    raise ValueError(f'No Podman login found for {hosts[0]}. Run sudo podman login {hosts[0]}, then repeat publish.')


def publish(profile, repo=None):
    folder = STATE/profile
    with exclusive():
        build = read(folder/'status.json')
        if build.get('state') != 'built':
            raise ValueError(f'No successful current build for {profile}. Run oke-hpc status {profile}. If it is building, wait; otherwise run oke-hpc build {profile}. Publish when status says built.')
        image = build.get('image', '')
        if not re.fullmatch(r'(?:sha256:)?[0-9a-f]{64}', image):
            raise ValueError(f'Invalid local image ID. Run oke-hpc build {profile}.')
        exists = subprocess.run(['podman','image','exists',image]).returncode
        if exists == 1:
            raise ValueError(f'The recorded image is no longer in local storage. Run oke-hpc build {profile}.')
        if exists:
            raise ValueError('Cannot check local Podman storage. Run sudo podman info and retry; nothing was pushed.')
        # A simple name selects another project-managed repository; a full path
        # is the existing-repository override for operators with external IAM.
        if repo is None or re.fullmatch(r'(?=.{1,128}$)[a-z0-9]+(?:[-_][a-z0-9]+)*', repo):
            name = repo or DEFAULT_REPO
            cfg = project_config()
            host = logged_in_host(registry_hosts(cfg))
            row = ensure_repo(name, True, cfg=cfg, private_only=True)
            repo = f'{host}/{row["namespace"]}/{name}'
        else:
            if not REPO.fullmatch(repo):
                raise ValueError('Use a short project repository name or an existing registry/namespace/repository, without https://, a tag or digest.')
            logged_in_host((repo.split('/', 1)[0],))
        target = repo+':'+PROFILES[profile][1]
        with tempfile.TemporaryDirectory(dir=folder) as working:
            file = Path(working)/'digest'
            print(f'Pushing {target}',flush=True)
            try:
                subprocess.run(['podman','push','--digestfile',str(file),image,'docker://'+target],check=True)
            except subprocess.CalledProcessError as exc:
                raise ValueError(f'Push to {target} failed. Check the Podman error above, registry login and permission to push. The local build is ready; repeat publish without rebuilding.') from exc
            digest = file.read_text().strip()
            if not DIGEST.fullmatch(digest):
                raise ValueError('Push did not return a registry digest.')
        ref = repo+'@'+digest
        record(folder/'published.json',dict(reference=ref, image=image, at=timestamp()))
        print(ref, flush=True)


def status(profile):
    data = read(STATE/profile/'status.json')
    live = subprocess.run(['systemctl','show','-p','ActiveState','--value',unit(profile)],capture_output=True,text=True)
    active = live.stdout.strip()
    result = data.get('state','not built')
    if result=='building' and (data.get('boot') != boot_id() or active not in {'active','activating'}):
        result='interrupted'
    if active=='activating' and result != 'building':
        result='starting'
    print(f'{profile}: {result}' + (f" ({data['error']})" if result=='failed' and data.get('error') else ''))
    if result=='built':
        pushed = read(STATE/profile/'published.json')
        if pushed.get('image')==data.get('image'):
            print('  '+pushed['reference'])
        else:
            print(f'  Next: oke-hpc publish {profile}')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action')
    r=sub.add_parser('repo',help='find an OCIR repository in the project compartment')
    r.add_argument('name')
    r.add_argument('--create',action='store_true',help='create a private repository only if absent')
    sub.add_parser('registry',help='print the regional OCIR host for your Podman login')
    sub.add_parser('namespace',help='print the active Kubernetes workload namespace')
    sub.add_parser('session',help='open or reattach the opc tmux workspace')
    for cmd,desc in [('check','inspect tools and space without running a build'),('build','start an image build that survives SSH disconnects'),
                     ('logs','follow the service log; Ctrl-C only stops viewing'),('publish','push the last successful build and print its registry digest'),
                     ('status','show local build and publish results')]:
        p=sub.add_parser(cmd,help=desc)
        if cmd in {'check','status'}: p.add_argument('profile',choices=PROFILES,nargs='?')
        else: p.add_argument('profile',choices=PROFILES)
        if cmd=='publish': p.add_argument('repository',nargs='?',help=f'optional short name to find/create privately, or a known existing full repository path; default: {DEFAULT_REPO}')
    # The root-owned service and the sudo wrapper are the only callers of these paths.
    if len(sys.argv)>1 and sys.argv[1] in {'_run','_check','_push'}:
        op=sys.argv[1]; args=sys.argv[2:]
        if os.geteuid()!=0 or len(args) not in ((1, 2) if op=='_push' else (1,)) or args[0] not in PROFILES:
            raise ValueError('Invalid internal build request.')
        if op=='_run': run_build(args[0])
        elif op=='_check': disk_check(args[0])
        else: publish(*args)
        return
    args=parser.parse_args()
    if args.action is None:
        print('OKE HPC operator '+(PROJECT/'VERSION').read_text().strip())
        print(f'Local project and guides: {PROJECT}\nCheck this VM: oke-hpc check\nInteractive shell: oke-hpc session')
        parser.print_help(); return
    if args.action=='repo':
        ensure_repo(args.name,args.create); return
    if args.action=='registry':
        print(registry_hosts(project_config())[0]); return
    if args.action=='namespace':
        cfg = read(CONFIG)
        if not isinstance(cfg, dict) or not cfg:
            raise ValueError('No installed operator configuration. Use the namespace selected in the stack.')
        name = cfg.get('workload_namespace', 'rdma-workloads')
        if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',name):
            raise ValueError('Invalid workload namespace in the operator configuration.')
        print(name); return
    if args.action=='session':
        if os.environ.get('TMUX'):
            print('Already inside tmux. Detach with Ctrl-b then d.'); return
        os.execlp('tmux','tmux','new-session','-A','-s','oke-hpc','-c',str(Path.home()))
    if args.action=='check':
        for name in ('tmux','podman','kubectl','helm','oci','jq','git','unzip','ssh','python3.11'):
            if not shutil.which(name): raise ValueError('Missing operator tool: '+name)
        for name,_,_,_ in PROFILES.values():
            if not (PROJECT/'workloads'/name/'Dockerfile').is_file(): raise ValueError('Missing recipe: '+name)
        print(f'Tools and recipes present. Project: {PROJECT}', flush=True)
        if (STATE/'storage-warning').exists(): print((STATE/'storage-warning').read_text(),flush=True)
        subprocess.run([*ADMIN,'/usr/local/bin/oke-hpc','_check',args.profile or 'tools'],check=True)
    elif args.action=='status':
        states = [status(name) for name in ([args.profile] if args.profile else PROFILES)]
        if not args.profile and all(state == 'not built' for state in states):
            print('No local builds recorded. Use a published OCIR image digest in the UI, or build the image you need.')
    elif args.action=='logs':
        os.execvp('sudo' if ADMIN else 'journalctl', [*ADMIN,'journalctl','-u',unit(args.profile),'-n','50','-f','--no-pager'])
    elif args.action=='build':
        subprocess.run([*ADMIN,'systemctl','start','--no-block',unit(args.profile)],check=True)
        print(f'Build requested. You can disconnect.\nStatus: oke-hpc status {args.profile}\nOutput: oke-hpc logs {args.profile}')
    elif args.action=='publish':
        # Let the child print the actionable failure once, without a second sudo traceback.
        command=[*ADMIN,'/usr/local/bin/oke-hpc','_push',args.profile]
        if args.repository is not None: command.append(args.repository)
        sys.exit(subprocess.run(command).returncode)


if __name__=='__main__':
    try: main()
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        sys.exit(str(err))
