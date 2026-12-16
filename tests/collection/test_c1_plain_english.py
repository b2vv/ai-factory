"""Check the plain-English reference, including the six routes that reach it."""

import hashlib
import json
import re
import unittest
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = "skills/utils/writing-for-agents/PLAIN-ENGLISH.md"
WRITING = "skills/utils/writing-for-agents/SKILL.md"
ANTI_SLOP = "skills/anti-slop-design/SKILL.md"
WORKFLOW = "ai-factory/workflow.md"
CODER = "prompts/coder.md"
LINK = re.compile(r"\[[^\]\n]+\]\(([^)\s]+)\)")
HEADING = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]+(.+?)\s*$", re.M)
BLOCK_START = (
    r"[ \t]*(?:$|>|#{1,6}(?:[ \t]|$)|\x60{3}|~{3}|<!--"
    r"|(?:[-+*]|1[.)])[ \t]+\S"
    r"|(?:-(?:[ \t]*-){2,}|\*(?:[ \t]*\*){2,}|_(?:[ \t]*_){2,})[ \t]*$)"
)
QUOTE = r"(?: {0,3}>[ \t]?)+"
INACTIVE = re.compile(
    r"^ {0,3}(?P<fence>(?P<marker>[\x60~])(?P=marker){2,})[^\n]*\n"
    r".*?(?:^ {0,3}(?P=fence)(?P=marker)*[ \t]*$|\Z)"
    # A quoted paragraph can continue on unmarked lines.
    rf"|<!--.*?(?:-->|\Z)|^{QUOTE}(?!{BLOCK_START})[^\n]*(?:\n(?!{BLOCK_START})[^\n]+)*"
    rf"|^{QUOTE}[^\n]*",
    re.M | re.S,
)
INLINE_LITERAL = re.compile(
    r"\\[^\n]|(?<!\x60)(\x60+)(?!\x60)(?:(?!\n[ \t]*\n).*?)(?<!\x60)\1(?!\x60)",
    re.S,
)
PARAGRAPH = re.compile(r"\S.*?(?=\n[ \t]*\n|\Z)", re.S)
SENTENCE = re.compile(r"\S.*?(?=(?<=[.!?])\s+|\Z)", re.S)

# Each route has its own trigger and evidence or editing duty.
ROUTES = {
    "P4": (ANTI_SLOP, "For English project prose", ("check sentence clarity",)),
    "P6": (WRITING, "After choosing the structure for English project prose", ("check sentence clarity",)),
    "P7": (WORKFLOW, "When writing an English task record or handoff brief",
           ("when available", "next action", "executor", "conditions")),
    "P8": (CODER, "When updating English journal entries or documentation", ("when available", "check sentence clarity")),
    "P9a": (WORKFLOW, "When writing a finding in English",
            ("when available", "state what you observed", "separate the inferred impact", "keep the evidence locator")),
    "P9b": (WORKFLOW, "When reviewing changed sentences in English documentation",
            ("when available", "compare obligations and claim support with the decision",
             "flag altered obligations or unsupported claims")),
}

TRANSFORMATIONS = {
    ANTI_SLOP: "Link the punctuation checklist to the optional plain-English prose reference.",
    WRITING: "Link context pointers to the optional plain-English prose reference after structure selection.",
    WORKFLOW: "Link handoff, findings and documentation review to the optional plain-English prose reference.",
}


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def digest(path):
    return hashlib.sha256((ROOT / path).read_bytes()).hexdigest()


def normalize(text):
    return " ".join(text.split())


def flexible(phrase):
    return r"\s+".join(re.escape(word) for word in phrase.split())


def live(text):
    return INACTIVE.sub(blank, text)


def blank(match):
    return re.sub(r"[^\n]", " ", match[0])


def section_span(text, title):
    headings = list(HEADING.finditer(text))
    for index, heading in enumerate(headings):
        if normalize(heading[2]) == title:
            end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
            return slice(heading.end(), end)
    return slice(0, 0)


def section(text, title):
    return text[section_span(text, title)]


def paragraph_match(text, prefix):
    return next((block for block in PARAGRAPH.finditer(text)
                 if normalize(block[0]).startswith(prefix)), None)


def paragraph(text, prefix):
    match = paragraph_match(text, prefix)
    return match[0] if match else ""


