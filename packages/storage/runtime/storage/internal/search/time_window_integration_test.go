//go:build integration

package search

import (
	"aifactory.local/storage/internal/archive"
	"context"
	"fmt"
	"reflect"
	"sort"
	"testing"
	"time"
)

func TestTimeWindowBoundsCandidatesAndExcludesLateCommit(t *testing.T) {
	s := metadataStore(t)
	c := Checkpoint{Project: "p", SourceGeneration: "s", ProjectionGeneration: "g", PolicyRevision: "0"}
	if err := s.BeginRebuild(c, ""); err != nil {
		t.Fatal(err)
	}
	event := time.Date(2026, 11, 5, 12, 0, 0, 123456789, time.UTC)
	for n := 1; n <= 103; n++ {
		captured := event.Add(time.Duration(n) * time.Second)
		e := archive.Envelope{Version: 2, Record: archive.Record{Project: "p", SessionID: "s", MessageID: fmt.Sprint(n), Text: "needle Stra\u00dfe"}, Metadata: archive.Metadata{Generation: "s", Ordinal: int64(n), CapturedAt: &captured, SourceEventTime: &event}}
		if n == 1 {
			e.Metadata.SourceEventTime = nil
		}
		if err := s.PutEnvelope(e, c); err != nil {
			t.Fatal(err)
		}
		c.Ordinal = int64(n)
	}
	if err := s.CompleteCheckpoint(c, 103); err != nil {
		t.Fatal(err)
	}
	c.Complete = true
	first, err := s.TimeWindow(c, "source_event_time", &event, nil, 103, "missing")
	if err != nil || len(first.References) != 0 || first.Next == nil {
		t.Fatal("empty raw page lost continuation", first, err)
	}
	first, err = s.TimeWindow(c, "source_event_time", &event, nil, 103, "STRASSE")
	if err != nil || len(first.References) != 100 || first.Next == nil {
		t.Fatal(len(first.References), first.Next, err)
	}
	for n, ref := range first.References {
		if n == 0 {
			if ref.Before != nil {
				t.Fatal("first reference invented previous position")
			}
			continue
		}
		previous := first.References[n-1]
		want := TimePosition{Time: previous.Time, Key: hash(previous.Identity)}
		if ref.Before == nil || *ref.Before != want {
			t.Fatal("reference lost exact preceding candidate", n, ref.Before, want)
		}
	}
	late := archive.Envelope{Version: 2, Record: archive.Record{Project: "p", SessionID: "s", MessageID: "late", Text: "needle Stra\u00dfe"}, Metadata: archive.Metadata{Generation: "s", Ordinal: 104, CapturedAt: &event, SourceEventTime: &event}}
	if err := s.PutEnvelope(late, c); err != nil {
		t.Fatal(err)
	}
	second, err := s.TimeWindow(c, "source_event_time", &event, first.Next, 103, "STRASSE")
	if err != nil || len(second.References) != 2 || second.Next != nil {
		t.Fatal(second, err)
	}
	if !reflect.DeepEqual(second.References[0].Before, first.Next) {
		t.Fatal("continued page lost incoming position")
	}
	seen := map[string]bool{}
	for _, r := range append(first.References, second.References...) {
		if seen[r.Identity] || r.Ordinal > 103 {
			t.Fatal("duplicate/late result", r)
		}
		seen[r.Identity] = true
	}
	captured, err := s.TimeWindow(c, "captured_at", nil, nil, 103, "")
	if err != nil || len(captured.References) != 100 || captured.Next == nil || captured.References[0].Ordinal != 103 {
		t.Fatal("captured order", captured, err)
	}
	later := event.Add(time.Nanosecond)
	none, err := s.TimeWindow(c, "source_event_time", &later, nil, 103, "")
	if err != nil || len(none.References) != 0 || none.Next != nil {
		t.Fatal("since nanosecond precision", none, err)
	}
	next := c
	next.ProjectionGeneration = "replacement"
	next.Ordinal = 0
	next.Complete = false
	if err := s.BeginRebuild(next, c.ProjectionGeneration); err != nil {
		t.Fatal(err)
	}
	if _, err := s.TimeWindow(c, "source_event_time", nil, first.Next, 103, ""); err == nil {
		t.Fatal("old generation cursor accepted")
	}
}

