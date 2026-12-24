"""Shared by the suites that use a real interpreter through the real trust walk (macOS and Linux)."""
import os
from pathlib import Path
import sys
import unittest

LINUX = sys.platform.startswith('linux')
native_trust = unittest.skipUnless(sys.platform == 'darwin' or LINUX, 'requires native interpreter trust')


def trust_link(link):
    """Give a new link the mode the walk accepts. On Linux a link has no mode of its own (always 0777, ignored)."""
    if not LINUX:
        os.lchmod(link, 0o755)


def spoil_link(link):
    """Make the walk refuse the link as world-writable: its own mode on macOS, its target's on Linux."""
    if not LINUX:
        os.lchmod(link, 0o777)
        return
    link = Path(link)
    target = link.with_name(link.name + '-open')
    target.write_bytes(b'#!/bin/sh\n')
    target.chmod(0o777)
    link.rename(link.with_name(link.name + '-kept'))
    link.symlink_to(target)


def restore_link(link):
    """Undo spoil_link."""
    if not LINUX:
        os.lchmod(link, 0o755)
        return
    link = Path(link)
    kept = link.with_name(link.name + '-kept')
    if os.path.lexists(kept):
        kept.replace(link)
        link.with_name(link.name + '-open').unlink()
