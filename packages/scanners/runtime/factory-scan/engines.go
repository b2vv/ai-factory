package main

import (
	"bytes"
	_ "embed"
	"encoding/json"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"
)

//go:embed compose.json
var template []byte

//go:embed rules/baseline.yaml
var baseline []byte

//go:embed fixture/yarn.lock
var fixture []byte

const ruleHint = "rules missing or damaged, run factory-scan install"

func (r *run) rules() {
	need(realFolder(r.home+"/rules"), ruleHint)
	r.verifyStore(r.home+"/rules/"+inputs.Revision, true)
}
func (r *run) verifyStore(store string, copyRules bool) {
	msg := "move " + store + " away, then repeat factory-scan install"
	if copyRules {
		msg = ruleHint
	}
	count := 0
	need(filepath.WalkDir(store, func(p string, d fs.DirEntry, err error) error {
		need(err == nil && (d.IsDir() || d.Type().IsRegular()), msg)
		if d.IsDir() {
			ls, e := os.ReadDir(p)
			need(e == nil && len(ls) > 0, msg)
			if !copyRules {
				info, e := d.Info()
				need(e == nil && (info.Mode().Perm() == 0700 || info.Mode().Perm() == 0555), msg)
			}
		} else {
			count++
		}
		return nil
	}) == nil && count == len(inputs.Files)-1+len(inputs.Notices), msg)
	for _, set := range []map[string]string{inputs.Files, inputs.Notices} {
		for p, digest := range set {
			trust(r.ctx.Err() == nil, "rules interrupted")
			b := baseline
			if p != "baseline.yaml" {
				file := store + "/" + strings.TrimPrefix(p, "semgrep-rules/")
				st, e := os.Lstat(file)
				need(e == nil && st.Mode().IsRegular() && (copyRules || st.Mode().Perm() == 0444) && st.Size() <= 10<<20, msg)
				b, e = os.ReadFile(file)
				need(e == nil, msg)
			}
			need(hash(b) == digest, msg)
			if copyRules && inputs.Files[p] != "" {
				write(r.dir+"/rules/"+p, b)
				must(os.Chmod(r.dir+"/rules/"+p, 0400))
			}
		}
	}
}

type object map[string]any

const inputPath = "/in/osv-scanner.json"

func mount(src, target string, ro bool) object {
	return object{"type": "bind", "source": src, "target": target, "read_only": ro, "bind": object{"create_host_path": false}}
}
func (r *run) compose(name string) {
	services := map[string]object{}
	must(json.Unmarshal(template, &services))
	image := name
	if name == "update" || name == "fixture" {
		image = "trivy"
	}
	templateName := image
	if name == "osv" {
		templateName = "trivy"
	}
	s := services[templateName]
	s["image"] = r.Images[image]
	s["platform"] = r.platform
	s["user"] = fmt.Sprintf("%d:%d", os.Getuid(), os.Getgid())
	s["labels"] = []string{r.label, "factory-scan.run=" + r.id}
	src := r.dir + "/src"
	if name == "trivy" {
		src = r.dir + "/deps"
	}
	if name == "fixture" {
		src = r.dir + "/fixture"
	}
	vols := []object{mount(src, "/src", true)}
	db := mount(r.home+"/db", "/cache", true)
	switch name {
	case "osv":
		vols = r.osvMounts(s)
	case "update":
		db["read_only"] = false
		vols = []object{db}
		s["working_dir"] = "/tmp"
		s["network_mode"] = "bridge"
		s["tmpfs"] = []string{"/tmp:rw,noexec,nosuid,size=512m"}
		s["command"] = strings.Fields("image --download-db-only --disable-telemetry --cache-dir /cache --db-repository ghcr.io/aquasecurity/trivy-db:2")
	case "semgrep":
		s["cpus"] = r.cpus
		vols = append(vols, mount(r.dir+"/rules", "/rules", true))
	default:
		vols = append(vols, db)
	}
	s["volumes"] = vols
	doc := object{"name": r.id, "services": object{name: s}}
	write(r.dir+"/compose.json", bytes.ReplaceAll(encode(doc), []byte("$"), []byte("$$")))
}

type tail []byte

