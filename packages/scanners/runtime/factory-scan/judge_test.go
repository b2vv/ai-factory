package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"reflect"
	"strings"
	"testing"
)

func sample() *run {
	r := &run{ctx: context.Background()}
	r.Missed = map[string]any{}
	r.Sources = map[string]bool{"tests/a.js": true}
	r.Locks = map[string]*lockfile{}
	return r
}
func TestPins(t *testing.T) {
	must(json.Unmarshal(pins, &inputs))
	if hash(pins) != "5eabd12e0d51367f5743c70c5df5218267e3112459dcd9ba1b05be7aa7a51391" || len(inputs.Files) != 543 || hash(baseline) != inputs.Files["baseline.yaml"] {
		t.Fatal("rules drift")
	}
}
func TestMounts(t *testing.T) {
	r := sample()
	r.dir = t.TempDir() + "/$run"
	r.home = "/db$dir"
	r.id = "scan-123"
	r.cpus = 4
	r.Images = map[string]string{"semgrep": "sg", "trivy": "tv"}
	for name, want := range map[string]string{
		"semgrep": `{"name":"scan-123","services":{"semgrep":{"cap_drop":["ALL"],"command":["scan","--oss-only","--disable-nosem","--config","/rules","--metrics","off","--disable-version-check","--no-git-ignore","--x-ignore-semgrepignore-files","--max-target-bytes","10485760","--json","/src","--timeout","30"],"cpus":4,"entrypoint":["semgrep"],"environment":{"DD_SERVICE":"","DOCKER_OTEL_RESOURCE_ATTRIBUTES":"","HOME":"/tmp","PYTHONIOENCODING":"utf8","SEMGREP_ENABLE_VERSION_CHECK":"0","SEMGREP_IN_DOCKER":"1","SEMGREP_SEND_METRICS":"off","SEMGREP_USER_AGENT_APPEND":"Docker","TSAN_OPTIONS":""},"image":"sg","labels":["","factory-scan.run=scan-123"],"mem_limit":"4g","memswap_limit":"4g","network_mode":"none","pids_limit":128,"platform":"","pull_policy":"never","read_only":true,"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp:rw,noexec,nosuid,size=256m"],"user":"UID:GID","volumes":[{"bind":{"create_host_path":false},"read_only":true,"source":"RUN/src","target":"/src","type":"bind"},{"bind":{"create_host_path":false},"read_only":true,"source":"RUN/rules","target":"/rules","type":"bind"}],"working_dir":"/src"}}}`,
		"trivy":   `{"name":"scan-123","services":{"trivy":{"cap_drop":["ALL"],"command":["fs","--scanners","vuln","--pkg-types","library","--include-dev-deps","--list-all-pkgs","--skip-db-update","--skip-java-db-update","--offline-scan","--disable-telemetry","--cache-dir","/cache","--cache-backend","memory","--format","json","--exit-code","0","/src"],"cpus":2,"entrypoint":["trivy"],"environment":{"HOME":"/tmp","TRIVY_DISABLE_TELEMETRY":"true"},"image":"tv","labels":["","factory-scan.run=scan-123"],"mem_limit":"2g","memswap_limit":"2g","network_mode":"none","pids_limit":128,"platform":"","pull_policy":"never","read_only":true,"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp:rw,noexec,nosuid,size=256m"],"user":"UID:GID","volumes":[{"bind":{"create_host_path":false},"read_only":true,"source":"RUN/deps","target":"/src","type":"bind"},{"bind":{"create_host_path":false},"read_only":true,"source":"/db$$dir/db","target":"/cache","type":"bind"}],"working_dir":"/src"}}}`,
		"fixture": `{"name":"scan-123","services":{"fixture":{"cap_drop":["ALL"],"command":["fs","--scanners","vuln","--pkg-types","library","--include-dev-deps","--list-all-pkgs","--skip-db-update","--skip-java-db-update","--offline-scan","--disable-telemetry","--cache-dir","/cache","--cache-backend","memory","--format","json","--exit-code","0","/src"],"cpus":2,"entrypoint":["trivy"],"environment":{"HOME":"/tmp","TRIVY_DISABLE_TELEMETRY":"true"},"image":"tv","labels":["","factory-scan.run=scan-123"],"mem_limit":"2g","memswap_limit":"2g","network_mode":"none","pids_limit":128,"platform":"","pull_policy":"never","read_only":true,"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp:rw,noexec,nosuid,size=256m"],"user":"UID:GID","volumes":[{"bind":{"create_host_path":false},"read_only":true,"source":"RUN/fixture","target":"/src","type":"bind"},{"bind":{"create_host_path":false},"read_only":true,"source":"/db$$dir/db","target":"/cache","type":"bind"}],"working_dir":"/src"}}}`,
		"update":  `{"name":"scan-123","services":{"update":{"cap_drop":["ALL"],"command":["image","--download-db-only","--disable-telemetry","--cache-dir","/cache","--db-repository","ghcr.io/aquasecurity/trivy-db:2"],"cpus":2,"entrypoint":["trivy"],"environment":{"HOME":"/tmp","TRIVY_DISABLE_TELEMETRY":"true"},"image":"tv","labels":["","factory-scan.run=scan-123"],"mem_limit":"2g","memswap_limit":"2g","network_mode":"bridge","pids_limit":128,"platform":"","pull_policy":"never","read_only":true,"security_opt":["no-new-privileges:true"],"tmpfs":["/tmp:rw,noexec,nosuid,size=512m"],"user":"UID:GID","volumes":[{"bind":{"create_host_path":false},"read_only":false,"source":"/db$$dir/db","target":"/cache","type":"bind"}],"working_dir":"/tmp"}}}`,
	} {
		want = strings.ReplaceAll(want, "UID:GID", fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid()))
		r.compose(name)
		if got := strings.ReplaceAll(string(read(r.dir+"/compose.json")), strings.ReplaceAll(r.dir, "$", "$$"), "RUN"); got != want {
			t.Errorf("%s: %s", name, got)
		}
	}
}

