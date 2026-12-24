import json,os,subprocess,tempfile,unittest,shutil
from pathlib import Path
ROOT=Path(os.environ.get('AI_FACTORY_TEST_ROOT',Path(__file__).resolve().parents[2]))
class SkillLinks(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name).resolve();self.kit=self.root/'kit';self.target=self.root/'global';(self.kit/'tools').mkdir(parents=True);self.target.mkdir();self.skill=self.kit/'skills/example';self.skill.mkdir(parents=True);(self.skill/'SKILL.md').write_text('---\nname: example\ndescription: Synthetic fixture\n---\n');shutil.copyfile(ROOT/'tools/connect-skills.sh',self.kit/'tools/connect-skills.sh')
 def run_linker(self, *, dry_run=True, order='', adopt_identical=False):
  # An isolated HOME: the linker reads the home's kit binding (T30 A6), never the real one in a test.
  home=self.root/'home';home.mkdir(exist_ok=True)
  options = ['--dry-run'] if dry_run else []
  if adopt_identical:
   options.append('--adopt-identical')
  env = {**os.environ, 'HOME': str(home)}
  if order:
   commands = self.root / 'bin'
   commands.mkdir(exist_ok=True)
   ordered_find = commands / 'find'
   ordered_find.write_text(
    '#!/bin/sh\nset -e\npaths=$("$REAL_FIND" "$@")\n'
    'printf "%s\\n" "$paths" | LC_ALL=C sort "$FIND_ORDER"\n'
   )
   ordered_find.chmod(0o755)
   env.update(PATH=f'{commands}{os.pathsep}{env["PATH"]}',
              REAL_FIND=shutil.which('find'), FIND_ORDER=order)
  return subprocess.run(['sh',str(self.kit/'tools/connect-skills.sh'),*options,str(self.target)],capture_output=True,text=True,timeout=5,env=env)
 def test_correct_live_link_is_already(self):
  link=self.target/'example';link.symlink_to(self.skill,target_is_directory=True);r=self.run_linker();self.assertEqual(r.returncode,0,r.stderr);self.assertIn('ALREADY  example',r.stdout);self.assertEqual(link.readlink(),self.skill)
 def test_relative_correct_link_is_already(self):
  link=self.target/'example';link.symlink_to('../kit/skills/example',target_is_directory=True);r=self.run_linker();self.assertIn('ALREADY  example',r.stdout);self.assertEqual(str(link.readlink()),'../kit/skills/example')
 def test_dangling_link_is_conflict_not_already(self):
  link=self.target/'example';old=self.root/'missing';link.symlink_to(old,target_is_directory=True);r=self.run_linker();self.assertIn('CONFLICT example',r.stdout);self.assertNotIn('ALREADY  example',r.stdout);self.assertEqual(link.readlink(),old);self.assertFalse(old.exists())
 def test_different_target_with_identical_skill_is_conflict(self):
  other=self.root/'owner-skill';shutil.copytree(self.skill,other);link=self.target/'example';link.symlink_to(other,target_is_directory=True);r=self.run_linker();self.assertIn('CONFLICT example',r.stdout);self.assertNotIn('ALREADY  example',r.stdout);self.assertEqual(link.readlink(),other)
 def test_empty_skill_target_is_conflict(self):
  other=self.root/'empty';other.mkdir();link=self.target/'example';link.symlink_to(other,target_is_directory=True);r=self.run_linker();self.assertIn('CONFLICT example',r.stdout);self.assertNotIn('ALREADY  example',r.stdout);self.assertEqual(link.readlink(),other)
 def test_new_link_remains_additive(self):
  r=self.run_linker();self.assertIn('CONNECT  example',r.stdout);self.assertFalse((self.target/'example').exists())

 def group_skill(self):
  grouped = self.skill.parent / 'plan' / self.skill.name
  grouped.parent.mkdir()
  self.skill.rename(grouped)
  return grouped

 def test_new_grouped_skill_gets_a_relative_alias(self):
  skill = self.group_skill()
  result = self.run_linker(dry_run=False)
  self.assertEqual(result.returncode, 0, result.stderr)
  self.assertIn('ALIAS example -> plan/example', result.stdout)
  self.assertEqual((self.target / 'plan/example').readlink(), skill)
  alias = self.target / 'example'
  self.assertEqual(alias.readlink(), Path('plan/example'))
  self.assertEqual(alias.resolve(strict=True), skill.resolve(strict=True))

 def test_existing_alias_is_untouched(self):
  self.group_skill()
  alias = self.target / 'example'
  alias.symlink_to('plan/example')
  inode = alias.lstat().st_ino
  result = self.run_linker(dry_run=False)
  self.assertEqual(result.returncode, 0, result.stderr)
  self.assertNotIn('ALIAS example', result.stdout)
  self.assertNotIn('CONFLICT example', result.stdout)
  self.assertEqual(alias.readlink(), Path('plan/example'))
  self.assertEqual(alias.lstat().st_ino, inode)

 def test_existing_flat_name_is_preserved_and_reported(self):
  self.group_skill()
  alias = self.target / 'example'
  alias.symlink_to('missing')
  result = self.run_linker(dry_run=False)
  self.assertEqual(result.returncode, 0, result.stderr)
  self.assertIn('CONFLICT example', result.stdout)
  self.assertEqual(alias.readlink(), Path('missing'))
  self.assertTrue((self.target / 'plan/example').is_symlink())

 def test_grouped_dry_run_previews_alias_without_writes(self):
  self.group_skill()
  result = self.run_linker()
  self.assertEqual(result.returncode, 0, result.stderr)
  self.assertIn('ALIAS example -> plan/example', result.stdout)
  self.assertEqual(list(self.target.iterdir()), [])

 def add_skill(self, relative):
  skill = self.kit / 'skills' / relative
  skill.mkdir(parents=True)
  (skill / 'SKILL.md').write_bytes((self.skill / 'SKILL.md').read_bytes())
  return skill

 def snapshot_tree(self, root):
  return {
   path.relative_to(root): (
    ('link', path.readlink()) if path.is_symlink()
    else ('directory',) if path.is_dir()
    else ('file', path.read_bytes())
   )
   for path in root.rglob('*')
  }

 def snapshot_source(self):
  return self.snapshot_tree(self.kit)

 def test_target_symlink_into_source_skill_is_refused(self):
  nested = self.add_skill('plan/nested')
  self.target.rmdir()
  self.target.symlink_to(nested, target_is_directory=True)
  source = self.snapshot_source()
  for dry_run in (True, False):
   with self.subTest(dry_run=dry_run):
    result = self.run_linker(dry_run=dry_run)
    self.assertEqual(self.snapshot_source(), source)
    self.assertEqual(self.target.readlink(), nested)
    self.assertNotEqual(result.returncode, 0)

 def test_source_root_as_target_is_refused_before_adoption(self):
  self.add_skill('plan/nested')
  self.target = self.kit / 'skills'
  source = self.snapshot_source()
  result = self.run_linker(dry_run=False, adopt_identical=True)
  self.assertEqual(self.snapshot_source(), source)
  self.assertNotEqual(result.returncode, 0)

 def test_symlinked_source_root_is_compared_to_physical_target(self):
  source_root = self.kit / 'physical-skills'
  self.skill.parent.rename(source_root)
  self.skill.parent.symlink_to(source_root, target_is_directory=True)
  self.target = source_root
  source = self.snapshot_source()
  result = self.run_linker(dry_run=False, adopt_identical=True)
  self.assertEqual(self.snapshot_source(), source)
  self.assertNotEqual(result.returncode, 0)

 def test_source_ancestor_target_is_refused_if_destination_overlaps(self):
  self.add_skill('kit/skills/example/nested')
  self.target = self.root
  source = self.snapshot_source()
  result = self.run_linker(dry_run=False)
  self.assertEqual(self.snapshot_source(), source)
  self.assertFalse((self.target / 'example').is_symlink())
  self.assertNotEqual(result.returncode, 0)

 def test_source_ancestor_target_can_connect_disjoint_skills(self):
  self.target = self.root
  source = self.snapshot_source()
  result = self.run_linker(dry_run=False)
  self.assertEqual(result.returncode, 0, result.stderr)
  self.assertEqual(self.snapshot_source(), source)
  self.assertEqual((self.target / 'example').readlink(), self.skill)

 def require_case_variant(self, original, variant):
  if not variant.exists() or not variant.samefile(original):
   self.skipTest('fixture filesystem does not resolve case-variant paths to the same directory')

 def test_case_variant_source_targets_are_refused_before_writes(self):
  original = self.kit
  self.require_case_variant(original / 'skills', original / 'SKILLS')
  self.add_skill('plan/other')
  for name, relative, through_link, adopt in (
   ('root', 'SKILLS', False, True),
   ('nested', 'SKILLS/PLAN/other', False, False),
   ('nested-link', 'SKILLS/PLAN/other', True, False),
  ):
   with self.subTest(case=name):
    self.kit = self.root / name
    shutil.copytree(original, self.kit)
    self.target = self.kit / relative
    if through_link:
     self.target = self.root / 'discovery-link'
     self.target.symlink_to(self.kit / relative, target_is_directory=True)
    source = self.snapshot_source()
    result = self.run_linker(dry_run=False, adopt_identical=adopt)
    self.assertEqual(self.snapshot_source(), source)
    self.assertNotEqual(result.returncode, 0)
    self.assertIn('overlap the kit skills source', result.stderr)

 def test_case_variant_ancestor_refuses_overlapping_destination(self):
  self.target = self.root / 'KIT'
  self.require_case_variant(self.kit, self.target)
  self.add_skill('SKILLS/example/nested')
  source = self.snapshot_source()
  result = self.run_linker(dry_run=False)
  self.assertEqual(self.snapshot_source(), source)
  self.assertNotEqual(result.returncode, 0)
  self.assertIn('overlap the kit skills source', result.stderr)

 def test_control_characters_in_target_paths_are_refused_before_writes(self):
  (self.root / 'home').mkdir()
  for char in ('\n', '\t', '\x7f', '\x85'):
   for route in ('direct', 'resolved', 'supplied'):
    for dry_run in (True, False):
     with self.subTest(char=repr(char), route=route, dry_run=dry_run):
      fixture = self.root / f'{ord(char)}-{route}-{dry_run}'
      target = fixture / ('discovery' if route == 'supplied' else f'discovery{char}')
      target.mkdir(parents=True)
      self.target = target
      if route != 'direct':
       self.target = fixture / (f'alias{char}' if route == 'supplied' else 'alias')
       self.target.symlink_to(target, target_is_directory=True)
      before = self.snapshot_tree(self.root)
      result = self.run_linker(dry_run=dry_run)
      self.assertEqual(self.snapshot_tree(self.root), before)
      self.assertNotEqual(result.returncode, 0)
      self.assertIn('control characters', result.stderr)

 def test_control_characters_in_skill_paths_are_refused_before_any_links(self):
  for char in ('\n', '\t'):
   skill = self.add_skill(f'plan/left{char}right')
   source = self.snapshot_source()
   for dry_run in (True, False):
    with self.subTest(char=repr(char), dry_run=dry_run):
     self.target = self.root / f'global-{ord(char)}-{dry_run}'
     self.target.mkdir()
     result = self.run_linker(dry_run=dry_run)
     self.assertEqual(self.snapshot_source(), source)
     self.assertEqual(list(self.target.iterdir()), [])
     self.assertNotEqual(result.returncode, 0)
     self.assertIn('control characters', result.stderr)
   shutil.rmtree(skill)

 def test_group_name_is_reserved_in_both_processing_orders(self):
  original = self.kit
  self.add_skill('plan/other')
  self.add_skill('other/beta')
  for order in ('-r', '-b'):
   with self.subTest(order=order):
    self.kit = self.root / ('kit' + order)
    shutil.copytree(original, self.kit)
    source = self.snapshot_source()
    self.target = self.root / ('global' + order)
    self.target.mkdir()
    result = self.run_linker(dry_run=False, order=order)
    self.assertEqual(self.snapshot_source(), source)
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertNotIn('ALIAS other -> plan/other', result.stdout)
    self.assertIn('CONFLICT other (flat alias for plan/other', result.stdout)
    self.assertEqual((self.target / 'plan/other').readlink(), self.kit / 'skills/plan/other')
    self.assertEqual((self.target / 'other/beta').readlink(), self.kit / 'skills/other/beta')
    self.assertFalse((self.target / 'other').is_symlink())

 def test_symlinked_target_parent_is_preserved_at_every_depth(self):
  self.add_skill('plan/nested/example')
  outside = self.kit / 'skills/elsewhere'
  outside.mkdir()
  source = self.snapshot_source()
  for relative in ('plan', 'plan/nested'):
   with self.subTest(parent=relative):
    self.target = self.root / ('global-' + relative.replace('/', '-'))
    parent = self.target / relative
    parent.parent.mkdir(parents=True)
    parent.symlink_to(outside, target_is_directory=True)
    result = self.run_linker(dry_run=False)
    self.assertEqual(self.snapshot_source(), source)
    self.assertEqual(result.returncode, 0, result.stderr)
    self.assertIn('CONFLICT plan/nested/example', result.stdout)
    self.assertEqual(parent.readlink(), outside)

 def test_dot_components_are_excluded_in_preview_and_apply(self):
  self.add_skill('.hidden/hidden')
  self.add_skill('plan/.cache/leak')
  self.add_skill('plan/nested/.private')
  for dry_run in (True, False):
   with self.subTest(dry_run=dry_run):
    result = self.run_linker(dry_run=dry_run)
    self.assertEqual(result.returncode, 0, result.stderr)
    for name in ('.hidden', 'hidden', '.cache', 'leak', '.private'):
     self.assertNotIn(name, result.stdout)
    self.assertEqual(
     sorted(path.name for path in self.target.iterdir()),
     [] if dry_run else ['example'],
    )

 def test_duplicate_basename_has_same_alias_outcome_in_preview_and_apply(self):
  self.add_skill('arch/shared')
  self.add_skill('plan/shared')
  preview = self.run_linker(order='-b')
  self.assertEqual(list(self.target.iterdir()), [])
  applied = self.run_linker(dry_run=False, order='-b')
  for result in (preview, applied):
   self.assertEqual(result.returncode, 0, result.stderr)
   alias_lines = [line for line in result.stdout.splitlines()
                  if line.startswith(('ALIAS shared', 'CONFLICT shared'))]
   self.assertEqual(len(alias_lines), 2)
   self.assertEqual(alias_lines[0], 'ALIAS shared -> arch/shared')
   self.assertTrue(alias_lines[1].startswith('CONFLICT shared (flat alias for plan/shared'))
  self.assertEqual((self.target / 'shared').readlink(), Path('arch/shared'))

 def test_home_bound_to_another_kit_is_refused(self):  # T30 A6
  owner = self.root / 'home/.agents/.ai-factory-instructions/owner.json'
  owner.parent.mkdir(parents=True)
  owner.write_text(json.dumps({'schema': 1, 'root': str(self.root / 'first-kit')}))
  result = self.run_linker()
  self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
  self.assertIn('first-kit', result.stderr)
  owner.write_text(json.dumps({'schema': 1, 'root': str(self.kit)}))
  result = self.run_linker()
  self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
  self.assertEqual(list(self.target.iterdir()), [])
