"""Commit selected files from a shared checkout on one fixed branch.

Acquire the lock with an owner name. Use the returned lock ID for commit and
release, with one operation at a time per acquisition. Commit selected paths
through a private index, publish with an expected-head check, then sync matching
shared index entries. Status reports free, held with age, or incomplete.

Owner-only recovery: pause all writers, drain pending calls and confirm the
holder is inactive. Reread status and reconcile any published commit and index.
Keep writers stopped while using break --holder NAME for a matching owner or
while manually cleaning up an incomplete lock with missing or unreadable owner
data. The helper never reclaims a lock automatically.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import stat
import subprocess
import tempfile
import time


MANIFEST = "release-manifest.json"
CHECKSUMS = "checksums.sha256"
PACKAGES = "packages"
SHARED = "tools/checkout.py"  # export_release.SHARED: packages record its hash without holding a copy


class Refused(Exception):
    """The requested operation does not meet a protocol precondition."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused(message)


def git(*args, root=None, env=None, data=None):
    return subprocess.run(
        ["git", "--no-replace-objects", "--literal-pathspecs", *args],
        cwd=root, env=env, input=data, capture_output=True, check=True,
    ).stdout


def git_line(*args, **kwargs):
    return os.fsdecode(git(*args, **kwargs)).removesuffix("\n")


def lock_field(lock, field):
    try:
        value = (lock / field).read_bytes().decode("utf-8")
    except (OSError, UnicodeError):
        return None
    line = value.removesuffix("\n")
    return line if value.endswith("\n") and line.splitlines() == [line] and line else None


def acquire(lock, owner):
    try:
        lock.mkdir()
    except FileExistsError:
        owner_name = lock_field(lock, "owner") or "unknown owner"
        raise Refused(f"Lock held by {owner_name}") from None
    lock_id = secrets.token_hex(16)
    (lock / "owner").write_text(owner + "\n", encoding="utf-8")
    (lock / "id").write_text(lock_id + "\n", encoding="utf-8")
    return lock_id


def status(lock):
    try:
        modified = lock.stat().st_mtime
    except FileNotFoundError:
        return "free"
    owner = lock_field(lock, "owner")
    if owner is None or lock_field(lock, "id") is None:
        return "incomplete"
    return f"held {owner} age={max(0, int(time.time() - modified))}s"


def branch_head(ref, root, env):
    try:
        return git_line("rev-parse", "--verify", "--quiet", ref, root=root, env=env)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return None
        raise


def check_file_paths(paths, root, env):
    # Git's literal pathspecs still match directory descendants.
    entries = git("ls-files", "-z", "--", *paths, root=root, env=env).split(b"\0")
    if set(entries) - {b"", *(os.fsencode(path) for path in paths)}:
        raise Refused("Select files individually, without directory paths")


def normalize_path(name, root):
    path = Path(os.path.abspath(name))
    if not name or not path.is_relative_to(root) or (path.is_dir() and not path.is_symlink()):
        raise Refused("Select literal files inside the checkout")
    return path.relative_to(root).as_posix()


def index_entries(root, env, paths):
    entries = {}
    for record in git("ls-files", "--stage", "-z", "--", *paths, root=root, env=env).split(b"\0"):
        if record:
            info, path = record.split(b"\t", 1)
            mode, oid, stage = info.split()
            entries.setdefault(os.fsdecode(path), []).append((mode, oid, stage))
    return entries


def tree_entries(tree, root, env, paths):
    entries = {}
    for record in git("ls-tree", "-r", "-z", tree, "--", *paths, root=root, env=env).split(b"\0"):
        if record:
            info, path = record.split(b"\t", 1)
            mode, _, oid = info.split()
            entries[os.fsdecode(path)] = [(mode, oid, b"0")]
    return entries


def update_entries(root, env, records):
    git("-c", "core.splitIndex=false", "update-index", "-z", "--index-info",
        root=root, env=env, data=b"".join(
            mode + b" " + oid + b"\t" + os.fsencode(path) + b"\0" for mode, oid, path in records
        ))