const sg = `{"results":[],"errors":[],"paths":{"scanned":["/src/tests/a.js"]}}`

func TestSemgrep(t *testing.T) {
	for _, tc := range []struct {
		from, to string
		code     int
	}{
		{"", "", 0}, {"a.js", "b.js", 2}, {"[]", "null", 2}, {`"errors":[]`, `"errors":null`, 2},
		{`"results":[]`, `"results":[{}]`, 2}, {`"results":[]`, `"results":[{"check_id":"rule"}]`, 0},
		{`"errors":[]`, `"errors":[{"type":"PartialParsing","level":"warn","path":"tests/a.js"}]`, 0},
		{`"errors":[]`, `"errors":[{"type":["PartialParsing",{}],"level":"warn","path":"tests/a.js"}]`, 0},
		{`"errors":[]`, `"errors":[{"type":"PartialParsing","level":"error","path":"tests/a.js"}]`, 2},
		{`"errors":[]`, `"errors":[{"type":"Syntax","level":"warn","path":"tests/a.js"}]`, 0},
	} {
		r := sample()
		if guard(func() { r.semgrep([]byte(strings.Replace(sg, tc.from, tc.to, 1))) }) != tc.code {
			t.Error(tc)
		}
		if tc.code == 0 && strings.Contains(tc.to, "Partial") && len(r.Partly) != 1 {
			t.Error(tc)
		}
		if strings.Contains(tc.to, "check_id") && r.Findings != 1 {
			t.Error(tc)
		}
	}
	for _, s := range []string{sg + sg, sg[:len(sg)-1], "null", strings.Replace(sg, `"/src/tests/a.js"`, "null", 1)} {
		if guard(func() { sample().semgrep([]byte(s)) }) != 2 {
			t.Fatal(s)
		}
	}
}

const emptyTV = `{"SchemaVersion":2,"Results":[]}`
const rootPkg = `{"Name":"app","Relationship":"root"}`
const pkgA = `{"Name":"a","Version":"1"}`

