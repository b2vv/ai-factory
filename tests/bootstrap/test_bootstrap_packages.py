"""A component that became a package: bootstrap and the setup table drop its name and print the package step."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tools'))
import bootstrap_host as host  # noqa: E402
import host_detect  # noqa: E402
kit = host.kit


class RetiredComponents(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve(); self.root = self.base / 'toolkit'
        package = self.base / 'package'; package.mkdir()
        files = {'a.md': 'core', 'b.md': 'gone', 'c.md': 'kept'}
        for name in files:
            (package / name).write_text(name)
        digest = lambda n: kit.digest((package / n).read_bytes())
        (package / 'release-manifest.json').write_bytes(kit.encode({
            'schema_version': 2, 'version': '1', 'components': {c: {} for c in files.values()},
            'files': [{'path': n, 'component': c, 'sha256': digest(n)} for n, c in files.items()]}))
        (package / 'checksums.sha256').write_text(''.join('%s  %s\n' % (digest(n), n) for n in [*files, 'release-manifest.json']))
        kit.apply(package, self.root, ['gone', 'kept'], kit.plan(package, self.root, ['gone', 'kept'])['plan_id'])
        for module in {kit, host_detect.kit}:
            patcher = patch.object(module, 'RETIRED', ('gone',)); patcher.start(); self.addCleanup(patcher.stop)

    def phase1(self, **options):
        args = SimpleNamespace(**{**dict(home=self.base, kit=self.root, source=ROOT, agents=None, apply=False,
                                         preview_id=None, exclusive_window=False, python=sys.executable), **options})
        requested = []
        steps = {s: (lambda a, ctx: requested.append(ctx['components']) or 'NOOP') for s in host.STEPS}
        out = io.StringIO()
        with patch.object(host, 'preflight', lambda a: ([], 'installed')), patch.object(host, 'collect_inputs', lambda a: {}), \
                patch.object(host, 'STEP_FUNCS', steps), contextlib.redirect_stdout(out):
            self.assertEqual(host.phase1(args), 0)
        return json.loads(out.getvalue()), requested

    def test_bootstrap_drops_the_name_and_prints_the_step(self):
        step = [kit.package_step('gone')]
        preview, _ = self.phase1()
        self.assertEqual(preview['packages'], step)
        applied, requested = self.phase1(apply=True, preview_id=preview['preview_id'], exclusive_window=True)
        self.assertEqual(applied['packages'], step)
        self.assertEqual(requested[0], ['core', 'kept', 'skills'])
        for module in {kit, host_detect.kit}:
            module.RETIRED = ()  # the patcher restores it
        self.assertNotIn('packages', self.phase1()[0])
        self.assertEqual(host.selection(self.root), ['core', 'gone', 'kept', 'skills'])

    def test_setup_table_prints_the_step(self):
        survey = host_detect.Survey(self.base, self.root, [], None)
        survey.kit()
        row, = survey.rows
        self.assertEqual(row['state'], 'OUTDATED')
        self.assertIn('component gone is a package now', row['reason'])
        self.assertIn('--package gone', row['reason'])


if __name__ == '__main__':
    unittest.main()
