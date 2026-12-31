"""Keep task archive cleanup behind review and publication checks."""
from pathlib import Path
import re
import unittest


WORKFLOW = Path(__file__).resolve().parents[2] / "ai-factory/workflow.md"
CLOSE_SECTION = re.compile(
    r"^### Close a feature and archive its task records\n(.*?)(?=^#{1,3} |\Z)",
    re.M | re.S,
)
ARCHIVE = WORKFLOW.parent / "reference/workflow/archive.md"


def assert_close_workflow(test, workflow, procedure):
    main = CLOSE_SECTION.search(workflow)
    test.assertIsNotNone(main)
    steps = re.findall(r"^\d+\. (.*)$", main[1], re.M)
    test.assertEqual(5, len(steps))
    test.assertIn("Read the [archive procedure](reference/workflow/archive.md) before preparing an entry, verifying publication or pruning.", steps[1])
    test.assertIn("Keep scratch originals until publication is verified.", steps[1])
    test.assertIn("Run the staged check with all three records", steps[2])
    test.assertIn("Before publication confirm the commit contains exactly the reviewed blobs", steps[3])
    landing = main[1].split("\n5. ", 1)[1]
    test.assertRegex(landing, r"After authorized publication verify the observed default tip"
                     r"[^#]+Require the published check to pass[^#]+Only then delete")
    test.assertIn("keep closure pending and scratch available for retry", landing)
    assert_archive_steps(test, procedure)


def assert_archive_steps(test, workflow):
    match = CLOSE_SECTION.search(workflow)
    test.assertIsNotNone(match, "Missing feature close subsection")
    steps = re.findall(r"^\d+\. (.*)$", match[1], re.M)
    test.assertEqual(5, len(steps))
    test.assertIn("--staged", steps[2])
    test.assertIn("--records JOURNAL PLAN REVIEW", steps[2])
    test.assertIn("After the last edit", steps[3])
    test.assertIn("reviewed blob IDs", steps[3])
    test.assertIn("commit contains exactly the reviewed blobs", steps[3])
    landing = steps[4]
    checkpoints = (
        "After authorized publication",
        "observed default tip",
        "--ref <observed-default-tip>",
        "--expect PATH=BLOB",
        "complete archive entry inventory",
        "Only then delete `.scratch/<feature>/`",
        "leaves closure pending",
    )
    for checkpoint in checkpoints:
        test.assertIn(checkpoint, landing)
    offsets = [landing.index(checkpoint) for checkpoint in checkpoints]
    test.assertEqual(sorted(offsets), offsets)


class TaskArchiveWorkflow(unittest.TestCase):
    def test_close_checks_reviewed_bytes_before_cleanup(self):
        assert_close_workflow(self, WORKFLOW.read_text(encoding="utf-8"), ARCHIVE.read_text(encoding="utf-8"))

    def test_missing_or_reordered_close_step_is_rejected(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        procedure = ARCHIVE.read_text(encoding="utf-8")
        cleanup = "Only then delete `.scratch/<feature>/`"
        publication = "After authorized publication"
        reordered = procedure.replace(cleanup, "").replace(publication, f"{cleanup}. {publication}")
        for contents in (CLOSE_SECTION.sub("", procedure), reordered, procedure.replace(cleanup, "")):
            with self.assertRaises(AssertionError):
                assert_close_workflow(self, workflow, contents)
        for contents in (CLOSE_SECTION.sub("", workflow), workflow.replace("reference/workflow/archive.md", ""),
                         workflow.replace("archive.md", "skills.md"), workflow.replace(publication, ""),
                         workflow.replace(cleanup, "").replace(publication, f"{cleanup}. {publication}")):
            with self.assertRaises(AssertionError):
                assert_close_workflow(self, contents, procedure)


if __name__ == "__main__":
    unittest.main()
