#!/usr/bin/env python3
"""Offline exact-manifest export; preserve but never distribute declared research archive.

--package NAME exports packages/NAME, a package with its own manifest, instead of the core.
"""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import kit

ARCHIVE = 'provenance/research-archive.json'
PREFIX = 'work/research/semgrep-ce-paused/'
PACKAGES = 'packages'
SHARED = 'tools/checkout.py'  # a package that lists it gets the core's bytes at export; its folder holds no copy

def tree_files(root, git=False):
    """Every regular file under root; with git, root may be a checkout and its Git metadata is not a file of it."""
    actual = set()
    for base, dirs, files in os.walk(root, followlinks=False):
        top = git and Path(base) == root
        if top and '.git' in dirs:
            if (root / '.git').is_symlink(): raise ValueError('symlink Git directory')
            dirs.remove('.git')
        for name in dirs + files:
            p = Path(base) / name
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode): raise ValueError('symlink refused')
            if stat.S_ISDIR(st.st_mode): continue
            if top and name == '.git':
                if not re.fullmatch(rb'gitdir: [^\x00\r\n]+\n?', kit.regular(p)): raise ValueError('invalid gitfile')
                continue
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1: raise ValueError('nonregular/hardlinked source')
            actual.add(str(p.relative_to(root)))
    return actual

def check_files(actual, expected, scope):
    if expected - actual:
        raise ValueError(f'missing {scope} file')
    names = sorted(actual - expected)[:3]
    if names:
        detail = ', '.join(ascii(name)[1:-1] for name in names)
        raise ValueError(f'undeclared {scope} file: {detail}')


def validated(payload):
    # Reuse unchanged strict installer validator on only the declared distribution.
    with tempfile.TemporaryDirectory(prefix='factory-export-check-') as tmp:
        temp = Path(tmp).resolve()
        for name, data in payload.items():
            p = temp / name; p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
        kit.payload(temp, [])
    return payload

def collect_package(root, name):
    """The validated payload of packages/NAME; its required component must be NAME."""
    if not re.fullmatch('[a-z0-9][a-z0-9-]*', name) or name == 'core': raise ValueError('invalid package name')
    root = kit.absolute(root); folder = kit.absolute(root / PACKAGES / name)
    manifest = kit.read_json(folder / 'release-manifest.json')
    if kit.required_component(manifest) != name: raise ValueError('package folder and required component differ')
    payload = {}
    for path in sorted({e['path'] for e in manifest['files']} | {'release-manifest.json', 'checksums.sha256'}):
        kit.relative(path)
        payload[path] = kit.regular((root if path == SHARED else folder) / path)
        if payload[path] is None: raise ValueError('missing payload')
    check_files(tree_files(folder), set(payload) - {SHARED}, 'package')
    return validated(payload)

def package_names(root):
    """Folders under packages/ with a manifest of their own; any other file there is undeclared."""
    return sorted(p.parent.name for p in (Path(root) / PACKAGES).glob('*/release-manifest.json'))

def inventory(root):
    root = kit.absolute(root)
    manifest = kit.read_json(root / 'release-manifest.json')
    release = [e['path'] for e in manifest['files']]
    checkout = {'Makefile', '.env.example', '.env'}
    for name in checkout:
        path = root / name
        if name in release or path.is_symlink() or path.exists() and not path.is_file():
            raise ValueError(f'{name} is checkout only and must be a regular file')
    if len(set(release)) != len(release): raise ValueError('duplicate release path')
    expected = set(release) | {'release-manifest.json', 'checksums.sha256'}
    if ARCHIVE not in release: raise ValueError('missing archive inventory binding')
    archive = kit.read_json(root / ARCHIVE)
    if archive.get('schema_version') != 1 or archive.get('status') != 'PAUSED_SUPERSEDED_NOT_RUNNABLE':
        raise ValueError('unsupported archive inventory')
    entries = archive.get('files')
    if not isinstance(entries, dict) or len(entries) != 30: raise ValueError('exact 30-file archive required')
    for name, digest in entries.items():
        kit.relative(name)
        if not name.startswith(PREFIX) or name in expected: raise ValueError('invalid archive scope')
        raw = kit.regular(root / name)
        if raw is None or kit.digest(raw) != digest: raise ValueError('archive hash mismatch')
    if any(name.startswith(PACKAGES + '/') for name in expected): raise ValueError('core release lists a package file')
    # Only a package whose own inventory validates is left out; the core release does not distribute it.
    packaged = {f'{PACKAGES}/{name}/{path}' for name in package_names(root)
                for path in collect_package(root, name) if path != SHARED}
    check_files(tree_files(root, git=True) - checkout, expected | set(entries) | packaged, 'repository')
    payload = {}
    for name in sorted(expected):
        kit.relative(name)
        payload[name] = kit.regular(root / name)
        if payload[name] is None: raise ValueError('missing payload')
    return payload

def collect(root):
    return validated(inventory(root))

def export(root, destination, package=None):
    root = kit.absolute(root); destination = kit.absolute(destination)
    if destination == root or root in destination.parents or destination in root.parents:
        raise ValueError('export must not overlap source')
    if destination.exists() or not destination.parent.is_dir(): raise ValueError('new export directory required')
    payload = collect(root) if package is None else collect_package(root, package)
    destination.mkdir(mode=0o700)
    # Failures leave a partial destination for diagnosis; never overwrite or auto-clean.
    for name, data in payload.items():
        p = destination / name; p.parent.mkdir(parents=True, exist_ok=True)
        with p.open('xb') as stream: stream.write(data)
    kit.payload(destination, [])
    return {'status': 'EXPORTED', 'files': len(payload), 'archive_files_exported': 0}

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path)
    parser.add_argument('--package', help='export packages/PACKAGE instead of the core')
    args = parser.parse_args()
    print(json.dumps(export(args.root, args.destination, args.package)))
