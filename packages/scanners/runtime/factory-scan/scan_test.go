package main

import (
	"os"
	"os/exec"
	"testing"

	"context"
	"encoding/json"
	"path/filepath"
	"strings"
	"syscall"
	"time"
)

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
case "$1" in
 info) echo "aarch64 6" ;;
 image) [ ! -e "$HOME/noimage" ] ;;
 ps)
 if [ "$2" = "-a" ]; then
 if [ -f "$HOME/orphan" ]; then echo scan-999; fi
 elif [ -e "$HOME/stuck" ]; then case "$*" in *factory-scan.run=scan-999) echo stuck;; *) [ -e "$HOME/orphan" ] || echo stuck;; esac
 elif [ -e "$HOME/orphan" ]; then
 case "$*" in *factory-scan.run=scan-999) echo abandoned;; esac
 fi;;
 rm)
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
echo "$6" >> "$HOME/events"
case "$6" in
 update)
 mkdir -p "$HOME/db/db"
 n=100000001
 [ ! -f "$HOME/small" ] || n=50000000
 dd if=/dev/zero of="$HOME/db/db/trivy.db" bs=1 count=1 seek="$n" 2>/dev/null
 cp "$HOME/meta" "$HOME/db/db/metadata.json";;
 fixture)
 grep -q 'minimist' fixture/yarn.lock
 cat "$HOME/probe";;
 trivy)
 [ -f "$HOME/db/complete" ]
 cat "$HOME/tv";;
 semgrep)
 [ -f src/tests/a.js ]
 grep -q committed src/tests/a.js
 for file in .env compose.yaml trivy.yaml .semgrepignore .trivyignore hidden.py omitted.js ignored.ts; do
 [ ! -e "src/$file" ] || exit 9
 done
 if [ -e "$HOME/hang" ];then touch "$HOME/started";exec sleep 30;fi
 if [ -e "$HOME/fail" ];then echo private >&2;exit 7;fi
 cat "$HOME/sg";;
 *) exit 6;;
esac
`

func newLab(t *testing.T) lab {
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
	q := quiet
	quiet = 5 * time.Millisecond
	t.Cleanup(func() { pins = old; quiet = q })
	store := f.home + "/rules/" + inputs.Revision
	write(store+"/test.yaml", []byte("test"))
	write(store+"/LICENSE", []byte("license"))
	write(f.home+"/sg", []byte(sg))
	write(f.home+"/tv", []byte(emptyTV))
	write(f.home+"/probe", []byte(`{"SchemaVersion":2,"Results":[{"Type":"yarn","Target":"yarn.lock","Packages":[{"Name":"minimist","Version":"1.2.0"}],"Vulnerabilities":[{"VulnerabilityID":"CVE-2020-7598","PkgName":"minimist","InstalledVersion":"1.2.0"}]}]}`))
	f.metadata(30)
	write(f.repo+"/.gitignore", []byte("/.ai-factory/\n"))
	write(f.repo+"/tests/a.js", []byte("committed"))
	for _, p := range []string{".env", "compose.yaml", "trivy.yaml", ".semgrepignore", ".trivyignore"} {
		write(f.repo+"/"+p, []byte("must stay out"))
	}
	f.git(t, "init", "-q")
	f.commit(t)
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
	if string(read(f.home+"/events")) != "update\nfixture\ntrivy\nsemgrep\ntrivy\nsemgrep\n" {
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
		{"tv", string(read(f.home + "/probe")), 1}, {"tv", emptyTV, 0}, {"fail", "", 2}, {"noimage", "", 3},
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
	for _, p := range []string{".hidden/$a.py", "ignored.ts", "lib.mjs", "lib2.mjs", "go.mod", "node_modules/yarn.lock", "pkg/package.json", "yarn.lock", "bad\nname.js"} {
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
	write(f.home+"/sg", []byte(strings.Replace(sg, `"scanned":[`, `"scanned":[".hidden/$a.py",`, 1)))
	r := f.scan(t, 1)
	if len(r.Credentials) != 1 || r.Files != 2 || r.Exclusions["ignored.ts"] != "generated" || r.Missed[".mjs"] != float64(2) {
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
	write(f.repo+"/.ai-factory/scan-exclude.json", []byte(`{"schema":1,"paths":{"tests/a.js":"generated"}}`))
	f.scan(t, 3)
}
func TestRules(t *testing.T) {
	f := newLab(t)
	path := f.home + "/rules/" + inputs.Revision + "/"
	write(path+"other", nil)
	f.scan(t, 3)
	must(os.Remove(path + "other"))
	write(path+"test.yaml", []byte("wrong"))
	f.scan(t, 3)
	must(os.Remove(path + "test.yaml"))
	f.scan(t, 3)
}
func TestUpdate(t *testing.T) {
	f := newLab(t)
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
	check(3)
	must(os.Remove(f.home + "/small"))
	f.metadata(40)
	check(3)
	f.metadata(-1)
	check(3)
	f.metadata(20)
	write(f.home+"/probe", []byte(emptyTV))
	check(3)
}
func TestAge(t *testing.T) {
	r := sample()
	r.home = t.TempDir()
	d := r.home + "/db/"
	write(d+"db/trivy.db", []byte("a"))
	for _, tc := range []struct {
		age, checked int
		want         bool
	}{{-1, 1, false}, {23, 7, true}, {30, 1, true}, {30, 7, false}, {73, 1, false}} {
		now := time.Now()
		b := encode(record{UpdatedAt: now.Add(-time.Duration(tc.age) * time.Hour), Checked: now.Add(-time.Duration(tc.checked) * time.Hour), Size: 1, Version: 2})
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
	f.scan(t, 2, "--timeout", "2s")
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
