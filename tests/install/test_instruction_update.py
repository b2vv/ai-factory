"""Isolated instruction migration tests: no live home, grants or instruction contents."""
import base64
from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from native_trust import native_trust  # noqa: E402


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


k = load('instructions_kit_fixture', ROOT/'tools/kit.py')
u = load('instructions_fixture', ROOT/'tools/instruction_update.py')
REAL_SIZE_1_HASH = '3772859776cc3c688a5bc654bfbbfbbc00df06d3d72fa2e389347f02921cef52'
FRAGMENT = 'Reviewed synthetic obsolete continuation clause.\nKeep exact fixture boundaries.'


def fixture_policy():
    return patch.dict(u.KNOWN, {'legacy-project-size-1': k.digest(FRAGMENT.encode())})


def fixture_payload(raw):
    # Only disposable package copies substitute an ASCII synthetic commitment.
    # The shipped policy retains the independently reviewed real fragment hash.
    return raw.replace(REAL_SIZE_1_HASH.encode(), k.digest(FRAGMENT.encode()).encode())



class InstructionTests(unittest.TestCase):
    def setUp(self):
        policy=fixture_policy();policy.start();self.addCleanup(policy.stop)
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.home = self.base/'home'; self.home.mkdir()
        self.project = self.home/'project'; (self.project/'.git').mkdir(parents=True)
        self.root = self.home/'managed-kit'; self.package = self.base/'package'
        self.private = self.base/'private'; self.private.mkdir(mode=0o700)
        self.target = self.project/'CLAUDE.local.md'
        self.original = ('Project instructions\n' + FRAGMENT + '\nKeep user text: 5MB 2 compactions ☀.\n').encode()
        self.target.write_bytes(self.original)
        self.spec = {'schema':1, 'home':str(self.home), 'managed_root':str(self.root),
                     'targets':[{'recipe':'legacy-project-size-1','project':str(self.project),'fragment':FRAGMENT}]}
        self.sp = self.private/'spec.json'; self.save_spec()
        self.release('1'); plan = k.plan(self.package,self.root,[])
        k.apply(self.package,self.root,[],plan['plan_id'])
        self.release('2')

    def save_spec(self):
        self.sp.write_bytes(k.encode(self.spec)); self.sp.chmod(0o600)

    def release(self, version, entry=True):
        if self.package.exists(): shutil.rmtree(self.package)
        self.package.mkdir()
        files = {name:fixture_payload((ROOT/name).read_bytes()) for name in ('tools/kit.py','tools/capture_update.py','tools/instruction_update.py')}
        files['docs/version.md'] = version.encode()
        if entry: files['rules/agent-entry.md'] = b'# canonical rules\n'
        entries = []
        for name,raw in files.items():
            path=self.package/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(raw)
            entries.append({'path':name,'sha256':k.digest(raw),'component':'core'})
        (self.package/'release-manifest.json').write_bytes(k.encode({'schema_version':2,'version':version,'components':{'core':{}},'files':entries}))
        (self.package/'checksums.sha256').write_text(''.join(k.digest(p.read_bytes())+'  '+str(p.relative_to(self.package))+'\n' for p in sorted(self.package.rglob('*')) if p.is_file()))

    def plan(self, explicit=True):
        return u.plan(k,self.package,self.root,[],self.sp if explicit else None)

    def apply(self, explicit=True):
        p=self.plan(explicit)
        return u.apply(k,self.package,self.root,[],self.sp if explicit else None,None,p['plan_id'],True)

    def rollback(self, ident):
        p=u.rollback_plan(k,self.root,ident)
        return u.rollback(k,self.root,ident,p['plan_id'],True)

    def seed_spec(self):
        # Literal destinations: an independent oracle for the recipe map in production.
        paths = {'seed-agents-entry': self.home/'.agents'/'AGENTS.md',
                 'seed-claude-entry': self.home/'.claude'/'CLAUDE.md',
                 'seed-codex-entry': self.home/'.codex'/'AGENTS.md'}
        self.spec['targets'] = [{'recipe': recipe, 'project': None, 'fragment': ''} for recipe in paths]
        self.save_spec()
        return paths

    def snapshot(self):
        """Every entry under the fixture base: type, mode, inode and bytes or link text."""
        found = {}
        for path in sorted(self.base.rglob('*')):
            info = path.lstat()
            content = os.readlink(path) if path.is_symlink() else path.read_bytes() if path.is_file() else None
            found[str(path)] = (info.st_mode, info.st_ino, content)
        return found

    def test_seed_unwritable_parent_refused_before_any_write(self):
        paths = self.seed_spec(); codex = paths['seed-codex-entry'].parent
        codex.mkdir(mode=0o500); self.addCleanup(codex.chmod, 0o700)
        with patch.dict(os.environ, {'CODEX_HOME': str(codex)}):
            before = self.snapshot()
            with self.assertRaisesRegex(ValueError, 'not writable'): self.plan()
            with self.assertRaisesRegex(ValueError, 'not writable'): self.apply()
            self.assertEqual(before, self.snapshot())
            codex.chmod(0o700); first = self.apply(); self.assertEqual('APPLIED', first['status'])
            codex.chmod(0o500)  # a readable NOOP needs no write access
            self.assertEqual('NOOP', self.plan(False)['status'])

    def test_seed_unreadable_parent_refused_before_any_write(self):
        paths = self.seed_spec(); codex = paths['seed-codex-entry'].parent
        codex.mkdir(mode=0o300); self.addCleanup(codex.chmod, 0o700)
        with patch.dict(os.environ, {'CODEX_HOME': str(codex)}):
            codex.chmod(0o700); before = self.snapshot(); codex.chmod(0o300)
            with self.assertRaises(ValueError): self.plan()
            with self.assertRaises(ValueError): self.apply()
            self.assertEqual(0o300, codex.stat().st_mode & 0o777)
            codex.chmod(0o700)
            self.assertEqual(before, self.snapshot())

    def test_seed_discovery_and_target_refusals_before_any_write(self):
        paths = self.seed_spec(); codex = paths['seed-codex-entry']
        def refused(environment):
            before = self.snapshot()
            with patch.dict(os.environ, environment, clear=True), self.assertRaises(ValueError) as caught: self.plan()
            self.assertEqual(before, self.snapshot())
            return k.blocked_reason(caught.exception)
        refused({'CODEX_HOME': str(self.home/'elsewhere')})
        codex.parent.mkdir(); override = codex.with_name('AGENTS.override.md'); override.symlink_to(self.home/'absent')
        refused({}); override.unlink()
        other = self.base/'outside'; other.write_bytes(b''); os.link(other, codex)
        refused({}); codex.unlink()
        with patch.dict(os.environ, {}, clear=True):
            first = self.apply(); self.assertEqual('APPLIED', first['status'])
            for recipe, path in paths.items():
                self.assertEqual(u.replacement(self.root, recipe), path.read_text())
        owned = paths['seed-agents-entry']; raw = owned.read_bytes()
        owned.write_bytes(raw + b'drift')
        self.assertEqual('SEED_TARGET_CHANGED: a seeded global instruction entry is missing or edited; restore the generated '
                         'bytes or roll back the registration, then re-plan. recipe seed-agents-entry sha256 '
                         f'{k.digest(raw + b"drift")[:12]} expected {k.digest(raw)[:12]}', refused({}))
        # Moved aside, not unlinked: Linux may give a freed inode to the very next file.
        first_file = self.base/'first-entry'; owned.rename(first_file)
        self.assertTrue(refused({}).endswith(f'recipe seed-agents-entry sha256 none expected {k.digest(raw)[:12]}'))
        owned.write_bytes(raw); owned.chmod(0o644); self.assertNotEqual(first_file.stat().st_ino, owned.stat().st_ino)
        refused({})  # equal bytes on a new inode stay foreign
        self.assertEqual(raw, owned.read_bytes())

    def test_seed_rollback_restores_absent_codex(self):
        paths = self.seed_spec()
        with patch.dict(os.environ, {}, clear=True):
            first = self.apply(); self.assertEqual('APPLIED', first['status'])
            self.assertTrue(paths['seed-codex-entry'].is_file())
            self.assertEqual('ROLLED_BACK', self.rollback(first['transaction'])['status'])
        for path in paths.values(): self.assertFalse(os.path.lexists(path))

    def test_rollback_stopped_after_current_resumes_and_next_apply_works(self):
        self.seed_spec()
        with patch.dict(os.environ, {}, clear=True):
            first = self.apply(); self.release('3'); second = self.apply(False)
            current = self.root/k.STATE/u.CURRENT; real = k.guarded_write
            def stop(path, *args):
                real(path, *args)
                if path == current: raise KeyboardInterrupt()
            with patch.object(k, 'guarded_write', side_effect=stop), self.assertRaises(KeyboardInterrupt):
                self.rollback(second['transaction'])
            self.assertEqual('ROLLED_BACK', self.rollback(second['transaction'])['status'])
            self.release('4'); third = self.apply(False); self.assertEqual('APPLIED', third['status'])
            self.assertEqual('ROLLED_BACK', self.rollback(third['transaction'])['status'])
            self.assertEqual('ROLLED_BACK', self.rollback(first['transaction'])['status'])

    def test_seed_registration_ordinary_update_and_rollback(self):
        paths = self.seed_spec()
        codex = paths['seed-codex-entry']; codex.parent.mkdir(); codex.touch(); codex.chmod(0o600)
        with patch.dict(os.environ, {'CODEX_HOME': str(codex.parent)}):
            first = self.apply(); self.assertEqual('APPLIED', first['status'])
            for recipe, path in paths.items():
                self.assertEqual(u.replacement(self.root, recipe), path.read_text())
            self.assertEqual(0o600, codex.stat().st_mode & 0o777)
            self.assertIn('@'+str(self.root/'rules/agent-entry.md'), paths['seed-claude-entry'].read_text())
            self.assertEqual('NOOP', self.plan(False)['status'])
            self.release('3'); second = self.apply(False)
            self.assertEqual('APPLIED', second['status'])
            self.assertEqual('ROLLED_BACK', self.rollback(second['transaction'])['status'])
            self.assertEqual('ROLLED_BACK', self.rollback(first['transaction'])['status'])
        self.assertTrue(codex.is_file()); self.assertEqual(b'', codex.read_bytes())
        self.assertEqual(0o600, codex.stat().st_mode & 0o777)
        self.assertFalse(paths['seed-agents-entry'].exists())
        self.assertFalse(paths['seed-claude-entry'].exists())

    def test_empty_codex_restoration_without_creator_is_recorded_before_publication(self):
        # The empty Codex file existed before the seed, so no receipt created it; its restoration is still recorded.
        paths = self.seed_spec(); codex = paths['seed-codex-entry']
        codex.parent.mkdir(); codex.touch(); codex.chmod(0o600)
        real = os.replace
        def stop(src, dst, *args, **kwargs):
            real(src, dst, *args, **kwargs)
            if Path(dst) == codex: raise KeyboardInterrupt()
        with patch.dict(os.environ, {'CODEX_HOME': str(codex.parent)}):
            for substitute in (False, True):
                with self.subTest(substitute=substitute):
                    ident = self.apply()['transaction']
                    with patch.object(os, 'replace', side_effect=stop), self.assertRaises(KeyboardInterrupt):
                        self.rollback(ident)
                    self.assertEqual(b'', codex.read_bytes())
                    record = u.read_receipt(k, self.root/k.STATE/u.RECEIPTS/(ident+'.json'))['restorations'][str(codex)]
                    self.assertEqual(codex.stat().st_ino, record['identity']['ino'])
                    self.assertEqual(k.digest(b''), record['identity']['sha256'])
                    if not substitute:
                        self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])
                        self.assertEqual(record['identity']['ino'], codex.stat().st_ino)
                        continue
                    other = codex.with_name('other'); other.touch(); other.chmod(0o600); real(other, codex)
                    swapped = codex.stat().st_ino; self.assertNotEqual(record['identity']['ino'], swapped)
                    with self.assertRaisesRegex(ValueError, 'restoration destination changed'): self.rollback(ident)
                    self.assertEqual(swapped, codex.stat().st_ino); self.assertEqual(b'', codex.read_bytes())
                    self.assertEqual(0o600, codex.stat().st_mode & 0o777)

    def test_seed_preflight_refuses_foreign_identical_and_wrong_parent(self):
        paths = self.seed_spec(); target = paths['seed-claude-entry']
        with patch.dict(os.environ, {'CODEX_HOME': str(self.home/'.codex')}):
            target.parent.mkdir(); target.write_text(u.replacement(self.root, 'seed-claude-entry'))
            with self.assertRaises(ValueError): self.plan()
            target.unlink(); target.parent.rmdir(); target.parent.write_text('wrong parent')
            with self.assertRaises(ValueError): self.plan()
            self.assertFalse(paths['seed-agents-entry'].exists())
            self.assertFalse((self.root/k.STATE/u.PENDING).exists())

    def test_seed_and_metadata_publication_stop_rollback_retry(self):
        paths = self.seed_spec(); rename = k.rename_exclusive
        for name in ('owner.json', 'AGENTS.md', u.REG, u.CURRENT):
            for published in (False, True):
                with self.subTest(name=name, published=published):
                    # The owner binding intentionally persists after a published owner stop.
                    owner = self.home/u.HOME_STATE/'owner.json'
                    if name == 'owner.json' and owner.exists(): owner.unlink()
                    def stop(stage, target):
                        if target.name != name: return rename(stage, target)
                        if published: rename(stage, target)
                        raise KeyboardInterrupt()
                    with patch.dict(os.environ, {'CODEX_HOME': str(self.home/'.codex')}):
                        with patch.object(k, 'rename_exclusive', side_effect=stop), self.assertRaises(KeyboardInterrupt):
                            self.apply()
                        ident = k.read_json(self.root/k.STATE/u.PENDING)['id']
                        tx = u.read_receipt(k, self.root/k.STATE/u.RECEIPTS/(ident+'.json'))
                        target = next(Path(p) for p in tx['creations'] if Path(p).name == name)
                        stage = target.parent/tx['creations'][str(target)]['stage']
                        self.assertEqual(not published, stage.exists())
                        self.assertEqual(published, target.exists())
                        self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])
                        self.assertFalse(stage.exists())
                        self.assertEqual(name == 'owner.json' and published, target.exists())
                        result = self.apply(); self.assertEqual('APPLIED', result['status'])
                        self.assertFalse(list(self.home.rglob('.kit-*')))
                        self.assertEqual('ROLLED_BACK', self.rollback(result['transaction'])['status'])

    def test_prepared_owner_stage_survives_second_rollback_interruption(self):
        # Apply stops before owner.json is published (still PREPARED, nothing delegated);
        # the first rollback then stops at, or just after, stage cleanup. A retry must finish.
        self.seed_spec(); rename = k.rename_exclusive; remove = k.remove_stages
        owner = self.home/u.HOME_STATE/'owner.json'
        def stop_owner(stage, target):
            if target != owner: return rename(stage, target)
            raise KeyboardInterrupt()
        def at_start(tx): raise KeyboardInterrupt()
        def after_cleanup(tx): remove(tx); raise KeyboardInterrupt()
        for cut in (at_start, after_cleanup):
            with self.subTest(cut=cut.__name__), patch.dict(os.environ, {'CODEX_HOME': str(self.home/'.codex')}):
                with patch.object(k, 'rename_exclusive', side_effect=stop_owner), self.assertRaises(KeyboardInterrupt):
                    self.apply()
                ident = k.read_json(self.root/k.STATE/u.PENDING)['id']
                tx = u.read_receipt(k, self.root/k.STATE/u.RECEIPTS/(ident+'.json'))
                self.assertEqual('PREPARED', tx['status'])
                stage = owner.parent/tx['creations'][str(owner)]['stage']
                self.assertTrue(stage.exists())
                with patch.object(k, 'remove_stages', side_effect=cut), self.assertRaises(KeyboardInterrupt):
                    self.rollback(ident)
                self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])
                self.assertFalse(stage.exists()); self.assertFalse(owner.exists())
                self.assertFalse((self.root/k.STATE/u.PENDING).exists())
                self.assertFalse(list(self.home.rglob('.kit-*')))

    def test_seed_rollback_refuses_foreign_stage_and_destination(self):
        paths = self.seed_spec(); target = paths['seed-agents-entry']; rename = k.rename_exclusive
        def stop(stage, destination):
            if destination != target: return rename(stage, destination)
            raise KeyboardInterrupt()
        with patch.dict(os.environ, {'CODEX_HOME': str(self.home/'.codex')}):
            with patch.object(k, 'rename_exclusive', side_effect=stop), self.assertRaises(KeyboardInterrupt):
                self.apply()
            ident = k.read_json(self.root/k.STATE/u.PENDING)['id']
            tx = u.read_receipt(k, self.root/k.STATE/u.RECEIPTS/(ident+'.json'))
            record = tx['creations'][str(target)]; stage = target.parent/record['stage']
            raw = stage.read_bytes()
            target.write_bytes(raw); target.chmod(0o644)
            with self.assertRaises(ValueError): self.rollback(ident)
            self.assertEqual(raw, target.read_bytes()); self.assertEqual(raw, stage.read_bytes())
            target.unlink()
            replacement = stage.with_name('foreign-stage'); replacement.write_bytes(raw); replacement.chmod(0o644)
            os.replace(replacement, stage)
            with self.assertRaises(ValueError): self.rollback(ident)
            self.assertEqual(raw, stage.read_bytes())

    def test_seed_registered_equal_inode_swap_and_scope_change_refused(self):
        paths = self.seed_spec(); target = paths['seed-agents-entry']
        with patch.dict(os.environ, {'CODEX_HOME': str(self.home/'.codex')}):
            result = self.apply(); self.assertEqual('APPLIED', result['status'])
            self.spec['targets'].pop(); self.save_spec()
            with self.assertRaises(ValueError): self.plan()
            self.assertEqual('NOOP', self.plan(False)['status'])
            replacement = target.with_name('foreign'); replacement.write_bytes(target.read_bytes()); replacement.chmod(0o644)
            os.replace(replacement, target)
            with self.assertRaises(ValueError): self.plan(False)
            with self.assertRaises(ValueError): self.rollback(result['transaction'])
            self.assertEqual(u.replacement(self.root, 'seed-agents-entry'), target.read_text())

    def test_recipe_commitment_and_happy_lifecycle(self):
        self.assertEqual(u.KNOWN['legacy-project-size-1'],k.digest(FRAGMENT.encode()))
        before=self.target.read_bytes();p=self.plan()
        self.assertEqual(before,self.target.read_bytes())
        self.assertNotIn(FRAGMENT,json.dumps(u.public(p),ensure_ascii=False))
        result=self.apply();self.assertEqual(result['status'],'APPLIED')
        self.assertIn(b'Keep user text: 5MB 2 compactions',self.target.read_bytes())
        self.assertNotIn(FRAGMENT,self.target.read_text())
        self.assertEqual(self.plan(False)['status'],'NOOP')
        self.assertEqual(self.rollback(result['transaction'])['status'],'ROLLED_BACK')
        self.assertEqual(self.target.read_bytes(),self.original)
        self.assertEqual(k.current(self.root)['version'],'1')
        self.assertEqual(self.rollback(result['transaction'])['status'],'NOOP')

    def test_retired_recipe_ids_still_validate_without_plaintext(self):
        # Retired ids are rebuilt from hex so neither source file carries them in plaintext.
        retired = ['legacy-'+bytes.fromhex(h).decode()+'-size' for h in ('636f7572736573','63617373696f70656961')]
        self.assertEqual([u.known_recipe(r) for r in retired],['legacy-project-size-1','legacy-project-size-2'])
        source=(ROOT/'tools/instruction_update.py').read_text()+(ROOT/'tests/install/test_instruction_update.py').read_text()
        for r in retired: self.assertNotIn(r,source)
        self.assertIsNone(u.known_recipe('legacy-project-size-3'))
        self.assertEqual(u.known_recipe('legacy-project-size-2'),'legacy-project-size-2')
        # Shipped fragment commitments are unchanged by the rename.
        shipped=load('instructions_shipped_policy',ROOT/'tools/instruction_update.py').KNOWN
        self.assertEqual(shipped['legacy-project-size-1'],REAL_SIZE_1_HASH)
        self.assertEqual(shipped['legacy-project-size-2'],'ae2a224321eea03fa5afbff98d45d8f2039a7794e71a26660ec66e602c1deb48')
        # Old and new id of one recipe count as a duplicate.
        dup=dict(self.spec,targets=[dict(self.spec['targets'][0],recipe=retired[0]),self.spec['targets'][0]])
        with self.assertRaises(ValueError):u.validate_spec(k,self.root,dup)
        # A registration naming the retired id validates and runs the full lifecycle unchanged.
        self.spec['targets'][0]['recipe']=retired[0];self.save_spec()
        home,targets=u.validate_spec(k,self.root,self.spec)
        self.assertEqual(targets[0][0]['recipe'],retired[0])
        result=self.apply();self.assertEqual(result['status'],'APPLIED')
        self.assertNotIn(FRAGMENT,self.target.read_text())
        self.assertEqual(self.plan(False)['status'],'NOOP')
        self.assertEqual(self.rollback(result['transaction'])['status'],'ROLLED_BACK')
        self.assertEqual(self.target.read_bytes(),self.original)

    def test_unknown_duplicate_mixed_and_encoding_preserve(self):
        canonical=u.replacement(self.root,'legacy-project-size-1')
        for text in ('unknown',FRAGMENT+FRAGMENT,FRAGMENT+canonical,'\ufeff'+FRAGMENT,FRAGMENT.replace('\n','\r\n'),FRAGMENT+'\n'+FRAGMENT):
            with self.subTest(text=text[:12]):
                self.target.write_text(text);before=self.target.read_bytes()
                with self.assertRaises(ValueError):self.plan()
                self.assertEqual(self.target.read_bytes(),before)
                self.assertEqual(k.current(self.root)['version'],'1')

    def test_target_symlink_hardlink_and_oversize_block(self):
        self.target.unlink();self.target.symlink_to(self.sp)
        with self.assertRaises(ValueError):self.plan()
        self.target.unlink();os.link(self.sp,self.target)
        with self.assertRaises(ValueError):self.plan()
        self.target.unlink();self.target.write_bytes(self.original+b'x'*u.MAX_DOCUMENT)
        with self.assertRaises(ValueError):self.plan()

    def test_private_spec_and_duplicate_json(self):
        self.sp.chmod(0o644)
        with self.assertRaises(ValueError):self.plan()
        self.sp.chmod(0o600);self.sp.write_text('{"schema":1,"schema":1}')
        with self.assertRaises(ValueError):self.plan()

    def test_missing_canonical_entry_blocks_before_child(self):
        self.release('2',entry=False)
        with self.assertRaises(ValueError):self.plan()
        self.assertEqual(k.current(self.root)['version'],'1')
        self.assertEqual(self.target.read_bytes(),self.original)

    def test_stale_plan_and_direct_bypass(self):
        p=self.plan();self.target.write_bytes(self.original+b'owner edit\n')
        with self.assertRaises(ValueError):u.apply(k,self.package,self.root,[],self.sp,None,p['plan_id'],True)
        self.target.write_bytes(self.original);r=self.apply()
        with self.assertRaises(ValueError):k.apply(self.package,self.root,[],k.plan(self.package,self.root,[])['plan_id'])
        with self.assertRaises(ValueError):k.rollback(self.root,r['base_transaction'],'ignored')

    def test_concurrent_change_after_child_preserved_and_rollback_blocked(self):
        original=k.apply
        def edit(*args):
            result=original(*args);self.target.write_bytes(self.original+b'concurrent owner\n');return result
        with patch.object(k,'apply',side_effect=edit):r=self.apply()
        self.assertEqual(r['status'],'BLOCKED')
        self.assertIn(b'concurrent owner',self.target.read_bytes())
        with self.assertRaises(ValueError):self.rollback(r['transaction'])

    def test_crash_after_child_commit_before_result_save(self):
        original=k.apply
        def crash(*args):original(*args);raise KeyboardInterrupt()
        with patch.object(k,'apply',side_effect=crash), self.assertRaises(KeyboardInterrupt):self.apply()
        ident=k.read_json(self.root/k.STATE/u.PENDING)['id']
        self.assertEqual(self.rollback(ident)['status'],'ROLLED_BACK')
        self.assertEqual(self.target.read_bytes(),self.original)

    def test_backups_private_and_verified_before_restore(self):
        r=self.apply();path=self.root/k.STATE/u.RECEIPTS/(r['transaction']+'.json')
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777,0o700)
        tx=k.read_tx(path);tx['plan']['_instructions']['files'][0]['old']=base64.b64encode(b'corrupt').decode();k.write_tx(path,tx)
        before=self.target.read_bytes()
        with self.assertRaises(ValueError):self.rollback(r['transaction'])
        self.assertEqual(before,self.target.read_bytes())

    def test_old_outer_receipt_cannot_rollback_newer_update(self):
        first=self.apply();self.release('3');second=self.apply(False)
        self.assertEqual(second['status'],'APPLIED')
        with self.assertRaises(ValueError):self.rollback(first['transaction'])
        self.assertEqual(self.rollback(second['transaction'])['status'],'ROLLED_BACK')
        self.assertEqual(self.rollback(first['transaction'])['status'],'ROLLED_BACK')

    def test_rolledback_cleanup_checks_all_outputs(self):
        r=self.apply();self.rollback(r['transaction'])
        k.atomic(self.root/k.STATE/u.PENDING,k.encode({'id':r['transaction']}))
        self.assertEqual(self.rollback(r['transaction'])['status'],'NOOP')
        self.assertFalse((self.root/k.STATE/u.PENDING).exists())
        self.target.write_bytes(self.original+b'owner\n')
        with self.assertRaises(ValueError):self.rollback(r['transaction'])

    def add_fixture_global(self):
        fragment = '# fixture global legacy body\n'
        path = self.home/'.agents/AGENTS.md';path.parent.mkdir(exist_ok=True);path.write_text(fragment+'Owner suffix 42 MB\n')
        self.spec['targets'].append({'recipe':'legacy-agents-entry','project':None,'fragment':fragment});self.save_spec()
        return path, patch.dict(u.KNOWN, {'legacy-agents-entry':k.digest(fragment.encode())})

    def test_exact_global_prefix_preserves_suffix_and_parity(self):
        path, policy=self.add_fixture_global()
        with policy:
            r=self.apply();text=path.read_text()
            for marker in ('Before work, skills or delegation', 'single source', 'bounded progress/results', 'full raw agent', 'launched versus returned', 'same model', 'task-resume and archive-search'):
                self.assertIn(marker,text)
            self.assertTrue(text.endswith('Owner suffix 42 MB\n'))
            self.assertEqual(self.plan(False)['status'],'NOOP')
            self.rollback(r['transaction'])
            path.write_text('unknown prefix\n'+path.read_text())
            with self.assertRaises(ValueError):self.plan()

    def test_preimages_durable_before_delegation(self):
        original=k.apply
        def inspect(*args):
            pending=k.read_json(self.root/k.STATE/u.PENDING)
            tx=u.read_receipt(k,self.root/k.STATE/u.RECEIPTS/(pending['id']+'.json'))
            self.assertEqual(tx['status'],'DELEGATING')
            self.assertEqual(u.decode(k,tx['plan']['_instructions']['files'][0]['old'],tx['plan']['_instructions']['files'][0]['before']),self.original)
            return original(*args)
        with patch.object(k,'apply',side_effect=inspect):self.assertEqual(self.apply()['status'],'APPLIED')

    def stopped_delegation(self, at_receipt):
        """Register, then stop a delegated plain kit update before any payload write; return the outer id."""
        self.apply(); self.release('3')
        real = k.atomic
        def stop(path, *a, **kw):
            path = Path(path)
            if path.parent.name == 'objects' and not at_receipt: raise KeyboardInterrupt
            r = real(path, *a, **kw)
            if at_receipt and path.parent.name == 'receipts' and k.read_json(path).get('status') == 'APPLYING':
                raise KeyboardInterrupt
            return r
        with patch.object(k, 'atomic', side_effect=stop), self.assertRaises(KeyboardInterrupt):
            self.apply(False)
        return k.read_json(self.root/k.STATE/u.PENDING)['id']

    def test_unstarted_delegation_rolls_back_and_keeps_receipt(self):
        for at_receipt in (False, True):
            with self.subTest(at_receipt=at_receipt):
                self.setUp()
                ident = self.stopped_delegation(at_receipt)
                kits = {p.name: p.read_bytes() for p in (self.root/k.STATE/'receipts').glob('*.json')}
                self.assertEqual(self.rollback(ident)['status'], 'ROLLED_BACK')
                self.assertEqual(kits, {p.name: p.read_bytes() for p in (self.root/k.STATE/'receipts').glob('*.json')})
                self.assertFalse((self.root/k.STATE/u.PENDING).exists())
                self.assertEqual('APPLIED', self.apply(False)['status'])

    def test_unstarted_delegation_drift_still_blocks(self):
        def changed_payload():
            (self.root/'docs/version.md').write_text('edited')
        def changed_installed():
            path = self.root/k.STATE/'installed.json'; path.write_bytes(path.read_bytes()+b'\n')
        cases = (('payload', changed_payload, True), ('payload-no-receipt', changed_payload, False),
                 ('installed', changed_installed, True), ('installed-no-receipt', changed_installed, False),
                 ('receipts', None, True))
        for name, damage, at_receipt in cases:
            with self.subTest(name):
                self.setUp()
                ident = self.stopped_delegation(at_receipt)
                if name == 'receipts':
                    for p in (self.root/k.STATE/'receipts').glob('*.json'):
                        if k.read_json(p).get('status') == 'APPLYING': first = p
                    raw = k.read_json(first); raw.pop('integrity'); raw['id'] = 'f'*32
                    k.write_tx(first.parent/('f'*32+'.json'), raw)
                else:
                    damage()
                with self.assertRaises(ValueError):
                    u.rollback_plan(k, self.root, ident)

    def test_unstarted_delegation_refuses_receipt_with_evidence(self):
        edits = {'applied': lambda r: r.update(applied=[r['plan']['changes'][0]['path']]),
                 'creations': lambda r: r.update(creations={'x': {}}),
                 'restorations': lambda r: r.update(restorations={'x': {}}),
                 'status': lambda r: r.update(status='APPLIED'),
                 'plan': lambda r: r['plan'].update(plan_id='0'*64),
                 'root': lambda r: r['plan'].update(root=str(self.base)),
                 'id': lambda r: r.update(id='e'*32)}
        for name, edit in edits.items():
            with self.subTest(name):
                self.setUp()
                ident = self.stopped_delegation(True)
                for path in (self.root/k.STATE/'receipts').glob('*.json'):
                    raw = k.read_tx(path)
                    if raw['status'] == 'APPLYING':
                        edit(raw); k.write_tx(path, raw)
                with self.assertRaises(ValueError):
                    u.rollback_plan(k, self.root, ident)

    def test_full_receipt_history_refuses_a_changing_delegation(self):
        self.apply(); self.release('3')
        count = len(list((self.root/k.STATE/'receipts').glob('*.json')))
        with patch.object(u, 'MAX_RECEIPTS', count):
            with self.assertRaisesRegex(ValueError, 'history is full'):
                self.plan(False)
            self.assertFalse((self.root/k.STATE/u.PENDING).exists())
        with patch.object(u, 'MAX_RECEIPTS', count + 1):
            self.assertEqual('APPLIED', self.apply(False)['status'])

    def test_second_document_failure_restores_first(self):
        path,policy=self.add_fixture_global();before=path.read_bytes();real=k.guarded_write
        def fail(target,*args):
            if Path(target)==path:raise OSError('injected document failure')
            return real(target,*args)
        with policy:
            with patch.object(k,'guarded_write',side_effect=fail):r=self.apply()
            self.assertEqual(r['status'],'BLOCKED')
            self.assertNotEqual(self.target.read_bytes(),self.original)
            self.assertEqual(path.read_bytes(),before)
            self.assertEqual(self.rollback(r['transaction'])['status'],'ROLLED_BACK')
            self.assertEqual(self.target.read_bytes(),self.original)

    def test_rollback_crash_at_document_and_after_child(self):
        for stage in ('document','child'):
            with self.subTest(stage=stage):
                r=self.apply();real_write=k.guarded_write;real_rb=k.rollback
                def crash_write(path,*args):
                    result=real_write(path,*args)
                    if Path(path)==self.target:raise KeyboardInterrupt()
                    return result
                def crash_rb(*args):real_rb(*args);raise KeyboardInterrupt()
                manager=patch.object(k,'guarded_write',side_effect=crash_write) if stage=='document' else patch.object(k,'rollback',side_effect=crash_rb)
                with manager,self.assertRaises(KeyboardInterrupt):self.rollback(r['transaction'])
                self.assertEqual(self.rollback(r['transaction'])['status'],'ROLLED_BACK')
                self.assertEqual(self.target.read_bytes(),self.original)

    def test_prepared_crash_without_delegation_is_recoverable(self):
        real=k.atomic
        def crash(path,*args,**kw):
            result=real(path,*args,**kw)
            if Path(path)==self.root/k.STATE/u.PENDING:raise KeyboardInterrupt()
            return result
        with patch.object(k,'atomic',side_effect=crash),self.assertRaises(KeyboardInterrupt):self.apply()
        ident=k.read_json(self.root/k.STATE/u.PENDING)['id']
        self.assertEqual(self.rollback(ident)['status'],'ROLLED_BACK')

    def test_delegating_zero_new_receipts_rolls_back_without_replay(self):
        installed=(self.root/k.STATE/'installed.json').read_bytes()
        with patch.object(k,'apply',side_effect=KeyboardInterrupt),self.assertRaises(KeyboardInterrupt):self.apply()
        ident=k.read_json(self.root/k.STATE/u.PENDING)['id']
        with patch.object(k,'apply',side_effect=AssertionError('replayed')):
            self.assertEqual(self.rollback(ident)['status'],'ROLLED_BACK')
        self.assertEqual(self.target.read_bytes(),self.original)
        self.assertEqual(installed,(self.root/k.STATE/'installed.json').read_bytes())
        (self.root/k.STATE/'installed.json').write_bytes(installed+b'\n')
        with patch.object(k,'apply',side_effect=KeyboardInterrupt),self.assertRaises(KeyboardInterrupt):self.apply()
        ident=k.read_json(self.root/k.STATE/u.PENDING)['id']
        (self.root/k.STATE/'installed.json').write_bytes(installed)
        with self.assertRaises(ValueError):self.rollback(ident)

    def test_second_kit_for_the_same_home_is_refused_naming_the_first(self):  # T15 A17
        self.apply()
        other = self.home/'other-kit'
        p = k.plan(self.package, other, []); k.apply(self.package, other, [], p['plan_id'])
        sp = self.private/'spec2.json'; sp.write_bytes(k.encode({**self.spec, 'managed_root': str(other)})); sp.chmod(0o600)
        before = self.target.read_bytes()
        with self.assertRaises(ValueError) as cm: u.plan(k, self.package, other, [], sp)
        reason = k.blocked_reason(cm.exception)
        self.assertTrue(reason.startswith('HOME_BOUND_TO_ANOTHER_KIT'), reason)
        self.assertIn(str(self.root), reason)
        self.assertEqual(before, self.target.read_bytes())

    def test_home_binding_and_same_home_lock(self):
        import fcntl
        self.apply();other=self.home/'other-kit';other.mkdir()
        with self.assertRaises(ValueError):u.check_home(k,self.home,other)
        with u.locks(k,self.root,self.home):
            with self.assertRaises(BlockingIOError):
                with u.locks(k,self.root,self.home):pass

    def test_outer_only_child_noop_lineage(self):
        # Install current package before initial registration: child is NOOP.
        p=k.plan(self.package,self.root,[]);k.apply(self.package,self.root,[],p['plan_id'])
        r=self.apply();self.assertIsNone(r['base_transaction'])
        self.assertEqual(self.rollback(r['transaction'])['status'],'ROLLED_BACK')
        self.assertEqual(k.current(self.root)['version'],'2')

    def test_small_receipt_limit_blocks_before_delegation(self):
        with patch.object(k,'MAX',70000),self.assertRaises(ValueError):self.plan()
        self.assertEqual(self.target.read_bytes(),self.original)
        self.assertFalse((self.root/k.STATE/u.PENDING).exists())

    def add_codex(self, content=b''):
        path=self.home/'.codex/AGENTS.md';path.parent.mkdir(exist_ok=True);path.write_bytes(content)
        self.spec['targets'].append({'recipe':'empty-codex-entry','project':None,'fragment':''});self.save_spec()
        return path

    def test_codex_empty_to_explicit_pointer_and_rollback(self):
        path=self.add_codex()
        with patch.dict(os.environ,{},clear=True):
            r=self.apply();text=path.read_text()
            self.assertIn('Before work, skills or delegation',text)
            self.assertIn('verified repository root',text)
            self.assertIn('AGENTS.local.md if present',text)
            self.assertNotIn('\n@',text)
            self.assertEqual(self.plan(False)['status'],'NOOP')
            self.rollback(r['transaction']);self.assertEqual(path.read_bytes(),b'')

    def test_codex_already_canonical_rollback_preserves_preimage(self):
        content=u.replacement(self.root,'empty-codex-entry').encode();path=self.add_codex(content)
        with patch.dict(os.environ,{},clear=True):
            r=self.apply();self.rollback(r['transaction'])
        self.assertEqual(path.read_bytes(),content)

    def test_codex_unknown_missing_override_and_alternate_home(self):
        path=self.add_codex(b'owner instructions')
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(ValueError):self.plan()
            path.unlink()
            with self.assertRaises(ValueError):self.plan()
            path.write_bytes(b'')
            override=path.with_name('AGENTS.override.md');override.symlink_to(self.home/'absent')
            with self.assertRaises(ValueError):self.plan()
            override.unlink()
            with patch.dict(os.environ,{'CODEX_HOME':str(self.home/'elsewhere')}):
                with self.assertRaises(ValueError):self.plan()
            with patch.dict(os.environ,{'CODEX_HOME':str(path.parent)}):self.plan()

    def test_codex_discovery_drift_after_child_blocks_hostwrites(self):
        path=self.add_codex();original=k.apply
        def change(*args):
            result=original(*args);path.with_name('AGENTS.override.md').write_text('owner');return result
        with patch.dict(os.environ,{},clear=True),patch.object(k,'apply',side_effect=change):r=self.apply()
        self.assertEqual(r['status'],'BLOCKED');self.assertEqual(path.read_bytes(),b'')
        self.assertEqual(self.target.read_bytes(),self.original)

    def test_codex_env_change_invalidates_dryrun(self):
        self.add_codex()
        with patch.dict(os.environ,{},clear=True):
            p=self.plan()
            with patch.dict(os.environ,{'CODEX_HOME':str(self.home/'.codex')}):
                with self.assertRaises(ValueError):u.apply(k,self.package,self.root,[],self.sp,None,p['plan_id'],True)
        self.assertFalse((self.root/k.STATE/u.PENDING).exists())

    def test_existing_recipes_still_reject_empty_fragment(self):
        self.spec['targets'][0]['fragment']='';self.save_spec()
        with self.assertRaises(ValueError):self.plan()

    def test_rollback_pins_document_and_metadata_before_staging(self):
        for target_kind in ('document', 'registration', 'lineage'):
            with self.subTest(target_kind=target_kind):
                r=self.apply();before=self.target.read_bytes();real=u.save
                changed = self.target if target_kind=='document' else self.root/k.STATE/(u.REG if target_kind=='registration' else u.CURRENT)
                original=changed.read_bytes()
                def edit_after_stage(*args):
                    result=real(*args)
                    if args[2]['status']=='ROLLING_BACK':changed.write_bytes(original+b' ')
                    return result
                with patch.object(u,'save',side_effect=edit_after_stage),self.assertRaises(ValueError):self.rollback(r['transaction'])
                self.assertEqual(changed.read_bytes(),original+b' ')
                if target_kind!='document':self.assertEqual(self.target.read_bytes(),before)
                changed.write_bytes(original)
                self.assertEqual(self.rollback(r['transaction'])['status'],'ROLLED_BACK')

    def test_child_terminal_receipt_before_pending_cleanup_is_recoverable(self):
        r=self.apply();real=k.write_tx
        def crash(path,tx):
            result=real(path,tx)
            if Path(path).parent==self.root/k.STATE/'receipts' and tx['status']=='ROLLED_BACK':raise KeyboardInterrupt()
            return result
        with patch.object(k,'write_tx',side_effect=crash),self.assertRaises(KeyboardInterrupt):self.rollback(r['transaction'])
        self.assertEqual(k.pending(self.root),r['base_transaction'])
        self.assertEqual(self.rollback(r['transaction'])['status'],'ROLLED_BACK')
        self.assertIsNone(k.pending(self.root));self.assertEqual(self.target.read_bytes(),self.original)

    def test_child_terminal_cleanup_refuses_unrelated_change(self):
        r=self.apply();real=k.write_tx
        def crash(path,tx):
            result=real(path,tx)
            if Path(path).parent==self.root/k.STATE/'receipts' and tx['status']=='ROLLED_BACK':raise KeyboardInterrupt()
            return result
        with patch.object(k,'write_tx',side_effect=crash),self.assertRaises(KeyboardInterrupt):self.rollback(r['transaction'])
        (self.root/'docs/version.md').write_text('foreign edit')
        with self.assertRaises(ValueError):self.rollback(r['transaction'])
        self.assertEqual(k.pending(self.root),r['base_transaction'])

    def test_exact_residue_commitment_classifier(self):
        residue='SPECIFIC LEGACY RESIDUE'
        with patch.object(u,'RESIDUES',((len(residue),k.digest(residue.encode())),)):
            self.assertTrue(u.has_residue('prefix '+residue+' suffix'))
            self.assertFalse(u.has_residue('prefix SPECIFIC changed RESIDUE suffix'))
            self.target.write_text(FRAGMENT+' '+residue)
            with self.assertRaises(ValueError):self.plan()

    def test_cli_isolated_mode_from_unrelated_directory(self):
        cmd=[sys.executable,'-I','-B',str(self.package/'tools/kit.py'),'update','--package',str(self.package),'--root',str(self.root)]
        r=subprocess.run(cmd+['--instruction-spec',str(self.sp)],cwd=self.private,capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr);p=json.loads(r.stdout)
        r=subprocess.run(cmd+['--instruction-spec',str(self.sp),'--execute','--exclusive-window','--plan-id',p['plan_id']],cwd=self.private,capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr)
        # Use the actual installed updater without the original spec argument.
        cmd[3]=str(self.root/'tools/kit.py')
        r=subprocess.run(cmd,cwd=self.private,capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr);self.assertEqual(json.loads(r.stdout)['status'],'NOOP')


    def test_rollback_verifies_restored_state_strictly(self):
        r=self.apply();real=k.guarded_write
        def skip_target(path,*args):
            if Path(path)==self.target:return None   # a writer that silently leaves the target as it was
            return real(path,*args)
        with patch.object(k,'guarded_write',side_effect=skip_target),self.assertRaisesRegex(ValueError,'did not restore'):
            self.rollback(r['transaction'])
        receipt=json.loads((self.root/k.STATE/u.RECEIPTS/(r['transaction']+'.json')).read_text())
        self.assertNotEqual('ROLLED_BACK',receipt['status'])
        self.assertEqual('ROLLED_BACK',self.rollback(r['transaction'])['status'])
        self.assertEqual(self.target.read_bytes(),self.original)

    def test_hand_edit_names_target_and_accepted_states_without_a_path(self):
        r=self.apply();after=self.target.read_bytes()
        self.target.write_bytes(after+b'owner edit\n')
        with self.assertRaises(ValueError) as cm:u.rollback_plan(k,self.root,r['transaction'])
        msg=str(cm.exception)
        self.assertRegex(msg,r'^instruction user edit blocks rollback: target 1 recipe legacy-project-size-1 sha256 [0-9a-f]{12} expected [0-9a-f]{12} or [0-9a-f]{12}$')
        self.assertIn(k.digest(self.original)[:12],msg);self.assertIn(k.digest(after)[:12],msg)
        reason=k.blocked_reason(ValueError(msg))
        self.assertTrue(reason.startswith('INSTRUCTION_TARGET_EDITED'));self.assertIn('target 1 recipe legacy-project-size-1',reason)
        self.assertNotIn(str(self.base),reason)
        for crafted in (msg+' '+str(self.target),'instruction user edit blocks rollback: '+str(self.target)):
            leaked=k.blocked_reason(ValueError(crafted))
            self.assertTrue(leaked.startswith('INSTRUCTION_TARGET_EDITED'));self.assertNotIn(str(self.base),leaked);self.assertNotIn('target 1',leaked)
        self.target.write_bytes(after);self.assertEqual('ROLLED_BACK',self.rollback(r['transaction'])['status'])
        self.target.write_bytes(self.original+b'later edit\n')
        with self.assertRaises(ValueError) as cm:u.rollback_plan(k,self.root,r['transaction'])
        self.assertRegex(str(cm.exception),r'expected [0-9a-f]{12}$')   # terminal: only the before state is accepted


