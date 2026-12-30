package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"maps"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
	"time"
)

//go:embed inputs.json
var pins []byte
var inputs struct {
	Revision, Upstream string
	Files, Notices     map[string]string
	Images             map[string]map[string]string
}
var grace, callLimit, quiet = 8 * time.Second, 3 * time.Second, time.Second / 2

type engineStatus struct {
	Status string `json:"status"`
	Error  string `json:"error"`
}
type result struct {
	Engines map[string]engineStatus `json:"engines"`
	osvReport
	Schema                    int                 `json:"schema"`
	Code                      int                 `json:"code"`
	Commit                    string              `json:"commit"`
	Dirty                     bool                `json:"dirty"`
	Files                     int                 `json:"files_scanned"`
	Dependencies              []string            `json:"dependencies"`
	Missed                    map[string]any      `json:"not_covered"`
	Partly                    []string            `json:"partly_read"`
	Exclusions                map[string]string   `json:"exclusions"`
	Credentials               []map[string]string `json:"credentials"`
	Revision                  string              `json:"rules_revision"`
	Updated                   time.Time           `json:"db_updated_at"`
	Images                    map[string]string   `json:"images"`
	Seconds                   float64             `json:"seconds"`
	Findings, Vulnerabilities int
}
type run struct {
	packages                                 inventoryOSV
	osvAnswered                              bool
	launched, updater, downloaded, acquiring bool
	stores                                   []string
	status                                   string
	cleanupEnd                               time.Time
	dbSize                                   int64
	result
	inventory
	ctx                                     context.Context
	home, dir, id, project, label, platform string
	settings                                struct{ Socket, Compose, Docker string }
	env                                     []string
	out                                     *os.Root
	lock                                    *os.File
	cpus                                    int
}
type failure struct {
	code   int
	reason string
}

func fail(code int, s string) { panic(failure{code, s}) }
func need(ok bool, s string) {
	if !ok {
		fail(3, s)
	}
}
func trust(ok bool, s string) {
	if !ok {
		fail(2, s)
	}
}

var ioFailure = failure{2, "local I/O failed"}

