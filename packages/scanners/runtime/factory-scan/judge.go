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
	Locks   map[string]*lockfile
}
type entry struct {
	name, real, protocol string
}

var simple = regexp.MustCompile("^[a-zA-Z0-9*^~<>=|., +_-]+$")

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

type pair struct{ name, version string }
type lockfile struct {
	kind         string
	required     map[pair]bool
	names, links map[string]bool
}

func (r *run) readLock(file string, data []byte) *lockfile {
	l := &lockfile{lockKinds[path.Base(file)], map[pair]bool{}, map[string]bool{}, map[string]bool{}}
	switch l.kind {
	case "gomod":
		l.gomod(r, file, data)
	case "cargo":
		l.cargo(r, file, data)
	case "pip":
		l.pip(r, file, data)
	case "npm":
		l.npm(r, file, data)
	case "yarn":
		if emptyLock(data) {
			r.Missed[file] = "empty yarn.lock"
		} else {
			l.yarn(r, file, data)
		}
	}
	return l
}
func (r *run) gap(file, pos, name, reason string) {
	key := file + "#" + strings.ReplaceAll(strings.ReplaceAll(pos, "%", "%25"), "#", "%23")
	if packageName.MatchString(name) {
		key += "#" + name
	}
	r.Missed[key] = reason
}
func (l *lockfile) npm(r *run, file string, data []byte) {
	var doc struct {
		LockfileVersion int
		Packages        map[string]struct {
			Name, Version, Resolved string
			Link                    bool
		}
	}
	trust(json.Unmarshal(bytes.TrimPrefix(data, []byte("\ufeff")), &doc) == nil, fmt.Sprintf("invalid %q", file))
	if doc.LockfileVersion == 1 {
		r.Missed[file] = "old lock format"
		return
	}
	trust((doc.LockfileVersion == 2 || doc.LockfileVersion == 3) && doc.Packages != nil, fmt.Sprintf("invalid packages in %q", file))
	for key, p := range doc.Packages {
		if key == "" {
			continue
		}
		idx := strings.LastIndex("/"+key, "/node_modules/")
		installed := idx >= 0
		name := p.Name
		if installed {
			tail := key[idx+len("node_modules/"):]
			id, rest, _ := strings.Cut(tail, "/")
			if strings.HasPrefix(id, "@") {
				base, _, _ := strings.Cut(rest, "/")
				id += "/" + base
			}
			trust(filled(id) && !strings.HasSuffix(id, "/"), fmt.Sprintf("invalid package path %q in %q", key, file))
			if idx == 0 && tail == id {
				l.names[id] = true
			}
			if name == "" {
				name = id
			}
		}
		if p.Link || !installed {
			l.links[name] = true
		}
		if p.Link || !installed || !filled(p.Version) || strings.HasPrefix(p.Resolved, "file:") || strings.HasPrefix(p.Resolved, "git") {
			r.gap(file, key, name, "local or git package")
			continue
		}
		trust(filled(name), fmt.Sprintf("invalid name in %q at %q", file, key))
		l.required[pair{name, p.Version}] = true
	}
}
func parseDescriptors(h, bad string) []entry {
	var entries []entry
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
		e := entry{name: name}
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
	return entries
}

var versionLine = regexp.MustCompile(`^  version(?:[ \t]+"([^"\r\n]+)"|:[ \t]+("[^"]+"|'[^']+'|[^ \t"']+))[ \t]*$`)

