"""An in-place update can be built separately and a bad build leaves the last ZIP usable."""
import hashlib
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import zipfile


class OperatorArchiveTest(unittest.TestCase):
    def test_offline_build_and_rejected_stale_source(self):
        script = Path(__file__).resolve().parents[1] / 'provisioning/package-release.py'
        spec = importlib.util.spec_from_file_location('release', script)
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / 'dist'
            output.mkdir()
            (output / 'SHA256SUMS').write_text('existing ORM checksums')
            for name, data in {
                'VERSION': '2.12.2',
                'RELEASE.json': 'existing release metadata',
                'README.md': 'start',
                **{guide: 'shared procedure' for guide in release.GUIDES},
                'docs/UI.md': 'browser',
                'docs/OPERATOR-VM.md': 'terminal',
                'docs/oci-hpc-arc.png': 'diagram',
                'provisioning/update-operator.sh': 'exit 0',
                'control/web/index.html': 'app',
                'workloads/science/run.py': 'pass',
                'control/web/local-debug.js': 'unreleased',
                'admin.token': 'synthetic test data',
            }.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(data)
            manifest = {
                'installed': {'web/index.html': [], 'science/run.py': [None]},
                'replacement': {k: hashlib.sha256(v).hexdigest() for k, v in
                                [('web/index.html', b'app'), ('science/run.py', b'pass')]},
            }
            (root / 'provisioning/operator-update.json').write_text(json.dumps(manifest))
            archive, = release.build(root, output, 'operator')
            with zipfile.ZipFile(archive) as z:
                names = {n.removeprefix(archive.stem + '/') for n in z.namelist()}
                self.assertEqual(names, {'provisioning/update-operator.sh', 'provisioning/operator-update.json',
                                         'README.md', *release.GUIDES, 'docs/oci-hpc-arc.png',
                                         'control/web/index.html', 'workloads/science/run.py'})
            original = archive.read_bytes()
            self.assertEqual(archive.with_suffix('.zip.sha256').read_text().split()[0],
                             hashlib.sha256(original).hexdigest())
            (root / 'workloads/science/run.py').write_text('stale')
            with self.assertRaisesRegex(ValueError, 'science/run.py'):
                release.build(root, output, 'operator')
            self.assertEqual(archive.read_bytes(), original)
            self.assertEqual((root / 'RELEASE.json').read_text(), 'existing release metadata')
            self.assertEqual((output / 'SHA256SUMS').read_text(), 'existing ORM checksums')
