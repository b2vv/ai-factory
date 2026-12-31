"""Check that each rule is reachable at its operational anchor."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENTRY = "rules/agent-entry.md"
TASK = "ai-factory/task-continuation.md"
CHECKPOINT = "ai-factory/pre-code-checkpoint.md"
MODELS = "ai-factory/models.md"
ONBOARDING = "ai-factory/onboarding.md"
HANDOFF = "ai-factory/review-handoff.md"
COVERAGE = "ai-factory/reference/review-handoff/coverage.md"
WORKFLOW = "ai-factory/workflow.md"
PROMPT = "prompts/coder.md"
SPEC = "skills/deliver/implement-spec/SKILL.md"
IMPLEMENT = "skills/deliver/implement/SKILL.md"
TRIAGE = "skills/deliver/triage/SKILL.md"
SHIP_HANDOFF = "skills/ship/handoff/SKILL.md"
SHIP_REPORT = "skills/ship/ship-report/SKILL.md"
AGENDA = "skills/plan/cto-agenda/SKILL.md"
REVIEW = "skills/arch/code-review/SKILL.md"
LEDGER = "rules/subagent-orchestration-ledger.md"

A_HEADING = "1.2 Match added work to READY scope"
ENTRY_HEADINGS = (
    "AGENTS.md — entry point for `~/.agents`",
    "Where things live",
    "🔴 Rules that must take effect **before** loading any skill",
    "1. A subagent writes progress to its own file",
    "1.1 Bind the role before launch",
    "2. A silent agent is not a clean agent",
    "3. Resume a prior task when the user asks to continue",
    "4. Retrieve earlier conversation context when needed",
    "5. Open a skill's relative links from its real location",
    "6. Small work leaves a record",
    "7. Projects on the dashboard publish their status",
    "8. Commit message format",
    "How to add a rule",
)
HEADING = re.compile(r"^(#{1,6}) (.+)$", re.M)
LINK = re.compile(r"\[[^\]\n]+\]\(([^)\n]+)\)")
RETIRED = re.compile(
    r"^ {0,3}(?P<fence>(?P<marker>[`~])(?P=marker){2,})[^\n]*\n"
    r".*?(?:^ {0,3}(?P=fence)(?P=marker)*[ \t]*$|\Z)|<!--.*?(?:-->|\Z)",
    re.M | re.S,
)


def body(text):
    return text.split("---", 2)[2].strip() if text.startswith("---\n") else text.strip()


def section(text, title):
    text = RETIRED.sub("", body(text))
    headings = list(HEADING.finditer(text))
    if title is None:
        return text[:next((h.start() for h in headings if len(h[1]) > 1), len(text))]
    for index, heading in enumerate(headings):
        if heading[2] == title:
            end = next((h.start() for h in headings[index + 1:] if len(h[1]) <= len(heading[1])), len(text))
            return text[heading.end():end]
    return ""


def normalize(text):
    return " ".join(text.split())


def live_block(text, prefix):
    return next((normalize(p) for p in re.split(r"\n\s*\n", text) if p.strip().startswith(prefix)), "")


def line(text, prefix):
    return next((normalize(row) for row in text.splitlines() if row.startswith(prefix)), "")


def slug(title):
    return re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-")


def links(text, source, target, fragment=""):
    path = ROOT / target
    for url in LINK.findall(text):
        relative, _, anchor = url.partition("#")
        if anchor != fragment or (ROOT / source).parent.joinpath(relative).resolve() != path.resolve():
            continue
        contents = path.read_text(encoding="utf-8")
        if not anchor or f'<a id="{anchor}">' in contents or any(
            slug(h[2]) == anchor for h in HEADING.finditer(contents)
        ):
            return True
    return False


def contains(text, *phrases):
    return all(phrase in text for phrase in phrases)


def before(text, first, second):
    text = normalize(text)
    return bool(first and second and first in text and second in text and text.index(first) < text.index(second))


def channels(files):
    def at(path, heading):
        return section(files[path], heading)

    entry = at(ENTRY, A_HEADING)
    task = at(TASK, "Checkpoint and reset offer")
    precode = at(CHECKPOINT, None)
    launch = at(MODELS, "Route and fallback at launch")
    binding = at(MODELS, "Bindings and level of confirmation")
    selection = at(ONBOARDING, "Check applicability")
    pending = at(HANDOFF, "The next action that must not be lost")
    handoff = at(SHIP_HANDOFF, "What it holds")
    package = at(HANDOFF, "Handoff package")
    review = at(REVIEW, "4. Spawn both sub-agents in parallel")
    comparison = at(WORKFLOW, "Compare the candidate with its base")
    steps = at(SPEC, "Steps")
    implement = at(IMPLEMENT, None)
    implement_selection = live_block(implement, "Apply")
    triage = line(at(TRIAGE, "Triage a specific issue or PR"), "3. **Verify the claim.**")
    agenda = live_block(at(AGENDA, "4. Separate human decisions"), "Apply the")
    q = line(task, "- **Open questions")
    d = line(task, "- **Dashboard publication")
    wave = live_block(launch, "For an implementer wave")
    serial = live_block(steps, "**Branch decision.**")
    ignored = line(at(SHIP_HANDOFF, "Where it goes"), "- **Git must ignore the file")
    contracts = live_block(at(PROMPT, None), "**Contract gaps and decisions.**")
    shared = live_block(review, "In both packets")
    direct = live_block(review, "For direct packets")
    coverage = at(HANDOFF, "Final-review coverage and ADR decisions")
    trigger = live_block(coverage, "Before dispatch or direct final review")
    integrity = line(at(COVERAGE, "Review questions"), "| Doc integrity |")
    vault = line(at(SHIP_REPORT, "Home"), "Put the report")
    return {
        "A": ([h[2] for h in HEADING.finditer(files[ENTRY])] == [
            *ENTRY_HEADINGS[:5], A_HEADING, *ENTRY_HEADINGS[5:]
        ] and len(entry.split()) <= 60 and contains(
            live_block(entry, "Before starting or assigning"), "starting or assigning", "research producing an extra deliverable", "READY",
            "checkpoint", "Bounded pricing", "remain proposals", "linked subtask", "re-critique")),
        "Q": contains(q, "proposed idea", "decision needed", "asked (reference)", "owner deferred",
                      "revisit condition", "settled", "same reply", "by the next checkpoint",
                      "first due unasked", "options", "cost", "recommendation", "show the rest",
                      "genuine pause", "unrelated work") and
             links(agenda, AGENDA, TASK, "checkpoint-and-reset-offer") and
             links(line(handoff, "6. **Open questions"), SHIP_HANDOFF, TASK, "checkpoint-and-reset-offer") and
             "temporary-directory fallback" in line(handoff, "6. **Open questions"),
        "I": contains(line(precode, "| Scope and acceptance |"), "authorized enumeration source",
                      "observed omissions", "owner additions", "exclusions with reasons", "unknown",
                      "options before expanding"),
        "B": contains(live_block(binding, "For reviewers"), "dated host evidence", "clean context",
                      "scoped packet", "gate", "preserve", "reopen"),
        "L": contains(wave, "bounded result path", "controller disposition", "reviewers retain") and
             all(re.search(rf"\b{code}\b", wave) for code in (
                 "DONE", "DONE_WITH_CONCERNS", "NEEDS_CONTEXT", "BLOCKED")) and
             all(links(wave, MODELS, LEDGER, fragment) for fragment in (
                 "2-implementer-status-protocol-4-codes--controller-response",
                 "3-brief-file-handoff-artifacts-as-files-not-inline-text")),
        "M": contains(line(precode, "| Scoped impact |"), "resolved instruction and skill paths",
                      "native discovery", "file fallback", "mapped ADR and rule sources",
                      "propose", "manifest", "mandatory stop"),
        "W": contains(serial, "explicit isolation authority", "owned cleanup scope", "foreign",
                      "main-repository task branch", "one writer at a time", "first ticket commit", "first merge",
                      "Skip worktree creation, branch merges and cleanup", "coder brief", "TDD",
                      "review", "fixes", "close") and before(steps, serial, "3. Create the integration branch"),
        "T": contains(live_block(selection, "**Heavy checks.**"), "evidence level", "transitive effects",
                      "authority", "exclusive slot", "BLOCKED", "required gate") and
             links(implement_selection, IMPLEMENT, ONBOARDING, "checks") and
             all(before(implement, implement_selection, command) for command in (
                 'Call the Skill tool with "tdd"', "Run typechecking regularly")) and
             links(triage, TRIAGE, ONBOARDING, "checks") and
             all(before(triage, "#checks)", command) for command in (
                 "For a bug, reproduce", "For a PR, confirm")),
        "H": contains(live_block(precode, "**Graph use.**"), "verified route", "scope",
                      "registration or refresh", "permission", "backup", "exclusive window",
                      "post-check", "use files") and
             links(live_block(precode, "**Graph use.**"), CHECKPOINT, "ai-factory/crg.md", "skill-runtime-contract"),
        "N": contains(ignored, "Before writing", "git check-ignore", "tell the user", "do not write into the tracked tree",
                      "do not edit", "use the fallback") and
             contains(normalize(at(SHIP_HANDOFF, "Where it goes")), "source of truth", "goes only to the file", "no link"),
        "C": contains(contracts, "Read the contract cold", "batch owner-only gaps", "stop on contradictions",
                      "small decisions", "affected factual updates", "existing journal") and
             before(files[PROMPT], contracts, "- R1:") and "\nversion 4\n" in files[PROMPT],
        "F": contains(live_block(pending, "**Repeat work.**"), "failed check", "new evidence",
                      "partial retry", "completed fix round", "owner decision reference",
                      "two cycles without progress", "one automatic completed round"),
        "R": contains(shared, "pinned request", "promise × route", "success commands", "verbatim",
                      "coordinates", "both axes", "own reruns", "reused evidence", "BLOCKED",
                      "before and after", "model and effort", "zero findings") and
             links(shared, REVIEW, HANDOFF, "reviewer-contract") and "skip the Spec sub-agent" in review,
        "G": contains(line(pending, "| QA and landing |"), "candidate/base", "reviewed staged scope",
                      "hook effects", "integrated/live evidence", "hold", "actual tip",
                      "after merge", "incoming ADR") and
             links(live_block(comparison, "Record the target ref"), WORKFLOW, HANDOFF, "pending-next-action"),
        "V": contains(vault, "target", "current authority", "local source rules", "pending fallback",
                      "verified result") and
             links(vault, SHIP_REPORT, ONBOARDING, "obsidian-verification-and-agreed-synchronization"),
        "X": contains(trigger, "Before dispatch or direct final review, read the") and
             links(trigger, HANDOFF, COVERAGE) and
             contains(integrity, "anti-pattern references", "four fields", "accessibility labels",
                      "reading path in a skill") and
             links(integrity, COVERAGE, "ai-factory/reference-anti-patterns.md", "the-4-field-template"),
        "D": contains(d, "enrolled primary task", "kit.py project status --apply", "kit.py project queue --apply",
                      "APPLIED", "task index", "partial failure", "refusal reason", "pending own commit",
                      "after the commit", "empty queue", "HEAD") and links(d, TASK, "docs/dashboard-status.md"),
        "K": contains(direct, "before final approval") and
             links(direct, REVIEW, HANDOFF, "handoff-package") and
             contains(line(package, "- For direct packets"), "codify result", "no-candidate",
                      "missing", "unresolved drafts", "owner decision", "before commit") and
             links(line(package, "- For direct packets"), HANDOFF, WORKFLOW, "integrating-adr-checks-into-subsequent-tasks"),
    }


def move_after(text, start, end, destination):
    left = text.index(start)
    right = text.index(end, left)
    block = text[left:right]
    remainder = text[:left] + text[right:]
    return remainder + "\n" + block if destination is None else remainder.replace(destination, block + destination, 1)


def move_sentence_before(text, opening, destination):
    match = re.search(rf"{re.escape(opening)}[^\n]*?\.(?=[ \t])", text)
    if match is None:
        return text
    sentence = match[0]
    remainder = text[:match.start()] + text[match.end():].lstrip(" \t")
    return remainder.replace(destination, sentence + " " + destination, 1)


class ChannelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = {path: (ROOT / path).read_text(encoding="utf-8") for path in (
            ENTRY, TASK, CHECKPOINT, MODELS, ONBOARDING, HANDOFF, COVERAGE, WORKFLOW, PROMPT, SPEC,
            IMPLEMENT, TRIAGE, SHIP_HANDOFF, SHIP_REPORT, AGENDA, REVIEW,
        )}

    def test_live_channels(self):
        for finding, present in channels(self.files).items():
            with self.subTest(finding=finding):
                self.assertTrue(present)

    def test_each_shortcut_breaks_only_its_channel(self):
        original = channels(self.files)
        if not all(original.values()):
            self.skipTest("isolated mutations require all live channels")
        replacements = {
            "A": (ENTRY, "Before starting or assigning", "> Before starting or assigning"),
            "Q": (TASK, "- **Open questions", "> - **Open questions"),
            "I": (CHECKPOINT, "authorized enumeration source", "existing filenames"),
            "B": (MODELS, "dated host evidence", "configured pair"),
            "L": (MODELS, "bounded result path", "raw transcript"),
            "M": (CHECKPOINT, "resolved instruction and skill paths", "logical skill names"),
            "H": (CHECKPOINT, "exclusive window", "available window"),
            "N": (SHIP_HANDOFF, "do not write into the tracked tree", "write into the tracked tree"),
            "C": (PROMPT, "**Contract gaps and decisions.**", "> **Contract gaps and decisions.**"),
            "F": (HANDOFF, "partial retry", "automatic round"),
            "R": (REVIEW, "#reviewer-contract", "#final-review-coverage-and-adr-decisions"),
            "G": (WORKFLOW, "[QA and landing row](review-handoff.md#pending-next-action)",
                  "[QA and landing row](review-handoff.md#delivery-state)"),
            "V": (SHIP_REPORT, "#obsidian-verification-and-agreed-synchronization", "#checks"),
            "X": (COVERAGE, "reading path in a skill", "mention in release notes"),
            "D": (TASK, "kit.py project queue --apply", "kit.py project queue"),
            "K": (REVIEW, "For direct packets", "> For direct packets"),
        }
        for finding in original:
            with self.subTest(finding=finding):
                mutant = dict(self.files)
                if finding == "W":
                    mutant[SPEC] = move_after(mutant[SPEC], "**Branch decision.**", "3. Create", None)
                elif finding == "T":
                    mutant[IMPLEMENT] = move_after(mutant[IMPLEMENT], "Apply the", 'Call the Skill tool with "tdd"',
                                                   'Once done, call the Skill tool')
                else:
                    path, old, new = replacements[finding]
                    self.assertIn(old, mutant[path])
                    mutant[path] = mutant[path].replace(old, new, 1)
                self.assertEqual({key for key, present in channels(mutant).items() if not present}, {finding})

    def test_review_regressions_break_only_their_channel(self):
        implement = self.files[IMPLEMENT]
        triage = self.files[TRIAGE]
        models = self.files[MODELS]
        selection = "Apply the [check selection]"
        paragraph_end = r".*?(?=\n[ \t]*\n|\Z)"
        retired_binding = re.sub(
            r"^For reviewers,\s+record\s+dated\s+host\s+evidence" + paragraph_end,
            r"```md\n\n\g<0>\n\n```", models, count=1, flags=re.M | re.S,
        )
        missing_done = re.sub(
            r"^For\s+an\s+implementer\s+wave," + paragraph_end,
            lambda match: re.sub(r"(\brequire)\s+DONE,\s+", r"\1 ", match[0], count=1),
            models, count=1, flags=re.M | re.S,
        )
        selection_start = implement.index(selection)
        selection_end = implement.index("\n\n", selection_start)
        selection_paragraph = implement[selection_start:selection_end]
        cases = (
            ("wrong coverage page", "X", HANDOFF,
             self.files[HANDOFF].replace("reference/review-handoff/coverage.md", "reference/review-handoff/package.md")),
            ("missing coverage trigger", "X", HANDOFF,
             self.files[HANDOFF].replace("Before dispatch or direct final review", "After dispatch")),
            ("typechecking first", "T", IMPLEMENT, move_after(
                implement, "Run typechecking regularly", "Once done", selection)),
            ("PR command first", "T", TRIAGE, move_sentence_before(
                triage, "For a PR, confirm", selection)),
            ("bug reproduction first", "T", TRIAGE, move_sentence_before(
                triage, "For a bug, reproduce", selection)),
            ("description only", "T", IMPLEMENT,
             implement.replace(selection_paragraph + "\n\n", "", 1).replace(
                 "a set of tickets.", "a set of tickets. " + selection_paragraph, 1)),
            ("retired binding example", "B", MODELS, retired_binding),
            ("missing DONE", "L", MODELS, missing_done),
        )
        for name, finding, path, content in cases:
            with self.subTest(name=name):
                self.assertNotEqual(content, self.files[path])
                mutant = {**self.files, path: content}
                self.assertEqual({key for key, present in channels(mutant).items() if not present}, {finding})
