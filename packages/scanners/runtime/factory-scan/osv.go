package main

import (
	"bytes"
	"cmp"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"os"
	"slices"
	"strings"
	"time"
)

type component struct{ Ecosystem, Name, Version string }

var ecosystems = map[string]string{"yarn": "npm", "npm": "npm", "gomod": "Go", "cargo": "crates.io", "pip": "PyPI"}

func tuple(kind, name, version string) component {
	switch kind {
	case "gomod":
		version = strings.TrimPrefix(version, "v")
	case "pip":
		name = pipName(name)
	}
	return component{ecosystems[kind], name, version}
}

var controls = map[component]string{
	{"npm", "lodash", "4.17.15"}:            "GHSA-35jh-r3h4-6jhm",
	{"Go", "golang.org/x/crypto", "0.30.0"}: "GO-2024-3321",
	{"PyPI", "jinja2", "2.10"}:              "PYSEC-2019-217",
	{"crates.io", "time", "0.1.42"}:         "RUSTSEC-2020-0071",
}

type inventoryOSV map[component]map[string][]string

func (m inventoryOSV) add(p component, file string, ids ...string) {
	if m[p] == nil {
		m[p] = map[string][]string{}
	}
	m[p][file] = append(m[p][file], ids...)
}

type pointer struct {
	SHA256                string
	Size                  int64
	LastModified, Checked time.Time
}
type finding struct {
	component
	Lock         string
	IDs, Notes   []string
	Unmaintained bool
}
type osvReport struct {
	Only      []finding          `json:"osv_only"`
	Related   []finding          `json:"related"`
	Malicious []component        `json:"malicious"`
	OSV       map[string]pointer `json:"osv"`
}

func (r *run) database(e string) pointer {
	d := r.home + "/osv/"
	const issue = "OSV database for %s %s. Run factory-scan update-db."
	msg := fmt.Sprintf(issue, e, "is damaged")
	missing := fmt.Sprintf(issue, e, "is missing")
	var p pointer
	st, err := os.Lstat(d + e + ".json")
	need(!os.IsNotExist(err), missing)
	need(realFolder(r.home+"/osv") && realFolder(d+e) && err == nil && st.Mode().IsRegular() && st.Size() <= 4096, msg)
	b, err := os.ReadFile(d + e + ".json")
	need(err == nil && json.Unmarshal(b, &p) == nil && p.Size > 0 && p.Size <= 1e9, msg)
	need(time.Since(p.Checked) >= 0 && !p.LastModified.After(p.Checked), msg)
	need(time.Since(p.Checked) <= 24*time.Hour, fmt.Sprintf(issue, e, "was checked more than 24 hours ago"))
	need(time.Since(p.LastModified) <= 7*24*time.Hour, fmt.Sprintf(issue, e, "has a source older than 7 days"))
	// A Trivy refresh releases db.lock. Reuse the hash only for the same pointer.
	if r.OSV[e] == p {
		return p
	}
	need(!strings.ContainsAny(p.SHA256, "/\x00"), msg)
	path := d + e + "/" + p.SHA256 + ".zip"
	st, err = os.Lstat(path)
	need(!os.IsNotExist(err), missing)
	need(err == nil && st.Mode().IsRegular() && st.Size() == p.Size, msg)
	f, err := os.Open(path)
	need(err == nil, msg)
	defer f.Close()
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(f, p.Size+1))
	trust(r.ctx.Err() == nil, "OSV interrupted")
	need(err == nil && n == p.Size && fmt.Sprintf("%x", h.Sum(nil)) == p.SHA256, msg)
	return p
}

func comparePackage(a, b component) int {
	return cmp.Or(strings.Compare(a.Ecosystem, b.Ecosystem), strings.Compare(a.Name, b.Name), strings.Compare(a.Version, b.Version))
}

func (r *run) osvMounts(s object) []object {
	s["working_dir"] = "/in"
	s["entrypoint"] = []string{"/osv-scanner"}
	s["environment"] = object{"HOME": "/tmp", "OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY": "/cache"}
	s["command"] = strings.Fields("scan source --offline --all-packages --all-vulns --config /in/empty.toml --format json -L osv-scanner:" + inputPath)
	vols := []object{mount(r.dir+"/in", "/in", true)}
	for c := range controls {
		if _, needed := r.OSV[c.Ecosystem]; needed && r.packages[c] == nil {
			r.packages[c] = map[string][]string{}
		}
	}
	for _, e := range slices.Sorted(maps.Keys(r.OSV)) {
		p := r.OSV[e]
		vols = append(vols, mount(r.home+"/osv/"+e+"/"+p.SHA256+".zip", "/cache/osv-scalibr/"+e+"/all.zip", true))
	}
	rows := make([]object, 0, len(r.packages))
	for _, p := range slices.SortedFunc(maps.Keys(r.packages), comparePackage) {
		rows = append(rows, object{"package": object{"name": p.Name, "version": p.Version, "ecosystem": p.Ecosystem}})
	}
	write(r.dir+"/in/empty.toml", nil)
	write(r.dir+inputPath, encode(object{"results": []object{{"packages": rows}}}))
	return vols
}