def route_spans(files):
    preflight = section_span(files[ANTI_SLOP], "3. Pre-flight gate (before “done”)")
    punctuation = re.search(
        r"^[ \t]*-\s+\[ \]\s+\*\*Punctuation[ \t]+and[ \t]+typography\*\*[^\n]*"
        r"(?:\n[ \t]+(?![-*])[\S][^\n]*)*",
        files[ANTI_SLOP][preflight], re.M,
    )
    context = section_span(files[WRITING], "Context pointers")
    index = re.search(flexible("existing document for the index when helpful."), files[WRITING][context])
    adr = section_span(files[WORKFLOW], "Integrating ADR checks into subsequent tasks")
    step_five = re.search(r"^[ \t]*5\.\s+.*?(?=^[ \t]*6\.\s|\Z)", files[WORKFLOW][adr], re.M | re.S)
    review = paragraph_match(step_five[0], "The independent reviewer checks") if step_five else None
    coder = section_span(files[CODER], "Coder")
    decisions = paragraph_match(files[CODER][coder], "**Contract gaps and decisions.**")

    def offset_span(match, offset):
        return slice(offset + match.start(), offset + match.end()) if match else slice(0, 0)

    return {
        "P4": offset_span(punctuation, preflight.start),
        "P6": slice(context.start + index.end(), context.stop) if index else slice(0, 0),
        "P7": section_span(files[WORKFLOW], "Minimal context handoff"),
        "P8": offset_span(decisions, coder.start),
        "P9a": section_span(files[WORKFLOW], "Startup: who performs critique, review and checks"),
        "P9b": offset_span(review, adr.start + step_five.start()) if step_five else slice(0, 0),
    }


def pointer_matches(files):
    # Keep offsets aligned with the source so a mutation can leave inactive examples in place.
    active = {path: live(text) for path, text in files.items()}
    matches = {}
    for promise, span in route_spans(active).items():
        path, trigger, duties = ROUTES[promise]
        block = INLINE_LITERAL.sub(blank, active[path][span])
        route = []
        for sentence in SENTENCE.finditer(block):
            start = re.search(rf"(?:^|\s)({flexible(trigger)})(?:,|\s)", sentence[0])
            if not start or not all(duty in normalize(sentence[0]) for duty in duties):
                continue
            for link in LINK.finditer(sentence[0]):
                url = link[1]
                if (
                    not PurePosixPath(url).is_absolute()
                    and (ROOT / path).parent.joinpath(url).resolve() == (ROOT / REFERENCE).resolve()
                    and (ROOT / REFERENCE).is_file()
                ):
                    route.append((span.start + sentence.start(), sentence[0], start, link))
        matches[promise] = route
    return matches


def pointer_checks(files):
    return {promise: bool(matches) for promise, matches in pointer_matches(files).items()}