func must(err error) {
	if err != nil {
		panic(ioFailure)
	}
}
func encode(x any) []byte { b, e := json.Marshal(x); must(e); return b }
func write(p string, b []byte) {
	must(os.MkdirAll(filepath.Dir(p), 0700))
	must(os.WriteFile(p, b, 0600))
}
func read(p string) []byte {
	b, e := os.ReadFile(p)
	need(e == nil, "missing input: "+filepath.Base(p))
	return b
}
func hash(b []byte) string { return fmt.Sprintf("%x", sha256.Sum256(b)) }
func guard(fn func()) (code int) {
	defer func() {
		if recover() != nil {
			fmt.Fprintln(os.Stderr, "unexpected scanner failure")
			code = 2
		}
	}()
	f := attempt(fn)
	if f.code != 0 {
		fmt.Fprintln(os.Stderr, f.reason)
	}
	return f.code
}
func main() { os.Exit(execute(os.Args[1:])) }
func execute(args []string) (code int) {
	start := time.Now()
	r := &run{result: result{Schema: 2, osvReport: osvReport{Only: []finding{}, Related: []finding{}, Malicious: []component{}, OSV: map[string]pointer{}}, Dependencies: []string{}, Partly: []string{}, Credentials: []map[string]string{}, Missed: map[string]any{}, Exclusions: map[string]string{}, Images: map[string]string{}}, inventory: inventory{map[string]bool{}, map[string]*lockfile{}}}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	defer func() {
		if recover() != nil {
			code = 2
		}
		if r.acquiring {
			if code != 0 {
				r.status = "rules unavailable"
			}
			fmt.Println(r.status)
		} else {
			fmt.Println(r.line(code))
			for _, name := range slices.Sorted(maps.Keys(r.Engines)) {
				if e := r.Engines[name]; e.Status == "failed" {
					fmt.Println(name + " did not run: " + e.Error)
				}
			}
		}
	}()
	var cancel context.CancelFunc
	defer func() {
		if cancel != nil {
			cancel()
		}
	}()
	code = guard(func() {
		need(len(args) > 0, "expected scan, rules or update-db")
		scan := args[0] == "scan"
		r.updater = args[0] == "update-db"
		r.acquiring = args[0] == "rules"
		need(scan || r.acquiring || r.updater, "unknown command")
		flags := flag.NewFlagSet("", flag.ContinueOnError)
		flags.SetOutput(io.Discard)
		timeout := 600 * time.Second
		var lazy bool
		if r.updater {
			flags.BoolVar(&lazy, "if-needed", false, "")
		}
		rev := "HEAD"
		if scan {
			timeout = 1500 * time.Second
			flags.StringVar(&r.project, "project", "", "")
			flags.StringVar(&rev, "commit", rev, "")
		}
		flags.DurationVar(&timeout, "timeout", timeout, "")
		need(flags.Parse(args[1:]) == nil && flags.NArg() == 0 && timeout > 0 && (!scan || r.project != ""), "bad arguments")
		r.ctx, cancel = context.WithTimeout(ctx, timeout)
		must(json.Unmarshal(pins, &inputs))
		r.Revision = inputs.Revision
		r.setup()
		r.start()
		if r.acquiring {
			r.acquire()
			return
		}
		if scan {
			r.checkout(rev)
		}
		r.engines(scan)
		if scan {
			r.scan()
		} else {
			for e := range sources {
				r.OSV[e] = pointer{}
			}
			r.update(!lazy)
		}
	})
	if code == 0 {
		code = r.Code
	}
	if r.lock != nil {
		defer r.lock.Close()
		if guard(func() {
			clean, cancel := r.cleanupContext()
			defer cancel()
			wait, stop := context.WithTimeout(clean, 3*time.Second)
			defer stop()
			l := tryLock(wait, r.home+"/runs.lock", syscall.LOCK_EX)
			if l == nil {
				r.confirm(clean)
				return
			}
			defer l.Close()
			r.confirm(clean)
			must(os.RemoveAll(r.dir))
		}) != 0 {
			code = 2
		}
	}
	if ctx.Err() != nil || r.ctx != nil && r.ctx.Err() != nil {
		code = 2
		fmt.Fprintln(os.Stderr, "interrupted or timed out")
	}
	for name, e := range r.Engines {
		if e.Status == "pending" {
			r.Engines[name] = engineStatus{"failed", "the run stopped before this check finished"}
		}
	}
	if code == 0 && r.Findings+r.Vulnerabilities+len(r.Credentials) > 0 {
		code = 1
	}
	if r.out != nil {
		defer r.out.Close()
		r.Code = code
		r.Seconds = time.Since(start).Seconds()
		if guard(func() { r.publish("result.json", encode(r.result)) }) != 0 {
			code = 2
		}
	}
	return
}
func (r *run) cleanupContext() (context.Context, context.CancelFunc) {
	if r.cleanupEnd.IsZero() {
		r.cleanupEnd = time.Now().Add(grace)
	}
	return context.WithDeadline(context.Background(), r.cleanupEnd)
}
func (r *run) confirm(ctx context.Context) {
	if r.launched {
		trust(r.remove(ctx, r.id), "container removal unconfirmed; keeping run folder")
		r.launched = false
	}
}

// A failed cleanup must become visible to the next sweep before db.lock is released.
func (r *run) finishDB() {
	if !r.launched {
		return
	}
	ctx, cancel := r.cleanupContext()
	defer cancel()
	if guard(func() { r.confirm(ctx) }) != 0 {
		r.lock.Close()
		r.lock = nil
		fail(2, "DB container cleanup failed")
	}
}
func (r *run) line(code int) string {
	if r.updater {
		if len(r.stores) == 0 {
			return "DB not updated"
		}
		return strings.Join(r.stores, "\n")
	}
	counts := map[string]int{}
	for p, v := range r.Missed {
		if n, ok := v.(int); ok {
			counts[p] += n
			continue
		}
		reason := fmt.Sprint(v)
		if reason == "unsupported lock" {
			reason = "lock file type (" + filepath.Base(p) + ")"
		}
		counts[reason]++
	}
	var parts []string
	for reason, n := range counts {
		parts = append(parts, fmt.Sprint(n, " ", reason))
	}
	slices.Sort(parts)
	if len(parts) == 0 {
		parts = []string{"0"}
	}
	age := ""
	if r.Engines["Trivy"].Status != "failed" && !r.Updated.IsZero() && time.Since(r.Updated) > 24*time.Hour {
		age = fmt.Sprintf("; DB %.0f hours old", time.Since(r.Updated).Hours())
	}
	codeFindings := fmt.Sprintf("%d code findings", r.Findings)
	if r.Engines["Semgrep"].Status == "failed" {
		codeFindings = "code findings not checked"
	}
	count := fmt.Sprintf("%d vulnerabilities", r.Vulnerabilities)
	if r.Engines["osv-scanner"].Status == "ok" {
		only := 0
		for _, f := range r.Only {
			if !f.Unmaintained {
				only++
			}
		}
		origin := "only in OSV"
		if r.Engines["Trivy"].Status == "failed" {
			origin = "from OSV, Trivy did not run"
		}
		count += fmt.Sprintf(" (%d %s, %d packages known as malicious)", only, origin, len(r.Malicious))
	} else if r.Engines["Trivy"].Status == "failed" {
		count = "vulnerabilities not checked"
	}
	return fmt.Sprintf("%s commit %.12s: %d files, %d lock files, %s, %s, %d credentials, %d excluded; not covered: %s; partly read: %d%s", []string{"CLEAN", "FINDINGS", "ERROR", "BLOCKED"}[code], r.Commit, r.Files, len(r.Dependencies), codeFindings, count, len(r.Credentials), len(r.Exclusions)-counts["unused exclusion"], strings.Join(parts, ", "), len(r.Partly), age)
}
func private(p string) bool { return ownedDir(p, 0077) }
func ownedDir(p string, forbidden os.FileMode) bool {
	st, e := os.Lstat(p)
	return e == nil && st.IsDir() && st.Mode().Perm()&forbidden == 0 && st.Mode().Perm()&0700 == 0700 &&
		int(st.Sys().(*syscall.Stat_t).Uid) == os.Getuid()
}

