package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"reflect"
	"strings"
	"testing"
)

func sample() *run {
	r := &run{ctx: context.Background()}
	r.Missed = map[string]any{}
	r.Sources = map[string]bool{"tests/a.js": true}
	r.Locks = map[string][]entry{}
	return r
}
func TestPins(t *testing.T) {
	var old struct {
		Rules struct {
			Revision, Upstream string
			Files, Notices     map[string]string
		}
		Engines map[string]struct{ Image, Version string }
	}
	must(json.Unmarshal(read("../scanners/manifest.json"), &old))
	must(json.Unmarshal(pins, &inputs))
	rules := old.Rules
	if inputs.Revision != rules.Revision || inputs.Upstream != rules.Upstream || !maps.Equal(inputs.Files, rules.Files) || !maps.Equal(inputs.Notices, rules.Notices) || hash(baseline) != rules.Files["baseline.yaml"] {
		t.Fatal("rules drift")
	}
	for n, e := range old.Engines {
		for _, platform := range []string{"linux/amd64", "linux/arm64"} {
			img := inputs.Images[n][platform]
			if !strings.HasPrefix(img, strings.Split(e.Image, "@")[0]+":"+e.Version+"@sha256:") || len(strings.Split(img, "sha256:")[1]) != 64 {
				t.Error(n, platform)
			}
		}
	}
}
func TestMounts(t *testing.T) {
	r := sample()
	r.dir = t.TempDir() + "/$run"
	r.home = "/db$dir"
	r.id = "scan-123"
	r.cpus = 4
	r.Images = map[string]string{"semgrep": "sg", "trivy": "tv"}
	var base struct{ Services map[string]object }
	must(json.Unmarshal(read("../scanners/compose.yaml"), &base))
	for _, name := range []string{"trivy", "semgrep", "update", "fixture"} {
		r.compose(name)
		raw := read(r.dir + "/compose.json")
		var doc struct{ Services map[string]object }
		must(json.Unmarshal(raw, &doc))
		s := doc.Services[name]
		if len(doc.Services) != 1 || !strings.Contains(string(raw), "$$") || strings.Contains(string(raw), "/reports") || strings.Contains(string(raw), "--output") {
			t.Fatal(name)
		}
		engine := "trivy"
		if name == "semgrep" {
			engine = name
		}
		for k, v := range base.Services[engine] {
			switch k {
			case "user", "platform", "image", "volumes", "cpus", "mem_limit", "memswap_limit":
				continue
			case "command":
				if name == "update" {
					continue
				}
				a := append([]any(nil), v.([]any)...)
				for i, x := range a {
					if x == "--output" {
						v = append(a[:i], a[i+2:]...)
						break
					}
				}
			case "tmpfs", "network_mode", "working_dir":
				if name == "update" {
					continue
				}
			}
			if name == "semgrep" && k == "command" {
				v = append(v.([]any), "--timeout", "30")
			}
			if !reflect.DeepEqual(v, s[k]) {
				t.Errorf("%s %s changed", name, k)
			}
		}
		if s["image"] != r.Images[engine] || s["pull_policy"] != "never" || s["read_only"] != true || len(s["labels"].([]any)) != 2 {
			t.Fatal(name)
		}
		if name == "update" {
			if s["network_mode"] != "bridge" || !strings.Contains(string(raw), "512m") || !strings.Contains(string(raw), "ghcr.io/aquasecurity/trivy-db:2") {
				t.Error(name)
			}
		} else if s["network_mode"] != "none" {
			t.Fatal(name)
		}
		for _, m := range s["volumes"].([]any) {
			v := m.(map[string]any)
			if v["type"] != "bind" || v["read_only"] != (name != "update") || v["bind"].(map[string]any)["create_host_path"] != false {
				t.Fatal(m)
			}
		}
		if name == "semgrep" && (s["cpus"] != float64(4) || s["mem_limit"] != "4g") {
			t.Fatal(name)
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
		{`"errors":[]`, `"errors":[{"type":"Syntax","level":"warn","path":"tests/a.js"}]`, 2},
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
		{"a@:", tv("yarn.lock", pkgA), 0, ""},
		{`"a@>=1, <2":`, tv("yarn.lock", pkgA), 0, ""},
		{"l4@npm:a:", tv("yarn.lock", pkgA), 0, ""},
		{"a@1:", tv("yarn.lock", `{"Relationship":"root"},{"Relationship":"workspace"},`+pkgA), 0, ""},
		{"a@1:", tv("yarn.lock", `{"Name":"a","Relationship":"workspace","Version":"1"}`), 2, ""},
		{"a@private/token:value:", emptyTV, 0, "other source"},
		{"app@1:", tv("yarn.lock", rootPkg), 2, ""},
		{"a@^1:", tv("yarn.lock", rootPkg), 2, ""},
		{"a@~1:", tv("yarn.lock", rootPkg+","+pkgA), 0, ""},
		{"a@^1:\ndev@latest:", tv("yarn.lock", pkgA), 2, ""},
		{"a@^1:\nprod@1:", tv("yarn.lock", pkgA), 2, ""},
		{"a@^1:", tv("sub/yarn.lock", pkgA), 2, ""},
		{`"a@^1", "a@~1":`, tv("yarn.lock", pkgA), 0, ""},
		{`"@app/a@npm:^1":`, tv("yarn.lock", strings.Replace(pkgA, `"a"`, `"@app/a"`, 1)), 0, ""},
		{"alias@npm:a@2:", tv("yarn.lock", pkgA), 0, ""},
		{"alias@npm:a@2:", tv("yarn.lock", strings.Replace(pkgA, `"a"`, `"alias"`, 1)), 0, ""},
		{"a@workspace:*:", emptyTV, 0, "workspace"},
		{"a@file:../a:", emptyTV, 0, "file"},
		{"a@git+https://example.invalid:", emptyTV, 0, "git+https"},
		{"a@workspace:*, a@npm:1:", emptyTV, 2, ""},

		{"a@1:", tv("yarn.lock", `{"Name":"a"}`), 2, ""},
		{"a@1:", strings.Replace(tv("yarn.lock", pkgA), "]}", `],"Vulnerabilities":{}}`, 1), 2, ""},
		{"a@1:", strings.Replace(tv("yarn.lock", pkgA), "Packages", "Other", 1), 2, ""},
		{"a@1:", tv("yarn.lock", pkgA) + "{}", 2, ""},
		{"a@1:", emptyTV, 2, ""},
	} {
		r := sample()
		r.Locks["yarn.lock"] = headers([]byte(tc.header), "yarn.lock")
		r.dependencies("yarn.lock", []byte(`{"dependencies":{"prod":"1"},"devDependencies":{"dev":"2"}}`))
		if guard(func() { r.trivy([]byte(tc.report), false) }) != tc.code {
			t.Error(tc)
		}
		if tc.reason != "" && r.Missed["yarn.lock#a"] != tc.reason {
			t.Error(tc)
		}
		if !strings.Contains(tc.header, "dev@") && r.Missed["package.json#dev"] != "not in yarn.lock" {
			t.Fatal("dev coverage")
		}
	}
	r := sample()
	r.Locks["yarn.lock"] = headers([]byte("a@1:"), "yarn.lock")
	r.dependencies("yarn.lock", nil)
	if r.Missed["package.json"] != "package.json not checked" {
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
		if guard(func() { headers([]byte("a@1:\n"+h), "app/yarn.lock") }) != 2 {
			t.Error(h)
		}
	}
	r := sample()
	h := "__metadata:\n  version: 8\na@1:\n? \"" + strings.Repeat("b@npm:^1, ", 150) + "b@npm:2\"\n:\n"
	r.Locks["yarn.lock"] = headers([]byte(strings.Replace(h, "b@npm:2", "a@npm:2", 1)), "yarn.lock")
	r.trivy([]byte(tv("yarn.lock", pkgA)), false)
	if r.Missed["yarn.lock#a"] != "entry not read by Trivy" || r.Missed["yarn.lock#b"] != "entry not read by Trivy" || len(r.Locks["yarn.lock"]) != 152 {
		t.Fatal(r.Missed)
	}
	if guard(func() { sample().trivy([]byte(tv("yarn.lock", pkgA)), false) }) != 0 {
		t.Fatal("single target")
	}
	one := tv("yarn.lock", pkgA)
	start := strings.Index(one, "[{") + 1
	doubled := one[:len(one)-2] + "," + one[start:]
	if guard(func() { sample().trivy([]byte(doubled), false) }) != 2 {
		t.Fatal("duplicate target")
	}
	entries := headers([]byte("a@user/repo:"), "yarn.lock")
	if entries[0].protocol != "git" {
		t.Fatal(entries)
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
}

func TestNonRegistryEvidence(t *testing.T) {
	for _, rel := range []string{"root", "workspace"} {
		r := sample()
		r.Locks["yarn.lock"] = headers([]byte("a@1:"), "yarn.lock")
		if guard(func() { r.trivy([]byte(tv("yarn.lock", fmt.Sprintf(`{"Relationship":%q}`, rel))), false) }) != 2 {
			t.Fatal(rel)
		}
	}
	r := sample()
	r.Locks["yarn.lock"] = headers([]byte("a@1:\nb@file/private-fragment:local:"), "yarn.lock")
	r.trivy([]byte(tv("yarn.lock", pkgA)), false)
	if strings.Contains(r.line(0), "private-fragment") {
		t.Fatal("range disclosed")
	}
}
