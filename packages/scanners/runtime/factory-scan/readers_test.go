package main

import (
	"fmt"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

const mod = "go.mod"
const cargoFile = "Cargo.lock"
const pipFile = "requirements.txt"
const crate = `[[package]]
name = "time"
version = "0.1.42"
`
const registry = `source = "registry+https://example.invalid"
`
const pinned = "django==3.2.0"

type lockCase struct {
	input, required, gaps string
}

func checkReader(t *testing.T, file, kind string, cases []lockCase) {
	t.Helper()
	for i, tc := range cases {
		r := sample()
		l := r.readLock("dev/"+file, []byte(tc.input))
		want := map[pair]bool{}
		for _, s := range strings.Fields(tc.required) {
			name, v, _ := strings.Cut(s, "@")
			want[pair{name, v}] = true
		}
		var reasons []string
		for k, v := range r.Missed {
			if !strings.HasPrefix(k, "dev/"+file) {
				t.Error(k)
			}
			reasons = append(reasons, v.(string))
		}
		slices.Sort(reasons)
		if l.kind != kind || !maps.Equal(l.required, want) || strings.Join(reasons, ",") != tc.gaps {
			t.Errorf("%s case %d got %s %v %v want %v %s", file, i, l.kind, l.required, reasons, want, tc.gaps)
		}
	}
}

func TestGoReader(t *testing.T) {
	const header = "module example.invalid/sum\ngo 1.27.0\ntoolchain go1.27.4\n"
	const req = "require example.invalid/alpha v1.2.3\n"
	const block = "require (\n example.invalid/Bravo v0.4.0 // indirect\n example.invalid/gamma v0.0.0-20200101000000-abcdef012345 // indirect\n)"
	const gamma = "example.invalid/gamma@v0.0.0-20200101000000-abcdef012345"
	checkReader(t, mod, "gomod", []lockCase{
		{header + req + block, "example.invalid/alpha@v1.2.3 example.invalid/Bravo@v0.4.0 " + gamma, ""},
		{header, "", "no external packages"},
		{req + "\ngo 1.16", "example.invalid/alpha@v1.2.3", "indirect modules not checked (go below 1.17)"},
		{req + "require b v1.0.0 //indirect; reason\nrequire c v2.0.0 // indirect note\nrequire d v1.0.0 // indirectly", "example.invalid/alpha@v1.2.3 d@v1.0.0", "indirect modules not checked (go below 1.17)"},
		{req + block, "example.invalid/alpha@v1.2.3", "indirect modules not checked (go below 1.17)"},
		{req + block + "\ngo 1.16.9", "example.invalid/alpha@v1.2.3", "indirect modules not checked (go below 1.17)"},
		{block + "\ngo 1.17", "example.invalid/Bravo@v0.4.0 " + gamma, ""},
		{header + req + "require example.invalid/alpha v1.4.0", "", "duplicate require"},
		{header + "module x y\ntoolchain x\ntool\ngodebug key\nignore\nexclude a\nretract [v1,\n" + req, "example.invalid/alpha@v1.2.3", ""},
		{header + req + "replace example.invalid/alpha => ../local", "", "replaced module"},
		{header + req + block + "\nreplace (\n example.invalid/alpha => ../local\n example.invalid/Bravo v0.4.0 => example.invalid/fork v0.5.0\n)", gamma, "replaced module,replaced module"},
		{header + "replace a v1.2.1 => ./b\nrequire a v1.2.0", "a@v1.2.0", ""},
		{header + "replace a v1.2.0 => ./b\nrequire a v1.2.0", "", "replaced module"},
		{`module "x.invalid/q"
go 1.24
toolchain go1.24.1
tool x.invalid/t/cmd
require (
 "x.invalid/a" v1.0.0
 x.invalid/b v1.2.0
 x.invalid/t v1.0.0 // indirect
)
replace x.invalid/b v1.0.0 => ../b
exclude x.invalid/a v0.9.0
retract [v0.1.0, v0.2.0]`, "x.invalid/a@v1.0.0 x.invalid/b@v1.2.0 x.invalid/t@v1.0.0", ""},
		{"go 1.17\n// comment\nrequire `a` \"v1.0.0\" // indirect\nretract v1.1.0\ngodebug default=go1.23\nignore ./test", "a@v1.0.0", ""},
	})
	for op, value := range map[string]string{"tool": "a/b", "godebug": "x=1", "ignore": "./out", "retract": "[v1.0.0,v1.1.0]", "exclude": "a v2.0.0"} {
		checkReader(t, mod, "gomod", []lockCase{{header + req + op + " (\n" + value + "\n)", "example.invalid/alpha@v1.2.3", ""}})
	}
}
func TestCargoReader(t *testing.T) {
	const local = `[[package]]
name = "probe"
version = "0.1.0"
`
	const v4 = "version = 4\n"
	checkReader(t, cargoFile, "cargo", []lockCase{
		{"\ufeff" + v4 + crate + registry + "dependencies=[\"a\" \"b\"]", "time@0.1.42", ""},
		{v4 + crate + registry + "replace = \"other 1.0.0 (registry+https://example.invalid)\"", "", "local or git package"},
		{v4 + local, "", "local or git package"},
		{"# header\nversion=3\n" + local + "dependencies = [\"time\"]\n" + crate + registry + "checksum = \"0000\"", "time@0.1.42", "local or git package"},
		{v4 + local + `dependencies = [
 "time 0.1.42",
 "time 0.1.45",
]
` + crate + registry + strings.Replace(crate, "42", "45", 1) + registry, "time@0.1.42 time@0.1.45", "local or git package"},
		{v4 + crate + `source = "git+https://example.invalid/repo#abc" # comment
` + local, "", "local or git package,local or git package"},
		{v4 + crate + `source = "sparse+https://example.invalid/"
dependencies = ["a", "b"]
[[patch.unused]]
name="unused"
version="1"
[metadata]
"checksum old" = "abc"`, "time@0.1.42", ""},
	})
}
func TestPipReader(t *testing.T) {
	checkReader(t, pipFile, "pip", []lockCase{
		{"  # foo \\\n" + pinned + " \\\n  # bar \\\na==2", "django@3.2.0 a@2", ""},
		{"-i https://example.invalid\n-f dir\n--prefer-binary\n-x\n-r\n-c\n-e", "", "option,option,option,option,option,option,option"},
		{"a @ https://example.invalid/a ; python_version > '3'\nb @ https://example.invalid/b --hash=sha256:1234", "", "local or url,local or url"},
		{"\ufeff" + pinned + "\r\nflask==1.0\r\n", "django@3.2.0 flask@1.0", ""},
		{pinned + "\nprobe-kit==1.0.0\nrequests>=2\nflask", "django@3.2.0 probe-kit@1.0.0", "not pinned,not pinned"},
		{pinned + "\n-r other.txt\n-c pins.txt\n--constraint=a\n--requirement b", "django@3.2.0", "include,include,include,include"},
		{pinned + " \\\n --hash=sha256:aaaa \\\n --hash=sha256:bbbb\nflask==1.0", "django@3.2.0 flask@1.0", ""},
		{`# note
django == 3.2.0  # c
flask[async]==1.0 ; python_version > "3.8"
requests==2.*
click===8.0.0
pyyaml ~= 5.0
jinja2==2.10,<3`, "django@3.2.0 flask@1.0", "not pinned,not pinned,not pinned,not pinned"},
		{`Probe__Kit.Name[test,dev]==1.2.0
-e ./local
probe-url @ https://example.invalid/file.whl
https://example.invalid/file#egg=x
../local
--editable=.
--index-url https://example.invalid`, "probe-kit-name@1.2.0", "local or url,local or url,local or url,local or url,local or url,option"},
		{"a==1.2+cpu\nb==1!2.3rc1\nc!=1\nd>2\ne<=4\nf<3", "a@1.2+cpu b@1!2.3rc1", "not pinned,not pinned,not pinned,not pinned"},
	})
}

func TestBadReader(t *testing.T) {
	for file, lines := range map[string][]string{
		mod:       {"go bad", "unknown data", "require (\na v1.0", "replace (", "require a", "require a v1 extra", "replace a =>", "require \"a v1", ")", "require (\nrequire (", "replace a garbage => ./b"},
		cargoFile: {"version=4\n" + crate + "dependencies=[\"x]", "version = 2", "version=4\n[[package]]", "version=3\n[[package]]\nname=\"a\"", "version=3\n[[package]]\nversion=\"1\"", "version=4\n" + crate + "version=\"1\"", "version=4\n" + crate + "name=\"x\"", "version=4\n" + crate + "dependencies=[\n\"a\",", "version=3\n" + crate + "source=\"other\"", "version=3\n" + crate + "source=\"git+\"", "version=4\n" + crate + registry + "garbage!"},
		pipFile:   {"a==", "a==1 \\", "a==1 --hash=", "a[]==1", "a==1;", "a @", "a==1\nb==1,,<2", "abc nonsense"},
	} {
		for _, data := range lines {
			assertUnreadable(t, file, data)
		}
	}
	for file, start := range map[string]string{mod: "require a v1.0.0", cargoFile: "version=4\n" + crate + registry, pipFile: pinned} {
		assertUnreadable(t, file, start+"\nprivate!secret")
	}
}
func assertUnreadable(t *testing.T, file, data string) {
	t.Helper()
	defer func() {
		f, ok := recover().(failure)
		if !ok || f.code != 2 || !strings.Contains(f.reason, file) || !strings.Contains(f.reason, "line ") || strings.Contains(f.reason, "secret") {
			t.Errorf("%s accepted or wrong error for %q: %v", file, data, f)
		}
	}()
	sample().readLock(file, []byte(data))
}
func TestCommittedModules(t *testing.T) {
	for _, path := range []string{"go.mod", "../../../storage/runtime/storage/go.mod", "../../../../runtime/dashboard/go.mod", "../../../../runtime/web-to-md/go.mod"} {
		if _, err := os.Stat(path); os.IsNotExist(err) && path != "go.mod" {
			continue
		}
		sample().readLock(path, read(path))
	}
}

func reportFor(file, kind, packages string) string {
	return strings.Replace(tv("p/"+file, packages), `"Type":"yarn"`, fmt.Sprintf(`"Type":%q`, kind), 1)
}
func TestReaderEvidence(t *testing.T) {
	for _, tc := range []struct{ file, kind, data, name, v string }{
		{mod, "gomod", "require a v1.0.0", "a", "v1.0.0"},
		{cargoFile, "cargo", "version = 4\n" + crate + registry + strings.Replace(crate, "42", "45", 1) + registry, "time", "0.1.42"},
		{pipFile, "pip", "probe-kit-name==1.2.0", "Probe_Kit.Name", "1.2.0"},
	} {
		r := sample()
		r.Locks[tc.file] = r.readLock(tc.file, []byte(tc.data))
		row := fmt.Sprintf(`{"Name":%q,"Version":%q}`, tc.name, tc.v)
		report := reportFor(tc.file, tc.kind, row)
		want := 0
		if tc.kind == "cargo" {
			want = 2
		}
		if guard(func() { r.trivy([]byte(report), false) }) != want {
			t.Fatal(tc.file)
		}
		if want == 2 {
			r.trivy([]byte(reportFor(tc.file, tc.kind, row+","+strings.Replace(row, "42", "45", 1))), false)
		}
		if guard(func() { r.trivy([]byte(reportFor(tc.file, "other", row)), false) }) != 2 {
			t.Fatal(tc.file)
		}
	}
}
func TestReaderStage(t *testing.T) {
	f := newLab(t)
	must(os.Remove(f.repo + "/yarn.lock"))
	must(os.Remove(f.repo + "/tests/a.js"))
	write(f.home+"/lock-only", nil)
	write(f.repo+"/go.mod", []byte("go 1.17\nrequire a v1.0.0"))
	write(f.repo+"/go.sum", []byte("broken"))
	write(f.repo+"/Cargo.lock", []byte("version=3\n"+crate+registry))
	write(f.repo+"/Cargo.toml", []byte("broken"))
	write(f.repo+"/dev/requirements.txt", []byte(pinned))
	write(f.repo+"/other/go.mod", []byte("module x"))
	write(f.repo+"/other/requirements.txt", []byte("-r x"))
	write(f.repo+"/poetry.lock", nil)
	locks := strings.Fields("Pipfile.lock pdm.lock bun.lock bun.lockb npm-shrinkwrap.json go.work gradle.lockfile packages.lock.json requirements-dev.txt dev-requirements.txt")
	for _, p := range locks {
		write(f.repo+"/dev/"+p, nil)
	}
	f.commit(t)
	a := reportFor(mod, "gomod", `{"Name":"a","Version":"v1.0.0"}`)
	b := reportFor(cargoFile, "cargo", `{"Name":"time","Version":"0.1.42"}`)
	c := reportFor("dev/"+pipFile, "pip", `{"Name":"django","Version":"3.2.0"}`)
	write(f.home+"/tv", []byte(combine(combine(a, b), c)))
	r := f.scan(t, 1)
	if len(r.Only) != 1 || r.Only[0].Lock != cargoFile {
		t.Fatal(r.Only)
	}
	if !slices.Equal(r.Dependencies, []string{cargoFile, "dev/" + pipFile, mod}) || r.Missed["poetry.lock"] != "unsupported lock" || r.Missed["other/go.mod"] != "no external packages" || len(r.Missed) != 4+len(locks) {
		t.Fatal(r)
	}
	for _, p := range locks {
		if r.Missed["dev/"+p] != "unsupported lock" {
			t.Error(p)
		}
	}
	for _, p := range []string{"go.mod", "Cargo.lock", "requirements.txt", "go.sum", "Cargo.toml", "requirements-dev.txt", "Go.mod", "cargo.lock", "Requirements.txt"} {
		if lockName(filepath.Base(p)) != (p == mod || p == cargoFile || p == pipFile) {
			t.Error(p)
		}
	}
}
