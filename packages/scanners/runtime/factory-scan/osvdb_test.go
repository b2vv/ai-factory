package main

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/md5"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"strings"
	counters "sync/atomic"
	"syscall"
	"testing"
	"time"
)

func serveOSV(t *testing.T, handler http.HandlerFunc) {
	t.Helper()
	old, trust := sources, osvTLS
	server := httptest.NewTLSServer(handler)
	t.Cleanup(func() { server.Close(); sources, osvTLS = old, trust })
	pool := x509.NewCertPool()
	pool.AddCert(server.Certificate())
	osvTLS = &tls.Config{RootCAs: pool}
	sources = map[string]string{}
	for e := range old {
		sources[e] = server.URL + "/" + e + "/all.zip"
	}
}

func archive(name, body string) []byte {
	var b bytes.Buffer
	w := zip.NewWriter(&b)
	for _, part := range [][2]string{{name, body}, {"tail", "second member"}} {
		f, err := w.CreateHeader(&zip.FileHeader{Name: part[0], Method: zip.Store})
		must(err)
		_, err = f.Write([]byte(part[1]))
		must(err)
	}
	must(w.Close())
	return b.Bytes()
}

func respond(w http.ResponseWriter, b []byte, modified time.Time, mode string) {
	h := w.Header()
	h.Add("X-Goog-Hash", "crc32c=other")
	sum := md5.Sum(b)
	digest := "md5=" + base64.StdEncoding.EncodeToString(sum[:])
	if mode != "missing" {
		h.Add("X-Goog-Hash", digest)
	}
	switch mode {
	case "digest":
		h.Set("X-Goog-Hash", "md5=wrong")
	case "combined":
		h.Set("X-Goog-Hash", "crc32c=other, "+digest)
	case "partial":
		h.Set("Content-Length", fmt.Sprint(len(b)))
		w.WriteHeader(206)
	case "redirect":
		h.Set("Location", "/ok")
		w.WriteHeader(302)
		return
	case "short":
		h.Set("Content-Length", fmt.Sprint(len(b)+1))
	case "huge":
		h.Set("Content-Length", "1000000001")
	case "chunked":
		w.(http.Flusher).Flush()
	case "old":
		modified = time.Now().Add(-169 * time.Hour)
	case "future":
		modified = time.Now().Add(time.Hour)
	case "rollback":
		modified = time.Now().Add(-2 * time.Hour)
	}
	if mode != "undated" {
		h.Set("Last-Modified", modified.UTC().Format(http.TimeFormat))
	}
	w.Write(b)
}

func goodOSV(w http.ResponseWriter, req *http.Request) {
	respond(w, archive("a.json", `{"id":"TEST-1"}`), time.Now().Add(-time.Minute), "")
}

