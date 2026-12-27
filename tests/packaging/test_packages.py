"""Packages in the checkout: export, views and verification, on a small synthetic package."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'tools'), str(Path(__file__).resolve().parent)]
import export_release as e  # noqa: E402
import kit  # noqa: E402
import package_view as pv  # noqa: E402
import verify_release  # noqa: E402
import shared_commit  # noqa: E402
import test_export  # noqa: E402


class Packages(unittest.TestCase):
    def setUp(self):
        test_export.Export.setUp(self)  # self.root: a valid core checkout; self.base beside it
        self.shared = self.root / e.SHARED
        self.shared.parent.mkdir(); self.shared.write_bytes((ROOT / e.SHARED).read_bytes())
        self.inventory(self.root, {'core': {}}, ['hello.txt', e.ARCHIVE, e.SHARED])
        self.core_before = e.collect(self.root)
        self.folder = self.root / 'packages/sample'
        (self.folder / 'docs').mkdir(parents=True)
        (self.folder / 'docs/a.md').write_text('See [the readme](../README.md).\n')
        (self.folder / 'README.md').write_text('Sample package\n')
        self.package()

    def inventory(self, folder, components, names):
        digest = lambda n: kit.digest(((self.root if n == e.SHARED else folder) / n).read_bytes())
        rows = [{'path': n, 'sha256': digest(n), 'component': next(iter(components))} for n in names]
        (folder / 'release-manifest.json').write_bytes(kit.encode(
            {'schema_version': 2, 'version': '1.0.0', 'components': components, 'files': rows}))
        (folder / 'checksums.sha256').write_text(''.join('%s  %s\n' % (digest(n), n) for n in [*names, 'release-manifest.json']))

    def package(self, components=None, names=('README.md', 'docs/a.md', e.SHARED)):
        self.inventory(self.folder, components or {'sample': {'required': True}}, list(names))

    def test_package_export_carries_the_shared_file_and_installs(self):
        out = self.base / 'out'
        done = subprocess.run([sys.executable, '-B', str(ROOT / 'tools/export_release.py'), '--root', str(self.root),
                               '--destination', str(out), '--package', 'sample'], capture_output=True, text=True)
        self.assertEqual((done.returncode, json.loads(done.stdout)['files']), (0, 5), done.stderr)
        recorded = {f['path']: f['sha256'] for f in json.loads((out / 'release-manifest.json').read_text())['files']}
        self.assertEqual(recorded[e.SHARED], hashlib.sha256((out / e.SHARED).read_bytes()).hexdigest())
        self.assertEqual((out / e.SHARED).read_bytes(), (ROOT / e.SHARED).read_bytes())
        self.assertFalse((self.folder / e.SHARED).exists())
        plan = kit.plan(out, self.base / 'installed')
        self.assertEqual((plan['status'], plan['components']), ('PLANNED', ['sample']))

    def test_core_export_is_the_same_with_a_package_beside_it(self):
        self.assertEqual(e.collect(self.root), self.core_before)

    def refused(self, message):
        for collect in (lambda: e.collect(self.root), lambda: e.export(self.root, self.base / 'out', 'sample')):
            with self.assertRaisesRegex(ValueError, message):
                collect()
        self.assertFalse((self.base / 'out').exists())

    def test_core_export_skips_only_a_valid_package(self):
        cases = {
            'undeclared package file': lambda: (self.folder / 'extra').write_text('x'),
            'release hash mismatch': lambda: (self.folder / 'README.md').write_text('changed'),
            'missing payload': lambda: (self.folder / 'README.md').unlink(),
            'symlink refused': lambda: (self.folder / 'link').symlink_to(self.shared),
            r'undeclared package file: \.git/x': lambda: ((self.folder / '.git').mkdir(), (self.folder / '.git/x').write_text('x')),
            'required component differ': lambda: self.package({'other': {'required': True}}),
            'invalid required components': lambda: self.package({'sample': {'required': True}, 'b': {'required': True}}),
            'missing checksums|missing payload': lambda: (self.folder / 'checksums.sha256').unlink(),
        }
        for message, damage in cases.items():
            with self.subTest(message):
                self.doCleanups(); self.setUp()
                damage(); self.refused(message)

    def test_undeclared_files_show_only_three_relative_names(self):
        for folder, scope in ((self.root, 'repository'), (self.folder, 'package')):
            with self.subTest(scope=scope):
                extras = [folder / name for name in ('d', 'c', 'b', 'a')]
                for path in extras:
                    path.touch()
                with self.assertRaisesRegex(ValueError, f'^undeclared {scope} file: a, b, c$'):
                    e.collect(self.root)
                for path in extras:
                    path.unlink()

    def test_shared_file_must_match_the_recorded_hash_and_have_one_source(self):
        (self.folder / 'tools').mkdir()
        (self.folder / e.SHARED).write_bytes(self.shared.read_bytes())
        self.refused('undeclared package file')
        (self.folder / e.SHARED).unlink()
        self.shared.write_text('# changed\n')
        self.inventory(self.root, {'core': {}}, ['hello.txt', e.ARCHIVE, e.SHARED])
        self.refused('release hash mismatch')

    def test_undeclared_files_beside_packages_and_core_rows_of_packages(self):
        stray = self.root / 'packages/notes.md'; stray.write_text('x')
        with self.assertRaisesRegex(ValueError, 'undeclared repository file: packages/notes.md'):
            e.collect(self.root)
        self.inventory(self.root, {'core': {}}, ['hello.txt', e.ARCHIVE, e.SHARED, 'packages/notes.md'])
        with self.assertRaisesRegex(ValueError, 'core release lists a package file'):
            e.collect(self.root)
        for name in ('core', '../sample', 'Sample', ''):
            with self.subTest(name), self.assertRaisesRegex(ValueError, 'invalid package name'):
                e.collect_package(self.root, name)

    def test_views_and_stale_files(self):
        view = pv.package_view(self.root, self.base / 'view', 'sample')
        kit.payload(view, [])
        kit.payload(pv.package_view(self.root, self.base / 'core-view'), [])
        self.assertFalse((self.base / 'core-view/packages').exists())
        self.assertEqual(pv.stale_manifest(self.root), [])
        (self.folder / 'README.md').write_text('changed'); self.shared.write_text('changed')
        self.assertEqual(pv.stale_manifest(self.root), [e.SHARED, 'packages/sample/README.md'])

    def test_verify_a_package_without_the_core_provenance(self):
        view = pv.package_view(self.root, self.base / 'view', 'sample')
        report = verify_release.verify(view)
        self.assertEqual((report['status'], report['links_checked'], report['issues']), ('PASS', 1, []))
        (self.folder / 'docs/a.md').write_text('[gone](../../README.md) ' + '/' + 'home/someone')
        self.package()
        report = verify_release.verify(pv.package_view(self.root, self.base / 'bad', 'sample'))
        self.assertEqual([i['kind'] for i in report['issues']], ['missing_or_escaping_link', 'collection'])
        # A core release still needs its provenance files.
        with self.assertRaises(OSError):
            verify_release.verify(pv.package_view(self.root, self.base / 'core-view'))

    def test_core_tools_and_tests_do_not_reach_into_a_package(self):
        # tests/packages holds the contract tests of the packages; the map only names their suites.
        allowed = {'tests/modules.json', 'tests/packages/test_scanners.py'}
        source = Path(os.environ.get('AI_FACTORY_SOURCE') or ROOT)
        if 'storage' in e.package_names(source):
            # archive_init resolves the server inside the package passed by setup_host.
            allowed.update({'tools/archive_init.py', 'tools/setup_host.py', 'tests/storage_source.py', 'tests/packages/test_storage.py'})
        real = '|'.join(e.package_names(source))
        if not real:
            self.skipTest('no package folders in this tree')
        # As one path or as its parts, and the places the files had before.
        old = 'runtime/' + 'storage/'
        separator = r"""['"]?\s*[/,]\s*['"]?"""
        end = r"""(?=/|[\s'"`]|$)"""
        clients = rf"""{old}deploy(?:(?!/)|/(?:capture-bridge|codex-capture|search-client)){end}"""
        named = re.compile(rf"""packages{separator}(?:{real})\b|\b(?!{clients})(?:runtime|tests){separator}(?:{real})\b""")
        if 'storage' in e.package_names(source):
            for suffix in ('cmd', 'deploy/oci', 'deploy/search-client-old'):
                self.assertTrue(named.search(old + suffix), suffix)
            self.assertTrue(named.search("Path('runtime', 'NAME', 'cmd')".replace("NAME", "storage")))
            self.assertFalse(named.search(old + 'deploy'))
            self.assertTrue(named.search(old + 'deploy/other'))
            for name in ('capture-bridge', 'codex-capture', 'search-client'):
                self.assertFalse(named.search(old + 'deploy/' + name + '/file'), name)
        listed = [f['path'] for f in json.loads((ROOT / 'release-manifest.json').read_text())['files']]
        found = {n for n in listed if n.startswith(('tools/', 'tests/')) and named.search((ROOT / n).read_text(errors='replace'))}
        self.assertEqual(found, allowed)
        for text in ("ROOT / 'packages' / 'NAME'", "'packages/NAME/tools'", "'packages', 'NAME'", "'runtime/NAME/x.py'"):
            self.assertTrue(named.search(text.replace('NAME', e.package_names(source)[0])), text)

    def test_every_tool_names_the_same_shared_file(self):
        self.assertEqual((shared_commit.SHARED, shared_commit.PACKAGES), (e.SHARED, e.PACKAGES))
        # Every real package records the hash of the current source.
        source = Path(os.environ.get('AI_FACTORY_SOURCE') or ROOT)
        for name in e.package_names(source):
            rows = json.loads((source / e.PACKAGES / name / 'release-manifest.json').read_text())['files']
            for row in rows:
                if row['path'] == e.SHARED:
                    self.assertEqual(row['sha256'], hashlib.sha256((ROOT / e.SHARED).read_bytes()).hexdigest(), name)


if __name__ == '__main__':
    unittest.main()
