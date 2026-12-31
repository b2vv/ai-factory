//go:build integration

package search

import (
	"aifactory.local/storage/internal/archive"
	"context"
	"fmt"
	"os"
	"strings"
	"testing"
	"time"
)

func realStore(t *testing.T) *Store {
	t.Helper()
	dsn := os.Getenv("PG_DSN")
	if dsn == "" {
		t.Skip("PG_DSN unavailable")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	s, e := Open(ctx, dsn)
	if e != nil {
		t.Fatal(e)
	}
	t.Cleanup(s.Close)
	return s
}
func TestRealIndexSourceHashRebuildAndBoundedPagination(t *testing.T) {
	s := realStore(t)
	project := fmt.Sprintf("search_%d", time.Now().UnixNano())
	defer s.Purge(project)
	r := archive.Record{Project: project, SourceInstance: "synthetic", SessionID: "s", MessageID: "m", Text: "English \u0399\u0308\u0396\u0391 CAF\u00c9", ConsentEpoch: 1}
	if e := s.Put(r); e != nil {
		t.Fatal(e)
	}
	if ok, e := s.Matches(r); e != nil || !ok {
		t.Fatal(ok, e)
	}
	refs, _, e := s.Window(project, "\u03ca\u03b6\u03b1 cafe\u0301", "")
	if e != nil || len(refs) != 1 {
		t.Fatal(refs, e)
	}
	refs, _, e = s.Window(project, "Eng", "")
	if e != nil || len(refs) != 0 {
		t.Fatal("tokenized search acted as substring", refs, e)
	}
	changed := r
	changed.Text = "different"
	if ok, e := s.Matches(changed); e != nil || ok {
		t.Fatal("stale source hash certified", ok, e)
	}
	if e = s.Purge(project); e != nil {
		t.Fatal(e)
	}
	if ok, e := s.Matches(r); e != nil || ok {
		t.Fatal(ok, e)
	}
	if e = s.Put(r); e != nil {
		t.Fatal(e)
	}
	refs, _, e = s.Window(project, "\u03ca\u03b6\u03b1 cafe\u0301", "")
	if e != nil || len(refs) != 1 || refs[0].PayloadHash != RecordHash(r) {
		t.Fatal("rebuild differs", refs, e)
	}
	for n := 0; n < MaxWindow+7; n++ {
		v := r
		v.MessageID = fmt.Sprint(n)
		if e = s.Put(v); e != nil {
			t.Fatal(e)
		}
	}
	seen := map[string]bool{}
	after := ""
	for pages := 0; pages < 5; pages++ {
		rows, next, e := s.Window(project, "", after)
		if e != nil {
			t.Fatal(e)
		}
		if len(rows) > MaxWindow {
			t.Fatal("unbounded")
		}
		for _, ref := range rows {
			if seen[ref.Identity] {
				t.Fatal("duplicate pagination")
			}
			seen[ref.Identity] = true
		}
		if next == "" {
			break
		}
		after = next
	}
	if len(seen) != MaxWindow+8 {
		t.Fatal("missing page", len(seen))
	}
	rows, _, e := s.Window(project+"-foreign", "", "")
	if e != nil || len(rows) != 0 {
		t.Fatal("cross-project", rows, e)
	}
}
func TestRealIndexRefusesUnknownSchema(t *testing.T) {
	s := realStore(t)
	_, e := s.pool.Exec(context.Background(), `UPDATE derived_index_version SET version=999 WHERE singleton=true`)
	if e != nil {
		t.Fatal(e)
	}
	defer s.pool.Exec(context.Background(), `UPDATE derived_index_version SET version=1 WHERE singleton=true`)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	other, e := Open(ctx, os.Getenv("PG_DSN"))
	if e == nil {
		other.Close()
		t.Fatal("unknown schema accepted")
	}
}

func TestRealIndexMissingVersionWitnessRefuses(t *testing.T) {
	s := realStore(t)
	_, e := s.pool.Exec(context.Background(), `DELETE FROM derived_index_version`)
	if e != nil {
		t.Fatal(e)
	}
	defer s.pool.Exec(context.Background(), `INSERT INTO derived_index_version VALUES(true,1)`)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	other, e := Open(ctx, os.Getenv("PG_DSN"))
	if e == nil {
		other.Close()
		t.Fatal("missing witness silently repaired")
	}
}

func TestPathParts(t *testing.T) {
	s := realStore(t)
	var locale string
	if err := s.pool.QueryRow(context.Background(), "select datlocprovider::text, datcollate, datctype from pg_database where datname=current_database()").Scan(new(string), &locale, new(string)); err != nil {
		t.Fatal(err)
	}
	t.Log("database collation", locale)
	sixteen := "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen"
	long := strings.Repeat("z", 2047)
	for i, tc := range []struct {
		query, doc string
		want       bool
	}{
		{"archive-backups", "~/project-data/archive-backups", true},
		{"local/ops", "repo/local/ops/x.md", true},
		{"local/ops", "local.ops", false},
		{"back", "/a/backups", false},
		{"/local/ops", "repo/local/ops/x.md", true},
		{"archive_search", "tools/archive_search.py", true},
		{"archive_search.py", "x/tools/archive_search.py", true},
		{"звіти", "/дані/звіти/рік.md", true},
		{"звіт", "/дані/звіти/рік.md", false},
		{"foo bar", "/x/foo/y /z/bar/w", true},
		{"foo bar", "/x/foo/y", false},
		{"foo/bar", "/x/foo /bar/w", false},
		{"...", "a/b.c", false},
		{"users", "c:\\users\\foo\\bar.txt", true},
		{"example.com", "https://example.com/a-b/readme.md", true},
		{"a-b", "https://example.com/a-b/readme.md", true},
		{"2026-12-31", "local/ops/2026-12-31-first-live-backup.md", true},
		{"1.2", "/dir/1/2", false},
		{"-42", "x 42 y", false},
		{"first-live-backup", "local/ops/2026-12-31-first-live-backup.md", true},
		// PostgreSQL splits this mixed path into /x/caf, é and /file after folding.
		{"cafe\u0301", "/x/CAFÉ/file", false},
		{"краи\u0306", "/x/КРАЙ/file", true},
		{"STRASSE", "/x/Straße/y", true},
		{"ops", "/x//ops//y", true},
		{"example", "dev@example.org", true},
		{"1.2", "/dir/1.2/file", true},
		{"ops", "/x/ops" + long, false},
		{long, long, false},
		{long + " ops", "/x/ops/y", true},
		{long[:2046], long[:2046], true},
		{"ops exact", "exact /x/ops/y", true},
		{sixteen, "/x/one/y " + sixteen[4:], true},
		{sixteen + " extra", "/x/one/y " + sixteen[4:] + " extra", false},
		{sixteen + " extra", sixteen + " extra", true},
		{"", "...", true},
	} {
		r := archive.Record{Project: fmt.Sprintf("parts_%d_%d", time.Now().UnixNano(), i), SessionID: "s", MessageID: "m", Text: tc.doc}
		defer s.Purge(r.Project)
		if err := s.Put(r); err != nil {
			t.Fatal(err)
		}
		refs, next, err := s.Window(r.Project, tc.query, "")
		if err != nil || next != "" || (len(refs) == 1) != tc.want {
			t.Errorf("case %d %.40q: hits=%d next=%q err=%v", i, tc.query, len(refs), next, err)
		}
	}
}