def package_folder(path):
    parts = path.split("/")
    return "/".join(parts[:2]) + "/" if parts[0] == PACKAGES and len(parts) > 2 else ""


def lists_shared_file(head, folder, root, env):
    try:
        manifest = json.loads(git("show", f"{head}:{folder}{MANIFEST}", root=root, env=env))
        return any(row["path"] == SHARED for row in manifest["files"])
    except (ValueError, KeyError, TypeError) as error:
        raise Refused("Invalid release metadata in the expected head") from error


def rebuild_release(args, paths, root, env):
    """Rebuild the rows of every inventory the paths belong to: the core's, or the one of their package."""
    head = args.expect_head
    manifests = git("ls-tree", "-r", "-z", "--name-only", head, "--", PACKAGES, root=root, env=env)
    packages = {package_folder(name) for name in map(os.fsdecode, manifests.split(b"\0"))
                if name == package_folder(name) + MANIFEST}
    mappings = {}
    for mapping in args.new_row:
        name, separator, component = mapping.rpartition("=")
        if not separator:
            raise Refused("New row must name a path and a known component")
        path = normalize_path(name, root)
        if path in mappings:
            raise Refused("Duplicate new row mapping")
        mappings[path] = component

    groups = {}
    for path in [*paths, *(path for path in mappings if path not in paths)]:
        folder = package_folder(path)
        if path.startswith(PACKAGES + "/") and not folder:
            raise Refused("A file under packages/ belongs inside a package folder")
        if folder and folder not in packages:
            raise Refused("Package has no manifest in the expected head")
        if folder and path == folder + SHARED:
            raise Refused("A package records the shared file and holds no copy of it")
        selected, new_rows = groups.setdefault(folder, ([], {}))
        if path in paths:
            selected.append(path)
        if path in mappings:
            new_rows[path] = mappings[path]
    if SHARED in paths:
        users = [folder for folder in sorted(packages) if lists_shared_file(head, folder, root, env)]
        if users and SHARED not in index_entries(root, env, [SHARED]):
            raise Refused("A package still lists the shared file")
        for folder in users:
            groups.setdefault(folder, ([], {}))[0].append(SHARED)
    for folder, (selected, new_rows) in groups.items():
        rebuild_inventory(head, folder, selected, new_rows, root, env)


def rebuild_inventory(head, folder, paths, mappings, root, env):
    try:
        manifest = json.loads(git("show", f"{head}:{folder}{MANIFEST}", root=root, env=env))
        rows = {row["path"]: row for row in manifest["files"]}
        components = manifest["components"]
        checksum_lines = git("show", f"{head}:{folder}{CHECKSUMS}", root=root, env=env).decode()
        checksums = dict((path, digest) for digest, path in (
            line.split("  ", 1) for line in checksum_lines.removesuffix("\n").split("\n")
        ) if path != MANIFEST)
    except (ValueError, KeyError, TypeError) as error:
        raise Refused("Invalid release metadata in the expected head") from error
    if rows.keys() != checksums.keys():
        raise Refused("Release inventories differ in the expected head")

    if any(component not in components for component in mappings.values()):
        raise Refused("New row must name a path and a known component")

    previous = tree_entries(head, root, env, paths)
    staged = index_entries(root, env, paths)
    added = [path for path in paths if path in staged and path not in previous]
    if set(added) - mappings.keys():
        raise Refused("Missing new row mapping for added payload")
    if mappings.keys() - set(added):
        raise Refused("Extra new row mapping")
    for path in paths:
        name = path.removeprefix(folder)
        if path in previous and name not in rows:
            raise Refused("Selected existing path is unlisted in the manifest")
        if path not in staged:
            rows.pop(name, None)
            checksums.pop(name, None)
    for path in paths:
        if path not in staged:
            continue
        (mode, oid, _), = staged[path]
        if mode not in (b"100644", b"100755") or "\n" in path or "\r" in path:
            raise Refused("Release payload must be a regular file with a single-line path")
        blob = git("cat-file", "blob", oid.decode(), root=root, env=env)
        digest = hashlib.sha256(blob).hexdigest()
        name = path.removeprefix(folder)
        if path in mappings:
            rows[name] = {"path": name, "sha256": digest, "component": mappings[path]}
        else:
            rows[name]["sha256"] = digest
        checksums[name] = digest

    manifest["files"] = list(rows.values())
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode()
    checksums[MANIFEST] = hashlib.sha256(manifest_bytes).hexdigest()
    checksum_bytes = "".join(f"{digest}  {path}\n" for path, digest in checksums.items()).encode()
    generated = tree_entries(head, root, env, [folder + MANIFEST, folder + CHECKSUMS])
    records = []
    for path, data in ((folder + MANIFEST, manifest_bytes), (folder + CHECKSUMS, checksum_bytes)):
        oid = git("hash-object", "-w", "--stdin", root=root, env=env, data=data).strip()
        records.append((generated[path][0][0], oid, path))
    update_entries(root, env, records)


