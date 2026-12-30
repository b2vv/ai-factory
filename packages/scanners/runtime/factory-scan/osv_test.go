package main

import (
	"encoding/json"
	"fmt"
	"os"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"
)

func seedOSV(home, e string) pointer {
	b := []byte("archive")
	p := pointer{hash(b), int64(len(b)), time.Now().Add(-time.Hour), time.Now()}
	atomic(home+"/osv/"+e+"/"+p.SHA256+".zip", b)
	atomic(home+"/osv/"+e+".json", encode(p))
	return p
}

func TestFakeOSV(t *testing.T) {
	if os.Getenv("SCAN_TEST_PROCESS") != "osv" {
		return
	}
	if l := lock(nil, os.Getenv("HOME")+"/db.lock", syscall.LOCK_EX); l != nil {
		l.Close()
		t.Fatal("OSV ran without db.lock")
	}
	var d document
	must(json.Unmarshal(read("in/osv-scanner.json"), &d))
	src := &d.Results[0]
	src.Source.Path = inputPath
	src.Source.Type = "lockfile"
	mode, _ := os.ReadFile(os.Getenv("HOME") + "/mutation")
	for i := range src.Packages {
		a := &src.Packages[i]
		if id := controls[a.Package]; id != "" {
			a.Vulnerabilities = []advisory{{ID: id}}
			a.Groups = []group{{IDs: []string{id}}}
		}
	}
	rows := src.Packages
	var control, project *answer
	for i := range rows {
		if controls[rows[i].Package] != "" {
			control = &rows[i]
		} else {
			project = &rows[i]
		}
	}
	switch string(mode) {
	case "fallback":
		if project.Package != (component{"npm", "a", "1"}) {
			t.Fatal(project.Package)
		}
		project.Vulnerabilities = []advisory{{ID: "GHSA-test"}}
		project.Groups = []group{{IDs: []string{"GHSA-test"}}}
	case "malicious-control":
		control.Groups[0].Aliases = []string{"MAL-control"}
	case "zero":
		os.Stdout.Write(encode(d))
		os.Exit(0)
	case "two":
		os.Stdout.Write(encode(d))
		os.Exit(2)
	case "db", "enricher":
		msg := "could not load db for"
		if string(mode) == "enricher" {
			msg = "Error running vulnmatch/osvlocal enricher"
		}
		fmt.Fprint(os.Stderr, msg[:len(msg)-1])
		time.Sleep(10 * time.Millisecond)
		fmt.Fprint(os.Stderr, msg[len(msg)-1:], strings.Repeat("x", 8000))
	case "duplicate-id":
		project.Vulnerabilities = []advisory{{ID: "MAL-1"}}
		project.Groups = []group{{IDs: []string{"MAL-1", "MAL-1"}}}
	case "source":
		src.Source.Path = "/elsewhere"
	case "badtype":
		src.Source.Type = "other"
	case "second":
		d.Results = append(d.Results, *src)
	case "missing":
		src.Packages = []answer{*control}
	case "extra":
		src.Packages = append(rows, answer{Package: component{"npm", "other", "1"}})
	case "duplicate":
		src.Packages = []answer{*control, *control}
	case "wrong":
		project.Vulnerabilities, control.Vulnerabilities = control.Vulnerabilities, nil
		project.Groups, control.Groups = control.Groups, nil
	case "alias":
		control.Vulnerabilities[0] = advisory{ID: "different", Aliases: control.Groups[0].IDs}
		control.Groups[0].IDs = []string{"different"}
	case "orphan":
		project.Vulnerabilities = []advisory{{ID: "MAL-1"}}
	case "unknown":
		control.Groups[0].IDs = append(control.Groups[0].IDs, "unknown")
	case "twice":
		control.Groups = append(control.Groups, control.Groups[0])
	case "repeated":
		control.Vulnerabilities = append(control.Vulnerabilities, control.Vulnerabilities[0])
	case "blank":
		project.Vulnerabilities = []advisory{{ID: " "}}
		project.Groups = []group{{IDs: []string{" "}}}
	case "empty":
		project.Groups = []group{{}}
	case "short":
		os.Stdout.Write([]byte("{"))
		os.Exit(1)
	}
	os.Stdout.Write(encode(d))
	os.Exit(1)
}

