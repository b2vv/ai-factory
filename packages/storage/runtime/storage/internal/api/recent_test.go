package api

import (
	"aifactory.local/storage/internal/search"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestRecentCursorMaximumAcceptedBindings(t *testing.T) {
	s := &Server{opSec: "synthetic-only"}
	for _, value := range []string{strings.Repeat("x", 4096), strings.Repeat("\x00", 4096)} {
		c := pageCursor{Project: value, Query: value, Provider: value, Time: &timeCursor{Field: "captured_at", Checkpoint: search.Checkpoint{Project: value, SourceGeneration: "g", ProjectionGeneration: "r", PolicyRevision: "1", Ordinal: 105, Complete: true}, Upper: 105, After: &search.TimePosition{Time: "2026-01-01T00:00:00.000000000Z", Key: strings.Repeat("a", 64)}}}
		token, err := s.encodeCursor(c)
		if err != nil {
			t.Fatal(err)
		}
		if len(token) > 8192 {
			t.Fatalf("accepted fields create unusable cursor: %d", len(token))
		}
		got, err := s.decodeCursor(token)
		if err != nil || got.Time == nil || got.Time.Upper != 105 {
			t.Fatal(got, err)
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