var isSocket = func(m os.FileMode) bool { return m&os.ModeSocket != 0 }

func (r *run) setup() {
	p := os.Getenv("SCANNER_HOME")
	if p == "" {
		h, e := os.UserHomeDir()
		must(e)
		p = filepath.Join(h, ".ai-factory/scanner")
	}
	p, e := filepath.Abs(p)
	must(e)
	parent, e := filepath.EvalSymlinks(filepath.Dir(p))
	need(e == nil && p != "/" && os.Getuid() != 0, "invalid scanner home")
	r.home = filepath.Join(parent, filepath.Base(p))
	need(private(r.home), "private scanner home required")
	for d := r.home; d != "/"; d = filepath.Dir(d) {
		_, err := os.Lstat(d + "/.git")
		need(os.IsNotExist(err), "scanner home inside Git")
	}
	scannerDir(r.home + "/runs")
	if r.acquiring {
		return
	}
	s := &r.settings
	need(json.Unmarshal(read(r.home+"/settings.json"), s) == nil, "bad settings")
	if s.Docker == "" {
		s.Docker, _ = exec.LookPath("docker")
	}
	need(s.Socket != s.Compose && s.Socket != s.Docker, "socket cannot be an executable")
	for _, p := range []string{s.Socket, s.Compose, s.Docker} {
		i, e := os.Stat(p)
		need(filepath.IsAbs(p) && e == nil && ((p == s.Socket && isSocket(i.Mode())) || (p != s.Socket && i.Mode().IsRegular() && i.Mode()&0111 != 0)), "invalid socket or binary")
	}
	info, err := os.Stat(r.home)
	must(err)
	st := info.Sys().(*syscall.Stat_t)
	r.label = fmt.Sprintf("factory-scan.home=%d-%d", st.Dev, st.Ino)
}
func scannerDir(p string) {
	need(os.MkdirAll(p, 0700) == nil && private(p), "unsafe scanner directory")
}
func lock(ctx context.Context, p string, mode int) *os.File {
	l := tryLock(ctx, p, mode)
	trust(ctx == nil || l != nil, "lock interrupted")
	return l
}
func tryLock(ctx context.Context, p string, mode int) *os.File {
	f, e := os.OpenFile(p, os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0600)
	if ctx == nil && os.IsNotExist(e) {
		return nil
	}
	must(e)
	for {
		e = syscall.Flock(int(f.Fd()), mode|syscall.LOCK_NB)
		if e == nil {
			if ctx != nil && ctx.Err() != nil {
				f.Close()
				return nil
			}
			return f
		}
		if e != syscall.EWOULDBLOCK {
			f.Close()
			must(e)
		}
		if ctx == nil {
			f.Close()
			return nil
		}
		select {
		case <-ctx.Done():
			f.Close()
			return nil
		case <-time.After(50 * time.Millisecond):
		}
	}
}
func (r *run) start() {
	l := lock(r.ctx, r.home+"/runs.lock", syscall.LOCK_EX)
	defer l.Close()
	d, e := os.MkdirTemp(r.home+"/runs", "scan-")
	must(e)
	r.dir = d
	r.id = filepath.Base(d)
	r.lock = lock(r.ctx, d+"/lock", syscall.LOCK_EX)
	must(os.Mkdir(d+"/config", 0700))
	r.env = []string{"PATH=" + os.Getenv("PATH"), "HOME=" + os.Getenv("HOME"), "DOCKER_HOST=unix://" + r.settings.Socket, "DOCKER_CONFIG=" + d + "/config", "COMPOSE_DISABLE_ENV_FILE=1"}
	if !r.acquiring && !r.updater {
		r.sweep(false)
	}
}