func (t *tail) Write(b []byte) (int, error) {
	n := len(b)
	if n >= 4096 {
		*t = append((*t)[:0], b[n-4096:]...)
	} else {
		*t = append(*t, b...)
		*t = (*t)[max(0, len(*t)-4096):]
	}
	return n, nil
}
func (r *run) engine(name string) (data []byte) {
	r.compose(name)
	cmd := exec.CommandContext(r.ctx, r.settings.Compose, "-f", "compose.json", "run", "--rm", "-T", name)
	cmd.Dir = r.dir
	cmd.Env = r.env
	cmd.WaitDelay = 250 * time.Millisecond
	var buf limited
	var log osvLog
	cmd.Stdout = &buf
	cmd.Stderr = &log
	if err := cmd.Start(); err != nil {
		fail(2, "cannot start Compose: "+err.Error())
	}
	r.cleanupEnd = time.Time{}
	r.launched = true
	err := cmd.Wait()
	expected := 0
	if name == "osv" {
		expected = 1
	}
	defer func() {
		if x := recover(); x != nil {
			if name == "update" || name == "fixture" {
				p := r.home + "/update-error.txt"
				atomic(p, log.tail)
				fmt.Fprintln(os.Stderr, "DB service log:", p)
			} else if r.out != nil && len(log.tail) > 0 {
				r.publish(name+".stderr", log.tail)
			}
			if f, ok := x.(failure); ok && len(log.tail) > 0 && cmd.ProcessState.ExitCode() != expected {
				panic(failure{f.code, diagnostic(f.reason, log.tail)})
			}
			panic(x)
		}
	}()
	trust(r.ctx.Err() == nil, "engine interrupted")
	data = buf.Bytes()
	switch name {
	case "osv":
		trust(cmd.ProcessState.ExitCode() == expected && !log.bad, "OSV engine failure")
		r.checkOSV(data)
	case "update":
		need(err == nil, "DB service failed")
	case "semgrep":
		trust(err == nil, "Semgrep failed")
		r.semgrep(data)
	case "trivy":
		trust(err == nil, "Trivy failed")
		r.trivy(data, false)
	case "fixture":
		need(guard(func() { r.trivy(data, true) }) == 0 && err == nil, "DB fixture failed")
	}
	return data
}

type record struct {
	Version   int
	UpdatedAt time.Time
	Size      int64
}

func (r *run) usable() bool {
	d := r.home + "/db/"
	var last record
	b, e := os.ReadFile(d + "last.json")
	if e != nil || json.Unmarshal(b, &last) != nil || last.Version != 2 {
		return false
	}
	st, e := os.Lstat(d + "complete")
	if e != nil || !st.Mode().IsRegular() {
		return false
	}
	info, e := os.Lstat(d + "db/trivy.db")
	if e != nil || !info.Mode().IsRegular() || info.Size() != last.Size || last.Size <= 0 {
		return false
	}
	var meta record
	b, e = os.ReadFile(d + "db/metadata.json")
	if e != nil || json.Unmarshal(b, &meta) != nil || meta.Version != 2 || !meta.UpdatedAt.Equal(last.UpdatedAt) {
		return false
	}
	r.dbSize = last.Size
	r.Updated = last.UpdatedAt
	age := time.Since(last.UpdatedAt)
	return age >= 0 && age <= 24*time.Hour
}

var engineNames = map[string]string{"semgrep": "Semgrep", "trivy": "Trivy", "osv": "osv-scanner"}
var digest = regexp.MustCompile(`sha256:[0-9a-f]{64}`)
var sensitive = regexp.MustCompile(`(?i)(?:authorization|bearer|passw(?:or)?d|pwd|token|secret|api[-_]?key|credentials?)["']?(?:\s*[=:]\s*|\s+)(?:bearer\s+|basic\s+)?(?:"[^"]*"|'[^']*'|[^\s&]+)|://[^ /]+@|[a-z0-9_+=-]{40,}`)
var colour = regexp.MustCompile(`\x1b\[[0-9;:]*m`)
var controlChars = regexp.MustCompile(`[^\p{L}\p{M}\p{N}\p{P}\p{S} ]`)

