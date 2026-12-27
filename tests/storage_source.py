"""Private server source shared by core tests that exercise the storage package."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('AI_FACTORY_SOURCE') or ROOT).resolve()
FOLDER = Path('packages/storage')
SERVER = Path('runtime/storage')
sys.path.insert(0, str(ROOT / 'tools'))
from package_view import package_view

_holder = None


def copy_storage(clone):
    """Add the server to setup's private clone when the repository supplies it."""
    if (SOURCE / FOLDER).is_dir():
        package_view(SOURCE, clone / FOLDER, 'storage')
    elif (SOURCE / '.git').exists():
        raise AssertionError('missing storage package in checkout')


def storage_package():
    global _holder
    if _holder is None:
        if not (SOURCE / FOLDER / 'release-manifest.json').is_file():
            if (SOURCE / '.git').exists():
                raise AssertionError('missing storage package in checkout')
            raise unittest.SkipTest('storage source absent from exported core')
        holder = tempfile.TemporaryDirectory(prefix='storage-source-')
        package_view(SOURCE, Path(holder.name).resolve(), 'storage')
        _holder = holder
    return Path(_holder.name).resolve()
