package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestChild(t *testing.T) {
	if os.Getenv("SCAN_TEST_PROCESS") != "run" {
		return
	}
	isSocket = func(mode os.FileMode) bool { return mode.IsRegular() }
	pins = read(os.Getenv("SCANNER_HOME") + "/trial-inputs")
	quiet = 10 * time.Millisecond
	grace = 6 * time.Second
	if os.Getenv("WAITING_UPDATER") != "" {
		grace = 3 * time.Second
	}
	if os.Getenv("WAITING_UPDATER") != "" {
		r := sample()
		r.Images = map[string]string{}
		must(json.Unmarshal(pins, &inputs))
		r.setup()
		r.start()
		r.engines(false)
		write(r.dir+"/waiting", nil)
		os.Exit(guard(func() { r.update(false) }))
	}
	if os.Getenv("FETCH_TEST") != "" {
		os.Exit(execute([]string{"rules"}))
	}
	os.Exit(execute([]string{"scan", "--project", os.Getenv("GIT_WORK_TREE")}))
}
func (f lab) child(t *testing.T) *exec.Cmd {
	t.Helper()
	if _, e := os.Stat(f.home + "/trial-inputs"); os.IsNotExist(e) {
		write(f.home+"/trial-inputs", pins)
	}
	cmd := exec.Command(os.Args[0], "-test.run=^TestChild$")
	cmd.Env = append(os.Environ(), "SCAN_TEST_PROCESS=run", "GORACE=atexit_sleep_ms=0")
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	must(cmd.Start())
	t.Cleanup(func() {
		if cmd.ProcessState == nil {
			cmd.Process.Kill()
			cmd.Wait()
		}
	})
	return cmd
}
func waitFor(t *testing.T, fn func() bool) {
	t.Helper()
	deadline := time.Now().Add(30 * time.Second)
	for !fn() {
		if time.Now().After(deadline) {
			t.Fatal("condition timeout")
		}
		time.Sleep(20 * time.Millisecond)
	}
}
func TestSharedUpdate(t *testing.T) {
	f := newLab(t)
	l := lock(context.Background(), f.home+"/db.lock", syscall.LOCK_EX)
	defer l.Close()
	t.Setenv("WAITING_UPDATER", "yes")
	a, b, c := f.child(t), f.child(t), f.child(t)
	waitFor(t, func() bool {
		paths, _ := filepath.Glob(f.home + "/runs/scan-*/waiting")
		return len(paths) == 3
	})
	must(l.Close())
	for _, cmd := range []*exec.Cmd{a, b, c} {
		if err := cmd.Wait(); err != nil {
			t.Error(err)
		}
	}
	events := string(read(f.home + "/events"))
	if strings.Count(events, "update") != 1 || strings.Count(events, "fixture") != 1 {
		t.Fatal(events)
	}
}
func TestSignals(t *testing.T) {
	f := newLab(t)
	f.scan(t, 0)
	write(f.home+"/hang", nil)
	active := func() *exec.Cmd {
		cmd := f.child(t)
		waitFor(t, func() bool { _, e := os.Stat(f.home + "/started"); return e == nil })
		must(os.Remove(f.home + "/started"))
		return cmd
	}
	first := active()
	live := active()
	l := lock(nil, f.home+"/db.lock", syscall.LOCK_EX)
	if l == nil {
		t.Fatal("DB locked during Semgrep")
	}
	must(l.Close())
	must(first.Process.Kill())
	if first.Wait() == nil {
		t.Fatal("expected SIGKILL")
	}
	must(os.Remove(f.home + "/hang"))
	f.scan(t, 0)
	dirs, e := os.ReadDir(f.home + "/runs")
	must(e)
	if len(dirs) != 1 {
		t.Fatal("sweep should preserve just the other live run")
	}
	must(live.Process.Signal(syscall.SIGTERM))
	live.Wait()
	if live.ProcessState.ExitCode() != 2 {
		t.Fatal(live.ProcessState)
	}
	dirs, e = os.ReadDir(f.home + "/runs")
	must(e)
	if len(dirs) != 0 {
		t.Fatal("SIGTERM cleanup")
	}
}
func TestCancellation(t *testing.T) {
	f := newLab(t)
	l := lock(context.Background(), f.home+"/runs.lock", syscall.LOCK_EX)
	defer l.Close()
	if execute([]string{"update-db", "--timeout", "100ms"}) != 2 {
		t.Fatal("lock timeout")
	}
}
func TestOutputGuards(t *testing.T) {
	f := newLab(t)
	path := f.repo + "/.ai-factory"
	must(os.Symlink(f.home, path))
	args := []string{"scan", "--project", f.repo}
	if execute(args) != 3 {
		t.Fatal("symlink followed")
	}
	must(os.Remove(path))
	write(path+"/.git", nil)
	if execute(args) != 3 {
		t.Fatal("nested .git accepted")
	}
	must(os.Remove(path + "/.git"))
	write(path+"/scan-exclude.json", []byte(`{"schema":1,"paths":{}}`))
	f.git(t, "add", "-f", path+"/scan-exclude.json")
	f.scan(t, 3)
	f.git(t, "rm", "-fq", path+"/scan-exclude.json")
	write(f.repo+"/.gitignore", nil)
	if execute(args) != 3 {
		t.Fatal("visible output accepted")
	}
}
func TestNoReplace(t *testing.T) {
	r := sample()
	r.id = "scan-99"
	dir := t.TempDir()
	root, e := os.OpenRoot(dir)
	must(e)
	defer root.Close()
	r.out = root
	write(dir+"/result.json", []byte("prior"))
	if guard(func() { r.publish("result.json", nil) }) != 2 || string(read(dir+"/result.json")) != "prior" {
		t.Fatal("overwrote prior result")
	}
}
func TestNames(t *testing.T) {
	dir := t.TempDir()
	root, e := os.OpenRoot(dir)
	must(e)
	defer root.Close()
	if !create(root, "Src/a.js", nil) || create(root, "Src/a.js", []byte("replacement")) {
		t.Fatal("exclusive create")
	}
	dirs := map[string]map[string]bool{}
	if !exact(root, "Src/a.js", dirs) || exact(root, "src/a.js", dirs) {
		t.Fatal("different spelling accepted")
	}
	st, e := root.Stat("Src/a.js")
	must(e)
	if st.Mode().Perm() != 0400 {
		t.Fatal(st.Mode())
	}
}
func TestDBInterrupted(t *testing.T) {
	f := newLab(t)
	f.scan(t, 0)
	write(f.home+"/noimage", nil)
	if execute([]string{"update-db"}) != 3 {
		t.Fatal("missing image")
	}
	if _, e := os.Stat(f.home + "/db/complete"); e != nil {
		t.Fatal("preflight deleted DB")
	}
	must(os.Remove(f.home + "/noimage"))
	must(os.Remove(f.home + "/db/complete"))
	f.metadata(80)
	write(f.home+"/db/last.json", encode(record{UpdatedAt: time.Now().Add(-81 * time.Hour), Size: 100000000}))
	f.scan(t, 3)
}
func TestCheckReportErrors(t *testing.T) {
	r := sample()
	r.Locks["yarn.lock"] = r.readLock("yarn.lock", []byte("a@1:\n  version \"1\""))
	for _, v := range []string{"{}", `[{}]`, `[{"VulnerabilityID":"X","PkgName":"a"}]`, `[null]`} {
		b := strings.Replace(tv("p/yarn.lock", pkgA), "]}", `],"Vulnerabilities":`+v+"}", 1)
		if guard(func() { r.trivy([]byte(b), false) }) != 2 {
			t.Fatal(v)
		}
	}
	for _, s := range []string{"null", `{"SchemaVersion":2}`, `{"SchemaVersion":2,"Results":null}`, `{"SchemaVersion":2,"Results":[null]}`, `{"SchemaVersion":"2","Results":[]}`} {
		if guard(func() { sample().trivy([]byte(s), false) }) != 2 {
			t.Fatal(s)
		}
	}
}
func TestLine(t *testing.T) {
	r := sample()
	r.Commit = "abcdef0123456789"
	r.Files = 42
	r.Exclusions = map[string]string{"a": "generated", "b": "unused"}
	r.Missed["b"] = "unused exclusion"
	r.Missed[".go"] = 32
	r.Missed["a.lock"] = "unsupported lock"
	r.Missed["x"] = "symlink"
	r.Missed["y"] = "symlink"
	r.Partly = []string{"tests/a.js"}
	r.Updated = time.Now().Add(-32 * time.Hour)
	line := r.line(1)
	for _, s := range []string{"FINDINGS commit abcdef012345", "42 files", "1 excluded", "32 .go", "1 lock file type (a.lock)", "2 symlink", "partly read: 1", "32 hours old"} {
		if !strings.Contains(line, s) {
			t.Error(line, s)
		}
	}
}
func TestRoots(t *testing.T) {
	f := newLab(t)
	for _, p := range []string{f.repo + "/private", f.home + "-alias", f.home + "/loose"} {
		if strings.HasSuffix(p, "alias") {
			must(os.Symlink(f.home, p))
		} else {
			must(os.Mkdir(p, 0700))
			if strings.HasSuffix(p, "loose") {
				must(os.Chmod(p, 0755))
			}
		}
		t.Setenv("SCANNER_HOME", p)
		if guard(func() { sample().setup() }) != 3 {
			t.Fatal(p)
		}
	}
}
func TestTailGuard(t *testing.T) {
	f := newLab(t)
	write(f.home+"/fail", nil)
	f.scan(t, 2)
	errors, e := filepath.Glob(f.home + "/report-*/semgrep.stderr")
	must(e)
	if len(errors) != 1 || string(read(errors[0])) != "private\n" {
		t.Fatal("no local stderr")
	}
}
func TestSemgrepNoCleanOnBadTypes(t *testing.T) {
	for _, s := range []string{`{"errors":[],"results":[]}`, `{"results":[],"paths":{"scanned":[]}}`, `{"errors":[],"results":[null],"paths":{"scanned":[]}}`} {
		r := sample()
		r.Sources = nil
		if guard(func() { r.semgrep([]byte(s)) }) != 2 {
			t.Fatal(s)
		}
	}
}
func TestRulesHash(t *testing.T) {
	f := newLab(t)
	r := sample()
	r.home = f.home
	r.dir = t.TempDir()
	r.rules()
	parent := f.home + "/rules"
	must(os.Rename(parent, parent+"-copy"))
	must(os.Symlink(parent+"-copy", parent))
	if guard(r.rules) != 3 {
		t.Fatal("followed rules link")
	}
	for _, path := range []string{"baseline.yaml", "semgrep-rules/test.yaml"} {
		if hash(read(r.dir+"/rules/"+path)) != inputs.Files[path] {
			t.Fatal(path)
		}
	}
}
func TestLimits(t *testing.T) {
	f := newLab(t)
	write(f.repo+"/tests/a.js", []byte("committed"))
	blob := make([]byte, 10<<20)
	write(f.repo+"/huge.py", append(blob, 'a'))
	f.commit(t)
	r := f.scan(t, 0)
	if r.Missed["huge.py"] == nil {
		t.Fatal("oversized blob staged")
	}
	oid := f.git(t, "hash-object", "-w", "--stdin")
	must(os.Remove(f.repo + "/huge.py"))
	write(f.repo+"/big.js", blob)
	oidBig := f.git(t, "hash-object", "-w", "big.js")
	add := func(n int, id string) {
		var tree strings.Builder
		for i := 0; i < n; i++ {
			fmt.Fprintf(&tree, "100644 blob %s\tf%05d.js\n", id, i)
		}
		cmd := exec.Command("git", "mktree")
		cmd.Dir = f.repo
		cmd.Stdin = strings.NewReader(tree.String())
		raw, e := cmd.Output()
		must(e)
		key := f.git(t, "-c", "user.name=b", "-c", "user.email=b@example.invalid", "commit-tree", strings.TrimSpace(string(raw)), "-m", "sizes")
		f.scan(t, 3, "--commit", key)
	}
	add(10001, oid)
	add(11, oidBig)
}
func TestExtraRules(t *testing.T) {
	f := newLab(t)
	d := f.home + "/rules/" + inputs.Revision + "/"
	must(os.Mkdir(d+"extra", 0700))
	f.scan(t, 3)
	must(os.Remove(d + "extra"))
	must(os.Symlink(d+"test.yaml", d+"linked.yaml"))
	f.scan(t, 3)
}
func TestOrphanBlocksUpdate(t *testing.T) {
	f := newLab(t)
	f.scan(t, 0)
	write(f.home+"/runs/scan-999/lock", nil)
	grace = 500 * time.Millisecond
	write(f.home+"/orphan", nil)
	write(f.home+"/stuck", nil)
	if execute([]string{"update-db"}) != 3 {
		t.Fatal("unsafe update")
	}
	if _, err := os.Stat(f.home + "/runs/scan-999/lock"); err != nil {
		t.Fatal(err)
	}
	if _, e := os.Stat(f.home + "/db/complete"); e != nil {
		t.Fatal("premature invalidation")
	}
}
func TestCaseAndSpecialNames(t *testing.T) {
	f := newLab(t)
	write(f.repo+"/tests/a.js", []byte("committed"))
	write(f.repo+"/Src/a.js", nil)
	write(f.repo+"/Src/b.js", nil)
	f.commit(t)
	oid := f.git(t, "rev-parse", "HEAD:Src/b.js")
	f.git(t, "update-index", "--force-remove", "Src/b.js")
	f.git(t, "-c", "core.ignoreCase=false", "update-index", "--add", "--cacheinfo", "100644,"+oid+",src/b.js")
	f.git(t, "-c", "user.name=b", "-c", "user.email=b@example.invalid", "commit", "-qm", "case")
	write(f.home+"/sg", []byte(strings.Replace(sg, `"scanned":[`, `"scanned":["/src/Src/a.js","/src/src/b.js",`, 1)))
	r := f.scan(t, 0)
	_, e := os.Stat(f.repo + "/src/b.js")
	if e == nil && (r.Files != 2 || r.Missed["src/b.js"] != "name collides on this disk") {
		t.Fatal(r)
	}
	if os.IsNotExist(e) && r.Files != 3 {
		t.Fatal(r)
	}
}
func TestHomeIsolation(t *testing.T) {
	f := newLab(t)
	for _, name := range []string{"rules", "settings.json"} {
		path := f.home + "/" + name
		before, e := os.Stat(path)
		must(e)
		f.scan(t, 0)
		after, e := os.Stat(path)
		must(e)
		if !os.SameFile(before, after) || before.ModTime() != after.ModTime() {
			t.Fatal(name)
		}
	}
}
func TestSoleCredential(t *testing.T) {
	f := newLab(t)
	f.git(t, "rm", "yarn.lock")
	write(f.repo+"/tests/a.js", []byte("ghp_"+strings.Repeat("a", 24)))
	f.commit(t)
	r := f.scan(t, 3)
	if len(r.Credentials) != 1 || r.Files != 0 {
		t.Fatal(r)
	}
}

