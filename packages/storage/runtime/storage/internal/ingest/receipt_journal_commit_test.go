package ingest

import (
	"bytes"
	"crypto/sha256"
	"fmt"
	"os"
	"path/filepath"
	"reflect"
	"testing"
	"time"

	"aifactory.local/storage/internal/archive"
)

// Opening rejects a damaged commit and otherwise restores exactly the committed receipts and totals before the next append.
func TestJournalCommitBoundary(t *testing.T) {
	frame := func(e journalEntry) []byte {
		t.Helper()
		raw, err := journalFrame(e)
		if err != nil {
			t.Fatal(err)
		}
		return raw
	}
	when := time.Date(2026, 12, 31, 23, 59, 58, 123456789, time.UTC)
	record := archive.Record{Project: "alpha", Provider: "codex", SourceInstance: "host", SessionID: "s", MessageID: "a", ConsentEpoch: 3}
	first := reclaimedEntry(record, 7, 181, &when)
	record.MessageID = "b"
	second := reclaimedEntry(record, 19, 409, nil)
	record.MessageID = "discarded"
	extra := reclaimedEntry(record, 20, 255, &when)
	record.MessageID = "new"
	next := reclaimedEntry(record, 21, 333, &when)
	totals := journalEntry{Kind: "totals", ErasedRecords: 4, ErasedBytes: 917, Pending: []string{"old"}}
	header := frame(journalEntry{Kind: "header", Coverage: coverageComplete})
	prefix := bytes.Join([][]byte{journalMagic, header, frame(totals), frame(first)}, nil)
	committed := bytes.Join([][]byte{prefix, frame(second)}, nil)
	commit := []byte(fmt.Sprintf(`{"length":%d,"sha256":"%x"}`, len(committed), sha256.Sum256(committed)))
	tail := frame(extra)
	join := func(suffix []byte) []byte { return bytes.Join([][]byte{committed, suffix}, nil) }

	// A valid frame checksum alone cannot authenticate the committed prefix.
	replacement := second
	replacement.Seq = 18
	substituted := bytes.Join([][]byte{prefix, frame(replacement)}, nil)
	if len(substituted) != len(committed) {
		t.Fatal("replacement changed frame length")
	}

	for _, tc := range []struct {
		name   string
		raw    []byte
		refuse bool
	}{
		{"empty file", nil, true},
		{"last committed frame missing", prefix, true},
		{"valid frame with different sequence", substituted, true},
		{"exact boundary", committed, false},
		{"one extra byte", join(tail[:1]), false},
		{"torn checksum", join(tail[:len(tail)-1]), false},
		{"whole receipt then torn frame", join(append(bytes.Clone(tail), 0, 0)), false},
		{"invalid frame length", join([]byte{0xff, 0xff, 0xff, 0xff}), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			walDir := filepath.Join(t.TempDir(), "wal")
			path := journalPathFor(walDir)
			if err := os.WriteFile(commitPathFor(walDir), commit, 0600); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(path, tc.raw, 0600); err != nil {
				t.Fatal(err)
			}
			// The persisted header must override the legacy coverage default.
			j, err := openReceiptJournal(walDir, true)
			if tc.refuse {
				if err == nil {
					j.close()
					t.Fatal("accepted damaged committed data")
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			defer func() {
				if j != nil {
					j.close()
				}
			}()
			want := map[string]journalEntry{
				archive.IdentityKey(first.identity()):  first,
				archive.IdentityKey(second.identity()): second,
			}
			check := func(got *receiptJournal) {
				t.Helper()
				if !reflect.DeepEqual(got.entries, want) {
					t.Errorf("receipts = %+v, want %+v", got.entries, want)
				}
				if got.coverage != coverageComplete || got.erasedRecords != 4 || got.erasedBytes != 917 || !reflect.DeepEqual(got.pending, map[string]bool{"old": true}) {
					t.Errorf("coverage %q, erased %d records / %d bytes, pending %v", got.coverage, got.erasedRecords, got.erasedBytes, got.pending)
				}
			}
			check(j)
			raw, err := os.ReadFile(path)
			if err != nil {
				t.Fatal(err)
			}
			if !bytes.Equal(raw, committed) {
				t.Errorf("journal differs from committed prefix: got %d bytes, want %d", len(raw), len(committed))
			}

			if len(tc.raw) > len(committed) {
				if err := j.append([]journalEntry{next}); err != nil {
					t.Fatal(err)
				}
				if err := j.close(); err != nil {
					t.Fatal(err)
				}
				j, err = openReceiptJournal(walDir, true)
				if err != nil {
					t.Fatal(err)
				}

				want[archive.IdentityKey(next.identity())] = next
				check(j)
			}
		})
	}
}

// A journal created after a legacy reclaim retains incomplete coverage across restarts.
func TestJournalRetainsLegacyCoverage(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "wal")
	j, err := openReceiptJournal(dir, true)
	if err != nil {
		t.Fatal(err)
	}
	entry := reclaimedEntry(archive.Record{Project: "p", SessionID: "s", MessageID: "new"}, 1, 181, nil)
	if err := j.append([]journalEntry{entry}); err != nil {
		j.close()
		t.Fatal(err)
	}
	if err := j.close(); err != nil {
		t.Fatal(err)
	}
	reopened, err := openReceiptJournal(dir, false)
	if err != nil {
		t.Fatal(err)
	}
	defer reopened.close()
	if reopened.coverage != coverageAfterAlpha || reopened.complete() {
		t.Fatalf("coverage after legacy reclaim = %q, want %q", reopened.coverage, coverageAfterAlpha)
	}
}