class MovedInstructionLineage(unittest.TestCase):
    """A kit that an older release moved keeps updating and rolling back its instructions.

    That move started the new root's lineage with a fresh current id and no instruction receipt; the
    move record is its only creator. The state is built by hand: no supported command makes it.
    """

    def setUp(self):
        self.t = t = InstructionTests('test_codex_empty_to_explicit_pointer_and_rollback')
        t.setUp(); self.addCleanup(t.doCleanups)
        env = patch.dict(os.environ, {}, clear=True); env.start(); self.addCleanup(env.stop)
        t.spec['targets'] = []; self.codex = t.add_codex()
        self.assertEqual('APPLIED', t.apply()['status'])
        old = t.root; self.new = t.home/'kit2'
        p = k.plan(t.package, self.new, []); k.apply(t.package, self.new, [], p['plan_id'])
        self.state = self.new/k.STATE
        registration = json.loads((old/k.STATE/u.REG).read_text().replace(str(old), str(self.new)))
        registration['spec_sha256'] = k.digest(k.encode(registration['spec']))
        k.atomic(self.state/u.REG, k.encode(registration))
        self.codex.write_text(self.codex.read_text().replace(str(old), str(self.new)))
        k.atomic(t.home/u.HOME_STATE/'owner.json', k.encode({'schema': 1, 'root': str(self.new)}))
        current = self.state/u.CURRENT
        k.atomic(current, k.encode({'id': 'a'*32, 'root': str(self.new), 'parent': None,
                                    'dependencies': u.fingerprint(k, self.new, None)}))
        self.record = self.state/'move-records'/('b'*32 + '.json')
        k.atomic(self.record, k.encode({'op': 'b'*32, 'from': str(old), 'to': str(self.new), 'workers': [], 'entries': [
            {'path': str(current), 'before': None, 'bytes': None, 'after': k.signature(current)}]}))
        t.root = self.new
        self.assertEqual('NOOP', t.plan(False)['status'])
        self.moved = {name: (self.state/name).read_bytes() for name in (u.CURRENT, u.REG)}
        self.moved_codex = self.codex.read_bytes()
        t.release('3')

    def assert_moved_baseline(self):
        self.assertEqual(self.moved, {name: (self.state/name).read_bytes() for name in self.moved})
        self.assertEqual(self.moved_codex, self.codex.read_bytes())
        self.assertFalse((self.state/u.PENDING).exists())

    def finish(self, ident):
        t = self.t
        self.assertEqual('ROLLED_BACK', t.rollback(ident)['status'])
        self.assert_moved_baseline()
        self.assertEqual('NOOP', u.rollback_plan(k, self.new, ident)['status'])
        self.assertEqual('2', k.current(self.new)['version'])
        t.release('2'); self.assertEqual('NOOP', t.plan(False)['status'])
        t.release('3'); again = t.apply(False)  # the moved lineage start stays usable
        self.assertEqual('APPLIED', again['status'], again)
        self.assertEqual('ROLLED_BACK', t.rollback(again['transaction'])['status'])

    def test_update_after_move_rolls_back(self):
        update = self.t.apply(False)
        self.assertEqual('APPLIED', update['status'], update)
        self.assertEqual('3', k.current(self.new)['version'])
        self.finish(update['transaction'])

    def test_previous_writer_first_update_after_move_rolls_back(self):
        update = self.t.apply(False)
        self.assertEqual('APPLIED', update['status'], update)
        # The previous writer recorded no creation or seed evidence in either receipt.
        path = self.state/u.RECEIPTS/(update['transaction'] + '.json')
        legacy = k.read_tx(path)
        for key in ('creations', 'seed_ownership'): legacy.pop(key, None)
        k.write_tx(path, legacy)
        base = self.state/'receipts'/(update['base_transaction'] + '.json')
        legacy = k.read_tx(base); legacy.pop('creations', None); k.write_tx(base, legacy)
        self.finish(update['transaction'])

    def test_unverified_parent_without_receipt_is_refused_before_writes(self):
        hidden = self.record.with_suffix('.hidden'); self.record.rename(hidden)
        with self.assertRaisesRegex(ValueError, 'missing instruction parent receipt'): self.t.apply(False)
        self.assert_moved_baseline(); self.assertEqual('2', k.current(self.new)['version'])
        hidden.rename(self.record)
        update = self.t.apply(False); self.assertEqual('APPLIED', update['status'], update)
        receipt = self.state/u.RECEIPTS/(update['transaction'] + '.json')
        self.record.rename(hidden)
        plan = u.rollback_plan(k, self.new, update['transaction'])
        with self.assertRaisesRegex(ValueError, 'missing instruction parent receipt'):
            u.rollback(k, self.new, update['transaction'], plan['plan_id'], True)
        self.assertEqual('APPLIED', k.read_tx(receipt)['status'])  # resolved before ROLLING_BACK
        self.assertFalse((self.state/u.PENDING).exists())
        hidden.rename(self.record)
        self.finish(update['transaction'])


