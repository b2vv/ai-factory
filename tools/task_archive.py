"""Inspect task archives using local Git objects and print retention proposals."""
import argparse
from bisect import bisect_right
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from html import unescape
from html.entities import html5
import os
import re
import shlex
import subprocess
from urllib.parse import unquote, urlsplit


MAX_MARKDOWN = 2 * 1024 * 1024
REGULAR = {"100644", "100755"}
DIRECTORY = "040000"
SYMLINK = "120000"
RECORD_NAMES = {"journal.md", "plan.md", "review.md"}
SHA = re.compile(r"(?<!\w)(?:blob:(?:[0-9a-f]{64}|[0-9a-f]{40})|(?P<oid>[0-9a-f]{7,40}))(?!\w)", re.I)
HEX = re.compile(rb"[0-9a-f]{40}|[0-9a-f]{64}")
# Try a scheme only at the start of a scheme token, even on a long line.
URL = re.compile(
    r"(?:(?<![a-z0-9+.-])(?:file:(?=/|[a-z]:[\\/]|\\\\)|[a-z][a-z0-9+.-]*://)|//)"
    r"[^\s<>\"'`(),]+",
    re.I,
)
HOST_PATH = re.compile(
    r"(?<![\w./\\:%-])(?:/(?:[^/\s<>\"'`()]+/)+[^/\s<>\"'`()]+"
    r"|/(?:Users|home|root|Volumes|private|tmp|var|etc|opt|mnt|media|srv|usr|run)/"
    r"|[a-z]:[\\/]|\\\\)",
    re.I,
)
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
PR_PATH = re.compile(r"^/[^/]+/[^/]+/(pull|pull-requests)/[0-9]+(?:/|$)")
MERGE_REQUEST_PATH = re.compile(r"^/[^/]+/[^/]+/(?:(?!-/)[^/]+/)*-/merge_requests/[0-9]+(?:/|$)")
PR_ROUTES = {"github.com": "pull", "bitbucket.org": "pull-requests", "gitlab.com": "merge_requests"}
REVISION_SEGMENT = re.compile(r"([0-9a-f]{7,40})(?:\.[a-z0-9][a-z0-9._-]*)?", re.I)
QUOTE = re.compile(r"(?: {0,3}>[ \t]?)+")
FENCE = re.compile(r"^ {0,3}(?P<mark>`{3,}|~{3,})(?P<rest>.*)$")
TICKS = re.compile(r"`+")
PARAGRAPH_BREAK = re.compile(r"\n[ \t\r]*\n")
LABEL_TEXT = r"(?:\\[^\n]|[^\[\]\\\n])+"
BRACKET = re.compile(r"\\[\[\]\\]|[\[\]]|\n[ \t\r]*\n")
DEFINITION = re.compile(r"^ {0,3}\[(" + LABEL_TEXT + r")\]:[ \t]*(?:\r?\n[ \t]*)?", re.M)
ANGLE_DESTINATION = re.compile(r"<((?:\\[^\n]|[^<>\\\n])*)>")
TITLE_END = re.compile(r"""(?:[ \t\r\n]+(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^)\\])*\)))?[ \t\r\n]*\)""")
TITLE_TEXT = re.compile(r"""[ \t]+(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^)\\])*\))[ \t]*""")
ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
DESTINATION_ESCAPE = re.compile(ESCAPE.pattern + r"|&(#(?:[0-9]{1,7}|[xX][0-9a-fA-F]{1,6})|[a-zA-Z][a-zA-Z0-9]{1,31});")
CLOSE_DATE = re.compile(r"^Closed: (\d{4}-\d{2}-\d{2})[ \t]*\r?$", re.M)
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class Incomplete(Exception):
    pass


@dataclass(frozen=True)
class Object:
    mode: str
    oid: str


def git(*args, discard=False, data=None):
    # Avoid optional index writes, local replacement objects and promisor fetches.
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="")
    return subprocess.run(
        ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", *args],
        stdout=subprocess.DEVNULL if discard else subprocess.PIPE,
        stderr=subprocess.PIPE,
        input=data,
        env=env,
    )


def read_git(*args, reason, discard=False, data=None):
    result = git(*args, discard=discard, data=data)
    if result.returncode:
        raise Incomplete(reason)
    return result.stdout


