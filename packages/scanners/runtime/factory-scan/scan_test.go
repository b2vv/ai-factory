package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestMain(m *testing.M) {
	if os.Getenv("SCAN_TEST_PROCESS") != "" {
		os.Exit(m.Run())
	}
	// Avoid launching the macOS developer tool dispatcher for each Git command.
	if runtime.GOOS == "darwin" {
		if dir, err := exec.Command("git", "--exec-path").Output(); err == nil {
			must(os.Setenv("PATH", strings.TrimSpace(string(dir))+":"+os.Getenv("PATH")))
		}
	}
	seed, err := os.MkdirTemp("", "scan-seed-")
	must(err)
	templateRepo = seed + "/repo"
	code := m.Run()
	must(os.RemoveAll(seed))
	os.Exit(code)
}

var templateRepo string

type lab struct{ home, repo string }

func (f lab) git(t *testing.T, args ...string) string {
	t.Helper()
	c := exec.Command("git", args...)
	c.Dir = f.repo
	b, e := c.CombinedOutput()
	if e != nil {
		t.Fatalf("git %v: %s", args, b)
	}
	return strings.TrimSpace(string(b))
}

const dockerStub = `#!/bin/sh
set -eu
[ "$COMPOSE_DISABLE_ENV_FILE" = 1 ]
[ "$DOCKER_CONFIG" = "$PWD/config" ]
[ "$DOCKER_HOST" = "unix://$HOME/sock" ]
[ -z "${DOCKER_CONTEXT-}" ]
[ -z "${COMPOSE_FILE-}" ]
[ -z "${PRIVATE_MARKER-}" ]
[ ! -e .env ]
echo "$*" >> "$HOME/docker.log"
[ ! -e "$HOME/offline" ] || exit 8
case "$1" in
 info)
 if [ -e "$HOME/require-sweep" ] && [ -e "$HOME/orphan" ]; then exit 7; fi
 echo "aarch64 6" ;;
 image) case "$*" in *semgrep*) [ ! -e "$HOME/skip-sg" ] || { echo 'image unavailable' >&2; exit 8; };; esac; case "$*" in *osv-scanner*) [ ! -e "$HOME/skip-osv" ] || exit 8;; *trivy*) [ ! -e "$HOME/skip-tv" ] || exit 8;; esac; [ ! -e "$HOME/noimage" ] ;;
 ps)
 case "$*" in *"--filter label=factory-scan.home="*) ;; *) exit 4;; esac
 if [ "$2" = "-aq" ] && [ -f service ] && [ -e "$HOME/hold-$(cat service)" ]; then
 touch "$HOME/held"; while [ -e "$HOME/hold-$(cat service)" ]; do sleep .02; done
 fi
 if [ -e "$HOME/cleanup" ];then sleep 0.25; fi
 if [ "$2" = "-aq" ] && [ -e "$HOME/retry" ]; then rm "$HOME/retry"; exit 1; fi
  if [ "$2" = "-a" ]; then
 if [ -e "$HOME/gate" ] && [ -f waiting ]; then touch "$HOME/sweeping"; while [ -e "$HOME/gate" ]; do sleep .02; done; fi
 if [ -f "$HOME/orphan" ]; then echo scan-999; fi
 elif [ -e "$HOME/stuck" ]; then case "$*" in *factory-scan.run=scan-999) echo stuck;; *) [ -e "$HOME/orphan" ] || echo stuck;; esac
 elif [ -e "$HOME/orphan" ]; then
 case "$*" in *factory-scan.run=scan-999) echo abandoned;; esac
 fi;;
 rm)
 if [ -e "$HOME/retry-rm" ]; then rm "$HOME/retry-rm"; exit 1; fi
 [ "$2" = "-f" ] && [ "$3" = abandoned ] || exit 1
 rm "$HOME/orphan";;
 *) exit 5;;
esac
`
const composeStub = `#!/bin/sh
set -eu
[ "$COMPOSE_DISABLE_ENV_FILE" = 1 ]
[ "$DOCKER_CONFIG" = "$PWD/config" ]
[ "$DOCKER_HOST" = "unix://$HOME/sock" ]
[ -z "${DOCKER_CONTEXT-}" ]
[ -z "${COMPOSE_FILE-}" ]
[ -z "${PRIVATE_MARKER-}" ]
[ "$*" = "-f compose.json run --rm -T $6" ]
[ ! -e .env ]
case "$6" in
 update|fixture) image=trivy ;;
 *) image=$6 ;;
esac
grep -Fq "\"image\":\"$(cat "$HOME/$image.pin")\"" compose.json
echo "$6" >> "$HOME/events"
if [ -f "$HOME/crash-$6" ]; then printf 'first\nimage\033 failed\n\n' >&2; exit 9; fi
if [ -f "$HOME/hold-$6" ];then echo "$6" > service;fi
case "$6" in
 update)
 mkdir -p "$HOME/db/db"
 n=100000001
 [ ! -f "$HOME/small" ] || n=50000000
 dd if=/dev/zero of="$HOME/db/db/trivy.db" bs=1 count=1 seek="$n" 2>/dev/null
 cp "$HOME/meta" "$HOME/db/db/metadata.json"
 if [ -e "$HOME/pause" ]; then touch "$HOME/updating"; while [ -e "$HOME/pause" ]; do sleep .02; done; fi;;
 fixture)
 grep -q 'minimist' fixture/yarn.lock
 cat "$HOME/probe";;
 trivy)
 [ -f "$HOME/db/complete" ]
 [ ! -e deps/p/other/go.mod ] && [ ! -e deps/p/other/requirements.txt ] || exit 14
 if [ -e "$HOME/both" ];then
 grep -q '/deps"' compose.json
 [ -f deps/p/p/yarn.lock ] && [ -f deps/p/p/package-lock.json ] || exit 10
 [ ! -e deps/p/p/package.json ] && [ ! -e deps/p/tests/a.js ] && [ ! -e deps/p/yarn.lock ] || exit 11
 fi
 cat "$HOME/tv";;
 osv)
 if [ -e "$HOME/finish" ];then touch "$HOME/finished";while [ -e "$HOME/finish" ];do sleep .02;done;fi
 SCAN_TEST_PROCESS=osv exec "$HOME/fake-osv" -test.run=^TestFakeOSV$;;
 semgrep)
 if [ -e "$HOME/both" ];then grep -q '"source":"[^"]*/src"' compose.json; [ ! -e src/p ] || exit 12; fi
 grep -q '"cpus":3' compose.json
 if [ ! -e "$HOME/lock-only" ];then
 [ -f src/tests/a.js ]
 grep -q committed src/tests/a.js
 fi
 for file in .env compose.yaml trivy.yaml .semgrepignore .trivyignore hidden.py omitted.js ignored.ts; do
 [ ! -e "src/$file" ] || exit 9
 done
 if [ -e "$HOME/delay" ];then touch "$HOME/cleanup";fi
 if [ -e "$HOME/clash" ];then for dir in "$HOME"/../repo/.ai-factory/scans/*; do touch "$dir/result.json"; done;fi
 if [ -e "$HOME/inspect" ];then [ ! -e src/yarn.lock ] && [ ! -e src/package.json ] || exit 8; fi
 if [ -e "$HOME/check-orphan" ];then [ ! -e src/sub/package.json ] || exit 4;fi
 if [ -e "$HOME/hang" ];then touch "$HOME/started";exec sleep 30;fi
 if [ -e "$HOME/fail" ];then echo private >&2;exit 7;fi
 if [ -f "$HOME/note" ]; then echo "0 findings" >&2; fi
 cat "$HOME/sg";;
 *) exit 6;;
esac
if [ -e "$HOME/exit-$6" ]; then
 [ "$6" != update ] || cat "$HOME/probe"
 echo "$6 failed" >&2
 exit 7
fi
`

