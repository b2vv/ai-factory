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
	"syscall"

	"strings"
	counters "sync/atomic"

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
			files, err := os.ReadDir(f.home + "/osv/npm")
			must(err)
			for _, file := range files {
				if strings.HasPrefix(file.Name(), "download-") {
					t.Fatal(file.Name())
				}
			}
			if mode == "shrink" && !strings.Contains(reason, "deleting "+path+" accepts") {
				t.Fatal(reason)
			}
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
	report := updateOutput(t, 3)
	if !strings.Contains(report, "OSV database for PyPI: HTTP 503") || requests.Load() != 4 {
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

func TestDownloadShare(t *testing.T) {
	f := newLab(t)
	serveOSV(t, func(w http.ResponseWriter, req *http.Request) { <-req.Context().Done() })
	r := sample()
	r.home = f.home
	for _, left := range []int{4, 1} {
		start := time.Now()
		ctx, cancel := context.WithTimeout(r.ctx, 2*time.Second)
		r.ctx = ctx
		err := attempt(func() { r.refresh("Go", left) })
		elapsed := time.Since(start)
		cancel()
		r.ctx = context.Background()
		want := 1500 * time.Millisecond / time.Duration(left)
		if err.code != 3 || err.reason != "download timed out" || elapsed < want-100*time.Millisecond || elapsed > want+300*time.Millisecond {
			t.Fatal(left, elapsed, err)
		}
	}
}

func TestSlowTrivy(t *testing.T) {
	f := newLab(t)
	write(f.home+"/pause", nil)
	go func() {
		for range 150 {
			if _, err := os.Stat(f.home + "/updating"); err == nil {
				time.Sleep(time.Second)
				os.Remove(f.home + "/pause")
				return
			}
			time.Sleep(20 * time.Millisecond)
		}
	}()
	serveOSV(t, func(w http.ResponseWriter, req *http.Request) {
		if _, err := os.Stat(f.home + "/db/complete"); err != nil {
			t.Error("OSV before Trivy")
		}
		<-req.Context().Done()
	})
	if execute([]string{"update-db", "--timeout", "6s"}) != 3 {
		t.Fatal("expected blocked")
	}
	if !(&run{home: f.home}).usable() {
		t.Fatal("lost Trivy database")
	}
}

func TestCacheCrash(t *testing.T) {
	f := newLab(t)
	old := seedOSV(f.home, "npm")
	path := f.home + "/osv/npm"
	b := archive("a.json", `{"id":"NEW"}`)
	r := sample()
	r.home = f.home
	l := lock(r.ctx, r.home+"/db.lock", syscall.LOCK_EX)
	defer l.Close()
	zipPath := path + "/" + hash(b) + ".zip"
	// Obstruct each rename after refresh has cleared the temporary names.
	for _, stop := range []struct{ target, reason string }{{zipPath, "cannot save zip"}, {path + ".json.tmp", "cannot publish pointer"}} {
		serveOSV(t, func(w http.ResponseWriter, req *http.Request) {
			if err := os.Mkdir(stop.target, 0700); err != nil {
				t.Error(err)
			}
			respond(w, b, time.Now().Add(-time.Minute), "")
		})
		if err := attempt(func() { r.refresh("npm", 1) }); err.reason != stop.reason {
			t.Fatal(err)
		}
		if r.database("npm").SHA256 != old.SHA256 {
			t.Fatal("lost old pointer")
		}
		must(os.Remove(stop.target))
	}
	if !bytes.Equal(read(zipPath), b) {
		t.Fatal("wrong publication order")
	}
	write(path+"/download-lost", nil)
	serveOSV(t, goodOSV)
	p := r.refresh("npm", 1)
	if p != r.database("npm") {
		t.Fatal("restart failed")
	}
	files, err := os.ReadDir(path)
	if err != nil || len(files) != 2 {
		t.Fatal(files, err)
	}
	for _, file := range files {
		if file.Name() != old.SHA256+".zip" && file.Name() != p.SHA256+".zip" {
			t.Fatal(file.Name())
		}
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
	if attempt(func() { r.database("npm") }).code == 0 {
		t.Fatal("accepted future check")
	}
	serveOSV(t, goodOSV)
	if r.refresh("npm", 1) != r.database("npm") {
		t.Fatal("clock did not recover")
	}
}

func TestPointerRecovery(t *testing.T) {
	f := newLab(t)
	r := sample()
	r.home = f.home
	path := f.home + "/osv/npm.json"
	for _, mode := range strings.Fields("empty half unsafe size hash chronology symlink") {
		t.Run(mode, func(t *testing.T) {
			p := seedOSV(f.home, "npm")
			switch mode {
			case "symlink":
				must(os.Remove(path))
				must(os.Symlink("npm", path))
			case "empty":
				write(path, nil)
			case "half":
				write(path, []byte("{"))
			case "unsafe":
				write(path, make([]byte, 4097))
			case "size":
				p.Size = 0
				atomic(path, encode(p))
			case "hash":
				p.SHA256 = strings.Repeat("z", 64)
				atomic(path, encode(p))
			case "chronology":
				p.LastModified = p.Checked.Add(time.Minute)
				atomic(path, encode(p))
			}
			err := attempt(func() { r.refresh("npm", 1) })
			if mode == "unsafe" && !strings.Contains(err.reason, "unsafe pointer") {
				t.Fatal(err)
			}
			if err.code != 3 || !strings.Contains(err.reason, "deleting "+path+" accepts") {
				t.Fatal(err)
			}
		})
	}
}

func TestZipLimits(t *testing.T) {
	b := archive("a.json", `{"id":"ok"}`)
	z, err := zip.NewReader(bytes.NewReader(b), int64(len(b)))
	must(err)
	check := func(files []*zip.File, limit int64, want string) {
		t.Helper()
		got := attempt(func() { checkMembers(context.Background(), files, limit) })
		if got.reason != want {
			t.Fatal(got)
		}
	}
	check(make([]*zip.File, 1000001), 8<<30, "too many zip members")
	check(z.File, 23, "zip expansion limit")
	z.File[0].UncompressedSize64 = 64<<20 + 1
	check(z.File, 8<<30, "zip expansion limit")
}

func updateOutput(t *testing.T, want int, args ...string) string {
	t.Helper()
	file, err := os.CreateTemp(t.TempDir(), "report")
	must(err)
	defer file.Close()
	out, diagnostic := os.Stdout, os.Stderr
	os.Stdout, os.Stderr = file, file
	defer func() { os.Stdout, os.Stderr = out, diagnostic }()
	code := execute(append([]string{"update-db"}, args...))
	report := string(read(file.Name()))
	if code != want || strings.Contains(report, "Run factory-scan update-db") {
		t.Fatal(code, report)
	}
	return report
}

func TestCurrentInstall(t *testing.T) {
	f := newLab(t)
	f.scan(t, 0)
	write(f.home+"/orphan", nil)
	write(f.home+"/stuck", nil)
	write(f.home+"/docker.log", nil)
	report := updateOutput(t, 0, "--if-needed")
	if strings.Count(report, " current, ") != 5 || strings.Contains(string(read(f.home+"/docker.log")), "ps ") {
		t.Fatal("swept current stores")
	}
}

func TestMissingUpdateImage(t *testing.T) {
	f := newLab(t)
	f.scan(t, 0)
	write(f.home+"/skip-tv", nil)
	write(f.home+"/docker.log", nil)
	write(f.home+"/events", nil)
	for e := range sources {
		sources[e] = "http://invalid"
	}
	report := updateOutput(t, 3)
	if !strings.Contains(report, "OSV database for npm: invalid OSV address") || !strings.Contains(report, "Trivy failed: image missing, run docker pull") || !strings.Contains(string(read(f.home+"/docker.log")), "image inspect") || len(read(f.home+"/events")) != 0 {
		t.Fatal("expected missing Trivy image")
	}
	if _, err := os.Stat(f.home + "/db/complete"); err != nil {
		t.Fatal(err)
	}
}

func TestRejectedMetadata(t *testing.T) {
	f := newLab(t)
	write(f.home+"/small", nil)
	for e := range sources {
		sources[e] = "http://invalid"
	}
	report := updateOutput(t, 3)
	if !strings.Contains(report, "Trivy failed:") || !strings.Contains(strings.Split(report, "\nGo failed")[0], "date unknown, size unknown") || strings.Contains(report, "50000001 bytes") {
		t.Fatal(report)
	}
}
