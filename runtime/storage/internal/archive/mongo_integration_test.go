//go:build integration

// Integration tests for the real MongoDB archive backend. They run ONLY with
// `-tags integration` against a real MongoDB reachable via MONGO_URI (skipped otherwise),
// never against the hermetic fake. Each test uses a throwaway database dropped on cleanup.
package archive

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/url"
	"os"
	"sync"
	"testing"
	"time"
)

func newMongoStore(t *testing.T) *MongoStore {
	t.Helper()
	uri := os.Getenv("MONGO_URI")
	if uri == "" {
		t.Skip("MONGO_URI not set; skipping real-MongoDB integration test")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	db := fmt.Sprintf("itest_%d", time.Now().UnixNano())
	s, err := OpenMongo(ctx, uri, db, "archive")
	if err != nil {
		t.Fatalf("OpenMongo: %v", err)
	}
	t.Cleanup(func() {
		dctx, dcancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer dcancel()
		_ = s.client.Database(db).Drop(dctx)
		_ = s.Close()
	})
	return s
}

func rec(project, session, message, text string) Record {
	return Record{Project: project, SessionID: session, MessageID: message, Seq: 1,
		Type: TypeMessage, Role: "user", Text: text}
}

// Composite-ID collision absence: tuples that a delimiter-joined key would collide
// ("a|b","c" vs "a","b|c") must be stored as DISTINCT records.
func TestMongoCompositeIDNoCollision(t *testing.T) {
	s := newMongoStore(t)
	r1 := rec("a|b", "c", "m", "first")
	r2 := rec("a", "b|c", "m", "second")
	if err := s.Put(r1); err != nil {
		t.Fatalf("put r1: %v", err)
	}
	if err := s.Put(r2); err != nil {
		t.Fatalf("put r2: %v", err)
	}
	if got := mustFetch(t, s, "a|b"); len(got) != 1 || got[0].Text != "first" {
		t.Fatalf("project \"a|b\" must hold exactly r1, got %+v", got)
	}
	if got := mustFetch(t, s, "a"); len(got) != 1 || got[0].Text != "second" {
		t.Fatalf("project \"a\" must hold exactly r2, got %+v", got)
	}
}

// Replay with identical content is idempotent; the same identity with a DIFFERENT payload
// is a surfaced conflict (ErrIDConflict), never a silent drop or overwrite.
func TestMongoReplayIdempotentAndConflict(t *testing.T) {
	s := newMongoStore(t)
	r := rec("p", "s", "m", "foo")
	if err := s.Put(r); err != nil {
		t.Fatalf("put: %v", err)
	}
	if err := s.Put(r); err != nil {
		t.Fatalf("identical replay must be idempotent, got %v", err)
	}
	if got := mustFetch(t, s, "p"); len(got) != 1 {
		t.Fatalf("idempotent replay must keep exactly 1 record, got %d", len(got))
	}
	conflict := rec("p", "s", "m", "bar") // same identity, different payload
	if err := s.Put(conflict); !errors.Is(err, ErrIDConflict) {
		t.Fatalf("different payload under same identity must be ErrIDConflict, got %v", err)
	}
	if got := mustFetch(t, s, "p"); len(got) != 1 || got[0].Text != "foo" {
		t.Fatalf("conflicting payload must NOT overwrite; expected foo, got %+v", got)
	}
}

// Fail-closed: a backend error does not fall back to a fake; it surfaces and flips
// Available() to false. Opening against a dead address must error (no fabricated healthy).
func TestMongoFailClosedNoFake(t *testing.T) {
	s := newMongoStore(t)
	if !s.Available() {
		t.Fatalf("freshly opened store must be available")
	}
	_ = s.Close() // sever the connection
	if err := s.Put(rec("p", "s", "m2", "x")); err == nil {
		t.Fatalf("Put against a severed backend must error, not silently succeed")
	}
	if s.Available() {
		t.Fatalf("Available() must be false after a backend failure (no fabricated healthy)")
	}

	ctx, cancel := context.WithTimeout(context.Background(), 4*time.Second)
	defer cancel()
	if _, err := OpenMongo(ctx, "mongodb://127.0.0.1:1/", "x", "y"); err == nil {
		t.Fatalf("OpenMongo against a dead address must fail, not start as healthy")
	}
}

// mustFetch is a test convenience: Fetch and fail on a read error (production uses Fetch's
// error directly; the old swallowing All is gone - R6).
func mustFetch(t *testing.T, s Store, project string) []Record {
	t.Helper()
	r, err := s.Fetch(project)
	if err != nil {
		t.Fatalf("Fetch(%q): %v", project, err)
	}
	return r
}

func TestMongoWindowUnicodeOriginalProvenance(t *testing.T) {
	s := newMongoStore(t)
	original := "English \u0399\u0308\u0396\u0391 Cafe\u0301"
	r := rec("normalization", "s", "m", original)
	r.SourceInstance = "synthetic-source"
	if e := s.Put(r); e != nil {
		t.Fatal(e)
	}
	window, e := s.Scan(r.Project, nil)
	if e != nil {
		t.Fatal(e)
	}
	hits := Query(window.Records, "\u03ca\u03b6\u03b1 caf\u00e9", "")
	if len(hits) != 1 || hits[0].Text != original || hits[0].SourceInstance != r.SourceInstance || hits[0].MessageID != r.MessageID {
		t.Fatalf("normalization lost original/provenance: %+v", hits)
	}
	stored, found, e := s.Lookup(r)
	if e != nil || !found || stored != r {
		t.Fatalf("comparison altered stored bytes: found=%v err=%v", found, e)
	}
}

// tcpProxy forwards connections to target and can drop every live one, as a network failure or a
// load balancer switching backends would.
type tcpProxy struct {
	ln    net.Listener
	mu    sync.Mutex
	conns []net.Conn
}

func startProxy(t *testing.T, target string) *tcpProxy {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	p := &tcpProxy{ln: ln}
	t.Cleanup(func() { ln.Close(); p.dropAll() })
	go func() {
		for {
			client, err := ln.Accept()
			if err != nil {
				return
			}
			server, err := net.Dial("tcp", target)
			if err != nil {
				client.Close()
				continue
			}
			p.mu.Lock()
			p.conns = append(p.conns, client, server)
			p.mu.Unlock()
			go func() { io.Copy(server, client); server.Close() }()
			go func() { io.Copy(client, server); client.Close() }()
		}
	}()
	return p
}

func (p *tcpProxy) dropAll() {
	p.mu.Lock()
	defer p.mu.Unlock()
	for _, c := range p.conns {
		c.Close()
	}
	p.conns = nil
}

// T44 review round 5, R5-1: an offline maintenance client uses one application connection. Once it is
// lost, no later operation reconnects (a reconnect could reach another deployment behind the same
// address), and nothing is written. A pooled client, by contrast, reconnects and writes.
func TestSingleConnectionClientRefusesReconnect(t *testing.T) {
	uri := os.Getenv("MONGO_URI")
	if uri == "" {
		t.Skip("MONGO_URI not set; skipping real-MongoDB integration test")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	u, err := url.Parse(uri)
	if err != nil {
		t.Fatal(err)
	}
	proxy := startProxy(t, u.Host)
	u.Host = proxy.ln.Addr().String()
	q := u.Query()
	q.Set("directConnection", "true")
	u.RawQuery = q.Encode()
	db := fmt.Sprintf("itest_single_%d", time.Now().UnixNano())
	direct, err := OpenMongoForBudget(ctx, uri, db, "archive")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		_ = direct.client.Database(db).Drop(context.Background())
		_ = direct.Close()
	})
	const n1, n2, n3 = "00000000000000000000000000000001", "00000000000000000000000000000002", "00000000000000000000000000000003"
	single, err := OpenMongoSingle(ctx, u.String(), db, "archive")
	if err != nil {
		t.Fatal(err)
	}
	defer single.Close()
	if err = single.Claim(n1, "op"); err != nil {
		t.Fatal("claim over the one connection", err)
	}
	proxy.dropAll()
	_ = single.Claim(n2, "op") // fails on the dropped connection
	time.Sleep(time.Second)
	if err = single.Claim(n3, "op"); err == nil {
		t.Fatal("a single-connection client reconnected and wrote")
	}
	if _, err = single.ProjectEmpty("p"); err == nil {
		t.Fatal("a single-connection client reconnected and read")
	}
	for _, n := range []string{n2, n3} {
		if found, err := direct.Claimed(n, "op"); err != nil || found {
			t.Fatal("a claim was written after the connection was lost", n, found, err)
		}
	}
	if found, err := direct.Claimed(n1, "op"); err != nil || !found {
		t.Fatal("the claim written before the loss is missing", found, err)
	}
	// The fixture really forces a reconnect: a pooled client recovers and writes.
	pooled, err := OpenMongoForBudget(ctx, u.String(), db, "archive")
	if err != nil {
		t.Fatal(err)
	}
	defer pooled.Close()
	if err = pooled.Claim("00000000000000000000000000000004", "op"); err != nil {
		t.Fatal(err)
	}
	proxy.dropAll()
	var lastErr error
	for i := 0; i < 5; i++ {
		if lastErr = pooled.Claim(fmt.Sprintf("1000000000000000000000000000000%d", i), "op"); lastErr == nil {
			break
		}
		time.Sleep(time.Second)
	}
	if lastErr != nil {
		t.Fatal("the pooled client did not reconnect; the fixture does not force a reconnect", lastErr)
	}
}
