"""Read-only checks shared by science and CPU inference before a run is queued."""
import re
import subprocess

from .release_images import read_images


def workload_access(provider, image, network, cache=None):
    settings = provider.s
    ns = settings.workload_namespace
    host = image.split('/', 1)[0].lower()
    ocir = host.endswith('.ocir.io') or (
        host.startswith(('ocir.', 'artifacts.')) and host.endswith('.oci.oraclecloud.com'))
    secret = settings.rdma_image_pull_secret or ('ocir-pull' if standard_or_private(network, ocir, image) else '')
    if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', ns):
        raise ValueError('Invalid workload namespace in the operator configuration.')
    if secret and (len(secret) > 253 or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part)
                                                for part in secret.split('.'))):
        raise ValueError('Invalid Kubernetes image pull secret name in the operator configuration.')
    if image in read_images().values():
        secret = ''
    key = (ns, secret)
    if cache is not None and key in cache:
        return secret

    def read(args, field, label):
        try:
            result = provider.kubectl([*args, '--ignore-not-found=true', '--request-timeout=8s',
                                      '-o', 'jsonpath={.' + field + '}'], check=False, timeout=12)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError(f'Could not check {label}. Check the operator connection to Kubernetes and retry.') from exc
        if result.returncode:
            raise ValueError(f'Cannot verify {label}. Check the operator kubeconfig, Kubernetes read access and connectivity.')
        return result.stdout.strip()

    phase = read(['get', 'namespace', ns], 'status.phase', 'workload namespace ' + ns)
    if not phase:
        raise ValueError(f'Workload namespace {ns} is missing. In the intended cluster, have an authorized user run '
                         f'kubectl create namespace {ns}, then configure the image pull secret there before retrying.')
    if phase != 'Active':
        raise ValueError(f'Workload namespace {ns} is {phase}; wait for an active workspace before running trials.')
    if secret:
        kind = read(['-n', ns, 'get', 'secret', secret], 'type', f'pull secret {ns}/{secret}')
        if not kind:
            raise ValueError(f'Pull secret {ns}/{secret} is missing. Create the registry secret in {ns} '
                             'with read access to the benchmark image, then review the run again.')
        if kind not in {'kubernetes.io/dockerconfigjson', 'kubernetes.io/dockercfg'}:
            raise ValueError(f'{ns}/{secret} is not a Docker registry pull secret. Check its name and type.')
    if cache is not None:
        cache.add(key)
    return secret


def standard_or_private(network, ocir, image):
    # Standard workers already default to ocir-pull. On RDMA use it for the two project
    # repositories without changing how external/public images or explicit secrets work.
    repository = image.partition('/')[2].partition('/')[2].partition('@')[0]
    return network == 'standard' or (ocir and repository in {'hpc-benchmarks', 'hpc-science'})