func TestFixtureTail(t *testing.T) {
	f := newLab(t)
	sampleReport := string(read(f.home + "/probe"))
	for _, s := range []string{sampleReport, strings.TrimSuffix(sampleReport, "]}]}") + ",{}]}]}", strings.Replace(sampleReport, "yarn.lock", "file.txt", 1), strings.Replace(sampleReport, "CVE-2020-7598", "other", 1)} {
		r := sample()
		ok := guard(func() { r.trivy([]byte(s), true) })
		if s == sampleReport {
			if ok != 0 || r.Vulnerabilities != 0 {
				t.Fatal("invalid positive fixture")
			}
		} else if ok != 2 {
			t.Fatal("invalid probe")
		}
	}
}

func TestOrphanDuringWait(t *testing.T) {
	f := newLab(t)
	write(f.home+"/pause", nil)
	first := f.child(t)
	waitFor(t, func() bool { _, e := os.Stat(f.home + "/updating"); return e == nil })
	t.Setenv("WAITING_UPDATER", "yes")
	second := f.child(t)
	waitFor(t, func() bool { a, _ := filepath.Glob(f.home + "/runs/scan-*/waiting"); return len(a) == 1 })
	grace = 500 * time.Millisecond
	write(f.home+"/orphan", nil)
	write(f.home+"/stuck", nil)
	must(first.Process.Kill())
	first.Wait()
	must(os.Remove(f.home + "/pause"))
	if second.Wait() == nil || second.ProcessState.ExitCode() != 3 || strings.Count(string(read(f.home+"/events")), "update") != 1 {
		t.Fatal("updated over abandoned container")
	}
}
func TestRetryAndLabels(t *testing.T) {
	f := newLab(t)
	grace = 8 * time.Second
	write(f.home+"/orphan", nil)
	write(f.home+"/require-sweep", nil)
	write(f.home+"/retry", nil)
	write(f.home+"/retry-rm", nil)
	f.scan(t, 0)
	log := string(read(f.home + "/docker.log"))
	if strings.Count(log, "rm -f abandoned") != 2 || strings.Count(log, "ps -aq") != 11 {
		t.Fatal(log)
	}
	info, err := os.Stat(f.home)
	must(err)
	st := info.Sys().(*syscall.Stat_t)
	for line := range strings.Lines(log) {
		if strings.HasPrefix(line, "ps -aq") && !strings.Contains(line, "label=factory-scan.run=scan-") {
			t.Fatal(line)
		}
		if strings.HasPrefix(line, "ps ") && !strings.Contains(line, fmt.Sprintf("label=factory-scan.home=%d-%d", st.Dev, st.Ino)) {
			t.Fatal(line)
		}
	}
}
func TestRecheckOrphan(t *testing.T) {
	f := newLab(t)
	f.scan(t, 0)
	grace = 500 * time.Millisecond
	write(f.home+"/orphan", nil)
	write(f.home+"/stuck", nil)
	f.scan(t, 0)
	must(os.Remove(f.home + "/db/complete"))
	f.scan(t, 3)
	if strings.Count(string(read(f.home+"/events")), "update") != 1 {
		t.Fatal("unsafe download")
	}
}
func TestUpdateGuards(t *testing.T) {
	f := newLab(t)
	serveOSV(t, goodOSV)
	r := sample()
	r.updater = true
	r.dbSize = 150000000
	r.Updated = time.Date(2026, 1, 2, 3, 4, 5, 0, time.UTC)
	r.stores = []string{storeLine("Trivy", "updated", r.Updated, r.dbSize)}
	if r.line(0) != "Trivy updated, 2026-01-02T03:04:05Z, 150000000 bytes" || r.line(3) != r.line(0) || r.line(2) != r.line(0) {
		t.Fatal(r.line(0))
	}
	update := func(want int) {
		t.Helper()
		if execute([]string{"update-db"}) != want {
			t.Fatal("wanted", want)
		}
	}
	orig := freeSpace
	defer func() { freeSpace = orig }()
	freeSpace = func(string) int64 { return 4999999999 }
	update(3)
	freeSpace = func(string) int64 { return 5000000000 }
	update(0)
	d := f.home + "/db/"
	for _, v := range []record{{Size: 160000000, UpdatedAt: time.Now().Add(-2 * time.Hour)}, {Size: 100000000, UpdatedAt: time.Now()}} {
		write(d+"last.json", encode(v))
		update(3)
	}
	write(d+"last.json", nil)
	update(3)
	must(os.Remove(d + "last.json"))
	write(f.home+"/meta", encode(record{Version: 1, UpdatedAt: time.Now()}))
	update(3)
	if _, e := os.Stat(d + "complete"); !os.IsNotExist(e) {
		t.Fatal("invalid DB accepted")
	}
	f.metadata(1)
	must(os.Mkdir(d+"last.json.tmp", 0700))
	update(2)
	if _, e := os.Stat(d + "complete"); !os.IsNotExist(e) {
		t.Fatal("complete before last")
	}
}
func TestCleanupDeadline(t *testing.T) {
	f := newLab(t)
	write(f.home+"/hang", nil)
	write(f.home+"/delay", nil)
	cmd := f.child(t)
	waitFor(t, func() bool { _, e := os.Stat(f.home + "/started"); return e == nil })
	must(cmd.Process.Signal(syscall.SIGTERM))
	cmd.Wait()
	if cmd.ProcessState.ExitCode() != 2 {
		t.Fatal(cmd.ProcessState)
	}
	dirs, _ := os.ReadDir(f.home + "/runs")
	if len(dirs) != 0 {
		t.Fatal("cleanup after cancellation")
	}
}
func TestGitBoundaries(t *testing.T) {
	f := newLab(t)
	for _, p := range []string{".git/x.js", "foo/.Git/y.py", "x/.git"} {
		if safeName(p) {
			t.Fatal(p)
		}
	}
	other := t.TempDir()
	head := f.git(t, "rev-parse", "HEAD")
	write(f.repo+"/tests/a.js", nil)
	f.commit(t)
	f.git(t, "replace", head, "HEAD")
	must(os.Unsetenv("GIT_DIR"))
	must(os.Unsetenv("GIT_WORK_TREE"))
	cmd := exec.Command("git", "init", "-q", other)
	must(cmd.Run())
	t.Setenv("GIT_DIR", other+"/.git")
	f.scan(t, 0, "--commit", head)
}

