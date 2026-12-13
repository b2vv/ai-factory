"""Task archive checks use disposable repositories and a local bare publishing remote."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[2] / "tools/task_archive.py"
ENTRY = "work/archive/task"
JOURNAL = f"{ENTRY}/journal.md"
PLAN = f"{ENTRY}/plan.md"
REVIEW = f"{ENTRY}/review.md"
RECORDS = ("--records", JOURNAL, PLAN, REVIEW)
REF = "refs/remotes/upstream/trunk"
NOTICE = "Historical task record. Current rules are in the project's maintained documentation."


class TaskArchive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / "repo"
        self.remote = self.base / "remote.git"
        self.env = {
            "PATH": os.defpath,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": "Fixture",
            "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture",
            "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
        }
        self.git("init", "-q", "--initial-branch=trunk", self.repo, cwd=self.base)
        self.git("init", "-q", "--bare", "--initial-branch=trunk", self.remote, cwd=self.base)
        self.git("remote", "add", "upstream", self.remote)
        self.write("docs/Some File.md", "# Decision\n")
        self.write("docs/100%20.md", "# One decode\n")
        self.write("work/in-progress/old.md", "# Old task\n")
        self.initial = self.commit("Initial")
        self.publish()
        self.git("remote", "set-head", "upstream", "trunk")

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True,
        ).stdout.decode().strip()

    def write(self, path, data):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data.encode() if isinstance(data, str) else data)

    def entry(self, body="", closed="2024-02-29", directory=ENTRY):
        date = f"Closed: {closed}\n" if closed else ""
        self.write(f"{directory}/README.md", f"# Outcome\n\n{date}\n{body}")
        for name in ("journal", "plan", "review"):
            self.write(f"{directory}/{name}.md", f"{NOTICE}\n\n{name}\n")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def publish(self):
        self.git("push", "-q", "upstream", "trunk")

    def run_tool(self, command, *args, code=0, cwd=None, timeout=None):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), command, "--project", "fixture", *args],
            cwd=cwd or self.repo, env=self.env, capture_output=True, text=True, timeout=timeout,
        )
        self.assertEqual(code, result.returncode, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def check(self, *args, code=0, cwd=None, timeout=None):
        return self.run_tool(
            "check", "--entry", ENTRY, "--remote", "upstream", *args, code=code, cwd=cwd, timeout=timeout,
        )

    def archive_snapshots(self):
        self.git("add", "-A")
        yield ("--staged",)
        yield ("--ref", self.commit("Archive citation"))

    def test_f1_intent_to_add_is_missing_from_commit(self):
        self.entry()
        self.commit("Existing archive")
        self.git("rm", "--cached", "-q", REVIEW)
        self.git("add", "-N", REVIEW)
        extra = f"{ENTRY}/extra.md"
        self.write(extra, "New review\n")
        self.git("add", "-N", extra)
        index = self.repo / ".git/index"
        before = index.read_bytes()
        cases = ((REVIEW, RECORDS), (extra, (*RECORDS[:-1], extra)), (extra, ()))
        for path, records in cases:
            with self.subTest(path=path, records=records):
                output = self.check("--staged", *records, code=1)
                self.assertIn(f"{path}:1:", output)
        self.assertEqual(before, index.read_bytes())
        self.git("reset", "-q", "HEAD", "--", REVIEW, extra)
        self.git("rm", "-q", PLAN)
        self.assertIn(f"{PLAN}:1:", self.check("--staged", *RECORDS, code=1))

    def test_f2_landing_compares_reviewed_blobs_in_fresh_clone(self):
        self.entry()
        self.write(JOURNAL, f"{NOTICE}\n\nReviewed correction.\n")
        self.git("add", "-A")
        expected = []
        for path in (f"{ENTRY}/README.md", JOURNAL, PLAN, REVIEW):
            blob = self.git("rev-parse", f":{path}")
            expected.extend(("--expect", f"{path}={blob}"))
        self.commit("Reviewed archive")
        self.write("unrelated.md", "# Later work\n")
        unrelated = self.commit("Unrelated change")
        self.publish()
        clone = self.base / "fresh"
        self.git("clone", "-q", "-o", "upstream", self.remote, clone, cwd=self.base)
        output = self.check("--ref", REF, *RECORDS, *expected, cwd=clone)
        self.assertIn(unrelated, output)
        self.write(JOURNAL, f"{NOTICE}\n")
        drift = self.commit("Remove reviewed journal content")
        self.publish()
        self.git("fetch", "-q", "upstream", cwd=clone)
        output = self.check("--ref", REF, *RECORDS, *expected, cwd=clone, code=1)
        self.assertIn(f"{JOURNAL}:1:", output)
        self.assertIn(drift, output)

    def test_f3_blockquote_definitions_and_fences(self):
        self.entry("> [Decision][ref]\n>\n> [ref]: missing.md\n")
        self.write("docs/index.md", "> [Old][old]\n>\n> [old]: ../work/in-progress/old.md\n")
        tip = self.commit("Quoted links")
        for snapshot in (("--staged",), ("--ref", tip)):
            with self.subTest(snapshot=snapshot):
                output = self.check(*snapshot, "--old-path", "work/in-progress/old.md", code=1)
                self.assertIn(f"{ENTRY}/README.md:7:", output)
                self.assertIn("docs/index.md:3:", output)
        self.entry("> > ~~~ markdown\n> > [example](missing.md)\n> > ~~~\n")
        self.check("--ref", self.commit("Quoted fence"))

    def test_f4_file_uri_is_local(self):
        self.entry("[Remote](https://example.invalid/doc)\n")
        self.check("--ref", self.commit("Remote link"))
        self.entry("[Local](file:///tmp/evidence.md)\nfile:/tmp/evidence.md\n")
        tip = self.commit("Local links")
        for snapshot in (("--staged",), ("--ref", tip)):
            with self.subTest(snapshot=snapshot):
                output = self.check(*snapshot, code=1)
                self.assertIn(f"{ENTRY}/README.md:5: absolute host path", output)
                self.assertIn(f"{ENTRY}/README.md:6: absolute host path", output)

    def test_f5_commit_urls_use_sha_ancestry_and_same_line_pr(self):
        self.write("unpublished.md", "# Change\n")
        unpushed = self.commit("Local only")[:12]
        base = "https://example.invalid/group/repo"
        link = f"[Commit]({base}/commit/{unpushed})"
        bare = f"{base}/commit/{unpushed}."
        self.entry(f"{link}\n{bare}\n")
        self.git("add", "-A")
        output = self.check("--staged", code=1)
        for line in (5, 6):
            self.assertIn(f"{ENTRY}/README.md:{line}: cited SHA {unpushed}", output)
        self.entry(f"[Commit]({base}/commit/{self.initial})\n{link} [PR]({base}/pull/42)\n")
        self.git("add", "-A")
        self.check("--staged")

    def test_f6_link_entities_resolve_to_rendered_filename(self):
        self.entry("[Proof](a&amp;b.md)\n")
        literal = f"{ENTRY}/a&amp;b.md"
        self.write(literal, "# Literal entity\n")
        tip = self.commit("Wrong destination")
        for snapshot in (("--staged",), ("--ref", tip)):
            with self.subTest(snapshot=snapshot):
                self.assertIn("a&b.md", self.check(*snapshot, code=1))
        (self.repo / literal).unlink()
        self.write(f"{ENTRY}/a&b.md", "# Rendered destination\n")
        self.check("--ref", self.commit("Rendered destination"))

    def test_f7_prune_uses_only_outcome_date_and_top_level_records(self):
        undated = "work/archive/undated"
        self.entry()
        self.entry(closed=None, directory=undated)
        self.write(JOURNAL, "Closed: 2020-01-01\n")
        self.write(PLAN, "Closed: 2021-01-01\n")
        self.write(f"{undated}/journal.md", "Closed: 2020-01-01\n")
        self.write(f"{ENTRY}/attachments/plan.md", "Unrelated attachment\n")
        tip = self.commit("Archive with historical dates")
        output = self.run_tool(
            "propose-prune", "--archive", "work/archive", "--ref", tip, "--today", "2024-08-31",
        )
        self.assertIn(f"{undated}: unknown date", output)
        self.assertIn(f"{ENTRY}: Closed: 2024-02-29", output)
        for path in (JOURNAL, PLAN, REVIEW):
            self.assertIn(f"  {path}:", output)
        self.assertNotIn("attachments/plan.md", output)
        self.assertNotIn(f"{undated}/journal.md", output)

    def test_f8_receipt_blob_is_not_a_commit_citation(self):
        self.entry()
        self.git("add", "-A")
        blob = self.git("rev-parse", f":{JOURNAL}")
        self.write("unpublished.md", "# Change\n")
        unpushed = self.commit("Local only")
        receipt = f"Privacy reviewed. Journal blob:{blob}.\n"
        self.entry(receipt)
        self.git("add", "-A")
        self.check("--staged")
        self.entry(f"{receipt.rstrip()} Code {unpushed}.\n")
        self.git("add", "-A")
        output = self.check("--staged", code=1)
        self.assertIn(f"cited SHA {unpushed}", output)
        self.assertNotIn(f"cited SHA {blob}", output)

    def test_f9_markdown_at_size_limit_finishes_in_both_line_shapes(self):
        self.entry()
        limit = 2 * 1024 * 1024
        for width in (80, limit):
            with self.subTest(width=width):
                line = b"x" * (width - 1) + b"\n"
                self.write(JOURNAL, (line * (limit // width + 1))[:limit])
                self.git("add", "-A")
                self.check("--staged", timeout=10)

    def test_n1_landing_compares_complete_entry_inventory(self):
        self.entry()
        reviewed = self.commit("Reviewed archive")
        expected = []
        for path in (f"{ENTRY}/README.md", JOURNAL, PLAN, REVIEW):
            expected.extend(("--expect", f"{path}={self.git('rev-parse', f'{reviewed}:{path}')}"))
        self.write("work/archive/other/attachment.txt", "Outside the reviewed entry\n")
        outside = self.commit("Add outside the reviewed entry")
        self.publish()
        clone = self.base / "fresh"
        self.git("clone", "-q", "-o", "upstream", self.remote, clone, cwd=self.base)
        args = ("--ref", REF, *RECORDS, *expected)
        self.assertIn(outside, self.check(*args, cwd=clone))

        attachment = f"{ENTRY}/attachments/notes.txt"
        self.write(attachment, "Unreviewed attachment\n")
        self.commit("Add inside the reviewed entry")
        self.publish()
        self.git("fetch", "-q", "upstream", cwd=clone)
        self.assertIn(f"{attachment}:1:", self.check(*args, cwd=clone, code=1))

    def test_n2_inbound_scratch_link_requires_redirect(self):
        self.entry()
        old = ".scratch/feature/journal.md"
        self.write("docs/index.md", f"[Original journal](../{old})\n")
        tip = self.commit("Index points to scratch")
        for snapshot in (("--staged",), ("--ref", tip)):
            with self.subTest(snapshot=snapshot):
                output = self.check(*snapshot, *RECORDS, "--old-path", old, code=1)
                self.assertIn("docs/index.md:1: inbound link to old path", output)
        self.write("docs/index.md", f"[Archived journal](../{JOURNAL})\n")
        tip = self.commit("Redirect index to archive")
        self.check("--staged", *RECORDS, "--old-path", old)
        self.check("--ref", tip, *RECORDS, "--old-path", old)

    def test_n3_revision_links_use_sha_ancestry_and_same_line_pr(self):
        self.git("switch", "-qc", "topic")
        self.write("impl.txt", "Topic change\n")
        unlanded = self.commit("Topic only")[:12]
        self.git("switch", "-q", "trunk")
        base = "https://example.invalid/group/repo"
        forms = (
            f"{base}/commits/{{sha}}",
            f"{base}/blob/{{sha}}/impl.txt",
            f"{base}/-/raw/{{sha}}/impl.txt",
            "https://raw.githubusercontent.com/group/repo/{sha}/impl.txt",
        )
        pr = f"[PR]({base}/pull/42)"
        for form in forms:
            with self.subTest(form=form):
                link = f"[Implementation]({form.format(sha=unlanded)})"
                self.entry(f"{link}\n{pr}\n")
                tip = self.commit("Cite unlanded implementation")
                for snapshot in (("--staged",), ("--ref", tip)):
                    with self.subTest(snapshot=snapshot):
                        output = self.check(*snapshot, *RECORDS, code=1)
                        self.assertIn(f"{ENTRY}/README.md:5: cited SHA {unlanded}", output)

                landed = form.format(sha=self.initial)
                self.entry(f"[Landed]({landed})\n{link} {pr}\n")
                tip = self.commit("Cite landed implementation and provisional PR")
                self.check("--staged", *RECORDS)
                self.check("--ref", tip, *RECORDS)

    def test_n4_optional_unreferenced_deletion_passes_both_snapshots(self):
        self.entry()
        attachment = f"{ENTRY}/obsolete.txt"
        self.write(attachment, "Obsolete attachment\n")
        self.commit("Archive with optional attachment")
        blob = self.git("rev-parse", f":{attachment}")
        self.git("rm", "-q", attachment)
        for label in ("staged", "ref"):
            with self.subTest(snapshot=label):
                snapshot = ("--staged",) if label == "staged" else ("--ref", self.commit("Drop attachment"))
                self.check(*snapshot, *RECORDS)
                output = self.check(*snapshot, *RECORDS, "--expect", f"{attachment}={blob}", code=1)
                self.assertIn(f"{attachment}:1: reviewed path must be a regular blob", output)

        self.entry("[Missing attachment](obsolete.txt)\n")
        tip = self.commit("Link to removed attachment")
        for snapshot in (("--staged",), ("--ref", tip)):
            output = self.check(*snapshot, *RECORDS, code=1)
            self.assertIn(f"no exact-case regular file or directory for {attachment}", output)

    def test_round3_url_revision_matrix(self):
        self.git("switch", "-qc", "topic")
        self.write("impl.txt", "Topic change\n")
        topic = self.commit("Topic only")[:12]
        self.git("switch", "-q", "trunk")
        hosts = {
            "https://github.com/example/repo": (
                "/pull/17", ("commit/{sha}", "commits/{sha}", "tree/{sha}/src",
                              "blob/{sha}/impl.txt", "raw/{sha}/impl.txt", "commit/{sha}.patch"),
            ),
            "https://gitlab.com/example/nested/repo": (
                "/-/merge_requests/17", ("-/commit/{sha}", "-/tree/{sha}/src",
                                          "-/blob/{sha}/impl.txt", "-/raw/{sha}/impl.txt",
                                          "-/commit/{sha}.diff"),
            ),
            "https://bitbucket.org/example/repo": (
                "/pull-requests/17", ("commits/{sha}", "src/{sha}/impl.txt"),
            ),
            "https://code.example.com/example/repo": (
                "/pull/17", ("revision/{sha}.patch/impl.txt",),
            ),
        }
        for base, (pr_route, routes) in hosts.items():
            for route in routes:
                for sha, pr, code in ((topic, "", 1), (self.initial, "", 0), (topic, pr_route, 0)):
                    url = f"{base}/{route.format(sha=sha)}"
                    suffix = f" [PR]({base}{pr})" if pr else ""
                    self.entry(f"[Implementation]({url}){suffix}\n{url}.{suffix}\n")
                    for snapshot in self.archive_snapshots():
                        with self.subTest(url=url, pr=pr, snapshot=snapshot[0]):
                            output = self.check(*snapshot, *RECORDS, code=code)
                            if code:
                                for line in (5, 6):
                                    self.assertIn(f"{ENTRY}/README.md:{line}: cited SHA {sha}", output)

    def test_round3_source_paths_do_not_exempt_or_invent_revisions(self):
        pr_fixture = "tests/fixtures/pull/17/files.json"
        dated_data = "data/raw/20261212/events.csv"
        self.write(pr_fixture, "{}\n")
        self.write(dated_data, "date\n")
        landed = self.commit("Land source fixtures")
        self.publish()
        self.git("switch", "-qc", "topic")
        self.write(pr_fixture, '{"open": true}\n')
        topic = self.commit("Topic only")[:12]
        self.git("switch", "-q", "trunk")
        base = "https://github.com/example/repo"
        for sha, path, suffix, code in (
            (topic, pr_fixture, "", 1),
            (landed, pr_fixture, "", 0),
            (topic, pr_fixture, f" [PR]({base}/pull/17)", 0),
            (landed, dated_data, "", 0),
            (topic, dated_data, "", 1),
        ):
            self.entry(f"[Source]({base}/blob/{sha}/{path}){suffix}\n")
            for snapshot in self.archive_snapshots():
                with self.subTest(sha=sha, path=path, suffix=suffix, snapshot=snapshot[0]):
                    output = self.check(*snapshot, *RECORDS, code=code)
                    if code:
                        self.assertIn(f"{ENTRY}/README.md:5: cited SHA {sha}", output)
                        self.assertNotIn("cited SHA 20261212", output)

    def test_round3_unavailable_full_url_revision_is_incomplete(self):
        missing = "f" * 40
        blob = self.git("rev-parse", f"{self.initial}:docs/Some File.md")
        base = "https://code.example.com/example/repo"
        for revision, suffix, code in (
            (missing, "", 3),
            (missing, f" [PR]({base}/pull/17)", 0),
            (blob, "", 0),
        ):
            self.entry(f"[Source]({base}/source/{revision}.diff){suffix}\n")
            for snapshot in self.archive_snapshots():
                with self.subTest(revision=revision, suffix=suffix, snapshot=snapshot[0]):
                    output = self.check(*snapshot, *RECORDS, code=code)
                    if code:
                        self.assertIn(f"{ENTRY}/README.md:5: INCOMPLETE: cannot verify URL SHA {missing}", output)

    def test_staged_uses_index_and_cached_default(self):
        self.entry(f"Landed {self.initial[:7]}.\n[Decision](Three.md)\n")
        self.write(f"{ENTRY}/Three.md", "# Staged only\n")
        self.git("add", "-A")
        (self.repo / ENTRY / "Three.md").unlink()
        self.write(f"{ENTRY}/README.md", "[Dirty](missing.md)\n")
        output = self.check("--staged", *RECORDS)
        for value in (REF, self.initial, "as of last fetch", "provisional", "Fragments"):
            self.assertIn(value, output)

    def test_staged_deletion_and_omitted_unreferenced_review(self):
        self.entry("[Decision](../../../docs/Some%20File.md)\n")
        (self.repo / "docs/Some File.md").unlink()
        self.git("add", "-A")
        self.git("rm", "--cached", "-q", REVIEW)
        self.git("add", "--intent-to-add", REVIEW)
        output = self.check("--staged", *RECORDS, code=1)
        self.assertIn(REVIEW, output)
        self.assertIn("Some File.md", output)
        self.assertTrue((self.repo / REVIEW).is_file())

    def test_each_link_finding_and_inbound_old_path(self):
        self.entry(
            "[scratch](../../../%2escratch/feature/plan.md)\n"
            "[host](/example/private/plan.md)\n"
            "[win](<C:/example/plan.md>)\n"
            "Read /example/private.md.\n"
            "[local](http://localhost)\n"
            "http://127.0.0.1/path and https://[::1]/report\n"
            "[escape](../../../../outside.md)\n"
            "[case](../../../docs/some%20File.md)\n"
            "[missing][target]\n\n"
            "[target]: missing.md\n"
            "[via symlink](link/child.md)\n"
            "[nested ![decision](../../../docs/Some%20File.md)](missing-outer.md)\n"
            "[encoded loopback](https://%6cocalhost/)\n"
        )
        (self.repo / ENTRY / "link").symlink_to("journal.md")
        self.write("docs/index.md", "[Old](../work/in-progress/old.md?view=1#section)\n")
        tip = self.commit("Broken links")
        output = self.check("--ref", tip, "--old-path", "work/in-progress/old.md", code=1)
        for line in (5, 6, 7, 8, 9, 10, 11, 12, 15, 16, 17, 18):
            self.assertIn(f"{ENTRY}/README.md:{line}:", output)
        self.assertIn("docs/index.md:1:", output)
        self.assertIn("symlink", output)
        self.assertIn("missing.md", output)

    def test_clean_links_references_and_code_examples(self):
        self.entry(
            "[Decision][REF]\n[ref]: <../../../docs/Some File.md?view=1#section>\n"
            "[decode once](../../../docs/100%2520.md)\n"
            "[same page](#unverified) and [external](https://example.invalid/doc)\n"
            "`[inline](/example/private.md)`\n"
            "~~~ markdown\n[example](missing.md)\n~~~\n"
            "````\n```\n[example](missing.md)\n````\n"
        )
        tip = self.commit("Clean links")
        self.check("--ref", tip, *RECORDS)

    def test_record_and_entry_must_not_be_symlinks(self):
        self.entry()
        (self.repo / REVIEW).unlink()
        (self.repo / REVIEW).symlink_to("journal.md")
        (self.repo / "work/archive/alias").symlink_to("task")
        tip = self.commit("Symlinks")
        self.assertIn(REVIEW, self.check("--ref", tip, *RECORDS, code=1))
        output = self.run_tool("check", "--entry", "work/archive/alias", "--ref", tip, code=1)
        self.assertIn("symlink", output)

    def test_large_and_non_utf8_markdown_are_incomplete(self):
        self.entry()
        self.write(JOURNAL, b"x" * (2 * 1024 * 1024 + 1))
        self.write(REVIEW, b"\xff")
        self.write(f"{ENTRY}/opaque.bin", b"\xff")
        output = self.check("--ref", self.commit("Unreadable records"), *RECORDS, code=3)
        for value in (JOURNAL, REVIEW, "2 MiB", "UTF-8", "INCOMPLETE"):
            self.assertIn(value, output)
        self.assertNotIn("opaque.bin", output)

    def test_missing_default_and_shallow_history_are_incomplete(self):
        self.entry()
        self.commit("Records")
        self.publish()
        self.assertIn("refs/remotes/unknown/HEAD", self.run_tool(
            "check", "--entry", ENTRY, "--remote", "unknown", "--staged", code=3,
        ))
        clone = self.base / "shallow"
        self.git("clone", "-q", "--depth=1", "-o", "upstream", self.remote.as_uri(), clone, cwd=self.base)
        self.assertIn("shallow", self.check("--ref", REF, cwd=clone, code=3))

    def test_unpushed_sha_and_same_line_pr_exemption(self):
        self.write("unpublished.md", "# Change\n")
        unpushed = self.commit("Local only")
        pr = "https://example.invalid/group/repo/pull/42"
        self.entry(f"Change {unpushed[:12]}.\n[PR]({pr})\n")
        self.git("add", "-A")
        self.assertIn(unpushed[:12], self.check("--staged", *RECORDS, code=1))
        # A same-line PR exempts its citation. A landing check still needs the landed SHA.
        self.entry(f"Change {unpushed[:12]} [PR]({pr}).\n")
        self.git("add", "-A")
        self.check("--staged", *RECORDS)

    def test_close_after_squash_and_check_from_fresh_clone(self):
        self.git("switch", "-qc", "feature")
        self.write("docs/result.md", "# Result\n")
        feature = self.commit("Feature")
        self.git("switch", "-q", "trunk")
        self.git("merge", "--squash", "feature")
        landed = self.commit("Squashed code")
        self.publish()
        self.assertNotEqual(feature, landed)
        self.entry(f"Change {feature}.\n")
        self.git("add", "-A")
        self.check("--staged", *RECORDS, code=1)

        self.entry(f"Change {landed}. [Decision](../../../docs/result.md)\n")
        self.write("docs/index.md", "[Closed task](../work/archive/task/README.md)\n")
        (self.repo / "work/in-progress/old.md").unlink()
        self.git("add", "-A")
        self.check("--staged", *RECORDS, "--old-path", "work/in-progress/old.md")
        tip = self.commit("Archive entry")
        self.publish()
        clone = self.base / "fresh"
        self.git("clone", "-q", "-o", "upstream", self.remote, clone, cwd=self.base)
        output = self.check("--ref", REF, *RECORDS, "--old-path", "work/in-progress/old.md", cwd=clone)
        self.assertIn(tip, output)
        self.assertIn(NOTICE, (clone / JOURNAL).read_text())

    def test_prune_cutoff_snapshot_recovery_and_no_mutation(self):
        self.entry(closed="2024-02-29")
        self.entry(closed="2024-03-01", directory="work/archive/newer")
        self.entry(closed=None, directory="work/archive/undated")
        older = self.commit("Original journal")
        self.write(JOURNAL, "Corrected journal")
        tip = self.commit("Corrected archive")
        self.publish()
        blob = self.git("rev-parse", f"{tip}:{JOURNAL}")
        self.assertNotEqual(blob, self.git("rev-parse", f"{older}:{JOURNAL}"))

        def snapshot():
            return {
                str(path.relative_to(self.repo)): path.read_bytes()
                for path in self.repo.rglob("*") if path.is_file()
            }

        before = snapshot()
        output = self.run_tool(
            "propose-prune", "--archive", "work/archive", "--ref", REF, "--today", "2024-08-31",
        )
        self.assertIn("2024-02-29", output)
        self.assertIn("work/archive/undated", output)
        self.assertIn("unknown date", output)
        self.assertNotIn("work/archive/newer/", output)
        self.assertNotIn(older, output)
        for path in (JOURNAL, PLAN, REVIEW):
            self.assertIn(path, output)
            self.assertIn(self.git("rev-parse", f"{tip}:{path}"), output)
        self.assertIn(f"git show {tip}:{JOURNAL}", output)
        self.assertIn("17 bytes", output)
        self.assertEqual("Corrected journal", self.git("show", f"{tip}:{JOURNAL}"))
        self.assertEqual(before, snapshot())


if __name__ == "__main__":
    unittest.main()
