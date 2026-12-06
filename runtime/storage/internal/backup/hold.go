package backup

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"syscall"
)

// A hold marks a backup file as the input of a restore or rollback. Expiry retains a held file
// whatever its age and whichever state runs it, so the exact retry that settles a pending intent
// keeps its input (T44 review rounds 3 and 4). Each operation owns its hold, an empty
// "<name>.hold.<owner>" beside the backup, where owner names the operation (its intent key and its
// state): another operation's refusal or completion never removes it. The operation writes it before
// it can reserve its intent and removes it only when its ledger shows, with a certain write, that
// nothing is pending; a crash leaves it, and the same operation's next run removes it.
const holdSuffix = ".hold."

var holdOwner = regexp.MustCompile(`^[0-9a-f]{16,64}$`)

func holdPath(path, owner string) string { return path + holdSuffix + owner }

// held reports whether any operation holds the backup at path.
func held(path string) (bool, error) {
	matches, e := filepath.Glob(globEscape(path) + holdSuffix + "*")
	if e != nil {
		return false, e
	}
	return len(matches) > 0, nil
}

func globEscape(path string) string {
	return regexp.MustCompile(`[\\*?\[]`).ReplaceAllString(path, `\$0`)
}

// HoldFile durably holds the backup at path for owner. The directory's repository lock (created if
// absent) is taken while the hold is written, so a concurrent expiry either sees the hold or
// finishes before it.
func HoldFile(path, owner string) error {
	if !holdOwner.MatchString(owner) {
		return fmt.Errorf("backup: invalid hold owner")
	}
	path, e := filepath.EvalSymlinks(path)
	if e != nil {
		return e
	}
	unlock, e := lockDirectory(filepath.Dir(path))
	if e != nil {
		return e
	}
	defer unlock()
	return writeHold(path, owner)
}

// ReleaseFile removes owner's hold on the backup at path, if any.
func ReleaseFile(path, owner string) error {
	if !holdOwner.MatchString(owner) {
		return fmt.Errorf("backup: invalid hold owner")
	}
	path, e := filepath.EvalSymlinks(path)
	if e != nil {
		return e
	}
	if e = os.Remove(holdPath(path, owner)); e != nil {
		if errors.Is(e, os.ErrNotExist) {
			return nil
		}
		return e
	}
	return syncDir(filepath.Dir(path))
}

// Hold holds the named backup of this repository for owner; the caller owns the repository lock.
func (r *Repository) Hold(name, owner string) error {
	if !backupName.MatchString(name) || !holdOwner.MatchString(owner) {
		return fmt.Errorf("backup: invalid hold")
	}
	return writeHold(filepath.Join(r.dir, name), owner)
}

// Release removes owner's hold on the named backup of this repository, if any.
func (r *Repository) Release(name, owner string) error {
	if !backupName.MatchString(name) {
		return fmt.Errorf("backup: invalid name")
	}
	return ReleaseFile(filepath.Join(r.dir, name), owner)
}

func writeHold(path, owner string) error {
	dir := filepath.Dir(path)
	f, e := os.OpenFile(holdPath(path, owner), os.O_WRONLY|os.O_CREATE, 0o600)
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

// lockDirectory takes the directory's repository lock, creating the lock file when absent, so the
// first hold and the first repository open are serialized.
func lockDirectory(dir string) (func(), error) {
	path := filepath.Join(dir, ".backup.lock")
	fd, e := syscall.Open(path, syscall.O_RDWR|syscall.O_CREAT|syscall.O_NOFOLLOW, 0o600)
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