def resolve_ref(ref, remote):
    if ref is None:
        remote_head = f"refs/remotes/{remote}/HEAD"
        ref = os.fsdecode(read_git(
            "symbolic-ref", "--quiet", remote_head, reason=f"missing default ref {remote_head}",
        ).rstrip(b"\n"))
        if not ref.startswith(f"refs/remotes/{remote}/") or ref == remote_head:
            raise Incomplete(f"{remote_head} does not identify a default branch of {remote}")

    oid = read_git(
        "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}",
        reason=f"cannot resolve commit for {ref}",
    ).strip()
    if not HEX.fullmatch(oid):
        raise Incomplete(f"cannot resolve commit for {ref}")
    return ref, oid.decode("ascii")


def snapshot(oid, staged):
    intent_only = set()
    if staged:
        rows = read_git(
            "ls-files", "--full-name", "--stage", "-z", reason="cannot read index",
        )
        # Compare the views so an intent-to-add placeholder never stands in for a blob.
        diff = ("diff", "--cached", "--no-renames", "--name-status", "--diff-filter=AD", "-z")
        visible = read_git(*diff, "--ita-visible-in-index", reason="cannot inspect staged additions")
        invisible = read_git(*diff, "--ita-invisible-in-index", reason="cannot inspect staged changes")
        visible_fields = visible.split(b"\0")
        invisible_fields = invisible.split(b"\0")
        additions = {p for status, p in zip(visible_fields[::2], visible_fields[1::2]) if status == b"A"}
        actual = {p: status for status, p in zip(invisible_fields[::2], invisible_fields[1::2])}
        missing = {os.fsdecode(p) for p in additions.difference(actual)}
        missing.update(os.fsdecode(p) for p, status in actual.items() if status == b"D")
    else:
        rows = read_git("ls-tree", "-rz", "-t", oid, reason=f"cannot read tree for {oid}")

    objects = {}
    for row in rows.split(b"\0"):
        if not row:
            continue
        metadata, raw_path = row.split(b"\t", 1)
        path = os.fsdecode(raw_path)
        if staged:
            mode, blob, stage = metadata.decode("ascii").split()
            if stage != "0":
                raise Incomplete(f"{path}: index contains an unresolved merge")
            if path in missing:
                # An ordinary staged deletion has no index row.
                intent_only.add(path)
                continue
        else:
            mode, _, blob = metadata.decode("ascii").split()
        objects[path] = Object(mode, blob)

    if staged:
        for path in list(objects):
            parent = path
            while "/" in parent:
                parent = parent.rsplit("/", 1)[0]
                if parent in objects:
                    break
                objects[parent] = Object(DIRECTORY, "")
    return objects, intent_only


def file_size(obj):
    return int(read_git("cat-file", "-s", obj.oid, reason="blob size unavailable"))


def markdown(obj):
    if file_size(obj) > MAX_MARKDOWN:
        raise Incomplete("Markdown exceeds 2 MiB")
    data = read_git("cat-file", "blob", obj.oid, reason="Markdown blob unavailable")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise Incomplete("Markdown is not UTF-8") from None


def blank(text):
    return re.sub(r"[^\r\n]", " ", text)


def without_code(text, strip_quotes=False):
    blocks = []
    fence = None
    fence_depth = 0
    for line in text.splitlines(keepends=True):
        quote = QUOTE.match(line)
        depth = quote[0].count(">") if quote else 0
        content = line[quote.end():] if quote else line
        if fence and depth < fence_depth:
            fence = None
        match = FENCE.match(content.rstrip("\r\n"))
        if fence:
            blocks.append(blank(line))
            if match and depth == fence_depth:
                mark, rest = match.groups()
                if mark[0] == fence[0] and len(mark) >= len(fence) and not rest.strip():
                    fence = None
        elif match and (match["mark"][0] == "~" or "`" not in match["rest"]):
            fence = match["mark"]
            fence_depth = depth
            blocks.append(blank(line))
        else:
            blocks.append(content if strip_quotes else line)

    prose = "".join(blocks)
    # Find equal-length delimiter pairs within each paragraph. Preserve offsets.
    pieces = []
    end = 0
    for part in PARAGRAPH_BREAK.split(prose):
        start = prose.find(part, end)
        pieces.append(prose[end:start])
        end = start + len(part)
        ticks = list(TICKS.finditer(part))
        next_delimiter = {}
        pairs = {}
        for tick in reversed(ticks):
            length = len(tick[0])
            if length in next_delimiter:
                pairs[tick.start()] = next_delimiter[length]
            next_delimiter[length] = tick
        cursor = 0
        for tick in ticks:
            closing = pairs.get(tick.start())
            if tick.start() < cursor or closing is None:
                continue
            escapes = tick.start()
            while escapes > 0 and part[escapes - 1] == "\\":
                escapes -= 1
            if (tick.start() - escapes) % 2:
                continue
            pieces.extend((part[cursor:tick.start()], blank(part[tick.start():closing.end()])))
            cursor = closing.end()
        pieces.append(part[cursor:])
    pieces.append(prose[end:])
    return "".join(pieces)


