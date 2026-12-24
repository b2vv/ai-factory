"""Read-only trust checks for interpreter paths (macOS and Linux; Python 3.9+).

Other platforms fail closed because this module has no verified native no-follow
ACL query for them. An unavailable query cannot establish absence of ACLs.

Linux ACL rule. acl(5) has two kinds: an access ACL on any object and a default ACL on a
directory; the kernel shows them as system.posix_acl_access and system.posix_acl_default.
Answers of lgetxattr, from getxattr(2) and posix_acl_xattr_get in the kernel's fs/posix_acl.c:
- a value: an ACL exists beyond the mode bits; refused;
- ENODATA: no such ACL;
- ENOTSUP: the object is a symbolic link, which cannot carry an ACL, or ACLs are off for the
  mount, so only the mode bits decide access;
- anything else: unknown; refused.
ENODATA and ENOTSUP prove nothing on a file system with another ACL model (NFSv4, ZFS, CIFS, 9p,
FUSE), so they count only on LINUX_ACL_TYPES. listxattr(2) is not used: it may omit names that the
caller cannot access.
Limit: overlay is judged by its own answer. Older kernels (v5.15) pass on ENOTSUP from a layer without
POSIX ACLs; newer ones (v6.6, do_ovl_get_acl in fs/overlayfs/inode.c) turn it into ENODATA, so there an
ACL of another model on a layer is not seen. Access through the overlay itself still follows the mode
bits; such an ACL matters only to someone who can write to the layer at its own path.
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
# Linux file systems whose only ACLs are POSIX ACLs. Any other type refuses.
LINUX_ACL_TYPES = ('ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'tmpfs', 'overlay')
# How WSL mounts Windows drives (WSL source, src/linux/init/drvfs.cpp). Other hosts use the last two for shares.
DRIVE_TYPES = ('drvfs', '9p', 'virtiofs')


class InterpreterTrustError(ValueError):
    """An interpreter path or its metadata could not be trusted."""


def _admin_gid():
    try:
        return grp.getgrnam('admin').gr_gid
    except KeyError:
        return None


def _linux():
    return sys.platform.startswith('linux')


def mount_type(mount_id, mountinfo):
    """File system type of one mount in /proc/self/mountinfo text (proc_pid_mountinfo(5))."""
    for line in mountinfo.split('\n'):  # splitlines() also breaks at characters the kernel does not escape
        fields = line.split(' ')
        if fields[0] == mount_id and '-' in fields[6:-1]:
            return fields[fields.index('-', 6) + 1]
    raise OSError(errno.ENODATA, 'the mount is not listed in mountinfo')


def file_system(path):
    """Linux: type of the file system holding the object itself; a final symbolic link is not followed.

    The kernel names the mount of an open descriptor (proc_pid_fdinfo(5)), so no path text is compared.
    """
    fd = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = Path('/proc/self/fdinfo/%d' % fd).read_text()
        mounts = os.fsdecode(Path('/proc/self/mountinfo').read_bytes())
    finally:
        os.close(fd)
    for line in info.splitlines():
        if line.startswith('mnt_id:'):
            return mount_type(line.split(':', 1)[1].strip(), mounts)
    raise OSError(errno.ENODATA, 'the kernel does not report the mount')


def drive_mount(path):
    """Linux: the type when path, or its nearest existing parent, is on a Windows drive or host share mount, else None.

    Raises OSError when the file system cannot be determined. Other platforms have no such mounts.
    """
    if not _linux():
        return None
    place = os.path.realpath(path)
    while not os.path.lexists(place) and place != os.path.dirname(place):
        place = os.path.dirname(place)
    kind = file_system(place)
    return kind if kind in DRIVE_TYPES else None


def _linux_acl_present(path):
    kind = file_system(path)
    if kind not in LINUX_ACL_TYPES:
        raise OSError(errno.ENOTSUP, 'absence of ACLs cannot be proven on file system type ' + kind)
    mode = os.lstat(path).st_mode
    names = ['system.posix_acl_access'] + (['system.posix_acl_default'] if stat.S_ISDIR(mode) else [])
    for name in names:
        try:
            os.getxattr(path, name, follow_symlinks=False)
            return True
        except OSError as exc:
            if exc.errno == errno.ENODATA:
                continue
            # On overlay ENOTSUP can come from a layer with another ACL model (see the limit above): only a link passes.
            if exc.errno == errno.ENOTSUP and (stat.S_ISLNK(mode) or kind != 'overlay'):
                continue
            raise
    return False


def _acl_present(path):
    if _linux():
        return _linux_acl_present(path)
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
    # symlink(7): on Linux a link always has mode 0777 and the kernel ignores it; its folder decides.
    mode = 0 if _linux() and stat.S_ISLNK(metadata.st_mode) else metadata.st_mode
    if mode & stat.S_IWOTH:
        raise InterpreterTrustError(f'{path}: world-writable interpreter component refused')
    if mode & stat.S_IWGRP and _linux():
        raise InterpreterTrustError(f'{path}: group-writable interpreter component refused')
    if mode & stat.S_IWGRP:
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


def _walk(spelling):
    """The physical path and metadata of spelling after checking every traversed component."""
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
    return current, metadata


def trusted_folder(path):
    """The physical path of a folder whose every traversed component passes the interpreter walk."""
    current, metadata = _walk(os.fspath(path))
    if not stat.S_ISDIR(metadata.st_mode):
        raise InterpreterTrustError(f'{current}: not a folder')
    return current


def trusted_interpreter(path):
    """Return a physical absolute path after inspecting every traversed component.

    Callers must keep the interpreter and its trusted parent directories stable
    during validation and subsequent use (the kit's exclusive writer window).
    """
    spelling = os.fspath(path)
    current, metadata = _walk(spelling)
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
