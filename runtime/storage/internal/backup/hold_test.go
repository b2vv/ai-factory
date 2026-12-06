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
	const a, b = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
	if e := HoldFile(path, a); e != nil {
		t.Fatal(e)
	}
	if _, e := os.Stat(filepath.Join(dir, ".backup.lock")); e != nil {
		t.Fatal("the first hold did not create the repository lock", e)
	}
	if e := HoldFile(path, b); e != nil {
		t.Fatal(e)
	}
	r, e := OpenRepository(dir, 1<<20, 0)
	if e != nil {
		t.Fatal(e)
	}
	if e := HoldFile(path, a); e == nil || !strings.Contains(e.Error(), "busy") {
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
	if e := HoldFile(path, "not-an-owner"); e == nil {
		t.Fatal("invalid owner accepted")
	}
}