def destination(text, start, inline):
    if text[start:start + 1] == "<":
        match = ANGLE_DESTINATION.match(text, start)
        if match:
            return match[1], match.end()
        return None
    depth = 0
    end = start
    while end < len(text):
        char = text[end]
        if char.isspace() or char in "<>":
            break
        if char == "\\" and end + 1 < len(text) and ESCAPE.match(text, end):
            end += 2
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                break
            depth -= 1
        end += 1
    if depth or (end == start and not inline):
        return None
    return text[start:end], end


def links(text):
    """Yield destinations with offsets, including the definitions of reference links."""
    definition_lines = set()
    starts = [0] + [match.end() for match in re.finditer("\n", text)]

    for match in DEFINITION.finditer(text):
        target = destination(text, match.end(), inline=False)
        if target is None:
            continue
        raw, end = target
        line_end = text.find("\n", end)
        remainder = text[end:None if line_end == -1 else line_end].rstrip("\r")
        if remainder.strip() and not TITLE_TEXT.fullmatch(remainder):
            continue
        definition_lines.update(range(bisect_right(starts, match.start()), bisect_right(starts, end) + 1))
        yield bisect_right(starts, match.end()), raw, match.end(), end

    skip_before = 0
    depth = 0
    for match in BRACKET.finditer(text):
        line = bisect_right(starts, match.start())
        if line in definition_lines or match.start() < skip_before:
            continue
        token = match[0]
        if token == "[":
            depth += 1
            continue
        if token.startswith("\n"):
            depth = 0
        if token != "]" or not depth:
            continue
        depth -= 1
        end = match.end()
        if text[end:end + 1] == "(":
            start = end + 1
            while start < len(text) and text[start] in " \t\r\n":
                start += 1
            target = destination(text, start, inline=True)
            if target:
                raw, end = target
                closing = TITLE_END.match(text, end)
                if closing:
                    skip_before = closing.end()
                    yield bisect_right(starts, start), raw, start, end
                    continue


def absolute_path(value):
    return value.startswith(("/", "\\\\")) or bool(re.match(r"^[a-z]:[\\/]", value, re.I))


def url_parts(value):
    try:
        return urlsplit(value)
    except ValueError:
        return None


def loopback(url):
    if url and "%" in url.netloc:
        url = url_parts("//" + unquote(url.netloc, errors="surrogateescape"))
    return url and url.hostname and url.hostname.lower().rstrip(".") in LOCAL_HOSTS


def pull_request(url, path):
    if url.scheme not in ("http", "https", "") or not url.hostname:
        return False
    route = PR_ROUTES.get(url.hostname.rstrip("."))
    match = PR_PATH.match(path)
    if match and route in (None, match[1]):
        return True
    return route in (None, "merge_requests") and bool(MERGE_REQUEST_PATH.match(path))


def decode_destination(match):
    escaped, entity = match.groups()
    if escaped is not None:
        return escaped
    if entity.startswith("#"):
        return unescape(match[0])
    return html5.get(entity + ";", match[0])


def relative_target(raw, source):
    # Split URL suffixes before decoding so encoded # and ? can occur in a Git name.
    if absolute_path(raw) and not raw.startswith("//"):
        return "host", raw, []
    path = DESTINATION_ESCAPE.sub(decode_destination, raw)
    if absolute_path(path) and not path.startswith("//"):
        return "host", path, []
    encoded = re.split(r"[?#]", path, maxsplit=1)[0]
    path = unquote(encoded, errors="surrogateescape")
    if not path:
        return "fragment", "", []
    if path.lower().startswith("file:"):
        return "host", path, []
    if encoded.startswith("//") or URL.match(encoded):
        return "external", encoded, []
    if path.startswith("//") or (not absolute_path(path) and re.match(r"^[a-z][a-z0-9+.-]*:", path, re.I)):
        return "external", path, []
    if absolute_path(path):
        return "host", path, []
    parts = source.split("/")[:-1] if source else []
    visited = []
    for component in path.split("/"):
        if component == "..":
            if not parts:
                return "escape", path, visited
            parts.pop()
        elif component not in ("", "."):
            parts.append(component)
            visited.append("/".join(parts))
    resolved = "/".join(parts)
    if any(hop == ".scratch" or hop.startswith(".scratch/") for hop in visited):
        return "scratch", resolved, visited
    return "relative", resolved, visited


