"""T48 B1: plan-critique prices easier routes in a separate pass and diagnoses whether its rounds converge."""
import re, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / 'skills/plan/plan-critique/SKILL.md'
ROUTES = ROOT / 'skills/plan/plan-critique/references/easier-routes.md'


def flat(text):
    return ' '.join(text.split())


class CritiqueConvergenceAndRoutes(unittest.TestCase):
    def test_easier_routes_reference_keeps_its_discipline(self):
        self.assertTrue(ROUTES.is_file(), 'plan-critique needs references/easier-routes.md')
        text = flat(ROUTES.read_text())
        for phrase in ('outcome held fixed', '`within`', '`relaxes`', 'Quote the line', 'Removes', 'Gives up',
                       'how often', 'Saving', 'No loss, no route', 'dead weight', 'prices and never decides',
                       'file:line', 'at most eight', 'routes: 0', 'declined', 'goes back to the owner'):
            self.assertIn(phrase, text)

    def test_skill_runs_the_routes_pass_instead_of_a_clause(self):
        text = flat(SKILL.read_text())
        self.assertIn('references/easier-routes.md', text)
        self.assertNotIn('also price what the plan could drop and what each cut would lose', text)

    def test_rounds_are_diagnosed_for_convergence(self):
        text = SKILL.read_text()
        m = re.search(r'^## 5\. Rounds and stop$(.*?)(?=^## |\Z)', text, re.M | re.S)
        self.assertIsNotNone(m)
        rule = flat(m.group(1))
        for phrase in ('`decision`', '`completeness`', '`wording`', '`seam`', 'Convergence: r',
                       'seam share', 'churning', 'No scenario, no finding', "target section's own register"):
            self.assertIn(phrase, rule)
        fmt = flat(text[text.index('Each finding returns in a fixed format'):text.index('**Blocking** =')])
        for field in ('scenario:', 'class:', 'provenance:', '`plan` means'):
            self.assertIn(field, fmt)


if __name__ == '__main__':
    unittest.main()