func diagnostic(reason string, log tail) string {
	for _, line := range slices.Backward(strings.Split(string(log), "\n")) {
		line = strings.TrimSpace(controlChars.ReplaceAllString(colour.ReplaceAllString(line, ""), " "))
		if line == "" {
			continue
		}
		line = digest.ReplaceAllStringFunc(line, func(d string) string { return d[:19] + "…" })
		line = sensitive.ReplaceAllString(line, "[redacted]")
		line = secret.ReplaceAllString(line, "[redacted]")
		chars := []rune(line)
		return reason + ": " + string(chars[:min(len(chars), 300)])
	}
	return reason
}
func (r *run) failed(name string, f failure) {
	if !r.updater {
		trust(r.ctx.Err() == nil, "engine interrupted")
		r.Code = max(r.Code, f.code)
		r.Engines[name] = engineStatus{"failed", f.reason}
	}
}
func (r *run) check(name string, prepare func()) {
	label := engineNames[name]
	if r.Engines[label].Status == "failed" {
		return
	}
	trust(r.ctx.Err() == nil, "engine interrupted")
	problem := attempt(func() {
		prepare()
		r.publish(name+".json", r.engine(name))
	})
	switch {
	case problem == ioFailure:
		panic(problem)
	case problem.code != 0:
		r.failed(label, problem)
	default:
		r.Engines[label] = engineStatus{Status: "ok"}
	}
}
func (r *run) scan() {
	if r.Engines["osv-scanner"].Status != "failed" {
		for _, l := range r.Locks {
			r.OSV[ecosystems[l.kind]] = pointer{}
		}
	}
	if len(r.Sources) > 0 {
		r.check("semgrep", r.rules)
	}
	if len(r.Locks) > 0 {
		r.matchers()
	}
	need(r.Code != 0 || r.Files+len(r.Dependencies) > 0, "nothing covered")
}
func (r *run) matchers() {
	scannerDir(r.home + "/db")
	l := lock(r.ctx, r.home+"/db.lock", syscall.LOCK_SH)
	if !r.current() {
		l.Close()
		r.update(false)
		l = lock(r.ctx, r.home+"/db.lock", syscall.LOCK_SH)
	}
	defer l.Close()
	defer r.finishDB()
	r.check("trivy", func() { need(r.usable(), "Trivy database unavailable. Run factory-scan update-db.") })
	if r.Engines["Trivy"].Status == "failed" {
		r.Vulnerabilities = 0
		r.packages = inventoryOSV{}
		for file, l := range r.Locks {
			for p := range l.required {
				r.packages.add(tuple(l.kind, p.name, p.version), file)
			}
		}
	}
	r.check("osv", func() {
		for e := range r.OSV {
			r.OSV[e] = r.database(e)
		}
	})
	if r.Engines["osv-scanner"].Status == "ok" && len(r.Dependencies) == 0 {
		r.Dependencies = slices.Sorted(maps.Keys(r.Locks))
	}
}
func atomic(p string, b []byte) {
	write(p+".tmp", b)
	must(os.Rename(p+".tmp", p))
}

var freeSpace = func(d string) int64 {
	var stat syscall.Statfs_t
	must(syscall.Statfs(d, &stat))
	return int64(stat.Bavail) * int64(stat.Bsize)
}

func (r *run) update(force bool) {
	scannerDir(r.home + "/db")
	l := lock(r.ctx, r.home+"/db.lock", syscall.LOCK_EX)
	defer l.Close()
	need(!r.downloaded, "DB unusable after download")
	r.downloaded = true
	defer r.finishDB()
	current := !force && r.current()
	if current && !r.updater {
		return
	}
	if !current {
		r.sweepDB()
	}
	var failures []string
	code := 3
	status := "current"
	problem := attempt(func() {
		if force || (!current && !r.usable() && r.Engines["Trivy"].Status != "failed") {
			if r.updater {
				image := r.Images["trivy"]
				_, ok := r.docker(r.ctx, "image", "inspect", image)
				need(ok, imageHint(image))
			}
			status = "updated"
			r.trivyUpdate()
		}
	})
	if problem.reason != "" {
		r.failed("Trivy", problem)
		code = problem.code
		status = "failed: " + problem.reason
		failures = append(failures, "Trivy: "+problem.reason)
	}
	r.stores = append(r.stores, storeLine("Trivy", status, r.Updated, r.dbSize))
	trust(r.ctx.Err() == nil, "update interrupted")
	archiveStart := len(failures)
	var imageFailure failure
	if r.updater && !current {
		if _, ok := r.docker(r.ctx, "image", "inspect", r.Images["osv"]); !ok {
			imageFailure = failure{3, imageHint(r.Images["osv"])}
		}
	}
	for i, e := range slices.Sorted(maps.Keys(r.OSV)) {
		var p pointer
		status := "current"
		if force || (!current && !r.ready(e)) {
			status = "updated"
			problem := imageFailure
			if problem.code == 0 {
				problem = attempt(func() { p = r.refresh(e, len(r.OSV)-i) })
			}
			if problem.code != 0 {
				status = "failed: " + problem.reason
				if realFolder(r.home + "/osv") {
					attempt(func() { p = previous(r.home + "/osv/" + e + ".json") })
				}
				msg := "OSV database for " + e + ": " + problem.reason
				failures = append(failures, msg)
			}
		} else {
			p = r.OSV[e]
		}
		r.stores = append(r.stores, storeLine(e, status, p.LastModified, p.Size))
		trust(r.ctx.Err() == nil, "update interrupted")
	}
	if len(failures) > archiveStart && !r.updater {
		r.failed("osv-scanner", failure{3, strings.Join(failures[archiveStart:], "; ") + ". Run factory-scan update-db."})
	}
	if len(failures) > 0 && r.updater {
		fail(code, strings.Join(failures, "; "))
	}
}