func TestCollisionRemoval(t *testing.T) {
	dir := t.TempDir()
	root, e := os.OpenRoot(dir)
	must(e)
	defer root.Close()
	write(dir+"/x.js", nil)
	if retainExact(root, "x.js", map[string]map[string]bool{".": {"X.js": true}}) {
		t.Fatal("spelling")
	}
	if _, e := root.Stat("x.js"); !os.IsNotExist(e) {
		t.Fatal("collision still staged")
	}
}
func TestRunCleanupLock(t *testing.T) {
	f := newLab(t)
	write(f.home+"/hang", nil)
	cmd := f.child(t)
	waitFor(t, func() bool { _, e := os.Stat(f.home + "/started"); return e == nil })
	l := lock(context.Background(), f.home+"/runs.lock", syscall.LOCK_EX)
	defer l.Close()
	write(f.home+"/docker.log", nil)
	// Start the successful child in a separate lab so both cleanup waits overlap.
	other := newLab(t)
	write(other.home+"/finish", nil)
	success := other.child(t)
	waitFor(t, func() bool { _, e := os.Stat(other.home + "/finished"); return e == nil })
	otherLock := lock(context.Background(), other.home+"/runs.lock", syscall.LOCK_EX)
	defer otherLock.Close()
	write(other.home+"/docker.log", nil)
	must(os.Remove(other.home + "/finish"))
	must(cmd.Process.Signal(syscall.SIGTERM))
	cmd.Wait()
	if !strings.Contains(string(read(f.home+"/docker.log")), "ps -aq") {
		t.Fatal("cleanup missing")
	}
	a, _ := filepath.Glob(f.home + "/runs/scan-*/lock")
	if len(a) != 1 {
		t.Fatal("deleted under another lock")
	}
	if cmd.ProcessState.ExitCode() != 2 {
		t.Fatal(cmd.ProcessState)
	}
	must(success.Wait())
	dirs, e := os.ReadDir(other.home + "/runs")
	if e != nil || len(dirs) != 1 || !strings.Contains(string(read(other.home+"/docker.log")), "ps -aq") {
		t.Fatal(dirs, e)
	}
}

