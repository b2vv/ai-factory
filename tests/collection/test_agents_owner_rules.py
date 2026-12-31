"""Check that a fresh checkout carries the repository's owner rules."""
import json
import re
import shlex
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class AgentsOwnerRulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.instructions = (ROOT / "AGENTS.md").read_text(encoding="utf-8")

    def subsection(self, title):
        owner_rules = re.search(
            r"^## Owner working rules\n(.*?)(?=^## |\Z)",
            self.instructions,
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(owner_rules, "Missing Owner working rules")
        subsection = re.search(
            rf"^### {re.escape(title)}\n(.*?)(?=^### |\Z)",
            owner_rules.group(1),
            re.MULTILINE | re.DOTALL,
        )
        self.assertIsNotNone(subsection, f"Missing subsection: {title}")
        return subsection.group(1)

    def assert_obligations(self, rules, obligations):
        for obligation in obligations:
            with self.subTest(obligation=obligation):
                self.assertIn(obligation, rules)

    def test_language(self):
        self.assert_obligations(self.subsection("Language"), (
            "Reply to the owner only in Ukrainian",
            "in chat, questions and summaries",
            "Use English for all project work",
            "new and revised text",
            "in code, comments, docs, task records, commit messages, skills, prompts and subagent working files",
            "Use Ukrainian in project files only for quoted owner words or evaluation inputs",
            "Keep existing Ukrainian records as history",
        ))

    def test_tests_before_landing(self):
        self.assert_obligations(self.subsection("Tests before landing"), (
            "Before any merge or commit into `main`, run the tests of every changed module",
            "`python3 -B tools/run_tests.py --changed main`",
            "There is no full run, also not before a push or a release",
            "The configured pre-merge hook may run the command",
            "Land only when the tests pass",
            "A blocked run or a run that tested nothing is not a pass",
            "Close the task and archive its records only after its tested code is in `main`",
            "Record the landed SHA from Git",
            "by running `git rev-parse HEAD` right after the merge",
            "Never type the SHA by hand",
            "`tools/task_archive.py check` is an advisory check for archive readiness",
            "does not parse commit SHAs",
            "These rules apply to GitHub, GitLab and Bitbucket projects",
        ))

    def test_closing_permission(self):
        self.assertEqual(self.subsection("Closing check").strip(),
                         "On 2026-12-31 the owner gave standing permission to start one fresh checker "
                         "without asking at the end of a planned task when no fresh agent performs the final review. "
                         "Keep any assigned reviewer. The checker never replaces that reviewer.")

    def test_codex_workflow(self):
        self.assert_obligations(self.subsection("Code and critique on Codex"), (
            "Use `codex exec` for coding, plan critique, review and verification",
            "Use only `codex exec` for all Codex work",
            "Keep the Codex Desktop queue and app-server proxy out of this workflow",
            "A fresh coder writes each implementation and fix round",
            "`coder` (balanced tier, medium effort)",
            "`reviewer` (deep tier, high effort)",
            "[Codex profile](ai-factory/vendors/codex.json)",
            "Always close stdin",
            "Give each run its own working file",
            "check within minutes that it is filling",
            "Never use a broad `pkill codex`",
            "Claude orchestrates the work",
            "writes briefs, reads results and decides",
            "A cheap Claude subagent may do mechanical bookkeeping only",
        ))

    def test_codex_commands_match_shipped_profile(self):
        role_lines = self.subsection("Code and critique on Codex").splitlines()
        profile = json.loads(
            (ROOT / "ai-factory/vendors/codex.json").read_text(encoding="utf-8")
        )
        for role, tier, model, effort in (
            ("Coder", "balanced", "gpt-6.2-sol", "medium"),
            ("Critic or verifier", "deep", "gpt-6.3-astra", "high"),
        ):
            with self.subTest(role=role):
                self.assertEqual(model, profile["tiers"][tier])
                self.assertEqual(effort, profile["effort_map"][effort])
                self.assertIn(effort, profile["efforts"])
                command = (
                    f"codex exec -m {model} -c model_reasoning_effort={effort}"
                    ' --sandbox workspace-write "<prompt>" < /dev/null'
                )
                self.assertIn(f"- {role} uses `{command}`.", role_lines)
                launch_prefix = [
                    token.replace("<model>", model).replace("<effort>", effort)
                    for token in profile["launch_template"]
                ]
                self.assertEqual(shlex.split(command)[:6], launch_prefix)

    def test_antigravity_research_and_fallback(self):
        self.assert_obligations(self.subsection("Research and fallback on Antigravity"), (
            "only in print mode with stdin closed",
            "give each run its own working file",
            "Never use its interactive mode or `--dangerously-skip-permissions`",
            "First-pass researcher",
            '--settings "<run-settings>" < /dev/null',
            "Use `--settings` to allow reads only of the kit skills and the dedicated folder for this run under `.scratch`. Save the answer in that folder.",
            "--mode plan",
            "a brief that holds no private content",
            "Check its main claims against primary sources",
            "Fallback coder, on probation",
            "only after a Codex coder run refuses",
            "The usual Codex verifier reviews the result",
            "Never use `agy` as a critic or verifier",
            "check `agy usage` before a run",
        ))

    def test_commit_messages_point_to_shared_rule(self):
        self.assert_obligations(self.subsection("Commit messages"), (
            "Task commits follow [`rules/agent-entry.md`](rules/agent-entry.md) §8",
            "Non-task commits keep their usual form",
        ))

    def test_no_absolute_home_paths(self):
        self.assertNotRegex(self.instructions, r"/(?:Users|home)/")


if __name__ == "__main__":
    unittest.main()
