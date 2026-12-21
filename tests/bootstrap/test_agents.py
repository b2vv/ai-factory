"""Tests for the owner agents step (P6)."""

import builtins
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import kit
from bootstrap_steps import plan_agents, apply_agents


class AgentsTests(unittest.TestCase):
    NAMES = ('gate-reviewer.md', 'spec-author.md', 'log-reader.md')

    def setUp(self):
        self.root = Path(tempfile.mkdtemp()).resolve()
        os.mkdir(self.root / kit.STATE)
        os.chmod(self.root / kit.STATE, 0o700)
        self.home = Path(tempfile.mkdtemp()).resolve()
        self.src = Path(tempfile.mkdtemp()).resolve()
        self.data = {name: ('# %s\n' % name).encode() for name in self.NAMES}
        self._write_src()
        os.chmod(self.src, 0o700)
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for d in (self.root, self.home, self.src):
            shutil.rmtree(d, ignore_errors=True)

    def _write_src(self):
        for name in self.NAMES:
            (self.src / name).write_bytes(self.data[name])
        sums = ''.join(
            '%s  %s\n' % (hashlib.sha256(self.data[name]).hexdigest(), name)
            for name in self.NAMES
        )
        (self.src / 'SHA256SUMS').write_text(sums)

    def test_apply_creates_files_and_rerun_is_noop(self):
        result = apply_agents(kit, self.root, self.home, self.src)
        self.assertEqual(result['status'], 'APPLIED')
        dest = self.home / '.claude' / 'agents'
        for name in self.NAMES:
            self.assertEqual((dest / name).read_bytes(), self.data[name])
        plan = plan_agents(kit, self.root, self.home, self.src)
        self.assertEqual(plan['status'], 'PLANNED')
        self.assertEqual(plan['files'], {name: 'NOOP' for name in self.NAMES})
        owned = json.loads(
            (self.root / kit.STATE / 'bootstrap-owned.json').read_text())
        self.assertIn(str(dest), owned['objects'])

    def test_none_src_is_skipped(self):
        self.assertEqual(plan_agents(kit, self.root, self.home, None),
                         {'status': 'SKIPPED'})
        self.assertEqual(apply_agents(kit, self.root, self.home, None),
                         {'status': 'SKIPPED'})

    def test_preexisting_equal_file_blocks(self):
        dest = self.home / '.claude' / 'agents'
        dest.mkdir(parents=True)
        (dest / 'gate-reviewer.md').write_bytes(self.data['gate-reviewer.md'])
        plan = plan_agents(kit, self.root, self.home, self.src)
        self.assertEqual(plan['status'], 'BLOCKED')
        self.assertEqual(plan['files']['gate-reviewer.md'], 'BLOCK')
        self.assertEqual(plan['files']['spec-author.md'], 'CREATE')
        with self.assertRaises(ValueError):
            apply_agents(kit, self.root, self.home, self.src)

    def test_wrong_checksum_raises(self):
        sums = self.src / 'SHA256SUMS'
        lines = sums.read_text().splitlines()
        lines[0] = '0' * 64 + '  gate-reviewer.md'
        sums.write_text('\n'.join(lines) + '\n')
        with self.assertRaises(ValueError):
            plan_agents(kit, self.root, self.home, self.src)

    def test_extra_file_in_src_raises(self):
        (self.src / 'extra.txt').write_text('not an agent')
        with self.assertRaises(ValueError):
            plan_agents(kit, self.root, self.home, self.src)

    def test_group_writable_src_raises(self):
        os.chmod(self.src, 0o770)
        with self.assertRaises(ValueError):
            plan_agents(kit, self.root, self.home, self.src)

    def test_world_writable_src_raises(self):
        os.chmod(self.src, 0o707)
        with self.assertRaises(ValueError):
            plan_agents(kit, self.root, self.home, self.src)

    def test_sums_as_symlink_raises(self):
        sums = self.src / 'SHA256SUMS'
        copy = self.home / 'sums-copy'
        copy.write_bytes(sums.read_bytes())
        sums.unlink()
        os.symlink(str(copy), str(sums))
        with self.assertRaises(ValueError):
            plan_agents(kit, self.root, self.home, self.src)

    def test_sums_as_hardlink_raises(self):
        sums = self.src / 'SHA256SUMS'
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        link = d / 'sums-link'
        os.link(str(sums), str(link))
        self.assertEqual(os.lstat(str(sums)).st_nlink, 2)
        with self.assertRaises(ValueError):
            plan_agents(kit, self.root, self.home, self.src)

    def test_duplicate_sums_entry_raises(self):
        sums = self.src / 'SHA256SUMS'
        digest = hashlib.sha256(self.data['gate-reviewer.md']).hexdigest()
        sums.write_text('%s  gate-reviewer.md\n' % digest + sums.read_text())
        with self.assertRaises(ValueError):
            plan_agents(kit, self.root, self.home, self.src)

    def test_replaced_published_file_blocks(self):
        apply_agents(kit, self.root, self.home, self.src)
        target = self.home / '.claude' / 'agents' / 'gate-reviewer.md'
        replacement = self.home / 'replacement'
        replacement.write_bytes(self.data['gate-reviewer.md'])
        os.replace(str(replacement), str(target))
        plan = plan_agents(kit, self.root, self.home, self.src)
        self.assertEqual(plan['status'], 'BLOCKED')
        self.assertEqual(plan['files']['gate-reviewer.md'], 'BLOCK')

    def test_apply_reads_each_input_once(self):
        original = builtins.open
        counts = {}

        def counting_open(file, *args, **kwargs):
            key = str(file)
            if key.startswith(str(self.src) + os.sep):
                counts[key] = counts.get(key, 0) + 1
            return original(file, *args, **kwargs)

        with unittest.mock.patch('builtins.open', side_effect=counting_open):
            apply_agents(kit, self.root, self.home, self.src)

        expected = {str(self.src / name) for name in self.NAMES}
        expected.add(str(self.src / 'SHA256SUMS'))
        self.assertEqual(set(counts), expected)
        self.assertEqual(set(counts.values()), {1})

    def test_file_at_limit_is_accepted(self):
        self.data['spec-author.md'] = b'x' * 400
        self._write_src()
        with unittest.mock.patch.object(kit, 'MAX', 400):
            result = plan_agents(kit, self.root, self.home, self.src)
        self.assertEqual(result['status'], 'PLANNED')

    def test_file_over_limit_blocks_before_writes(self):
        self.data['spec-author.md'] = b'x' * 401
        self._write_src()
        with unittest.mock.patch.object(kit, 'MAX', 400):
            with self.assertRaises(ValueError):
                plan_agents(kit, self.root, self.home, self.src)
            with self.assertRaises(ValueError):
                apply_agents(kit, self.root, self.home, self.src)
        self.assertFalse((self.home / '.claude').exists())
        self.assertFalse(
            (self.root / kit.STATE / 'bootstrap-owned.json').exists())


    def interrupted_after_directory_rename(self):
        """Stop apply_agents right after the destination folder is published, before any file record."""
        dest = self.home / '.claude' / 'agents'
        real = kit.rename_exclusive
        def stop(src, dst):
            real(src, dst)
            if Path(dst) == dest:
                raise KeyboardInterrupt
        with unittest.mock.patch.object(kit, 'rename_exclusive', side_effect=stop), self.assertRaises(KeyboardInterrupt):
            apply_agents(kit, self.root, self.home, self.src)
        return dest

    def test_directory_replaced_before_any_file_record_blocks(self):
        dest = self.interrupted_after_directory_rename()
        os.rename(dest, self.home / '.claude' / 'moved-away')
        dest.mkdir()
        self.assertEqual('BLOCKED', plan_agents(kit, self.root, self.home, self.src)['status'])
        with self.assertRaises(ValueError):
            apply_agents(kit, self.root, self.home, self.src)
        self.assertEqual([], os.listdir(dest))

    def test_directory_under_both_names_blocks(self):
        dest = self.interrupted_after_directory_rename()
        rec = json.loads((self.root / kit.STATE / 'bootstrap-owned.json').read_text())['objects']
        stage = dest.parent / [r for n, r in rec.items() if Path(n) == dest][0]['stage']
        os.rename(dest, stage)
        dest.mkdir()
        self.assertEqual('BLOCKED', plan_agents(kit, self.root, self.home, self.src)['status'])
        with self.assertRaises(ValueError):
            apply_agents(kit, self.root, self.home, self.src)
        self.assertEqual([], os.listdir(dest))
        dest.rmdir()
        self.assertEqual('PLANNED', plan_agents(kit, self.root, self.home, self.src)['status'])
        apply_agents(kit, self.root, self.home, self.src)
        self.assertFalse(os.path.lexists(stage))

    def test_replaced_recorded_destination_blocks(self):
        apply_agents(kit, self.root, self.home, self.src)
        dest = self.home / '.claude' / 'agents'
        os.rename(dest, self.home / '.claude' / 'moved-away')
        dest.mkdir()
        self.assertEqual('BLOCKED', plan_agents(kit, self.root, self.home, self.src)['status'])
        with self.assertRaises(ValueError):
            apply_agents(kit, self.root, self.home, self.src)
        self.assertEqual([], os.listdir(dest))

if __name__ == '__main__':
    unittest.main()
