package backup

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
)

// A hold marks a backup file as the input of a pending restore or rollback intent. Expiry retains a
// held file whatever its age and whichever state runs it, so the exact retry that settles the intent
// keeps its input (T44 review round 3, finding 5). The hold is an empty file beside the backup,
// "<name>.hold", written before the intent is reserved and removed only once no intent is pending;
// a crash leaves it in place, which keeps the backup until an operator removes the hold.
const holdSuffix = ".hold"

func holdPath(path string) string { return path + holdSuffix }

// held reports whether the backup at path is held.
func held(path string) (bool, error) {
	_, e := os.Lstat(holdPath(path))
	if e == nil {
		return true, nil
	}
	if errors.Is(e, os.ErrNotExist) {
		return false, nil
	}
	return false, e
}

// HoldFile durably holds the backup at path. When the file lies in a backup repository, the
// repository lock is taken while the hold is written, so a concurrent expiry either sees the hold or
// finishes before it.
func HoldFile(path string) error {
	path, e := filepath.EvalSymlinks(path)
	if e != nil {
		return e
	}
	dir := filepath.Dir(path)
	unlock, e := lockIfRepository(dir)
	if e != nil {
		return e
	}
	defer unlock()
	return writeHold(path)
}

// Hold holds the named backup of this repository; the caller already owns the repository lock.
func (r *Repository) Hold(name string) error {
	if !backupName.MatchString(name) {
		return fmt.Errorf("backup: invalid name")
	}
	return writeHold(filepath.Join(r.dir, name))
}

// Release removes the hold on the named backup of this repository, if any.
func (r *Repository) Release(name string) error {
	if !backupName.MatchString(name) {
		return fmt.Errorf("backup: invalid name")
	}
	return ReleaseFile(filepath.Join(r.dir, name))
}

func writeHold(path string) error {
	dir := filepath.Dir(path)
	f, e := os.OpenFile(holdPath(path), os.O_WRONLY|os.O_CREATE, 0o600)
	if e != nil {
		return e
	}
	if e = f.Sync(); e != nil {
		f.Close()
		return e
	}
	if e = f.Close(); e != nil {
		return e
	}
	return syncDir(dir)
}

// ReleaseFile removes the hold on the backup at path, if any.
func ReleaseFile(path string) error {
	path, e := filepath.EvalSymlinks(path)
	if e != nil {
		return e
	}
	if e = os.Remove(holdPath(path)); e != nil {
		if errors.Is(e, os.ErrNotExist) {
			return nil
		}
		return e
	}
	return syncDir(filepath.Dir(path))
}

func lockIfRepository(dir string) (func(), error) {
	path := filepath.Join(dir, ".backup.lock")
	if _, e := os.Lstat(path); errors.Is(e, os.ErrNotExist) {
		return func() {}, nil
	}
	fd, e := syscall.Open(path, syscall.O_RDWR|syscall.O_NOFOLLOW, 0)
	if e != nil {
		return nil, e
	}
	f := os.NewFile(uintptr(fd), path)
	if e = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB); e != nil {
		f.Close()
		return nil, fmt.Errorf("backup: directory busy: %w", e)
	}
	return func() { f.Close() }, nil
}

func syncDir(dir string) error {
	d, e := os.Open(dir)
	if e != nil {
		return e
	}
	defer d.Close()
	return d.Sync()
}