func newLab(t *testing.T) lab {
	oldSources := sources
	sources = map[string]string{}
	for name := range oldSources {
		sources[name] = ""
	}
	t.Cleanup(func() { sources = oldSources })
	t.Helper()
	tmp, err := os.MkdirTemp("", "fs-")
	must(err)
	t.Cleanup(func() { os.RemoveAll(tmp) })
	base, err := filepath.EvalSymlinks(tmp)
	must(err)
	f := lab{base + "/$home", base + "/repo"}
	for _, k := range []string{"AI_FACTORY_CHECK_NAME", "AI_FACTORY_CHECK_OUT", "AI_FACTORY_CHECK_RUN"} {
		if _, present := os.LookupEnv(k); present {
			t.Setenv(k, "")
			must(os.Unsetenv(k))
		}
	}
	t.Setenv("HOME", f.home)
	t.Setenv("SCANNER_HOME", f.home)
	t.Setenv("GIT_DIR", f.repo+"/.git")
	t.Setenv("GIT_WORK_TREE", f.repo)
	t.Setenv("DOCKER_CONTEXT", "wrong")
	t.Setenv("COMPOSE_FILE", "wrong")
	t.Setenv("PRIVATE_MARKER", "do not inherit")
	must(os.Mkdir(f.home, 0700))
	var config struct{ Images map[string]map[string]string }
	must(json.Unmarshal(pins, &config))
	for name, images := range config.Images {
		write(f.home+"/"+name+".pin", []byte(images["linux/arm64"]))
	}
	write(f.home+"/sock", nil)
	real := isSocket
	isSocket = func(m os.FileMode) bool { return m.IsRegular() }
	t.Cleanup(func() { isSocket = real })
	write(f.home+"/settings.json", encode(map[string]string{"socket": f.home + "/sock", "docker": f.home + "/docker", "compose": f.home + "/compose"}))
	for n, s := range map[string]string{"docker": dockerStub, "compose": composeStub} {
		write(f.home+"/"+n, []byte(s))
		must(os.Chmod(f.home+"/"+n, 0700))
	}
	must(json.Unmarshal(pins, &inputs))
	inputs.Files = map[string]string{"baseline.yaml": hash(baseline), "semgrep-rules/test.yaml": hash([]byte("test"))}
	inputs.Notices = map[string]string{"LICENSE": hash([]byte("license"))}
	old := pins
	pins = encode(inputs)
	g := grace
	grace = 8 * time.Second
	t.Cleanup(func() { grace = g })
	q := quiet
	quiet = 5 * time.Millisecond
	t.Cleanup(func() { pins = old; quiet = q })
	store := f.home + "/rules/" + inputs.Revision
	write(store+"/test.yaml", []byte("test"))
	write(store+"/LICENSE", []byte("license"))
	write(f.home+"/sg", []byte(sg))

	write(f.home+"/probe", []byte(`{"SchemaVersion":2,"Results":[{"Type":"yarn","Target":"yarn.lock","Packages":[{"Name":"minimist","Version":"1.2.0"}],"Vulnerabilities":[{"VulnerabilityID":"CVE-2020-7598","PkgName":"minimist","InstalledVersion":"1.2.0"}]}]}`))
	f.metadata(1)
	write(f.home+"/tv", []byte(tv("p/yarn.lock", pkgA)))
	must(os.Symlink(os.Args[0], f.home+"/fake-osv"))
	for _, eco := range ecosystems {
		seedOSV(f.home, eco)
	}
	// Every lab starts with an independent copy of the same committed tree.
	if _, err := os.Stat(templateRepo); os.IsNotExist(err) {
		write(f.repo+"/yarn.lock", []byte("a@1:\n  version \"1\""))
		write(f.repo+"/.gitignore", []byte("/.ai-factory/\n"))
		write(f.repo+"/tests/a.js", []byte("committed"))
		for _, p := range []string{".env", "compose.yaml", "trivy.yaml", ".semgrepignore", ".trivyignore"} {
			write(f.repo+"/"+p, []byte("must stay out"))
		}
		f.git(t, "init", "-q")
		f.commit(t)
		must(os.CopyFS(templateRepo, os.DirFS(f.repo)))
	} else {
		must(os.CopyFS(f.repo, os.DirFS(templateRepo)))
	}
	write(f.repo+"/tests/a.js", []byte("dirty"))
	return f
}
func (f lab) commit(t *testing.T) {
	f.git(t, "add", "-A")
	f.git(t, "-c", "user.name=fixture", "-c", "user.email=t@example.invalid", "commit", "-qm", "test")
}
func (f lab) metadata(h int) {
	write(f.home+"/meta", encode(record{Version: 2, UpdatedAt: time.Now().Add(-time.Duration(h) * time.Hour)}))
}
func (f lab) scan(t *testing.T, want int, args ...string) result {
	t.Helper()
	code := execute(append([]string{"scan", "--project", f.repo}, args...))
	if code != want {
		t.Fatalf("code %d want %d", code, want)
	}
	files, _ := filepath.Glob(f.repo + "/.ai-factory/scans/*/result.json")
	if len(files) != 1 {
		t.Fatalf("results %v", files)
	}
	var r result
	must(json.Unmarshal(read(files[0]), &r))
	if r.Code != code || r.Schema != 2 {
		t.Fatal(r)
	}
	info, e := os.Stat(files[0])
	must(e)
	if info.Mode().Perm() != 0600 {
		t.Fatal("report permissions")
	}
	must(os.Rename(filepath.Dir(files[0]), f.home+"/report-"+filepath.Base(filepath.Dir(files[0]))))
	return r
}
func TestTrial(t *testing.T) {
	f := newLab(t)
	r := f.scan(t, 0)
	if !r.Dirty || r.Commit != f.git(t, "rev-parse", "HEAD") || r.Files != 1 || r.Updated.IsZero() {
		t.Fatal(r)
	}
	f.scan(t, 0)
	if string(read(f.home+"/events")) != "semgrep\nupdate\nfixture\ntrivy\nosv\nsemgrep\ntrivy\nosv\n" {
		t.Fatal("DB reuse/order")
	}
	must(os.Remove(f.home + "/db/complete"))
	f.scan(t, 0)
	if strings.Count(string(read(f.home+"/events")), "update") != 2 {
		t.Fatal("used partial DB")
	}
	for _, tc := range []struct {
		file, data string
		code       int
	}{
		{"sg", sg + "{}", 2}, {"sg", sg[:5], 2}, {"sg", strings.Replace(sg, "a.js", "b.js", 1), 2},
		{"sg", strings.Replace(sg, `"results":[]`, `"results":[{"check_id":"eval"}]`, 1), 1},
		{"sg", sg, 0}, {"tv", emptyTV + "[]", 2}, {"tv", emptyTV[:6], 2},
		{"tv", strings.NewReplacer("yarn.lock", "p/yarn.lock", `{"Name":"minimist","Version":"1.2.0"}`, pkgA).Replace(string(read(f.home + "/probe"))), 1}, {"tv", tv("p/yarn.lock", pkgA), 0}, {"fail", "", 2}, {"noimage", "", 3},
	} {
		write(f.home+"/"+tc.file, []byte(tc.data))
		f.scan(t, tc.code)
		if tc.file == "fail" {
			must(os.Remove(f.home + "/fail"))
		}
	}
}
func TestSelection(t *testing.T) {
	f := newLab(t)
	for _, p := range []string{".hidden/$a.py", "ignored.ts", "lib.mjs", "lib2.cjs", "lib.mts", "lib.cts", "go.mod", "node_modules/yarn.lock", "pkg/package.json", "yarn.lock", "bad\nname.js"} {
		write(f.repo+"/"+p, nil)
	}
	write(f.repo+"/tests/a.js", []byte("committed"))
	write(f.repo+"/hidden.py", []byte("ghp_"+strings.Repeat("a", 24)))
	must(os.Symlink("tests/a.js", f.repo+"/link.js"))
	f.commit(t)
	f.git(t, "update-index", "--add", "--cacheinfo", "160000,"+f.git(t, "rev-parse", "HEAD")+",sub")
	f.git(t, "-c", "user.name=a", "-c", "user.email=a@example.invalid", "commit", "-qm", "submodule")
	file := f.repo + "/.ai-factory/scan-exclude.json"
	write(file, []byte(`{"schema":1,"paths":{"ignored.ts":"generated"}}`))
	write(f.home+"/sg", []byte(strings.Replace(sg, `"scanned":[`, `"scanned":[".hidden/$a.py","lib.mjs","lib2.cjs",`, 1)))
	r := f.scan(t, 1)
	if len(r.Credentials) != 1 || r.Files != 4 || r.Exclusions["ignored.ts"] != "generated" || r.Missed[".mts"] != float64(1) || r.Missed[".cts"] != float64(1) {
		t.Fatal(r)
	}
	for _, p := range []string{"link.js", "sub", "go.mod", "node_modules/yarn.lock", "pkg/package.json", "yarn.lock"} {
		if r.Missed[p] == nil {
			t.Error(p)
		}
	}
	for _, s := range []string{"null", `{"schema":2,"paths":{}}`, `{"schema":1,"paths":{"tests/a.js":" "}}`, `{"schema":1,"paths":{".env":"ok"}}`} {
		write(file, []byte(s))
		f.scan(t, 3)
	}
}
func TestNoCoverage(t *testing.T) {
	f := newLab(t)
	f.git(t, "rm", "yarn.lock")
	f.commit(t)
	write(f.repo+"/.ai-factory/scan-exclude.json", []byte(`{"schema":1,"paths":{"tests/a.js":"generated"}}`))
	f.scan(t, 3)
}
func TestRules(t *testing.T) {
	f := newLab(t)
	path := f.home + "/rules/" + inputs.Revision + "/"
	write(path+"other", nil)
	if got := f.scan(t, 3).Engines["Semgrep"].Error; got != "rules missing or damaged, run factory-scan install" {
		t.Fatal(got)
	}
	must(os.Remove(path + "other"))
	write(path+"test.yaml", []byte("wrong"))
	f.scan(t, 3)
	must(os.Remove(path + "test.yaml"))
	f.scan(t, 3)
}
func TestUpdate(t *testing.T) {
	f := newLab(t)
	serveOSV(t, goodOSV)
	check := func(code int) {
		if execute([]string{"update-db"}) != code {
			t.Fatal(code)
		}
		_, e := os.Stat(f.home + "/db/complete")
		if (e == nil) != (code == 0) {
			t.Fatal("marker", e)
		}
	}
	check(0)
	write(f.home+"/small", nil)
	if execute([]string{"update-db", "--if-needed"}) != 0 {
		t.Fatal("current DB")
	}
	write(f.home+"/small", nil)
	check(3)
	must(os.Remove(f.home + "/small"))
	f.metadata(40)
	check(3)
	f.metadata(-1)
	check(3)
	f.metadata(0)
	write(f.home+"/probe", []byte(emptyTV))
	check(3)
}
func TestDBConsistency(t *testing.T) {
	r := sample()
	r.home = t.TempDir()
	d := r.home + "/db/"
	good := record{UpdatedAt: time.Now().Add(-time.Hour), Size: 1, Version: 2}
	write(d+"complete", nil)
	write(d+"db/trivy.db", []byte("a"))
	write(d+"last.json", encode(good))
	for _, item := range []record{
		{Version: 1, UpdatedAt: good.UpdatedAt},
		{Version: 2, UpdatedAt: good.UpdatedAt.Add(time.Minute)},
	} {
		write(d+"db/metadata.json", encode(item))
		if r.usable() {
			t.Fatal(item)
		}
	}
	write(d+"db/metadata.json", encode(good))
	for _, bad := range []record{{Version: 1, UpdatedAt: good.UpdatedAt, Size: 1}, {Version: 2, UpdatedAt: good.UpdatedAt, Size: 2}} {
		write(d+"last.json", encode(bad))
		if r.usable() {
			t.Fatal(bad)
		}
	}
}
func TestAge(t *testing.T) {
	r := sample()
	r.home = t.TempDir()
	d := r.home + "/db/"
	write(d+"db/trivy.db", []byte("a"))
	for _, tc := range []struct {
		age  int
		want bool
	}{{-1, false}, {23, true}, {25, false}, {30, false}} {
		now := time.Now()
		b := encode(record{UpdatedAt: now.Add(-time.Duration(tc.age) * time.Hour), Size: 1, Version: 2})
		write(d+"db/metadata.json", b)
		write(d+"last.json", b)
		write(d+"complete", nil)
		if r.usable() != tc.want {
			t.Fatal(tc)
		}
	}
}
func TestCheckPaths(t *testing.T) {
	f := newLab(t)
	const prefix = "AI_FACTORY_CHECK_"
	id := "20261230T123456123456Z-1234567890abcdef"
	t.Setenv(prefix+"RUN", id)
	scan := func(code int) {
		if execute([]string{"scan", "--project", f.repo}) != code {
			t.Fatal(code)
		}
	}
	scan(3)
	t.Setenv(prefix+"NAME", "scan")
	out := f.repo + "/.ai-factory/runs/" + id + "/checks/scan"
	t.Setenv(prefix+"OUT", f.repo)
	scan(3)
	t.Setenv(prefix+"OUT", out)
	must(os.MkdirAll(out, 0700))
	write(out+"/other", nil)
	scan(3)
	must(os.Remove(out + "/other"))
	must(os.Remove(out))
	must(os.Symlink(f.home, out))
	scan(3)
	must(os.Remove(out))
	must(os.Mkdir(out, 0700))
	must(os.Chmod(out, 0755))
	scan(3)
	must(os.Chmod(out, 0700))
	scan(0)
	must(os.RemoveAll(out))
	write(out+"/tracked", nil)
	f.git(t, "add", "-f", out+"/tracked")
	must(os.Remove(out + "/tracked"))
	scan(3)
}
func TestStale(t *testing.T) {
	f := newLab(t)
	base := f.home + "/runs/"
	must(os.Mkdir(base, 0700))
	write(base+"scan-1/dir/data", nil)
	write(base+"scan-2/dir/data", nil)
	l := lock(context.Background(), base+"scan-2/lock", syscall.LOCK_EX)
	defer l.Close()
	write(f.home+"/orphan", nil)
	f.scan(t, 0)
	if _, e := os.Stat(base + "scan-1"); !os.IsNotExist(e) {
		t.Fatal("dead folder")
	}
	if _, e := os.Stat(base + "scan-2/dir/data"); e != nil {
		t.Fatal("live folder")
	}
	if _, e := os.Stat(f.home + "/orphan"); !os.IsNotExist(e) {
		t.Fatal("orphan")
	}
	grace = time.Second
	write(f.home+"/stuck", nil)
	f.scan(t, 2)
	ls, e := os.ReadDir(base)
	must(e)
	if len(ls) != 2 {
		t.Fatal("run lost")
	}
	must(os.Remove(f.home + "/stuck"))
	f.scan(t, 0)
}
func TestTimeout(t *testing.T) {
	f := newLab(t)
	write(f.home+"/hang", nil)
	r := f.scan(t, 2, "--timeout", "2s")
	for _, e := range r.Engines {
		if e.Status != "failed" || e.Error != "the run stopped before this check finished" {
			t.Fatal(e)
		}
	}
	line := (&run{result: r}).line(2)
	if !strings.Contains(line, "code findings not checked") || !strings.Contains(line, "vulnerabilities not checked") {
		t.Fatal(line)
	}
	ls, e := os.ReadDir(f.home + "/runs")
	must(e)
	if len(ls) != 0 {
		t.Fatal("leftover")
	}
}

