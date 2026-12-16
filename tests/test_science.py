import sys
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'workloads/science'))
import run as bench
import case


class ScienceTest(unittest.TestCase):
    def test_claims_and_selected_nodes(self):
        args=SimpleNamespace(namespace='hpc-workloads',ranks=2,image='image',pf='ens800f0np0')
        for path in ('rdma','tcp','local'):
            objects=list(bench.objects(args,'trial',['a','b'],path))
            self.assertEqual(sum(x['kind']=='ResourceClaim' for x in objects),2 if path=='rdma' else 0)
            pods=[x['spec'] for x in objects if x['kind']=='Pod']
            for node,pod in zip(['a','b'],pods):
                self.assertEqual(pod['affinity']['nodeAffinity']['requiredDuringSchedulingIgnoredDuringExecution']['nodeSelectorTerms'][0]['matchFields'][0]['values'],[node])
                self.assertEqual('resourceClaims' in pod,path=='rdma')

    def test_reject_wrong_data_path_or_placement(self):
        log='BENCH_RANK 0 a\nBENCH_RANK 1 b\ninter-node cfg#1 tag(rc_mlx5/mlx5_2:1)\nLoop time of 2.4 on 2 procs for 100 steps with 55296 atoms'
        self.assertEqual(bench.result(log,'copper','rdma',['a','b'],1,100,1),2.4)
        for bad in [log.replace('1 b','1 a'),log.replace('rc_mlx5','tcp'),log.replace('55296','100')]:
            with self.assertRaises(ValueError): bench.result(bad,'copper','rdma',['a','b'],1,100,1)

    def test_ucx_113_endpoint_evidence(self):
        for path, lane in [('rdma','rc_mlx5/mlx5_2:1'), ('tcp','tcp/eth0')]:
            base = ('BENCH_RANK 0 a\nBENCH_RANK 1 b\n'
                    'Loop time of 2.4 on 2 procs for 100 steps with 55296 atoms\n')
            self.assertEqual(bench.result(base+'ep_cfg[2]: tag('+lane+')', 'copper', path, ['a','b'], 1, 100, 1), 2.4)
            for bad in ['ep_cfg[0]: tag(self/memory0 '+lane+')', 'UCX_NET_DEVICES='+lane]:
                with self.assertRaises(ValueError):
                    bench.result(base+bad, 'copper', path, ['a','b'], 1, 100, 1)

    def test_foam_mesh_and_timing(self):
        with tempfile.TemporaryDirectory() as d, patch.object(case.subprocess,'run') as run:
            root=Path(d)/'case'
            case.prepare('cavity',3,6,200,root)
            self.assertIn('(384 128 1)',(root/'system/blockMeshDict').read_text())
            self.assertEqual(run.call_count,2)
        log='BENCH_RANK 0 a\nBENCH_RANK 1 a\nTime = 0.1\nEnd\nBENCH_SOLVER_SECONDS 0 1.25\nBENCH_SOLVER_SECONDS 1 1.5'
        self.assertEqual(bench.result(log,'cavity','local',['a'],2,200,1),1.5)

    def test_efficiency(self):
        rows=[dict(app='cavity',mode='strong',nodes=n,transport=t,seconds=s,status='passed') for n,t,s in [(1,'local',12),(2,'tcp',10),(2,'rdma',8)]]
        with tempfile.TemporaryDirectory() as d:
            bench.report(Path(d),rows)
            contents=(Path(d)/'report.html').read_text()
            self.assertIn('75.0%',contents)
            self.assertIn('1.25×',contents)

    def test_balanced_mesh_and_binding_evidence(self):
        with tempfile.TemporaryDirectory() as d, patch.object(case.subprocess,'run'):
            root=Path(d)/'case'
            case.prepare('cavity',1,8,10,root,partition='balanced')
            text=(root/'system/decomposeParDict').read_text()
            self.assertTrue('n (2 4 1)' in text or 'n (4 2 1)' in text)
        metrics={'ranks':[('0','worker-a'),('1','worker-a'),('2','worker-b')], 'cpu_lists':{'0':'1,5','1':'2,6','2':'1,5'}}
        bench.verify_binding(metrics)
        with self.assertRaisesRegex(ValueError,'distinct'):
            bench.verify_binding(dict(metrics,cpu_lists={'0':'1-4','1':'4-6','2':'1'}))
        with self.assertRaisesRegex(ValueError,'not reported'):
            bench.verify_binding(dict(metrics,cpu_lists={}))

    def test_transport_must_use_the_requested_device(self):
        log='BENCH_RANK 0 a\nBENCH_RANK 1 b\ninter-node cfg#1 tag(rc_mlx5/mlx5_2:1)\nLoop time of 2 on 2 procs for 1 steps with 55296 atoms'
        self.assertEqual(bench.result(log,'copper','rdma',['a','b'],1,1,1,'mlx5_2:1'),2)
        with self.assertRaisesRegex(ValueError,'UCX lane'):
            bench.result(log,'copper','rdma',['a','b'],1,1,1,'mlx5_1:1')
