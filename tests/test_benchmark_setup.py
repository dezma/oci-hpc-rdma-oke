"""Exercise the Kubernetes and registry checks without a cluster or account."""
import base64
import io
import json
import os
from pathlib import Path
import runpy
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from app.benchmark_setup import workload_access
from app.config import Settings, load_settings

ROOT=Path(__file__).resolve().parents[1]
DIGEST='sha256:'+'a'*64
HOST='fra.ocir.io'
IMAGE=f'{HOST}/tenant/hpc-benchmarks@{DIGEST}'


class AccessChecks(unittest.TestCase):
    def provider(self, ns='hpc-workloads', secret='', phase='Active', kind='kubernetes.io/dockerconfigjson', rc=0):
        calls=[]
        def read(args, **kw):
            self.assertFalse(kw['check'])
            self.assertIn('--ignore-not-found=true',args)
            self.assertIn('--request-timeout=8s',args)
            calls.append(args)
            self.assertIn(args[-1],('jsonpath={.type}','jsonpath={.status.phase}'))
            return SimpleNamespace(returncode=rc,stdout=kind if args[-1]=='jsonpath={.type}' else phase)
        return SimpleNamespace(s=Settings(workload_namespace=ns,rdma_image_pull_secret=secret),kubectl=read,calls=calls)

    def test_private_project_images_on_either_pool_use_the_correct_namespace(self):
        for ns in ('rdma-workloads','hpc-workloads'):
            for repo in ('hpc-benchmarks','hpc-science'):
                for network in ('standard','rdma'):
                    p=self.provider(ns); cache=set()
                    for _ in range(2):
                        self.assertEqual(workload_access(p,f'{HOST}/tenant/{repo}@{DIGEST}',network,cache),'ocir-pull')
                    self.assertEqual(len(p.calls),2)
                    self.assertEqual(p.calls[0][:3],['get','namespace',ns])
                    self.assertEqual(p.calls[1][:5],['-n',ns,'get','secret','ocir-pull'])

    def test_explicit_secret_and_external_public_rdma_images(self):
        self.assertEqual(workload_access(self.provider(secret='team.pull'),'example.invalid/team/build@'+DIGEST,'rdma'),'team.pull')
        p=self.provider()
        self.assertEqual(workload_access(p,'example.invalid/team/build@'+DIGEST,'rdma'),'')
        self.assertEqual(len(p.calls),1)

    def test_access_failures_stop_review_and_are_not_cached(self):
        for kw,reason in (({'phase':''},'namespace .* is missing'),({'phase':'Terminating'},'Terminating'),
                          ({'rc':1},'Cannot verify'),({'kind':''},'Pull secret .* missing'),({'kind':'Opaque'},'not a Docker registry')):
            cache=set()
            with self.subTest(kw=kw), self.assertRaisesRegex(ValueError,reason):
                workload_access(self.provider(**kw),IMAGE,'rdma',cache)
            self.assertFalse(cache)

    def test_release_digest_uses_anonymous_pulls_on_standard_nodes(self):
        released = 'ghcr.io/example/science@'+DIGEST
        p = self.provider(kind='')
        with patch('app.benchmark_setup.read_images', return_value={'science': released}):
            self.assertEqual(workload_access(p, released, 'standard'), '')
            self.assertEqual(len(p.calls), 1)
            with self.assertRaisesRegex(ValueError, 'Pull secret .* missing'):
                workload_access(p, IMAGE, 'standard')

    def test_old_live_config_keeps_namespace(self):
        with tempfile.TemporaryDirectory() as path:
            config=Path(path)/'config'
            with patch.dict(os.environ,{'HPC_CONTROL_CONFIG':str(config),'HPC_CONTROL_RDMA_CONFIG':path+'/overrides'}):
                self.assertEqual(load_settings().workload_namespace,'hpc-workloads')
                config.write_text('{"mode":"live","cluster_id":"original"}')
                self.assertEqual(load_settings().workload_namespace,'rdma-workloads')
                config.write_text('{"mode":"live","workload_namespace":"hpc-workloads"}')
                self.assertEqual(load_settings().workload_namespace,'hpc-workloads')


class RegistryHelper(unittest.TestCase):
    def run_helper(self, fail, host=HOST):
        helper=ROOT/'provisioning/create-pull-secrets.py'
        calls=[];inputs=iter([host,'tenant/Default/testuser'])
        def open_tty(name,mode):
            self.assertEqual(name,'/dev/tty')
            return io.StringIO(next(inputs)+'\n' if mode=='r' else '')
        def run(args,**kw):
            if args[0]=='skopeo':
                authfile=Path(args[args.index('--authfile')+1]); raw=authfile.read_bytes()
                self.assertEqual(stat.S_IMODE(authfile.stat().st_mode),0o600)
                self.assertEqual(args[-1],'docker://'+IMAGE)
                self.assertEqual(json.loads(raw)['auths'][HOST]['auth'],base64.b64encode(b'tenant/Default/testuser:fixture-token').decode())
                calls.append(('manifest',authfile,raw))
                return SimpleNamespace(returncode=int(fail),stderr='Unauthorized: fixture-token' if fail else '')
            self.assertEqual(args[0],'kubectl')
            s=json.loads(kw['input'])
            self.assertEqual(s['metadata'],{'name':'ocir-pull','namespace':'rdma-workloads'})
            self.assertEqual(base64.b64decode(s['data']['.dockerconfigjson']),calls[0][2])
            calls.append(('apply',))
        opts=['helper','--workload-only','--namespace','rdma-workloads','--verify-image',IMAGE]
        with patch.object(sys,'argv',opts),patch('builtins.open',open_tty),patch('getpass.getpass',return_value='fixture-token'),patch('subprocess.run',run),patch('sys.stdout',new_callable=io.StringIO) as out:
            if fail or host!=HOST:
                with self.assertRaises(SystemExit) as error:
                    runpy.run_path(str(helper),run_name='__main__')
                self.assertIn('No secret was changed',str(error.exception))
                self.assertNotIn('fixture-token',str(error.exception))
            else:
                runpy.run_path(str(helper),run_name='__main__')
            self.assertNotIn('fixture-token',out.getvalue())
        if calls:self.assertFalse(calls[0][1].exists())
        return [c[0] for c in calls]

    def test_exact_manifest_checked_before_mutation(self):
        self.assertEqual(self.run_helper(False),['manifest','apply'])
        self.assertEqual(self.run_helper(True),['manifest'])
        self.assertEqual(self.run_helper(False,'wrong.ocir.io'),[])