func TestOSVFailures(t *testing.T) {
	f := newLab(t)
	first := f.scan(t, 0)
	if first.OSV["npm"].Checked.IsZero() || len(first.OSV) != 1 || first.Only == nil || first.Related == nil || first.Malicious == nil {
		t.Fatal(first.osvReport)
	}
	write(f.home+"/mutation", []byte("malicious-control"))
	if got := f.scan(t, 0); len(got.Malicious) != 0 {
		t.Fatal(got.Malicious)
	}
	for _, mode := range strings.Fields("zero two duplicate-id db enricher source badtype second missing extra duplicate wrong alias orphan unknown twice repeated blank empty short") {
		t.Run(mode, func(t *testing.T) {
			write(f.home+"/mutation", []byte(mode))
			f.scan(t, 2)
		})
	}
	must(os.Remove(f.home + "/mutation"))
	p := seedOSV(f.home, "npm")
	write(f.home+"/osv/npm/"+p.SHA256+".zip", []byte("archivX"))
	f.scan(t, 3)
	for _, change := range []func(*pointer){
		func(p *pointer) { p.Size++ },
		func(p *pointer) { p.SHA256 = hash(nil) },
		func(p *pointer) {
			p.Checked = time.Now().Add(-25 * time.Hour)
			p.LastModified = p.Checked.Add(-time.Hour)
		},
		func(p *pointer) { p.Checked = time.Now().Add(time.Hour) },
		func(p *pointer) { p.LastModified = time.Now().Add(-8 * 24 * time.Hour) },
		func(p *pointer) { p.LastModified = time.Now().Add(time.Hour) },
	} {
		p = seedOSV(f.home, "npm")
		change(&p)
		atomic(f.home+"/osv/npm.json", encode(p))
		f.scan(t, 3)
	}
	must(os.Remove(f.home + "/osv/npm.json"))
	f.scan(t, 3)
}

func TestReplayOSV(t *testing.T) {
	root := os.Getenv("FACTORY_SCAN_OSV_TRIAL")
	if root == "" {
		t.Skip("external trial")
	}
	var tv map[string][][5]json.RawMessage
	must(json.Unmarshal(read(root+"/trivy.json"), &tv))
	if len(tv) != 9 {
		t.Fatal(len(tv))
	}
	expected := []string{
		"Go go.opentelemetry.io/otel 1.46.0 CVE-2026-128086 GHSA-rrfc-gjm9-cgrj GO-2026-6975",
		"Go go.opentelemetry.io/otel/exporters/otlp/otlptrace 1.46.0 CVE-2026-162186 GHSA-fjhj-hvgg-j937",
		"Go golang.org/x/crypto 0.27.0 CVE-2026-46595 GHSA-x527-x647-q7gg GO-2026-5023",
		"npm zod 4.5.2 CVE-2023-54404 GHSA-mrhx-c7xc-m3w5",
	}
	for _, version := range []string{"1.0.151", "1.0.154"} {
		for _, n := range []string{"0649", "0650", "0659"} {
			expected = append(expected, "crates.io serde_json "+version+" RUSTSEC-2026-"+n)
		}
	}
	var got, notes []string
	related, total := 0, 0
	for name, rows := range tv {
		r := sample()
		r.packages = inventoryOSV{}
		var d document
		must(json.Unmarshal(read(root+"/out/"+name+".json"), &d))
		for _, a := range d.Results[0].Packages {
			r.packages.add(a.Package, "lock")
		}
		covered := map[component][]map[string]bool{}
		for _, a := range d.Results[0].Packages {
			for _, g := range a.Groups {
				keys := map[string]bool{}
				for _, id := range append(slices.Clone(g.IDs), g.Aliases...) {
					keys[id] = true
				}
				covered[a.Package] = append(covered[a.Package], keys)
			}
		}
		for _, row := range rows {
			var p component
			var id string
			var aliases []string
			for i, v := range []any{&p.Ecosystem, &p.Name, &p.Version, &id, &aliases} {
				must(json.Unmarshal(row[i], v))
			}
			ids := append(aliases, id)
			if !slices.ContainsFunc(covered[p], func(keys map[string]bool) bool {
				return slices.ContainsFunc(ids, func(k string) bool { return keys[k] })
			}) {
				t.Fatal("Trivy only", p, id)
			}
			r.packages.add(p, "lock", ids...)
		}
		hits := 0
		for _, a := range d.Results[0].Packages {
			r.match(a)
			hits += len(a.Groups)
		}
		if hits-len(r.Only) != len(rows) || len(r.Malicious) > 0 || r.Vulnerabilities != len(r.Only) {
			t.Fatal(hits, len(rows), r.osvReport)
		}
		total += len(rows)
		related += len(r.Related)
		for _, f := range r.Only {
			got = append(got, strings.Join([]string{f.Ecosystem, f.Name, f.Version, strings.Join(f.IDs, " ")}, " "))
			notes = append(notes, f.Notes...)
		}
	}
	slices.Sort(got)
	slices.Sort(expected)
	slices.Sort(notes)
	if !slices.Equal(got, expected) || !slices.Equal(notes, []string{"GO-2026-5023 was not returned for this version", "last known affected < 1.3.0"}) || related != 79 || total != 459 {
		t.Fatal(got, notes, related, total)
	}
}