type osvLog struct {
	tail
	bad bool
}

func (l *osvLog) Write(b []byte) (int, error) {
	data := append(slices.Clone(l.tail[max(0, len(l.tail)-48):]), b...)
	l.bad = l.bad || bytes.Contains(data, []byte("could not load db for")) || bytes.Contains(data, []byte("Error running vulnmatch/osvlocal enricher"))
	return l.tail.Write(b)
}

type advisory struct {
	ID       string
	Aliases  []string
	Affected []struct {
		Package component
		DB      struct {
			Informational string
			Last          string `json:"last_known_affected_version_range"`
		} `json:"database_specific"`
		Ranges []struct{ Events []struct{ Fixed string } }
	}
}
type group struct{ IDs, Aliases []string }
type answer struct {
	Package         component
	Vulnerabilities []advisory
	Groups          []group
}
type list struct {
	Source   struct{ Path, Type string }
	Packages []answer
}
type document struct{ Results []list }

func (r *run) checkOSV(data []byte) {
	var d document
	trust(json.Unmarshal(data, &d) == nil && len(d.Results) == 1, "invalid OSV JSON")
	src := d.Results[0]
	trust(src.Source.Path == inputPath && src.Source.Type == "lockfile" && len(src.Packages) == len(r.packages), "invalid OSV source or coverage")
	pending := maps.Clone(r.packages)
	for _, a := range src.Packages {
		p := a.Package
		_, asked := pending[p]
		trust(asked, "unexpected or duplicate OSV package")
		delete(pending, p)
		ids := map[string]bool{}
		for _, v := range a.Vulnerabilities {
			trust(filled(v.ID) && !ids[v.ID], "invalid OSV record")
			ids[v.ID] = true
		}
		trust(controls[p] == "" || ids[controls[p]], "missing OSV control for "+p.Ecosystem)
		for _, g := range a.Groups {
			trust(len(g.IDs) > 0, "empty OSV group")
			for _, id := range g.IDs {
				trust(ids[id], "invalid OSV membership")
				delete(ids, id)
			}
		}
		trust(len(ids) == 0, "ungrouped OSV record")
	}
	slices.SortFunc(src.Packages, func(a, b answer) int { return comparePackage(a.Package, b.Package) })
	r.osvAnswered = true
	for _, a := range src.Packages {
		r.match(a)
	}
}

func (r *run) match(a answer) {
	p := a.Package
	files := r.packages[p]
	records := map[string]advisory{}
	for _, v := range a.Vulnerabilities {
		records[v.ID] = v
	}
	malicious := false
	slices.SortFunc(a.Groups, func(x, y group) int { return slices.Compare(x.IDs, y.IDs) })
	for _, g := range a.Groups {
		ids := map[string]bool{}
		f := finding{component: p, Unmaintained: p.Ecosystem == "crates.io"}
		aliases := slices.Concat(g.IDs, g.Aliases)
		for _, id := range g.IDs {
			v := records[id]
			aliases = append(aliases, v.Aliases...)
			found := false
			for _, row := range v.Affected {
				if row.Package.Name != p.Name || row.Package.Ecosystem != p.Ecosystem {
					continue
				}
				found = true
				f.Unmaintained = f.Unmaintained && row.DB.Informational == "unmaintained"
				fixed := false
				for _, span := range row.Ranges {
					fixed = fixed || slices.ContainsFunc(span.Events, func(event struct{ Fixed string }) bool { return event.Fixed != "" })
				}
				if !fixed && row.DB.Last != "" {
					f.Notes = append(f.Notes, "last known affected "+row.DB.Last)
				}
			}
			f.Unmaintained = f.Unmaintained && found
		}
		slices.Sort(aliases)
		for _, id := range slices.Compact(aliases) {
			ids[id] = true
			if strings.HasPrefix(id, "MAL-") {
				malicious = true
				f.Unmaintained = false
			}
			if strings.HasPrefix(id, "GO-") && records[id].ID == "" {
				f.Notes = append(f.Notes, id+" was not returned for this version")
			}
		}
		slices.Sort(f.Notes)
		for _, file := range slices.Sorted(maps.Keys(files)) {
			f.Lock = file
			extra := maps.Clone(ids)
			for _, id := range files[file] {
				delete(extra, id)
			}
			f.IDs = slices.Sorted(maps.Keys(extra))
			if len(extra) == len(ids) {
				r.Only = append(r.Only, f)
				if !f.Unmaintained {
					r.Vulnerabilities++
				}
			} else if len(extra) > 0 || len(f.Notes) > 0 {
				r.Related = append(r.Related, f)
			}
		}
	}
	if malicious && len(files) > 0 {
		r.Malicious = append(r.Malicious, p)
	}
}