class CaptureInstructionTests(unittest.TestCase):
    def setUp(self):
        policy=fixture_policy();policy.start();self.addCleanup(policy.stop)
        fixture=load('capture_instruction_fixture',ROOT/'tests/install/test_capture_update.py')
        self.ck=fixture.k;self.cf=fixture.UpdateTests();self.cf.setUp();self.addCleanup(self.cf.doCleanups)
        self.add_payload()
        result=self.cf.apply();self.assertEqual(result['status'],'APPLIED')
        self.cf.release('3');self.add_payload()
        self.project=self.cf.home/'instruction-project';(self.project/'.git').mkdir(parents=True)
        self.target=self.project/'CLAUDE.local.md';self.target.write_text(FRAGMENT)
        self.spec={'schema':1,'home':str(self.cf.home),'managed_root':str(self.cf.root),
                   'targets':[{'recipe':'legacy-project-size-1','project':str(self.project),'fragment':FRAGMENT}]}
        self.sp=self.cf.private/'instructions.json';self.sp.write_bytes(self.ck.encode(self.spec));self.sp.chmod(0o600)

    def add_payload(self):
        path=self.cf.pkg/'tools/instruction_update.py';path.write_bytes(fixture_payload((ROOT/'tools/instruction_update.py').read_bytes()))
        manifest=self.ck.read_json(self.cf.pkg/'release-manifest.json')
        manifest['files'].append({'path':'tools/instruction_update.py','sha256':self.ck.digest(path.read_bytes()),'component':'core'})
        (self.cf.pkg/'release-manifest.json').write_bytes(self.ck.encode(manifest))
        (self.cf.pkg/'checksums.sha256').write_text(''.join(self.ck.digest(p.read_bytes())+'  '+str(p.relative_to(self.cf.pkg))+'\n' for p in sorted(self.cf.pkg.rglob('*')) if p.is_file() and p.name!='checksums.sha256'))

    def plan(self):return u.plan(self.ck,self.cf.pkg,self.cf.root,[],self.sp)
    def apply(self):
        p=self.plan();return u.apply(self.ck,self.cf.pkg,self.cf.root,[],self.sp,None,p['plan_id'],True)
    def rollback(self,ident):
        p=u.rollback_plan(self.ck,self.cf.root,ident);return u.rollback(self.ck,self.cf.root,ident,p['plan_id'],True)

    @native_trust
    def test_registered_instruction_rebuild_and_rollback(self):
        self.assertEqual('APPLIED',self.apply()['status'])
        settings = self.cf.home/'.claude/settings.json'; before = settings.read_bytes()
        target = self.target.read_bytes(); link = self.cf.rebuild_spec()
        p = u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
        self.assertEqual('PLANNED',p['status'])
        self.assertEqual('NOOP',p['base']['_capture']['kit']['status'])
        result = u.apply(self.ck,self.cf.pkg,self.cf.root,[],None,None,p['plan_id'],True,rebuild_path=self.cf.sp)
        self.assertEqual('APPLIED',result['status'])
        self.assertEqual(target,self.target.read_bytes())
        self.assertEqual('NOOP',u.plan(self.ck,self.cf.pkg,self.cf.root,[])['status'])
        link.unlink()
        self.assertEqual('ROLLED_BACK',self.rollback(result['transaction'])['status'])
        self.assertEqual(before,settings.read_bytes()); self.assertEqual(target,self.target.read_bytes())

    @native_trust
    def test_rebuild_gate_refuses_instruction_or_kit_change(self):
        self.apply(); self.cf.rebuild_spec()
        before = self.target.read_bytes(); self.target.write_text(FRAGMENT)
        snapshot = self.cf.snapshot()
        with self.assertRaises(ValueError): u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
        self.assertEqual(snapshot,self.cf.snapshot())
        self.target.write_bytes(before)
        reg = self.cf.root/self.ck.STATE/u.REG; registered = reg.read_bytes()
        reg.write_bytes(registered+b'\n')  # Same spec, different registration bytes only.
        snapshot = self.cf.snapshot()
        with self.assertRaisesRegex(ValueError,'instruction update cannot change capture configuration'):
            u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
        self.assertEqual(snapshot,self.cf.snapshot())
        reg.write_bytes(registered)
        self.cf.release('4'); self.add_payload()
        snapshot = self.cf.snapshot()
        with self.assertRaises(ValueError): u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
        self.assertEqual(snapshot,self.cf.snapshot())

    def cut_before_capture_receipt(self, rebuild=False):
        self.assertEqual('APPLIED', self.apply()['status'])
        if rebuild:
            self.cf.rebuild_spec()
        else:
            self.cf.release('4')
            self.add_payload()
        options = {'rebuild_path': self.cf.sp} if rebuild else {}
        p = u.plan(self.ck, self.cf.pkg, self.cf.root, [], **options)
        with patch.object(u.capture, 'write_receipt', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            u.apply(self.ck, self.cf.pkg, self.cf.root, [], None, None, p['plan_id'], True, **options)
        return self.ck.read_json(self.cf.root/self.ck.STATE/u.PENDING)['id']

    @native_trust
    def test_rebuild_delegating_without_child_receipt(self):
        ident = self.cut_before_capture_receipt(rebuild=True)
        self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])
        p = u.plan(self.ck, self.cf.pkg, self.cf.root, [], rebuild_path=self.cf.sp)
        result = u.apply(self.ck, self.cf.pkg, self.cf.root, [], None, None, p['plan_id'], True, rebuild_path=self.cf.sp)
        self.assertEqual('APPLIED', result['status'])

    def test_update_delegating_without_child_receipt_resumes(self):
        ident = self.cut_before_capture_receipt()
        save = u.save
        def cut(*args):
            save(*args)
            if args[-1]['status'] == 'RESTORED':
                raise KeyboardInterrupt()
        with patch.object(u, 'save', side_effect=cut), self.assertRaises(KeyboardInterrupt):
            self.rollback(ident)
        payload = self.cf.root/'docs/version.md'
        raw = payload.read_bytes()
        payload.write_bytes(b'4')
        with self.assertRaisesRegex(ValueError, 'uncertain delegated transaction'):
            self.rollback(ident)
        payload.write_bytes(raw)
        self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])
        self.assertFalse((self.cf.root/self.ck.STATE/u.PENDING).exists())
        self.assertEqual('APPLIED', self.apply()['status'])

    def test_delegation_refuses_missing_history_or_changed_files(self):
        ident = self.cut_before_capture_receipt()
        state = self.cf.root/self.ck.STATE
        receipt = state/u.RECEIPTS/(ident+'.json')
        tx = self.ck.read_tx(receipt)
        for field in ('base_result', 'post_dependencies'):
            with self.subTest(missing=field):
                legacy = tx.copy()
                del legacy[field]
                self.ck.write_tx(receipt, legacy)
                with self.assertRaisesRegex(ValueError, 'uncertain delegated transaction'):
                    u.rollback_plan(self.ck, self.cf.root, ident)
        self.ck.write_tx(receipt, tx)
        history = next((state/u.capture.RECEIPTS).glob('*.json'))
        # The fingerprint already covers the registered host files and current record.
        # check_host_preimage is a second guard against drift before rollback.
        for path in (history, self.cf.root/'docs/version.md', self.cf.home/'.claude/settings.json'):
            with self.subTest(path=path.name):
                raw = path.read_bytes()
                if path == history:
                    path.unlink()
                else:
                    path.write_bytes(raw+b' ')
                before = self.cf.snapshot()
                with self.assertRaisesRegex(ValueError, 'uncertain delegated transaction') as caught:
                    u.rollback_plan(self.ck, self.cf.root, ident)
                self.assertIn('capture', self.ck.blocked_reason(caught.exception))
                self.assertEqual(before, self.cf.snapshot())
                path.write_bytes(raw)
                if path == history:
                    path.chmod(0o600)
        self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])

    @native_trust
    def test_delegation_refuses_published_archive(self):
        ident = self.cut_before_capture_receipt(rebuild=True)
        current = Path(self.cf.spec['registration_root'])/self.ck.STATE/'current.json'
        archive = current.parent/'archive'/(self.ck.read_tx(current)['id']+'.json')
        archive.parent.mkdir(mode=0o700, exist_ok=True)
        shutil.copyfile(current, archive)
        archive.chmod(0o600)
        before = self.cf.snapshot()
        with self.assertRaises(ValueError):
            u.rollback_plan(self.ck, self.cf.root, ident)
        self.assertEqual(before, self.cf.snapshot())
        archive.unlink()
        self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])

    @native_trust
    def test_unstarted_rebuild_rollback_cuts(self):
        self.apply(); self.cf.rebuild_spec()
        state = self.cf.root/self.ck.STATE
        targets = [self.target,self.cf.home/'.claude/settings.json',state/u.REG,state/u.CURRENT,
                   state/u.capture.REG,Path(self.cf.spec['registration_root'])/self.ck.STATE/'current.json']
        before = [path.read_bytes() for path in targets]
        pending = state/u.PENDING; receipts = state/u.RECEIPTS
        save, atomic = u.save, self.ck.atomic
        for marker_written in (False,True):
            with self.subTest(marker_written=marker_written):
                inventory = set(receipts.glob('*.json'))
                p = u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
                def prepared(*args):
                    save(*args)
                    if not marker_written and args[-1]['status']=='PREPARED': raise KeyboardInterrupt()
                def marked(path,*args,**kwargs):
                    atomic(path,*args,**kwargs)
                    if marker_written and path==pending: raise KeyboardInterrupt()
                with patch.object(u,'save',side_effect=prepared),patch.object(self.ck,'atomic',side_effect=marked),self.assertRaises(KeyboardInterrupt):
                    u.apply(self.ck,self.cf.pkg,self.cf.root,[],None,None,p['plan_id'],True,rebuild_path=self.cf.sp)
                [receipt] = set(receipts.glob('*.json'))-inventory
                self.assertEqual(marker_written,pending.exists())
                snapshot = self.cf.snapshot()
                with self.assertRaisesRegex(ValueError,'unfinished instruction'):
                    u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
                self.assertEqual(snapshot,self.cf.snapshot())
                def rolling(*args):
                    save(*args)
                    if args[-1]['status']=='ROLLING_BACK': raise KeyboardInterrupt()
                with patch.object(u,'save',side_effect=rolling), self.assertRaises(KeyboardInterrupt):
                    self.rollback(receipt.stem)
                with self.assertRaisesRegex(ValueError,'unfinished instruction'):
                    u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
                self.assertEqual('ROLLED_BACK',self.rollback(receipt.stem)['status'])
                self.assertEqual(before,[path.read_bytes() for path in targets])
                self.assertFalse(pending.exists())
        p = u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
        self.assertEqual('APPLIED',u.apply(self.ck,self.cf.pkg,self.cf.root,[],None,None,p['plan_id'],True,rebuild_path=self.cf.sp)['status'])

    @native_trust
    def test_rebuild_refuses_unmarked_ordinary_prepared_receipt(self):
        self.apply(); self.cf.rebuild_spec()
        package = self.cf.pkg; self.cf.pkg = self.cf.base/'next-release'
        self.cf.pkg.mkdir(); self.cf.release('4'); self.add_payload()
        state = self.cf.root/self.ck.STATE; receipts = state/u.RECEIPTS
        inventory = set(receipts.glob('*.json')); save = u.save
        def cut(*args):
            save(*args)
            if args[-1]['status']=='PREPARED': raise KeyboardInterrupt()
        with patch.object(u,'save',side_effect=cut), self.assertRaises(KeyboardInterrupt): self.apply()
        self.cf.pkg = package
        [receipt] = set(receipts.glob('*.json'))-inventory
        self.assertEqual('PREPARED',self.ck.read_tx(receipt)['status'])
        self.assertFalse((state/u.PENDING).exists())
        snapshot = self.cf.snapshot()
        with self.assertRaisesRegex(ValueError,'unfinished instruction update receipt'):
            u.plan(self.ck,package,self.cf.root,[],rebuild_path=self.cf.sp)
        self.assertEqual(snapshot,self.cf.snapshot())
        # Replay the same actual receipt publication at the locked re-plan cut.
        raw = receipt.read_bytes(); receipt.unlink()
        p = u.plan(self.ck,package,self.cf.root,[],rebuild_path=self.cf.sp)
        locks = u.locks; snapshots = []
        @contextmanager
        def changed(*args, **kwargs):
            with locks(*args, **kwargs) as directory:
                self.ck.atomic(receipt,raw); snapshots.append(self.cf.snapshot()); yield directory
        with patch.object(u,'locks',side_effect=changed), self.assertRaisesRegex(ValueError,'unfinished instruction update receipt'):
            u.apply(self.ck,package,self.cf.root,[],None,None,p['plan_id'],True,rebuild_path=self.cf.sp)
        self.assertEqual(snapshots,[self.cf.snapshot()])

    def test_standalone_rebuild_refuses_unmarked_first_instruction_receipt(self):
        self.cf.release('2'); self.add_payload()
        self.assertEqual('NOOP',self.ck.plan(self.cf.pkg,self.cf.root,[])['status'])
        # Exercise journal routing with a different trusted spelling of the same executable.
        python = Path(self.cf.spec['python'])
        self.cf.spec['python'] = str(python.parent)+'/./'+python.name
        self.cf.save_spec()
        state = self.cf.root/self.ck.STATE; receipts = state/u.RECEIPTS
        cmd = [sys.executable,str(ROOT/'tools/kit.py'),'update','--package',str(self.cf.pkg),
               '--root',str(self.cf.root),'--capture-rebuild',str(self.cf.sp)]
        before = self.cf.snapshot()
        r = subprocess.run(cmd,capture_output=True,text=True)
        self.assertEqual(0,r.returncode,r.stdout+r.stderr)
        p = json.loads(r.stdout); self.assertEqual('PLANNED',p['status'])
        self.assertEqual(before,self.cf.snapshot())

        save = u.save
        def cut(*args):
            save(*args)
            if args[-1]['status']=='PREPARED': raise KeyboardInterrupt()
        with patch.object(u,'save',side_effect=cut), self.assertRaises(KeyboardInterrupt): self.apply()
        [receipt] = receipts.glob('*.json')
        self.assertEqual('PREPARED',self.ck.read_tx(receipt)['status'])
        self.assertFalse((state/u.REG).exists())
        self.assertFalse((state/u.PENDING).exists())
        before = self.cf.snapshot()
        for flags in ([], ['--execute','--exclusive-window','--plan-id',p['plan_id']]):
            r = subprocess.run(cmd+flags,capture_output=True,text=True)
            self.assertEqual(1,r.returncode,r.stdout+r.stderr)
            self.assertEqual('BLOCKED',json.loads(r.stdout)['status'])
            self.assertEqual(before,self.cf.snapshot())

        # Publish the same receipt at the capture lock boundary after a clean pre-plan.
        raw = receipt.read_bytes(); receipt.unlink()
        lock = u.capture.integration_lock; snapshots = []
        @contextmanager
        def changed(*args, **kwargs):
            with lock(*args, **kwargs):
                self.ck.atomic(receipt,raw); snapshots.append(self.cf.snapshot()); yield
        with patch.object(u.capture,'integration_lock',side_effect=changed), self.assertRaisesRegex(ValueError,'unfinished instruction update receipt'):
            u.capture.apply(self.ck,self.cf.pkg,self.cf.root,[],None,p['plan_id'],True,rebuild_path=self.cf.sp)
        self.assertEqual(snapshots,[self.cf.snapshot()])

    @native_trust
    def test_rebuild_combined_archive_link_cut_rollback(self):
        self.apply(); self.cf.rebuild_spec()
        state = self.cf.root/self.ck.STATE
        current = Path(self.cf.spec['registration_root'])/self.ck.STATE/'current.json'
        targets = [self.target,self.cf.home/'.claude/settings.json',state/u.REG,state/u.CURRENT,state/u.capture.REG,current]
        before = [path.read_bytes() for path in targets]
        archive = current.parent/'archive'/(self.ck.read_tx(current)['id']+'.json')
        p = u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
        link = os.link
        def cut(source,destination,*args,**kwargs):
            link(source,destination,*args,**kwargs)
            if Path(destination)==archive: raise KeyboardInterrupt()
        with patch.object(os,'link',side_effect=cut), self.assertRaises(KeyboardInterrupt):
            u.apply(self.ck,self.cf.pkg,self.cf.root,[],None,None,p['plan_id'],True,rebuild_path=self.cf.sp)
        [stage] = archive.parent.glob('.archive-*')
        self.assertTrue(os.path.samefile(stage,archive))
        ident = self.ck.read_json(state/u.PENDING)['id']
        self.assertEqual('ROLLED_BACK',self.rollback(ident)['status'])
        self.assertFalse(stage.exists())
        self.assertEqual(before,[path.read_bytes() for path in targets])

    @native_trust
    def test_rebuild_lost_capture_result_recovers_with_broken_new_link(self):
        self.apply(); link = self.cf.rebuild_spec()
        settings = self.cf.home/'.claude/settings.json'; before = settings.read_bytes()
        p = u.plan(self.ck,self.cf.pkg,self.cf.root,[],rebuild_path=self.cf.sp)
        real = u.capture.apply
        def crash(*a,**kw):
            real(*a,**kw); raise KeyboardInterrupt()
        with patch.object(u.capture,'apply',side_effect=crash),self.assertRaises(KeyboardInterrupt):
            u.apply(self.ck,self.cf.pkg,self.cf.root,[],None,None,p['plan_id'],True,rebuild_path=self.cf.sp)
        ident = self.ck.read_json(self.cf.root/self.ck.STATE/u.PENDING)['id']
        link.unlink()
        self.assertEqual('ROLLED_BACK',self.rollback(ident)['status'])
        self.assertEqual(before,settings.read_bytes())

    def test_combined_capture_no_hook_change_and_rollback(self):
        settings=self.cf.home/'.claude/settings.json';before=settings.read_bytes()
        result=self.apply();self.assertEqual(result['status'],'APPLIED')
        self.assertEqual(settings.read_bytes(),before)
        self.assertEqual(self.rollback(result['transaction'])['status'],'ROLLED_BACK')
        self.assertEqual(settings.read_bytes(),before)
        self.assertEqual(self.target.read_text(),FRAGMENT)

    def test_capture_child_noop_still_binds_hook_files_and_receipt(self):
        self.cf.apply()  # Candidate installed before instruction registration: child is NOOP.
        result=self.apply();self.assertEqual(result['status'],'APPLIED')
        self.assertIsNone(result['base_transaction'])
        settings=self.cf.home/'.claude/settings.json';original=settings.read_bytes()
        before=self.target.read_bytes();settings.write_bytes(original+b'\n')
        with self.assertRaises(ValueError):self.rollback(result['transaction'])
        self.assertEqual(self.target.read_bytes(),before)
        settings.write_bytes(original)
        spec=self.cf.spec;state=Path(spec['registration_root'])/self.ck.STATE
        current=self.ck.read_tx(state/'current.json');receipt=state/'receipts'/(current['id']+'.json')
        raw=receipt.read_bytes();receipt.write_bytes(raw+b'\n')
        with self.assertRaises(ValueError):self.rollback(result['transaction'])
        self.assertEqual(self.target.read_bytes(),before)

    def test_capture_terminal_receipt_pending_cleanup_is_recoverable(self):
        # A failed combined apply retains its owned pending marker through rollback.
        loader=u.capture.connector
        def fail_connector(*args,**kwargs):
            module=loader(*args,**kwargs)
            if len(args)>3:
                def fail(*a,**kw):raise ValueError('injected post-kit connector failure')
                module.apply=fail
            return module
        with patch.object(u.capture,'connector',side_effect=fail_connector):result=self.apply()
        self.assertEqual(result['status'],'BLOCKED');real=self.ck.write_tx
        def crash(path,tx):
            answer=real(path,tx)
            if Path(path).parent==self.cf.root/self.ck.STATE/u.capture.RECEIPTS and tx['status']=='ROLLED_BACK':raise KeyboardInterrupt()
            return answer
        with patch.object(self.ck,'write_tx',side_effect=crash),self.assertRaises(KeyboardInterrupt):self.rollback(result['transaction'])
        self.assertTrue((self.cf.root/self.ck.STATE/u.capture.PENDING).exists())
        self.assertEqual(self.rollback(result['transaction'])['status'],'ROLLED_BACK')
        self.assertFalse((self.cf.root/self.ck.STATE/u.capture.PENDING).exists())

    def test_capture_changes_block_before_delegation(self):
        real=u.capture.plan
        def changed(*args,**kwargs):
            p=real(*args,**kwargs);p['capture']['changes']=[{'path':'unexpected'}];return p
        with patch.object(u.capture,'plan',side_effect=changed),self.assertRaises(ValueError):self.plan()
        self.assertEqual(self.ck.current(self.cf.root)['version'],'2')
        self.assertEqual(self.target.read_text(),FRAGMENT)

    def test_capture_blocked_return_does_not_publish_instruction(self):
        real=u.capture.apply
        def blocked(*args,**kwargs):
            result=real(*args,**kwargs);return {**result,'status':'BLOCKED'}
        with patch.object(u.capture,'apply',side_effect=blocked):result=self.apply()
        self.assertEqual(result['status'],'BLOCKED')
        self.assertEqual(self.target.read_text(),FRAGMENT)
        self.assertEqual(self.rollback(result['transaction'])['status'],'ROLLED_BACK')

    def test_combined_child_commit_crash_correlates_only_new_receipt(self):
        real=u.capture.apply
        def crash(*args,**kwargs):real(*args,**kwargs);raise KeyboardInterrupt()
        with patch.object(u.capture,'apply',side_effect=crash),self.assertRaises(KeyboardInterrupt):self.apply()
        ident=self.ck.read_json(self.cf.root/self.ck.STATE/u.PENDING)['id']
        self.assertEqual(self.rollback(ident)['status'],'ROLLED_BACK')
        self.assertEqual(self.target.read_text(),FRAGMENT)


