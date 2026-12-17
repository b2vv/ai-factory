"""Guard the remote-operation and browser walkthrough instruction channels."""

import json
import re
import unittest
from unittest.mock import patch

from tests.collection.test_c1_plain_english import (
    BLOCK_START,
    HEADING,
    INACTIVE,
    INLINE_LITERAL,
    PARAGRAPH,
    QUOTE,
    SENTENCE,
    blank,
    digest,
    flexible,
    normalize,
    read,
)

ENTRY = "rules/agent-entry.md"
SKILL = "skills/design-pass/SKILL.md"
REFERENCE = "skills/design-pass/references/browser-state-evidence.md"
SELF = "tests/collection/test_m15_m16_channels.py"
ENTRY_TITLE = "🔴 Rules that must take effect **before** loading any skill"
SKILL_TITLE = "5. Browser → findings → fixes → recheck"
REFERENCE_TITLE = "State inventory before the pass"
LEAD = "**Remote operations** —"
NARROWER = "Narrower rules still apply"
TRANSFORMATION = "Require authority, notice and recovery checks for remote changes."
PROVENANCE = (
    "The owner authorized original guidance on remote operations and browser walkthroughs "
    "based on ideas from a private team, with no source text copied."
)

REMOTE_DUTIES = (
    "Read only within scope",
    "where the project permits it",
    "never treat access alone as write authority",
    "Before a remote write",
    "confirm explicit authority for that change",
    "state the target",
    "target, action",
    "expected effects",
    "with secrets redacted",
    "if the action can destroy data",
    "first verify a restorable backup",
    "or mark the action BLOCKED",
)
BROWSER_DUTIES = (
    "Before probing a flow",
    "record whether the starting screen loads",
    "with the authorized fixture",
    "capture initial console messages",
    "with secrets removed",
    "or note that the console is unavailable",
    "Follow a relevant existing test",
    "when available",
    "within authorized limits",
    "record the expected",
    "and observed outcome",
    "even on success",
    "If neither available authorized fixtures",
    "nor permitted interactions",
    "can reach a required state",
    "because of a fixture limitation",
    "record that reason on the existing row",
    "keep the check BLOCKED",
)

# An unmarked line can also continue a paragraph in a quoted list item.
INACTIVE_BLOCKS = re.compile(
    rf"^{QUOTE}[ \t]*(?:[-+*]|\d{{1,9}}[.)])[ \t]+\S[^\n]*"
    rf"(?:\n(?!{BLOCK_START})[^\n]+)*|{INACTIVE.pattern}",
    INACTIVE.flags,
)
INVENTORY_LINK = re.compile(
    flexible("Build the inventory with") + r"\s+"
    r"(?P<link>\[[^\]\n]+\]\(references/browser-state-evidence\.md#state-inventory-before-the-pass\))"
)
INTERACT = re.compile(r"^ {0,3}\d{1,9}[.)][ \t]+\*\*Look\s+and\s+interact\.\*\*", re.M)


def live(text):
    # Blanking keeps offsets usable for mutations of the original document.
    return INLINE_LITERAL.sub(blank, INACTIVE_BLOCKS.sub(blank, text))


def section_heading(text, title, level=2):
    return next(
        (heading for heading in HEADING.finditer(text) if len(heading[1]) == level and normalize(heading[2]) == title),
        None,
    )


def section_bounds(text, title, level=2):
    heading = section_heading(text, title, level)
    if heading is None:
        return 0, 0
    following = HEADING.search(text, heading.end())
    return heading.end(), following.start() if following else len(text)


def paragraphs(text, title):
    start, end = section_bounds(text, title)
    return list(PARAGRAPH.finditer(text, start, end))


def inventory_match(text):
    start, end = section_bounds(text, SKILL_TITLE)
    interaction = INTERACT.search(text, start, end)
    return INVENTORY_LINK.search(text, start, interaction.start()) if interaction else None


def has_duties(body, duties):
    return all(re.search(r"(?<!\w)" + flexible(duty) + r"(?!\w)", body) for duty in duties)


