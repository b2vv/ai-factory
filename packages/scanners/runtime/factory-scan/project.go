package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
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
	"unicode"
	"unicode/utf8"
)

func (r *run) git(args ...string) *exec.Cmd {
	if r.acquiring {
		args = append([]string{"-c", "http.followRedirects=false", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null", "-c", "gc.auto=0", "-c", "maintenance.auto=false"}, args...)
	}
	c := exec.CommandContext(r.ctx, "git", append([]string{"-c", "core.fsmonitor=false"}, args...)...)
	c.Dir = r.project
	for _, v := range os.Environ() {
		if !strings.HasPrefix(v, "GIT_") {
			c.Env = append(c.Env, v)
		}
	}
	c.Env = append(c.Env, "GIT_NO_REPLACE_OBJECTS=1", "GIT_NO_LAZY_FETCH=1", "GIT_OPTIONAL_LOCKS=0", "GIT_CONFIG_NOSYSTEM=1")
	if r.acquiring {
		c.Env = append(c.Env, "GIT_ALLOW_PROTOCOL=https", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_TERMINAL_PROMPT=0")
	} else {
		c.Env = append(c.Env, "GIT_ALLOW_PROTOCOL=")
	}
	c.WaitDelay = 250 * time.Millisecond
	return c
}
func (r *run) query(args ...string) string {
	var out limited
	c := r.git(args...)
	c.Stdout = &out
	var diag limited
	if r.acquiring {
		c.Stderr = &diag
	}
	if c.Run() != nil {
		message := "Git " + args[0] + " failed"
		if line := strings.TrimSpace(diag.String()); line != "" {
			message += ": " + line[strings.LastIndexByte(line, '\n')+1:]
		}
		fail(3, message)
	}
	return out.String()
}
func (r *run) ignored(p string) {
	r.query("check-ignore", "--no-index", "-q", "--", p)
	need(r.query("ls-files", "-z", "--", ":(icase,literal)"+p) == "", "tracked scanner path")
}
func (r *run) output() {
	rel := ".ai-factory/scans/" + r.id
	out, a := os.LookupEnv("AI_FACTORY_CHECK_OUT")
	id, b := os.LookupEnv("AI_FACTORY_CHECK_RUN")
	name, c := os.LookupEnv("AI_FACTORY_CHECK_NAME")
	if a || b || c {
		rel = ".ai-factory/runs/" + id + "/checks/" + name
		need(a && b && c && regexp.MustCompile("^[0-9]{8}T[0-9]{12}Z-[0-9a-f]{16}$").MatchString(id) && regexp.MustCompile("^[a-z0-9][a-z0-9-]{0,39}$").MatchString(name) && out == r.project+"/"+rel, "invalid check variables")
	}
	r.ignored(rel + "/")
	p := r.project
	for part := range strings.SplitSeq(rel, "/") {
		p += "/" + part
		if !a {
			e := os.Mkdir(p, 0700)
			need(e == nil || os.IsExist(e) && p != r.project+"/"+rel, "output exists")
		}
		_, marker := os.Lstat(p + "/.git")
		need(os.IsNotExist(marker) && ownedDir(p, 0022) && (p != r.project+"/"+rel || private(p)), "unsafe output directory")
	}
	root, e := os.OpenRoot(p)
	need(e == nil, "cannot open output")
	ls, e := fs.ReadDir(root.FS(), ".")
	if e != nil || len(ls) > 0 {
		root.Close()
		fail(3, "output must be empty")
	}
	r.out = root
}
func (r *run) publish(name string, b []byte) {
	tmp := "." + name + "-" + r.id
	f, e := r.out.OpenFile(tmp, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	must(e)
	defer r.out.Remove(tmp)
	_, e = f.Write(b)
	closeErr := f.Close()
	must(e)
	must(closeErr)
	must(r.out.Link(tmp, name))
}

var source = regexp.MustCompile(`\.(js|jsx|mjs|cjs|ts|tsx|py)$`)
var language = regexp.MustCompile(`\.(go|rs|sh|java|kt|php|rb|cs|c|cc|cpp|h|swift|sql|vue|mts|cts)$`)
var other = regexp.MustCompile(`^(pnpm-lock\.yaml|poetry\.lock|uv\.lock|composer\.lock|Gemfile\.lock|Pipfile\.lock|pdm\.lock|bun\.lockb?|npm-shrinkwrap\.json|go\.work|gradle\.lockfile|packages\.lock\.json|requirements.*\.txt|.*requirements\.txt)$`)
var secret = regexp.MustCompile("-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:ghp_|github_pat_|AKIA)[A-Za-z0-9]{16,}")

func sibling(p, name string) string { return filepath.Join(filepath.Dir(p), name) }

var nested = regexp.MustCompile(`(^|/)(node_modules|\.yarn)/`)

var lockKinds = map[string]string{
	"yarn.lock": "yarn", "package-lock.json": "npm", "go.mod": "gomod", "Cargo.lock": "cargo", "requirements.txt": "pip",
}

func lockName(base string) bool { return lockKinds[base] != "" }
func allowed(p string) bool {
	return !strings.Contains(p, "/node_modules/") && !strings.HasPrefix(p, "node_modules/") && (filepath.Base(p) == "package-lock.json" || !nested.MatchString(p))
}
func safeName(p string) bool {
	return utf8.ValidString(p) && strings.IndexFunc(p, unicode.IsControl) < 0 && filepath.IsLocal(p) &&
		filepath.Clean(p) == p && p != "." && !strings.Contains("/"+strings.ToLower(p)+"/", "/.git/")
}
func (r *run) checkout(rev string) {
	p, e := filepath.EvalSymlinks(r.project)
	need(e == nil, "invalid project")
	r.project, e = filepath.Abs(p)
	must(e)
	need(r.query("rev-parse", "--show-prefix") == "\n", "project root required")
	r.output()
	r.Commit = strings.TrimSpace(r.query("rev-parse", "--verify", "--end-of-options", rev+"^{commit}"))
	r.Dirty = r.query("status", "--porcelain") != ""
	tree := map[string]string{}
	for row := range strings.SplitSeq(r.query("ls-tree", "-r", "-z", "--full-tree", r.Commit), "\x00") {
		if row == "" {
			continue
		}
		meta, p, ok := strings.Cut(row, "\t")
		fields := strings.Fields(meta)
		need(ok && len(fields) == 3, "bad tree")
		switch {
		case !safeName(p):
			r.Missed[fmt.Sprintf("%q", p)] = "unsafe name"
		case fields[0] == "120000":
			r.Missed[p] = "symlink"
		case fields[0] == "160000":
			r.Missed[p] = "submodule"
		default:
			tree[p] = fields[2]
		}
	}
	for p := range tree {
		base := filepath.Base(p)
		switch {
		case source.MatchString(p):
			continue
		case base == "package.json" && !nested.MatchString(p) && tree[sibling(p, "yarn.lock")] == "" && tree[sibling(p, "package-lock.json")] == "":
			r.Missed[p] = "no lock file"
		case base == "package.json" || lockName(base):
			if allowed(p) {
				continue
			}
			if lockName(base) {
				r.Missed[p] = "nested lock"
			}
		case other.MatchString(base):
			r.Missed[p] = "unsupported lock"
		case language.MatchString(base) || source.MatchString(strings.ToLower(base)):
			ext := filepath.Ext(p)
			n, _ := r.Missed[ext].(int)
			r.Missed[ext] = n + 1
		}
		delete(tree, p)
	}
	const file = ".ai-factory/scan-exclude.json"
	if st, err := os.Lstat(r.project + "/" + file); !os.IsNotExist(err) {
		need(err == nil && st.Mode().IsRegular() && st.Size() <= 10<<20, "invalid scan-exclude.json")
		r.ignored(file)
		var x struct {
			Schema int
			Paths  map[string]string
		}
		d := json.NewDecoder(bytes.NewReader(read(r.project + "/" + file)))
		d.DisallowUnknownFields()
		need(d.Decode(&x) == nil && d.Decode(new(any)) == io.EOF && x.Schema == 1 && x.Paths != nil, "invalid scan-exclude.json")
		for p, reason := range x.Paths {
			base := filepath.Base(p)
			selectable := source.MatchString(p) || (base == "package.json" || lockName(base)) && allowed(p)
			need(safeName(p) && selectable && filled(reason), fmt.Sprintf("invalid exclusion %q", p))
			if tree[p] == "" {
				r.Missed[p] = "unused exclusion"
			}
			delete(tree, p)
		}
		r.Exclusions = x.Paths
	}
	need(len(tree) <= 10000, "file count limit")
	r.stage(tree)
}
func create(root *os.Root, p string, b []byte) bool {
	if err := root.MkdirAll(filepath.Dir(p), 0700); err != nil {
		if os.IsExist(err) || errors.Is(err, syscall.ENOTDIR) {
			return false
		}
		must(err)
	}
	f, e := root.OpenFile(p, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0400)
	if os.IsExist(e) || errors.Is(e, syscall.ENOTDIR) || errors.Is(e, syscall.EISDIR) {
		return false
	}
	must(e)
	_, e = f.Write(b)
	end := f.Close()
	must(e)
	must(end)
	return true
}
func retainExact(root *os.Root, p string, dirs map[string]map[string]bool) bool {
	if exact(root, p, dirs) {
		return true
	}
	must(root.Remove(p))
	return false
}
func exact(root *os.Root, p string, dirs map[string]map[string]bool) bool {
	d := "."
	for part := range strings.SplitSeq(p, "/") {
		if dirs[d] == nil {
			ls, e := fs.ReadDir(root.FS(), d)
			must(e)
			dirs[d] = map[string]bool{}
			for _, i := range ls {
				dirs[d][i.Name()] = true
			}
		}
		if !dirs[d][part] {
			return false
		}
		d = filepath.Join(d, part)
	}
	return true
}
func (r *run) stage(tree map[string]string) {
	dir := r.dir + "/src"
	must(os.Mkdir(dir, 0700))
	root, e := os.OpenRoot(dir)
	must(e)
	defer root.Close()
	deps := r.dir + "/deps/p"
	must(os.MkdirAll(deps, 0700))
	locks, e := os.OpenRoot(deps)
	must(e)
	defer locks.Close()
	manifests := map[string][]byte{}
	ctx := r.ctx
	cmd := r.git("cat-file", "--batch-command")
	in, e := cmd.StdinPipe()
	must(e)
	stream, e := cmd.StdoutPipe()
	must(e)
	must(cmd.Start())
	stop := context.AfterFunc(ctx, func() { in.Close(); stream.Close() })
	defer stop()
	defer func() {
		if cmd.ProcessState == nil {
			in.Close()
			stream.Close()
			cmd.Wait()
		}
	}()
	reader := bufio.NewReader(stream)
	total := 0
	var staged []string
	dirs := map[string]map[string]bool{}
	ask := func(op, oid string) int {
		_, err := fmt.Fprintln(in, op, oid)
		must(err)
		line, err := reader.ReadString('\n')
		must(err)
		var id, kind string
		var size int
		_, err = fmt.Sscan(line, &id, &kind, &size)
		need(err == nil && id == oid && kind == "blob" && size >= 0, "missing Git blob")
		return size
	}
	paths := slices.Sorted(maps.Keys(tree))
	sizes := map[string]int{}
	for _, p := range paths {
		trust(ctx.Err() == nil, "checkout interrupted")
		oid := tree[p]
		size := ask("info", oid)
		if size > 10<<20 {
			r.Missed[p] = "over 10 MiB"
			continue
		}
		total += size
		need(total <= 100<<20, "selected byte limit")
		sizes[p] = size
	}
	for _, p := range paths {
		size, ok := sizes[p]
		if !ok {
			continue
		}
		trust(ctx.Err() == nil, "checkout interrupted")
		trust(ask("contents", tree[p]) == size, "blob size changed")
		data := make([]byte, size+1)
		_, e = io.ReadFull(reader, data)
		must(e)
		trust(data[size] == '\n', "short Git blob")
		data = data[:size]
		if m := secret.Find(data); m != nil {
			kind := "token"
			if bytes.HasPrefix(m, []byte("-----")) {
				kind = "private key"
			}
			r.Credentials = append(r.Credentials, map[string]string{"path": p, "kind": kind})
			continue
		}
		if filepath.Base(p) == "package.json" {
			manifests[p] = data
			continue
		}
		dest := root
		if !source.MatchString(p) {
			dest = locks
		}
		if !create(dest, p, data) {
			r.Missed[p] = "name collides on this disk"
			continue
		}
		staged = append(staged, p)
	}
	must(in.Close())
	must(cmd.Wait())
	lockDirs := map[string]map[string]bool{}
	for _, p := range staged {
		dest, cache := root, dirs
		if !source.MatchString(p) {
			dest, cache = locks, lockDirs
		}
		if !retainExact(dest, p, cache) {
			r.Missed[p] = "name collides on this disk"
			continue
		}
		if source.MatchString(p) {
			r.Sources[p] = true
			continue
		}
		data, err := locks.ReadFile(p)
		must(err)
		l := r.readLock(p, data)
		if l.kind == "npm" || l.kind == "yarn" {
			r.dependencies(p, l, manifests[sibling(p, "package.json")])
		}
		if len(l.required) == 0 {
			if r.Missed[p] == nil {
				r.Missed[p] = "no registry packages"
			}
			must(locks.Remove(p))
			continue
		}
		r.Locks[p] = l
	}
	r.Files = len(r.Sources)
	need(r.Files+len(r.Locks) > 0, "nothing covered")
}
func emptyLock(data []byte) bool {
	metadata := false
	for line := range strings.Lines(string(data)) {
		t := strings.TrimSpace(line)
		if t == "" || strings.HasPrefix(t, "#") {
			continue
		}
		if t == "__metadata:" {
			metadata = true
			continue
		}
		if !metadata || line[0] != ' ' {
			return false
		}
	}
	return true
}