def sync_index(head, new, root, env, snapshot):
    index = root / git_line("rev-parse", "--git-path", "index", root=root, env=env)
    lock = index.with_name(index.name + ".lock")
    updated = False
    # Exclusive creation shares Git's lock protocol. Never remove someone else's lock.
    with lock.open("xb") as destination:
        try:
            try:
                shutil.copyfile(index, snapshot)
                mode = stat.S_IMODE(index.stat().st_mode)
                os.fchmod(destination.fileno(), mode)
            except FileNotFoundError as error:
                if error.filename != str(index):
                    raise
            snapshot_env = {**env, "GIT_INDEX_FILE": str(snapshot)}
            changed = git("diff-tree", "-r", "--no-renames", "--name-only", "-z", head, new,
                          root=root, env=env)
            paths = [os.fsdecode(path) for path in changed.split(b"\0") if path]
            if not paths:
                return []
            before = tree_entries(head, root, env, paths)
            after = tree_entries(new, root, env, paths)
            additions = after.keys() - before.keys()
            current = index_entries(root, snapshot_env, [] if additions else paths)
            eligible = {path for path in paths if current.get(path) == before.get(path)}
            deletions = eligible - after.keys()
            if additions & eligible:
                # Git can silently remove conflicting index entries when adding a path.
                retained = current.keys() - deletions
                occupied_directories = {
                    str(parent) for path in retained for parent in PurePosixPath(path).parents
                }
                for path in additions & eligible:
                    if path in occupied_directories or any(
                        str(parent) in retained for parent in PurePosixPath(path).parents
                    ):
                        eligible.remove(path)
            skipped = [path for path in paths if path not in eligible]
            if not eligible:
                return skipped
            records = [(b"0", b"0" * len(head), path) for path in paths if path in deletions]
            records.extend((*after[path][0][:2], path) for path in paths if path in eligible and path in after)
            update_entries(root, snapshot_env, records)
            with snapshot.open("rb") as source:
                shutil.copyfileobj(source, destination)
            destination.close()
            os.replace(lock, index)
            updated = True
            return skipped
        finally:
            if not updated:
                lock.unlink()


