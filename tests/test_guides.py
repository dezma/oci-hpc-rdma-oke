"""Executable guide checks for setup commands and documentation links."""
import ast
import json
import os
from pathlib import Path
import re
import select
import subprocess
import time
ROOT=Path(__file__).resolve().parents[1]


def test_guide_commands_parse_and_local_links_resolve():
    for name in ['README.md', 'CONTRIBUTING.md', 'SECURITY.md', *[str(p.relative_to(ROOT)) for p in (ROOT/'docs').glob('*.md')]]:
        path=ROOT/name;text=path.read_text()
        assert text.count('```')%2==0
        for block in re.findall(r'```bash\n(.*?)```',text,re.S):
            result=subprocess.run(['bash','-n'],input=block,text=True,capture_output=True)
            assert result.returncode==0,(name,result.stderr)
        for code in re.findall(r"<<'PY'\n(.*?)\nPY",text,re.S):ast.parse(code)
        for link in re.findall(r'\]\(([^)]+)\)',text):
            if not link.startswith(('http:', 'https:')):
                relative, _, anchor = link.partition('#')
                target = path.parent / relative if relative else path
                assert target.is_file(), (name, link)
                if anchor:
                    prose = re.sub(r'^```[^\n]*\n.*?^```[^\n]*$', '', target.read_text(), flags=re.M|re.S)
                    headings = re.findall(r'^#{1,6}\s+(.+)$', prose, re.M)
                    ids = {re.sub(r'[^\w -]', '', h.lower()).replace(' ', '-') for h in headings}
                    assert anchor in ids, (name, link)


def test_rdma_image_table_maps_each_release_to_an_importable_oci_file():
    readme = (ROOT / 'docs/CUSTOM-IMAGES.md').read_text()
    for ubuntu, release in [('24.04', 'ubuntu-noble'), ('22.04', 'ubuntu-jammy')]:
        row = next(line for line in readme.splitlines() if line.startswith(f'| Ubuntu {ubuntu} HPC'))
        link = re.search(r'\]\((https://[^)]+)\)', row)
        assert link and link.group(1).endswith('.oci')
        assert f'Ubuntu-{ubuntu}-' in link.group(1).rsplit('/', 1)[-1]
        assert f'`{release}`' in row


def test_registry_prompt_works_in_a_terminal_without_exposing_password(tmp_path):
    import pty
    block=(ROOT/'provisioning/create-pull-secrets.py').read_text()
    # Replace kubectl with a local recorder; no cluster or credentials used.
    stub=tmp_path/'kubectl'
    stub.write_text('#!/usr/bin/env python3\nimport json,sys,pathlib\ns=json.load(sys.stdin)\nassert s["type"]=="kubernetes.io/dockerconfigjson"\npathlib.Path('+repr(str(tmp_path))+' , s["metadata"]["namespace"]+".json").write_text(json.dumps(s))\nprint("secret configured")\n')
    stub.chmod(0o755)
    script=tmp_path/'run.sh';script.write_text("python3 - <<'PY'\n"+block+"\nPY\n")
    pid,fd=pty.fork()
    if pid==0:
        os.environ['PATH']=str(tmp_path)+os.pathsep+os.environ['PATH']
        os.execv('/bin/bash',['bash',str(script)])
    output=b'';sent=0;deadline=time.monotonic()+10
    prompts=[b'Registry host (no https, e.g fra.ocir.io): ',b'Registry username (namespace/[domain/]username): ',b'Registry auth token/password (OCI auth token, not Console password): ']
    answers=[b'example.invalid\n',b'namespace/test-user\n',b'NOT_A_REAL_SECRET_987\n']
    try:
        while time.monotonic()<deadline:
            readable,_,_=select.select([fd],[],[],0.1)
            if readable:
                try:data=os.read(fd,4096)
                except OSError:break
                if not data:break
                output+=data
            if sent<len(prompts) and prompts[sent] in output:
                os.write(fd,answers[sent]);sent+=1
        result,status=os.waitpid(pid,os.WNOHANG)
        if not result:
            os.kill(pid,9);os.waitpid(pid,0);raise AssertionError('Interactive guide timed out')
        assert os.waitstatus_to_exitcode(status)==0,output.decode()
        assert b'NOT_A_REAL_SECRET_987' not in output
        assert (tmp_path/'hpc-workloads.json').exists()
        assert (tmp_path/'oke-rdma-diagnostics.json').exists()
    finally:os.close(fd)


def test_documented_service_names_match_bootstrap():
    template=(ROOT/'terraform/operator/cloud-init.sh.tftpl').read_text()
    for name in ['OPERATOR-VM.md','UI.md']:
        text=(ROOT/'docs'/name).read_text()
        for unit in re.findall(r'oke-hpc-control(?:-[a-z]+)?(?:\.service)?',text):
            if unit.endswith('.service'):assert unit in template
        assert 'status oke-hpc-control --' not in text


def test_one_registry_walkthrough_serves_standard_and_rdma_routes():
    docs = ROOT / 'docs'
    assert all(p.name in (docs/'README.md').read_text() for p in docs.glob('*.md') if p.name != 'README.md')
    anchor = 'IMAGE-PULL-SECRET.md#prepare-images-and-pull-secrets'
    for path in (ROOT / 'README.md', docs / 'UI.md'):
        assert anchor in path.read_text()
    terminal = (docs / 'IMAGE-PULL-SECRET.md').read_text()
    registry = re.search(r'^## Prepare images and pull secrets\n(.*?)(?=^## |\Z)', terminal, re.M | re.S).group(1)
    helper = 'provisioning/create-pull-secrets.py'
    assert (ROOT / helper).is_file() and (ROOT / 'workloads/standard-namespace.yaml').is_file()
    for command in ('oke-hpc build tools', 'oke-hpc publish tools', helper + ' --workload-only',
                    '/opt/oke-hpc-control/project/' + helper, 'kubectl -n "$WORK_NS" get secret',
                    'kubectl -n oke-rdma-diagnostics get secret', '--verify-image', 'oke-hpc namespace'):
        assert command in registry


def test_operator_first_login_points_to_a_shipped_guide():
    output = (ROOT/'terraform/outputs.tf').read_text()
    template = (ROOT/'terraform/operator/cloud-init.sh.tftpl').read_text()
    relative = re.search(r'local_guide\s*=\s*"/opt/oke-hpc-control/project/([^"]+)"', output)[1]
    assert (ROOT/relative).is_file() and relative in template


def test_existing_repository_example_only_publishes_after_namespace_lookup():
    terminal = (ROOT/'docs/IMAGE-PULL-SECRET.md').read_text()
    example = re.search(r'^#### Publish to an existing repository\n.*?^```bash\n(.*?)^```',
                        terminal, re.M | re.S)[1]
    # Exercise the actual copy/paste block with an operator from another tenancy.
    shell = r'''lookup_status=$1
oci() {
  [[ "$*" == 'os ns get --auth instance_principal --region eu-frankfurt-1 --query data --raw-output' ]] || return 64
  [[ "$lookup_status" == 0 ]] || return "$lookup_status"
  printf '%s\n' sampletenant
}
oke-hpc() { printf '%s\n' "$@"; }
'''
    def run(status):
        return subprocess.run(['bash','-uc',shell + example,'bash',str(status)],
                              input="eu-frankfurt-1\nfra.ocir.io\n",capture_output=True,text=True)
    ok=run(0)
    assert ok.returncode == 0 and ok.stdout.splitlines() == [
        'publish','inference','fra.ocir.io/sampletenant/hpc-benchmarks']
    failed=run(37)
    assert failed.returncode == 37 and not failed.stdout
