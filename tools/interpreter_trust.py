"""Read-only trust checks for interpreter paths (macOS; Python 3.9+).

Other platforms fail closed because this module has no verified native no-follow
ACL query for them. An unavailable query cannot establish absence of ACLs.
"""
import ctypes
import errno
import grp
import hashlib
import os
from pathlib import Path
import platform
import stat
import sys
from collections import deque


HOMEBREW_PREFIXES = {
    'arm64': (Path('/opt/homebrew'),),
    'x86_64': tuple(Path('/usr/local') / name for name in ('Homebrew', 'Cellar', 'bin', 'opt')),
}
MAX_SYMLINK_HOPS = 16
ACL_TYPE_EXTENDED = 0x100  # macOS sys/acl.h


class InterpreterTrustError(ValueError):
    """An interpreter path or its metadata could not be trusted."""


def _admin_gid():
    try:
        return grp.getgrnam('admin').gr_gid
    except KeyError:
        return None


def _acl_present(path):
    if sys.platform != 'darwin':
        raise OSError(errno.ENOTSUP, 'native no-follow ACL query is unavailable on this platform')
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        query = libc.acl_get_link_np
        free = libc.acl_free
    except (OSError, AttributeError) as exc:
        raise OSError(errno.ENOSYS, 'native no-follow ACL query is unavailable') from exc
    query.argtypes = [ctypes.c_char_p, ctypes.c_int]
    query.restype = ctypes.c_void_p
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_int
    ctypes.set_errno(0)
    acl = query(os.fsencode(path), ACL_TYPE_EXTENDED)
    if acl:
        free(acl)
        return True
    error = ctypes.get_errno()
    if error == errno.ENOENT:
        return False
    raise OSError(error, os.strerror(error) if error else 'ACL query returned NULL without errno')


def _checked_stat(path):
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise InterpreterTrustError(f'{path}: cannot inspect interpreter component: {exc.strerror}') from exc
    if metadata.st_uid not in (0, os.getuid()):
        raise InterpreterTrustError(f'{path}: interpreter component must be owned by root or the current user')
    if metadata.st_mode & stat.S_IWOTH:
        raise InterpreterTrustError(f'{path}: world-writable interpreter component refused')
    if metadata.st_mode & stat.S_IWGRP:
        try:
            admin = _admin_gid()
        except OSError as exc:
            raise InterpreterTrustError(f'{path}: cannot look up admin group: {exc}') from exc
        prefixes = HOMEBREW_PREFIXES.get(platform.machine(), ())
        if metadata.st_gid != admin or not any(path.is_relative_to(prefix) for prefix in prefixes):
            raise InterpreterTrustError(f'{path}: group-writable interpreter component outside the trusted Homebrew admin scope')
    try:
        has_acl = _acl_present(path)
    except OSError as exc:
        raise InterpreterTrustError(f'{path}: cannot verify absence of ACL: {exc}') from exc
    if has_acl:
        raise InterpreterTrustError(f'{path}: interpreter component has an ACL; choose an ACL-free path')
    return metadata


def _components(spelling):
    # Preserve dot components and trailing directory requirements; Path would
    # discard some of them before the walk can check the preceding component.
    parts = [part for part in spelling.split('/') if part]
    if spelling.endswith('/'):
        parts.append('.')
    return parts


def trusted_interpreter(path):
    """Return a physical absolute path after inspecting every traversed component.

    Callers must keep the interpreter and its trusted parent directories stable
    during validation and subsequent use (the kit's exclusive writer window).
    """
    spelling = os.fspath(path)
    if not isinstance(spelling, str) or not spelling.startswith('/') or '\x00' in spelling:
        raise InterpreterTrustError('Choose an absolute interpreter path without NUL characters')
    root = Path('/')
    current = root
    metadata = _checked_stat(current)
    pending = deque(_components(spelling))
    hops = 0
    seen = set()
    while pending:
        if not stat.S_ISDIR(metadata.st_mode):
            raise InterpreterTrustError(f'{current}: interpreter path requires a directory here')
        if not os.access(current, os.X_OK):
            raise InterpreterTrustError(f'{current}: interpreter path requires directory search access')
        part = pending.popleft()
        if part in ('.', '..'):
            if part == '..':
                current = current.parent
                metadata = _checked_stat(current)
            continue
        candidate = current / part
        metadata = _checked_stat(candidate)
        if stat.S_ISLNK(metadata.st_mode):
            state = (candidate, tuple(pending))
            if state in seen:
                raise InterpreterTrustError(f'{candidate}: interpreter symlink cycle')
            seen.add(state)
            hops += 1
            if hops > MAX_SYMLINK_HOPS:
                raise InterpreterTrustError(f'{candidate}: interpreter exceeds {MAX_SYMLINK_HOPS} symlink hops')
            try:
                target = os.readlink(candidate)
            except OSError as exc:
                raise InterpreterTrustError(f'{candidate}: cannot read interpreter symlink: {exc.strerror}') from exc
            if target.startswith('/'):
                current = root
            metadata = _checked_stat(current)
            pending.extendleft(reversed(_components(target)))
        else:
            current = candidate
    if not stat.S_ISREG(metadata.st_mode) or not os.access(current, os.X_OK):
        raise InterpreterTrustError(f'{current}: interpreter must be a regular executable file')
    if not os.access(spelling, os.X_OK):
        raise InterpreterTrustError(f'{spelling}: requested interpreter path must be executable')
    return current


def interpreter_signature(path):
    """Bind the requested spelling to the trusted target, its bytes and mode."""
    resolved = trusted_interpreter(path)
    try:
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
        mode = stat.S_IMODE(resolved.lstat().st_mode)
    except OSError as exc:
        raise InterpreterTrustError(f'{resolved}: cannot read interpreter signature: {exc.strerror}') from exc
    return {'path': os.fspath(path), 'resolved': str(resolved), 'sha256': digest, 'mode': mode}


def signature_matches(recorded, current):
    """Compare legacy signatures by their two recorded fields; bind new ones fully."""
    if set(recorded) == {'sha256', 'mode'}:
        return recorded == {key: current.get(key) for key in recorded}
    return recorded == current
