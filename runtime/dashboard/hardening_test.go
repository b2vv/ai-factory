package main

import (
	"context"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestLocalListenerRefusesProxiedRequests(t *testing.T) {
	const local = "127.0.0.1:8732"
	h := dashboard(local, localHosts{}, func(context.Context) snapshot { return snapshot{} }, nil)
	plain := httptest.NewRecorder()
	h.ServeHTTP(plain, httptest.NewRequest("GET", "http://"+local+"/api/status", nil))
	if plain.Code != 200 {
		t.Fatalf("plain local request: %d", plain.Code)
	}
	for _, header := range []string{"Forwarded", "Via", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
		"X-Forwarded-Port", "X-Forwarded-Server", "X-Forwarded-Ssl", "X-Real-IP", "CF-Connecting-IP", "True-Client-IP"} {
		r := httptest.NewRequest("GET", "http://"+local+"/api/status", nil)
		r.Header.Set(header, "203.0.113.7")
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != 403 || strings.Contains(w.Body.String(), "projects") {
			t.Errorf("%s: %d", header, w.Code)
		}
	}
}

func writeAccounts(t *testing.T) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "share.accounts")
	if err := os.WriteFile(path, []byte("owner full "+strings.Repeat("ab", 32)+"\n"), 0600); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestShareHandlerChoice(t *testing.T) {
	useProjects(t, projectConfig{ID: "project-a", Name: "Project A", Root: t.TempDir()})
	sources := roots{feed: t.TempDir()}
	const host, domain = "dash.share.example.test", "share.example.test"
	base := shareOptions{host: host, domain: domain, port: 8734}
	for name, o := range map[string]shareOptions{
		"local dashboard port":  {host: host, domain: domain, port: 8732},
		"host not under domain": {host: "dash.other.example.test", domain: domain, port: 8734},
		"publishing":            {host: host, domain: domain, port: 8734, publishing: true},
		"probe":                 {host: host, domain: domain, port: 8734, probe: true},
		"bad accounts file":     {host: host, domain: domain, port: 8734, auth: true, digest: filepath.Join(t.TempDir(), "missing")},
	} {
		if _, err := shareHandlerFor(o, sources); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
	serve := func(o shareOptions, path string) int {
		h, err := shareHandlerFor(o, sources)
		if err != nil {
			t.Fatal(err)
		}
		r := httptest.NewRequest("GET", "http://"+host+path, nil)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		return w.Code
	}
	withDigest := base
	withDigest.digest = writeAccounts(t)
	for _, path := range []string{"/", "/api/status", "/api/details/project-a"} {
		if code := serve(base, path); code != 403 {
			t.Errorf("share without auth %s: %d", path, code)
		}
		if code := serve(withDigest, path); code != 403 {
			t.Errorf("digest without -share-auth %s: %d", path, code)
		}
	}
	withAuth := withDigest
	withAuth.auth = true
	if code := serve(withAuth, "/api/status"); code != 401 {
		t.Errorf("auth without login: %d", code)
	}
}

func TestDockerLocalNamesAMissingDigest(t *testing.T) {
	sh, err := exec.LookPath("sh")
	if err != nil {
		t.Skip("no sh")
	}
	dir := t.TempDir()
	bin := filepath.Join(dir, "bin")
	if err := os.Mkdir(bin, 0700); err != nil {
		t.Fatal(err)
	}
	for _, tool := range []string{"go", "docker"} {
		if err := os.WriteFile(filepath.Join(bin, tool), []byte("#!/bin/sh\nexit 0\n"), 0700); err != nil {
			t.Fatal(err)
		}
	}
	projectsFile := filepath.Join(dir, "projects.json")
	feed := filepath.Join(dir, "feed")
	if err := os.WriteFile(projectsFile, []byte("[]"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(feed, 0700); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command(sh, "docker-local.sh", "share", "sha256:"+strings.Repeat("a", 64))
	cmd.Env = []string{"PATH=" + bin + ":/usr/bin:/bin", "DASHBOARD_PROJECTS=" + projectsFile, "DASHBOARD_FEED=" + feed,
		"DASHBOARD_SHARE_HOST=dash.share.example.test", "DASHBOARD_SHARE_DOMAIN=share.example.test",
		"DASHBOARD_SHARE_AUTH=on", "DASHBOARD_SHARE_DIGEST=" + filepath.Join(dir, "absent.accounts")}
	out, err := cmd.CombinedOutput()
	exit, ok := err.(*exec.ExitError)
	if !ok || exit.ExitCode() != 2 || !strings.Contains(string(out), "share accounts file is missing") {
		t.Fatalf("exit %v: %s", err, out)
	}
}

func TestDockerLocalUsesTheChosenEngine(t *testing.T) {
	sh, err := exec.LookPath("sh")
	if err != nil {
		t.Skip("no sh")
	}
	dir := t.TempDir()
	bin := filepath.Join(dir, "bin")
	if err := os.Mkdir(bin, 0700); err != nil {
		t.Fatal(err)
	}
	calls := filepath.Join(dir, "calls")
	root := filepath.Join(dir, "project")
	if err := os.MkdirAll(filepath.Join(root, ".git"), 0700); err != nil {
		t.Fatal(err)
	}
	stubs := map[string]string{"go": "#!/bin/sh\nprintf 'p1\\t%s\\n' " + root + "\n", "docker": "#!/bin/sh\necho \"$*\" >> " + calls + "\nexit 0\n"}
	for tool, body := range stubs {
		if err := os.WriteFile(filepath.Join(bin, tool), []byte(body), 0700); err != nil {
			t.Fatal(err)
		}
	}
	projectsFile := filepath.Join(dir, "projects.json")
	feed := filepath.Join(dir, "feed")
	if err := os.WriteFile(projectsFile, []byte("[]"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(feed, 0700); err != nil {
		t.Fatal(err)
	}
	launch := func(action string, extra ...string) (string, error) {
		os.Remove(calls)
		cmd := exec.Command(sh, "docker-local.sh", action, "sha256:"+strings.Repeat("a", 64))
		cmd.Env = append([]string{"PATH=" + bin + ":/usr/bin:/bin", "DASHBOARD_PROJECTS=" + projectsFile, "DASHBOARD_FEED=" + feed,
			"DASHBOARD_SHARE_HOST=dash-*.share.example.test", "DASHBOARD_SHARE_DOMAIN=share.example.test"}, extra...)
		out, err := cmd.CombinedOutput()
		got, _ := os.ReadFile(calls)
		return string(out) + string(got), err
	}
	run := func(extra ...string) (string, error) { return launch("share", extra...) }
	// The main service keeps the image's default arguments unless DASHBOARD_ALLOW_HOSTS opts in to extra local names.
	out, err := launch("run")
	if err != nil || strings.Contains(out, "-allow-host") || !strings.Contains(out, "--publish 127.0.0.1:8732:8732 sha256:") {
		t.Fatalf("default run: %v: %s", err, out)
	}
	out, err = launch("run", "DASHBOARD_ALLOW_HOSTS=factory-dashboard.kiri.local")
	if err != nil || !strings.Contains(out, "-container -projects /inputs/projects.json -roots-under /inputs/projects -feed /inputs/feed -allow-host factory-dashboard.kiri.local") {
		t.Fatalf("run with allowed hosts: %v: %s", err, out)
	}
	out, err = run()
	if err != nil || strings.Contains(out, "--context") || !strings.Contains(out, "run --detach") {
		t.Fatalf("default engine: %v: %s", err, out)
	}
	// The share container must come back after a Docker or host restart, like the main service (2026-11-30).
	if !strings.Contains(out, "--name factory-dashboard-share --restart unless-stopped") {
		t.Fatalf("share restart policy: %s", out)
	}
	out, err = run("DASHBOARD_DOCKER_CONTEXT=partner-engine")
	if err != nil || strings.Count(out, "--context partner-engine ") < 2 {
		t.Fatalf("chosen engine: %v: %s", err, out)
	}
	for _, bad := range []string{"DASHBOARD_DOCKER_CONTEXT=a b", "DASHBOARD_DOCKER_CONTEXT=-H tcp://x", "DASHBOARD_BUILDER=x;y"} {
		out, err = run(bad)
		if exit, ok := err.(*exec.ExitError); !ok || exit.ExitCode() != 2 || strings.Contains(out, "run --detach") {
			t.Fatalf("accepted %q: %v: %s", bad, err, out)
		}
	}
}

// build keeps the outgoing image as factory-dashboard:previous, only when the new build changes :local (agenda C16).
func TestDockerLocalBuildKeepsOutgoingImage(t *testing.T) {
	sh, err := exec.LookPath("sh")
	if err != nil {
		t.Skip("no sh")
	}
	// The fake Docker keeps one file per tag holding an image ID. Like the containerd image store,
	// an image ID resolves only while some tag still holds it: once a build moves :local away, the
	// outgoing image can no longer be tagged by its ID, so the launcher must hold it by name first.
	for _, c := range []struct{ name, before, after, previous string }{
		{"changed", "sha256:old", "sha256:new", "sha256:old"},
		{"first build", "", "sha256:new", ""},
		{"unchanged", "sha256:same", "sha256:same", "sha256:keep"},
	} {
		t.Run(c.name, func(t *testing.T) {
			dir := t.TempDir()
			bin, tags := filepath.Join(dir, "bin"), filepath.Join(dir, "tags")
			for _, d := range []string{bin, tags} {
				if err := os.Mkdir(d, 0700); err != nil {
					t.Fatal(err)
				}
			}
			put := func(tag, id string) {
				if id == "" {
					return
				}
				if err := os.WriteFile(filepath.Join(tags, tag), []byte(id), 0600); err != nil {
					t.Fatal(err)
				}
			}
			put("local", c.before)
			if c.name == "unchanged" {
				put("previous", c.previous)
			}
			docker := "#!/bin/sh\nT=" + tags + "\n" +
				"resolve() { n=${1#factory-dashboard:}; if [ -f \"$T/$n\" ]; then cat \"$T/$n\"; return; fi\n" +
				"  for f in \"$T\"/*; do [ -f \"$f\" ] && [ \"$(cat \"$f\")\" = \"$1\" ] && { echo \"$1\"; return; }; done; return 1; }\n" +
				"while [ \"${1#--}\" != \"$1\" ]; do shift 2; done\n" +
				"case \"$1 $2\" in\n" +
				"  'buildx build') printf %s '" + c.after + "' > \"$T/local\" ;;\n" +
				"  'image inspect') id=$(resolve \"$3\") || exit 1; case \"$*\" in *Os*) echo \"$id linux/amd64\";; *) echo \"$id\";; esac ;;\n" +
				"  tag\\ *) id=$(resolve \"$2\") || { echo 'No such image' >&2; exit 1; }; printf %s \"$id\" > \"$T/${3#factory-dashboard:}\" ;;\n" +
				"  rmi\\ *) rm -f \"$T/${2#factory-dashboard:}\" ;;\n" +
				"esac\nexit 0\n"
			stubs := map[string]string{"docker": docker, "go": "#!/bin/sh\nexit 0\n", "file": "#!/bin/sh\nexit 0\n"}
			for tool, body := range stubs {
				if err := os.WriteFile(filepath.Join(bin, tool), []byte(body), 0700); err != nil {
					t.Fatal(err)
				}
			}
			cmd := exec.Command(sh, "docker-local.sh", "build")
			cmd.Env = []string{"PATH=" + bin + ":/usr/bin:/bin", "TMPDIR=" + dir}
			out, err := cmd.CombinedOutput()
			if err != nil {
				t.Fatalf("build: %v: %s", err, out)
			}
			got, _ := os.ReadFile(filepath.Join(tags, "previous"))
			if string(got) != c.previous {
				t.Fatalf("previous = %q, want %q; output:\n%s", got, c.previous, out)
			}
			if _, err := os.Stat(filepath.Join(tags, "outgoing")); err == nil {
				t.Fatalf("the temporary outgoing tag was left behind; output:\n%s", out)
			}
		})
	}
}