func (r *run) sweepDB() {
	runs := lock(r.ctx, r.home+"/runs.lock", syscall.LOCK_EX)
	defer runs.Close()
	r.sweep(true)
}

func storeLine(name, status string, date time.Time, size int64) string {
	if date.IsZero() {
		return name + " " + status + ", date unknown, size unknown"
	}
	return fmt.Sprintf("%s %s, %s, %d bytes", name, status, date.UTC().Format(time.RFC3339), size)
}

// Capture only expected scanner failures so the other stores still get their turn.
func attempt(fn func()) (result failure) {
	defer func() {
		if x := recover(); x != nil {
			f, ok := x.(failure)
			if !ok {
				panic(x)
			}
			result = f
		}
	}()
	fn()
	return
}

func (r *run) ready(e string) bool {
	return attempt(func() { r.OSV[e] = r.database(e) }).code == 0
}

func (r *run) current() bool {
	if !r.usable() {
		return false
	}
	for e := range r.OSV {
		if !r.ready(e) {
			return false
		}
	}
	return true
}

func (r *run) trivyUpdate() {
	d := r.home + "/db/"
	const hint = "; deleting last.json accepts the next DB as a first one"
	var old record
	if b, e := os.ReadFile(d + "last.json"); !os.IsNotExist(e) {
		need(e == nil && json.Unmarshal(b, &old) == nil && old.Size > 0 && !old.UpdatedAt.IsZero(), "invalid last.json"+hint)
	}
	available := freeSpace(d)
	var size int64
	if st, e := os.Lstat(d + "db/trivy.db"); e == nil && st.Mode().IsRegular() {
		size = st.Size()
	}
	need(available+size >= 5000000000, "need 5 GB free")
	trust(r.ctx.Err() == nil, "update interrupted")
	if e := os.Remove(d + "complete"); !os.IsNotExist(e) {
		must(e)
	}
	must(os.RemoveAll(d + "db"))
	r.engine("update")
	var now record
	need(json.Unmarshal(read(d+"db/metadata.json"), &now) == nil && now.Version == 2, "bad DB metadata")
	st, e := os.Lstat(d + "db/trivy.db")
	need(e == nil && st.Mode().IsRegular(), "no DB")
	now.Size = st.Size()
	need(!now.UpdatedAt.Before(old.UpdatedAt) && !now.UpdatedAt.After(time.Now()) && !now.UpdatedAt.IsZero(), fmt.Sprint("UpdatedAt ", now.UpdatedAt, " previous ", old.UpdatedAt, hint))
	need(old.Size == 0 && now.Size >= 100000000 || old.Size > 0 && now.Size >= old.Size-old.Size/3, fmt.Sprint("size ", now.Size, " previous ", old.Size, hint))
	write(r.dir+"/fixture/yarn.lock", fixture)
	r.engine("fixture")
	age := time.Since(now.UpdatedAt)
	need(age <= 24*time.Hour, fmt.Sprintf("upstream DB is %d hours old", int(age.Hours())))
	trust(r.ctx.Err() == nil, "DB check interrupted")
	atomic(d+"last.json", encode(now))
	atomic(d+"complete", nil)
	r.dbSize, r.Updated = now.Size, now.UpdatedAt
}
