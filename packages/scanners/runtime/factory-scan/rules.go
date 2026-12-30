package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

func realFolder(p string) bool {
	st, e := os.Lstat(p)
	return e == nil && st.IsDir()
}
func (r *run) acquire() {
	parent := r.home + "/rules"
	need(os.MkdirAll(parent, 0700) == nil && realFolder(parent), parent)
	dest := parent + "/" + inputs.Revision
	l := lock(r.ctx, r.home+"/rules.lock", syscall.LOCK_EX)
	defer l.Close()
	runs, e := os.ReadDir(r.home + "/runs")
	must(e)
	for _, entry := range runs {
		dir := r.home + "/runs/" + entry.Name()
		if entry.IsDir() && strings.HasPrefix(entry.Name(), "scan-") && realFolder(dir+"/store") {
			if f := lock(nil, dir+"/lock", syscall.LOCK_EX); f != nil {
				must(os.RemoveAll(dir))
				f.Close()
			}
		}
	}
	_, err := os.Lstat(dest)
	r.status = "rules already present"
	if os.IsNotExist(err) {
		fmt.Println(inputs.Upstream, inputs.Revision, "Semgrep Rules License v1.0, internal use only")
		r.project = r.dir + "/git"
		must(os.Mkdir(r.project, 0700))
		r.query("init", "--bare")
		r.query("fetch", "--depth", "1", "--no-tags", inputs.Upstream, inputs.Revision)
		tmp := r.dir + "/store"
		for _, set := range []map[string]string{inputs.Files, inputs.Notices} {
			for p, digest := range set {
				if p == "baseline.yaml" {
					continue
				}
				path := strings.TrimPrefix(p, "semgrep-rules/")
				data := []byte(r.query("cat-file", "blob", inputs.Revision+":"+path))
				need(hash(data) == digest, "wrong digest for "+path)
				write(tmp+"/"+path, data)
				must(os.Chmod(tmp+"/"+path, 0444))
			}
		}
		r.verifyStore(tmp, false)
		// A concurrent publisher may have won. Use only a verified destination.
		if os.Rename(tmp, dest) == nil {
			r.status = "rules installed"
		}
	}
	r.verifyStore(dest, false)
	must(filepath.Walk(dest, func(path string, i os.FileInfo, e error) error {
		if e == nil && i.IsDir() && i.Mode().Perm() != 0555 {
			return os.Chmod(path, 0555)
		}
		return e
	}))
}