class PlainEnglishTests(unittest.TestCase):
    def assert_phrases(self, text, *phrases):
        for phrase in phrases:
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, normalize(text))

    def test_reference_items(self):
        self.assertTrue((ROOT / REFERENCE).is_file())
        text = read(REFERENCE)
        self.assertLessEqual(len(text.splitlines()), 80)
        ids = re.findall(r"\bW\d+\b", live(text))
        self.assertCountEqual(ids, [f"W{i}" for i in range(1, 15)])
        rows = re.findall(r"^\|\s*(W\d+)\s*\|([^|]+)\|([^|]+)\|([^|]+)\|\s*$", live(text), re.M)
        self.assertCountEqual([row[0] for row in rows], ids)
        for item, tag, advice, example in rows:
            with self.subTest(item=item):
                self.assertIn(tag.strip(), {"writer", "review", "both"})
                self.assertTrue(advice.strip())
                pair = example.split("→")
                self.assertEqual(len(pair), 2)
                self.assertTrue(all(part.strip(" \t`") for part in pair))

    def test_scope_and_preservation(self):
        text = live(read(REFERENCE))
        self.assert_phrases(section(text, "Scope"), "English project prose", "instructions",
                            "task records", "briefs", "findings", "documentation",
                            "code", "commands", "identifiers", "verbatim evidence", "quotations",
                            "UI copy", "anti-slop", "non-English text", "Owner replies", "local language rules")
        self.assert_phrases(section(text, "Preserve"), "meaning", "obligations", "numbers",
                            "negative conditions", "attribution", "uncertainty", "test limits",
                            "required fields", "Flag disputed causes for the author",
                            "keep supported causes", "leave out facts from memory")

    def test_punctuation(self):
        text = live(read(REFERENCE))
        self.assert_phrases(section(text, "Punctuation"), "project voice", "useful pause",
                            "repeated dashes", "obscure how ideas connect", "spell out", "split",
                            "quotations", "ranges", "notation", "no universal zero-em-dash rule")
        files = {path: live(read(path)) for path, _, _ in ROUTES.values()}
        self.assert_phrases(files[ANTI_SLOP][route_spans(files)["P4"]], "no universal zero-em-dash rule")
        self.assertNotRegex(text.lower(), r"never use (?:an? )?em[ -]dash")

    def test_limits(self):
        self.assert_phrases(section(live(read(REFERENCE)), "Not adopted"),
                            "no STE compliance claim", "no controlled dictionary",
                            "no fixed word counts or automatic splits",
                            "no word blacklists, quotas or AI scores",
                            "passive voice when the actor is unknown", "three distinct items")

    def test_live_routes_and_isolated_mutations(self):
        files = {path: read(path) for path, _, _ in ROUTES.values()}
        self.assert_live_routes_and_isolated_mutations(files)

    def assert_live_routes_and_isolated_mutations(self, files):
        matches = pointer_matches(files)
        for promise, (path, _, duties) in ROUTES.items():
            with self.subTest(promise=promise):
                self.assertEqual(len(matches[promise]), 1)
                offset, sentence, trigger, link = matches[promise][0]
                duty = re.search(flexible(duties[-1]), sentence)
                for case, (start, end), new in (
                    ("removed link", link.span(), ""),
                    ("wrong target", link.span(), "[related guidance](./SKILL.md)"),
                    ("lost trigger", trigger.span(1), "For this work"),
                    ("lost duty", duty.span(), "use the guidance"),
                ):
                    with self.subTest(case=case):
                        changed = dict(files)
                        changed[path] = files[path][:offset + start] + new + files[path][offset + end:]
                        self.assertEqual({key for key, ok in pointer_checks(changed).items() if not ok}, {promise})

    def test_inactive_examples_cannot_supply_a_route(self):
        files = {path: read(path) for path, _, _ in ROUTES.values()}
        workflow = files[WORKFLOW]
        matches = pointer_matches(files)["P7"]
        self.assertEqual(len(matches), 1)
        start, sentence, _, link = matches[0]
        end = start + len(sentence)
        pointer = workflow[start:end]
        link_text = pointer[link.start():link.end()]
        inactive = {
            "quote": f"> {pointer}",
            "fence": f"```md\n{pointer}\n```",
            "comment": f"<!--\n{pointer}\n-->",
        }
        for case, sample in {
            **inactive,
            "lazy quote": f"> Example\n{pointer}",
            "escaped bracket": pointer[:link.start()] + "\\" + pointer[link.start():],
            "code span": pointer[:link.start()] + f"`{link_text}`" + pointer[link.end():],
        }.items():
            with self.subTest(case=case):
                files[WORKFLOW] = workflow[:start] + sample + workflow[end:]
                self.assertEqual({key for key, ok in pointer_checks(files).items() if not ok}, {"P7"})

        files[WORKFLOW] = workflow[:start] + f"> Example\n\n{pointer}" + workflow[end:]
        with self.subTest(case="separate quote"):
            self.assertTrue(all(pointer_checks(files).values()))

        for case, sample in inactive.items():
            with self.subTest(duplicate=case):
                files[WORKFLOW] = workflow[:start] + f"{sample}\n\n{pointer}" + workflow[end:]
                self.assert_live_routes_and_isolated_mutations(files)

    def test_route_location_tolerates_whitespace_and_excludes_subsections(self):
        files = {path: read(path) for path, _, _ in ROUTES.values()}
        workflow = files[WORKFLOW].replace("## Minimal context handoff", "##\tMinimal   context handoff  ", 1)
        files[WORKFLOW] = workflow
        matches = pointer_matches(files)["P7"]
        self.assertEqual(len(matches), 1)
        start, sentence, _, _ = matches[0]
        end = start + len(sentence)
        pointer = workflow[start:end].replace("English task record or handoff brief", "English task record\nor handoff brief", 1)
        workflow = workflow[:start] + pointer + workflow[end:]
        files[WORKFLOW] = workflow
        self.assertTrue(all(pointer_checks(files).values()))
        matches = pointer_matches(files)["P7"]
        self.assertEqual(len(matches), 1)
        start, sentence, _, _ = matches[0]
        end = start + len(sentence)
        pointer = workflow[start:end]
        files[WORKFLOW] = (workflow[:start] + workflow[end:]).replace(
            "### Compare the candidate with its base\n", "### Compare the candidate with its base\n\n" + pointer + "\n", 1
        )
        self.assertEqual({key for key, ok in pointer_checks(files).items() if not ok}, {"P7"})

    def test_provenance_paragraph(self):
        note = paragraph(live(read("PROVENANCE.md")), "Factory authored the plain-English reference")
        self.assert_phrases(note, "independently", "Dodaios/ste80-humanizer",
                            "dc94757522792c4af70371a81a01465a6079ec28",
                            "blader/humanizer", "a7d8ee075f06e624024beac0d4485b179a5e16ab",
                            "ASD-STE100 Issue 9", "https://www.asd-ste100.org/about_STE.html",
                            "no upstream wording, examples, rule tables or dictionary entries",
                            "no claim of ASD endorsement or STE compliance")

    def test_authored_reference_entry(self):
        additions = json.loads(read("provenance/authorized-additions.json"))["files"]
        rows = [row for row in additions if row["destination"] == REFERENCE]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "Owner-authorized authored reference")
        self.assertEqual(rows[0]["sha256"], digest(REFERENCE))

    def test_inherited_source_bindings(self):
        mapped = json.loads(read("provenance/source-map.json"))["files"]
        for path, transformation in TRANSFORMATIONS.items():
            with self.subTest(path=path):
                rows = [row for row in mapped if row["destination"] == path]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["sha256"], digest(path))
                self.assertEqual(rows[0]["transformations"].count(transformation), 1)

    def test_new_release_rows(self):
        manifest = json.loads(read("release-manifest.json"))["files"]
        for path, component in (
            (REFERENCE, "skills"),
            ("tests/collection/test_c1_plain_english.py", "core"),
        ):
            with self.subTest(path=path):
                rows = [row for row in manifest if row["path"] == path]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["component"], component)
                self.assertEqual(rows[0]["sha256"], digest(path))