def commit(args):
    root = Path(git_line("rev-parse", "--show-toplevel")).resolve()
    ref = f"refs/heads/{args.branch}"
    env = os.environ.copy()
    env.pop("GIT_INDEX_FILE", None)
    git("check-ref-format", ref, root=root, env=env)
    if branch_head(ref, root, env) != args.expect_head:
        raise Refused("Branch does not match the expected head")

    if args.new_row and not args.release_rows:
        raise Refused("--new-row requires --release-rows")
    paths = list(dict.fromkeys(normalize_path(name, root) for name in args.path))
    if args.release_rows and any(
        path.removeprefix(package_folder(path)) in (MANIFEST, CHECKSUMS) for path in paths
    ):
        raise Refused("Release metadata paths are generated outputs")
    check_file_paths(paths, root, env)
    message_file = Path(args.message_file).absolute()

    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root.is_relative_to(root):
        temp_root = Path("/tmp").resolve()
    if temp_root.is_relative_to(root):
        raise OSError("No temporary index directory outside the checkout")
    with tempfile.TemporaryDirectory(dir=temp_root) as temporary:
        private_env = {**env, "GIT_INDEX_FILE": str(Path(temporary) / "index")}
        git("read-tree", args.expect_head, root=root, env=private_env)
        git("update-index", "--add", "--remove", "--", *paths, root=root, env=private_env)
        check_file_paths(paths, root, private_env)
        if args.release_rows:
            rebuild_release(args, paths, root, private_env)
        tree = git_line("write-tree", root=root, env=private_env)
        new = git_line("commit-tree", tree, "-p", args.expect_head, "-F", message_file,
                       root=root, env=private_env)

        try:
            git("update-ref", ref, new, args.expect_head, root=root, env=env)
        except subprocess.CalledProcessError:
            if branch_head(ref, root, env) != args.expect_head:
                raise Refused("Branch moved before publication") from None
            raise
        try:
            skipped = sync_index(args.expect_head, new, root, env, Path(temporary) / "snapshot")
        except (OSError, subprocess.CalledProcessError) as error:
            raise OSError(f"Published {new} but shared index sync failed: {error_message(error)}") from error
    return f"{new} sync-skipped {json.dumps(skipped)}" if skipped else new


def error_message(error):
    if isinstance(error, subprocess.CalledProcessError):
        return os.fsdecode(error.stderr).strip() or f"Git exited {error.returncode}"
    return str(error)


def run(args):
    lock = Path(git_line("rev-parse", "--absolute-git-dir")) / "ai-factory-commit.lock"
    if args.command == "status":
        return status(lock)
    owner = args.holder if args.command == "break" else args.owner
    if not owner or owner.splitlines() != [owner]:
        raise Refused("Use a nonempty single-line owner name")
    if args.command == "lock":
        return acquire(lock, owner)
    current_owner = lock_field(lock, "owner")
    if current_owner != owner:
        raise Refused(f"Lock owner is {current_owner or 'unknown or absent'}")
    if args.command != "break" and lock_field(lock, "id") != args.lock_id:
        raise Refused("Lock ID does not match this acquisition")
    if args.command == "commit":
        return commit(args)
    (lock / "id").unlink(missing_ok=True)
    (lock / "owner").unlink()
    lock.rmdir()
    return f"Broke lock held by {owner}" if args.command == "break" else "Lock released"


def main():
    parser = Parser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("lock").add_argument("--owner", required=True)
    commands.add_parser("status", help="report lock state without the acquisition ID")
    commands.add_parser("break", help="owner-only recovery with all writers stopped").add_argument(
        "--holder", required=True,
    )
    release = commands.add_parser("release")
    release.add_argument("--owner", required=True)
    release.add_argument("--lock-id", required=True)
    candidate = commands.add_parser("commit")
    candidate.add_argument("--owner", required=True)
    candidate.add_argument("--lock-id", required=True)
    candidate.add_argument("--branch", required=True)
    candidate.add_argument("--expect-head", required=True)
    candidate.add_argument("--message-file", required=True)
    candidate.add_argument("--path", action="append", required=True)
    candidate.add_argument("--release-rows", action="store_true")
    candidate.add_argument("--new-row", action="append", default=[], metavar="PATH=COMPONENT")
    try:
        print(run(parser.parse_args()))
    except Refused as error:
        print(" ".join(str(error).splitlines()))
        return 2
    except (OSError, subprocess.CalledProcessError, UnicodeError) as error:
        print(" ".join(error_message(error).splitlines()))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
