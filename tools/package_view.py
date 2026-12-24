#!/usr/bin/env python3
"""A package view of a Git checkout: only the files the release manifest lists (C3).

Several suites treat their own tree as a release package (every file listed, no symlinks). In a checkout they would
fail on untracked files and local symlinks such as node_modules; on a package view they see what an exported package
holds. A tracked file changed without regenerating the manifest is still reported, as it should be.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile


def _entries(tree):
    return json.loads((Path(tree) / 'release-manifest.json').read_text())['files']


def _source(tree, package, name):
    """Where the checkout keeps a file of the core (package None) or of packages/PACKAGE."""
    import export_release  # tools/ is on sys.path: the runner and the exporter live side by side
    if package is None or name == export_release.SHARED: return Path(tree) / name
    return Path(tree) / export_release.PACKAGES / package / name


def stale_manifest(tree):
    """Listed files, of the core and of every package, that are missing or whose bytes no longer match the manifest."""
    import export_release
    tree, stale = Path(tree), []
    for package in [None, *export_release.package_names(tree)]:
        for e in _entries(_source(tree, package, 'release-manifest.json').parent):
            source = _source(tree, package, e['path'])
            if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != e['sha256']:
                stale.append(str(source.relative_to(tree)))
    return list(dict.fromkeys(stale))


def package_view(tree, dest, package=None):
    """Copy the listed files plus the manifest and checksums into dest (bytes and permission bits only): the core's,
    or those of packages/PACKAGE."""
    tree, dest = Path(tree), Path(dest)
    listed = [e['path'] for e in _entries(_source(tree, package, 'release-manifest.json').parent)]
    for name in listed + ['release-manifest.json', 'checksums.sha256']:
        source = _source(tree, package, name)
        if not source.is_file() or source.is_symlink(): continue  # stale_manifest reports it; the suites then fail on it
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes()); target.chmod(source.stat().st_mode & 0o777)
    return dest


_views = {}


def package_root(tree):
    """The tree a whole-package test should read: tree itself when it is already a package, otherwise (a Git
    checkout) one package view per process, so local residue such as dashboard node_modules symlinks is not read as
    package content (T39). The installer's own refusal of symlinks in a package is unchanged."""
    tree = Path(tree).resolve()
    if not (tree / '.git').exists(): return tree
    if tree not in _views:
        holder = tempfile.TemporaryDirectory(prefix='ai-factory-package-view-')
        # Resolved: macOS temp dirs sit under the /var -> /private/var symlink, which path guards refuse.
        _views[tree] = (holder, package_view(tree, Path(holder.name).resolve()))
    return _views[tree][1]


def export_check(tree):
    """Run the exporter's own tree check on the tracked files, using their working-tree bytes (stricter than the
    committed bytes `git archive` would hand over: an uncommitted edit without a manifest update is refused too).

    The package view hides a tracked file the manifest does not declare; the exporter refuses it. None when it passes,
    otherwise the exporter's reason. Run tests directly (without the runner) to exercise this on the real checkout.
    """
    tree = Path(tree)
    listed = subprocess.run(['/usr/bin/git', '-C', str(tree), 'ls-files', '-z'], check=True, capture_output=True).stdout
    import export_release
    with tempfile.TemporaryDirectory(prefix='ai-factory-export-check-') as tmp:
        dest = Path(tmp).resolve()
        for name in filter(None, listed.decode().split('\0')):
            source = tree / name
            if source.is_symlink(): return 'symlink refused'  # git archive would hand it over; the exporter refuses it
            if not source.is_file(): continue
            target = dest / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes()); target.chmod(source.stat().st_mode & 0o777)
        try:
            export_release.collect(dest)
        except ValueError as error:
            return str(error)
    return None