func tv(target, pkgs string) string {
	return fmt.Sprintf(`{"SchemaVersion":2,"Results":[{"Target":%q,"Type":"yarn","Packages":[%s]}]}`, target, pkgs)
}
func TestTrivy(t *testing.T) {
	for _, tc := range []struct {
		header, report string
		code           int
		reason         string
	}{
		{"a@:", tv("p/yarn.lock", pkgA), 0, ""},
		{`"a@>=1, <2":`, tv("p/yarn.lock", pkgA), 0, ""},
		{"l4@npm:a:", tv("p/yarn.lock", strings.Replace(pkgA, `"a"`, `"l4"`, 1)), 0, ""},
		{"a@1:", tv("p/yarn.lock", `{"Relationship":"root"},{"Relationship":"workspace"},`+pkgA), 0, ""},
		{"a@1:", tv("p/yarn.lock", `{"Name":"a","Relationship":"workspace","Version":"1"}`), 2, ""},
		{"a@private/token:value:", emptyTV, 0, "other source"},
		{"app@1:", tv("p/yarn.lock", rootPkg), 2, ""},
		{"a@^1:", tv("p/yarn.lock", rootPkg), 2, ""},
		{"a@~1:", tv("p/yarn.lock", rootPkg+","+pkgA), 0, ""},
		{"a@^1:\ndev@latest:", tv("p/yarn.lock", pkgA), 2, ""},
		{"a@^1:\nprod@1:", tv("p/yarn.lock", pkgA), 2, ""},
		{"a@^1:", tv("p/sub/yarn.lock", pkgA), 2, ""},
		{`"a@^1", "a@~1":`, tv("p/yarn.lock", pkgA), 0, ""},
		{`"@app/a@npm:^1":`, tv("p/yarn.lock", strings.Replace(pkgA, `"a"`, `"@app/a"`, 1)), 0, ""},
		{"alias@npm:a@2:", tv("p/yarn.lock", pkgA), 2, ""},
		{"alias@npm:a@2:", tv("p/yarn.lock", strings.Replace(pkgA, `"a"`, `"alias"`, 1)), 0, ""},
		{"a@workspace:*:", emptyTV, 0, "workspace"},
		{"a@file:../a:", emptyTV, 0, "file"},
		{"a@git+https://example.invalid:", emptyTV, 0, "git+https"},
		{"a@workspace:*, a@npm:1:", emptyTV, 0, "workspace"},

		{"a@1:", tv("p/yarn.lock", `{"Name":"a"}`), 2, ""},
		{"a@1:", strings.Replace(tv("p/yarn.lock", pkgA), "]}", `],"Vulnerabilities":{}}`, 1), 2, ""},
		{"a@1:", strings.Replace(tv("p/yarn.lock", pkgA), "Packages", "Other", 1), 2, ""},
		{"a@1:", tv("p/yarn.lock", pkgA) + "{}", 2, ""},
		{"a@1:", emptyTV, 2, ""},
	} {
		r := sample()
		r.Locks["yarn.lock"] = r.readLock("yarn.lock", []byte(strings.ReplaceAll(tc.header, "\n", "\n  version: 1\n")+"\n  version: 1"))
		r.dependencies("yarn.lock", r.Locks["yarn.lock"], []byte(`{"dependencies":{"prod":"1"},"devDependencies":{"dev":"2"}}`))
		if guard(func() { r.trivy([]byte(tc.report), false) }) != tc.code {
			t.Error(tc)
		}
		if tc.reason != "" && r.Missed["yarn.lock#1#a"] != tc.reason {
			t.Error(tc)
		}
		if !strings.Contains(tc.header, "dev@") && r.Missed["yarn.lock#package.json/dev"] != "not in yarn.lock" {
			t.Fatal("dev coverage")
		}
	}
	r := sample()
	r.Locks["yarn.lock"] = r.readLock("yarn.lock", []byte("a@1:\n  version \"1\""))
	r.dependencies("yarn.lock", r.Locks["yarn.lock"], nil)
	if r.Missed["yarn.lock#package.json"] != "package.json not checked" {
		t.Fatal("manifest")
	}
	if !emptyLock([]byte("# comment\n__metadata:\n  version: 8\n")) {
		t.Fatal("empty lock")
	}
}
func TestUnexpected(t *testing.T) {
	if guard(func() { panic("boom") }) != 2 {
		t.Fatal("panic accepted")
	}
	var w limited
	if _, ok := any(&w).(io.ReaderFrom); ok {
		t.Fatal("ReadFrom bypasses the capped writer")
	}
	if _, ok := any(&w).(io.StringWriter); ok {
		t.Fatal("WriteString bypasses cap")
	}
	if _, err := w.Write(make([]byte, (50<<20)+1)); err == nil {
		t.Fatal("overflow")
	}
	var log tail
	log.Write(make([]byte, 4100))
	log.Write([]byte("end"))
	if len(log) != 4096 || !strings.HasSuffix(string(log), "end") {
		t.Fatal("stderr tail")
	}
}