// A named field keeps io.Copy from bypassing Write via bytes.Buffer.ReadFrom.
type limited struct{ buf bytes.Buffer }

func (w *limited) Bytes() []byte  { return w.buf.Bytes() }
func (w *limited) String() string { return w.buf.String() }

func (w *limited) Write(p []byte) (int, error) {
	if w.buf.Len()+len(p) > 50<<20 {
		return 0, io.ErrShortBuffer
	}
	return w.buf.Write(p)
}
func (r *run) docker(ctx context.Context, args ...string) (string, bool) {
	c, cancel := context.WithTimeout(ctx, callLimit)
	defer cancel()
	cmd := exec.CommandContext(c, r.settings.Docker, args...)
	cmd.Dir = r.dir
	cmd.Env = r.env
	cmd.WaitDelay = 200 * time.Millisecond
	var b limited
	var log tail
	cmd.Stdout, cmd.Stderr = &b, &log
	if cmd.Run() != nil {
		return string(log), false
	}
	return b.String(), true
}
func (r *run) remove(ctx context.Context, id string) bool {
	empty := false
	for ctx.Err() == nil {
		out, ok := r.docker(ctx, "ps", "-aq", "--filter", "label="+r.label, "--filter", "label=factory-scan.run="+id)
		ids := strings.Fields(out)
		if ok && len(ids) == 0 && empty {
			return true
		}
		empty = ok && len(ids) == 0
		if ok && len(ids) > 0 {
			r.docker(ctx, append([]string{"rm", "-f"}, ids...)...)
		}
		select {
		case <-ctx.Done():
			return false
		case <-time.After(quiet):
		}
	}
	return false
}
func (r *run) sweep(updating bool) {
	base := r.home + "/runs/"
	dirs, e := os.ReadDir(base)
	must(e)
	ids := map[string]bool{}
	for _, d := range dirs {
		if d.IsDir() {
			ids[d.Name()] = true
		}
	}
	out, ok := r.docker(r.ctx, "ps", "-a", "--filter", "label="+r.label, "--format", `{{.Label "factory-scan.run"}}`)
	need(ok, "cannot list containers")
	for id := range strings.FieldsSeq(out) {
		if _, seen := ids[id]; !seen {
			ids[id] = false
		}
	}
	for id, exists := range ids {
		if id == r.id || !regexp.MustCompile("^scan-[0-9]+$").MatchString(id) {
			continue
		}
		if exists {
			f := lock(nil, base+id+"/lock", syscall.LOCK_EX)
			if f == nil {
				continue
			}
			defer f.Close()
		}
		ctx, cancel := context.WithTimeout(r.ctx, grace)
		removed := r.remove(ctx, id)
		cancel()
		if !removed {
			msg := "stale containers for " + id
			need(!updating, msg)
			fmt.Fprintln(os.Stderr, msg)
			continue
		}
		if exists {
			must(os.RemoveAll(base + id))
		}
	}
}
func imageHint(img string) string { return "image missing, run docker pull " + img }
func (r *run) engines(scan bool) {
	r.Engines = map[string]engineStatus{}
	for name, label := range engineNames {
		status := "not needed"
		if scan && ((name == "semgrep" && len(r.Sources) > 0) || (name != "semgrep" && len(r.Locks) > 0)) {
			status = "pending"
		}
		r.Engines[label] = engineStatus{Status: status}
	}
	info, ok := r.docker(r.ctx, "info", "--format", "{{.Architecture}} {{.NCPU}}")
	var arch string
	var n int
	_, err := fmt.Sscan(info, &arch, &n)
	need(ok && err == nil && n > 0, "docker info failed; no engine can run")
	switch arch {
	case "aarch64", "arm64":
		r.platform = "linux/arm64"
	case "amd64", "x86_64":
		r.platform = "linux/amd64"
	default:
		fail(3, "unsupported platform")
	}
	r.cpus = min(n, max(2, min(4, n/2)))
	for name, pins := range inputs.Images {
		if scan && r.Engines[engineNames[name]].Status != "pending" {
			continue
		}
		img := pins[r.platform]
		r.Images[name] = img
		if !scan {
			continue
		}
		log, ok := r.docker(r.ctx, "image", "inspect", img)
		if !ok {
			if log != "" {
				r.publish(name+".stderr", []byte(log))
			}
			r.failed(engineNames[name], failure{3, diagnostic(imageHint(img), tail(log))})
		}
	}
}