def killed_at(stop, action):
    """Run `action` in a child process that dies, without any cleanup, at its `stop`-th file-system step.

    Steps: before every fsync (each write syncs its file, then its directory) and after every replace, unlink and
    mkdir. Returns True when it was killed, False when it finished first."""
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            left = [stop]
            def tick():
                left[0] -= 1
                if left[0] == 0: os._exit(9)
            def after(real):
                def run(*args, **kwargs):
                    result = real(*args, **kwargs); tick(); return result
                return run
            fsync = os.fsync
            def before(fd): tick(); return fsync(fd)
            os.fsync = before
            for name in ('replace', 'unlink', 'mkdir'): setattr(os, name, after(getattr(os, name)))
            action(); code = 0
        finally:
            os._exit(code)
    status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    if status not in (0, 9): raise AssertionError(f'child failed at step {stop}')
    return status == 9


class FirstCaptureTests(unittest.TestCase):
    """The one capture registration admitted after the instructions are registered (T52 phase 2, S3)."""

    def setUp(self):
        policy = fixture_policy(); policy.start(); self.addCleanup(policy.stop)
        fixture = load('first_capture_fixture', ROOT/'tests/install/test_capture_update.py')
        self.ck = fixture.k; self.cf = fixture.UpdateTests(); self.cf.setUp(); self.addCleanup(self.cf.doCleanups)
        self.root, self.state = self.cf.root, self.cf.root/self.ck.STATE
        self.add_payload()
        p = self.ck.plan(self.cf.pkg, self.root, []); self.ck.apply(self.cf.pkg, self.root, [], p['plan_id'])
        self.target = self.cf.home/'instruction-project/CLAUDE.local.md'
        (self.target.parent/'.git').mkdir(parents=True); self.target.write_text(FRAGMENT)
        self.ispec = {'schema':1, 'home':str(self.cf.home), 'managed_root':str(self.root),
                      'targets':[{'recipe':'legacy-project-size-1','project':str(self.target.parent),'fragment':FRAGMENT}]}
        self.isp = self.cf.private/'instructions.json'; self.isp.write_bytes(self.ck.encode(self.ispec)); self.isp.chmod(0o600)
        p = u.plan(self.ck, self.cf.pkg, self.root, [], self.isp)
        self.assertEqual('APPLIED', u.apply(self.ck, self.cf.pkg, self.root, [], self.isp, None, p['plan_id'], True)['status'])
        self.settings = self.cf.home/'.claude/settings.json'; self.settings.parent.mkdir()
        self.settings.write_text('{"model": "synthetic", "hooks": {}}\n'); self.settings.chmod(0o600)
        self.registration = Path(self.cf.spec['registration_root'])/self.ck.STATE
        self.row = self.cf.spec['projects'][0]
        self.write_list(captured=False)
        self.cf.spec['projects'] = []; self.cf.save_spec()

    add_payload = CaptureInstructionTests.add_payload

    def write_list(self, captured):
        entry = {'id':self.row['project'], 'name':'fixture', 'root':self.row['root'], 'group':None,
                 'capabilities':{'capture':{'enabled':captured, 'channel':'global' if captured else None}}}
        route = {key:self.row[key] for key in ('source_instance','credential_file','queue_dir','status_file')}
        self.ck.atomic(self.state/'projects.json', self.ck.encode(
            {'schema':1, 'projects':[entry], 'routes':{self.row['project']:route} if captured else {}}))

    def plan(self): return u.plan(self.ck, self.cf.pkg, self.root, [], None, self.cf.sp)
    def apply(self): return u.apply(self.ck, self.cf.pkg, self.root, [], None, self.cf.sp, self.plan()['plan_id'], True)
    def rollback(self, ident):
        p = u.rollback_plan(self.ck, self.root, ident)
        return u.rollback(self.ck, self.root, ident, p['plan_id'], True)

    def host(self):
        """What the transaction may change, and what it must not: {path: bytes or None}."""
        paths = [self.settings, self.target, Path(self.cf.spec['mapping_path']), self.registration/'current.json',
                 self.registration/'pending.json'] + [self.state/n for n in (
                     'projects.json', 'installed.json', 'pending.json', u.REG, u.CURRENT, u.PENDING, u.capture.REG, u.capture.PENDING)]
        return {str(p): p.read_bytes() if p.exists() else None for p in paths}

    def unfinished(self):
        found = [p.stem for p in (self.state/u.RECEIPTS).glob('*.json')
                 if self.ck.read_tx(p)['status'] not in ('APPLIED', 'ROLLED_BACK')]
        marker = self.state/u.PENDING
        if marker.exists(): found = sorted({*found, self.ck.read_json(marker)['id']})
        self.assertLessEqual(len(found), 1)
        return found[0] if found else None

    def refused(self, reason='instruction update cannot change capture configuration'):
        before = self.cf.snapshot()
        with self.assertRaisesRegex(ValueError, reason): self.plan()
        self.assertEqual(before, self.cf.snapshot())

    def test_admitted_changes_one_hook_then_noop_update_and_rollback(self):
        before = self.host(); plan = self.plan()
        self.assertEqual('NOOP', plan['base']['_capture']['kit']['status'])
        self.assertEqual([str(self.settings)], [e['path'] for e in u.public(plan)['base']['capture']['changes']])
        done = self.apply(); self.assertEqual('APPLIED', done['status'], done)
        doc = json.loads(self.settings.read_text())
        self.assertEqual('synthetic', doc['model'])
        [group] = doc['hooks']['Stop']; self.assertEqual(1, len(group['hooks']))
        self.assertIn('claude_capture_dispatcher.py', group['hooks'][0]['command'])
        after = self.host()
        self.assertEqual({str(self.settings), str(self.registration/'current.json'), str(self.state/u.CURRENT), str(self.state/u.capture.REG)},
                         {path for path in after if after[path] != before[path]})
        self.assertEqual('NOOP', u.plan(self.ck, self.cf.pkg, self.root, [])['status'])
        self.assertEqual('NOOP', self.plan()['status'])  # the same command again
        self.cf.release('3'); self.add_payload()          # an ordinary update and its rollback still work
        p = u.plan(self.ck, self.cf.pkg, self.root, [])
        update = u.apply(self.ck, self.cf.pkg, self.root, [], None, None, p['plan_id'], True)
        self.assertEqual('APPLIED', update['status'], update)
        self.assertEqual('ROLLED_BACK', self.rollback(update['transaction'])['status'])
        self.cf.release('2'); self.add_payload()          # recovery uses the retained package
        self.assertEqual('ROLLED_BACK', self.rollback(done['transaction'])['status'])
        self.assertEqual(before, self.host())

    def test_without_settings_file_it_is_created_and_removed_again(self):
        self.settings.unlink(); before = self.host()
        done = self.apply(); self.assertEqual('APPLIED', done['status'], done)
        self.assertTrue(self.settings.exists())
        self.assertEqual('ROLLED_BACK', self.rollback(done['transaction'])['status'])
        self.assertEqual(before, self.host())

    def test_changed_kit_payload_is_refused(self):
        self.cf.release('3'); self.add_payload(); self.refused()

    def test_changed_instruction_target_or_registration_is_refused(self):
        after = self.target.read_bytes(); self.target.write_text(FRAGMENT); self.refused(); self.target.write_bytes(after)
        reg = self.state/u.REG; raw = reg.read_bytes(); reg.write_bytes(raw+b'\n'); self.refused(); reg.write_bytes(raw)
        self.assertEqual('PLANNED', self.plan()['status'])

    def test_unregistered_instructions_are_refused(self):
        self.assertEqual('ROLLED_BACK', self.rollback(self.ck.read_json(self.state/u.CURRENT)['id'])['status'])
        with self.assertRaisesRegex(ValueError, 'cannot change capture configuration'):
            u.plan(self.ck, self.cf.pkg, self.root, [], self.isp, self.cf.sp)

    def test_project_list_absent_captured_interrupted_or_foreign_mapping_is_refused(self):
        path = self.state/'projects.json'; raw = path.read_bytes()
        path.unlink(); self.refused(); self.ck.atomic(path, raw)
        self.write_list(captured=True); self.refused(); self.ck.atomic(path, raw)
        marker = self.state/'project-op-pending.json'
        self.ck.atomic(marker, self.ck.encode({'op':'0'*32})); self.refused(); marker.unlink()
        mapping = Path(self.cf.spec['mapping_path']); mapping.parent.mkdir(mode=0o700, exist_ok=True)
        self.ck.atomic(mapping, self.ck.encode({'schema':1, 'projects':[self.row]}))
        self.refused('capture mapping differs from the project list'); mapping.unlink()
        self.assertEqual('PLANNED', self.plan()['status'])

    def test_specification_with_projects_retire_or_another_home_is_refused(self):
        spec = dict(self.cf.spec)
        other = self.cf.base/'other-home'; other.mkdir()
        for change in ({'projects':[self.row]}, {'retire':[]}, {'home':str(other)}):
            with self.subTest(change=list(change)):
                self.cf.spec = {**spec, **change}; self.cf.save_spec(); self.refused()

    def test_foreign_capture_hook_is_refused(self):
        self.assertEqual('APPLIED', self.apply()['status'])
        hooked = self.settings.read_bytes(); self.rollback(self.ck.read_json(self.state/u.CURRENT)['id'])
        self.settings.write_bytes(hooked); self.refused('unowned global hook collision')

    def test_dispatcher_hook_with_another_mapping_or_event_is_refused(self):
        command = f'/usr/bin/python3 -I {self.cf.base}/other-kit/{u.capture.DISPATCHER} --mapping {self.cf.base}/other.json'
        for event in ('Stop', 'SubagentStop'):
            with self.subTest(event=event):
                hook = {'type':'command', 'command':command, 'timeout':15}
                self.settings.write_text(json.dumps({'hooks':{event:[{'matcher':'x', 'hooks':[{'type':'command','command':'true'}, hook]}]}}))
                self.refused('already has a capture dispatcher hook')
        with self.assertRaises(ValueError) as caught: self.plan()
        self.assertIn('CAPTURE_HOOK_EXISTS', self.ck.blocked_reason(caught.exception))
        self.settings.write_text(json.dumps({'hooks':{'Stop':[{'hooks':[{'type':'command','command':'true'}]}]}}))
        self.assertEqual('PLANNED', self.plan()['status'])

    def settings_edited(self, ident):
        before = self.cf.snapshot()
        with self.assertRaises(ValueError) as caught: u.rollback_plan(self.ck, self.root, ident)
        reason = self.ck.blocked_reason(caught.exception)
        self.assertTrue(reason.startswith('SETTINGS_EDITED: ~/.claude/settings.json'), (str(caught.exception), reason))
        self.assertEqual(before, self.cf.snapshot())

    def test_settings_edited_after_the_hook_was_written_is_named_and_the_documented_way_out_works(self):
        before = self.host(); save = u.save
        for status in ('CHILD', 'BASE_APPLIED', 'INSTRUCTIONS_APPLYING', 'APPLIED'):
            with self.subTest(status=status):
                def cut(*args):
                    save(*args)
                    if args[-1]['status'] == status != 'APPLIED': raise KeyboardInterrupt()
                child = u.capture.apply
                def lost(*args, **kwargs):  # the hook is written, the child's result is not saved
                    result = child(*args, **kwargs)
                    if status == 'CHILD': raise KeyboardInterrupt()
                    return result
                with patch.object(u, 'save', side_effect=cut), patch.object(u.capture, 'apply', side_effect=lost):
                    if status == 'APPLIED': self.apply()
                    else:
                        with self.assertRaises(KeyboardInterrupt): self.apply()
                ident = self.unfinished() or self.ck.read_json(self.state/u.CURRENT)['id']
                doc = json.loads(self.settings.read_text()); doc['model'] = 'edited'
                self.settings.write_text(json.dumps(doc)); self.settings_edited(ident)
                receipt = self.ck.read_tx(max((self.registration/'receipts').glob('*.json'), key=lambda p: p.stat().st_mtime_ns))
                [change] = receipt['plan']['changes']
                self.settings.write_bytes(base64.b64decode(change['bytes']))
                self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])
                self.assertEqual(before, self.host())
                self.assertEqual(before[str(self.settings)], base64.b64decode(receipt['backups'][str(self.settings)]))

    @native_trust
    def test_rebuild_before_the_first_captured_project_names_the_order(self):
        done = self.apply(); self.cf.rebuild_spec(); before = self.cf.snapshot()
        rebuild = lambda: u.plan(self.ck, self.cf.pkg, self.root, [], rebuild_path=self.cf.sp)
        with self.assertRaises(ValueError) as caught: rebuild()
        reason = self.ck.blocked_reason(caught.exception)
        for part in ('CAPTURE_REBUILD_NEEDS_A_PROJECT', 'project capture --enable', 'roll the first registration back'): self.assertIn(part, reason)
        self.assertEqual(before, self.cf.snapshot())
        self.assertEqual('PLANNED', u.rollback_plan(self.ck, self.root, done['transaction'])['status'])
        self.write_list(captured=True)
        self.ck.atomic(Path(self.cf.spec['mapping_path']), self.ck.encode({'schema':1, 'projects':[self.row]}))
        self.assertEqual('PLANNED', rebuild()['status'])

    def test_earlier_registration_or_receipt_not_rolled_back_is_refused(self):
        done = self.apply(); self.assertEqual('APPLIED', done['status'])
        other = dict(self.cf.spec, mapping_path=str(self.cf.private/'second/map.json'), registration_root=str(self.cf.private/'second'))
        first = self.cf.spec; self.cf.spec = other; self.cf.save_spec(); self.refused('cannot change capture|unowned global hook')
        self.cf.spec = first; self.cf.save_spec()
        self.rollback(done['transaction']); self.assertEqual('PLANNED', self.plan()['status'])
        for receipts in (self.state/u.capture.RECEIPTS, self.registration/'receipts'):
            [path] = receipts.glob('*.json'); raw = path.read_bytes()
            self.ck.write_tx(path, dict(self.ck.read_tx(path), status='APPLIED')); self.refused(); path.write_bytes(raw)
        self.assertEqual('PLANNED', self.plan()['status'])

    def test_captured_projects_block_rollback_of_the_finished_registration(self):
        done = self.apply(); self.write_list(captured=True); before = self.cf.snapshot()
        with self.assertRaises(ValueError) as caught: u.rollback_plan(self.ck, self.root, done['transaction'])
        self.assertIn('CAPTURED_PROJECTS_BLOCK_ROLLBACK', self.ck.blocked_reason(caught.exception))
        self.assertEqual(before, self.cf.snapshot())
        self.write_list(captured=False)
        self.assertEqual('ROLLED_BACK', self.rollback(done['transaction'])['status'])

    def test_kill_at_every_step_recovers_and_can_be_tried_again(self):
        before = self.host(); stop = 1; left_unstarted = 0
        while killed_at(stop, self.apply):
            with self.subTest(stop=stop):
                ident = self.unfinished()
                if ident is None:
                    current = self.ck.read_json(self.state/u.CURRENT)['id']
                    if self.host() == before: stop += 1; continue     # nothing was started
                    self.assertEqual('NOOP', self.plan()['status'])   # finished
                    ident = current
                else:
                    tx = self.ck.read_tx(self.state/u.RECEIPTS/(ident+'.json'))
                    if tx['status'] == 'DELEGATING' and self.host() == {**before, str(self.state/u.PENDING): self.ck.encode({'id':ident})}:
                        left_unstarted += 1
                    if tx['status'] != 'APPLIED':
                        with self.assertRaisesRegex(ValueError, 'unfinished instruction'): self.plan()
                self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])
                self.assertEqual(before, self.host())
            stop += 1
        self.assertGreater(stop, 60); self.assertGreater(left_unstarted, 1)
        self.assertEqual('NOOP', self.plan()['status'])  # the last run was not killed

    def test_kill_at_every_step_of_the_rollback_resumes(self):
        before = self.host()
        def saved(status):
            """Die right after the outer receipt records `status`."""
            save = u.save
            def cut(*args):
                save(*args)
                if args[-1]['status'] == status: os._exit(9)
            def run():
                with patch.object(u, 'save', side_effect=cut): self.apply()
            return run
        for start in ('DELEGATING', None):
            stop, finished = 1, False
            while not finished:
                with self.subTest(start=start, stop=stop):
                    self.assertEqual(start is not None, killed_at(10**6, saved(start) if start else self.apply))
                    ident = self.unfinished() or self.ck.read_json(self.state/u.CURRENT)['id']
                    finished = not killed_at(stop, lambda: self.rollback(ident))
                    if self.ck.read_tx(self.state/u.RECEIPTS/(ident+'.json'))['status'] != 'ROLLED_BACK' or self.unfinished():
                        self.assertIn(self.rollback(ident)['status'], ('ROLLED_BACK', 'NOOP'))
                    self.assertEqual(before, self.host())
                stop += 1
                self.assertLess(stop, 400)

    def test_unstarted_registration_with_edited_settings_or_mapping_still_blocks(self):
        with patch.object(u.capture, 'apply', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): self.apply()
        ident = self.unfinished(); raw = self.settings.read_bytes(); mapping = Path(self.cf.spec['mapping_path'])
        self.settings.write_bytes(raw+b'\n')
        self.settings_edited(ident)
        self.settings.write_bytes(raw); mapping.parent.mkdir(mode=0o700, exist_ok=True); mapping.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'rollback target drift: map.json'): u.rollback_plan(self.ck, self.root, ident)
        mapping.unlink()
        self.assertEqual('ROLLED_BACK', self.rollback(ident)['status'])
        self.assertEqual('APPLIED', self.apply()['status'])


if __name__=='__main__':unittest.main()
