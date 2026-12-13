"""Check Markdown links and repeated prose read-only. An explicit index enables inbound-reference checks."""
import argparse
from collections import defaultdict
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys


def load_archive_parser():
    # Isolated Python does not put this script's directory on sys.path.
    spec = importlib.util.spec_from_file_location(
        '_doc_checks_archive_parser', Path(__file__).with_name('task_archive.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


parser = load_archive_parser()


class UnsafePath(ValueError):
    pass


def checked_path(root, parts):
    """Look up each component by exact name and refuse symlink hops."""
    path = root
    for part in parts:
        if part in ('', '..'):
            if not path.is_dir():
                raise NotADirectoryError
            if part == '..':
                path = path.parent
            continue
        if part not in os.listdir(path):
            raise FileNotFoundError
        path = path / part
        if path.is_symlink():
            raise UnsafePath('symlink component')
    return path


def read_markdown(path):
    # O_NONBLOCK also prevents a substituted FIFO from blocking the regular-file check.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise parser.Incomplete('expected a regular file')
        if info.st_size > parser.MAX_MARKDOWN:
            raise parser.Incomplete('Markdown exceeds 2 MiB')
        data = stream.read(parser.MAX_MARKDOWN + 1)
        if len(data) > parser.MAX_MARKDOWN:
            raise parser.Incomplete('Markdown exceeds 2 MiB')
    return data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')


def markdown_files(root, directory, errors):
    def walk_error(error):
        errors.append(issue('incomplete', Path(error.filename).relative_to(root).as_posix(),
                            detail='cannot list directory'))

    for parent, dirs, files in os.walk(directory, followlinks=False, onerror=walk_error):
        # A symlink named as Markdown is incomplete evidence, even if it points to a directory.
        for name in files + [d for d in dirs if (Path(parent) / d).is_symlink()]:
            if name.endswith('.md'):
                yield (Path(parent) / name).relative_to(root).as_posix()


def issue(kind, path, line=1, **fields):
    return dict(kind=kind, path=path, line=line, **fields)


def link_target(root, source, raw):
    kind, target, visited = parser.relative_target(
        raw, source, decode_url_kind=False, preserve_directory=True)
    if kind in ('external', 'fragment', 'host'):
        return None
    if kind == 'escape':
        raise UnsafePath('destination escapes root')
    # Validate discarded hops too, as in alias/../page.md.
    for offset, hop in enumerate(visited):
        path = checked_path(root, hop.split('/') if hop else ())
        if (offset < len(visited) - 1 or hop != target) and not path.is_dir():
            raise UnsafePath('destination traverses a non-directory')
    path = checked_path(root, target.split('/') if target else ())
    mode = path.stat().st_mode
    if kind == 'directory' and not stat.S_ISDIR(mode):
        raise UnsafePath('destination requires a directory')
    if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
        raise UnsafePath('destination is not a file or directory')
    return target


def paragraphs(text, min_words):
    words = []
    first = 0
    for line, content in enumerate(parser.without_fences(text, list_fences=True).splitlines(), 1):
        if content.strip():
            if not words:
                first = line
            words.extend(content.split())
            continue
        if len(words) >= min_words:
            yield first, ' '.join(words)
        words = []
    if len(words) >= min_words:
        yield first, ' '.join(words)


def scan(root, scopes, indexes, min_words):
    findings, errors = [], []
    documents = set()
    for name in scopes:
        try:
            directory = checked_path(root, name.split('/') if name else ())
            if not directory.is_dir():
                raise NotADirectoryError
        except OSError:
            errors.append(issue('incomplete', name or '.', detail='scope directory unavailable'))
            continue
        documents.update(markdown_files(root, directory, errors))

    if not documents:
        errors.append(issue('incomplete', '.', detail='no Markdown documents in scope'))

    inbound = set()
    groups = defaultdict(list)
    for name in sorted(documents | indexes):
        try:
            text = read_markdown(checked_path(root, name.split('/')))
        except UnsafePath:
            if name in indexes:
                raise
            errors.append(issue('incomplete', name, detail='symlink in scan'))
            continue
        except parser.Incomplete as error:
            errors.append(issue('incomplete', name, detail=str(error)))
            continue
        except UnicodeDecodeError:
            errors.append(issue('incomplete', name, detail='Markdown is not UTF-8'))
            continue
        except OSError:
            errors.append(issue('incomplete', name, detail='Markdown unavailable'))
            continue

        for line, raw, _, _ in parser.documentation_links(text):
            try:
                target = link_target(root, name, raw)
            except (OSError, ValueError):
                findings.append(issue('broken-link', name, line, target=raw))
                continue
            if indexes and target in documents and target != name:
                inbound.add(target)
        if name in documents:
            for line, paragraph in paragraphs(text, min_words):
                groups[paragraph].append((name, line))

    if indexes:
        findings.extend(issue('unreferenced', name) for name in documents - inbound)
    for occurrences in groups.values():
        if len({name for name, _ in occurrences}) > 1:
            first_path, first_line = occurrences[0]
            findings.extend(issue('duplicate-paragraph', name, line,
                                  group=f'{first_path}:{first_line}')
                            for name, line in occurrences)
    return errors, findings


def scope_path(value):
    if value.startswith('.') and all(part in ('', '.') for part in value.split('/')):
        return ''
    return parser.repo_path(value)


def index_path(value):
    name = parser.repo_path(value)
    return name + '/' if value.rsplit('/', 1)[-1] in ('', '.') else name


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('use a positive integer')
    return number


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--root', required=True, type=Path)
    cli.add_argument('--scope', action='append', type=scope_path, help='root-relative directory (default: root)')
    cli.add_argument('--index', action='append', default=[], type=index_path,
                     help='root-relative Markdown link source that enables the unreferenced-document check')
    cli.add_argument('--min-words', type=positive_int, default=40)
    cli.add_argument('--json', action='store_true')
    args = cli.parse_args()

    root = args.root.absolute()
    scopes = sorted(set(args.scope or ['']))
    indexes = set(args.index)
    try:
        root = checked_path(Path(root.anchor), root.parts[1:])
        for name in sorted(set(scopes) | indexes):
            try:
                checked_path(root, name.split('/') if name else ())
            except OSError:
                pass  # Missing paths are incomplete evidence, handled by scan.
        errors, findings = scan(root, scopes, indexes, args.min_words)
    except UnsafePath as error:
        cli.error(str(error))
    except OSError:
        errors, findings = [issue('incomplete', '.', detail='root directory unavailable')], []

    rows = sorted(errors + findings, key=lambda row: (row['path'], row['line'], row['kind'], row.get('target', '')))
    if args.json:
        print(json.dumps(rows, indent=2))
    else:
        for row in rows:
            detail = row.get('target') or row.get('detail') or ''
            print(f"{row['path']}:{row['line']}: {row['kind']}" + (f': {detail}' if detail else ''))
    return 3 if errors else 1 if findings else 0


if __name__ == '__main__':
    raise SystemExit(main())
