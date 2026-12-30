package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"os"
	"path"
	"regexp"
	"slices"
	"strings"
)

type inventory struct {
	Sources map[string]bool
	Locks   map[string][]entry
}
type entry struct{ name, real, protocol string }

var simple = regexp.MustCompile("^[a-zA-Z0-9*^~<>=|. +_-]+$")

func headers(data []byte) []entry {
	var entries []entry
	for line := range strings.Lines(string(data)) {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(strings.TrimSpace(line), "#") {
			continue
		}
		if strings.HasPrefix(line, " ") || strings.HasPrefix(line, "\t") {
			continue
		}
		h, ok := strings.CutSuffix(strings.TrimSpace(line), ":")
		if !ok {
			continue
		}
		for part := range strings.SplitSeq(h, ",") {
			part = strings.Trim(strings.TrimSpace(part), "\"'")
			if len(part) < 3 {
				continue
			}
			i := strings.Index(part[1:], "@") + 1
			if i == 0 || i+1 >= len(part) {
				continue
			}
			name, v := part[:i], part[i+1:]
			e := entry{name: name}
			if rest, ok := strings.CutPrefix(v, "npm:"); ok {
				if j := strings.LastIndex(rest, "@"); j > 0 {
					e.real = rest[:j]
				}
			} else if !simple.MatchString(v) {
				e.protocol, _, _ = strings.Cut(v, ":")
				if e.protocol == v {
					e.protocol = "git"
				}
			}
			entries = append(entries, e)
		}
	}
	return entries
}
func normalized(p string) string { return strings.TrimPrefix(strings.TrimPrefix(p, "/src/"), "./") }
func (r *run) semgrep(data []byte) {
	var report struct {
		Results []struct {
			CheckID string `json:"check_id"`
		}
		Errors []struct {
			Type        json.RawMessage
			Level, Path string
		}
		Paths struct{ Scanned []*string }
	}
	trust(json.Unmarshal(data, &report) == nil && report.Results != nil && report.Errors != nil && report.Paths.Scanned != nil, "invalid Semgrep JSON")
	for _, e := range report.Errors {
		var kind string
		var list []json.RawMessage
		if json.Unmarshal(e.Type, &list) == nil && len(list) > 0 {
			e.Type = list[0]
		}
		json.Unmarshal(e.Type, &kind)
		if kind != "PartialParsing" || e.Level != "warn" || e.Path == "" {
			fmt.Fprintf(os.Stderr, "Semgrep %q at %q; see scan-exclude.json\n", kind, e.Path)
			fail(2, "Semgrep error")
		}
		r.Partly = append(r.Partly, normalized(e.Path))
	}
	seen := map[string]bool{}
	for _, p := range report.Paths.Scanned {
		trust(p != nil, "invalid scanned path")
		seen[normalized(*p)] = true
	}
	for p := range r.Sources {
		trust(seen[p], "source omitted; see scan-exclude.json")
	}
	for _, f := range report.Results {
		trust(strings.TrimSpace(f.CheckID) != "", "missing check_id")
	}
	r.Findings = len(report.Results)
}

type trivyResult struct {
	Target, Type    string
	Packages        []struct{ Name, Version, Relationship string }
	Vulnerabilities []struct{ VulnerabilityID, PkgName, InstalledVersion string }
}

func filled(s string) bool { return strings.TrimSpace(s) != "" }
func (r *run) trivy(data []byte, fixture bool) {
	var report struct {
		SchemaVersion int
		Results       []trivyResult
	}
	trust(json.Unmarshal(data, &report) == nil && report.SchemaVersion == 2 && report.Results != nil, "invalid Trivy JSON")
	found := false
	groups := map[string]map[string]bool{}
	for _, g := range report.Results {
		t := normalized(g.Target)
		trust(filled(t) && filled(g.Type) && g.Packages != nil, "invalid Trivy inventory")
		names := map[string]bool{}
		for _, p := range g.Packages {
			trust(filled(p.Name) && (p.Relationship == "root" || filled(p.Version)), "invalid package")
			if p.Relationship != "root" {
				names[p.Name] = true
			}
		}
		if path.Base(t) == "yarn.lock" {
			trust(groups[t] == nil && g.Type == "yarn", "invalid Yarn target")
			groups[t] = names
		}
		for _, v := range g.Vulnerabilities {
			trust(filled(v.VulnerabilityID) && filled(v.PkgName) && filled(v.InstalledVersion), "invalid vulnerability")
			if fixture && g.Type == "yarn" && t == "yarn.lock" && v.PkgName == "minimist" && v.InstalledVersion == "1.2.0" && v.VulnerabilityID == "CVE-2020-7598" {
				found = true
			}
			if !fixture {
				r.Vulnerabilities++
			}
		}
	}
	if fixture {
		trust(found, "fixture CVE missing")
		return
	}
	for lock, entries := range r.Locks {
		trust(len(entries) > 0, "unreadable yarn.lock")
		checked := map[string]bool{}
		for _, e := range entries {
			if e.protocol == "" {
				checked[e.name] = true
			}
		}
		for _, e := range entries {
			if e.protocol != "" && checked[e.name] {
				continue
			}
			if groups[lock][e.name] || groups[lock][e.real] {
				continue
			}
			trust(e.protocol != "", "missing Yarn package")
			r.Missed[lock+"#"+e.name] = e.protocol
		}
		r.Dependencies = append(r.Dependencies, lock)
	}
	slices.Sort(r.Dependencies)
}
func (r *run) dependencies(lock string, data, pkg []byte) {
	entries := headers(data)
	r.Locks[lock] = entries
	names := map[string]bool{}
	for _, e := range entries {
		names[e.name] = true
	}
	var m struct{ Dependencies, DevDependencies map[string]string }
	p := path.Join(path.Dir(lock), "package.json")
	if json.Unmarshal(pkg, &m) != nil || bytes.Equal(bytes.TrimSpace(pkg), []byte("null")) {
		r.Missed[p] = "package.json not checked"
		return
	}
	for _, deps := range []map[string]string{m.Dependencies, m.DevDependencies} {
		for n := range deps {
			if !names[n] {
				r.Missed[p+"#"+n] = "not in yarn.lock"
			}
		}
	}
}