def route_failures(files):
    entry, skill, reference = (live(files[path]) for path in (ENTRY, SKILL, REFERENCE))
    remote_blocks = paragraphs(entry, ENTRY_TITLE)
    remote = normalize(remote_blocks[-1][0]) if remote_blocks else ""
    browser_blocks = paragraphs(reference, REFERENCE_TITLE)
    browser = normalize(browser_blocks[0][0]) if browser_blocks else ""
    remote_body = remote[len(LEAD):].strip()
    checks = {
        "P1": (
            remote.startswith(LEAD)
            and sum(normalize(block[0]).startswith(LEAD) for block in remote_blocks) == 1
            and 1 <= len(SENTENCE.findall(remote_body)) <= 3
            and has_duties(remote_body, REMOTE_DUTIES)
        ),
        "P2": NARROWER in remote,
        "P3": (
            inventory_match(skill) is not None
            and 1 <= len(SENTENCE.findall(browser)) <= 3
            and has_duties(browser, BROWSER_DUTIES)
        ),
    }
    return {promise for promise, ok in checks.items() if not ok}


def splice(text, span, replacement):
    start, end = span
    return text[:start] + replacement + text[end:]


def inactive_copies(block):
    return {
        "fence": f"```md\n{block}\n```",
        "comment": f"<!--\n{block}\n-->",
        "quote": f"> {block}",
        "lazy quote": f"> Example\n{block}",
        "quoted list continuation": f"> - Example\n{block}",
    }