func TestSocketMode(t *testing.T) {
	if isSocket(0600) || !isSocket(os.ModeSocket|0600) {
		t.Error("socket validation")
	}
}

func TestNoRegistry(t *testing.T) {
	f := newLab(t)
	write(f.repo+"/tests/a.js", []byte("committed"))
	write(f.repo+"/X.PY", nil)
	write(f.repo+"/node_modules/p/package.json", nil)
	write(f.repo+"/node_modules/p/yarn.lock", []byte("nested@1:"))
	write(f.repo+"/sub/package.json", nil)
	write(f.repo+"/package.json", []byte("{}"))
	write(f.home+"/skip-tv", nil)
	write(f.home+"/skip-osv", nil)
	write(f.home+"/db", nil)
	write(f.home+"/inspect", nil)
	write(f.home+"/check-orphan", nil)
	f.git(t, "rm", "yarn.lock")
	f.commit(t)
	write(f.repo+"/.ai-factory/scan-exclude.json", []byte(`{"schema":1,"paths":{"old.js":"old"}}`))
	r := f.scan(t, 0)
	if r.Engines["Trivy"].Status != "not needed" || r.Engines["osv-scanner"].Status != "not needed" {
		t.Fatal(r.Engines)
	}
	if r.Missed["old.js"] != "unused exclusion" || r.Missed[".PY"] != float64(1) || r.Missed["sub/package.json"] != "no lock file" || r.Missed["node_modules/p/package.json"] != nil {
		t.Fatal(r)
	}
	write(f.repo+"/yarn.lock", []byte("  version: 1"))
	f.commit(t)
	f.scan(t, 2)
	write(f.repo+"/yarn.lock", []byte("app@workspace:.:\n  version: 1\nx@file:../x:\n  version: 1"))
	f.commit(t)
	r = f.scan(t, 0)
	if r.Missed["yarn.lock"] != "no registry packages" || len(r.Dependencies) != 0 {
		t.Fatal(r)
	}
	f.git(t, "rm", "tests/a.js")
	f.commit(t)
	f.scan(t, 3)
	if _, e := os.Stat(f.home + "/db.lock"); !os.IsNotExist(e) || string(read(f.home+"/events")) != "semgrep\nsemgrep\n" {
		t.Fatal("unneeded DB service")
	}
}
func TestPreflightFailure(t *testing.T) {
	f := newLab(t)
	f.scan(t, 0)
	write(f.home+"/docker.log", nil)
	must(os.WriteFile(f.home+"/compose", []byte("#!/no/such/interpreter\n"), 0700))
	if r := f.scan(t, 2); !strings.Contains(r.Engines["Semgrep"].Error, "no such file or directory") {
		t.Fatal(r.Engines)
	}
	must(os.WriteFile(f.home+"/compose", []byte(composeStub), 0700))
	write(f.home+"/offline", nil)
	if execute([]string{"scan", "--project", f.repo}) != 3 {
		t.Fatal("docker down")
	}
	dirs, e := os.ReadDir(f.home + "/runs")
	must(e)
	if len(dirs) != 0 || strings.Contains(string(read(f.home+"/docker.log")), "-aq") {
		t.Fatal("preflight cleanup")
	}
}
func TestEngineStatus(t *testing.T) {
	f := newLab(t)
	for _, name := range []string{"update", "fixture", "trivy", "semgrep"} {
		p := f.home + "/exit-" + name
		write(p, nil)
		if name == "fixture" || name == "update" {
			if execute([]string{"update-db"}) != 3 {
				t.Fatal(name)
			}
			info, e := os.Stat(f.home + "/update-error.txt")
			must(e)
			if info.Mode().Perm() != 0600 || string(read(f.home+"/update-error.txt")) != name+" failed\n" {
				t.Fatal(name)
			}
		} else {
			f.scan(t, 2)
		}
		must(os.Remove(p))
	}
	write(f.home+"/clash", nil)
	if execute([]string{"scan", "--project", f.repo}) != 2 {
		t.Fatal("result publication failed open")
	}
}
func TestAgeAfterDownload(t *testing.T) {
	f := newLab(t)
	f.metadata(30)
	f.scan(t, 3)
	if strings.Count(string(read(f.home+"/events")), "update") != 1 {
		t.Fatal("download count")
	}
}
func TestDirectoryModes(t *testing.T) {
	f := newLab(t)
	base := f.repo + "/.ai-factory/scans"
	must(os.MkdirAll(base, 0755))
	for _, mode := range []os.FileMode{0755, 0775} {
		must(os.Chmod(base, mode))
		if mode == 0755 {
			f.scan(t, 0)
		} else if execute([]string{"scan", "--project", f.repo}) != 3 {
			t.Fatal("writable parent")
		}
	}
}

