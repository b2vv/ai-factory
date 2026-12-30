package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"maps"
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
type entry struct {
	name, real, protocol string
	explicit             bool
}

var simple = regexp.MustCompile("^[a-zA-Z0-9*^~<>=|. +_-]+$")

// Berry can quote several descriptors together. A range can also contain commas.
var packageName = regexp.MustCompile("^(@[^/]+/)?[A-Za-z_][A-Za-z0-9._-]*$")
var nextDescriptor = regexp.MustCompile("^(@[^@/ ,]+/)?[^@ ,]+@")

func descriptors(h string) []string {
	var parts []string
	start := 0
	var quote rune
	for i, c := range h {
		if quote != 0 && c == quote {
			quote = 0
		} else if quote == 0 && (c == '"' || c == '\'') {
			quote = c
		} else if c == ',' {
			if quote != 0 && !nextDescriptor.MatchString(strings.TrimSpace(h[i+1:])) {
				continue
			}
			parts = append(parts, h[start:i])
			start = i + 1
		}
	}
	return append(parts, h[start:])
}
func headers(data []byte, file string) []entry {
	bad := fmt.Sprintf("invalid header in %q", file)
	pending := false
	var entries []entry
	for line := range strings.Lines(string(data)) {
		if strings.TrimSpace(line) == "" || strings.HasPrefix(strings.TrimSpace(line), "#") {
			continue
		}
		if strings.HasPrefix(line, " ") || strings.HasPrefix(line, "\t") {
			continue
		}
		h := strings.TrimSpace(line)
		if pending {
			trust(h == ":", bad)
			pending = false
			continue
		}
		if h == "__metadata:" {
			continue
		}
		if strings.HasPrefix(h, "? ") {
			pending = true
			h = strings.TrimSpace(h[2:])
		} else {
			trust(strings.HasSuffix(h, ":"), bad)
			h = strings.TrimSuffix(h, ":")
		}
		trust(strings.Count(h, `"`)%2 == 0 && strings.Count(h, "'")%2 == 0, bad)
		for _, part := range descriptors(h) {
			part = strings.Trim(strings.TrimSpace(part), `"'`)
			trust(len(part) >= 2, bad)
			i := strings.Index(part[1:], "@") + 1
			trust(i > 0 && (i+1 == len(part) || filled(part[i+1:])) && !strings.ContainsAny(part[:i], " \t"), bad)
			name, v := part[:i], part[i+1:]
			if strings.HasPrefix(name, "@") {
				scope, base, _ := strings.Cut(name, "/")
				trust(len(scope) > 1 && filled(base) && !strings.Contains(base, "/"), bad)
			}
			e := entry{name: name, explicit: pending}
			if rest, ok := strings.CutPrefix(v, "npm:"); ok {
				trust(filled(rest), bad)
				if j := strings.LastIndex(rest, "@"); j > 0 {
					trust(filled(rest[j+1:]), bad)
					e.real = rest[:j]
				} else if packageName.MatchString(rest) {
					e.real = rest
				}
			} else if v != "" && !simple.MatchString(v) {
				proto, _, has := strings.Cut(v, ":")
				switch proto {
				case "workspace", "link", "portal", "file", "patch", "git", "github", "git+https", "http", "https", "exec":
					e.protocol = proto
				default:
					e.protocol = "other source"
					if !has && strings.Contains(v, "/") {
						e.protocol = "git"
					}
				}
			}
			entries = append(entries, e)
		}
	}
	trust(!pending, bad)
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
	partial := map[string]bool{}
	for _, e := range report.Errors {
		var kind string
		var list []json.RawMessage
		if json.Unmarshal(e.Type, &list) == nil && len(list) > 0 {
			e.Type = list[0]
		}
		json.Unmarshal(e.Type, &kind)
		if (kind != "PartialParsing" && kind != "Timeout") || e.Level != "warn" || e.Path == "" {
			fmt.Fprintf(os.Stderr, "Semgrep %q at %q; see scan-exclude.json\n", kind, e.Path)
			fail(2, "Semgrep error")
		}
		partial[normalized(e.Path)] = true
	}
	r.Partly = slices.Sorted(maps.Keys(partial))
	seen := map[string]bool{}
	for _, p := range report.Paths.Scanned {
		trust(p != nil, "invalid scanned path")
		seen[normalized(*p)] = true
	}
	for p := range r.Sources {
		trust(seen[p], fmt.Sprintf("source omitted %q; see scan-exclude.json", p))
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
		trust(filled(t) && filled(g.Type) && g.Packages != nil, fmt.Sprintf("invalid Trivy inventory %q", t))
		names := map[string]bool{}
		for _, p := range g.Packages {
			if p.Relationship == "root" || p.Relationship == "workspace" {
				continue
			}
			trust(filled(p.Name) && filled(p.Version), fmt.Sprintf("invalid package %q in %q", p.Name, t))
			names[p.Name] = true
		}
		if path.Base(t) == "yarn.lock" {
			trust(groups[t] == nil && g.Type == "yarn", fmt.Sprintf("invalid Yarn target %q", t))
			groups[t] = names
		}
		for _, v := range g.Vulnerabilities {
			trust(filled(v.VulnerabilityID) && filled(v.PkgName) && filled(v.InstalledVersion), fmt.Sprintf("invalid vulnerability for %q in %q", v.PkgName, t))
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
		trust(len(entries) > 0, fmt.Sprintf("unreadable %q", lock))
		covered := false
		for _, e := range entries {
			key := lock + "#" + e.name
			switch {
			case e.explicit:
				r.Missed[key] = "entry not read by Trivy"
			case groups[lock][e.name] || groups[lock][e.real]:
				covered = covered || e.protocol == ""
			case e.protocol == "":
				fail(2, fmt.Sprintf("missing Yarn package %q in %q", e.name, lock))
			case r.Missed[key] == nil:
				r.Missed[key] = e.protocol
			}
		}
		if covered {
			r.Dependencies = append(r.Dependencies, lock)
		}
	}
	slices.Sort(r.Dependencies)
}
func (r *run) dependencies(lock string, pkg []byte) {
	entries := r.Locks[lock]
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
