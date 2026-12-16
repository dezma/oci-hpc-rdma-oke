"""Exercise worker first boot against synthetic Oracle Linux disk layouts."""
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
BOOT = ROOT / 'terraform/operator/managed-oracle-worker.sh.tftpl'
GIB = 1024**3


def test_all_standard_pool_entry_points_ship_the_bootstrap():
    assert BOOT.read_bytes() == (ROOT / 'profiles/standard-pool' / BOOT.name).read_bytes()
    assert BOOT.name in (ROOT / 'profiles/standard-pool/main.tf').read_text()
    assert BOOT.name in (ROOT / 'terraform/locals.tf').read_text()
    for name, flag in [('oke.tf', 'local.rdma_enabled'), ('workload-pools.tf', 'each.value.rdma')]:
        assert flag + ' ? base64encode(local.managed_node_cloud_init) : local.standard_worker_user_data' in (ROOT / 'terraform' / name).read_text()


@pytest.mark.parametrize('disk,start,end,should_grow,should_join', [
    (100, 30, 83, True, True),
    (100, 83, 83, False, True),
    (50, 33, 33, False, True),
    (100, 30, 30, True, False),
])
def test_oracle_worker_checks_root_before_registration(tmp_path, disk, start, end, should_grow, should_join):
    def stub(name, code):
        path = tmp_path / name
        path.write_text('#!/bin/bash\nset -eu\n' + code)
        path.chmod(0o700)

    (tmp_path / 'size').write_text(str(start * GIB))
    stub('findmnt', 'echo /dev/dm-0')
    stub('readlink', 'echo /dev/dm-0')
    stub('lsblk', f'''case "${{!#}}" in
      /dev/dm-0) printf '/dev/dm-0 lvm\\n/dev/sda3 part\\n/dev/sda disk\\n' ;;
      /dev/sda) printf '/dev/sda disk {disk*GIB}\\n/dev/sda1 part {2*GIB}\\n/dev/sda3 part {45*GIB}\\n' ;;
      /dev/sda3) printf '/dev/sda3 part {45*GIB}\\n/dev/dm-0 lvm {start*GIB}\\n/dev/dm-1 lvm {15*GIB}\\n' ;;
      *) exit 1 ;;
    esac''')
    stub('df', 'if [[ $1 == -B1 ]]; then echo Size; cat "$WORK/size"; fi')
    stub('growfs', f'test "$1" = -y; touch "$WORK/grew"; echo {end*GIB} > "$WORK/size"')
    stub('curl', '''printf '%s\\n' 'touch "$WORK/registered"' | base64''')
    script = BOOT.read_text().replace('/usr/libexec/oci-growfs', str(tmp_path / 'growfs')).replace('/run/oke-worker-init.', str(tmp_path / 'oke-worker-init.'))
    env = dict(os.environ, WORK=str(tmp_path), PATH=str(tmp_path) + os.pathsep + os.environ['PATH'])
    result = subprocess.run(['bash'], input=script, text=True, env=env, capture_output=True)
    assert (result.returncode == 0) == should_join, (result.stdout, result.stderr)
    assert (tmp_path / 'registered').exists() == should_join
    assert (tmp_path / 'grew').exists() == should_grow