func TestHeaders(t *testing.T) {
	for _, h := range []string{"broken", "bad:", "a", "a@1, bad:", "a@1, :", "a@1", "? b@npm:1", "? b@npm:1\na@2:", "a@npm::", "@bad@1:", "a@npm:x@:", `"a@1:`, "a@1: {}"} {
		if guard(func() { sample().readLock("app/yarn.lock", []byte("a@1:\n  version: 1\n"+h+"\n  version: 1")) }) != 2 {
			t.Error(h)
		}
	}
	r := sample()
	h := "__metadata:\n  version: 8\na@1:\n  version: 1\n? \"" + strings.Repeat("b@npm:^1, ", 150) + "b@npm:2\"\n:\n  version: 2\n"
	r.Locks["yarn.lock"] = r.readLock("yarn.lock", []byte(strings.Replace(h, "b@npm:2", "a@npm:2", 1)))
	r.trivy([]byte(tv("p/yarn.lock", pkgA)), false)
	if r.Missed["yarn.lock#5#b"] != "entry not read by Trivy" || !r.Locks["yarn.lock"].names["a"] || len(r.Locks["yarn.lock"].required) != 1 {
		t.Fatal(r.Missed)
	}
	if guard(func() { sample().trivy([]byte(tv("p/yarn.lock", pkgA)), false) }) != 0 {
		t.Fatal("single target")
	}
	one := tv("p/yarn.lock", pkgA)
	start := strings.Index(one, "[{") + 1
	doubled := one[:len(one)-2] + "," + one[start:]
	if guard(func() { r.trivy([]byte(doubled), false) }) != 2 {
		t.Fatal("duplicate target")
	}
	r.readLock("yarn.lock", []byte("a@user/repo:\n  version: 1"))
	if r.Missed["yarn.lock#1#a"] != "git" {
		t.Fatal(r.Missed)
	}
}
func TestPartialPaths(t *testing.T) {
	r := sample()
	e := `{"type":"Timeout","level":"warn","path":"tests/a.js"}`
	report := strings.Replace(sg, `"errors":[]`, `"errors":[`+e+","+e+"]", 1)
	r.semgrep([]byte(report))
	if len(r.Partly) != 1 {
		t.Fatal(r.Partly)
	}
	if guard(func() { r.semgrep([]byte(strings.ReplaceAll(report, `"path":"tests/a.js"`, `"path":""`))) }) != 2 {
		t.Fatal("missing path")
	}
	mixed := strings.Replace(report, e, strings.Replace(e, "Timeout", "Syntax", 1), 1)
	for _, data := range []string{mixed, strings.Replace(report, e+"]", strings.Replace(e, "Timeout", "Syntax", 1)+"]", 1)} {
		q := sample()
		q.semgrep([]byte(data))
		if len(q.Partly) != 0 || q.Files != 0 || q.Missed["tests/a.js"] != "not read by Semgrep" {
			t.Fatal(q.result)
		}
	}
}

func TestNonRegistryEvidence(t *testing.T) {
	for _, rel := range []string{"root", "workspace"} {
		r := sample()
		r.Locks["yarn.lock"] = r.readLock("yarn.lock", []byte("a@1:\n  version \"1\""))
		if guard(func() {
			r.trivy([]byte(tv("p/yarn.lock", fmt.Sprintf(`{"Name":"a","Version":"1","Relationship":%q}`, rel))), false)
		}) != 2 {
			t.Fatal(rel)
		}
	}
	r := sample()
	r.Locks["yarn.lock"] = r.readLock("yarn.lock", []byte("a@1:\n  version: 1\nb@file/private-fragment:local:\n  version: 2"))
	r.trivy([]byte(tv("p/yarn.lock", pkgA)), false)
	if strings.Contains(r.line(0), "private-fragment") {
		t.Fatal("range disclosed")
	}
}