def repo_path(value):
    if not value or absolute_path(value) or any(part == ".." for part in value.split("/")):
        raise argparse.ArgumentTypeError("use a repository-relative path without '..'")
    path = "/".join(part for part in value.split("/") if part not in ("", "."))
    if not path:
        raise argparse.ArgumentTypeError("a path below the repository root is required")
    return path


def expected_blob(value):
    path, separator, oid = value.rpartition("=")
    if not separator or not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", oid):
        raise argparse.ArgumentTypeError("use PATH=BLOB with the full Git blob ID")
    return repo_path(path), oid.lower()


def contains(directory, path):
    return path.startswith(directory + "/")


class ArchiveCheck:
    def __init__(self, objects, oid):
        self.objects = objects
        self.oid = oid
        self.ancestry = {}
        self.bare_citations = {}
        self.url_citations = defaultdict(list)
        self.findings = set()
        self.incomplete = set()

    def problem(self, path, line, message):
        self.findings.add((path, line, message))

    def citation(self, sha):
        if sha not in self.bare_citations:
            result = git("rev-parse", f"--disambiguate={sha}")
            if result.returncode:
                raise Incomplete(f"cannot resolve SHA {sha}")
            candidates = result.stdout.splitlines()
            landed = False
            if len(candidates) == 1 and HEX.fullmatch(candidates[0]):
                commit = candidates[0].decode("ascii")
                object_type = git("cat-file", "-t", commit)
                if object_type.returncode:
                    raise Incomplete(f"missing object for {sha}")
                if object_type.stdout.strip() == b"commit":
                    landed = self.is_ancestor(commit)
            self.bare_citations[sha] = landed
        return self.bare_citations[sha]

    def is_ancestor(self, commit):
        if commit not in self.ancestry:
            relation = git("merge-base", "--is-ancestor", commit, self.oid)
            if relation.returncode not in (0, 1):
                raise Incomplete(f"ancestry unavailable for {commit}")
            self.ancestry[commit] = relation.returncode == 0
        return self.ancestry[commit]

    def check_url_citations(self):
        if not self.url_citations:
            return
        shas = list(self.url_citations)
        full = [sha for sha in shas if len(sha) == 40]
        # Peel candidates to commits. A second query for full IDs distinguishes
        # objects of another type from IDs unavailable in the local repository.
        queries = [f"{sha}^{{commit}}" for sha in shas] + full
        rows = read_git(
            "cat-file", "--batch-check=%(objectname) %(objecttype)",
            data=("\n".join(queries) + "\n").encode("ascii"),
            reason="cannot resolve URL revisions",
        ).splitlines()
        if len(rows) != len(queries):
            raise Incomplete("incomplete URL revision lookup")
        unavailable = {sha for sha, row in zip(full, rows[len(shas):]) if row.endswith(b" missing")}
        for sha, row in zip(shas, rows):
            oid, _, kind = row.partition(b" ")
            locations = self.url_citations[sha]
            try:
                if kind == b"commit" and HEX.fullmatch(oid):
                    if not self.is_ancestor(oid.decode("ascii")):
                        for path, line, spelling in locations:
                            self.problem(path, line, f"cited SHA {spelling} is not an ancestor")
                elif sha in unavailable:
                    raise Incomplete(f"cannot verify URL SHA {sha}")
            except Incomplete as exc:
                self.incomplete.update((path, line, str(exc)) for path, line, _ in locations)

    def inspect_url(self, path, line, target, citations, pr_lines):
        url = url_parts(target)
        if not url:
            return
        if url.scheme == "file":
            self.problem(path, line, "absolute host path")
        if loopback(url):
            self.problem(path, line, "localhost URL")
        url_path = url.path.rstrip(".,;)")
        if pull_request(url, url_path):
            pr_lines.add(line)
        if url.hostname:
            for segment in url_path.split("/"):
                match = REVISION_SEGMENT.fullmatch(unquote(segment, errors="surrogateescape"))
                if match:
                    citations[line].add(match[1])

    def inspect(self, path, obj, in_entry, old_path):
        try:
            text = without_code(markdown(obj), strip_quotes=True)
        except Incomplete as exc:
            self.incomplete.add((path, 1, str(exc)))
            return

        # Remove link destinations from prose before looking for bare paths and SHAs.
        prose = list(text) if in_entry else None
        pr_lines = set()
        citations = defaultdict(set)
        for line, raw, start, end in links(text):
            kind, target, visited = relative_target(raw, path)
            if old_path and kind in ("relative", "scratch") and target == old_path:
                self.problem(path, line, f"inbound link to old path {old_path}")
            if not in_entry:
                continue
            prose[start:end] = blank(text[start:end])
            if kind == "relative":
                symlink = next((hop for hop in visited if self.mode(hop) == SYMLINK), None)
                if symlink:
                    self.problem(path, line, f"link crosses symlink {symlink}")
                elif target and self.mode(target) not in REGULAR | {DIRECTORY}:
                    self.problem(path, line, f"no exact-case regular file or directory for {target}")
            elif kind == "scratch":
                self.problem(path, line, f"link into .scratch/: {target}")
            elif kind == "host":
                self.problem(path, line, "absolute host path")
            elif kind == "escape":
                self.problem(path, line, f"link escapes the repository: {target}")
            elif kind == "external":
                self.inspect_url(path, line, target, citations, pr_lines)

        if not in_entry:
            return
        for line, content in enumerate("".join(prose).split("\n"), 1):
            def mask_url(match):
                self.inspect_url(path, line, match[0], citations, pr_lines)
                return " " * len(match[0])

            plain = URL.sub(mask_url, content)
            if HOST_PATH.search(plain):
                self.problem(path, line, "absolute host path")
            if line in pr_lines:
                continue
            for sha in citations.get(line, ()):
                self.url_citations[sha.lower()].append((path, line, sha))
            shas = {match["oid"] for match in SHA.finditer(plain) if match["oid"]}
            for sha in shas:
                try:
                    if not self.citation(sha.lower()):
                        self.problem(path, line, f"cited SHA {sha} is not an ancestor")
                except Incomplete as exc:
                    self.incomplete.add((path, line, str(exc)))

    def mode(self, path):
        obj = self.objects.get(path)
        return obj.mode if obj else None

    def run(self, entry, records, old_path, intent_only, expected):
        if self.mode(entry) != DIRECTORY:
            reason = "entry is a symlink" if self.mode(entry) == SYMLINK else "entry is not a directory"
            self.problem(entry, 1, reason)
        for path in records:
            if not contains(entry, path) or self.mode(path) not in REGULAR:
                self.problem(path, 1, "required record must be a regular blob inside the entry")
        for path in intent_only:
            if contains(entry, path):
                self.problem(path, 1, "entry path is missing from the staged snapshot")
        reviewed_paths = {path for path, _ in expected}
        for path, blob in expected:
            obj = self.objects.get(path)
            if not contains(entry, path) or obj is None or obj.mode not in REGULAR:
                self.problem(path, 1, "reviewed path must be a regular blob inside the entry")
            elif obj.oid != blob:
                self.problem(path, 1, f"reviewed blob {blob} differs from snapshot blob {obj.oid}")
        for path, obj in self.objects.items():
            in_entry = contains(entry, path)
            if in_entry and obj.mode not in REGULAR | {DIRECTORY}:
                reason = "symlink entry" if obj.mode == SYMLINK else "entry is not a regular blob"
                self.problem(path, 1, reason)
            if reviewed_paths and in_entry and obj.mode != DIRECTORY and path not in reviewed_paths:
                self.problem(path, 1, "entry path is absent from the review receipt")
            if (in_entry or old_path) and path.endswith(".md") and obj.mode in REGULAR:
                self.inspect(path, obj, in_entry, old_path)

        self.check_url_citations()
        for path, line, message in sorted(self.findings):
            print(f"{path}:{line}: {message}")
        for path, line, message in sorted(self.incomplete):
            print(f"{path}:{line}: INCOMPLETE: {message}")
        if self.incomplete:
            return 3
        if self.findings:
            return 1
        print("Clean for the checked snapshot.")
        return 0