func TestSingleDownload(t *testing.T) {
	f := newLab(t)
	r := sample()
	r.Images = map[string]string{}
	r.setup()
	r.start()
	defer r.lock.Close()
	r.engines(false)
	r.update(false)
	must(os.Remove(f.home + "/db/complete"))
	if guard(func() { r.update(false) }) != 3 || strings.Count(string(read(f.home+"/events")), "update") != 1 {
		t.Fatal("repeat download")
	}
}
func TestGitPipes(t *testing.T) {
	f := newLab(t)
	t.Setenv("PATH", f.home+":"+os.Getenv("PATH"))
	write(f.home+"/git", []byte(`#!/bin/sh
(while [ -e hold ];do sleep .1;done) &
touch child
exec sleep 30
`))
	must(os.Chmod(f.home+"/git", 0700))
	for _, batch := range []bool{false, true} {
		r := sample()
		r.project = f.repo
		write(f.repo+"/hold", nil)
		r.dir = t.TempDir()
		ctx, cancel := context.WithCancel(r.ctx)
		r.ctx = ctx
		if r.git("status").WaitDelay != 250*time.Millisecond {
			t.Fatal("Git delay")
		}
		done := make(chan int, 1)
		go func() {
			done <- guard(func() {
				if batch {
					r.stage(map[string]string{"x.js": "abc"})
				} else {
					r.query("status")
				}
			})
		}()
		waitFor(t, func() bool { _, err := os.Stat(f.repo + "/child"); return err == nil })
		cancel()
		select {
		case code := <-done:
			if code == 0 {
				t.Fatal("ignored cancellation")
			}
		case <-time.After(5 * time.Second):
			t.Fatal("inherited pipe held Git")
		}
		must(os.Remove(f.repo + "/hold"))
		must(os.Remove(f.repo + "/child"))
	}
}

