package backup

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// T44 review round 3, finding 5: a backup held by a pending restore or rollback survives expiry,
// whichever state runs it; once the hold goes, expiry removes it as usual. HoldFile refuses while
// another process owns the repository lock.
func TestExpiryRetainsHeldBackup(t *testing.T) {
	dir := filepath.Join(privateTempDir(t), "backups")
	if e := os.Mkdir(dir, 0700); e != nil {
		t.Fatal(e)
	}
	now := time.Now().UTC()
	writeExpiryFixture(t, dir, "old.backup", now.Add(-31*24*time.Hour))
	path := filepath.Join(dir, "old.backup")
	if e := HoldFile(path); e != nil {
		t.Fatal(e)
	}
	r, e := OpenRepository(dir, 1<<20, 0)
	if e != nil {
		t.Fatal(e)
	}
	if e := HoldFile(path); e == nil || !strings.Contains(e.Error(), "busy") {
		t.Fatal("hold written while another owner held the repository lock", e)
	}
	result, e := r.Expire(now)
	if e != nil || len(result.Removed) != 0 || len(result.Retained) != 1 {
		t.Fatal("held backup expired", result, e)
	}
	if e = r.Release("old.backup"); e != nil {
		t.Fatal(e)
	}
	result, e = r.Expire(now)
	if e != nil || len(result.Removed) != 1 {
		t.Fatal("released backup kept", result, e)
	}
	r.Close()
	if _, e := os.Stat(path + holdSuffix); !os.IsNotExist(e) {
		t.Fatal("hold left", e)
	}
}
