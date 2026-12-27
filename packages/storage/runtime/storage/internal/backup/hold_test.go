package backup

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// T44 review rounds 3 and 4: a backup held by a pending restore or rollback survives expiry, whichever
// state runs it. Holds are owned: one operation's release leaves another's hold, so the backup stays
// until every owner has released it. HoldFile serializes with the repository lock, creating it when a
// plain directory has none.
func TestExpiryRetainsHeldBackup(t *testing.T) {
	dir := filepath.Join(privateTempDir(t), "backups")
	if e := os.Mkdir(dir, 0700); e != nil {
		t.Fatal(e)
	}
	now := time.Now().UTC()
	writeExpiryFixture(t, dir, "old.backup", now.Add(-31*24*time.Hour))
	path := filepath.Join(dir, "old.backup")
	opened, e := os.Open(path)
	if e != nil {
		t.Fatal(e)
	}
	defer opened.Close()
	const a, b = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
	if e := HoldFile(path, a, opened); e != nil {
		t.Fatal(e)
	}
	if _, e := os.Stat(filepath.Join(dir, ".backup.lock")); e != nil {
		t.Fatal("the first hold did not create the repository lock", e)
	}
	if e := HoldFile(path, b, opened); e != nil {
		t.Fatal(e)
	}
	r, e := OpenRepository(dir, 1<<20, 0)
	if e != nil {
		t.Fatal(e)
	}
	if e := HoldFile(path, a, opened); e == nil || !strings.Contains(e.Error(), "busy") {
		t.Fatal("hold written while another owner held the repository lock", e)
	}
	if e = r.Release("old.backup", b); e != nil {
		t.Fatal(e)
	}
	result, e := r.Expire(now)
	if e != nil || len(result.Removed) != 0 || len(result.Retained) != 1 {
		t.Fatal("a backup still held by another operation expired", result, e)
	}
	if e = r.Release("old.backup", a); e != nil {
		t.Fatal(e)
	}
	result, e = r.Expire(now)
	if e != nil || len(result.Removed) != 1 {
		t.Fatal("released backup kept", result, e)
	}
	r.Close()
	if e := HoldFile(path, "not-an-owner", opened); e == nil {
		t.Fatal("invalid owner accepted")
	}
}

// T44 review round 5, R5-7: the hold is taken under the directory lock and only for the file the
// operation opened. A backup that expiry removed (or another file put in its place) after it was
// opened gets no hold, and no sidecar is created for it.
func TestHoldRefusesVanishedOrReplacedBackup(t *testing.T) {
	dir := filepath.Join(privateTempDir(t), "backups")
	if e := os.Mkdir(dir, 0700); e != nil {
		t.Fatal(e)
	}
	now := time.Now().UTC()
	writeExpiryFixture(t, dir, "old.backup", now.Add(-31*24*time.Hour))
	path := filepath.Join(dir, "old.backup")
	opened, e := os.Open(path)
	if e != nil {
		t.Fatal(e)
	}
	defer opened.Close()
	const owner = "cccccccccccccccc"
	// Another file now carries the name: the hold would protect a backup the operation never read.
	if e = os.Rename(path, path+".aside"); e != nil {
		t.Fatal(e)
	}
	writeExpiryFixture(t, dir, "old.backup", now.Add(-31*24*time.Hour))
	if e = HoldFile(path, owner, opened); e == nil || !strings.Contains(e.Error(), "replaced") {
		t.Fatal("a hold was written for a replaced backup", e)
	}
	r, e := OpenRepository(dir, 1<<20, 0)
	if e != nil {
		t.Fatal(e)
	}
	if e = r.Hold("old.backup", owner, opened); e == nil || !strings.Contains(e.Error(), "replaced") {
		t.Fatal("the repository held a replaced backup", e)
	}
	r.Close()
	// Expiry removed the opened backup: no hold, and no sidecar for a missing backup.
	if e = os.Remove(path); e != nil {
		t.Fatal(e)
	}
	if e = os.Rename(path+".aside", path+".gone"); e != nil {
		t.Fatal(e)
	}
	if e = os.Remove(path + ".gone"); e != nil {
		t.Fatal(e)
	}
	if e = HoldFile(path, owner, opened); e == nil {
		t.Fatal("a hold was written for a removed backup")
	}
	if r, e = OpenRepository(dir, 1<<20, 0); e != nil {
		t.Fatal(e)
	}
	if e = r.Hold("old.backup", owner, opened); e == nil || !strings.Contains(e.Error(), "no longer exists") {
		t.Fatal("the repository held a removed backup", e)
	}
	r.Close()
	if matches, _ := filepath.Glob(path + holdSuffix + "*"); len(matches) != 0 {
		t.Fatal("a hold sidecar exists for a removed backup", matches)
	}
}