func TestDBOwnership(t *testing.T) {
	f := newLab(t)
	for _, service := range []string{"fixture", "trivy"} {
		write(f.home+"/hold-"+service, nil)
		cmd := f.child(t)
		waitFor(t, func() bool { _, e := os.Stat(f.home + "/held"); return e == nil })
		if l := lock(nil, f.home+"/db.lock", syscall.LOCK_EX); l != nil {
			l.Close()
			t.Fatal(service)
		}
		reader := lock(nil, f.home+"/db.lock", syscall.LOCK_SH)
		if reader != nil {
			must(reader.Close())
		}
		if (reader != nil) != (service == "trivy") {
			t.Fatal("wrong DB ownership", service)
		}
		if service == "trivy" {
			must(cmd.Process.Signal(syscall.SIGTERM))
		}
		must(os.Remove(f.home + "/hold-" + service))
		err := cmd.Wait()
		if service == "fixture" {
			must(err)
		} else if cmd.ProcessState.ExitCode() != 2 {
			t.Fatal(cmd.ProcessState)
		}
		must(os.Remove(f.home + "/held"))
	}
}
func TestUpdateSweepLock(t *testing.T) {
	f := newLab(t)
	write(f.home+"/gate", nil)
	t.Setenv("WAITING_UPDATER", "yes")
	cmd := f.child(t)
	waitFor(t, func() bool { _, e := os.Stat(f.home + "/sweeping"); return e == nil })
	if l := lock(nil, f.home+"/runs.lock", syscall.LOCK_EX); l != nil {
		l.Close()
		t.Fatal("unlocked sweep")
	}
	must(os.Remove(f.home + "/gate"))
	must(cmd.Wait())
}

