from app import benchmark_api as api

def test_name_uses_saved_metadata_and_utc():
    rid = 'abcdef01' * 4
    meta = dict(created=0, apps=['cavity'], config=dict(shape='BM.Example', sizes=[1,2], modes=['weak']))
    assert api.csv_filename(meta,rid) == 'openfoam-cavity-weak-1-2w_BM.Example_19700101T000000Z_abcdef01.csv'
    pools = [dict(config=dict(shape='VM.'+k,sizes=[1,2])) for k in ['C','B','A']]
    meta.update(kind='science-pools',config=dict(goal='strong',pools=pools))
    assert '3pools-VM.A+VM.B+1more' in api.csv_filename(meta,rid)
    meta.update(kind='pool-comparison',config=dict(mode='vendor-q8',pools=[p['config'] for p in pools]))
    assert api.csv_filename(meta,rid).startswith('inference-vendor-q8_3pools-VM.A+VM.B+1more_')
    assert 'shape-unknown_imported-' in api.csv_filename(dict(created=0, imported=True),rid)
