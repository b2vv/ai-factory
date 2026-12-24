"""A package beside the core: its own required component, its own root, and no way onto another package's root."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[2] / 'tools'
spec = importlib.util.spec_from_file_location('kit', TOOLS / 'kit.py')
k = importlib.util.module_from_spec(spec); spec.loader.exec_module(k)


class PackageRoots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        # The core release also carries a component named like the package, as kits before the split do.
        self.core = self.release('core-1', {'core': {'required': True}, 'sample': {'dependencies': ['core']}},
                                 {'core.md': 'core', 'old/sample.md': 'sample'})
        self.sample = self.release('sample-1', {'sample': {'required': True}}, {'sample.md': 'sample'})
        self.kit_root, self.sample_root = self.base / 'home/toolkit', self.base / 'home/toolkit-packages/sample'

    def release(self, folder, components, files, version='1'):
        """`files` belong to the first component, those under old/ to `sample`."""
        root = self.base / folder; root.mkdir()
        rows = []
        for name, text in files.items():
            path = root / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text)
            rows.append({'path': name, 'component': 'sample' if name.startswith('old/') else next(iter(components)),
                         'sha256': k.digest(path.read_bytes())})
        (root / 'release-manifest.json').write_bytes(k.encode(
            {'schema_version': 2, 'version': version, 'components': components, 'files': rows}))
        (root / 'checksums.sha256').write_text(''.join(
            '%s  %s\n' % (k.digest((root / n).read_bytes()), n) for n in [*files, 'release-manifest.json']))
        return root

    def cli(self, *args):
        done = subprocess.run([sys.executable, '-I', '-B', str(TOOLS / 'kit.py'), *map(str, args)],
                              capture_output=True, text=True, timeout=60)
        return done.returncode, json.loads(done.stdout)

    def run_cli(self, action, root, *args):
        code, out = self.cli(action, '--root', root, *args)
        self.assertEqual((code, out['status']), (0, 'PLANNED'), out)
        code, out = self.cli(action, '--root', root, *args, '--execute', '--exclusive-window', '--plan-id', out['plan_id'])
        self.assertEqual(code, 0, out)
        return out

    def install_both(self):
        self.core_tx = self.run_cli('install', self.kit_root, '--package', self.core, '--component', 'sample')['transaction']
        self.sample_tx = self.run_cli('install', self.sample_root, '--package', self.sample)['transaction']

    def snapshot(self):
        return {str(p.relative_to(self.base)): p.read_bytes()
                for p in self.base.rglob('*') if p.is_file() and p.name != 'lock'}

    def test_package_life_cycle_in_its_own_root(self):
        self.install_both()
        self.assertEqual(k.current(self.sample_root)['components'], ['sample'])
        newer = self.release('sample-2', {'sample': {'required': True}}, {'sample.md': 'newer', 'extra.md': 'x'}, '2')
        kit_before = {n: d for n, d in self.snapshot().items() if n.startswith('home/toolkit/')}
        tx = self.run_cli('update', self.sample_root, '--package', newer)['transaction']
        self.assertEqual((self.sample_root / 'sample.md').read_text(), 'newer')
        self.run_cli('rollback', self.sample_root, '--transaction', tx)
        self.assertEqual((self.sample_root / 'sample.md').read_text(), 'sample')
        self.assertFalse((self.sample_root / 'extra.md').exists())
        self.assertEqual(kit_before, {n: d for n, d in self.snapshot().items() if n.startswith('home/toolkit/')})

    def test_wrong_root_is_refused_in_both_directions(self):
        self.install_both()
        for registration in (None, 'capture-registration.json', 'instruction-registration.json'):
            for root, package, component in ((self.kit_root, self.sample, 'sample'), (self.sample_root, self.core, 'sample'),
                                             (self.sample_root, self.core, 'core')):
                marker = root / k.STATE / registration if registration else None
                if marker:
                    marker.write_text('{}'); marker.chmod(0o600)
                before = self.snapshot()
                for action in ('plan', 'install', 'update'):
                    for extra in ((), ('--execute', '--exclusive-window', '--plan-id', '0' * 64)):
                        with self.subTest(registration=registration, root=root.name, action=action, extra=bool(extra)):
                            code, out = self.cli(action, '--root', root, '--package', package, '--component', component, *extra)
                            self.assertEqual((code, out['status']), (1, 'BLOCKED'))
                            self.assertRegex(out['reason'], '^WRONG_ROOT: ')
                self.assertEqual(before, self.snapshot())
                if marker:
                    marker.unlink()

    def test_rollback_never_reaches_another_root(self):
        self.install_both()
        before = self.snapshot()
        for root, tx in ((self.kit_root, self.sample_tx), (self.sample_root, self.core_tx)):
            code, out = self.cli('rollback', '--root', root, '--transaction', tx)
            self.assertEqual((code, out['status']), (1, 'BLOCKED'))
            # A receipt copied into the other root is refused too.
            other = self.sample_root if root == self.kit_root else self.kit_root
            copied = root / k.STATE / 'receipts' / (tx + '.json')
            copied.write_bytes((other / k.STATE / 'receipts' / (tx + '.json')).read_bytes()); copied.chmod(0o600)
            code, out = self.cli('rollback', '--root', root, '--transaction', tx)
            self.assertEqual((code, out['reason'].split(':')[0]), (1, 'INVALID_TRANSACTION'))
            copied.unlink()
        self.assertEqual(before, self.snapshot())

    def test_edited_installed_manifest_is_a_local_edit(self):
        self.install_both()
        path = self.kit_root / 'release-manifest.json'
        data = json.loads(path.read_text()); data['components'] = {'sample': {'required': True}}
        path.write_bytes(k.encode(data))
        with self.assertRaisesRegex(ValueError, 'local edit or unmanaged collision'):
            k.plan(self.sample, self.kit_root)

    def test_required_component(self):
        for components, expected in (({'core': {}}, 'core'), ({'core': {'required': True}, 'x': {'required': False}}, 'core'),
                                     ({'x': {'required': True}}, 'x'), ({'x': {}}, 'core')):
            self.assertEqual(k.required_component({'components': components}), expected)
        with self.assertRaises(ValueError):
            k.required_component({'components': {'core': {'required': True}, 'x': {'required': True}}})
        # Nothing marked and no core: refused as before.
        with self.assertRaisesRegex(ValueError, 'unknown component'):
            k.payload(self.release('unmarked', {'x': {}}, {'a.md': 'a'}), [])

    def test_retired_component_names_its_package(self):
        with patch.object(k, 'RETIRED', ('gone',)):
            with self.assertRaises(ValueError) as caught:
                k.plan(self.core, self.kit_root, ['gone'])
            reason = k.blocked_reason(caught.exception)
            self.assertRegex(reason, '^COMPONENT_IS_A_PACKAGE: .*--package gone.*<kit>-packages/gone')
            # The package itself may use the name.
            gone = self.release('gone-1', {'gone': {'required': True}}, {'a.md': 'a'})
            self.assertEqual(k.plan(gone, self.base / 'gone-root')['components'], ['gone'])
            with self.assertRaisesRegex(ValueError, '^unknown component$'):
                k.plan(self.core, self.kit_root, ['other'])


if __name__ == '__main__':
    unittest.main()