func TestOSVProjection(t *testing.T) {
	r := sample()
	r.packages = inventoryOSV{}
	for _, kind := range []string{"yarn", "gomod", "pip", "cargo"} {
		r.Locks[kind] = &lockfile{kind: kind}
	}
	r.dir = t.TempDir()
	r.home = t.TempDir()
	for e := range map[string]bool{"npm": true, "Go": true, "PyPI": true, "crates.io": true} {
		seedOSV(r.home, e)
	}
	r.packages.add(tuple("yarn", "lodash", "4.17.15"), "one")
	r.packages.add(tuple("npm", "lodash", "4.17.15"), "two", "CVE-1")
	r.packages.add(tuple("gomod", "mod", "v1.2.3"), "go")
	r.packages.add(tuple("pip", "Example_Kit.Name", "1"), "py")
	r.Images = map[string]string{"osv": "pin"}
	r.OSV = map[string]pointer{}
	for _, l := range r.Locks {
		e := ecosystems[l.kind]
		r.OSV[e] = r.database(e)
	}
	r.compose("osv")
	var doc struct {
		Services map[string]struct {
			Volumes []struct {
				Source, Target string
				ReadOnly       bool `json:"read_only"`
			}
			Network string `json:"network_mode"`
		}
	}
	must(json.Unmarshal(read(r.dir+"/compose.json"), &doc))
	service := doc.Services["osv"]
	if service.Network != "none" || len(service.Volumes) != 5 {
		t.Fatal(service)
	}
	for _, m := range service.Volumes {
		if m.Target == "/in" && m.Source == r.dir+"/in" && m.ReadOnly {
			continue
		}
		if !m.ReadOnly || !strings.HasPrefix(m.Source, r.home+"/osv/") || !strings.HasPrefix(m.Target, "/cache/osv-scalibr/") || !strings.HasSuffix(m.Target, "/all.zip") {
			t.Fatal(m)
		}
	}
	var req document
	must(json.Unmarshal(read(r.dir+inputPath), &req))
	want := map[component]bool{{"Go", "mod", "1.2.3"}: true, {"PyPI", "example-kit-name", "1"}: true}
	want[component{"npm", "lodash", "4.17.15"}] = true
	want[component{"Go", "golang.org/x/crypto", "0.30.0"}] = true
	want[component{"PyPI", "jinja2", "2.10"}] = true
	want[component{"crates.io", "time", "0.1.42"}] = true
	for _, a := range req.Results[0].Packages {
		if !want[a.Package] {
			t.Fatal(a.Package)
		}
		delete(want, a.Package)
	}
	if len(want) > 0 {
		t.Fatal(want)
	}
	r.match(answer{component{"npm", "lodash", "4.17.15"}, []advisory{{ID: "GHSA-35jh-r3h4-6jhm", Aliases: []string{"MAL-1", "CVE-1"}}}, []group{{IDs: []string{"GHSA-35jh-r3h4-6jhm"}}}})
	if r.Vulnerabilities != 1 || len(r.Only) != 1 || r.Only[0].Lock != "one" || len(r.Related) != 1 || r.Related[0].Lock != "two" || len(r.Malicious) != 1 {
		t.Fatal(r.osvReport)
	}
}

func TestMaliciousOverlap(t *testing.T) {
	r := sample()
	r.packages = inventoryOSV{}
	p := component{"npm", "demo", "1"}
	r.packages.add(p, "file", "CVE-1")
	r.match(answer{p, []advisory{{ID: "MAL-1", Aliases: []string{"CVE-1"}}}, []group{{IDs: []string{"MAL-1"}}}})
	if r.Vulnerabilities != 0 || len(r.Only) != 0 || len(r.Related) != 1 || !slices.Equal(r.Related[0].IDs, []string{"MAL-1"}) || !slices.Equal(r.Malicious, []component{p}) {
		t.Fatal(r.osvReport)
	}
}

