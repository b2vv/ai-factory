"""Trust-walk fixtures confined to temporary files, with injected policy inputs."""
import errno
import hashlib
import os
from pathlib import Path
import platform
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import interpreter_trust as trust


LINUX = sys.platform.startswith('linux')
DARWIN_ONLY = unittest.skipUnless(sys.platform == 'darwin', 'macOS rule')


def private_base(case):
    """A temporary folder the walk can reach: on Linux a TMPDIR below /tmp is refused, as it should be."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    base = Path(tmp.name).resolve()
    if any(p.stat().st_mode & 0o022 for p in base.parents):
        case.skipTest('TMPDIR has a group- or world-writable parent')
    return base


@unittest.skipUnless(sys.platform == 'darwin' or LINUX, 'macOS and Linux path permission semantics')
class InterpreterTrustTests(unittest.TestCase):
    def setUp(self):
        self.base = private_base(self)
        self.binary = self.base / 'python'
        self.binary.write_bytes(b'fixture interpreter')
        self.binary.chmod(0o755)
        acl_patch = patch.object(trust, '_acl_present', return_value=False)
        self.acl = acl_patch.start()
        self.addCleanup(acl_patch.stop)
        admin_patch = patch.object(trust, '_admin_gid', return_value=self.base.stat().st_gid)
        self.admin = admin_patch.start()
        self.addCleanup(admin_patch.stop)
        self.prefix = self.base / 'brew'
        self.prefix.mkdir(mode=0o755)
        prefix_patch = patch.object(trust, 'HOMEBREW_PREFIXES', {platform.machine(): (self.prefix,)})
        prefix_patch.start()
        self.addCleanup(prefix_patch.stop)

    def link(self, name, target):
        link = self.base / name
        link.symlink_to(target)
        if not LINUX:  # there a link always has mode 0777
            os.lchmod(link, 0o755)
        return link

    def test_symlink_chain(self):
        middle = self.link('middle', self.binary)
        entry = self.link('entry', middle.name)
        self.assertEqual(self.binary, trust.trusted_interpreter(entry))
        checked = [call.args[0] for call in self.acl.call_args_list]
        self.assertIn(entry, checked)
        self.assertIn(middle, checked)
        self.assertIn(self.binary, checked)

    def test_relative_dotdot_resolves_in_filesystem_order(self):
        nested = self.prefix / 'nested'
        nested.mkdir()
        binary = self.prefix / 'python'
        binary.write_bytes(b'other interpreter')
        binary.chmod(0o755)
        self.link('alias', nested)
        entry = self.link('entry', 'alias/../python')
        self.assertEqual(binary, trust.trusted_interpreter(entry))
        self.assertIn(nested, [call.args[0] for call in self.acl.call_args_list])

    def test_dotdot_cannot_skip_unsafe_or_missing_directory(self):
        unsafe = self.base / 'unsafe'
        unsafe.mkdir()
        unsafe.chmod(0o777)
        for directory, reason in [('unsafe', 'world-writable'), ('missing', 'cannot inspect')]:
            with self.subTest(directory=directory):
                entry = self.link('entry', f'{directory}/../python')
                with self.assertRaisesRegex(trust.InterpreterTrustError, reason):
                    trust.trusted_interpreter(entry)
                entry.unlink()

    @unittest.skipIf(os.getuid() == 0, 'root can search directories without execute bits')
    def test_dotdot_requires_searchable_directory(self):
        nested = self.base / 'nested'
        nested.mkdir()
        entry = self.link('entry', 'nested/../python')
        nested.chmod(0o600)
        for check in (trust.trusted_interpreter, trust.interpreter_signature):
            with self.subTest(check=check.__name__):
                with self.assertRaisesRegex(trust.InterpreterTrustError, 'directory search access'):
                    check(entry)
        nested.chmod(0o700)
        self.assertEqual(self.binary, trust.trusted_interpreter(entry))
        self.assertEqual(str(self.binary), trust.interpreter_signature(entry)['resolved'])

    def test_regular_file_cannot_be_traversed(self):
        for suffix in ('/', '/..'):
            with self.subTest(suffix=suffix):
                with self.assertRaisesRegex(trust.InterpreterTrustError, 'requires a directory'):
                    trust.trusted_interpreter(str(self.binary) + suffix)

    @DARWIN_ONLY  # PATH_MAX is 1024 there, 4096 on Linux
    def test_requested_spelling_requires_executable_access(self):
        names = [self.link(str(number) + 'a' * 189, '.').name for number in range(5)]
        leaf = self.link('b' * 90, self.binary.name)
        shorter = self.link('entry4', '/'.join(names[:4])) / leaf.name
        longer = self.link('entry5', '/'.join(names)) / leaf.name
        self.assertTrue(os.access(shorter, os.X_OK))
        self.assertEqual(self.binary, trust.trusted_interpreter(shorter))
        self.assertEqual(str(self.binary), trust.interpreter_signature(shorter)['resolved'])
        with self.assertRaises(OSError) as error:
            longer.stat()
        self.assertEqual(errno.ENAMETOOLONG, error.exception.errno)
        self.assertFalse(os.access(longer, os.X_OK))
        for check in (trust.trusted_interpreter, trust.interpreter_signature):
            with self.subTest(check=check.__name__):
                with self.assertRaisesRegex(trust.InterpreterTrustError, 'requested interpreter path'):
                    check(longer)

    def test_loop(self):
        self.link('one', 'two')
        two = self.link('two', 'one')
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'cycle'):
            trust.trusted_interpreter(two)

    def test_dangling_hop(self):
        entry = self.link('entry', 'missing')
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'cannot inspect.*'):
            trust.trusted_interpreter(entry)

    def test_hop_limit(self):
        target = self.binary
        for number in range(16):
            target = self.link(f'hop-{number}', target.name)
        self.assertEqual(self.binary, trust.trusted_interpreter(target))
        extra = self.link('extra', target.name)
        with self.assertRaisesRegex(trust.InterpreterTrustError, '16 symlink hops'):
            trust.trusted_interpreter(extra)

    def test_group_write_non_admin_inside_prefix_refused(self):
        self.prefix.chmod(0o775)
        self.admin.return_value = self.prefix.stat().st_gid + 1
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'group-writable'):
            trust.trusted_interpreter(self.prefix / 'python')

    def test_admin_group_outside_prefix_refused(self):
        self.base.chmod(0o775)
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'group-writable'):
            trust.trusted_interpreter(self.binary)

    @DARWIN_ONLY
    def test_link_mode_counts_on_macos(self):
        entry = self.link('entry', self.binary)
        os.lchmod(entry, 0o777)
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'entry: world-writable'):
            trust.trusted_interpreter(entry)

    @DARWIN_ONLY
    def test_admin_group_inside_prefix_accepted(self):
        self.prefix.chmod(0o775)
        binary = self.prefix / 'python'
        binary.write_bytes(b'fixture')
        binary.chmod(0o775)
        alias = self.link('alias', self.prefix)
        self.assertEqual(binary, trust.trusted_interpreter(alias / 'python'))

    def test_prefix_spelling_does_not_grant_outside_admin_write(self):
        outside = self.base / 'outside'
        outside.mkdir()
        outside.chmod(0o775)
        alias = self.link('brew/alias', outside)
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'group-writable'):
            trust.trusted_interpreter(alias / 'python')

    def test_acl_on_link_refused(self):
        entry = self.link('entry', self.binary)
        self.acl.side_effect = lambda path: path == entry
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'has an ACL'):
            trust.trusted_interpreter(entry)

    def test_acl_query_error_refused(self):
        self.acl.side_effect = OSError(errno.EACCES, 'permission denied')
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'cannot verify absence of ACL'):
            trust.trusted_interpreter(self.binary)

    def test_non_executable_and_directory_refused(self):
        self.binary.chmod(0o644)
        for path in (self.binary, self.prefix):
            with self.subTest(path=path):
                with self.assertRaisesRegex(trust.InterpreterTrustError, 'regular executable'):
                    trust.trusted_interpreter(path)

    def test_signature_and_legacy_comparison(self):
        entry = self.link('entry', self.binary)
        self.binary.chmod(0o700)
        self.assertEqual(0o777 if LINUX else 0o755, entry.lstat().st_mode & 0o777)
        spelling = str(self.base) + '/./entry'
        sig = trust.interpreter_signature(spelling)
        legacy = {'sha256': hashlib.sha256(b'fixture interpreter').hexdigest(), 'mode': 0o700}
        self.assertEqual(dict(legacy, path=spelling, resolved=str(self.binary)), sig)
        self.assertTrue(trust.signature_matches(legacy, sig))
        self.assertFalse(trust.signature_matches(dict(legacy, mode=0o755), sig))
        self.assertFalse(trust.signature_matches(dict(legacy, sha256='changed'), sig))
        self.assertTrue(trust.signature_matches(sig, sig.copy()))
        self.assertFalse(trust.signature_matches(sig, dict(sig, resolved=str(entry))))
        for change in ({'sha256': 'changed'}, {'mode': 0o755}, {'path': str(entry)}):
            with self.subTest(change=change):
                self.assertFalse(trust.signature_matches(sig, dict(sig, **change)))
        for missing in ('path', 'resolved'):
            with self.subTest(missing=missing):
                partial = sig.copy()
                del partial[missing]
                self.assertFalse(trust.signature_matches(partial, sig))
        self.assertFalse(trust.signature_matches({'sha256': sig['sha256']}, sig))


class ComponentPolicyTests(unittest.TestCase):
    def test_owner_must_be_root_or_current_user(self):
        path = Path('/fixture/python')
        metadata = SimpleNamespace(st_uid=1001, st_gid=100, st_mode=0o755)
        with patch.object(trust.os, 'getuid', return_value=1001), \
                patch.object(Path, 'lstat', return_value=metadata), \
                patch.object(trust, '_acl_present', return_value=False):
            for uid in (0, 1001):
                metadata.st_uid = uid
                self.assertEqual(metadata, trust._checked_stat(path))
            metadata.st_uid = 1002
            with self.assertRaisesRegex(trust.InterpreterTrustError, 'owned by root or the current user'):
                trust._checked_stat(path)

    def test_fixed_homebrew_admin_scope(self):
        metadata = SimpleNamespace(st_uid=0, st_gid=80, st_mode=0o775)
        prefixes = {
            'arm64': ('/opt/homebrew',),
            'x86_64': ('/usr/local/Homebrew', '/usr/local/Cellar', '/usr/local/bin', '/usr/local/opt'),
        }
        with patch.object(Path, 'lstat', return_value=metadata), \
                patch.object(trust.sys, 'platform', 'darwin'), \
                patch.object(trust, '_acl_present', return_value=False), \
                patch.object(trust.grp, 'getgrnam', return_value=SimpleNamespace(gr_gid=80)) as group:
            for machine, allowed in prefixes.items():
                other = [prefix for arch, paths in prefixes.items() if arch != machine for prefix in paths]
                with patch.object(trust.platform, 'machine', return_value=machine):
                    for prefix in allowed:
                        for path in (Path(prefix), Path(prefix) / 'python'):
                            with self.subTest(machine=machine, path=path):
                                self.assertEqual(metadata, trust._checked_stat(path))
                    refused = other + [str(Path(prefix).parent) for prefix in allowed]
                    refused += [prefix + '-other' for prefix in allowed]
                    for path in refused:
                        with self.subTest(machine=machine, path=path):
                            with self.assertRaisesRegex(trust.InterpreterTrustError, 'group-writable'):
                                trust._checked_stat(Path(path))
                    metadata.st_mode = 0o777
                    with self.assertRaisesRegex(trust.InterpreterTrustError, 'world-writable'):
                        trust._checked_stat(Path(allowed[0]) / 'python')
                    metadata.st_mode = 0o775
            self.assertTrue(group.called)
            for call in group.call_args_list:
                self.assertEqual(('admin',), call.args)


@unittest.skipUnless(sys.platform == 'darwin', 'requires macOS ACL and xattr tools')
class NativeACLTests(unittest.TestCase):
    def test_xattr_only_and_acl(self):
        with tempfile.TemporaryDirectory() as temp:
            binary = Path(temp).resolve() / 'python'
            binary.write_bytes(b'fixture')
            binary.chmod(0o755)
            subprocess.run(['/usr/bin/xattr', '-w', 'com.example.fixture', 'test', str(binary)], check=True)
            self.assertFalse(trust._acl_present(binary))
            # Query only the fixture's native metadata here; the walk separately
            # tests refusal of ACLs anywhere, including temporary ancestors.
            real_query = trust._acl_present
            with patch.object(trust, '_acl_present', side_effect=lambda path: real_query(path) if path == binary else False):
                self.assertEqual(binary, trust.trusted_interpreter(binary))
                subprocess.run(['/bin/chmod', '+a', 'everyone allow read', str(binary)], check=True)
                self.assertTrue(real_query(binary))
                link = binary.with_name('entry')
                link.symlink_to(binary)
                self.assertFalse(real_query(link))
                with self.assertRaisesRegex(trust.InterpreterTrustError, 'has an ACL'):
                    trust.trusted_interpreter(binary)


ACCESS, DEFAULT = 'system.posix_acl_access', 'system.posix_acl_default'


class SimulatedLinuxTests(unittest.TestCase):
    """SIMULATED Linux answers: they show the decisions, not how a Linux kernel behaves."""

    def setUp(self):
        self.base = private_base(self)
        self.binary = self.base / 'python'
        self.binary.write_bytes(b'fixture')
        self.binary.chmod(0o755)
        self.kind = 'ext4'
        self.answers = {}   # (path, attribute) -> value or errno; anything else has no ACL
        self.asked = []

        def getxattr(path, name, *, follow_symlinks=True):
            self.assertFalse(follow_symlinks)
            self.asked.append((Path(path), name))
            answer = self.answers.get((Path(path), name), errno.ENODATA)
            if isinstance(answer, int):
                raise OSError(answer, os.strerror(answer))
            return answer
        for change in (patch.object(trust.sys, 'platform', 'linux'),
                       patch.object(trust, 'file_system', side_effect=lambda path: self.kind),
                       patch.object(trust.os, 'getxattr', getxattr, create=True)):
            change.start()
            self.addCleanup(change.stop)

    def test_file_answers(self):
        for answer, expected in ((b'acl', True), (errno.ENODATA, False), (errno.ENOTSUP, False)):
            with self.subTest(answer=answer):
                self.answers = {(self.binary, ACCESS): answer}
                self.assertIs(expected, trust._acl_present(self.binary))
        self.assertNotIn((self.binary, DEFAULT), self.asked)
        for code in (errno.EACCES, errno.EPERM, errno.EIO, errno.ENOSYS, errno.ERANGE, errno.E2BIG, errno.ENOENT):
            with self.subTest(code=code):
                self.answers = {(self.binary, ACCESS): code}
                with self.assertRaises(OSError) as error:
                    trust._acl_present(self.binary)
                self.assertEqual(code, error.exception.errno)
                with self.assertRaisesRegex(trust.InterpreterTrustError, 'cannot verify absence of ACL'):
                    trust.trusted_interpreter(self.binary)

    def test_folder_default_acl(self):
        self.answers = {(self.base, DEFAULT): b'acl'}
        self.assertTrue(trust._acl_present(self.base))
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'has an ACL'):
            trust.trusted_interpreter(self.binary)
        self.answers = {(self.base, DEFAULT): errno.EIO}
        with self.assertRaises(OSError):
            trust._acl_present(self.base)

    def test_overlay_without_an_answer_is_unknown(self):
        self.kind = 'overlay'
        self.assertFalse(trust._acl_present(self.binary))
        entry = self.base / 'entry'
        entry.symlink_to(self.binary)
        self.answers = {(self.binary, ACCESS): errno.ENOTSUP, (entry, ACCESS): errno.ENOTSUP}
        self.assertFalse(trust._acl_present(entry))
        with self.assertRaises(OSError):
            trust._acl_present(self.binary)

    def test_file_system_types(self):
        for self.kind in trust.LINUX_ACL_TYPES:
            self.assertFalse(trust._acl_present(self.binary))
        self.asked.clear()
        for self.kind in ('nfs', 'nfs4', 'zfs', 'cifs', '9p', 'drvfs', 'virtiofs', 'fuse.sshfs', 'proc', 'unknown'):
            with self.subTest(kind=self.kind):
                with self.assertRaisesRegex(trust.InterpreterTrustError, 'file system type ' + self.kind):
                    trust.trusted_interpreter(self.binary)
        self.assertEqual([], self.asked)

    def test_link_mode_is_ignored_but_its_owner_and_target_are_not(self):
        entry = self.base / 'entry'
        entry.symlink_to(self.binary)
        if hasattr(os, 'lchmod'):
            os.lchmod(entry, 0o777)  # what Linux reports for every link
        self.assertEqual(self.binary, trust.trusted_interpreter(entry))
        self.binary.chmod(0o777)
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'world-writable'):
            trust.trusted_interpreter(entry)
        link = SimpleNamespace(st_uid=os.getuid() + 1, st_gid=0, st_mode=0o120777)
        with patch.object(Path, 'lstat', return_value=link):
            with self.assertRaisesRegex(trust.InterpreterTrustError, 'owned by root or the current user'):
                trust._checked_stat(entry)

    def test_no_homebrew_exception(self):
        self.binary.chmod(0o775)
        with patch.object(trust, 'HOMEBREW_PREFIXES', {platform.machine(): (self.base,)}), \
                patch.object(trust, '_admin_gid', return_value=self.binary.stat().st_gid):
            with self.assertRaisesRegex(trust.InterpreterTrustError, 'group-writable'):
                trust.trusted_interpreter(self.binary)

    def test_trusted_folder(self):
        self.assertEqual(self.base, trust.trusted_folder(self.base))
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'not a folder'):
            trust.trusted_folder(self.binary)
        self.base.chmod(0o775)
        self.addCleanup(self.base.chmod, 0o700)
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'group-writable'):
            trust.trusted_folder(self.base)

    def test_drive_mount(self):
        for self.kind in trust.DRIVE_TYPES:
            self.assertEqual(self.kind, trust.drive_mount(self.base / 'absent' / 'deeper'))
        self.assertEqual(self.base, Path(trust.file_system.call_args.args[0]))
        self.kind = 'ext4'
        self.assertIsNone(trust.drive_mount(self.base))
        trust.file_system.side_effect = PermissionError(errno.EACCES, 'Permission denied')
        with self.assertRaises(OSError):
            trust.drive_mount(self.base)
        with patch.object(trust.sys, 'platform', 'darwin'):
            self.assertIsNone(trust.drive_mount(self.base))


class MountInfoTests(unittest.TestCase):
    MOUNTS = ('22 1 8:32 / / rw,relatime - ext4 /dev/sdc rw\n'
              '90 22 0:60 / /mnt/c rw,noatime - 9p C:\\134 rw,aname=drvfs;path=C:\\\n'
              '91 22 0:61 / /mnt/a\\040-\\040b rw shared:1 master:2 - virtiofs drvfsaC rw\n'
              '92 22 0:62 / /broken rw\n'
              '94 22 0:64 /a\x0c93 22 0:9 / /x rw - tmpfs none rw /srv rw - nfs4 host:/ rw\n'
              '93 22 0:63 / /srv rw - nfs4 host:/ rw\n')

    def test_type_by_mount_id(self):
        for ident, kind in (('22', 'ext4'), ('90', '9p'), ('91', 'virtiofs'), ('93', 'nfs4')):
            self.assertEqual(kind, trust.mount_type(ident, self.MOUNTS))
        for ident in ('9', '92', ''):
            with self.subTest(ident=ident), self.assertRaises(OSError):
                trust.mount_type(ident, self.MOUNTS)


@unittest.skipUnless(LINUX, 'needs a real Linux host')
class NativeLinuxTests(unittest.TestCase):
    """REAL Linux answers, nothing simulated."""

    # struct posix_acl_xattr: version 2, then (tag, permissions, id): owner, one named user, group, mask, other.
    ACL = struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *entry) for entry in (
        (0x01, 7, 0xffffffff), (0x02, 7, 12345), (0x04, 5, 0xffffffff), (0x10, 7, 0xffffffff), (0x20, 5, 0xffffffff)))

    def setUp(self):
        self.base = private_base(self)
        self.binary = self.base / 'python'
        self.binary.write_bytes(b'fixture')
        self.binary.chmod(0o755)
        self.assertIn(trust.file_system(self.base), trust.LINUX_ACL_TYPES, 'run this suite on a local file system')

    def set_acl(self, path, name):
        try:
            os.setxattr(path, name, self.ACL)
        except OSError as exc:
            if exc.errno == errno.ENOTSUP:
                self.skipTest('this mount has no ACL support')
            raise

    def test_ordinary_paths_and_links(self):
        entry = self.base / 'entry'
        entry.symlink_to(self.binary)
        for path in (Path('/'), self.base, self.binary, entry):
            self.assertFalse(trust._acl_present(path), path)
        self.assertEqual(self.binary, trust.trusted_interpreter(entry))

    def test_access_acl(self):
        self.set_acl(self.binary, ACCESS)
        self.assertTrue(trust._acl_present(self.binary))
        self.binary.chmod(0o755)
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'has an ACL'):
            trust.trusted_interpreter(self.binary)
        entry = self.base / 'entry'
        entry.symlink_to(self.binary)
        self.assertFalse(trust._acl_present(entry))

    def test_default_acl(self):
        self.set_acl(self.base, DEFAULT)
        with self.assertRaisesRegex(trust.InterpreterTrustError, 'has an ACL'):
            trust.trusted_interpreter(self.binary)

    def test_link_belongs_to_its_own_folder(self):
        entry = self.base / 'entry'
        entry.symlink_to('/proc')
        self.assertEqual(trust.file_system(self.base), trust.file_system(entry))

    def test_mounts(self):
        self.assertEqual('proc', trust.file_system('/proc'))
        with self.assertRaisesRegex(OSError, 'file system type proc'):
            trust._acl_present(Path('/proc'))
        self.assertIsNone(trust.drive_mount(self.base / 'absent'))

    def test_running_interpreter(self):
        self.assertEqual(Path(sys.executable).resolve(), trust.trusted_interpreter(sys.executable))


class ACLPlatformTests(unittest.TestCase):
    def test_native_null_acl_query_fails_closed_on_error(self):
        for code in (errno.EACCES, 0):
            with self.subTest(code=code), patch.object(trust.sys, 'platform', 'darwin'), \
                    patch.object(trust.ctypes, 'CDLL') as load:
                def null_query(*args):
                    trust.ctypes.set_errno(code)
                    return None

                load.return_value.acl_get_link_np.side_effect = null_query
                with self.assertRaises(OSError) as error:
                    trust._acl_present(Path('/fixture/python'))
                self.assertEqual(code, error.exception.errno)

    def test_unsupported_platform_fails_closed(self):
        with patch.object(trust.sys, 'platform', 'unsupported'):
            with self.assertRaises(OSError) as error:
                trust._acl_present(Path('/'))
            self.assertEqual(errno.ENOTSUP, error.exception.errno)