func TestYarnBlocks(t *testing.T) {
	for _, tc := range []struct{ data, name, version, gap string }{
		{"\"mini@npm:minimist@1.2.0\":\n  version \"1.2.0\"", "mini", "1.2.0", "alias"},
		{"__metadata:\n  version: 8\n\"mini@npm:minimist@1.2.0\":\n  version: 1.2.0\n  resolution: \"minimist@npm:1.2.0\"", "mini", "1.2.0", "alias"},
		{"\"mini@npm:minimist@1, minimist@1\":\n  version: 1", "mini", "1", "alias"},
		{"\"minimist@1, mini@npm:minimist@1\":\n  version: 1", "minimist", "1", ""},
		{"\"lodash@>=4.0.0, <4.17.12\":\n  version: 4.17.10", "lodash", "4.17.10", ""},
		{"a@npm:b@1:\n  version: 1\nb@^1:\n  version: 1", "a", "1", ""},
		{"a@npm:b@1:\n  version: 1\nb@^2:\n  version: 2", "a", "1", "alias"},
		{"\"lodash@\":\n  version \"4.17.20\"", "lodash", "4.17.20", ""},
		{"\"lodash@patch:lodash@npm%3A4.17.20#x\":\n  version: 4.17.20", "", "", "patch"},
		{"a@1:\n  version: 1\n? a@npm:1\n:\n  version: 1", "a", "1", "entry not read by Trivy"},
		{"a@workspace:^:\n  version: 1", "", "", "workspace"},
	} {
		r := sample()
		l := r.readLock("yarn.lock", []byte(tc.data))
		if tc.name != "" && !l.required[pair{tc.name, tc.version}] || tc.name == "" && len(l.required) != 0 || tc.gap == "" && len(r.Missed) != 0 || tc.gap != "" && !strings.Contains(r.line(0), "1 "+tc.gap) {
			t.Error(tc, l, r.Missed)
		}
	}
	for _, tail := range []string{"", "    version: 2", "  version: 1\n  version: 2", "  version \"\"", "  version: ", "  version: 1\nbroken"} {
		if guard(func() { sample().readLock("yarn.lock", []byte("a@1:\n  version: 1\nb@1:\n"+tail)) }) != 2 {
			t.Error(tail)
		}
	}
}

func TestNpmPackages(t *testing.T) {
	nested := sample().readLock(npmFile, []byte("\ufeff"+`{"lockfileVersion":3,"packages":{"node_modules/a/node_modules/x":{"version":"1"}}}`))
	if nested.names["x"] || !nested.required[pair{"x", "1"}] {
		t.Fatal(nested)
	}
	for _, tc := range []struct{ key, fields, name, gap string }{
		{"node_modules/a", `"version":"1","dev":true`, "a", ""},
		{"node_modules/a/node_modules/@s/b", `"version":"1","optional":true`, "@s/b", ""},
		{"lib/node_modules/a", `"version":"1","peer":true`, "a", ""},
		{"node_modules/mini", `"name":"minimist","version":"1","inBundle":true`, "minimist", ""},
		{"node_modules/lib", `"link":true,"resolved":"lib"`, "", "local or git package"},
		{"lib", `"name":"lib","version":"1"`, "", "local or git package"},
		{"node_modules/a", `"resolved":"file:x","version":"1"`, "", "local or git package"},
		{"node_modules/a", `"resolved":"git+https://example.invalid","version":"1"`, "", "local or git package"},
		{"node_modules/a", `"resolved":"https://example.invalid"`, "", "local or git package"},
	} {
		r := sample()
		data := fmt.Sprintf(`{"lockfileVersion":3,"packages":{"":{},%q:{%s}}}`, tc.key, tc.fields)
		l := r.readLock("package-lock.json", []byte(data))
		if tc.name != "" && !reflect.DeepEqual(l.required, map[pair]bool{{tc.name, "1"}: true}) || tc.name == "" && (len(l.required) > 0 || !strings.Contains(r.line(0), tc.gap)) {
			t.Error(tc, l, r.Missed)
		}
	}
	for _, data := range []string{`{}`, `{"lockfileVersion":2}`, `{"lockfileVersion":4,"packages":{}}`, `{"lockfileVersion":3,"packages":{}}x`} {
		if guard(func() { sample().readLock("package-lock.json", []byte(data)) }) != 2 {
			t.Fatal(data)
		}
	}
	r := sample()
	r.readLock("package-lock.json", []byte(`{"lockfileVersion":1}`))
	if r.Missed["package-lock.json"] != "old lock format" {
		t.Fatal(r.Missed)
	}
}

const npmFile = "package-lock.json"
const twoVersions = `{"lockfileVersion":2,"packages":{"node_modules/a":{"version":"1"},"lib/node_modules/a":{"version":"2"},"node_modules/lib":{"link":true},"lib":{"name":"lib"}}}`
const pkgB = `{"Name":"a","Version":"2"}`