func TestRustOSV(t *testing.T) {
	for _, info := range []string{"unmaintained", "unsound", "", "notice"} {
		r := sample()
		var a answer
		must(json.Unmarshal([]byte(fmt.Sprintf(`{"package":{"name":"a","ecosystem":"crates.io","version":"1"},"vulnerabilities":[{"id":"RUSTSEC-1","affected":[{"package":{"name":"a","ecosystem":"crates.io"},"database_specific":{"informational":%q}}]}],"groups":[{"ids":["RUSTSEC-1"]}]}`, info)), &a))
		r.packages = inventoryOSV{}
		r.packages.add(a.Package, "file")
		r.match(a)
		if len(r.Only) != 1 || (r.Vulnerabilities == 0) != (info == "unmaintained") {
			t.Fatal(info, r.osvReport)
		}
	}
}

func TestOSVPreflight(t *testing.T) {
	f := newLab(t)
	must(os.Remove(f.home + "/osv/npm.json"))
	write(f.home+"/skip-osv", nil)
	if got := f.scan(t, 3); got.Only == nil || got.Related == nil || got.Malicious == nil || got.OSV == nil || len(got.OSV) != 0 {
		t.Fatal(got.osvReport)
	}
	if events := read(f.home + "/events"); string(events) != "semgrep\nupdate\nfixture\ntrivy\n" {
		t.Fatal(string(events))
	}
	seedOSV(f.home, "npm")
	must(os.Remove(f.home + "/skip-osv"))
	f.scan(t, 0)
	before := string(read(f.home + "/events"))
	must(os.Remove(f.home + "/osv/npm.json"))
	f.scan(t, 3)
	if string(read(f.home+"/events")) != before+"semgrep\ntrivy\n" {
		t.Fatal("engine ran with missing OSV store")
	}
}

func TestOSVLinks(t *testing.T) {
	for _, part := range []string{"osv", "osv/npm", "osv/npm.json", "archive"} {
		t.Run(part, func(t *testing.T) {
			f := newLab(t)
			p := seedOSV(f.home, "npm")
			if part == "archive" {
				part = "osv/npm/" + p.SHA256 + ".zip"
			}
			path := f.home + "/" + part
			must(os.Rename(path, path+".real"))
			must(os.Symlink(path+".real", path))
			f.scan(t, 3)
		})
	}
}

func rustRecord(id, info string) advisory {
	var v advisory
	must(json.Unmarshal([]byte(fmt.Sprintf(`{"id":%q,"affected":[{"package":{"name":"a","ecosystem":"crates.io"},"database_specific":{"informational":%q}}]}`, id, info)), &v))
	return v
}

func TestOSVLine(t *testing.T) {
	r := sample()
	r.Commit = "abcdef012345"
	r.Locks["a"] = &lockfile{kind: "cargo"}
	r.Vulnerabilities = 2
	if strings.Contains(r.line(2), "only in OSV") {
		t.Fatal(r.line(2))
	}
	r.packages = inventoryOSV{}
	p := component{"crates.io", "a", "1"}
	r.packages.add(p, "a")
	r.match(answer{p, []advisory{rustRecord("ALT-1", "unmaintained"), {ID: "RUSTSEC-2"}}, []group{{IDs: []string{"ALT-1"}}, {IDs: []string{"RUSTSEC-2"}}}})
	r.Engines = map[string]engineStatus{"osv-scanner": {Status: "ok"}}
	want := "FINDINGS commit abcdef012345: 0 files, 0 lock files, 0 code findings, 3 vulnerabilities (1 only in OSV, 0 packages known as malicious), 0 credentials, 0 excluded; not covered: 0; partly read: 0"
	if got := r.line(1); got != want {
		t.Fatal(got)
	}
}

func TestMixedOSV(t *testing.T) {
	for _, mode := range []string{"rows", "records", "malicious", "foreign"} {
		r := sample()
		p := component{"crates.io", "a", "1"}
		r.packages = inventoryOSV{}
		r.packages.add(p, "a")
		v := rustRecord("RUSTSEC-1", "unmaintained")
		w := rustRecord("RUSTSEC-2", "unsound")
		g := group{IDs: []string{v.ID}}
		want, bad := 1, 0
		switch mode {
		case "malicious":
			g.Aliases = []string{"MAL-1"}
			bad = 1
		case "records":
			g.IDs = []string{w.ID, v.ID}
		case "rows":
			v.Affected = append(w.Affected, v.Affected...)
		case "foreign":
			w.Affected[0].Package.Name = "other"
			v.Affected = append(v.Affected, w.Affected...)
			want = 0
		}
		r.match(answer{p, []advisory{v, w}, []group{g}})
		if r.Vulnerabilities != want || len(r.Malicious) != bad {
			t.Fatal(mode, r.osvReport)
		}
	}
}