func TestEngineCleanupState(t *testing.T) {
	f := newLab(t)
	r := sample()
	r.Images = map[string]string{}
	must(json.Unmarshal(pins, &inputs))
	r.setup()
	r.start()
	held := r.lock
	defer held.Close()
	r.Locks["yarn.lock"] = &lockfile{kind: "yarn"}
	r.engines(true)
	write(r.dir+"/fixture/yarn.lock", fixture)
	for _, name := range []string{"update", "fixture", "trivy", "semgrep"} {
		r.cleanupEnd = time.Now()
		if name == "trivy" {
			write(f.home+"/db/complete", nil)
		}
		if name == "semgrep" {
			write(r.dir+"/src/tests/a.js", []byte("committed"))
		}
		r.engine(name)
		if !r.cleanupEnd.IsZero() {
			t.Fatal(name)
		}
	}
	r.cleanupEnd = time.Now().Add(-time.Second)
	if guard(r.finishDB) != 2 || r.lock != nil {
		t.Fatal("retained lock")
	}
	next := tryLock(nil, r.dir+"/lock", syscall.LOCK_EX)
	if next == nil {
		t.Fatal("still locked")
	}
	next.Close()
}

func TestRuleRestart(t *testing.T) {
	f := newLab(t)
	dest := f.home + "/rules/" + inputs.Revision
	must(os.RemoveAll(dest))
	must(os.Remove(f.home + "/settings.json"))
	t.Setenv("PATH", f.home+":"+os.Getenv("PATH"))
	t.Setenv("FETCH_TEST", "1")
	write(f.home+"/git", []byte(`#!/bin/sh
case "$*" in *http.followRedirects=false*credential.helper=*) ;; *) touch "$HOME/bad-config"; exit 1;; esac
test "$GIT_ALLOW_PROTOCOL" = https && test "$GIT_CONFIG_GLOBAL" = /dev/null && test "$GIT_TERMINAL_PROMPT" = 0 || exit 1
case "$*" in
 *cat-file*)
 if test -e "$HOME/pause" && test -d ../store; then
 touch "$HOME/written"
 exec sleep 2
 fi
 case "$*" in *:LICENSE) printf license;; *:test.yaml) printf test;; *) exit 1;; esac;;
esac
`))
	must(os.Chmod(f.home+"/git", 0700))
	write(f.home+"/pause", nil)
	cmd := f.child(t)
	waitFor(t, func() bool {
		if _, err := os.Stat(f.home + "/bad-config"); err == nil {
			t.Fatal("unsafe git options")
		}
		_, err := os.Stat(f.home + "/written")
		return err == nil
	})
	must(cmd.Process.Kill())
	cmd.Wait()
	must(os.Remove(f.home + "/pause"))
	args := []string{"rules"}
	if execute(args) != 0 {
		t.Fatal("retry failed")
	}
	if ls, err := os.ReadDir(f.home + "/runs"); err != nil || len(ls) != 0 {
		t.Fatal("dead run retained")
	}
	t.Cleanup(func() { os.Chmod(dest, 0700) })
	must(os.Chmod(dest, 0700))
	must(os.Remove(f.home + "/git"))
	held := lock(context.Background(), f.home+"/rules.lock", syscall.LOCK_EX)
	if execute([]string{"rules", "--timeout", "300ms"}) != 2 {
		t.Fatal("ignored rules lock")
	}
	held.Close()
	if execute(args) != 0 {
		t.Fatal("offline reuse")
	}
	st, e := os.Stat(dest)
	if e != nil || st.Mode().Perm() != 0555 {
		t.Fatal("unsealed")
	}
	must(os.Chmod(dest, 0700))
	must(os.Chmod(dest+"/LICENSE", 0600))
	if execute(args) != 3 {
		t.Fatal("accepted writable license")
	}
	must(os.Chmod(dest+"/LICENSE", 0444))
	write(dest+"/extra", nil)
	if execute(args) != 3 || !realFolder(dest) {
		t.Fatal("bad store accepted")
	}
	must(os.RemoveAll(f.home + "/rules"))
}

