"""T48 steps 1-5: critique stop rule, read-raw, handoff file beside the task record, writer gap triage, derived decisions,
friction notes and idea parking."""
import re, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def flat(path):
    return ' '.join((ROOT / path).read_text().split())


class ReviewLoopAndHandoff(unittest.TestCase):
    def test_plan_critique_has_a_stop_rule_and_read_raw(self):
        text = (ROOT / 'skills/plan/plan-critique/SKILL.md').read_text()
        m = re.search(r'^## 5\. Rounds and stop$(.*?)(?=^## |\Z)', text, re.M | re.S)
        self.assertIsNotNone(m, 'plan-critique needs a "Rounds and stop" section')
        rule = ' '.join(m.group(1).split()).lower()
        for phrase in ('no blocking finding is open', 'no new cited evidence', 'adversarial-core.md', 'court/skill.md',
                       'recorded rejection', 'critiqued ×k, 0 blocking open', 'critique overridden by',
                       'read raw', 'does not paraphrase'):
            self.assertIn(phrase, rule)
        self.assertIn('what each cut would lose', text)
        # The rule sits before the appended adaptation block, which must stay the file's tail.
        self.assertLess(text.index('## 5. Rounds and stop'), text.index('## Clean critic input'))

    def test_handoff_writes_one_ignored_file_beside_the_primary_record(self):
        text = flat('skills/ship/handoff/SKILL.md')
        for phrase in ('primary task record', 'review-handoff.md#pending-next-action', 'One file under `.scratch/handoff/`',
                       'git check-ignore', 'The handoff text goes only to the file', 'no `Handoff` section',
                       '`<temporary folder>/<project name>/<handoff file>`',
                       'name of the project root folder', 'name of the current folder', 'the full path', 'may not survive a reboot', 'update it in place', 'Stop point', 'exactly one',
                       'never marks work done', 'Redact secrets', 'Suggested skills'):
            self.assertIn(phrase, text)
        self.assertNotIn('ative handoff', text)
        # How the next session finds the file.
        self.assertIn('A file under `.scratch/handoff/` at the project root, else in `<temporary folder>/<project name>/`',
                      flat('rules/agent-entry.md'))
        self.assertRegex(flat('ai-factory/task-continuation.md'),
                         '`.scratch/handoff/`, which Git ignores; .*`<temporary folder>/<project name>/`. Look for it in that order')

    def test_workflow_records_gaps_and_derived_decisions(self):
        text = flat('ai-factory/workflow.md')
        for phrase in ('reads the contract cold', 'go back as one batch', 'stops the work as a planning defect',
                       'did not ask for, including those below the ADR threshold', 'checks that list against the diff',
                       'hard to find', 'becomes a doc fix'):
            self.assertIn(phrase, text)

    def test_ideas_are_parked_in_the_existing_index(self):
        text = (ROOT / 'ai-factory/task-continuation.md').read_text()
        m = re.search(r'^## Parking an idea$(.*?)(?=^## |\Z)', text, re.M | re.S)
        self.assertIsNotNone(m)
        rule = ' '.join(m.group(1).split())
        for phrase in ('existing task index', 'outlives the link', 'Parking authorizes nothing', "owner's go-ahead",
                       'no mapped task index', 'second tracker'):
            self.assertIn(phrase, rule)


if __name__ == '__main__':
    unittest.main()