def cutoff(today):
    year, month = divmod(today.year * 12 + (today.month - 1) - 6, 12)
    if year < 1:
        return None
    return date(year, month + 1, min(today.day, monthrange(year, month + 1)[1]))


def propose(objects, oid, archive, today):
    if archive not in objects or objects[archive].mode != DIRECTORY:
        raise Incomplete(f"{archive}: archive is not a directory in the snapshot")

    entries = sorted(
        path for path, obj in objects.items()
        if obj.mode == DIRECTORY and path.rpartition("/")[0] == archive
    )

    incomplete = False
    eligible_on = cutoff(today)
    for directory in entries:
        outcome_path = f"{directory}/README.md"
        outcome = objects.get(outcome_path)
        closed_dates = set()
        if outcome and outcome.mode in REGULAR:
            try:
                closed_dates.update(CLOSE_DATE.findall(without_code(markdown(outcome))))
            except Incomplete as exc:
                print(f"{outcome_path}: INCOMPLETE: {exc}")
                incomplete = True
                continue
        closed = None
        if len(closed_dates) == 1:
            try:
                closed = date.fromisoformat(next(iter(closed_dates)))
            except ValueError:
                pass
        if closed is None:
            print(f"{directory}: unknown date")
        elif eligible_on is not None and closed <= eligible_on:
            lines = []
            for name in sorted(RECORD_NAMES):
                path = f"{directory}/{name}"
                obj = objects.get(path)
                if obj is None:
                    continue
                if obj.mode not in REGULAR:
                    print(f"{path}: INCOMPLETE: prune record must be a regular blob")
                    incomplete = True
                    break
                recovery = f"{oid}:{path}"
                try:
                    size = file_size(obj)
                    read_git("show", "--no-textconv", recovery, "--", discard=True,
                             reason="git show recovery unavailable")
                except Incomplete as exc:
                    print(f"{path}: INCOMPLETE: {exc}")
                    incomplete = True
                    break
                lines.append(f"  {path}: {size} bytes, blob {obj.oid}, git show {shlex.quote(recovery)}")
            else:
                print(f"{directory}: Closed: {closed}; recovery SHA {oid}")
                for line in lines:
                    print(line)
    return 3 if incomplete else 0