func TestDiagnostics(t *testing.T) {
	f := newLab(t)
	capture := func(want int, part string, fn func() int) {
		t.Helper()
		file, e := os.CreateTemp(t.TempDir(), "stderr")
		must(e)
		defer file.Close()
		prev := os.Stderr
		os.Stderr = file
		defer func() { os.Stderr = prev }()
		code := fn()
		msg := string(read(file.Name()))
		if code != want || !strings.Contains(msg, part) {
			t.Fatal(code, part, msg)
		}
	}
	scan := func() int { return execute([]string{"scan", "--project", f.repo}) }
	write(f.home+"/sg", []byte(strings.Replace(sg, `"errors":[]`, `"errors":[{"type":"Syntax","path":"a.py","message":"secret"}]`, 1)))
	capture(3, "project root required", func() int { return execute([]string{"scan", "--project", f.repo + "/tests"}) })
	capture(2, `"Syntax" at "a.py"`, scan)
	capture(2, "tests/a.js", func() int { return guard(func() { sample().semgrep([]byte(strings.Replace(sg, "a.js", "b.js", 1))) }) })
	capture(2, "pkg/yarn.lock", func() int { return guard(func() { sample().readLock("pkg/yarn.lock", []byte("broken")) }) })
	r := sample()
	r.Locks["pkg/yarn.lock"] = r.readLock("pkg/yarn.lock", []byte("missing@1:\n  version \"1\""))
	capture(2, `"missing" in "pkg/yarn.lock"`, func() int { return guard(func() { r.trivy([]byte(emptyTV), false) }) })
	file := f.repo + "/.ai-factory/scan-exclude.json"
	for _, p := range []string{"unsupported.txt", "../bad.ts", "nested/.git/f.js", "a.py"} {
		reason := "generated"
		if p == "a.py" {
			reason = " "
		}
		write(file, encode(map[string]any{"schema": 1, "paths": map[string]string{p: reason}}))
		capture(3, p, scan)
	}
	write(f.home+"/db/last.json", nil)
	capture(3, "last.json accepts", func() int { return execute([]string{"update-db"}) })
}

