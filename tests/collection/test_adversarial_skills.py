"""Adversarial review skills (T38): colosseum, debate, court and the adversarial entry skill.

Checks that each skill is user-invoked, points to the shared core instead of restating it, and carries the elements
that make its mode distinct; that the core holds the ten shared rules; and that receiving-code-review escalates a
disputed finding to court.
"""
import json, re, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CORE = ROOT / 'ai-factory' / 'adversarial-core.md'
MODES = ('colosseum', 'debate', 'court', 'adversarial')


def flat(path):
    return ' '.join(Path(path).read_text().split())


def frontmatter(name):
    text = (ROOT / 'skills' / name / 'SKILL.md').read_text()
    m = re.match(r'^---\n(.*?)\n---\n', text, re.S)
    if not m: raise AssertionError(f'{name}: no frontmatter')
    return m.group(1)


def skill(name):
    return flat(ROOT / 'skills' / name / 'SKILL.md')


class AdversarialSkills(unittest.TestCase):
    def assert_manual_policy(self, text):
        blocks = re.findall(
            r'(?m)^policy:[ \t]*(?:#[^\n]*)?\n((?:[ \t]+[^\n]*\n|#[^\n]*\n|\n)*)',
            text + '\n',
        )
        self.assertEqual(len(blocks), 1, 'Expected one top-level policy mapping')
        children = [
            line for line in blocks[0].splitlines()
            if line.strip() and not line.lstrip().startswith('#')
        ]
        self.assertTrue(children, 'Expected children under policy')
        self.assertTrue(all(line.startswith('  ') for line in children), 'Expected two-space indentation')
        settings = [
            line for line in children
            if re.match(r'^  allow_implicit_invocation[ \t]*:', line)
        ]
        self.assertEqual(len(settings), 1, 'Expected one direct allow_implicit_invocation key')
        self.assertRegex(
            settings[0],
            r'^  allow_implicit_invocation[ \t]*:[ \t]+false(?:[ \t]+#.*)?[ \t]*$',
        )

    def test_manual_policy_rejects_nested_or_duplicate_keys(self):
        nested = '  extra:\n    allow_implicit_invocation: false\n'
        direct = '  allow_implicit_invocation: false\n'
        self.assert_manual_policy('policy:\n' + nested + direct)
        for children in (
            nested,
            '  allow_implicit_invocation: true\n' + nested,
            ' extra:\n  allow_implicit_invocation: false\n',
            direct + direct,
        ):
            with self.subTest(children=children), self.assertRaises(AssertionError):
                self.assert_manual_policy('policy:\n' + children)

    def test_user_invoked_skills_disable_codex_implicit_invocation(self):
        skills = ROOT / 'skills'
        for path in sorted(skills.rglob('SKILL.md')):
            if path.relative_to(skills).parts[0] == 'synced':
                continue
            frontmatter = re.match(r'^---\n(.*?)\n---\n', path.read_text(), re.S)
            if not frontmatter or not re.search(
                r'(?m)^disable-model-invocation:[ \t]+true[ \t]*(?:#.*)?$',
                frontmatter.group(1),
            ):
                continue
            policy = path.parent / 'agents' / 'openai.yaml'
            with self.subTest(skill=path.relative_to(skills)):
                self.assertTrue(policy.is_file(), f'Missing {policy.relative_to(ROOT)}')
                self.assert_manual_policy(policy.read_text())

    def test_each_skill_exists_is_user_invoked_and_links_the_core(self):
        for name in MODES:
            fm = frontmatter(name)
            self.assertRegex(fm, rf'(?m)^name: {name}$', name)
            self.assertRegex(fm, r'(?m)^disable-model-invocation: true$', name)
            desc = re.search(r'(?m)^description: (.+)$', fm).group(1)
            self.assertNotRegex(desc, r'(?i)trigger', name)  # human-facing one-liner, no trigger list
            self.assertIn('](../../ai-factory/adversarial-core.md)', skill(name), name)

    def test_core_links_resolve_from_each_skill(self):
        for name in MODES:
            base = ROOT / 'skills' / name
            for link in re.findall(r'\]\(([^)#]+)(?:#[^)]*)?\)', (base / 'SKILL.md').read_text()):
                if '://' in link: continue
                self.assertTrue((base / link).resolve().exists(), f'{name}: {link}')

    def test_colosseum_one_winner_and_swap(self):
        s = skill('colosseum')
        self.assertIn('exactly one winner', s)
        self.assertIn('both orders', s)
        self.assertRegex(s, r'orders disagree → the bout is a \*\*tie\*\*')
        self.assertIn('round-robin', s)
        self.assertIn('knockout', s)
        self.assertIn('cost per candidate', s)
        self.assertRegex(s, r'Each losing candidate gets the reason it lost')
        self.assertIn('no fixed cap', s)

    def test_colosseum_size_budget_by_model_cost(self):
        # Owner 29.11: no fixed cap, but tokens run out, so the default budget depends on model cost.
        s = skill('colosseum')
        for line in ('up to 4 candidates', 'up to 8 candidates', 'up to 6 candidates'):
            self.assertIn(line, s)
        for choice in ('shortlist', 'screening', 'confirm the full N explicitly'):
            self.assertIn(choice, s)
        self.assertIn('never merges or rewrites a candidate', s)

    def test_debate_finalizer_is_not_a_judge_and_lists_dissent(self):
        s = skill('debate')
        self.assertIn('The **finalizer is not a judge**', s)
        self.assertIn('**dissent**', s)
        self.assertIn('**open points**', s)
        self.assertIn('no decision → owner', s)
        self.assertRegex(s, r'merge positions or go beyond them')
        self.assertRegex(s, r'two or more \*\*advocates\*\*')
        self.assertRegex(s, r'raise the number of advocates or rounds')

    def test_court_rules_per_charge_under_precedence_with_burden(self):
        s = skill('court')
        for ruling in ('**proven**', '**not proven**', '**dismissed**'):
            self.assertIn(ruling, s)
        self.assertIn('**required fix**', s)
        self.assertIn('burden of proof is on the prosecution', s)
        order = [s.index(x) for x in ('**Owner decisions**', '**Written requirements and contracts**',
                                       '**Skill and kit rules**', '**General best practice**')]
        self.assertEqual(order, sorted(order), 'law precedence order')
        self.assertIn('admissible only with a cited primary source', s)
        self.assertRegex(s, r'law: +level <1-4>')
        self.assertRegex(s, r'evidence: +<file:line')

    def test_entry_skill_picks_chains_and_reads_by_real_path(self):
        s = skill('adversarial')
        for name in ('colosseum', 'debate', 'court'):
            self.assertIn(f'](../{name}/SKILL.md)', s)
        self.assertIn('## 1. Pick the mode', s)
        self.assertIn('## 4. Chain on request', s)
        self.assertIn('Chain only when the user asks', s)
        self.assertIn('User-invoked skills cannot invoke each other', s)
        self.assertRegex(s, r'real location .*agent entry\]\(\.\./\.\./rules/agent-entry\.md\) §5')
        self.assertIn('colosseum → court', s)
        self.assertIn('debate → court', s)

    def test_core_holds_the_ten_rules_with_sources(self):
        c = flat(CORE)
        rules = re.findall(r'(?m)^(\d+)\. \*\*([^*]+)\*\*', CORE.read_text())
        self.assertEqual([int(n) for n, _ in rules], list(range(1, 11)))
        names = [t for _, t in rules]
        for word in ('Baseline first', 'Clean, separate contexts', 'Rubric before arguments', 'Evidence rule',
                     'Anonymity and length cap', 'Position swap', 'Rounds, stop and position change', 'Accounting',
                     'Owner escalation', 'Cost line before launch'):
            self.assertTrue(any(n.startswith(word) for n in names), word)
        self.assertIn('An uncited claim weighs zero', c)
        self.assertIn('the run is **BLOCKED**', c)
        self.assertIn('never counted as agreement', c)
        self.assertIn('The user may raise the number of rounds and of participants', c)
        self.assertIn('## Closer selection', c)
        self.assertIn('install nothing', c)
        # every [Sn] cited in the core or a skill names a listed source
        listed = set(re.findall(r'(?m)^- (S\d+)\. ', CORE.read_text()))
        for text in [c] + [skill(n) for n in MODES]:
            for group in re.findall(r'\[(S\d+(?:, S\d+)*)\]', text):
                self.assertTrue(set(group.split(', ')) <= listed, group)
        for rule in re.split(r'(?m)^\d+\. ', CORE.read_text().split('## The ten rules')[1].split('## Closer')[0])[1:]:
            self.assertRegex(rule, r'\[S\d+|\]\(\.\./rules/', 'each rule cites a source or a kit rule')

    def test_receiving_code_review_escalates_disputes_to_court(self):
        s = flat(ROOT / 'skills' / 'arch' / 'receiving-code-review' / 'SKILL.md')
        self.assertIn('](../../court/SKILL.md)', s)
        self.assertIn('If the dispute persists', s)

    def test_packaging_declares_the_new_files(self):
        additions = {r['destination'] for r in json.loads((ROOT / 'provenance/authorized-additions.json').read_text())['files']}
        registry = {r['id']: r for r in json.loads((ROOT / 'provenance/skill-registry.json').read_text())['skills']}
        manifest = {r['path'] for r in json.loads((ROOT / 'release-manifest.json').read_text())['files']}
        for name in MODES:
            path = f'skills/{name}/SKILL.md'
            self.assertIn(path, additions)
            self.assertIn(path, manifest)
            self.assertEqual(registry[name]['path'], path)
            self.assertEqual(registry[name].get('provenance'), 'authorized-additions.json')
        self.assertIn('ai-factory/adversarial-core.md', additions)
        self.assertIn('ai-factory/adversarial-core.md', manifest)


if __name__ == '__main__':
    unittest.main()
