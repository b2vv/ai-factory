package backup

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/budget"
	"aifactory.local/storage/internal/config"
	"aifactory.local/storage/internal/control"
	"aifactory.local/storage/internal/registry"
	"aifactory.local/storage/internal/workflow"
	"bytes"
	"errors"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Tests for T43 S7 review round 1, findings 7 and 8 (backup restore).

// Finding 7: the operator validates the whole snapshot before it opens any database adapter.
func TestVerifyFileRejectsTruncatedSnapshots(t *testing.T) {
	d, op := streamControl(t)
	source, tasks := archive.NewMemStore(), newSnapshotFake()
	tasks.rows["p"] = []workflow.Task{{ID: "task", Version: 1, Fields: map[string]string{"title": "synthetic"}}}
	source.Put(archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "fixture", SessionID: "s", MessageID: "m", ConsentEpoch: 1, Text: "synthetic"})
	for _, create := range []func(*bytes.Buffer) error{
		func(b *bytes.Buffer) error { return Create(d, op, source, tasks, []string{"p"}, b) },
		func(b *bytes.Buffer) error { return CreateStream(d, op, source, tasks, []string{"p"}, b) },
	} {
		var raw bytes.Buffer
		if e := create(&raw); e != nil {
			t.Fatal(e)
		}
		if e := VerifyFile(bytes.NewReader(raw.Bytes()), time.Now()); e != nil {
			t.Fatal("complete snapshot rejected", e)
		}
		if e := VerifyFile(bytes.NewReader(raw.Bytes()[:raw.Len()/2]), time.Now()); e == nil {
			t.Fatal("truncated snapshot accepted")
		}
	}
}

// failingStore refuses archive writes after the first one: a restore that stops part-way.
type failingStore struct {
	*archive.MemStore
	puts int
}

func (s *failingStore) Put(r archive.Record) error {
	s.puts++
	if s.puts > 1 {
		return errors.New("synthetic write failure")
	}
	return s.MemStore.Put(r)
}

// Finding 8: a restore that fails part-way leaves a restore intent (not a generic external one), so the
// server can refuse to serve the partial target; only a rerun of the same snapshot resumes it.
func TestFailedRestoreLeavesARestoreIntentThatOnlyTheSameSnapshotResumes(t *testing.T) {
	state := filepath.Join(t.TempDir(), "control")
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	d, e := control.InitializeBudgeted(state, cfg)
	if e != nil {
		t.Fatal(e)
	}
	defer d.Close()
	l, e := budget.Open(filepath.Join(state, "budget.bin"), func() (budget.Sample, error) { return budget.LocalSample(state, cfg.LiveCapBytes) })
	if e != nil {
		t.Fatal(e)
	}
	if e = d.AttachBudget(l); e != nil {
		t.Fatal(e)
	}
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	d.MintProject(op, "p", "synthetic")
	d.SetConsent(op, "p", "synthetic", "capture", true)
	source := archive.NewMemStore()
	for _, id := range []string{"a", "b", "c"} {
		source.Put(archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "fixture", SessionID: "s", MessageID: id, ConsentEpoch: 1, Text: "synthetic"})
	}
	var raw bytes.Buffer
	if e = CreateStream(d, op, source, newSnapshotFake(), []string{"p"}, &raw); e != nil {
		t.Fatal(e)
	}
	d.SetRestoreSnapshot("snapshot-1")
	target := &failingStore{MemStore: archive.NewMemStore()}
	if _, e = RestoreFile(d, op, target, newSnapshotFake(), bytes.NewReader(raw.Bytes()), time.Now()); e == nil {
		t.Fatal("expected the synthetic write failure")
	}
	p := l.Snapshot().Pending
	if len(p) != 1 || p[0].Evidence.Kind != "restore" {
		t.Fatal("pending", p)
	}
	// Another snapshot cannot spend or clear it.
	d.SetRestoreSnapshot("snapshot-2")
	if _, e = RestoreFile(d, op, archive.NewMemStore(), newSnapshotFake(), bytes.NewReader(raw.Bytes()), time.Now()); e == nil {
		t.Fatal("a different snapshot resumed the failed restore")
	}
	// The same snapshot, into an emptied target, resumes and finishes it.
	d.SetRestoreSnapshot("snapshot-1")
	if _, e = RestoreFile(d, op, archive.NewMemStore(), newSnapshotFake(), bytes.NewReader(raw.Bytes()), time.Now()); e != nil {
		t.Fatal("rerun of the same snapshot", e)
	}
	if p := l.Snapshot().Pending; len(p) != 0 {
		t.Fatal("restore intent not finished", p)
	}
}