func TestArchivePolicy(t *testing.T) {
	f := newLab(t)
	var requests counters.Int32
	valid := archive("a.json", `{"id":"TEST-1"}`)
	serveOSV(t, func(w http.ResponseWriter, req *http.Request) {
		requests.Add(1)
		if req.Method != "GET" || req.TLS == nil || req.Header.Get("Cookie") != "" || strings.Contains(req.Header.Get("User-Agent"), "factory-scan") {
			t.Error(req.Header)
		}
		mode := strings.TrimPrefix(req.URL.Path, "/")
		b := bytes.Clone(valid)
		switch mode {
		case "html":
			b = []byte(strings.Repeat("html", 100))
		case "crc":
			b[bytes.Index(b, []byte("second member"))] ^= 1
		case "empty":
			b = archive("a.json", "{}")
		}
		respond(w, b, time.Now().Add(-time.Minute), mode)
	})
	r := sample()
	r.home = f.home
	path := f.home + "/osv/npm.json"
	for _, mode := range strings.Fields("redirect partial short chunked huge missing digest old future rollback undated html crc empty shrink space http untrusted ok combined") {
		t.Run(mode, func(t *testing.T) {
			p := seedOSV(f.home, "npm")
			if mode == "old" {
				p.LastModified = time.Now().Add(-10 * 24 * time.Hour)
				atomic(path, encode(p))
			}
			if mode == "ok" {
				p.Size = int64(len(valid) * 3 / 2)
				atomic(path, encode(p))
			}
			if mode == "shrink" {
				p.Size = int64(len(valid)*3/2 + 1)
				atomic(path, encode(p))
			}
			before := read(path)
			url := strings.TrimSuffix(sources["npm"], "/npm/all.zip")
			sources["npm"] = url + "/" + mode
			defer func() { sources["npm"] = url + "/npm/all.zip" }()
			want := int32(1)
			switch mode {
			case "space":
				old := freeSpace
				defer func() { freeSpace = old }()
				freeSpace = func(string) int64 { return 1499999999 }
				want = 0
			case "http":
				sources["npm"] = strings.Replace(url, "https:", "http:", 1)
				want = 0
			case "untrusted":
				old := osvTLS
				defer func() { osvTLS = old }()
				osvTLS = &tls.Config{RootCAs: x509.NewCertPool()}
				want = 0
			}
			requests.Store(0)
			reason := attempt(func() { r.refresh("npm", 1) }).reason
			if requests.Load() != want {
				t.Fatalf("requests %d: %s", requests.Load(), reason)
			}
			expected := map[string]string{"partial": "HTTP 206", "huge": "length", "chunked": "length", "short": "incomplete", "crc": "member", "space": "free", "redirect": "HTTP 302"}
			if mode == "old" || mode == "future" || mode == "rollback" || mode == "undated" {
				if reason != "invalid Last-Modified" {
					t.Fatal(mode, reason)
				}
			}
			if mode == "http" && !strings.Contains(reason, "address") {
				t.Fatal(mode, reason)
			}
			if !strings.Contains(reason, expected[mode]) {
				t.Fatal(mode, reason)
			}
			if mode == "ok" || mode == "combined" {
				if reason != "" || r.database("npm").SHA256 != hash(valid) {
					t.Fatal(mode, reason)
				}
			} else if reason == "" || !bytes.Equal(read(path), before) {
				t.Fatal("accepted", mode)
			}
			if string(read(f.home+"/osv/npm/"+p.SHA256+".zip")) != "archive" {
				t.Fatal("old file lost")
			}
		})
	}
}

func TestStoreRouting(t *testing.T) {
	f := newLab(t)
	var requests counters.Int32
	serveOSV(t, func(w http.ResponseWriter, req *http.Request) {
		requests.Add(1)
		if req.URL.Path == "/PyPI/all.zip" {
			w.WriteHeader(503)
			return
		}
		goodOSV(w, req)
	})
	if execute([]string{"update-db"}) != 3 || requests.Load() != 4 {
		t.Fatal("partial update")
	}
	if execute([]string{"update-db", "--if-needed"}) != 0 || requests.Load() != 4 {
		t.Fatal("warm install contacted the bucket")
	}
	must(os.Remove(f.home + "/osv/PyPI.json"))
	if execute([]string{"update-db", "--if-needed"}) != 3 || requests.Load() != 5 {
		t.Fatal("lazy update should only retry PyPI")
	}

	f.scan(t, 0)
	if requests.Load() != 5 {
		t.Fatal("warm request")
	}
	must(os.Remove(f.home + "/osv/npm.json"))
	f.scan(t, 0)
	if requests.Load() != 6 || strings.Count(string(read(f.home+"/events")), "update") != 1 {
		t.Fatal("unrelated update")
	}
	must(os.Remove(f.home + "/db/complete"))
	f.scan(t, 0)
	if requests.Load() != 6 {
		t.Fatal("Trivy refreshed OSV")
	}
	current := read(f.home + "/osv/npm.json")
	oldURL := sources["npm"]
	sources["npm"] = sources["PyPI"]
	if execute([]string{"update-db"}) != 3 || !bytes.Equal(read(f.home+"/osv/npm.json"), current) {
		t.Fatal("forced outage lost cache")
	}
	sources["npm"] = oldURL
	f.scan(t, 0)
	if requests.Load() != 10 {
		t.Fatal("unexpected retries")
	}
	write(f.repo+"/requirements.txt", []byte("jinja2==2.10\n"))
	f.commit(t)
	f.scan(t, 3)
	if requests.Load() != 11 {
		t.Fatal("missing PyPI request")
	}
}

