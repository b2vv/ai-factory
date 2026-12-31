"""Disposable actual-connector fixtures; no host settings or credentials used."""
import importlib.util
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))
from native_trust import native_trust, trust_link  # noqa: E402
def load(name,path):
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);sys.modules[name]=m;s.loader.exec_module(m);return m
k=load('capture_update_fixture_kit',ROOT/'tools/kit.py')
u=load('capture_update_fixture',ROOT/'tools/capture_update.py')

class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name).resolve();self.pkg=self.base/'release';self.pkg.mkdir()
        self.home=self.base/'home';self.home.mkdir();self.root=self.home/'kit'
        self.private=self.base/'private';self.private.mkdir(mode=0o700)
        self.project=self.base/'project';self.project.mkdir()
        subprocess.run(['/usr/bin/git','init','-q',str(self.project)],check=True)
        self.credential=self.private/'agent.json';self.credential.write_text('{}');self.credential.chmod(0o600)
        self.spec={'schema':1,'home':str(self.home),'managed_root':str(self.root),
            'registration_root':str(self.private/'registration'),'mapping_path':str(self.private/'registration/map.json'),
            'python':str(Path(sys.executable).resolve()),'projects':[{'root':str(self.project),
            'project':'11111111-1111-4111-8111-111111111111','source_instance':'claude-fixture',
            'credential_file':str(self.credential),'queue_dir':str(self.private/'queue'),'status_file':str(self.private/'status.log')}]}
        self.sp=self.private/'spec.json';self.save_spec()
        self.release('1',dispatcher=False)
        p=k.plan(self.pkg,self.root,[]);k.apply(self.pkg,self.root,[],p['plan_id'])
        self.release('2')

    def test_older_capture_rollback_requires_original_export(self):
        first = self.apply()['transaction']
        self.release('3')
        latest = self.apply(False)['transaction']
        self.assertEqual('ROLLED_BACK', self.rollback(latest)['status'])
        before = self.snapshot()
        with patch.object(importlib.util, 'module_from_spec') as imported:
            with self.assertRaisesRegex(ValueError, '^capture recovery package changed$') as caught:
                u.rollback_plan(k, self.root, first)
            imported.assert_not_called()
        self.assertEqual(before, self.snapshot())
        reason = k.blocked_reason(caught.exception)
        self.assertIn('plan.package', reason)
        self.assertIn('plan.release_sha256', reason)
        self.assertIn('re-encoded manifest', reason)
        self.assertIn('rollback preview verifies the export', reason)
        self.assertIn('re-plan', reason)
        self.release('2')
        self.assertEqual('ROLLED_BACK', self.rollback(first)['status'])

    def test_binary_dashboard_requires_compatible_target(self):
        self.release('2', binary_dashboard=False)
        config = self.root / k.STATE / 'dashboard.json'
        config.write_bytes(k.encode({'schema': 1}))
        plan = k.plan(self.pkg, self.root, [])
        config.write_bytes(k.encode({'schema': 2}))
        with self.assertRaisesRegex(ValueError, 'dashboard blocks'):
            k.plan(self.pkg, self.root, [])
        self.assertIn('project dashboard --remove --apply', k.blocked_reason(ValueError('dashboard blocks this change')))
        config.unlink()
        k.apply(self.pkg, self.root, [], plan['plan_id'])
        self.release('3')
        tx = k.apply(self.pkg, self.root, [], k.plan(self.pkg, self.root, [])['plan_id'])['transaction']
        config.write_bytes(k.encode({'schema': 2}))
        k.plan(self.pkg, self.root, [])
        with self.assertRaisesRegex(ValueError, 'dashboard blocks'):
            k.rollback_plan(self.root, tx)
        config.unlink()
        self.assertEqual('PLANNED', k.rollback_plan(self.root, tx)['status'])
        self.assertIn('project dashboard --no-reminder --apply', k.blocked_reason(ValueError('capture rollback target changed: settings.json')))

    def save_spec(self):
        self.sp.write_bytes(k.encode(self.spec));self.sp.chmod(0o600)
    def release(self,version,dispatcher=True,reads_endpoint=True,binary_dashboard=True):
        shutil.rmtree(self.pkg);self.pkg.mkdir()
        names=['tools/kit.py','tools/capture_update.py','tools/connect-capture.py','tools/connect-project.py','tools/interpreter_trust.py',
               'tools/projects.py','tools/project_archive.py','tools/project_dashboard.py',
               'runtime/storage/deploy/capture-bridge/capture_bridge.py',
               'runtime/storage/deploy/capture-bridge/capture_queue.py',
               'runtime/storage/deploy/capture-bridge/claude_capture_dispatcher.py']
        if not dispatcher:names.remove(u.DISPATCHER)
        files={n:(ROOT/n).read_bytes() for n in names};files['rules/agent-entry.md']=b'fixture';files['docs/version.md']=version.encode()
        if not reads_endpoint:  # a release whose dispatcher posts to port 8780 only
            files[u.DISPATCHER]=files[u.DISPATCHER].replace(b'\nARCHIVE_ENDPOINT_API = 1\n',b'\n')
        if not binary_dashboard:
            files[k.DASHBOARD_PUBLISHER] = files[k.DASHBOARD_PUBLISHER].replace(b'DASHBOARD_BINARY_API = 2', b'')
        entries=[]
        for n,raw in files.items():
            p=self.pkg/n;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(raw)
            entries.append({'path':n,'sha256':k.digest(raw),'component':'core'})
        (self.pkg/'release-manifest.json').write_bytes(k.encode({'schema_version':2,'version':version,'components':{'core':{}},'files':entries}))
        (self.pkg/'checksums.sha256').write_text(''.join(k.digest(p.read_bytes())+'  '+str(p.relative_to(self.pkg))+'\n' for p in sorted(self.pkg.rglob('*')) if p.is_file()))
    def plan(self,spec=True):return u.plan(k,self.pkg,self.root,[],self.sp if spec else None)
    def apply(self,spec=True):
        p=self.plan(spec);return u.apply(k,self.pkg,self.root,[],self.sp if spec else None,p['plan_id'],True)
    def rollback(self,tx):
        p=u.rollback_plan(k,self.root,tx);return u.rollback(k,self.root,tx,p.get('plan_id'),True)
    def rebuild_spec(self):
        link = self.private/'python-link'
        link.symlink_to(Path(self.spec['python']))
        trust_link(link)
        self.spec['python'] = str(link)
        self.save_spec()
        return link

    def rebuild_plan(self):
        return u.plan(k, self.pkg, self.root, [], rebuild_path=self.sp)

    def rebuild_apply(self, plan):
        return u.apply(k, self.pkg, self.root, [], None, plan['plan_id'], True, rebuild_path=self.sp)

    def snapshot(self):
        return {str(p.relative_to(self.base)): k.signature(p) for p in self.base.rglob('*')
                if p.is_file() and not p.is_symlink()}

    def historical_retirements(self):
        self.spec['retire'] = []
        for number in range(5):
            project = self.base/f'retired-{number}'
            project.mkdir()
            subprocess.run(['/usr/bin/git','init','-q',str(project)],check=True)
            row = {**self.spec['projects'][0], 'root': str(project),
                   'project': f'00000000-0000-4000-8000-{number:012d}',
                   'source_instance': f'claude-retired-{number}', 'status_file': str(self.private/f'retired-{number}.log')}
            self.spec['projects'].append(row)
            settings = project/'.claude/settings.local.json'
            settings.parent.mkdir()
            command = shlex.join(['AF_CAPTURE_ENDPOINT=http://127.0.0.1:8780',
                                  f"AF_CAPTURE_PROJECT={row['project']}", f"AF_CAPTURE_SOURCE={row['source_instance']}",
                                  f"AF_CAPTURE_AGENT_CREDENTIAL_FILE={row['credential_file']}",
                                  f"AF_CAPTURE_QUEUE_DIR={row['queue_dir']}", 'sh',
                                  str(self.root/'runtime/storage/deploy/capture-bridge/claude-code-stop-hook.sh')])
            hook = {'type':'command', 'command':command, 'timeout':15}
            settings.write_bytes(k.encode({'hooks':{'Stop':[{'hooks':[hook]}]},'permissions':{'allow':['Read']}}))
            self.spec['retire'].append({'path':str(settings),'command':command,'hook_sha256':k.digest(k.encode(hook))})
        self.save_spec()

    def project_list(self):
        doc = {'schema':1, 'projects':[], 'routes':{}}
        for number, row in enumerate(self.spec['projects']):
            doc['projects'].append({'id':row['project'], 'name':f'fixture-{number}', 'root':row['root'],
                                    'group':None, 'capabilities':{'capture':{'enabled':True,'channel':'global'}}})
            doc['routes'][row['project']] = {key:row[key] for key in ('source_instance','credential_file','queue_dir','status_file')}
        k.atomic(self.root/k.STATE/'projects.json', k.encode(doc))

    # --- rollback to a release whose dispatcher ignores archive.json (T52 S2) ---

    def archive_config(self, raw):
        path = self.root/k.STATE/'archive.json'
        if raw is None: path.unlink(missing_ok=True)
        else: k.atomic(path, raw if isinstance(raw, bytes) else k.encode({'schema':1,'endpoint':raw}))

    def old_then_new(self):
        self.release('2',reads_endpoint=False); self.assertEqual('APPLIED',self.apply()['status'])
        self.release('3'); return self.apply(False)['transaction']

    def assert_gated(self, tx):
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError,'^archive endpoint blocks rollback$'): u.rollback_plan(k,self.root,tx)
        self.assertEqual(before,self.snapshot())

    def test_rollback_to_a_fixed_port_release_is_refused_only_when_unsafe(self):
        tx = self.old_then_new()
        self.archive_config('http://127.0.0.1:18777'); self.assert_gated(tx)
        r = subprocess.run([sys.executable,'-B',str(ROOT/'tools/kit.py'),'rollback','--root',str(self.root),'--transaction',tx],
                           capture_output=True,text=True)
        reason = json.loads(r.stdout)['reason']
        self.assertEqual(1,r.returncode); self.assertIn('ARCHIVE_ENDPOINT_BLOCKS_ROLLBACK',reason)
        for way in ('project install --no-capture','project remove','project archive --endpoint http://127.0.0.1:8780'): self.assertIn(way,reason)
        self.archive_config(b'{'); self.assert_gated(tx)  # port 8780 is not proven
        for safe in (None,'http://127.0.0.1:8780'):
            self.archive_config(safe); self.assertEqual('PLANNED',u.rollback_plan(k,self.root,tx)['status'])
        self.archive_config('http://127.0.0.1:18777'); self.project_list()
        self.assert_gated(tx)
        listed = self.root/k.STATE/'projects.json'; doc = k.read_json(listed)
        for project in doc['projects']: project['capabilities']['capture'] = {'enabled':False,'channel':None}
        k.atomic(listed,k.encode({**doc,'routes':{}}))
        self.assertEqual('PLANNED',u.rollback_plan(k,self.root,tx)['status'])  # capture is off everywhere
        listed.unlink(); self.archive_config(None)
        self.assertEqual('ROLLED_BACK',self.rollback(tx)['status'])

    def test_rollback_between_releases_that_read_the_endpoint_is_free(self):
        self.apply(); self.release('3'); tx = self.apply(False)['transaction']
        self.archive_config('http://127.0.0.1:18777')
        self.assertEqual('ROLLED_BACK',self.rollback(tx)['status'])

    def test_rollback_that_also_removes_the_registration_is_free(self):
        self.release('2',reads_endpoint=False)
        p = k.plan(self.pkg,self.root,[]); k.apply(self.pkg,self.root,[],p['plan_id'])
        self.archive_config('http://127.0.0.1:18777')
        self.release('3'); tx = self.apply()['transaction']
        self.assertEqual('ROLLED_BACK',self.rollback(tx)['status'])
        self.assertFalse((self.root/k.STATE/u.REG).exists())

    def test_recovery_of_a_pending_transaction_is_never_gated(self):
        self.release('2',reads_endpoint=False); self.apply()
        old = (self.root/u.DISPATCHER).read_bytes()
        self.archive_config('http://127.0.0.1:18777')
        guard, write, atomic = k.guarded_write, u.write_receipt, k.atomic
        def mid_payload(path,*a,**kw):
            guard(path,*a,**kw)
            if path == self.root/u.DISPATCHER: raise KeyboardInterrupt()
        def after_kit(kit,path,tx):
            write(kit,path,tx)
            if tx['status'] == 'KIT_APPLIED': raise KeyboardInterrupt()
        self.release('3')
        for name, fault in (('payload',patch.object(k,'guarded_write',side_effect=mid_payload)),
                            ('kit applied, capture pending',patch.object(u,'write_receipt',side_effect=after_kit))):
            with self.subTest(name):
                with fault, self.assertRaises(KeyboardInterrupt): self.apply(False)
                self.assertNotEqual(old,(self.root/u.DISPATCHER).read_bytes())
                tx = k.read_json(self.root/k.STATE/u.PENDING)['id']
                self.assertEqual('ROLLED_BACK',self.rollback(tx)['status'])
                self.assertEqual(old,(self.root/u.DISPATCHER).read_bytes())
        # A rollback that was allowed and then interrupted also finishes, whatever archive.json says by then.
        self.archive_config(None); tx = self.apply(False)['transaction']
        def marker(path,*a,**kw):
            atomic(path,*a,**kw)
            if path == self.root/k.STATE/'pending.json': raise KeyboardInterrupt()
        with patch.object(k,'atomic',side_effect=marker), self.assertRaises(KeyboardInterrupt): self.rollback(tx)
        self.archive_config('http://127.0.0.1:18777')
        self.assertEqual('ROLLED_BACK',self.rollback(tx)['status'])
        self.assertEqual(old,(self.root/u.DISPATCHER).read_bytes())

    def test_every_outer_pending_marker_passes_the_gate(self):
        tx = self.old_then_new(); self.archive_config('http://127.0.0.1:18777')
        receipt = k.read_tx(self.root/k.STATE/'receipts'/(k.current(self.root)['latest']+'.json'))
        with self.assertRaises(ValueError): k.endpoint_gate(self.root,receipt)
        for name in ('pending.json',u.PENDING,'instruction-update-pending.json'):
            with self.subTest(name):
                marker = self.root/k.STATE/name; marker.write_text('{}')
                self.assertIsNone(k.endpoint_gate(self.root,receipt)); marker.unlink()

    @native_trust
    def test_rebuild_with_five_retirements_preserves_other_files_and_order(self):
        self.historical_retirements()
        self.assertEqual('APPLIED',self.apply()['status'])
        self.project_list()
        state = Path(self.spec['registration_root'])/k.STATE
        current = state/'current.json'; old = k.read_tx(current); rawcurrent = current.read_bytes()
        settings = self.home/'.claude/settings.json'; reg = self.root/k.STATE/u.REG
        rawreg = reg.read_bytes(); mapping = Path(self.spec['mapping_path']); rawmap = mapping.read_bytes()
        retirements = {entry['path']:Path(entry['path']).read_bytes() for entry in self.spec['retire']}
        doc = {'theme':'dark','hooks':{'Stop':[json.loads(settings.read_bytes())['hooks']['Stop'][0],
                                               {'hooks':[{'type':'command','command':'echo keep'}]}], 'Start':[]}, 'other':{'z':1,'a':2}}
        rawsettings = json.dumps(doc,indent=3).encode(); settings.write_bytes(rawsettings)
        link = self.rebuild_spec(); plan = self.rebuild_plan()
        self.assertEqual('rebuild',plan['capture']['operation'])
        self.assertEqual([str(settings)],[e['path'] for e in plan['capture']['changes']])
        loader = u.connector
        def without_retire(*args, **kwargs):
            mod = loader(*args, **kwargs)
            mod.retire_hooks = lambda *a, **kw: self.fail('completed retirement replayed')
            return mod
        with patch.object(u,'connector',side_effect=without_retire):
            self.assertEqual('APPLIED',(result:=self.rebuild_apply(plan))['status'])
        fresh = k.read_tx(current)
        self.assertNotEqual(old['id'],fresh['id']); self.assertEqual(str(link),fresh['python_signature']['path'])
        self.assertEqual(str(link.resolve()),fresh['python_signature']['resolved'])
        self.assertEqual(rawcurrent,(state/'archive'/(old['id']+'.json')).read_bytes())
        doc['hooks']['Stop'].pop(0)
        doc['hooks']['Stop'].append({'hooks':[{'type':'command','command':fresh['command'],'timeout':15}]})
        self.assertEqual(list(doc), list(json.loads(settings.read_bytes())))
        self.assertEqual(json.dumps(doc,ensure_ascii=False),json.dumps(json.loads(settings.read_bytes()),ensure_ascii=False))
        self.assertEqual(rawmap,mapping.read_bytes())
        for name,raw in retirements.items():
            self.assertEqual(raw,Path(name).read_bytes())
            self.assertEqual(old['files'][name],fresh['files'][name])
        self.assertEqual('NOOP',self.plan(False)['status'])
        link.unlink()
        self.assertEqual('ROLLED_BACK',self.rollback(result['transaction'])['status'])
        self.assertEqual(rawsettings,settings.read_bytes()); self.assertEqual(rawcurrent,current.read_bytes()); self.assertEqual(rawreg,reg.read_bytes())
        link.symlink_to(old['spec']['python']); trust_link(link)
        self.assertEqual('APPLIED',self.rebuild_apply(self.rebuild_plan())['status'])  # identical archive reused

    @native_trust
    def test_rebuild_refusals_have_zero_writes(self):
        self.historical_retirements(); self.apply(); self.project_list(); self.rebuild_spec()
        settings = self.home/'.claude/settings.json'; mapping = Path(self.spec['mapping_path'])
        state = Path(self.spec['registration_root'])/k.STATE; current = state/'current.json'; old = k.read_tx(current)
        reg = self.root/k.STATE/u.REG; original = self.sp.read_bytes()
        wanted = self.rebuild_plan()['_capture']['connector']['command']
        def blocked(path, raw, reason=''):
            before = path.read_bytes() if path.exists() else None
            k.atomic(path,raw)
            snapshot = self.snapshot()
            with self.assertRaisesRegex(ValueError,reason): self.rebuild_plan()
            self.assertEqual(snapshot,self.snapshot())
            if before is None: path.unlink()
            else: k.atomic(path,before)
        blocked(self.sp,k.encode({**self.spec,'projects':[]}))
        blocked(self.sp,k.encode({**self.spec,'retire':[]}))
        blocked(self.sp,k.encode({**self.spec,'mapping_path':str(mapping.with_name('other.json'))}))
        blocked(reg,k.encode({**k.read_json(reg),'spec_sha256':'0'*64}))
        mismatched = {**old['spec'], 'python':str(Path(old['spec']['python']).parent)+'/./'+Path(old['spec']['python']).name}
        blocked(reg,k.encode({'schema':1,'spec':mismatched,'spec_sha256':k.digest(k.encode(mismatched))}),
                'capture registration and current record disagree')
        blocked(mapping,k.encode({'schema':1,'projects':[]}))
        # Keep the file's original permissions across each settings refusal.
        mode = settings.stat().st_mode & 0o777
        settings.chmod(0o600)
        if mode != 0o600: self.fail('fixture requires private settings')
        doc = json.loads(settings.read_bytes()); group = doc['hooks']['Stop'][0]
        blocked(settings,k.encode({**doc,'permissions':{'allow':['Read']}}))
        blocked(settings,k.encode({'hooks':{'Stop':[group,group]}}))
        blocked(settings,k.encode({'hooks':{'Stop':[]}}))
        blocked(settings,k.encode({'hooks':{'Stop':[group],'Start':[{'hooks':[{'type':'command','command':wanted}]}]}}))
        blocked(settings,k.encode({**doc,'statusLine':{'command':wanted}}))
        # Valid JSON whose unrelated numeric value overflows the decoder's float.
        blocked(settings,b'{"unrelated":1e400,'+settings.read_bytes().lstrip()[1:], 'Out of range float values')
        archive = state/'archive'/(old['id']+'.json'); archive.parent.mkdir(mode=0o700)
        blocked(archive,b'foreign archive')
        self.assertEqual(original,self.sp.read_bytes())

    @native_trust
    def test_rebuild_interruptions_rollback_with_lost_child_result(self):
        self.apply(); link = self.rebuild_spec()
        settings = self.home/'.claude/settings.json'; current = Path(self.spec['registration_root'])/k.STATE/'current.json'
        reg = self.root/k.STATE/u.REG; before = [p.read_bytes() for p in (settings,current,reg)]
        real = u.connector
        for phase in ('prepared','pending','archive','settings','current','applied','lost-result','registration'):
            with self.subTest(phase=phase):
                if not link.exists(): link.symlink_to(Path(json.loads(before[2])['spec']['python'])); trust_link(link)
                # Each phase starts from the same committed registration; an archived identical record may exist.
                archive = current.parent/'archive'/(json.loads(before[1])['id']+'.json')
                if phase == 'archive' and archive.exists(): archive.unlink()
                def loader(*args,**kw):
                    mod = real(*args,**kw)
                    if len(args) <= 3: return mod
                    write, atomic, guarded, apply = mod.write_receipt, mod.installer.atomic, mod.installer.guarded_write, mod.apply
                    publish = mod.publish_archive
                    def receipt(path,tx):
                        write(path,tx)
                        if (phase == 'prepared' and tx['status']=='PREPARED' and not tx.get('applied') or
                            phase == 'current' and path.name=='current.json' or
                            phase == 'applied' and path.parent.name=='receipts' and tx['status']=='APPLIED'):
                            raise KeyboardInterrupt()
                    def atom(path,*a,**kw):
                        atomic(path,*a,**kw)
                        if phase=='pending' and path.name=='pending.json': raise KeyboardInterrupt()
                    def guard(path,*a,**kw):
                        guarded(path,*a,**kw)
                        if phase=='settings' and path==settings: raise KeyboardInterrupt()
                    def publication(*a,**kw):
                        publish(*a,**kw)
                        if phase=='archive': raise KeyboardInterrupt()
                    def lost(*a,**kw):
                        result=apply(*a,**kw)
                        if phase=='lost-result': raise KeyboardInterrupt()
                        return result
                    mod.write_receipt=receipt; mod.installer.atomic=atom; mod.installer.guarded_write=guard; mod.apply=lost
                    mod.publish_archive=publication
                    return mod
                guard = k.guarded_write
                def register(path,*a,**kw):
                    guard(path,*a,**kw)
                    if phase=='registration' and path==reg: raise KeyboardInterrupt()
                plan = self.rebuild_plan()
                with patch.object(u,'connector',side_effect=loader),patch.object(k,'guarded_write',side_effect=register),self.assertRaises(KeyboardInterrupt):
                    self.rebuild_apply(plan)
                ident = k.read_json(self.root/k.STATE/u.PENDING)['id']
                link.unlink()
                self.assertEqual('ROLLED_BACK',self.rollback(ident)['status'])
                self.assertEqual(before,[p.read_bytes() for p in (settings,current,reg)])

    @native_trust
    def test_rebuild_parent_journal_interruption_phases(self):
        self.apply(); link = self.rebuild_spec()
        settings = self.home/'.claude/settings.json'; current = Path(self.spec['registration_root'])/k.STATE/'current.json'
        reg = self.root/k.STATE/u.REG; before = [p.read_bytes() for p in (settings,current,reg)]
        receipts = self.root/k.STATE/u.RECEIPTS
        for phase in ('PREPARED','pending','KIT_APPLIED','CAPTURE_APPLYING','CAPTURE_APPLIED','APPLIED'):
            with self.subTest(phase=phase):
                inventory = set(receipts.glob('*.json')); plan = self.rebuild_plan()
                write, atomic = u.write_receipt, k.atomic
                def receipt(kit,path,tx):
                    write(kit,path,tx)
                    if tx['status']==phase: raise KeyboardInterrupt()
                def atom(path,*a,**kw):
                    atomic(path,*a,**kw)
                    if phase=='pending' and path==self.root/k.STATE/u.PENDING: raise KeyboardInterrupt()
                with patch.object(u,'write_receipt',side_effect=receipt),patch.object(k,'atomic',side_effect=atom),self.assertRaises(KeyboardInterrupt):
                    self.rebuild_apply(plan)
                [new] = set(receipts.glob('*.json'))-inventory
                link.unlink()
                self.assertEqual('ROLLED_BACK',self.rollback(new.stem)['status'])
                self.assertEqual(before,[p.read_bytes() for p in (settings,current,reg)])
                link.symlink_to(json.loads(before[2])['spec']['python']); trust_link(link)

    @native_trust
    def test_archive_link_cut_rollback_and_retry(self):
        self.apply(); self.rebuild_spec()
        settings = self.home/'.claude/settings.json'
        state = Path(self.spec['registration_root'])/k.STATE
        current = state/'current.json'; reg = self.root/k.STATE/u.REG
        before = [p.read_bytes() for p in (settings,current,reg)]
        archive = state/'archive'/(json.loads(before[1])['id']+'.json')
        link = os.link
        for published in (False, True):
            def cut(source, destination, *args, **kwargs):
                if Path(destination) == archive and not published: raise KeyboardInterrupt()
                link(source,destination,*args,**kwargs)
                if Path(destination) == archive: raise KeyboardInterrupt()
            with self.subTest(published=published), patch.object(os,'link',side_effect=cut), self.assertRaises(KeyboardInterrupt):
                self.rebuild_apply(self.rebuild_plan())
            ident = k.read_json(self.root/k.STATE/u.PENDING)['id']
            [stage] = archive.parent.glob('.archive-*')
            self.assertEqual(before[1],stage.read_bytes())
            self.assertEqual(published,archive.exists())
            if published:
                self.assertTrue(os.path.samefile(stage,archive))
                foreign = archive.with_name('foreign')
                os.link(archive,foreign)
                with self.assertRaises(ValueError): u.rollback_plan(k,self.root,ident)
                self.assertEqual(3,archive.stat().st_nlink)
                foreign.unlink()
            self.assertEqual('ROLLED_BACK',self.rollback(ident)['status'])
            self.assertFalse(stage.exists())
            self.assertEqual(before,[p.read_bytes() for p in (settings,current,reg)])
            if published:
                self.assertEqual(before[1],archive.read_bytes())
                os.link(archive,stage)
                mod = u.connector(k,self.pkg,[])
                with self.assertRaisesRegex(ValueError,'unexpected archive staging'):
                    mod.rollback_plan(self.spec,stage.name.removeprefix('.archive-'))
                self.assertEqual(2,archive.stat().st_nlink)
                stage.unlink()
                os.link(archive,foreign)
                with self.assertRaises(ValueError): self.rebuild_plan()
                self.assertEqual(2,archive.stat().st_nlink)
                foreign.unlink()
        self.assertEqual('APPLIED',self.rebuild_apply(self.rebuild_plan())['status'])

    @native_trust
    def test_rebuild_rollback_prior_interpreter_refusals(self):
        old = self.private/'prior-python'; old.write_bytes(b'prior interpreter fixture'); old.chmod(0o700)
        real_python = self.spec['python']; self.spec['python'] = str(old); self.save_spec()
        self.apply(); self.spec['python'] = real_python; self.save_spec()
        ident = self.rebuild_apply(self.rebuild_plan())['transaction']
        original = old.read_bytes()
        for raw, mode in ((b'changed interpreter fixture',0o700),(original,0o777)):
            old.write_bytes(raw); old.chmod(mode)
            snapshot = self.snapshot()
            with self.assertRaises(ValueError): self.rollback(ident)
            self.assertEqual(snapshot,self.snapshot())
        old.write_bytes(original); old.chmod(0o700)
        self.assertEqual('ROLLED_BACK',self.rollback(ident)['status'])

    @native_trust
    def test_rebuild_locked_plan_rejects_stale_archive_and_registration(self):
        self.apply(); self.rebuild_spec()
        state = Path(self.spec['registration_root'])/k.STATE
        current = state/'current.json'; reg = self.root/k.STATE/u.REG
        archive = state/'archive'/(k.read_tx(current)['id']+'.json')
        archive.parent.mkdir(mode=0o700)
        lock = u.integration_lock
        for path, raw in ((archive,current.read_bytes()),(reg,reg.read_bytes()+b'\n')):
            original = path.read_bytes() if path.exists() else None
            plan = self.rebuild_plan(); snapshots = []
            @contextmanager
            def changed(*args, **kwargs):
                with lock(*args, **kwargs):
                    k.atomic(path,raw); snapshots.append(self.snapshot()); yield
            with patch.object(u,'integration_lock',side_effect=changed), self.assertRaisesRegex(ValueError,'combined capture plan changed'):
                self.rebuild_apply(plan)
            self.assertEqual(snapshots,[self.snapshot()])
            if original is None: path.unlink()
            else: k.atomic(path,original)

    @native_trust
    def test_rebuild_connector_locked_plan_rejects_stale_settings(self):
        self.apply(); self.rebuild_spec()
        c = u.connector(k,self.pkg,[])
        plan = c.plan(self.spec,rebuild=True)
        settings = self.home/'.claude/settings.json'; lock = c.installer.lock
        snapshots = []
        @contextmanager
        def changed(*args, **kwargs):
            with lock(*args, **kwargs):
                settings.write_bytes(settings.read_bytes()+b'\n')
                snapshots.append(self.snapshot()); yield
        with patch.object(c.installer,'lock',side_effect=changed), self.assertRaisesRegex(ValueError,'registration changed before lock'):
            c.apply(self.spec,plan['plan_id'],exclusive_window=True,rebuild=True)
        self.assertEqual(snapshots,[self.snapshot()])

    @native_trust
    def test_rebuild_rollback_refuses_registration_edit_after_child_undo(self):
        self.apply(); self.rebuild_spec()
        ident = self.rebuild_apply(self.rebuild_plan())['transaction']
        reg = self.root/k.STATE/u.REG; original = reg.read_bytes(); edited = original+b'\n'
        loader = u.connector
        def changed(*args, **kwargs):
            c = loader(*args, **kwargs); rollback = c.rollback
            def edit(*a, **kw):
                result = rollback(*a, **kw); reg.write_bytes(edited); return result
            c.rollback = edit
            return c
        with patch.object(u,'connector',side_effect=changed), self.assertRaisesRegex(ValueError,'capture registration changed after rollback plan'):
            self.rollback(ident)
        self.assertEqual(edited,reg.read_bytes())
        reg.write_bytes(original)
        self.assertEqual('ROLLED_BACK',self.rollback(ident)['status'])

    @native_trust
    def test_rebuild_cli_requires_exclusive_operation_and_plan(self):
        self.apply(); self.rebuild_spec()
        cmd = [sys.executable,str(ROOT/'tools/kit.py'),'update','--package',str(self.pkg),'--root',str(self.root)]
        rebuild = ['--capture-rebuild',str(self.sp)]
        before = self.snapshot()
        for flags in (['--capture-spec',str(self.sp)], ['--instruction-spec',str(self.sp)]):
            r = subprocess.run(cmd+rebuild+flags,capture_output=True,text=True)
            self.assertEqual('BLOCKED',json.loads(r.stdout)['status']); self.assertEqual(before,self.snapshot())
        r = subprocess.run(cmd+rebuild,capture_output=True,text=True)
        p = json.loads(r.stdout); self.assertEqual('PLANNED',p['status']); self.assertEqual(before,self.snapshot())
        for flags in (['--execute','--exclusive-window'], ['--execute','--plan-id',p['plan_id']]):
            r = subprocess.run(cmd+rebuild+flags,capture_output=True,text=True)
            out = json.loads(r.stdout)
            self.assertEqual(1,r.returncode)
            self.assertEqual('BLOCKED',out['status'])
            self.assertTrue(out['reason'].startswith('STALE_OR_MISSING_PLAN:'),out)
            self.assertEqual(before,self.snapshot())
        r = subprocess.run(cmd+rebuild+['--execute','--exclusive-window','--plan-id',p['plan_id']],capture_output=True,text=True)
        self.assertEqual('APPLIED',json.loads(r.stdout)['status'])
        self.assertEqual('NOOP',json.loads(subprocess.run(cmd,capture_output=True,text=True).stdout)['status'])

    @native_trust
    def test_rebuild_rollback_interruptions_resume(self):
        self.apply(); link = self.rebuild_spec()
        settings = self.home/'.claude/settings.json'; current = Path(self.spec['registration_root'])/k.STATE/'current.json'
        reg = self.root/k.STATE/u.REG; before = [p.read_bytes() for p in (settings,current,reg)]
        real = u.connector
        for phase in ('settings','current','child-terminal','registration','parent-terminal'):
            with self.subTest(phase=phase):
                ident = self.rebuild_apply(self.rebuild_plan())['transaction']; link.unlink()
                def loader(*a,**kw):
                    mod = real(*a,**kw)
                    guard,write = mod.installer.guarded_write,mod.write_receipt
                    def guarded(path,*a,**kw):
                        guard(path,*a,**kw)
                        if (phase=='settings' and path==settings) or (phase=='current' and path==current): raise KeyboardInterrupt()
                    def receipt(path,tx):
                        write(path,tx)
                        if phase=='child-terminal' and tx['status']=='ROLLED_BACK': raise KeyboardInterrupt()
                    mod.installer.guarded_write=guarded; mod.write_receipt=receipt
                    return mod
                guard,write = k.guarded_write,u.write_receipt
                def guarded(path,*a,**kw):
                    guard(path,*a,**kw)
                    if phase=='registration' and path==reg: raise KeyboardInterrupt()
                def receipt(kit,path,tx):
                    write(kit,path,tx)
                    if phase=='parent-terminal' and tx['status']=='ROLLED_BACK': raise KeyboardInterrupt()
                with patch.object(u,'connector',side_effect=loader),patch.object(k,'guarded_write',side_effect=guarded),patch.object(u,'write_receipt',side_effect=receipt),self.assertRaises(KeyboardInterrupt):
                    self.rollback(ident)
                self.assertIn(self.rollback(ident)['status'],('ROLLED_BACK','NOOP'))
                self.assertEqual(before,[p.read_bytes() for p in (settings,current,reg)])
                link.symlink_to(json.loads(before[2])['spec']['python']); trust_link(link)

    @native_trust
    def test_pending_child_rollback_recovers_before_parent_pin_gate(self):
        host = self.root/k.STATE/'host.json'
        pin = {**k.interpreter_identity(self.spec['python']), 'approved_at': 'fixture'}
        def write_pin(sha): k.atomic(host, k.encode({'schema':1,'python':dict(pin, sha256=sha)}))
        write_pin(pin['sha256']); self.apply(); self.release('3')
        tx = self.apply()['transaction']
        child_state = Path(self.spec['registration_root'])/k.STATE
        write_pin('0'*64)  # Drift: the approved identity no longer matches the observed interpreter.
        with self.assertRaisesRegex(ValueError, 'interpreter changed'): u.rollback_plan(k, self.root, tx)
        write_pin(pin['sha256'])
        real = u.connector
        def loader(*a, **kw):
            mod = real(*a, **kw); atomic = mod.installer.atomic
            def interrupted(path, raw):
                atomic(path, raw)
                if path == child_state/'pending.json': raise KeyboardInterrupt()
            mod.installer.atomic = interrupted
            return mod
        with patch.object(u, 'connector', side_effect=loader), self.assertRaises(KeyboardInterrupt):
            self.rollback(tx)
        self.assertTrue((child_state/'pending.json').exists())
        self.assertEqual({'id': tx}, k.read_json(self.root/k.STATE/u.PENDING))
        write_pin('0'*64)
        self.assertEqual('ROLLED_BACK', self.rollback(tx)['status'])
        self.assertFalse((child_state/'pending.json').exists())
        self.assertFalse((self.root/k.STATE/u.PENDING).exists())
        with self.assertRaisesRegex(ValueError, 'interpreter changed'): self.plan()  # Unrelated operations stay checked.

    def approve(self, python, sha=None):
        identity = k.interpreter_identity(python)
        k.atomic(self.root/k.STATE/'host.json', k.encode({'schema':1,'python':{**identity, 'sha256': sha or identity['sha256'], 'approved_at':'fixture'}}))

    def assert_core_rollback_recovers_after_stop(self, stop):
        self.approve(self.spec['python'])
        self.apply()
        before = k.current(self.root)
        child_state = Path(self.spec['registration_root'])/k.STATE
        settings = self.home/'.claude/settings.json'
        child_before = (child_state/'current.json').read_bytes()
        settings_before = settings.read_bytes()
        self.release('3')
        result = self.apply()
        tx, kt = result['transaction'], result['kit_transaction']
        self.assertEqual('APPLIED', result['status'])
        self.assertIsNotNone(kt)
        core_marker = self.root/k.STATE/'pending.json'
        real_connector, real_atomic = u.connector, k.atomic

        def loader(*a, **kw):
            mod = real_connector(*a, **kw)
            rollback = mod.rollback
            def interrupted(*a, **kw):
                rollback(*a, **kw)
                if stop in ('connector', 'legacy'):
                    raise KeyboardInterrupt()
            mod.rollback = interrupted
            return mod

        def atomic(path, raw):
            real_atomic(path, raw)
            if stop == 'core' and path == core_marker:
                raise KeyboardInterrupt()

        with patch.object(u, 'connector', side_effect=loader), patch.object(k, 'atomic', side_effect=atomic):
            with self.assertRaises(KeyboardInterrupt):
                self.rollback(tx)
        self.assertEqual('ROLLED_BACK', k.read_tx(child_state/'receipts'/(result['capture_transaction']+'.json'))['status'])
        self.assertFalse((child_state/'pending.json').exists())
        self.assertEqual({'id': tx}, k.read_json(self.root/k.STATE/u.PENDING))
        self.assertEqual(kt if stop == 'core' else None, k.pending(self.root))
        self.assertEqual('3', k.current(self.root)['version'])
        self.approve(self.spec['python'], '0'*64)
        if stop == 'legacy':
            # Older parent rollbacks could reach core cleanup without a parent marker.
            (self.root/k.STATE/u.PENDING).unlink()
        if stop == 'core':
            k.atomic(core_marker, k.encode({'id': before['latest']}))
            with self.assertRaisesRegex(ValueError, 'different pending kit transaction'):
                u.rollback_plan(k, self.root, tx)
            k.atomic(core_marker, k.encode({'id': kt}))
        self.assertEqual('ROLLED_BACK', self.rollback(tx)['status'])
        self.assertEqual(before, k.current(self.root))
        self.assertEqual(child_before, (child_state/'current.json').read_bytes())
        self.assertEqual(settings_before, settings.read_bytes())
        self.assertFalse(core_marker.exists())
        self.assertFalse((self.root/k.STATE/u.PENDING).exists())
        self.assertEqual('NOOP', self.rollback(tx)['status'])
        with self.assertRaisesRegex(ValueError, 'interpreter changed'):
            self.plan(False)

    @native_trust
    def test_rollback_recovers_after_connector_returns_before_core(self):
        self.assert_core_rollback_recovers_after_stop('connector')

    @native_trust
    def test_legacy_core_only_rollback_recovers_without_parent_marker(self):
        self.assert_core_rollback_recovers_after_stop('legacy')

    @native_trust
    def test_rollback_recovers_after_matching_core_pending_marker(self):
        self.assert_core_rollback_recovers_after_stop('core')

    def assert_rebuild_rollback_recovers_after_stop(self, stop):
        old = self.private/'prior-python'
        old.write_bytes(b'prior interpreter fixture'); old.chmod(0o700)
        new = self.spec['python']
        self.spec['python'] = str(old); self.save_spec(); self.approve(str(old))
        self.assertEqual('APPLIED', self.apply()['status'])
        before = k.current(self.root)
        child_state = Path(self.spec['registration_root'])/k.STATE
        targets = (self.home/'.claude/settings.json', child_state/'current.json', self.root/k.STATE/u.REG)
        preimages = [path.read_bytes() for path in targets]
        if stop == 'core': self.release('3')
        self.spec['python'] = new; self.save_spec(); self.approve(new)
        result = self.rebuild_apply(self.rebuild_plan())
        self.assertEqual('APPLIED', result['status'])
        tx, kt = result['transaction'], result['kit_transaction']
        self.assertEqual(stop == 'core', kt is not None)
        self.approve(str(old))
        original = old.read_bytes()
        old.write_bytes(b'changed interpreter fixture')
        snapshot = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'interpreter changed'):
            self.rollback(tx)
        self.assertEqual(snapshot, self.snapshot())
        old.write_bytes(original)

        parent_marker = self.root/k.STATE/u.PENDING
        core_marker = self.root/k.STATE/'pending.json'
        real_connector, real_atomic = u.connector, k.atomic

        def loader(*args, **kwargs):
            mod = real_connector(*args, **kwargs)
            rollback = mod.rollback
            def interrupted(*args, **kwargs):
                rollback(*args, **kwargs)
                if stop == 'connector': raise KeyboardInterrupt()
            mod.rollback = interrupted
            return mod

        def atomic(path, raw):
            real_atomic(path, raw)
            if stop == 'core' and path == core_marker: raise KeyboardInterrupt()

        with patch.object(u, 'connector', side_effect=loader), patch.object(k, 'atomic', side_effect=atomic):
            with self.assertRaises(KeyboardInterrupt):
                self.rollback(tx)
        self.assertEqual('ROLLED_BACK', k.read_tx(child_state/'receipts'/(result['capture_transaction']+'.json'))['status'])
        self.assertFalse((child_state/'pending.json').exists())
        self.assertEqual(preimages[:2], [path.read_bytes() for path in targets[:2]])
        self.assertEqual(kt, k.pending(self.root))
        self.assertEqual(preimages[2] == targets[2].read_bytes(), stop == 'core')

        old.write_bytes(b'changed interpreter fixture')
        # The retry may finish only this parent, with its own pending core transaction.
        self.assertEqual({'id': tx}, k.read_json(parent_marker))
        k.atomic(parent_marker, k.encode({'id': '0'*32}))
        with self.assertRaisesRegex(ValueError, 'different pending capture update'):
            self.rollback(tx)
        k.atomic(parent_marker, k.encode({'id': tx}))
        k.atomic(core_marker, k.encode({'id': before['latest']}))
        with self.assertRaisesRegex(ValueError, 'different pending kit transaction'):
            self.rollback(tx)
        if kt: k.atomic(core_marker, k.encode({'id': kt}))
        else: core_marker.unlink()
        self.assertEqual('ROLLED_BACK', self.rollback(tx)['status'])
        self.assertEqual(before, k.current(self.root))
        self.assertEqual(preimages, [path.read_bytes() for path in targets])
        self.assertFalse(parent_marker.exists())
        self.assertFalse(core_marker.exists())
        self.assertEqual('NOOP', self.rollback(tx)['status'])
        with self.assertRaisesRegex(ValueError, 'interpreter changed'):
            self.apply(False)

    @native_trust
    def test_rebuild_rollback_recovers_after_matching_core_pending_marker(self):
        self.assert_rebuild_rollback_recovers_after_stop('core')

    @native_trust
    def test_same_release_rebuild_rollback_recovers_after_connector_returns(self):
        self.assert_rebuild_rollback_recovers_after_stop('connector')

    @native_trust
    def test_same_release_ordinary_rollback_recovers_after_connector_returns(self):
        python = self.spec['python']
        self.approve(python)
        self.historical_retirements()
        retirement = self.spec['retire'].pop()
        self.save_spec()
        self.assertEqual('APPLIED', self.apply()['status'])
        child_state = Path(self.spec['registration_root'])/k.STATE
        current = child_state/'current.json'
        settings = Path(retirement['path'])
        reg = self.root/k.STATE/u.REG
        targets = (current, settings, reg)
        before = [path.read_bytes() for path in targets]
        self.spec['retire'].append(retirement)
        self.save_spec()
        result = self.apply()
        self.assertEqual('APPLIED', result['status'])
        self.assertIsNone(result['kit_transaction'])
        self.assertIsNotNone(result['capture_transaction'])
        tx = result['transaction']
        self.assertTrue(all(raw != path.read_bytes() for raw, path in zip(before, targets)))

        link = self.private/'approved-python'
        link.symlink_to(Path(python)); trust_link(link)
        self.approve(str(link))
        snapshot = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'interpreter differs'):
            self.rollback(tx)
        self.assertEqual(snapshot, self.snapshot())
        self.approve(python)

        real = u.connector
        def loader(*args, **kwargs):
            mod = real(*args, **kwargs)
            rollback = mod.rollback
            def interrupted(*args, **kwargs):
                rollback(*args, **kwargs)
                raise KeyboardInterrupt()
            mod.rollback = interrupted
            return mod

        with patch.object(u, 'connector', side_effect=loader), self.assertRaises(KeyboardInterrupt):
            self.rollback(tx)
        self.assertEqual(before[:2], [path.read_bytes() for path in targets[:2]])
        self.assertNotEqual(before[2], reg.read_bytes())
        self.assertFalse((child_state/'pending.json').exists())
        self.assertEqual('ROLLED_BACK', k.read_tx(child_state/'receipts'/(result['capture_transaction']+'.json'))['status'])
        self.assertIsNone(k.pending(self.root))
        marker = self.root/k.STATE/u.PENDING
        self.approve(str(link))
        self.assertEqual({'id': tx}, k.read_json(marker))
        marker.unlink()
        snapshot = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'interpreter differs'):
            self.rollback(tx)
        self.assertEqual(snapshot, self.snapshot())
        for pending, reason in ((marker, 'different pending capture update'),
                                (self.root/k.STATE/'pending.json', 'different pending kit transaction'),
                                (child_state/'pending.json', 'not current/pending transaction')):
            k.atomic(marker, k.encode({'id': tx}))
            k.atomic(pending, k.encode({'id': '0'*32}))
            snapshot = self.snapshot()
            with self.assertRaisesRegex(ValueError, reason):
                self.rollback(tx)
            self.assertEqual(snapshot, self.snapshot())
            pending.unlink()
        k.atomic(marker, k.encode({'id': tx}))
        for path, reason in ((settings, 'capture rollback target changed'),
                             (current, 'receipt integrity mismatch|capture rollback current record changed')):
            raw = path.read_bytes()
            doc = json.loads(raw); doc['foreign'] = True
            path.write_bytes(k.encode(doc))
            snapshot = self.snapshot()
            with self.assertRaisesRegex(ValueError, reason):
                self.rollback(tx)
            self.assertEqual(snapshot, self.snapshot())
            path.write_bytes(raw)
        self.assertEqual('ROLLED_BACK', self.rollback(tx)['status'])
        self.assertEqual(before, [path.read_bytes() for path in targets])
        self.assertFalse(marker.exists())
        snapshot = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'interpreter differs'):
            self.apply(False)
        self.assertEqual(snapshot, self.snapshot())

    @native_trust
    def test_combined_registration_rechecks_pin_under_kit_lock(self):
        self.approve(self.spec['python'])
        reg = self.root/k.STATE/u.REG; before = k.signature(reg)
        write = u.write_receipt
        def drifting(kit, path, tx):
            write(kit, path, tx)
            if tx['status'] == 'CAPTURE_APPLIED': self.approve(self.spec['python'], '0'*64)
        with patch.object(u, 'write_receipt', side_effect=drifting):
            out = self.apply()
        self.assertEqual(('BLOCKED', 'CAPTURE_APPLIED'), (out['status'], out['phase']))
        self.assertEqual(before, k.signature(reg))

    @native_trust
    def test_pinned_rebuild_takes_new_pin_and_rollback_needs_old_approval(self):
        old = self.spec['python']; self.approve(old); self.apply()
        link = self.private/'python-link'; link.symlink_to(Path(old)); trust_link(link)
        self.approve(str(link))
        with self.assertRaisesRegex(ValueError, 'differs'): self.plan()
        self.spec.pop('python'); self.save_spec()
        tx = self.rebuild_apply(self.rebuild_plan())['transaction']
        reg = self.root/k.STATE/u.REG
        self.assertEqual(str(link), json.loads(reg.read_bytes())['spec']['python'])
        with self.assertRaisesRegex(ValueError, 'differs'): u.rollback_plan(k, self.root, tx)
        self.approve(old)
        self.assertEqual('ROLLED_BACK', self.rollback(tx)['status'])
        self.assertEqual(old, json.loads(reg.read_bytes())['spec']['python'])

    @native_trust
    def test_new_registration_root_rollback_requires_parent_prior_approval(self):
        old = self.spec['python']
        self.approve(old)
        self.assertEqual('APPLIED', self.apply()['status'])
        reg = self.root/k.STATE/u.REG
        settings = self.home/'.claude/settings.json'
        before = [path.read_bytes() for path in (reg, settings)]
        link = self.rebuild_spec()
        self.approve(str(link))
        registration = self.private/'second-registration'
        self.spec.update(registration_root=str(registration), mapping_path=str(registration/'map.json'))
        self.save_spec()
        self.assertIsNone(self.plan()['_capture']['connector']['prior'])
        result = self.apply()
        self.assertEqual('APPLIED', result['status'])
        self.assertIsNone(result['kit_transaction'])
        tx = result['transaction']
        snapshot = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'interpreter differs'):
            self.rollback(tx)
        self.assertEqual(snapshot, self.snapshot())
        self.approve(old)
        self.assertEqual('ROLLED_BACK', self.rollback(tx)['status'])
        self.assertEqual(before, [path.read_bytes() for path in (reg, settings)])
        self.assertEqual('NOOP', self.plan(False)['status'])

    def assert_standalone_child_rollback_requires_parent_approval(self, upgrade):
        old = self.spec['python']
        self.approve(old)
        self.assertEqual('APPLIED', self.apply()['status'])
        reg = self.root/k.STATE/u.REG
        before = reg.read_bytes()
        link = self.rebuild_spec()
        self.approve(str(link))
        registration = self.private/'second-registration'
        self.spec.update(registration_root=str(registration), mapping_path=str(registration/'map.json'))
        self.save_spec()
        if upgrade:
            self.release('3')
        result = self.apply()
        self.assertEqual('APPLIED', result['status'])
        self.assertEqual(upgrade, result['kit_transaction'] is not None)
        c = u.connector(k, self.pkg, [])
        child = result['capture_transaction']
        p = c.rollback_plan(self.spec, child)
        self.assertEqual('ROLLED_BACK', c.rollback(self.spec, child, p['plan_id'], True)['status'])
        self.assertFalse((self.root/k.STATE/u.PENDING).exists())
        self.assertFalse((registration/k.STATE/'pending.json').exists())
        tx = result['transaction']
        snapshot = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'interpreter differs'):
            self.rollback(tx)
        self.assertEqual(snapshot, self.snapshot())
        self.approve(old)
        self.assertEqual('ROLLED_BACK', self.rollback(tx)['status'])
        self.assertEqual(before, reg.read_bytes())
        self.assertIn(self.plan(False)['status'], ('PLANNED', 'NOOP'))

    @native_trust
    def test_standalone_child_rollback_requires_parent_approval_with_release_change(self):
        self.assert_standalone_child_rollback_requires_parent_approval(True)

    @native_trust
    def test_standalone_child_rollback_requires_parent_approval_same_release(self):
        self.assert_standalone_child_rollback_requires_parent_approval(False)

    @native_trust
    def test_rebuild_explicit_null_python_refused(self):
        old = self.spec['python']
        self.approve(old)
        self.assertEqual('APPLIED', self.apply()['status'])
        link = self.rebuild_spec()
        self.approve(str(link))
        del self.spec['python']
        self.save_spec()
        p = self.rebuild_plan()
        self.spec['python'] = None
        self.save_spec()
        snapshot = self.snapshot()
        with self.assertRaisesRegex(ValueError, 'absolute interpreter required'):
            self.rebuild_plan()
        with self.assertRaisesRegex(ValueError, 'absolute interpreter required'):
            self.rebuild_apply(p)
        self.assertEqual(snapshot, self.snapshot())
        del self.spec['python']
        self.save_spec()
        result = self.rebuild_apply(p)
        self.assertEqual('APPLIED', result['status'])
        self.approve(old)
        self.assertEqual('ROLLED_BACK', self.rollback(result['transaction'])['status'])

    @native_trust
    def test_explicit_nonstring_python_refused_and_omission_rollback(self):
        python = self.spec.pop('python')
        self.approve(python)
        self.save_spec()
        p = self.plan()
        for value in (None, False, 12, [], {}):
            with self.subTest(value=value):
                self.spec['python'] = value
                self.save_spec()
                snapshot = self.snapshot()
                with self.assertRaisesRegex(ValueError, 'absolute interpreter required'):
                    self.plan()
                with self.assertRaisesRegex(ValueError, 'absolute interpreter required'):
                    u.apply(k, self.pkg, self.root, [], self.sp, p['plan_id'], True)
                self.assertEqual(snapshot, self.snapshot())
        del self.spec['python']
        self.save_spec()

        result = self.apply()
        self.assertEqual('APPLIED', result['status'])
        self.assertEqual(python, json.loads((self.root/k.STATE/u.REG).read_bytes())['spec']['python'])
        self.assertEqual('ROLLED_BACK', self.rollback(result['transaction'])['status'])

        p = self.plan()
        real = u.connector
        def loader(*args, **kwargs):
            mod = real(*args, **kwargs)
            write = mod.write_receipt
            def interrupted(path, value):
                if path.name != 'current.json' and value['status'] == 'APPLIED':
                    raise KeyboardInterrupt()
                write(path, value)
            mod.write_receipt = interrupted
            return mod
        with patch.object(u, 'connector', side_effect=loader), self.assertRaises(KeyboardInterrupt):
            u.apply(k, self.pkg, self.root, [], self.sp, p['plan_id'], True)
        child_state = Path(self.spec['registration_root'])/k.STATE
        child = k.read_json(child_state/'pending.json')['id']
        self.assertEqual(child, k.read_tx(child_state/'current.json')['id'])
        self.assertEqual('PREPARED', k.read_tx(child_state/'receipts'/(child+'.json'))['status'])
        tx = k.read_json(self.root/k.STATE/u.PENDING)['id']
        self.approve(python, '0'*64)
        self.assertEqual('ROLLED_BACK', self.rollback(tx)['status'])
        self.assertFalse((child_state/'current.json').exists())
        self.assertFalse((child_state/'pending.json').exists())
        self.assertFalse((self.root/k.STATE/u.PENDING).exists())
        self.assertFalse((self.root/k.STATE/u.REG).exists())

    def test_capture_from_another_kit_for_a_bound_home_is_refused(self):  # T15 A17
        d=self.home/'.agents/.ai-factory-instructions';d.mkdir(parents=True);d.chmod(0o700)
        first=self.home/'first-kit';(d/'owner.json').write_bytes(k.encode({'schema':1,'root':str(first)}));(d/'owner.json').chmod(0o600)
        with self.assertRaises(ValueError) as cm:self.plan()
        reason=k.blocked_reason(cm.exception)
        self.assertTrue(reason.startswith('HOME_BOUND_TO_ANOTHER_KIT'),reason);self.assertIn(str(first),reason)
        self.assertFalse((self.home/'.claude/settings.json').exists())
    def test_explicit_registration_normal_update_and_idempotence(self):
        self.assertFalse(u.active(k,self.root));r=self.apply();self.assertEqual('APPLIED',r['status'])
        self.assertTrue(u.active(k,self.root));self.assertEqual('NOOP',self.plan(False)['status'])
        self.release('3');p=self.plan(False);self.assertEqual('PLANNED',p['status'])
        r=self.apply(False);self.assertEqual('APPLIED',r['status']);self.assertEqual('NOOP',self.plan(False)['status'])
    def test_settings_file_shared_with_another_tool(self):
        """C6: a hook another tool adds to ~/.claude/settings.json is not drift; a permissions change is."""
        self.apply();settings=self.home/'.claude/settings.json';doc=json.loads(settings.read_bytes())
        doc['hooks']['Stop'].insert(0,{'hooks':[{'type':'command','command':'echo other'}]});settings.write_text(json.dumps(doc))
        self.assertEqual('NOOP',self.plan(False)['status'])
        doc['permissions']={'defaultMode':'bypassPermissions'};settings.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError,'permissions drift'):self.plan(False)
    def test_stale_spec_or_host_plan_has_no_mutations(self):
        p=self.plan();self.spec['projects'][0]['source_instance']='changed';self.save_spec()
        with self.assertRaises(ValueError):u.apply(k,self.pkg,self.root,[],self.sp,p['plan_id'],True)
        self.assertEqual('1',k.current(self.root)['version']);self.assertFalse((self.root/k.STATE/u.PENDING).exists())
    def test_registered_spec_is_pinned_not_followed(self):
        self.apply();self.spec['projects'][0]['source_instance']='changed';self.save_spec()
        self.assertEqual('NOOP',self.plan(False)['status'])
        with self.assertRaises(ValueError):self.plan(True)  # Explicit scope migration remains separately reviewed.
    def test_package_tamper_blocks_before_candidate_import(self):
        (self.pkg/u.CONNECTOR).write_text("raise RuntimeError('must not import')")
        with self.assertRaises(ValueError):self.plan()
    def test_postkit_failure_is_blocked_and_recoverable(self):
        real=u.connector;calls=[0]
        def fail_after(*a,**kw):
            mod=real(*a,**kw)
            if kw or len(a)>3:
                def fail(*args,**kwargs):raise ValueError('injected')
                mod.apply=fail
            return mod
        p=self.plan()
        with patch.object(u,'connector',side_effect=fail_after):
            r=u.apply(k,self.pkg,self.root,[],self.sp,p['plan_id'],True)
        self.assertEqual('BLOCKED',r['status']);self.assertEqual('2',k.current(self.root)['version'])
        with self.assertRaises(ValueError):self.plan()
        self.assertEqual('ROLLED_BACK',self.rollback(r['transaction'])['status'])
        self.assertEqual('1',k.current(self.root)['version'])
    def test_combined_rollback_restores_host_and_registration_before_kit(self):
        r=self.apply();self.assertTrue((self.home/'.claude/settings.json').exists())
        self.rollback(r['transaction']);self.assertFalse((self.home/'.claude/settings.json').exists())
        self.assertFalse((self.root/k.STATE/u.REG).exists());self.assertEqual('1',k.current(self.root)['version'])
        self.assertEqual('NOOP',self.rollback(r['transaction'])['status'])
    def test_crash_after_kit_commit_before_result_save_recovers(self):
        p=self.plan();real=k.apply
        def crash(*a,**kw):
            real(*a,**kw);raise KeyboardInterrupt()
        with patch.object(k,'apply',side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):u.apply(k,self.pkg,self.root,[],self.sp,p['plan_id'],True)
        ident=k.read_json(self.root/k.STATE/u.PENDING)['id']
        self.assertEqual('ROLLED_BACK',self.rollback(ident)['status']);self.assertEqual('1',k.current(self.root)['version'])
    def test_crash_after_connector_commit_before_result_save_recovers(self):
        p=self.plan();real=u.connector
        def load(*a,**kw):
            mod=real(*a,**kw)
            if len(a)>3:
                apply=mod.apply
                def crash(*a,**kw):
                    apply(*a,**kw);raise KeyboardInterrupt()
                mod.apply=crash
            return mod
        with patch.object(u,'connector',side_effect=load):
            with self.assertRaises(KeyboardInterrupt):u.apply(k,self.pkg,self.root,[],self.sp,p['plan_id'],True)
        ident=k.read_json(self.root/k.STATE/u.PENDING)['id']
        self.assertEqual('ROLLED_BACK',self.rollback(ident)['status']);self.assertFalse((self.home/'.claude/settings.json').exists())
    def test_completed_rollback_pending_marker_cleanup_is_guarded(self):
        r=self.apply();ident=r['transaction'];self.rollback(ident)
        k.atomic(self.root/k.STATE/u.PENDING,k.encode({'id':ident}))
        self.assertEqual('NOOP',self.rollback(ident)['status']);self.assertFalse((self.root/k.STATE/u.PENDING).exists())
    def test_unrelated_host_edit_blocks_rollback(self):
        r=self.apply();p=self.home/'.claude/settings.json';d=json.loads(p.read_text());d['owner']='new';p.write_bytes(k.encode(d))
        with self.assertRaises(ValueError):self.rollback(r['transaction'])
    def test_public_does_not_expose_connector_backups(self):
        p=self.plan();pub=json.dumps(u.public(p));self.assertNotIn('"bytes"',pub);self.assertNotIn('"_capture"',pub)
        r=self.apply();pub=json.dumps(u.public(u.rollback_plan(k,self.root,r['transaction'])));self.assertNotIn('backups',pub);self.assertNotIn('"bytes"',pub)
    def test_cli_auto_reconciles_and_unknown_capture_not_activated(self):
        cmd=[sys.executable,str(ROOT/'tools/kit.py'),'update','--package',str(self.pkg),'--root',str(self.root)]
        r=subprocess.run(cmd,capture_output=True,text=True);self.assertEqual(0,r.returncode,r.stdout+r.stderr)
        self.assertNotIn('capture',json.loads(r.stdout));self.assertFalse((self.home/'.claude/settings.json').exists())
        r=subprocess.run(cmd+['--capture-spec',str(self.sp)],capture_output=True,text=True);p=json.loads(r.stdout)
        r=subprocess.run(cmd+['--capture-spec',str(self.sp),'--execute','--exclusive-window','--plan-id',p['plan_id']],capture_output=True,text=True)
        self.assertEqual(0,r.returncode,r.stdout+r.stderr);self.assertEqual('APPLIED',json.loads(r.stdout)['status'])
        r=subprocess.run(cmd,capture_output=True,text=True);self.assertEqual('NOOP',json.loads(r.stdout)['status'])

if __name__=='__main__':unittest.main()
