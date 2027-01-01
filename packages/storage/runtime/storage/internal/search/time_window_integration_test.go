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

func TestConversationTimeMixedPages(t *testing.T) {
	s := metadataStore(t)
	c := Checkpoint{Project: "p", SourceGeneration: "s", ProjectionGeneration: "g", PolicyRevision: "0"}
	if err := s.BeginRebuild(c, ""); err != nil {
		t.Fatal(err)
	}
	event := time.Date(2026, 11, 5, 12, 0, 0, 123456789, time.UTC)
	old := event.Add(-time.Nanosecond)
	newer := event.Add(time.Hour)
	var tied []string
	put := func(source, capture *time.Time) {
		t.Helper()
		n := c.Ordinal + 1
		r := archive.Record{Project: "p", SessionID: "s", MessageID: fmt.Sprint(n), Text: "needle"}
		e := archive.Envelope{Version: 2, Record: r, Metadata: archive.Metadata{Generation: "s", Ordinal: n, Legacy: capture == nil, CapturedAt: capture, SourceEventTime: source}}
		if err := s.PutEnvelope(e, c); err != nil {
			t.Fatal(err)
		}
		c.Ordinal = n
		c.Complete = false
		if source == &event || (source == nil && capture == &event) {
			tied = append(tied, hash(archive.IdentityKey(r)))
		}
	}
	for range 102 {
		put(&event, &newer)
		put(nil, &event)
	}
	sort.Strings(tied)
	put(&old, &newer)
	put(nil, &old)
	put(nil, nil)
	upper := c.Ordinal
	if err := s.CompleteCheckpoint(c, upper); err != nil {
		t.Fatal(err)
	}
	c.Complete = true
	var after *TimePosition
	for start := 0; start < len(tied); start += MaxWindow {
		end := min(start+MaxWindow, len(tied))
		page, err := s.TimeWindow(c, "conversation_time", &event, after, upper, "needle")
		if err != nil || len(page.References) != end-start {
			t.Fatal(start, len(page.References), err)
		}
		for j, ref := range page.References {
			if ref.Time != TimestampKey(event) || hash(ref.Identity) != tied[start+j] || !reflect.DeepEqual(ref.Before, after) {
				t.Fatal("wrong time, tie order or predecessor", start+j, ref)
			}
			after = &TimePosition{Time: ref.Time, Key: tied[start+j]}
		}
		if end == len(tied) {
			if page.Next != nil {
				t.Fatal("extra page", page.Next)
			}
		} else if !reflect.DeepEqual(page.Next, after) {
			t.Fatal("lost position", page.Next, after)
		}
	}
	// Both new rows would sort after the cursor on a live traversal.
	put(&old, &newer)
	put(nil, &old)
	tail, err := s.TimeWindow(c, "conversation_time", nil, after, upper, "")
	if err != nil || len(tail.References) != 2 || tail.Next != nil {
		t.Fatal("undated, duplicate or late rows", tail, err)
	}
	if tail.References[0].Ordinal == tail.References[1].Ordinal {
		t.Fatal("repeated tail row")
	}
	for _, ref := range tail.References {
		if ref.Time != TimestampKey(old) || (ref.Ordinal != upper-2 && ref.Ordinal != upper-1) {
			t.Fatal("intake time replaced event or late commit leaked", ref)
		}
	}
}

func TestConversationTimeSingleBranchLookahead(t *testing.T) {
	event := time.Date(2026, 11, 5, 12, 0, 0, 0, time.UTC)
	for _, tc := range []struct {
		name   string
		source *time.Time
	}{
		{"capture only", nil},
		{"source only", &event},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := metadataStore(t)
			c := Checkpoint{Project: "p", SourceGeneration: "s", ProjectionGeneration: "g", PolicyRevision: "0"}
			if err := s.BeginRebuild(c, ""); err != nil {
				t.Fatal(err)
			}
			// The active branch must supply the extra row that signals another page.
			for n := int64(1); n <= MaxWindow+1; n++ {
				e := archive.Envelope{
					Version:  2,
					Record:   archive.Record{Project: "p", SessionID: "s", MessageID: fmt.Sprint(n), Text: "needle"},
					Metadata: archive.Metadata{Generation: "s", Ordinal: n, CapturedAt: &event, SourceEventTime: tc.source},
				}
				if err := s.PutEnvelope(e, c); err != nil {
					t.Fatal(err)
				}
				c.Ordinal = n
			}
			if err := s.CompleteCheckpoint(c, c.Ordinal); err != nil {
				t.Fatal(err)
			}
			c.Complete = true
			first, err := s.TimeWindow(c, "conversation_time", nil, nil, c.Ordinal, "")
			if err != nil || len(first.References) != MaxWindow || first.Next == nil {
				t.Fatal("expected full page with continuation", len(first.References), first.Next, err)
			}
			last, err := s.TimeWindow(c, "conversation_time", nil, first.Next, c.Ordinal, "")
			if err != nil || len(last.References) != 1 || last.Next != nil {
				t.Fatal("expected one remaining row", last, err)
			}
			if hash(last.References[0].Identity) <= first.Next.Key {
				t.Fatal("last row did not advance past the cursor")
			}
		})
	}
}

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
