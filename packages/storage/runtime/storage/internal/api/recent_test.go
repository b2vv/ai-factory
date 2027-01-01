package api

import (
	"aifactory.local/storage/internal/archive"
	"aifactory.local/storage/internal/search"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestRecentConversationStamp(t *testing.T) {
	event := time.Unix(1, 0)
	capture := time.Unix(2, 0)
	m := archive.Metadata{CapturedAt: &capture, SourceEventTime: &event}
	if recentStamp(m, "conversation_time") != &event || recentStamp(m, "captured_at") != &capture {
		t.Fatal("late arrival lost its event time or intake time")
	}
	m.SourceEventTime = nil
	if recentStamp(m, "conversation_time") != &capture || recentStamp(m, "source_event_time") != nil {
		t.Fatal("fallback must apply only in conversation order")
	}
	if recentStamp(archive.Metadata{}, "conversation_time") != nil {
		t.Fatal("invented time for a legacy record")
	}
}

func TestRecentCursorMaximumAcceptedBindings(t *testing.T) {
	s := &Server{opSec: "synthetic-only"}
	for _, value := range []string{strings.Repeat("x", 4096), strings.Repeat("\x00", 4096)} {
		c := pageCursor{Project: value, Query: value, Provider: value, Time: &timeCursor{Field: "conversation_time", Checkpoint: search.Checkpoint{Project: value, SourceGeneration: "g", ProjectionGeneration: "r", PolicyRevision: "1", Ordinal: 105, Complete: true}, Upper: 105, After: &search.TimePosition{Time: "2026-01-01T00:00:00.000000000Z", Key: strings.Repeat("a", 64)}}}
		token, err := s.encodeCursor(c)
		if err != nil {
			t.Fatal(err)
		}
		if len(token) > 8192 {
			t.Fatalf("accepted fields create unusable cursor: %d", len(token))
		}
		got, err := s.decodeCursor(token)
		if err != nil || !got.matchesRecent(value, value, value, "conversation_time", "") || got.Time.Upper != 105 {
			t.Fatal(got, err)
		}
		if got.matchesRecent(value, value, value, "captured_at", "") || got.matchesRecent(value, value, value, "source_event_time", "") {
			t.Fatal("cursor accepted another time field")
		}
		if got.matchesRecent(value, "different", value, "conversation_time", "") {
			t.Fatal("cursor accepted another query")
		}
		if got.matchesRecent(value, value, value, "conversation_time", "2026-01-01T00:00:00Z") {
			t.Fatal("cursor accepted another since bound")
		}
	}
}

func TestIndexCursorEscapedQuery(t *testing.T) {
	s := &Server{opSec: "test"}
	q := strings.Repeat("\\", 4095) + "x"
	key := strings.Repeat("a", 64)
	token, err := s.nextIndexCursor("p", q, "derived-archive", key)
	if err != nil || len(token) > 8192 {
		t.Fatal(len(token), err)
	}
	r := httptest.NewRequest("GET", "/?cursor="+token, nil)
	if got, err := s.indexContinuation(r, "p", q, "derived-archive"); err != nil || got != key {
		t.Fatal(got, err)
	}
	if _, err := s.indexContinuation(r, "p", "different", "derived-archive"); err == nil {
		t.Fatal("cursor accepted another query")
	}
}