def date_arg(value):
    try:
        if DAY.fullmatch(value):
            return date.fromisoformat(value)
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected a date in YYYY-MM-DD format")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="inspect the index or a commit")
    check.add_argument("--project", required=True)
    check.add_argument("--entry", required=True, type=repo_path)
    check.add_argument("--old-path", type=repo_path)
    check.add_argument("--records", nargs="+", action="extend", type=repo_path, default=[])
    check.add_argument("--expect", action="append", type=expected_blob, default=[], metavar="PATH=BLOB",
                       help="compare reviewed Git blob IDs with the entire entry (repeat for every file)")
    target = check.add_mutually_exclusive_group(required=True)
    target.add_argument("--staged", action="store_true")
    target.add_argument("--ref")
    check.add_argument("--remote", default="origin")
    prune = commands.add_parser("propose-prune", help="list records for owner approval")
    prune.add_argument("--project", required=True)
    prune.add_argument("--archive", required=True, type=repo_path)
    prune.add_argument("--ref")
    prune.add_argument("--today", type=date_arg, default=date.today())
    args = parser.parse_args()

    try:
        # Without --full-tree Git restricts ls-tree to the caller's subdirectory.
        root = read_git("rev-parse", "--show-toplevel", reason="run from a project Git worktree")
        os.chdir(os.fsdecode(root.rstrip(b"\n")))
        ref, oid = resolve_ref(args.ref, getattr(args, "remote", "origin"))
        print(f"{args.project}: {ref} {oid} (as of last fetch for cached remote refs; local Git only)")
        if args.command == "check":
            print("Fragments are not verified. Confirm publication independently before cleanup.")
            if args.staged:
                print("Checking index. SHA ancestry against the cached default ref is provisional.")
        shallow = read_git("rev-parse", "--is-shallow-repository", reason="cannot inspect history")
        if shallow.strip() == b"true":
            raise Incomplete("shallow history")
        read_git("rev-list", "--quiet", oid, reason=f"missing history for {oid}")
        staged = getattr(args, "staged", False)
        objects, intent_only = snapshot(oid, staged)
        if args.command == "check":
            return ArchiveCheck(objects, oid).run(args.entry, args.records, args.old_path, intent_only, args.expect)
        return propose(objects, oid, args.archive, args.today)
    except (Incomplete, OSError) as exc:
        print(f"INCOMPLETE: {exc}")
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