func (l *lockfile) yarn(r *run, file string, data []byte) {
	var block []entry
	var version string
	var start, line int
	pending, explicit := false, false
	aliases := map[int]pair{}
	finish := func() {
		if block == nil {
			return
		}
		trust(!pending && filled(version), fmt.Sprintf("missing version or incomplete header in %q line %d", file, start))
		first := block[0]
		reason := first.protocol
		if explicit {
			reason = "entry not read by Trivy"
		} else if reason == "" {
			l.required[pair{first.name, version}] = true
			if first.real != "" && first.real != first.name {
				aliases[start] = pair{first.real, version}
			}
			return
		}
		r.gap(file, fmt.Sprint(start), first.name, reason)
	}
	for raw := range strings.Lines(string(data)) {
		line++
		h := strings.TrimSpace(raw)
		if h == "" || strings.HasPrefix(h, "#") {
			continue
		}
		bad := fmt.Sprintf("invalid header or version in %q line %d", file, line)
		if pending {
			trust(h == ":" && raw[0] == ':', bad)
			pending = false
			continue
		}
		if raw[0] == ' ' || raw[0] == '\t' {
			if block != nil && (raw == "  version" || strings.HasPrefix(raw, "  version:") || strings.HasPrefix(raw, "  version ") || strings.HasPrefix(raw, "  version\t")) {
				v := versionLine.FindStringSubmatch(strings.TrimRight(raw, "\r\n"))
				trust(v != nil && version == "", bad)
				version = strings.Trim(v[1]+v[2], "'\"")
				trust(filled(version) && !strings.ContainsAny(version, " \t"), bad)
			}
			continue
		}
		finish()
		block = nil
		if h == "__metadata:" {
			continue
		}
		start = line
		version = ""
		explicit = strings.HasPrefix(h, "? ")
		pending = explicit
		if explicit {
			h = strings.TrimSpace(h[2:])
		} else {
			trust(strings.HasSuffix(h, ":"), bad)
			h = strings.TrimSuffix(h, ":")
		}
		block = parseDescriptors(h, bad)
		for _, e := range block {
			l.names[e.name] = true
		}
	}
	finish()
	trust(len(l.names) > 0, fmt.Sprintf("unreadable %q", file))
	for pos, p := range aliases {
		if !l.required[p] {
			r.gap(file, fmt.Sprint(pos), p.name, "alias")
		}
	}
}
func normalized(p string) string {
	if rel, ok := strings.CutPrefix(p, "/src/"); ok {
		return rel
	}
	return strings.TrimPrefix(p, "./")
}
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
		if e.Level != "warn" || !filled(e.Path) {
			fmt.Fprintf(os.Stderr, "Semgrep %q at %q; see scan-exclude.json\n", kind, e.Path)
			fail(2, "Semgrep error")
		}
		p := normalized(e.Path)
		if kind == "PartialParsing" || kind == "Timeout" {
			if r.Missed[p] == nil {
				partial[p] = true
			}
		} else {
			r.Missed[p] = "not read by Semgrep"
			delete(partial, p)
			delete(r.Sources, p)
		}
	}
	r.Files = len(r.Sources)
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
	Vulnerabilities []struct {
		VulnerabilityID, PkgName, InstalledVersion string
		VendorIDs                                  []string
	}
}

func filled(s string) bool { return strings.TrimSpace(s) != "" }
func (r *run) trivy(data []byte, fixture bool) {
	var report struct {
		SchemaVersion int
		Results       []trivyResult
	}
	trust(json.Unmarshal(data, &report) == nil && report.SchemaVersion == 2 && report.Results != nil, "invalid Trivy JSON")
	found := false
	groups := map[string]map[pair]bool{}
	r.packages = inventoryOSV{}
	for _, g := range report.Results {
		t := normalized(g.Target)
		trust(filled(t) && filled(g.Type) && g.Packages != nil, fmt.Sprintf("invalid Trivy inventory %q", t))
		pairs := map[pair]bool{}
		lockPath, staged := strings.CutPrefix(t, "p/")
		l := r.Locks[lockPath]
		if staged && l != nil {
			trust(groups[lockPath] == nil && g.Type == l.kind, fmt.Sprintf("invalid target %q", t))
			groups[lockPath] = pairs
		}
		for _, p := range g.Packages {
			if p.Relationship == "root" || p.Relationship == "workspace" {
				continue
			}
			if p.Version == "" && staged && l != nil && l.kind == "npm" && filled(p.Name) && l.links[p.Name] {
				continue
			}
			trust(filled(p.Name) && filled(p.Version), fmt.Sprintf("invalid package %q in %q", p.Name, t))
			if g.Type == "pip" {
				p.Name = pipName(p.Name)
			}
			pairs[pair{p.Name, p.Version}] = true
		}
		for _, v := range g.Vulnerabilities {
			trust(filled(v.VulnerabilityID) && filled(v.PkgName) && filled(v.InstalledVersion), fmt.Sprintf("invalid vulnerability for %q in %q", v.PkgName, t))
			if fixture && g.Type == "yarn" && t == "yarn.lock" && v.PkgName == "minimist" && v.InstalledVersion == "1.2.0" && v.VulnerabilityID == "CVE-2020-7598" {
				found = true
			}
			if !fixture {
				r.Vulnerabilities++
				if staged && l != nil {
					r.packages.add(tuple(g.Type, v.PkgName, v.InstalledVersion), lockPath, append(v.VendorIDs, v.VulnerabilityID)...)
				}
			}
		}
	}
	if fixture {
		trust(found, "fixture CVE missing")
		return
	}
	for file, l := range r.Locks {
		for p := range l.required {
			trust(groups[file][p], fmt.Sprintf("missing package %q in %q at version %q", p.name, file, p.version))
		}
		for p := range groups[file] {
			r.packages.add(tuple(l.kind, p.name, p.version), file)
		}
		r.Dependencies = append(r.Dependencies, file)
	}
	slices.Sort(r.Dependencies)
}
func (r *run) dependencies(file string, l *lockfile, pkg []byte) {
	var m struct{ Dependencies, DevDependencies, OptionalDependencies map[string]string }
	if json.Unmarshal(pkg, &m) != nil || bytes.Equal(bytes.TrimSpace(pkg), []byte("null")) {
		r.gap(file, "package.json", "", "package.json not checked")
		return
	}
	for _, deps := range []map[string]string{m.Dependencies, m.DevDependencies, m.OptionalDependencies} {
		for n := range deps {
			if !l.names[n] {
				r.gap(file, "package.json/"+n, "", "not in "+path.Base(file))
			}
		}
	}
}