func TestActualCoverage(t *testing.T) {
	f := newLab(t)
	write(f.repo+"/tests/a.js", []byte("committed"))
	write(f.repo+"/yarn.lock", []byte("? a@npm:1\n:\n  version: 1\n"))
	f.commit(t)
	if r := f.scan(t, 0); r.Dirty || len(r.Dependencies) != 0 || r.Missed["yarn.lock#1#a"] != "entry not read by Trivy" {
		t.Fatal(r)
	}
	warning := strings.Replace(sg, `"errors":[]`, `"errors":[{"type":"Other syntax error","level":"warn","path":"/src/tests/a.js","code":2}]`, 1)
	write(f.home+"/sg", []byte(warning))
	if r := f.scan(t, 3); r.Files != 0 || r.Missed["tests/a.js"] != "not read by Semgrep" || len(r.Partly) != 0 {
		t.Fatal(r)
	}
	write(f.repo+"/yarn.lock", []byte("a@1:\n  version: 1"))
	f.commit(t)
	if r := f.scan(t, 0); r.Files != 0 || len(r.Dependencies) != 1 {
		t.Fatal(r)
	}
	f.git(t, "rm", "tests/a.js")
	write(f.repo+"/yarn.lock", nil)
	f.commit(t)
	f.scan(t, 3)
	write(f.repo+"/yarn.lock", []byte("a@1:\n  version \"1\""))
	write(f.home+"/sg", []byte(strings.Replace(sg, `"/src/tests/a.js"`, "", 1)))
	write(f.home+"/lock-only", nil)
	f.commit(t)
	if r := f.scan(t, 0); r.Engines["Semgrep"].Status != "not needed" {
		t.Fatal(r.Engines)
	}
	if strings.Count(string(read(f.home+"/events")), "semgrep") != 3 {
		t.Fatal("Semgrep on locks")
	}
}