func npmReport(target, rows string) string {
	return strings.Replace(tv(target, rows), `"Type":"yarn"`, `"Type":"npm"`, 1)
}
func combine(a, b string) string { return a[:len(a)-2] + "," + b[strings.Index(b, "[{")+1:] }
func TestLockComparison(t *testing.T) {
	both := pkgA + "," + pkgB
	valid := npmReport("p/"+npmFile, both)
	for _, tc := range []struct {
		report string
		want   int
	}{
		{valid, 0}, {npmReport("/src/p/"+npmFile, both), 0}, {npmReport("./p/"+npmFile, both), 0},
		{npmReport("/src/./p/"+npmFile, both), 2}, {emptyTV, 2}, {npmReport(npmFile, both), 2}, {npmReport("p/p/"+npmFile, both), 2}, {tv("p/"+npmFile, both), 2},
		{npmReport("p/"+npmFile, pkgA), 2}, {npmReport("p/"+npmFile, pkgB), 2},
		{npmReport("p/"+npmFile, pkgA+","+pkgA), 2}, {npmReport("p/"+npmFile, strings.Replace(both, `"2"`, `"3"`, 1)), 2},
		{npmReport("p/"+npmFile, both+`,"dummy"`), 2},
		{npmReport("p/"+npmFile, both+`,{"Name":"lib"}`), 0},
		{npmReport("p/"+npmFile, both+`,{"Name":"a"}`), 2},
		{npmReport("p/"+npmFile, pkgA+`,{"Name":"a","Version":"2","Relationship":"root"}`), 2},
		{npmReport("p/"+npmFile, both+`,{"Name":"extra","Version":"3"}`), 0},
		{combine(valid, valid), 2},
	} {
		r := sample()
		r.Locks[npmFile] = r.readLock(npmFile, []byte(twoVersions))
		if guard(func() { r.trivy([]byte(tc.report), false) }) != tc.want {
			t.Error(tc)
		}
	}
}
func TestSiblingLocks(t *testing.T) {
	f := newLab(t)
	f.git(t, "rm", "yarn.lock")
	write(f.repo+"/p/yarn.lock", []byte("a@1:\n  version: 1"))
	write(f.repo+"/p/"+npmFile, []byte(twoVersions))
	write(f.repo+"/p/package.json", []byte(`{"dependencies":{"a":"1"},"optionalDependencies":{"lib":"*","z":"1"}}`))
	write(f.repo+"/dev/"+npmFile, []byte(`{"lockfileVersion":1}`))
	write(f.home+"/both", nil)
	write(f.repo+"/tests/a.js", []byte("committed"))
	f.commit(t)
	y := tv("p/p/yarn.lock", pkgA)
	n := npmReport("p/p/"+npmFile, pkgA+","+pkgB)
	write(f.home+"/tv", []byte(combine(y, n)))
	r := f.scan(t, 0)
	if !reflect.DeepEqual(r.Dependencies, []string{"p/package-lock.json", "p/yarn.lock"}) || r.Missed["p/yarn.lock#package.json/lib"] != "not in yarn.lock" || r.Missed["p/package-lock.json#package.json/lib"] != nil || r.Missed["p/package-lock.json#package.json/z"] != "not in package-lock.json" || r.Missed["p/yarn.lock#package.json/z"] != "not in yarn.lock" {
		t.Fatal(r)
	}
	write(f.home+"/tv", []byte(n))
	f.scan(t, 2)
}

func TestManifestPositions(t *testing.T) {
	r := sample()
	l := r.readLock(npmFile, []byte(twoVersions))
	r.dependencies(npmFile, l, []byte(`{"devDependencies":{"a":"1","@s/x":"1","@s/y":"1"},"optionalDependencies":{"@s/x":"1"}}`))
	if len(r.Missed) != 4 || !strings.Contains(r.line(0), "2 not in package-lock.json") || !strings.Contains(r.line(0), "2 local or git package") {
		t.Fatal(r.Missed)
	}
	for _, bad := range []string{"", "{", "null", `{"dependencies":1}`} {
		r.dependencies(npmFile, l, []byte(bad))
		if r.Missed[npmFile+"#package.json"] != "package.json not checked" {
			t.Fatal(bad)
		}
	}
}