class ChannelTests(unittest.TestCase):
    def setUp(self):
        self.files = {path: read(path) for path in (ENTRY, SKILL, REFERENCE)}

    def assert_mutation(self, path, changed, *promises):
        self.assertEqual(route_failures({**self.files, path: changed}), set(promises))

    def assert_duty_removals(self, path, block, duties, promise):
        for duty in duties:
            with self.subTest(duty=duty):
                # The action is a standalone list item. Removing just that item
                # must leave the later destructive-action condition intact.
                start, end = re.search(flexible(duty), block[0]).span()
                if duty == "target, action":
                    start = end - len("action")
                span = (block.start() + start, block.start() + end)
                self.assert_mutation(path, splice(self.files[path], span, ""), promise)

    def test_live_routes(self):
        self.assertEqual(route_failures(self.files), set())

    def test_remote_location_and_independent_duties(self):
        text = self.files[ENTRY]
        blocks = paragraphs(live(text), ENTRY_TITLE)
        block = blocks[-1]
        self.assertTrue(normalize(block[0]).startswith(LEAD))
        start, end = block.span()
        original = text[start:end]
        removed = splice(text, block.span(), "")
        self.assert_mutation(ENTRY, removed, "P1", "P2")
        first_rule = section_bounds(live(removed), "1. A subagent writes progress to its own file", level=3)
        self.assertNotEqual(first_rule, (0, 0))
        moved = splice(removed, (first_rule[0], first_rule[0]), f"\n\n{original}\n\n")
        self.assert_mutation(ENTRY, moved, "P1", "P2")
        self.assert_duty_removals(ENTRY, block, REMOTE_DUTIES, "P1")

        clause = re.search(flexible(NARROWER), block[0])
        bold = re.match(flexible("**Remote operations**"), block[0])
        lead = re.match(flexible(LEAD), block[0])
        self.assertIsNotNone(clause)
        self.assertIsNotNone(bold)
        self.assertIsNotNone(lead)
        self.assert_mutation(ENTRY, splice(text, block.span(), splice(original, clause.span(), "")), "P2")
        for case, change in {
            "unbolded lead": splice(original, bold.span(), "Remote operations"),
            "removed lead": original[lead.end():].lstrip(),
            "fourth sentence": original + "\nRecord the result.",
            "live duplicate": f"{original}\n\n{original}",
        }.items():
            with self.subTest(case=case):
                self.assert_mutation(ENTRY, splice(text, block.span(), change), "P1")

    def test_browser_location_and_independent_duties(self):
        text = self.files[REFERENCE]
        active = live(text)
        blocks = paragraphs(active, REFERENCE_TITLE)
        self.assertGreaterEqual(len(blocks), 2)
        first, second = blocks[:2]
        start, end = first.span()
        original = text[start:end]
        self.assert_mutation(REFERENCE, splice(text, first.span(), ""), "P3")
        moved = splice(text, (second.end(), second.end()), f"\n\n{original}")
        self.assert_mutation(REFERENCE, splice(moved, first.span(), ""), "P3")
        self.assert_mutation(REFERENCE, splice(text, first.span(), original + "\nRecord the result."), "P3")
        heading = section_heading(active, REFERENCE_TITLE)
        self.assertIsNotNone(heading)
        self.assert_mutation(REFERENCE, splice(text, heading.span(1), "###"), "P3")
        self.assert_duty_removals(REFERENCE, first, BROWSER_DUTIES, "P3")

    def test_browser_link_must_be_live_and_before_interaction(self):
        text = self.files[SKILL]
        match = inventory_match(live(text))
        self.assertIsNotNone(match)
        link = match["link"]
        start, end = match.span()
        pointer = text[start:end]
        for case, replacement in {
            "removed link": "",
            "wrong fragment": link.replace("#state-inventory-before-the-pass", "#missing"),
            "wrong file": link.replace("browser-state-evidence.md", "other.md"),
            "escaped bracket": "\\" + link,
            "code span": f"`{link}`",
        }.items():
            with self.subTest(case=case):
                self.assert_mutation(SKILL, splice(text, match.span("link"), replacement), "P3")

        removed = splice(text, match.span(), "")
        interaction = INTERACT.search(live(removed))
        late = splice(removed, (interaction.end(), interaction.end()), f" {pointer}.")
        self.assert_mutation(SKILL, late, "P3")
        for case, inactive in inactive_copies(pointer).items():
            with self.subTest(case=case):
                self.assert_mutation(SKILL, splice(text, (start, end), f"\n\n{inactive}\n\n"), "P3")

    def test_inactive_duplicates_neither_count_nor_supply_mutation_targets(self):
        for path, locate, promises in (
            (ENTRY, lambda text: paragraphs(text, ENTRY_TITLE)[-1], ("P1", "P2")),
            (REFERENCE, lambda text: paragraphs(text, REFERENCE_TITLE)[0], ("P3",)),
            (SKILL, inventory_match, ("P3",)),
        ):
            original = self.files[path]
            match = locate(live(original))
            self.assertIsNotNone(match)
            start, end = match.span()
            for case, inactive in inactive_copies(original[start:end]).items():
                with self.subTest(path=path, case=case):
                    prefix = f"\n\n{inactive}\n\n"
                    changed = splice(original, (start, start), prefix)
                    self.assert_mutation(path, changed)
                    target = locate(live(changed))
                    self.assertIsNotNone(target)
                    self.assertEqual(target.span(), (start + len(prefix), end + len(prefix)))
                    self.assert_mutation(path, splice(changed, target.span(), ""), *promises)

    def test_live_locations_tolerate_whitespace(self):
        for path, title, phrase in (
            (ENTRY, ENTRY_TITLE, "Before a remote write"),
            (REFERENCE, REFERENCE_TITLE, "record whether the starting screen"),
            (SKILL, SKILL_TITLE, "Build the inventory with"),
        ):
            with self.subTest(path=path):
                text = self.files[path]
                active = live(text)
                heading = section_heading(active, title)
                self.assertIsNotNone(heading)
                start, end = section_bounds(active, title)
                target = re.compile(flexible(phrase)).search(active, start, end)
                self.assertIsNotNone(target)
                changed = splice(text, target.span(), phrase.replace(" ", " \n", 1))
                heading_span = (heading.start(1), heading.end(2))
                changed = splice(changed, heading_span, f"##\t{title.replace(' ', '  ')}")
                self.assert_mutation(path, changed)

    def assert_control_mutations(self, path, fixture, exercise, expected, inactive=""):
        with patch.dict(self.files, {path: fixture}):
            self.assertEqual(route_failures(self.files), set())
            with patch.object(self, "assert_mutation") as record:
                exercise()
            edits = [
                (changed, promises)
                for (target, changed, *promises), _ in record.call_args_list
                if target == path
            ]
            if inactive:
                with self.subTest(exercise=exercise.__name__):
                    self.assertTrue(all(inactive in changed for changed, _ in edits), "inactive copy changed")
            for label, changed, promises in expected:
                with self.subTest(mutation=label):
                    self.assertNotEqual(changed, fixture)
                    self.assertTrue((changed, promises) in edits, "live mutation did not match expected bytes")
                    self.assert_mutation(path, changed, *promises)

    def test_remote_mutations_target_live_text_with_examples_and_reflow(self):
        text = self.files[ENTRY]
        block = paragraphs(live(text), ENTRY_TITLE)[-1]
        original = text[block.start():block.end()]
        clause = re.search(flexible(NARROWER), block[0]).span()
        for case, prefix, wrapped in (
            ("inline code", f"`{NARROWER}` ", NARROWER),
            ("clause line break", "", "Narrower rules\nstill apply"),
        ):
            with self.subTest(case=case):
                fixture = splice(text, block.span(), splice(original, clause, prefix + wrapped))
                changed = splice(text, block.span(), splice(original, clause, prefix))
                self.assert_control_mutations(
                    ENTRY, fixture, self.test_remote_location_and_independent_duties,
                    [("remove clause", changed, ["P2"])],
                )

        with self.subTest(case="double space in bold lead"):
            lead = re.match(flexible(LEAD), block[0]).span()
            tail = original[lead[1]:]
            fixture = splice(text, block.span(), "**Remote  operations** —" + tail)
            self.assert_control_mutations(
                ENTRY, fixture, self.test_remote_location_and_independent_duties,
                [
                    ("unbold lead", splice(text, block.span(), "Remote operations —" + tail), ["P1"]),
                    ("remove lead", splice(text, block.span(), tail.lstrip()), ["P1"]),
                ],
            )

    def test_browser_mutations_target_live_heading_and_section(self):
        text = self.files[REFERENCE]
        active = live(text)
        heading = re.search(r"^ {0,3}(##)[ \t]+" + flexible(REFERENCE_TITLE), active, re.M)
        first = paragraphs(active, REFERENCE_TITLE)[0]
        phrase = "record whether the starting screen"
        target = re.search(flexible(phrase), first[0]).span()
        start = heading.start(1)
        before, after = text[:start], text[heading.end():]
        fragment = text[start:first.end()]
        target_start, target_end = (first.start() + offset for offset in target)
        reflowed = splice(text, (target_start, target_end), "record \nwhether the starting screen")
        for case, inactive in (
            ("comment", f"<!--\n{fragment}\n-->\n\n"),
            ("fence", f"```md\n{fragment}\n```\n\n"),
            ("double space after marker", ""),
        ):
            with self.subTest(case=case):
                heading_text = f"##{'  ' if not inactive else ' '}{REFERENCE_TITLE}"
                fixture = before + inactive + heading_text + after
                changed = before + inactive + "#" + heading_text + after
                self.assert_control_mutations(
                    REFERENCE, fixture, self.test_browser_location_and_independent_duties,
                    [("change heading level", changed, ["P3"])], inactive,
                )
                changed = before + inactive + "##\tState  inventory  before  the  pass" + reflowed[heading.end():]
                self.assert_control_mutations(
                    REFERENCE, fixture, self.test_live_locations_tolerate_whitespace,
                    [("reflow heading and paragraph", changed, [])], inactive,
                )


class ProvenanceTests(unittest.TestCase):
    def test_live_original_guidance_note(self):
        blocks = PARAGRAPH.finditer(live(read("PROVENANCE.md")))
        self.assertEqual(sum(normalize(block[0]) == PROVENANCE for block in blocks), 1)

    def test_browser_reference_binding(self):
        additions = json.loads(read("provenance/authorized-additions.json"))
        rows = [row for row in additions["files"] if row["destination"] == REFERENCE]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "selective authored adaptation with retained MIT notice")
        self.assertEqual(rows[0]["sha256"], digest(REFERENCE))

    def test_entry_rule_binding(self):
        source_map = json.loads(read("provenance/source-map.json"))
        rows = [row for row in source_map["files"] if row["destination"] == ENTRY]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["sha256"], digest(ENTRY))
        self.assertEqual(rows[0]["transformations"].count(TRANSFORMATION), 1)

    def test_release_self_row(self):
        manifest = json.loads(read("release-manifest.json"))
        rows = [row for row in manifest["files"] if row["path"] == SELF]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["component"], "core")
        self.assertEqual(rows[0]["sha256"], digest(SELF))