func TestOSVNotes(t *testing.T) {
	r := sample()
	p := component{"Go", "a", "1"}
	r.packages = inventoryOSV{}
	r.packages.add(p, "file", "GO-2", "GO-1", "CVE-1")
	var v advisory
	must(json.Unmarshal([]byte(`{"id":"CVE-1","affected":[
	{"package":{"name":"a","ecosystem":"Go"},"database_specific":{"last_known_affected_version_range":"< 2"}},
	{"package":{"name":"b","ecosystem":"Go"},"database_specific":{"last_known_affected_version_range":"foreign"}},
	{"package":{"name":"a","ecosystem":"Go"},"database_specific":{"last_known_affected_version_range":"fixed"},"ranges":[{"events":[{"fixed":"2"}]}]}]}`), &v))
	r.match(answer{p, []advisory{v}, []group{{IDs: []string{"CVE-1"}, Aliases: []string{"GO-2", "GO-1"}}}})
	want := []string{"GO-1 was not returned for this version", "GO-2 was not returned for this version", "last known affected < 2"}
	if len(r.Only) != 0 || len(r.Related) != 1 || len(r.Related[0].IDs) != 0 || !slices.Equal(r.Related[0].Notes, want) {
		t.Fatal(r.osvReport)
	}
}

func TestTrivyOverlap(t *testing.T) {
	for _, tc := range []struct {
		kind, name, version string
		p                   component
	}{
		{"pip", "Demo_Kit.Name", "1", component{"PyPI", "demo-kit-name", "1"}},
		{"gomod", "mod", "v1", component{"Go", "mod", "1"}},
	} {
		r := sample()
		r.Locks["file"] = &lockfile{kind: tc.kind}
		r.trivy([]byte(fmt.Sprintf(`{"SchemaVersion":2,"Results":[{"Type":%q,"Target":"p/file","Packages":[{"Name":%q,"Version":%q}],"Vulnerabilities":[{"VulnerabilityID":"CVE-1","VendorIDs":["VENDOR-1"],"PkgName":%q,"InstalledVersion":%q}]}]}`, tc.kind, tc.name, tc.version, tc.name, tc.version)), false)
		r.match(answer{tc.p, []advisory{{ID: "OSV-1"}}, []group{{IDs: []string{"OSV-1"}, Aliases: []string{"VENDOR-1"}}}})
		if r.Vulnerabilities != 1 || len(r.Only) != 0 || len(r.Related) != 1 || !slices.Equal(r.Related[0].IDs, []string{"OSV-1"}) {
			t.Fatal(tc, r.osvReport)
		}
	}
}

func TestOSVSplit(t *testing.T) {
	var l osvLog
	msg := "Error running vulnmatch/osvlocal enricher"
	for _, b := range []byte(msg) {
		_, _ = l.Write([]byte{b})
	}
	if !l.bad {
		t.Fatal(msg)
	}
}

func TestOSVReasons(t *testing.T) {
	r := sample()
	r.home = t.TempDir()
	for _, tc := range []struct {
		digest      string
		age, source time.Duration
		reason      string
	}{
		{"../invalid", 0, 0, "damaged"},
		{hash(nil), 0, 0, "missing"},
		{hash(nil), 25 * time.Hour, 26 * time.Hour, "24 hours"},
		{hash(nil), 0, 8 * 24 * time.Hour, "7 days"},
	} {
		p := seedOSV(r.home, "npm")
		p.SHA256 = tc.digest
		now := time.Now()
		p.Checked = now.Add(-tc.age)
		p.LastModified = now.Add(-tc.source)
		atomic(r.home+"/osv/npm.json", encode(p))
		func() {
			defer func() {
				f, ok := recover().(failure)
				if !ok || f.code != 3 || !strings.Contains(f.reason, tc.reason) || !strings.Contains(f.reason, "npm") || !strings.Contains(f.reason, "factory-scan update-db") {
					t.Fatal(tc, f)
				}
			}()
			r.database("npm")
		}()
	}
}