func TestPartialScan(t *testing.T) {
	for _, tc := range []struct {
		cause, failed string
		code          int
	}{
		{"skip-sg", "Semgrep", 3}, {"skip-tv", "Trivy", 3}, {"skip-osv", "osv-scanner", 3},
		{"crash-semgrep", "Semgrep", 2}, {"crash-trivy", "Trivy", 2}, {"crash-osv", "osv-scanner", 2},
		{"sg", "Semgrep", 2}, {"tv", "Trivy", 2}, {"mutation", "osv-scanner", 2},
		{"missing-pair", "Trivy", 2}, {"omitted", "Semgrep", 2}, {"exit-update", "Trivy", 3}, {"mixed", "Trivy Semgrep", 3}, {"noimage", "Semgrep Trivy osv-scanner", 3},
	} {
		t.Run(tc.cause, func(t *testing.T) {
			f := newLab(t)
			write(f.home+"/sg", []byte(strings.Replace(sg, `"results":[]`, `"results":[{"check_id":"eval"}]`, 1)))
			write(f.home+"/tv", []byte(strings.NewReplacer("yarn.lock", "p/yarn.lock", "minimist", "a", "1.2.0", "1").Replace(string(read(f.home+"/probe")))))
			write(f.home+"/mutation", []byte("fallback"))
			if tc.cause == "missing-pair" {
				write(f.home+"/tv", []byte(strings.Replace(string(read(f.home+"/tv")), `"Version":"1"`, `"Version":"2"`, 1)))
			} else if tc.cause == "omitted" {
				write(f.home+"/sg", []byte(strings.Replace(string(read(f.home+"/sg")), "a.js", "b.js", 1)))
			} else if tc.cause == "exit-update" {
				write(f.home+"/exit-update", nil)
			} else if tc.cause == "mixed" {
				write(f.home+"/skip-tv", nil)
				write(f.home+"/crash-semgrep", nil)
			} else {
				write(f.home+"/"+tc.cause, []byte("short"))
			}
			out := os.Stdout
			log, err := os.CreateTemp(t.TempDir(), "stdout")
			must(err)
			defer log.Close()
			os.Stdout = log
			defer func() { os.Stdout = out }()
			r := f.scan(t, tc.code)
			if strings.HasPrefix(tc.cause, "crash-") {
				paths, _ := filepath.Glob(f.home + "/report-*/" + strings.TrimPrefix(tc.cause, "crash-") + ".stderr")
				if len(paths) != 1 || !strings.Contains(string(read(paths[0])), "image\033 failed") {
					t.Fatal(paths)
				}
			}
			report := string(read(log.Name()))
			lines := strings.Split(strings.TrimSpace(report), "\n")
			if len(lines) != 1+len(strings.Fields(tc.failed)) || strings.Contains(report, "CLEAN") || strings.Contains(report, "FINDINGS") || len(r.Engines) != 3 {
				t.Fatal(report, r)
			}
			for _, name := range []string{"Semgrep", "Trivy", "osv-scanner"} {
				e := r.Engines[name]
				if strings.Contains(tc.failed, name) {
					if e.Status != "failed" || e.Error == "" || !strings.Contains(report, "\n"+name+" did not run: "+e.Error+"\n") {
						t.Fatal(report, r.Engines)
					}
					if tc.cause == "exit-update" && !strings.HasSuffix(e.Error, "update failed") {
						t.Fatal(e)
					}
					if tc.cause == "skip-sg" && !strings.HasSuffix(e.Error, "image unavailable") {
						t.Fatal(e)
					}
					if strings.HasPrefix(tc.cause, "crash") && !strings.HasSuffix(e.Error, "image  failed") {
						t.Fatal(e)
					}
				} else if e.Status != "ok" || e.Error != "" {
					t.Fatal(r.Engines)
				}
			}
			if strings.Contains(tc.failed, "Semgrep") {
				if r.Files+r.Findings != 0 || !strings.Contains(lines[0], "code findings not checked") {
					t.Fatal(report, r)
				}
			} else if r.Files != 1 || r.Findings != 1 || !strings.Contains(lines[0], "1 code findings") {
				t.Fatal(report, r)
			}
			if tc.cause == "skip-sg" {
				if files, _ := filepath.Glob(f.home + "/report-*/semgrep.stderr"); len(files) != 1 || string(read(files[0])) != "image unavailable\n" {
					t.Fatal(files)
				}
			}
			if strings.HasPrefix(tc.cause, "skip-") && !strings.Contains(r.Engines[tc.failed].Error, "image missing, run docker pull ") {
				t.Fatal(report)
			}
			if strings.Contains(tc.failed, "Trivy") && !strings.Contains(tc.failed, "osv-scanner") && !strings.Contains(report, "1 from OSV, Trivy did not run") {
				t.Fatal(report)
			}
			if tc.cause == "noimage" {
				if len(r.Dependencies) != 0 || !strings.Contains(lines[0], "vulnerabilities not checked") {
					t.Fatal(report, r)
				}
			} else {
				want := 2
				if strings.Contains(tc.failed, "Trivy") || strings.Contains(tc.failed, "osv-scanner") {
					want = 1
				}
				if len(r.Dependencies) != 1 || r.Vulnerabilities != want || !strings.Contains(lines[0], fmt.Sprintf("%d vulnerabilities", want)) {
					t.Fatal(report, r)
				}
				if !strings.Contains(tc.failed, "osv-scanner") && (len(r.Only) != 1 || !strings.Contains(string(encode(r.Only)), "GHSA-test")) {
					t.Fatal(r.Only)
				}
			}
		})
	}
}
func TestServiceDiagnostic(t *testing.T) {
	for _, line := range []string{"password=hunter2", "Bearer abc", "ghp_" + strings.Repeat("a", 21), "PASSWD=abc"} {
		if diagnostic("", tail(line)) != ": [redacted]" {
			t.Fatal("secret exposed")
		}
	}
	for line, want := range map[string]string{
		"token": "token",
		"\033[31merror\033[0m: password='two words' here": "error: [redacted] here",
		"https://a:b@example.test":                        "https[redacted]example.test",
		"https://user:pass@host/path":                     "https[redacted]host/path",
		"https://host/token?scope=abc":                    "https://host/token?scope=abc",
		"image@sha256:" + strings.Repeat("a", 64):         "image@sha256:aaaaaaaaaaaa…",
		"/some/long/project/path/with/several/components": "/some/long/project/path/with/several/components",
	} {
		if got := diagnostic("error", tail(line)); got != "error: "+want {
			t.Error(got)
		}
	}
	if got := diagnostic("", tail("first\n"+strings.Repeat("é ", 170)+"\n  ")); len([]rune(got)) != 302 {
		t.Fatal(got)
	}
}

