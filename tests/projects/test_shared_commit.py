"""Exercise the shared commit protocol in temporary Git repositories."""

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from tools import kit, shared_commit

HELPER = Path(__file__).resolve().parents[2] / "tools/shared_commit.py"


class SharedCommitTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.repo = Path(temporary.name).resolve() / "repo"
        self.repo.mkdir()
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("GIT_")
        }
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-q", "-b", "work")
        self.git("config", "user.name", "Fixture Author")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.hooksPath", str(self.repo / "no-hooks"))
        for path in ("owned*.txt", "owned-other.txt", "foreign.txt", "deleted.txt"):
            (self.repo / path).write_text("base\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "Base")
        self.head = self.git("rev-parse", "HEAD")
        self.message = Path(temporary.name) / "message"
        self.message.write_text("Shared change\n", encoding="utf-8")

    def git(self, *args):
        return subprocess.run(
            ["git", *args], cwd=self.repo, env=self.env, check=True,
            capture_output=True, text=True,
        ).stdout.rstrip("\n")

    def call(self, command, *args, owner="first", code=0):
        options = () if command in ("status", "break") else ("--owner", owner)
        result = subprocess.run(
            [sys.executable, "-B", str(HELPER), command, *options, *args],
            cwd=self.repo, env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout.strip()

    def lock(self, owner="first"):
        self.lock_id = self.call("lock", owner=owner)
        self.assertTrue(self.lock_id)
        return self.lock_id

    def commit_args(self, paths, options=(), lock_id=None):
        return (
            "--lock-id", lock_id if lock_id is not None else getattr(self, "lock_id", "absent"),
            "--branch", "work", "--expect-head", self.head, "--message-file", str(self.message),
            *(arg for path in paths for arg in ("--path", path)), *options,
        )

    def commit(self, *paths, owner="first", code=0, options=(), lock_id=None):
        return self.call(
            "commit", *self.commit_args(paths, options, lock_id),
            owner=owner, code=code,
        )

    def commit_with_git(self, git_wrapper, *paths, code=0):
        absolute_paths = [str(self.repo / path) for path in paths]
        argv = ["shared_commit.py", "commit", "--owner", "first", *self.commit_args(absolute_paths)]
        output = io.StringIO()
        with patch.dict(os.environ, self.env, clear=True), patch("sys.argv", argv), \
                patch("sys.stdout", output), patch.object(shared_commit, "git", git_wrapper):
            self.assertEqual(shared_commit.main(), code, output.getvalue())
        return output.getvalue().strip()

    def test_lock_held_and_foreign_release_refused(self):
        self.lock()
        holder = self.repo / ".git" / "ai-factory-commit.lock" / "owner"
        self.assertEqual(holder.read_text(encoding="utf-8").strip(), "first")
        os.utime(holder.parent, (1, 1))
        self.assertIn("first", self.call("lock", owner="second", code=2))
        self.assertEqual((holder.parent / "id").read_text(encoding="utf-8"), self.lock_id + "\n")
        self.call("release", "--lock-id", self.lock_id, owner="second", code=2)
        self.assertEqual(holder.read_text(encoding="utf-8").strip(), "first")
        self.call("release", "--lock-id", self.lock_id)
        self.assertFalse(holder.parent.exists())
        self.lock("second")

    def test_acquisition_id_changes_and_status_and_break_hide_it(self):
        self.assertEqual(self.call("status"), "free")
        old = self.lock()
        status = self.call("status")
        self.assertRegex(status, r"^held first age=\d+s$")
        self.assertNotIn(old, status)
        self.assertNotIn(old, self.call("lock", code=2))
        self.call("break", "--holder", "second", code=2)
        self.assertEqual(self.call("break", "--holder", "first"), "Broke lock held by first")
        self.assertEqual(self.call("status"), "free")
        self.assertNotEqual(self.lock(), old)
        self.call("release", "--lock-id", old, code=2)
        self.commit("owned*.txt", lock_id=old, code=2)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        self.call("release", "--lock-id", self.lock_id)

    def test_interrupted_lock_creation_requires_owner_cleanup(self):
        self.assertIn("Owner-only recovery:", shared_commit.__doc__)
        lock = self.repo / ".git" / "ai-factory-commit.lock"
        lock.mkdir()
        self.assertEqual(self.call("status"), "incomplete")
        self.call("break", "--holder", "first", code=2)
        owner = lock / "owner"
        owner.write_bytes(b"\xff\n")
        self.assertEqual(self.call("status"), "incomplete")
        self.call("break", "--holder", "first", code=2)
        self.call("lock", code=2)
        self.assertEqual(owner.read_bytes(), b"\xff\n")
        owner.write_text("first\n", encoding="utf-8")
        self.assertEqual(self.call("status"), "incomplete")

    def test_commit_requires_lock_owner(self):
        self.commit("owned*.txt", code=2)
        self.lock()
        self.commit("owned*.txt", owner="second", code=2)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)

    def test_moved_branch_refused_without_changes(self):
        self.lock()
        self.git("commit", "--allow-empty", "-qm", "Other commit")
        refs = self.git("show-ref")
        (self.repo / "owned*.txt").write_text("candidate\n", encoding="utf-8")
        self.commit("owned*.txt", code=2)
        self.assertEqual(self.git("show-ref"), refs)
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")

    def test_branch_moved_at_publication_refuses_and_preserves_refs_and_index(self):
        self.lock()
        (self.repo / "owned-other.txt").write_text("candidate\n", encoding="utf-8")
        (self.repo / "foreign.txt").write_text("competing staging\n", encoding="utf-8")
        self.git("add", "foreign.txt")
        index = self.repo / ".git" / "index"
        before = index.read_bytes()
        competing = self.git("commit-tree", "HEAD^{tree}", "-p", self.head, "-m", "Competing commit")
        refs = []
        real_git = shared_commit.git

        def git_with_competitor(*args, **kwargs):
            if args[0] == "update-ref" and not refs:
                self.git("update-ref", "refs/heads/work", competing, self.head)
                refs.append(self.git("show-ref"))
            return real_git(*args, **{"root": self.repo, **kwargs})

        output = self.commit_with_git(git_with_competitor, "owned-other.txt", code=2)

        self.assertEqual(output, "Branch moved before publication")
        self.assertEqual(refs, [self.git("show-ref")])
        self.assertEqual(self.git("rev-parse", "HEAD"), competing)
        self.assertEqual(index.read_bytes(), before)

    def test_added_child_preserves_staged_parent_and_syncs_independent_path(self):
        self.lock()
        parent = self.repo / "folder"
        parent.write_text("foreign staging\n", encoding="utf-8")
        self.git("add", "folder")
        self.git("update-index", "--chmod=+x", "folder")
        parent_oid = self.git("rev-parse", ":folder")
        parent.unlink()
        parent.mkdir()
        (parent / "new").write_text("candidate\n", encoding="utf-8")
        (self.repo / "owned-other.txt").write_text("independent\n", encoding="utf-8")

        output = self.commit("folder/new", "owned-other.txt")

        self.assertEqual(self.git("ls-files", "--stage", "--", "folder"), f"100755 {parent_oid} 0\tfolder")
        self.assertEqual(output, self.git("rev-parse", "HEAD") + ' sync-skipped ["folder/new"]')
        self.assertEqual(self.git("diff", "--name-only", self.head, "HEAD"), "folder/new\nowned-other.txt")
        self.assertEqual(self.git("show", ":owned-other.txt"), "independent")

    def test_added_parent_preserves_child_staged_before_publication(self):
        self.lock()
        (self.repo / "folder").write_text("candidate\n", encoding="utf-8")
        (self.repo / "owned-other.txt").write_text("independent\n", encoding="utf-8")
        child_oid = self.git("rev-parse", "HEAD:foreign.txt")
        real_git = shared_commit.git

        def git_with_competitor(*args, **kwargs):
            if args[0] == "update-ref":
                self.git("update-index", "--add", "--cacheinfo", f"100755,{child_oid},folder/other")
            return real_git(*args, **{"root": self.repo, **kwargs})

        output = self.commit_with_git(git_with_competitor, "folder", "owned-other.txt")

        self.assertEqual(self.git("ls-files", "--stage", "--", "folder"),
                         f"100755 {child_oid} 0\tfolder/other")
        self.assertEqual(output, self.git("rev-parse", "HEAD") + ' sync-skipped ["folder"]')
        self.assertEqual(self.git("diff", "--name-only", self.head, "HEAD"), "folder\nowned-other.txt")
        self.assertEqual(self.git("show", ":owned-other.txt"), "independent")

    def test_replacement_head_tree_does_not_supply_committed_paths(self):
        self.lock()
        empty_tree = self.git("hash-object", "-w", "-t", "tree", os.devnull)
        replacement = self.git("commit-tree", empty_tree, "-m", "Replacement")
        self.git("replace", self.head, replacement)
        (self.repo / "owned-other.txt").write_text("candidate\n", encoding="utf-8")

        self.commit("owned-other.txt")

        self.assertEqual(self.git("--no-replace-objects", "diff", "--name-only", self.head, "HEAD"),
                         "owned-other.txt")

    def test_missing_directory_cannot_clear_staged_descendant(self):
        self.lock()
        directory = self.repo / "foreign"
        directory.mkdir()
        child = directory / "staged.txt"
        child.write_text("staged\n", encoding="utf-8")
        self.git("add", "foreign/staged.txt")
        child.unlink()
        directory.rmdir()

        self.commit("foreign", code=2)

        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
        self.assertEqual(self.git("show", ":foreign/staged.txt"), "staged")

    def test_only_literal_owned_paths_land_and_sync(self):
        self.lock()
        (self.repo / "foreign.txt").write_text("staged\n", encoding="utf-8")
        (self.repo / "owned-other.txt").write_text("foreign dirty\n", encoding="utf-8")
        (self.repo / "owned*.txt").write_text("old staged edit\n", encoding="utf-8")
        self.git("--literal-pathspecs", "add", "--", "foreign.txt", "owned*.txt")
        (self.repo / "owned*.txt").write_text("owned worktree\n", encoding="utf-8")
        (self.repo / "deleted.txt").unlink()

        new_head, skipped = self.commit("owned*.txt", "deleted.txt").split(" ", 1)
        self.assertIn("sync-skipped", skipped)
        self.assertIn("owned*.txt", skipped)

        self.assertEqual(self.git("rev-parse", "HEAD"), new_head)
        self.assertEqual(self.git("rev-parse", "HEAD^"), self.head)
        self.assertEqual(self.git("log", "-1", "--format=%s"), "Shared change")
        self.assertEqual(self.git("diff", "--name-status", self.head, "HEAD"),
                         "D\tdeleted.txt\nM\towned*.txt")
        self.assertEqual(self.git("show", "HEAD:owned*.txt"), "owned worktree")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "foreign.txt\nowned*.txt")
        self.assertEqual(self.git("show", ":owned*.txt"), "old staged edit")
        self.assertEqual(self.git("show", ":foreign.txt"), "staged")
        self.assertEqual(self.git("diff", "--name-only"), "owned*.txt\nowned-other.txt")
        self.call("release", "--lock-id", self.lock_id)

    def test_all_skipped_keeps_index_bytes_including_unmerged_entries(self):
        self.lock()
        (self.repo / "foreign.txt").write_text("unrelated staged\n", encoding="utf-8")
        self.git("add", "foreign.txt")
        blob = self.git("rev-parse", "HEAD:owned*.txt")
        self.git("update-index", "--force-remove", "--", "owned*.txt")
        subprocess.run(
            ["git", "update-index", "--index-info"], cwd=self.repo, env=self.env, check=True,
            input=f"100644 {blob} 1\towned*.txt\n100644 {blob} 2\towned*.txt\n", text=True,
        )
        index = self.repo / ".git" / "index"
        before = index.read_bytes()
        (self.repo / "owned*.txt").write_text("candidate\n", encoding="utf-8")
        real_git = shared_commit.git

        def git_without_index_write(*args, **kwargs):
            self.assertNotIn("--index-info", args)
            return real_git(*args, **{"root": self.repo, **kwargs})

        output = self.commit_with_git(git_without_index_write, "owned*.txt")
        self.assertEqual(output.split()[0], self.git("rev-parse", "HEAD"))
        self.assertIn("sync-skipped", output)
        self.assertIn("owned*.txt", output)
        self.assertEqual(index.read_bytes(), before)

    def test_mode_only_index_change_is_skipped_and_preserved(self):
        self.lock()
        path = "owned-other.txt"
        blob = self.git("rev-parse", f"HEAD:{path}")
        self.git("update-index", "--chmod=+x", path)
        (self.repo / path).write_text("candidate\n", encoding="utf-8")

        output = self.commit(path)

        self.assertEqual(output, self.git("rev-parse", "HEAD") + f' sync-skipped ["{path}"]')
        self.assertEqual(self.git("ls-files", "--stage", "--", path), f"100755 {blob} 0\t{path}")

    def test_single_stage_two_entry_is_skipped_and_preserved(self):
        self.lock()
        path = "owned-other.txt"
        blob = self.git("rev-parse", f"HEAD:{path}")
        self.git("update-index", "--force-remove", "--", path)
        subprocess.run(
            ["git", "update-index", "--index-info"], cwd=self.repo, env=self.env, check=True,
            input=f"100644 {blob} 2\t{path}\n", text=True,
        )
        (self.repo / path).write_text("candidate\n", encoding="utf-8")

        output = self.commit(path)

        self.assertEqual(output, self.git("rev-parse", "HEAD") + f' sync-skipped ["{path}"]')
        self.assertEqual(self.git("ls-files", "--stage", "--", path), f"100644 {blob} 2\t{path}")

    def test_competing_index_writer_is_excluded_from_comparison_to_replacement(self):
        self.lock()
        (self.repo / "owned*.txt").write_text("candidate\n", encoding="utf-8")
        (self.repo / "foreign.txt").write_text("competing edit\n", encoding="utf-8")
        attempts = []
        real_git = shared_commit.git

        def git_with_competitor(*args, **kwargs):
            kwargs = {"root": self.repo, **kwargs}
            result = real_git(*args, **kwargs)
            if args[:2] == ("ls-files", "--stage") or "--index-info" in args:
                competing = subprocess.run(
                    ["git", "add", "foreign.txt"], cwd=self.repo, env=self.env,
                    capture_output=True, text=True,
                )
                attempts.append(competing)
            return result

        output = self.commit_with_git(git_with_competitor, "owned*.txt")
        self.assertEqual(len(attempts), 2)
        for attempt in attempts:
            self.assertNotEqual(attempt.returncode, 0)
            self.assertIn("index.lock", attempt.stderr)
        self.assertEqual(output, self.git("rev-parse", "HEAD"))
        self.assertEqual(self.git("show", ":owned*.txt"), "candidate")
        self.assertEqual(self.git("show", ":foreign.txt"), "base")

    def test_existing_git_index_lock_reports_published_commit_and_preserves_index(self):
        self.lock()
        git_dir = self.repo / ".git"
        index = (git_dir / "index").read_bytes()
        (git_dir / "index.lock").write_bytes(b"another writer")
        (self.repo / "owned*.txt").write_text("candidate\n", encoding="utf-8")
        output = self.commit("owned*.txt", code=1)
        published = self.git("rev-parse", "HEAD")
        self.assertNotEqual(published, self.head)
        self.assertIn(published, output)
        self.assertEqual((git_dir / "index").read_bytes(), index)
        self.assertEqual((git_dir / "index.lock").read_bytes(), b"another writer")

    def release_fixture(self):
        manifest = {
            "schema_version": 2, "components": {"core": {}, "extra": {"dependencies": ["core"]}},
            "files": [
                {"path": name, "component": component, "sha256": hashlib.sha256(b"base\n").hexdigest()}
                for name, component in (
                    ("foreign.txt", "core"), ("deleted.txt", "core"),
                    ("owned*.txt", "extra"), ("owned-other.txt", "core"),
                )
            ],
        }
        raw = (json.dumps(manifest, indent=2) + "\n").encode()
        (self.repo / "release-manifest.json").write_bytes(raw)
        checks = [
            f"{row['sha256']}  {row['path']}\n" for row in reversed(manifest["files"])
        ]
        checks.append(f"{hashlib.sha256(raw).hexdigest()}  release-manifest.json\n")
        (self.repo / "checksums.sha256").write_text("".join(checks), encoding="utf-8")
        self.git("add", "release-manifest.json", "checksums.sha256")
        self.git("commit", "-qm", "Release fixture")
        self.head = self.git("rev-parse", "HEAD")

    def test_release_rows_from_staged_blobs_with_change_additions_and_deletion(self):
        self.release_fixture()
        self.lock()
        dirty = b"dirty metadata\n"
        for name in ("release-manifest.json", "checksums.sha256"):
            (self.repo / name).write_bytes(dirty)
        self.git("add", "checksums.sha256")
        (self.repo / ".git" / "info" / "attributes").write_text("owned*.txt text eol=lf\n", encoding="utf-8")
        (self.repo / "owned*.txt").write_bytes(b"candidate\r\n")
        for name in ("new-a.txt", "new-b.txt"):
            (self.repo / name).write_bytes(name.encode())
        (self.repo / "deleted.txt").unlink()
        options = ("--release-rows", "--new-row", "new-a.txt=core",
                   "--new-row", str(self.repo / "new-b.txt") + "=extra")
        for paths in (
            ("new-b.txt", "owned*.txt", "new-a.txt", "deleted.txt"),
            ("deleted.txt", "new-a.txt", "new-b.txt", "owned*.txt"),
        ):
            with self.subTest(paths=paths):
                self.git("update-ref", "refs/heads/work", self.head)
                self.git("read-tree", self.head)
                self.git("add", "checksums.sha256")
                output = self.commit(*paths, options=options)
                self.assertIn("sync-skipped", output)
                self.assertIn("checksums.sha256", output)
                self.assertEqual(self.git("show", ":checksums.sha256"), dirty.decode().strip())
                manifest_bytes = (self.git("show", "HEAD:release-manifest.json") + "\n").encode()
                self.assertEqual(self.git("show", ":release-manifest.json"), manifest_bytes.decode().rstrip())
                manifest = json.loads(manifest_bytes)
                rows = manifest["files"]
                added = [name for name in paths if name.startswith("new-")]
                self.assertEqual([row["path"] for row in rows],
                                 ["foreign.txt", "owned*.txt", "owned-other.txt", *added])
                self.assertEqual(list(rows[1]), ["path", "component", "sha256"])
                self.assertEqual(rows[1]["component"], "extra")
                self.assertEqual(rows[1]["sha256"], hashlib.sha256(b"candidate\n").hexdigest())
                self.assertEqual((self.repo / "owned*.txt").read_bytes(), b"candidate\r\n")
                self.assertEqual({row["path"]: row["component"] for row in rows[-2:]},
                                 {"new-a.txt": "core", "new-b.txt": "extra"})
                lines = self.git("show", "HEAD:checksums.sha256").splitlines()
                self.assertEqual([line.split("  ", 1)[1] for line in lines],
                                 ["owned-other.txt", "owned*.txt", "foreign.txt", *added,
                                  "release-manifest.json"])
                self.assertEqual(lines[-1], hashlib.sha256(manifest_bytes).hexdigest()
                                 + "  release-manifest.json")
                for name in ("release-manifest.json", "checksums.sha256"):
                    self.assertEqual((self.repo / name).read_bytes(), dirty)
                archive = subprocess.check_output(["git", "archive", "HEAD"], cwd=self.repo, env=self.env)
                with tempfile.TemporaryDirectory() as clean, tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                    root = Path(clean).resolve()
                    for member in tar:
                        (root / member.name).write_bytes(tar.extractfile(member).read())
                    kit.payload(root, [])

    def package_fixture(self, *files, component="sample"):
        """A committed package folder; it lists the shared file, whose bytes stay in the core."""
        folder = self.repo / "packages" / component
        (self.repo / "tools").mkdir(exist_ok=True)
        rows = []
        for name in files:
            path = (self.repo if name == shared_commit.SHARED else folder) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"base\n")
            rows.append({"path": name, "component": component, "sha256": hashlib.sha256(b"base\n").hexdigest()})
        raw = (json.dumps({"schema_version": 2, "version": "1", "components": {component: {"required": True}},
                           "files": rows}, indent=2) + "\n").encode()
        (folder / "release-manifest.json").write_bytes(raw)
        (folder / "checksums.sha256").write_text("".join(
            f"{row['sha256']}  {row['path']}\n" for row in rows
        ) + f"{hashlib.sha256(raw).hexdigest()}  release-manifest.json\n", encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-qm", "Package fixture")
        self.head = self.git("rev-parse", "HEAD")

    def rows(self, folder=""):
        rows = json.loads(self.git("show", f"HEAD:{folder}release-manifest.json"))["files"]
        listed = dict(reversed(line.split("  ", 1)) for line in
                      self.git("show", f"HEAD:{folder}checksums.sha256").splitlines())
        manifest = (self.git("show", f"HEAD:{folder}release-manifest.json") + "\n").encode()
        self.assertEqual(listed.pop("release-manifest.json"), hashlib.sha256(manifest).hexdigest())
        found = {row["path"]: row["sha256"] for row in rows}
        self.assertEqual(found, listed)
        return found

    def test_release_rows_go_to_the_inventory_of_the_package(self):
        self.release_fixture()
        self.package_fixture("a.txt", "gone.txt")
        self.lock()
        core = self.git("show", "HEAD:release-manifest.json")
        folder = self.repo / "packages/sample"
        (folder / "a.txt").write_bytes(b"changed\n")
        (folder / "new.txt").write_bytes(b"new\n")
        (folder / "gone.txt").unlink()
        paths = [f"packages/sample/{name}" for name in ("a.txt", "new.txt", "gone.txt")]
        for component in ("core", "other"):
            self.assertIn("component", self.commit(*paths, code=2, options=(
                "--release-rows", "--new-row", f"packages/sample/new.txt={component}")))
        self.commit(*paths, options=("--release-rows", "--new-row", "packages/sample/new.txt=sample"))
        self.assertEqual(self.rows("packages/sample/"), {
            "a.txt": hashlib.sha256(b"changed\n").hexdigest(), "new.txt": hashlib.sha256(b"new\n").hexdigest()})
        self.assertEqual(self.git("show", "HEAD:release-manifest.json"), core)

    def test_shared_file_updates_the_core_and_every_package_that_lists_it(self):
        self.release_fixture()
        self.package_fixture("a.txt", shared_commit.SHARED)
        self.package_fixture("b.txt", component="other")
        manifest = json.loads((self.repo / "release-manifest.json").read_text())
        manifest["files"].append({"path": shared_commit.SHARED, "component": "core",
                                  "sha256": hashlib.sha256(b"base\n").hexdigest()})
        (self.repo / "release-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        with (self.repo / "checksums.sha256").open("a") as stream:
            stream.write(f"{hashlib.sha256(b'base' + bytes([10])).hexdigest()}  {shared_commit.SHARED}\n")
        self.git("commit", "-qam", "List the shared file")
        self.head = self.git("rev-parse", "HEAD")
        self.lock()
        other = self.git("show", "HEAD:packages/other/release-manifest.json")
        shared = self.repo / shared_commit.SHARED
        shared.unlink()
        self.assertIn("still lists", self.commit(shared_commit.SHARED, options=("--release-rows",), code=2))
        shared.write_bytes(b"changed\n")
        self.commit(shared_commit.SHARED, options=("--release-rows",))
        changed = hashlib.sha256(b"changed\n").hexdigest()
        self.assertEqual(self.rows()[shared_commit.SHARED], changed)
        self.assertEqual(self.rows("packages/sample/")[shared_commit.SHARED], changed)
        self.assertEqual(self.git("show", "HEAD:packages/other/release-manifest.json"), other)

    def test_package_metadata_is_generated_and_an_unknown_package_is_refused(self):
        self.release_fixture()
        self.package_fixture("a.txt")
        self.lock()
        for name in ("release-manifest.json", "checksums.sha256"):
            self.assertIn("generated", self.commit(f"packages/sample/{name}", options=("--release-rows",), code=2))
        path = self.repo / "packages/unknown/a.txt"
        path.parent.mkdir()
        path.write_bytes(b"a\n")
        self.assertIn("no manifest", self.commit("packages/unknown/a.txt", code=2, options=(
            "--release-rows", "--new-row", "packages/unknown/a.txt=core")))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)

    def test_a_copy_of_the_shared_file_and_a_core_row_under_packages_are_refused(self):
        self.release_fixture()
        self.package_fixture("a.txt", shared_commit.SHARED)
        self.lock()
        for name, component, reason in ((f"packages/sample/{shared_commit.SHARED}", "sample", "holds no copy"),
                                        ("packages/notes.md", "core", "inside a package folder")):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"copy\n")
            self.assertIn(reason, self.commit(name, code=2, options=("--release-rows", "--new-row", f"{name}={component}")))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.head)

    def test_invalid_release_mappings_and_generated_inputs_refuse_before_publication(self):
        self.release_fixture()
        (self.repo / "unlisted.txt").write_bytes(b"unlisted\n")
        self.git("add", "unlisted.txt")
        self.git("commit", "-qm", "Unlisted baseline")
        self.head = self.git("rev-parse", "HEAD")
        self.lock()
        (self.repo / "new.txt").write_bytes(b"new\n")
        index = self.repo / ".git" / "index"
        before = index.read_bytes()
        cases = (
            ("new.txt", ("--release-rows",), "missing"),
            ("new.txt", ("--release-rows", "--new-row", "new.txt=unknown"), "component"),
            ("new.txt", ("--new-row", "new.txt=core"), "--release-rows"),
            ("owned*.txt", ("--release-rows", "--new-row", "new.txt=core"), "extra"),
            ("new.txt", ("--release-rows", "--new-row", "new.txt=core",
                         "--new-row", "./new.txt=core"), "duplicate"),
            ("unlisted.txt", ("--release-rows",), "unlisted"),
            ("release-manifest.json", ("--release-rows",), "generated"),
            ("checksums.sha256", ("--release-rows",), "generated"),
        )
        for name, options, message in cases:
            with self.subTest(name=name, options=options):
                self.assertIn(message, self.commit(name, options=options, code=2).lower())
                self.assertEqual(self.git("rev-parse", "HEAD"), self.head)
                self.assertEqual(index.read_bytes(), before)