// T44 S3 (review round 2, finding 10): a project with archive metadata active is refused before any
// write, in both formats; the logical backup cannot restore its envelopes.
func TestRestoreRefusesMetadataActiveProject(t *testing.T) {
	d, op := streamControl(t)
	source, tasks := archive.NewMemStore(), newSnapshotFake()
	source.Put(archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "fixture", SessionID: "s", MessageID: "m", ConsentEpoch: 1, Text: "synthetic"})
	var v1, v2 bytes.Buffer
	if e := Create(d, op, source, tasks, []string{"p"}, &v1); e != nil {
		t.Fatal(e)
	}
	if e := CreateStream(d, op, source, tasks, []string{"p"}, &v2); e != nil {
		t.Fatal(e)
	}
	if e := d.BeginArchiveMigration(op, "p", "0123456789abcdef0123456789abcdef"); e != nil {
		t.Fatal(e)
	}
	for name, raw := range map[string][]byte{"v1": v1.Bytes(), "v2": v2.Bytes()} {
		target, rows := archive.NewMemStore(), newSnapshotFake()
		_, e := RestoreFile(d, op, target, rows, bytes.NewReader(raw), time.Now())
		if e == nil || !strings.Contains(e.Error(), "archive metadata active") {
			t.Fatal(name, "metadata-active project not refused:", e)
		}
		if w, _ := target.Scan("p", nil); len(w.Records) != 0 || len(rows.rows["p"]) != 0 {
			t.Fatal(name, "refused restore wrote", w.Records, rows.rows)
		}
	}
}

// T44 S4 (review round 2, finding 1): PrepareRestoreFile checks everything and reserves the intent
// without writing; a refused preflight leaves no intent; RestoreFile then resumes and finishes it.
func TestPrepareRestoreReservesWithoutWriting(t *testing.T) {
	state := filepath.Join(t.TempDir(), "control")
	cfg := config.Default()
	cfg.FreeHeadroom = 0
	d, e := control.InitializeBudgeted(state, cfg)
	if e != nil {
		t.Fatal(e)
	}
	defer d.Close()
	l, e := budget.Open(filepath.Join(state, "budget.bin"), func() (budget.Sample, error) { return budget.LocalSample(state, cfg.LiveCapBytes) })
	if e != nil {
		t.Fatal(e)
	}
	if e = d.AttachBudget(l); e != nil {
		t.Fatal(e)
	}
	op := registry.Principal{ID: "op", Kind: registry.Operator}
	d.MintProject(op, "p", "synthetic")
	d.SetConsent(op, "p", "synthetic", "capture", true)
	source := archive.NewMemStore()
	source.Put(archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "fixture", SessionID: "s", MessageID: "m", ConsentEpoch: 1, Text: "synthetic"})
	var raw bytes.Buffer
	if e = CreateStream(d, op, source, newSnapshotFake(), []string{"p"}, &raw); e != nil {
		t.Fatal(e)
	}
	d.SetRestoreSnapshot("bound-key")
	// A non-empty destination refuses with no intent.
	busy := archive.NewMemStore()
	busy.Put(archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "fixture", SessionID: "s", MessageID: "other", ConsentEpoch: 1, Text: "x"})
	if e = PrepareRestoreFile(d, op, busy, newSnapshotFake(), bytes.NewReader(raw.Bytes()), time.Now(), RestoreSchemaAllowance, false); e == nil {
		t.Fatal("non-empty destination prepared")
	}
	if p := l.Snapshot().Pending; len(p) != 0 {
		t.Fatal("refused preflight left an intent", p)
	}
	target, rows := archive.NewMemStore(), newSnapshotFake()
	if e = PrepareRestoreFile(d, op, target, rows, bytes.NewReader(raw.Bytes()), time.Now(), RestoreSchemaAllowance, false); e != nil {
		t.Fatal(e)
	}
	if w, _ := target.Scan("p", nil); len(w.Records) != 0 {
		t.Fatal("prepare wrote", w.Records)
	}
	p := l.Snapshot().Pending
	if len(p) != 1 || p[0].Evidence != (budget.Evidence{Kind: "restore", KeyHash: "bound-key"}) || p[0].Bytes < RestoreSchemaAllowance {
		t.Fatal("intent", p)
	}
	if _, e = RestoreFile(d, op, target, rows, bytes.NewReader(raw.Bytes()), time.Now()); e != nil {
		t.Fatal(e)
	}
	if p := l.Snapshot().Pending; len(p) != 0 {
		t.Fatal("restore intent not finished", p)
	}
}

// T44 S5: ForEachRestored reports, for both formats, the projects and records a restore writes.
func TestForEachRestoredListsWhatARestoreWrites(t *testing.T) {
	d, op := streamControl(t)
	source, tasks := archive.NewMemStore(), newSnapshotFake()
	r := archive.Record{Project: "p", Provider: "synthetic", SourceInstance: "fixture", SessionID: "s", MessageID: "m", ConsentEpoch: 1, Text: "synthetic"}
	source.Put(r)
	var v1, v2 bytes.Buffer
	if e := Create(d, op, source, tasks, []string{"p"}, &v1); e != nil {
		t.Fatal(e)
	}
	if e := CreateStream(d, op, source, tasks, []string{"p"}, &v2); e != nil {
		t.Fatal(e)
	}
	for name, raw := range map[string][]byte{"v1": v1.Bytes(), "v2": v2.Bytes()} {
		var projects []string
		var records []archive.Record
		if e := ForEachRestored(d, bytes.NewReader(raw), time.Now(), func(id string) { projects = append(projects, id) }, func(x archive.Record) { records = append(records, x) }); e != nil {
			t.Fatal(name, e)
		}
		if len(projects) != 1 || projects[0] != "p" || len(records) != 1 || records[0] != r {
			t.Fatal(name, projects, records)
		}
	}
}
