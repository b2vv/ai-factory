"""The archive server has its own install root and an independent release."""
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'tools'), str(ROOT / 'tests')]
import bootstrap_host as host
import export_release
import kit
import setup_host as setup
import verify_release
from storage_source import FOLDER, SERVER, SOURCE, copy_storage, storage_package


class Storage(unittest.TestCase):
    def test_export_and_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            package, root = base / 'export', base / 'kit-packages/storage'
            storage_package()
            export_release.export(SOURCE, package, 'storage')
            self.assertEqual(verify_release.verify(package)['issues'], [])
            plan = kit.plan(package, root)
            self.assertEqual(plan['components'], ['storage'])
            kit.apply(package, root, [], plan['plan_id'])
            self.assertTrue((root / SERVER / 'go.mod').is_file())
            self.assertFalse((root / SERVER / 'deploy/search-client').exists())
            self.assertEqual(kit.plan(package, root)['status'], 'NOOP')

    def test_preview_rejects_builds_without_source(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(setup.detect, 'CLONE', Path(tmp)):
            home = Path(tmp).resolve()
            command = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit'))
            for kind in ('create', 'finish', 'start'):
                archive = {'do': kind, 'refused': None, 'target': {'context': 'default', 'port': 8777}, 'notes': []}
                command.s = SimpleNamespace(own_archive=archive, interpreter=sys.executable, unwritable=None, unfinished='pending',
                                            rows=[{'module': 'archive', 'state': 'PARTIAL', 'action': kind}])
                command.actions, command.reasons, command.left_out = [], [], []
                with patch.object(command, 'state', return_value='PRESENT'), patch.object(command, 'phase1_actions', return_value=True), \
                        patch.object(command, 'project_actions'):
                    self.assertTrue(command.plan())
                if kind == 'start':
                    self.assertEqual(['rollback', 'start'], [a['kind'] for a in command.actions])
                else:
                    self.assertEqual(['rollback'], [a['kind'] for a in command.actions])
                    self.assertIn('checkout', command.row('archive')['action'])
                    self.assertIn('checkout', ' '.join(command.reasons))

    def test_busy_archive_keeps_the_active_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            command = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit'))
            command.private_base()
            active = command.base / '.kit-storage-active' / 'package'
            active.mkdir(parents=True)
            manifest = active / 'release-manifest.json'
            manifest.write_bytes(b'active')
            with setup.archive_init.locked(home):
                with self.assertRaisesRegex(ValueError, 'another setup is working on the archive'):
                    command.do_archive({'kind': 'create', 'target': {}})
                self.assertEqual(manifest.read_bytes(), b'active')

    def test_failed_export_is_cleaned_and_finish_retries(self):
        storage_package()
        with tempfile.TemporaryDirectory() as tmp, patch.object(setup.detect, 'CLONE', SOURCE):
            home = Path(tmp).resolve()
            command = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit'))
            target = {'kind': 'finish', 'target': {}}
            with patch.object(export_release, 'export', side_effect=ValueError('interrupted')):
                with self.assertRaisesRegex(ValueError, 'interrupted'):
                    command.do_archive(target)
            self.assertEqual([], list(command.base.iterdir()))
            abandoned = command.base / '.kit-storage-abandoned'
            abandoned.mkdir(mode=0o700)
            (abandoned / 'partial').touch()
            self.assertIsNone(command.base_problem())

            def finish(home, folder, root, package, target):
                self.assertFalse(abandoned.exists())
                self.assertEqual(package.parent.stat().st_mode & 0o777, 0o700)
                self.assertTrue((package / SERVER / 'go.mod').is_file())
                return {'notes': []}

            with patch.object(setup.archive_init, 'finish_locked', finish):
                command.do_archive(target)
            self.assertEqual([], list(command.base.iterdir()))

    def test_two_core_releases_build_the_same_server_tag(self):
        expected = hashlib.sha256((storage_package() / 'release-manifest.json').read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            clone = home / 'clone'
            copy_storage(clone)
            command = setup.Setup(SimpleNamespace(home=home, kit=home / 'kit'))
            server = setup.archive_init
            tags = []
            manifest = clone / 'release-manifest.json'
            manifest.write_text('{"version":"first","files":[]}')
            with patch.object(setup.detect, 'CLONE', clone):
                def identity():
                    return setup.identities(command.root)['clone']['content']

                before = identity()
                source = clone / FOLDER / SERVER / 'go.mod'
                original = source.read_bytes()
                source.write_bytes(original + b'\n')
                self.assertNotEqual(before, identity())
                source.write_bytes(original)
                self.assertEqual(before, identity())

            def create(home, folder, root, package, target):
                engine = Mock(home=home)
                engine.image.return_value = ('arm64', 'id', {server.SOURCE: expected})
                images, release = server.images(engine, package, 'arm64')
                self.assertEqual(expected, release)
                tags.append(images['server']['tag'])
                return {'notes': []}

            with patch.object(setup.detect, 'CLONE', clone), patch.object(server, 'create_locked', create):
                for version in ('old', 'new'):
                    manifest.write_text('{"version":"%s","files":[]}' % version)
                    command.do_archive({'kind': 'create', 'target': {}})
            self.assertEqual(tags[0], tags[1])
            self.assertIn(expected[:12], tags[0])

    def test_retired_component(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            with self.assertRaisesRegex(ValueError, 'package now: storage'):
                kit.plan(ROOT, base / 'kit', ['storage'])
            old, root = base / 'old', base / 'kit'
            old.mkdir()
            (old / 'server').write_bytes(b'old')
            manifest = {'schema_version': 2, 'version': '0.9.0', 'components': {'core': {}, 'storage': {}},
                        'files': [{'path': 'server', 'sha256': kit.digest(b'old'), 'component': 'storage'}]}
            (old / 'release-manifest.json').write_bytes(kit.encode(manifest))
            (old / 'checksums.sha256').write_text(''.join(
                '%s  %s\n' % (kit.digest((old / name).read_bytes()), name) for name in ('server', 'release-manifest.json')))
            plan = kit.plan(old, root, ['storage'])
            kit.apply(old, root, ['storage'], plan['plan_id'])
            self.assertNotIn('storage', host.selection(root))
            self.assertEqual({'packages': [kit.package_step('storage')]}, host.package_steps(root))
            self.assertIn('--package storage', kit.package_step('storage'))


if __name__ == '__main__':
    unittest.main()
