#!/usr/bin/python3.11
"""Create OCIR pull secrets for workloads and optional RDMA diagnostics."""
import argparse, base64, getpass, json, os, re, subprocess, tempfile
from pathlib import Path
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--workload-only',action='store_true',help='Create the secret only in the workload namespace')
parser.add_argument('--namespace',help='Override the workload namespace, for example when running from an administrator workstation')
parser.add_argument('--verify-image',metavar='HOST/NAMESPACE/REPO@sha256:DIGEST',
                    help='Verify registry access to this exact digest before changing any secret')
args=parser.parse_args()
workload = args.namespace
if workload is None:
    for cfg in (Path('/etc/oke-hpc-control/config.json'),Path('/etc/oke-rdma-control/config.json')):
        if cfg.is_file():
            workload=json.loads(cfg.read_text()).get('workload_namespace','rdma-workloads')
            break
    else:
        workload='hpc-workloads'
if not isinstance(workload,str) or not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',workload):
    parser.error('Enter the Kubernetes workload namespace name.')
if args.verify_image and not re.fullmatch(r'[a-z0-9.-]+/[a-z0-9._/-]+@sha256:[0-9a-f]{64}', args.verify_image):
    parser.error('--verify-image needs a full registry path and sha256 digest.')
print('Setting ocir-pull in: '+', '.join([workload] if args.workload_only else [workload,'oke-rdma-diagnostics']),flush=True)
def prompt(label):
    with open('/dev/tty', 'w') as output:
        output.write(label)
        output.flush()
    with open('/dev/tty', 'r') as terminal:
        return terminal.readline().strip()
registry = prompt('Registry host (no https, e.g fra.ocir.io): ')
username = prompt('Registry username (namespace/[domain/]username): ')
password = getpass.getpass('Registry auth token/password (OCI auth token, not Console password): ')
if not registry or not username or not password:
    raise SystemExit('All credential fields are required')
if '://' in registry or '/' in registry or any(c.isspace() for c in registry):
    raise SystemExit('Registry host must be a hostname only, for example fra.ocir.io')
if '/' not in username or username.startswith('/') or username.endswith('/'):
    raise SystemExit('Use namespace/[domain/]username with your OCIR identity')
if args.verify_image and registry != args.verify_image.split('/',1)[0]:
    raise SystemExit('The registry host must match the image host exactly. No secret was changed.')
auth = base64.b64encode((username + ':' + password).encode()).decode()
config = json.dumps({'auths': {registry: {'auth': auth}}}).encode()
if args.verify_image:
    with tempfile.TemporaryDirectory(prefix='oke-hpc-registry-') as directory:
        authfile=Path(directory)/'auth.json'
        with os.fdopen(os.open(authfile,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'wb') as target:
            target.write(config)
        try:
            result=subprocess.run(['skopeo','inspect','--raw','--tls-verify=true','--authfile',str(authfile),
                                   'docker://'+args.verify_image],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,
                                  text=True,timeout=60)
        except FileNotFoundError:
            raise SystemExit('Install skopeo on the operator (sudo dnf install -y skopeo), then retry. No secret was changed.')
        except subprocess.TimeoutExpired:
            raise SystemExit('Registry check timed out after 60 seconds. Check DNS and HTTPS connectivity. No secret was changed.')
        if result.returncode:
            message=result.stderr.lower()
            if 'manifest unknown' in message or 'name unknown' in message:
                detail='Check the repository path and published digest.'
            elif any(s in message for s in ('unauthorized','denied','forbidden','authentication')):
                detail='Check the profile username/domain, OCI auth token, and read access to this repository.'
            else:
                detail='Check the registry hostname, HTTPS connectivity and published digest.'
            raise SystemExit('Could not read the image manifest. '+detail+' No secret was changed.')
    print('Read the image manifest with these credentials.',flush=True)
encoded = base64.b64encode(config).decode()
for namespace in ((workload,) if args.workload_only else (workload, 'oke-rdma-diagnostics')):
    secret = {'apiVersion': 'v1', 'kind': 'Secret',
              'metadata': {'name': 'ocir-pull', 'namespace': namespace},
              'type': 'kubernetes.io/dockerconfigjson',
              'data': {'.dockerconfigjson': encoded}}
    subprocess.run(['kubectl', 'apply', '--server-side',
                    '--field-manager=rdma-registry-setup', '-f', '-'],
                   input=json.dumps(secret), text=True, check=True)