func TestLocalRules(t *testing.T) {
	f := newLab(t)
	must(os.RemoveAll(f.home))
	must(os.Mkdir(f.home, 0700))
	for _, key := range []string{"GIT_DIR", "GIT_WORK_TREE"} {
		t.Setenv(key, "")
		must(os.Unsetenv(key))
	}
	write(f.repo+"/test.yaml", []byte("test"))
	write(f.repo+"/LICENSE", []byte("license"))
	f.git(t, "add", "test.yaml", "LICENSE")
	f.git(t, "-c", "user.name=b", "-c", "user.email=b@example.invalid", "commit", "-qm", "rules")
	inputs.Revision = f.git(t, "rev-parse", "HEAD")
	inputs.Upstream = f.repo
	pins = encode(inputs)
	git, e := exec.LookPath("git")
	must(e)
	bin := t.TempDir()
	write(bin+"/git", []byte("#!/bin/sh\nexport GIT_ALLOW_PROTOCOL=file\nexec \""+git+"\" \"$@\"\n"))
	must(os.Chmod(bin+"/git", 0700))
	t.Setenv("PATH", bin+":"+os.Getenv("PATH"))
	dest := f.home + "/rules/" + inputs.Revision
	t.Cleanup(func() { os.Chmod(dest, 0700) })
	for _, status := range []string{"rules installed", "rules already present"} {
		r := run{ctx: context.Background(), acquiring: true}
		r.setup()
		r.start()
		defer r.lock.Close()
		original := os.Stdout
		log, err := os.CreateTemp(t.TempDir(), "status")
		must(err)
		func() {
			os.Stdout = log
			defer func() { os.Stdout = original; log.Close() }()
			r.acquire()
		}()
		output := string(read(log.Name()))
		if r.status != status || (status == "rules installed" && !strings.Contains(output, "Semgrep Rules License v1.0, internal use only")) {
			t.Fatal(r.status, output)
		}
		for path, mode := range map[string]os.FileMode{dest: 0555, dest + "/test.yaml": 0444, dest + "/LICENSE": 0444} {
			if st, e := os.Stat(path); e != nil || st.Mode().Perm() != mode {
				t.Fatal(path, st, e)
			}
		}
	}
}

func TestGitReason(t *testing.T) {
	dir := t.TempDir()
	write(dir+"/git", []byte("#!/bin/sh\necho first >&2\necho 'fatal: local test failure' >&2\nexit 1\n"))
	must(os.Chmod(dir+"/git", 0700))
	t.Setenv("PATH", dir)
	r := run{ctx: context.Background(), acquiring: true, project: dir}
	defer func() {
		err, ok := recover().(failure)
		if !ok || err.code != 3 || err.reason != "Git fetch failed: fatal: local test failure" {
			t.Fatal(err)
		}
	}()
	r.query("fetch")
}