func TestStoppedReport(t *testing.T) {
	f := newLab(t)
	write(f.home+"/clash", nil)
	write(f.home+"/compose", []byte(strings.Replace(composeStub, "result.json", "semgrep.json", 1)))
	r := f.scan(t, 2)
	if r.Engines["Semgrep"].Status != "failed" || r.Engines["Trivy"].Status != "failed" || r.Engines["osv-scanner"].Status != "failed" || string(read(f.home+"/events")) != "semgrep\n" {
		t.Fatal(r.Engines)
	}
}

func TestRejectedAnswer(t *testing.T) {
	f := newLab(t)
	write(f.home+"/note", nil)
	answer := strings.Replace(sg, "a.js", "b.js", 1)
	write(f.home+"/sg", []byte(strings.Replace(answer, `"errors":[]`, `"errors":[{"type":"Timeout","level":"warn","path":"tests/a.js"}]`, 1)))
	r := f.scan(t, 2)
	msg := r.Engines["Semgrep"].Error
	if !strings.Contains(msg, "scan-exclude.json") || strings.Contains(msg, "0 findings") || r.Files != 0 || len(r.Partly) != 0 {
		t.Fatal(msg, r.Files, r.Partly)
	}
}

func TestMissingMatcherImages(t *testing.T) {
	f := newLab(t)
	write(f.home+"/skip-tv", nil)
	write(f.home+"/skip-osv", nil)
	must(os.Remove(f.home + "/osv/npm.json"))
	sources["npm"] = "http://invalid"
	r := f.scan(t, 3)
	if string(read(f.home+"/events")) != "semgrep\n" || len(r.OSV) != 0 || !strings.Contains(r.Engines["osv-scanner"].Error, "image missing") {
		t.Fatal(r.Engines, r.OSV)
	}
	report := updateOutput(t, 3)
	if !strings.Contains(report, "npm failed: image missing, run docker pull") || strings.Contains(report, "invalid OSV address") || string(read(f.home+"/events")) != "semgrep\n" {
		t.Fatal(report)
	}
}

func TestArchiveFailures(t *testing.T) {
	f := newLab(t)
	write(f.repo+"/requirements.txt", []byte("jinja2==2.10\n"))
	f.commit(t)
	for _, name := range []string{"npm", "PyPI"} {
		must(os.Remove(f.home + "/osv/" + name + ".json"))
		sources[name] = "http://invalid"
	}
	r := f.scan(t, 3)
	msg := r.Engines["osv-scanner"].Error
	if !strings.Contains(msg, "for npm:") || !strings.Contains(msg, "for PyPI:") || strings.Count(msg, "factory-scan update-db") != 1 {
		t.Fatal(msg)
	}
}

func TestFailedAge(t *testing.T) {
	r := sample()
	r.Updated = time.Now().Add(-36 * time.Hour)
	r.Engines = map[string]engineStatus{"Trivy": {Status: "failed"}}
	if strings.Contains(r.line(3), "hours old") {
		t.Fatal(r.line(3))
	}
}