func TestPathWindowBudgets(t *testing.T) {
	s := metadataStore(t)
	c := Checkpoint{Project: "p", SourceGeneration: "s", ProjectionGeneration: "g", PolicyRevision: "0"}
	if err := s.BeginRebuild(c, ""); err != nil {
		t.Fatal(err)
	}
	now := time.Date(2026, 12, 31, 0, 0, 0, 0, time.UTC)
	var keys []string
	for i := 1; i <= 12; i++ {
		r := archive.Record{Project: "p", SessionID: "s", MessageID: fmt.Sprint(i), Text: "marker"}
		e := archive.Envelope{Version: 2, Record: r, Metadata: archive.Metadata{Generation: "s", Ordinal: int64(i), CapturedAt: &now, SourceEventTime: &now}}
		if err := s.PutEnvelope(e, c); err != nil {
			t.Fatal(err)
		}
		c.Ordinal = int64(i)
		keys = append(keys, hash(archive.IdentityKey(r)))
	}
	sort.Strings(keys)
	if err := s.CompleteCheckpoint(c, c.Ordinal); err != nil {
		t.Fatal(err)
	}
	c.Complete = true
	// Build one vector per scenario and copy it to all tied rows.
	for _, tc := range []struct {
		name, vector string
		page, words  int
	}{
		// Omit positions so the word limit fires before the byte limit.
		{"words", "array_to_tsvector(array_agg('f'||to_hex(i)))", 10, 30000},
		// Distinct blocks prevent TOAST compression from hiding the byte cut.
		{"long", `to_tsvector('simple',string_agg('f'||(
    SELECT string_agg(md5((i*100+j)::text),'') FROM generate_series(1,50) j),' '))`, 3, 500},
	} {
		t.Run(tc.name, func(t *testing.T) {
			_, err := s.pool.Exec(context.Background(), "WITH v AS MATERIALIZED (SELECT "+tc.vector+" terms FROM generate_series(1,$1::int) i) UPDATE archive_index SET terms=v.terms FROM v", tc.words)
			if err != nil {
				t.Fatal(err)
			}
			var count, size int
			if err := s.pool.QueryRow(context.Background(), "select length(terms),pg_column_size(terms) from archive_index limit 1").Scan(&count, &size); err != nil || count != tc.words {
				t.Fatal(count, size, err)
			}
			t.Log("terms and bytes", count, size)
			for _, q := range []string{"f", "missing", "f1"} {
				started := time.Now()
				results := make(chan error, 4)
				for i := 0; i < 4; i++ {
					go func(recent bool) {
						var next string
						var hits int
						var err error
						if recent {
							var w TimeWindowResult
							w, err = s.TimeWindow(c, "captured_at", nil, nil, c.Ordinal, q)
							if w.Next != nil {
								next = w.Next.Key
							}
							hits = len(w.References)
						} else {
							var refs []Reference
							refs, next, err = s.Window("p", q, "")
							hits = len(refs)
						}
						want := 0
						if q == "f1" && tc.name == "words" {
							want = tc.page
						}
						if err == nil && (next != keys[tc.page-1] || hits != want) {
							err = fmt.Errorf("hits=%d next=%q", hits, next)
						}
						results <- err
					}(i%2 == 0)
				}
				for range 4 {
					if err := <-results; err != nil {
						t.Error(q, err)
					}
				}
				t.Log("four concurrent searches", q, time.Since(started))
			}
			var after string
			var pos *TimePosition
			for i := 0; i < len(keys); i += tc.page {
				end := min(i+tc.page, len(keys))
				refs, next, err := s.Window("p", "", after)
				if err != nil || len(refs) != end-i {
					t.Fatal(i, len(refs), err)
				}
				w, err := s.TimeWindow(c, "source_event_time", nil, pos, c.Ordinal, "")
				if err != nil || len(w.References) != end-i {
					t.Fatal(i, len(w.References), err)
				}
				for j, ref := range refs {
					timed := w.References[j]
					if ref.Key != keys[i+j] || hash(timed.Identity) != ref.Key || !reflect.DeepEqual(timed.Before, pos) {
						t.Fatal("order or predecessor", i, j, timed)
					}
					pos = &TimePosition{Key: ref.Key, Time: TimestampKey(now)}
				}
				if end == len(keys) {
					if next != "" || w.Next != nil {
						t.Fatal("extra page at exact end")
					}
				} else if next != pos.Key || !reflect.DeepEqual(w.Next, pos) {
					t.Fatal("wrong continuation", next, w.Next, pos)
				}
				after = next
			}
		})
	}
	// A single vector can exceed the word budget. Three printable bytes
	// per distinct term keep its lexeme data below PostgreSQL's 1 MiB limit.
	_, err := s.pool.Exec(context.Background(), `UPDATE archive_index SET terms=(
 SELECT array_to_tsvector(array_agg(chr(33+i/6400)||chr(33+i/80%80)||chr(33+i%80)))
 FROM generate_series(0,300000) i) WHERE key_hash=$1`, keys[0])
	if err != nil {
		t.Fatal(err)
	}
	refs, next, err := s.Window("p", "", "")
	if err != nil || len(refs) != 1 || next != keys[0] || refs[0].Key != next {
		t.Fatal("oversized row", len(refs), next, err)
	}
	w, err := s.TimeWindow(c, "captured_at", nil, nil, c.Ordinal, "")
	if err != nil || len(w.References) != 1 || w.Next == nil || w.Next.Key != keys[0] || hash(w.References[0].Identity) != keys[0] {
		t.Fatal("oversized timed row", w.Next, err)
	}
	s.timeout = time.Nanosecond
	if refs, next, err := s.Window("p", "f", keys[0]); err == nil || next != "" || len(refs) != 0 {
		t.Fatal("ordinary timeout advanced")
	}
	if w, err := s.TimeWindow(c, "captured_at", nil, &TimePosition{Time: TimestampKey(now), Key: keys[0]}, c.Ordinal, "f"); err == nil || w.Next != nil || len(w.References) != 0 {
		t.Fatal("recent timeout advanced")
	}
}
