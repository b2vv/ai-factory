"""Model-routing CLI and managed-kit state isolation."""
import fcntl
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import kit
import test_capture_update as capture_fixture
import test_instruction_update as instruction_fixture

ROOT = Path(__file__).resolve().parents[2]
KIT = ROOT / 'tools/kit.py'


class Vendors(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / 'toolkit'
        self.routing = self.root / kit.STATE / 'model-routing.json'
        self.backup = self.routing.with_suffix('.json.bak')

    def vendor(self, verb, *args, code=0):
        result = self.run_vendor(verb, *args)
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def run_vendor(self, verb, *args):
        return subprocess.run(
            [sys.executable, '-BI', str(KIT), 'vendor', verb, '--root', str(self.root), *args],
            capture_output=True, text=True, timeout=10,
        )

    def add(self, name='codex', host='codex-cli'):
        self.vendor('add', '--name', name, '--host', host, '--from-example', name, '--apply')

    def show(self, role='coder'):
        return self.vendor('show', '--role', role)['roles'][role]

    def test_dry_run_examples_and_tier_updates(self):
        args = ('--name', 'claude', '--host', 'claude-code', '--from-example', 'claude',
                '--tier', 'fast=custom-fast')
        preview = self.vendor('add', *args)
        self.assertEqual('PLANNED', preview['status'])
        self.assertFalse(self.root.exists())
        self.vendor('add', *args, '--apply')
        before = self.routing.read_bytes()
        self.assertFalse(self.backup.exists())
        self.assertEqual(0o600, stat.S_IMODE(self.routing.stat().st_mode))
        expected = dict(fast='custom-fast', balanced='sonnet', deep='opus', frontier='fable')
        self.assertEqual(expected, json.loads(before)['vendors']['claude']['tiers'])

        self.vendor('update', '--name', 'claude', '--tier', 'deep=custom-deep')
        self.assertEqual(before, self.routing.read_bytes())
        self.assertFalse(self.backup.exists())
        self.vendor('update', '--name', 'claude', '--tier', 'deep=custom-deep', '--apply')
        expected['deep'] = 'custom-deep'
        self.assertEqual(expected, json.loads(self.routing.read_bytes())['vendors']['claude']['tiers'])
        self.assertEqual(before, self.backup.read_bytes())
        self.assertEqual(0o600, stat.S_IMODE(self.backup.stat().st_mode))

    def test_assignment_order_effort_mapping_and_fallback(self):
        self.add()
        self.add('antigravity', 'antigravity')
        args = ('--role', 'coder=codex:balanced,antigravity:frontier:xhigh')
        before = self.routing.read_bytes()
        backup = self.backup.read_bytes()
        self.vendor('assign', *args)
        self.assertEqual(before, self.routing.read_bytes())
        self.assertEqual(backup, self.backup.read_bytes())
        self.vendor('assign', *args, '--apply')
        row = self.show()
        self.assertEqual('CONFIGURED', row['status'])
        self.assertEqual('ask', row['fallback'])
        codex, antigravity = row['candidates']
        self.assertEqual(('codex', 'gpt-6.2-sol', 'medium'), (codex['vendor'], codex['model'], codex['effort']))
        self.assertEqual(['codex', 'exec', '-m', '<model>', '-c', 'model_reasoning_effort=<effort>'],
                         codex['launch_template'])
        self.assertEqual(('antigravity', 'Gemini 4 Neon', 'Extra'),
                         (antigravity['vendor'], antigravity['model'], antigravity['effort']))
        self.assertNotIn('launch_template', antigravity)
        self.vendor('assign', '--role', 'coder=codex:deep:ultra', '--fallback', 'next', '--apply')
        row = self.show()
        self.assertEqual('next', row['fallback'])
        self.assertEqual('ultra', row['candidates'][0]['effort'])
        self.assertEqual('next', json.loads(self.routing.read_bytes())['roles']['coder']['fallback'])

    def test_effective_defaults_for_all_roles(self):
        self.add()
        expected = {
            'orchestrator': ('deep', 'medium', 'gpt-6.3-astra'),
            'author': ('deep', 'high', 'gpt-6.3-astra'),
            'reviewer': ('deep', 'high', 'gpt-6.3-astra'),
            'coder': ('balanced', 'medium', 'gpt-6.2-sol'),
            'helper': ('fast', 'low', 'gpt-6-luna'),
            'mechanical': ('fast', 'medium', 'gpt-6-luna'),
        }
        for role, (tier, _, _) in expected.items():
            self.vendor('assign', '--role', f'{role}=codex:{tier}', '--apply')
        roles = self.vendor('show')['roles']
        self.assertEqual(set(expected), set(roles))
        for role, (tier, effort, model) in expected.items():
            with self.subTest(role=role):
                row = roles[role]
                self.assertEqual((tier, effort), (row['default_tier'], row['default_effort']))
                candidate = row['candidates'][0]
                self.assertEqual(('CONFIGURED', tier, effort, model),
                                 (candidate['status'], candidate['tier'], candidate['effort'], candidate['model']))

    def test_examples_load_all_tiers_without_overrides(self):
        for name, host, tiers in [
            ('claude', 'claude-code', ('haiku', 'sonnet', 'opus', 'fable')),
            ('codex', 'codex-cli', ('gpt-6-luna', 'gpt-6.2-sol', 'gpt-6.3-astra', 'gpt-6.3-astra')),
            ('antigravity', 'antigravity', ('Gemini 4 Hydrogen', 'Gemini 4 Carbon', 'Gemini 4 Neon', 'Gemini 4 Neon')),
        ]:
            with self.subTest(name=name):
                self.add(name, host)
                profile = json.loads(self.routing.read_bytes())['vendors'][name]
                self.assertEqual(dict(zip(('fast', 'balanced', 'deep', 'frontier'), tiers)), profile['tiers'])

    def test_host_switch_requires_explicit_replacement_tiers(self):
        self.add('claude', 'claude-code')
        self.vendor('assign', '--role', 'reviewer=claude:deep', '--apply')
        before = self.routing.read_bytes(), self.backup.read_bytes()
        switch = ('--name', 'claude', '--host', 'codex-cli', '--apply')
        for partial in [(), ('--tier', 'deep=gpt-6.3-astra')]:
            with self.subTest(partial=partial):
                result = self.vendor('update', *switch, *partial, code=1)
                self.assertIn('--tier', result['reason'])
                self.assertEqual(before, (self.routing.read_bytes(), self.backup.read_bytes()))
                candidate = self.show('reviewer')['candidates'][0]
                self.assertEqual(('claude-code', 'opus', 'high'),
                                 (candidate['host'], candidate['model'], candidate['effort']))

        tiers = dict(fast='gpt-6-luna', balanced='gpt-6.2-sol', deep='gpt-6.3-astra', frontier='gpt-6.3-astra')
        replacements = [arg for tier, model in tiers.items() for arg in ('--tier', f'{tier}={model}')]
        self.vendor('update', *switch, *replacements)
        profile = json.loads(self.routing.read_bytes())['vendors']['claude']
        self.assertEqual(('codex-cli', tiers), (profile['host'], profile['tiers']))
        candidate = self.show('reviewer')['candidates'][0]
        self.assertEqual(('CONFIGURED', 'codex-cli', 'gpt-6.3-astra', 'high'),
                         (candidate['status'], candidate['host'], candidate['model'], candidate['effort']))

    def test_mutations_validate_the_complete_proposed_state(self):
        self.add()
        self.add('claude', 'claude-code')
        self.vendor('assign', '--role', 'coder=codex:balanced', '--apply')
        good = json.loads(self.routing.read_bytes())
        bad = json.loads(self.routing.read_bytes())
        bad['vendors']['codex']['effort_map']['medium'] = 'invalid'
        self.routing.write_bytes(kit.encode(bad))
        self.assertIn('effort mapping', self.show()['reason'])
        before = self.routing.read_bytes(), self.backup.read_bytes()
        for verb, args in [
            ('add', ('--name', 'other', '--host', 'other', '--tier', 'fast=test')),
            ('update', ('--name', 'claude', '--tier', 'fast=custom-fast')),
            ('assign', ('--role', 'reviewer=claude:deep')),
        ]:
            with self.subTest(verb=verb):
                self.routing.write_bytes(before[0])
                self.backup.write_bytes(before[1])
                result = self.vendor(verb, *args, '--apply', code=1)
                self.assertIn('effort mapping', result['reason'])
                self.assertEqual(before, (self.routing.read_bytes(), self.backup.read_bytes()))

        bad = json.loads(kit.encode(good))
        bad['roles']['coder']['candidates'][0]['effort'] = 'invalid'
        self.routing.write_bytes(kit.encode(bad))
        before = self.routing.read_bytes(), self.backup.read_bytes()
        result = self.vendor('assign', '--role', 'reviewer=claude:deep', '--apply', code=1)
        self.assertIn('outside vocabulary', result['reason'])
        self.assertEqual(before, (self.routing.read_bytes(), self.backup.read_bytes()))
        self.vendor('assign', '--role', 'coder=codex:balanced', '--apply')
        self.assertEqual(good, json.loads(self.routing.read_bytes()))
        self.assertEqual('CONFIGURED', self.show()['status'])

    def test_invalid_recommended_efforts_block_routing(self):
        self.vendor('add', '--name', 'a', '--host', 'codex-cli', '--from-example', 'codex', '--apply')
        self.vendor('assign', '--role', 'coder=a:balanced', '--apply')
        good = self.routing.read_bytes()
        backup = self.backup.read_bytes()
        mutations = (
            ('add', ('--name', 'other', '--host', 'other', '--tier', 'fast=test')),
            ('update', ('--name', 'a', '--tier', 'fast=custom-fast')),
            ('assign', ('--role', 'helper=a:fast')),
        )
        for literal, reason in [
            (b'NaN', 'corrupt'),
            (b'Infinity', 'corrupt'),
            (b'-Infinity', 'corrupt'),
            (b'1e400', 'recommended effort'),
            (b'"invalid"', 'recommended effort'),
        ]:
            bad = good.replace(b'"frontier": "xhigh"', b'"frontier": ' + literal)
            self.assertNotEqual(good, bad)
            self.routing.write_bytes(bad)
            self.backup.write_bytes(backup)
            with self.subTest(literal=literal, verb='show'):
                row = self.show()
                self.assertEqual('UNBOUND', row['status'])
                self.assertIn(reason, row['reason'])
                self.assertEqual((bad, backup), (self.routing.read_bytes(), self.backup.read_bytes()))
            for verb, args in mutations:
                with self.subTest(literal=literal, verb=verb):
                    self.routing.write_bytes(bad)
                    self.backup.write_bytes(backup)
                    result = self.vendor(verb, *args, '--apply', code=1)
                    self.assertEqual('BLOCKED', result['status'])
                    self.assertIn(reason, result['reason'])
                    self.assertEqual((bad, backup), (self.routing.read_bytes(), self.backup.read_bytes()))

    def test_routing_write_rejects_overflow_in_metadata(self):
        self.add()
        self.vendor('assign', '--role', 'coder=codex:balanced', '--apply')
        bad = self.routing.read_bytes().replace(b'"schema_version": 1', b'"advisory": 1e400, "schema_version": 1')
        self.routing.write_bytes(bad)
        backup = self.backup.read_bytes()
        result = self.vendor('assign', '--role', 'helper=codex:fast', '--apply', code=1)
        self.assertEqual('BLOCKED', result['status'])
        self.assertTrue(result['reason'])
        self.assertEqual((bad, backup), (self.routing.read_bytes(), self.backup.read_bytes()))

    def test_show_requires_private_mode_without_changing_it(self):
        self.add()
        self.vendor('assign', '--role', 'coder=codex:balanced', '--apply')
        for mode, status in [(0o644, 'UNBOUND'), (0o600, 'CONFIGURED')]:
            with self.subTest(mode=oct(mode)):
                self.routing.chmod(mode)
                before = self.routing.read_bytes()
                row = self.show()
                self.assertEqual(mode, stat.S_IMODE(self.routing.stat().st_mode))
                self.assertEqual(before, self.routing.read_bytes())
                self.assertEqual(status, row['status'])
                if status == 'UNBOUND':
                    self.assertIn('0600', row['reason'])

    def test_vendor_apply_is_blocked_through_outer_updates(self):
        for fixture_type, fixture_kit in [
            (capture_fixture.UpdateTests, capture_fixture.k),
            (instruction_fixture.InstructionTests, instruction_fixture.k),
        ]:
            with self.subTest(update=fixture_type.__module__):
                fixture = fixture_type()
                self.addCleanup(fixture.doCleanups)
                fixture.setUp()
                self.root = fixture.root
                self.routing = self.root / kit.STATE / self.routing.name
                self.backup = self.routing.with_suffix('.json.bak')
                self.add()
                self.vendor('assign', '--role', 'coder=codex:balanced', '--apply')
                before = self.routing.read_bytes(), self.backup.read_bytes()
                results = {}
                core_write = fixture_kit.guarded_write
                core_apply = fixture_kit.apply

                def probe(phase):
                    result = self.run_vendor('assign', '--role', 'reviewer=codex:deep', '--apply')
                    results[phase] = result, (self.routing.read_bytes(), self.backup.read_bytes())

                def during_core(path, *args):
                    if path == self.root / 'docs/version.md':
                        probe('inside core write')
                    return core_write(path, *args)

                def after_core(*args):
                    result = core_apply(*args)
                    probe('after core apply')
                    return result

                with patch.object(fixture_kit, 'guarded_write', side_effect=during_core), \
                        patch.object(fixture_kit, 'apply', side_effect=after_core):
                    update = fixture.apply()
                self.assertEqual('APPLIED', update['status'])
                self.assertEqual({'inside core write', 'after core apply'}, set(results))
                for phase, (result, contents) in results.items():
                    with self.subTest(phase=phase):
                        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
                        self.assertIn('busy, retry', json.loads(result.stdout)['reason'])
                        self.assertEqual(before, contents)
                self.assertEqual(before, (self.routing.read_bytes(), self.backup.read_bytes()))
                self.vendor('assign', '--role', 'reviewer=codex:deep', '--apply')

    def test_unbound_and_rejected_assignments(self):
        self.assertIn('missing', self.show()['reason'])
        self.assertFalse(self.root.exists())
        self.add()
        self.vendor('assign', '--role', 'coder=codex:balanced', '--apply')
        before = self.routing.read_bytes()
        self.vendor('assign', '--role', 'coder=codex:balanced:invalid', '--apply', code=1)
        self.assertEqual(before, self.routing.read_bytes())
        for candidate, reason in [
            ({'vendor': 'unknown', 'tier': 'balanced'}, 'unknown vendor'),
            ({'vendor': 'codex', 'tier': 'balanced', 'effort': 'invalid'}, 'effort'),
        ]:
            with self.subTest(candidate=candidate):
                state = json.loads(before)
                state['roles']['coder']['candidates'] = [candidate]
                self.routing.write_text(json.dumps(state))
                row = self.show()
                self.assertEqual('UNBOUND', row['status'])
                self.assertIn(reason, row['reason'])

        state = json.loads(before)
        del state['vendors']['codex']['tiers']['balanced']
        self.routing.write_text(json.dumps(state))
        self.assertEqual('UNBOUND', self.show()['status'])
        self.assertIn('tier', self.show()['reason'])
        self.routing.write_bytes(b'{')
        self.assertEqual('UNBOUND', self.show()['status'])
        self.assertIn('corrupt', self.show()['reason'])

    def test_open_vendor_and_shared_lock(self):
        self.vendor('add', '--name', 'custom', '--host', 'other', '--tier', 'deep=custom-model', '--apply')
        before = self.routing.read_bytes()
        self.assertFalse(self.backup.exists())
        with (self.routing.parent / 'lock').open('r+') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = self.vendor('assign', '--role', 'reviewer=custom:deep', '--apply', code=1)
            self.assertIn('busy, retry', result['reason'])
        self.assertEqual(before, self.routing.read_bytes())
        self.assertFalse(self.backup.exists())
        self.vendor('assign', '--role', 'reviewer=custom:deep', '--apply')
        self.assertEqual('custom-model', self.show('reviewer')['candidates'][0]['model'])

    def test_installer_leaves_routing_state_alone(self):
        self.add()
        before = kit.signature(self.routing)
        package = self.base / 'package'
        package.mkdir()
        for version in ('1', '2'):
            data = version.encode()
            (package / 'sample').write_bytes(data)
            (package / 'release-manifest.json').write_bytes(kit.encode({
                'schema_version': 2, 'version': version, 'components': {'core': {}},
                'files': [{'component': 'core', 'path': 'sample', 'sha256': kit.digest(data)}],
            }))
            (package / 'checksums.sha256').write_text(''.join(
                f'{kit.digest(path.read_bytes())}  {path.name}\n'
                for path in (package / 'release-manifest.json', package / 'sample')
            ))
            plan = kit.plan(package, self.root)
            self.assertEqual({'sample', 'release-manifest.json', 'checksums.sha256'}, set(plan['files']))
            applied = kit.apply(package, self.root, [], plan['plan_id'])
            self.assertEqual('APPLIED', applied['status'])
            self.assertEqual(before, kit.signature(self.routing))
        tx = applied['transaction']
        kit.rollback(self.root, tx, kit.rollback_plan(self.root, tx)['plan_id'])
        self.assertEqual(before, kit.signature(self.routing))
        with self.assertRaisesRegex(ValueError, 'reserved release path'):
            kit.relative(f'{kit.STATE}/model-routing.json')


if __name__ == '__main__':
    unittest.main()
