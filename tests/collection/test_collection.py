import json,tempfile,unittest
from pathlib import Path
import kit,verify_collection
from package_view import package_root, package_view

# In a checkout, read a package view: local residue (dashboard node_modules symlinks) is not package content (T39).
ROOT=package_root(Path(__file__).resolve().parents[2])
class FullCollectionTests(unittest.TestCase):
    def test_inventory_and_checksums(self):
        self.assertEqual([],verify_collection.verify(ROOT)['issues'])
        m,files,_=kit.payload(ROOT,['collection'])
        for r in json.loads((ROOT/'provenance/source-map.json').read_text())['files']:
            if r['destination'].startswith('skills/synced/'):
                self.assertTrue(r['removed_after_migration'])
                self.assertNotIn(r['destination'],files)
                continue
            self.assertEqual(r['sha256'],kit.digest(files[r['destination']]))
    def test_original_inventory_and_authored_skills_remain_distinct(self):
        report=verify_collection.verify(ROOT)
        self.assertEqual(report['accounted_shared'],84)
        self.assertEqual(report['included_skills'],62)
        self.assertEqual(report['authorized_added_skills'],10)
    def test_restricted_and_external_not_present(self):
        m=json.loads((ROOT/'provenance/source-map.json').read_text())
        self.assertEqual({'shared'},{b['group'] for b in m['bundles']})
        self.assertNotIn('host_dependencies',m)
        self.assertFalse(any((ROOT/x).exists() and any((ROOT/x).rglob('SKILL.md')) for x in ['collection/external','collection/project-skills']))
        for b in m['bundles']:
            self.assertEqual(b['status']=='INCLUDED' and not b['destination'].startswith('skills/synced/'),(ROOT/b['destination']).is_file())
    def test_full_tree_install_repeat_edit_guard_restore(self):
        with tempfile.TemporaryDirectory() as d:
            dest=Path(d).resolve()/'fake-home'/'toolkit';p=kit.plan(ROOT,dest,['collection'])
            self.assertFalse(dest.exists())
            tx=kit.apply(ROOT,dest,['collection'],p['plan_id'])
            self.assertEqual('NOOP',kit.plan(ROOT,dest,['collection'])['status'])
            self.assertEqual([],verify_collection.verify(dest)['issues'])
            foreign=dest/'owner-note.txt';foreign.write_text('preserve')
            target=dest/'skills/arch/tdd/SKILL.md';original=target.read_bytes();target.write_bytes(b'owner edit')
            with self.assertRaises(ValueError):kit.rollback_plan(dest,tx['transaction'])
            target.write_bytes(original)
            rp=kit.rollback_plan(dest,tx['transaction']);kit.rollback(dest,tx['transaction'],rp['plan_id'])
            self.assertEqual('preserve',foreign.read_text());self.assertFalse(target.exists())
    def test_nested_collision_no_mutation(self):
        with tempfile.TemporaryDirectory() as d:
            dest=Path(d).resolve()/'fake-home'/'toolkit';p=dest/'skills/arch/tdd/SKILL.md';p.parent.mkdir(parents=True);p.write_text('owner')
            with self.assertRaises(ValueError):kit.plan(ROOT,dest,['collection'])
            self.assertEqual('owner',p.read_text());self.assertFalse((dest/kit.STATE).exists())
    def test_synced_copies_absent_from_manifest_and_payload(self):
        manifest = json.loads((ROOT/'release-manifest.json').read_text())
        self.assertFalse(any(row['path'].startswith('skills/synced/') for row in manifest['files']))
        self.assertFalse((ROOT/'skills/synced').exists())

    def test_missing_live_file_fails_even_with_removal_marker(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder).resolve()/'export'
            package_view(ROOT, out)
            path = out/'provenance/source-map.json'
            source = json.loads(path.read_text())
            live = next(row for row in source['files'] if row['destination']=='skills/arch/tdd/SKILL.md')
            live['removed_after_migration'] = 'invalid retirement'
            path.write_text(json.dumps(source))
            (out/live['destination']).unlink()
            self.assertIn('source hash mismatch: '+live['destination'], verify_collection.verify(out)['issues'])