func TestShortDownload(t *testing.T) {
	f := newLab(t)
	serveOSV(t, func(w http.ResponseWriter, req *http.Request) { <-req.Context().Done() })
	r := sample()
	r.home = f.home
	ctx, cancel := context.WithTimeout(r.ctx, time.Second)
	defer cancel()
	r.ctx = ctx
	if guard(func() { r.refresh("Go", 1) }) != 3 || ctx.Err() != nil {
		t.Fatal("no cleanup reserve")
	}
}

func TestCacheCrash(t *testing.T) {
	if phase := os.Getenv("OSV_CRASH_PHASE"); phase != "" && os.Getenv("SCAN_TEST_PROCESS") == "run" {
		home := os.Getenv("SCANNER_HOME")
		l := lock(context.Background(), home+"/db.lock", syscall.LOCK_EX)
		defer l.Close()
		d := home + "/osv/npm"
		b := archive("a.json", `{"id":"NEW"}`)
		p := pointer{hash(b), int64(len(b)), time.Now().Add(-time.Hour), time.Now()}
		write(d+"/"+p.SHA256+".zip", b)
		write(d+"/download-lost", nil)
		write(d+".json.tmp", encode(p))
		if phase == "after" {
			must(os.Rename(d+".json.tmp", d+".json"))
		}
		write(home+"/published", nil)
		time.Sleep(30 * time.Second)
		return
	}
	for _, phase := range []string{"before", "after"} {
		t.Run(phase, func(t *testing.T) {
			f := newLab(t)
			old := seedOSV(f.home, "npm")
			cmd := exec.Command(os.Args[0], "-test.run=^TestCacheCrash$")
			cmd.Env = append(os.Environ(), "SCAN_TEST_PROCESS=run", "OSV_CRASH_PHASE="+phase)
			must(cmd.Start())
			waitFor(t, func() bool { _, err := os.Stat(f.home + "/published"); return err == nil })
			must(cmd.Process.Kill())
			cmd.Wait()
			r := sample()
			r.home = f.home
			got := r.database("npm")
			if (old.SHA256 == got.SHA256) != (phase == "before") {
				t.Fatal(got)
			}
			serveOSV(t, goodOSV)
			l := lock(r.ctx, r.home+"/db.lock", syscall.LOCK_EX)
			defer l.Close()
			r.refresh("npm", 1)
			files, err := os.ReadDir(f.home + "/osv/npm")
			if err != nil || len(files) != 2 {
				t.Fatal(files, err)
			}
			for _, file := range files {
				if file.Name() != got.SHA256+".zip" && file.Name() != r.database("npm").SHA256+".zip" {
					t.Fatal(file.Name())
				}
			}
		})
	}
}

func TestConcurrentRefresh(t *testing.T) {
	f := newLab(t)
	f.scan(t, 0)
	must(os.Remove(f.home + "/osv/npm.json"))
	var calls counters.Int32
	serveOSV(t, func(w http.ResponseWriter, req *http.Request) {
		calls.Add(1)
		if l := lock(nil, f.home+"/db.lock", syscall.LOCK_SH); l != nil {
			l.Close()
			t.Error("download without exclusive lock")
		}
		goodOSV(w, req)
	})
	gate := lock(context.Background(), f.home+"/db.lock", syscall.LOCK_EX)
	done := make(chan int, 2)
	for range 2 {
		r := sample()
		r.Images = map[string]string{}
		r.OSV = map[string]pointer{"npm": {}}
		r.setup()
		r.start()
		defer r.lock.Close()
		go func() { done <- guard(func() { r.update(false) }) }()
	}
	gate.Close()
	f.scan(t, 0)
	if <-done != 0 || <-done != 0 || calls.Load() != 1 {
		t.Fatal(calls.Load())
	}
}

func TestChangedClock(t *testing.T) {
	f := newLab(t)
	seed := seedOSV(f.home, "npm")
	seed.Checked = time.Now().Add(time.Hour)
	atomic(f.home+"/osv/npm.json", encode(seed))
	r := sample()
	r.home = f.home
	if reason := attempt(func() { r.refresh("npm", 1) }).reason; !strings.Contains(reason, "clock") {
		t.Fatal(reason)
	}
}
