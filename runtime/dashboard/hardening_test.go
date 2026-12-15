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
	h := dashboard(local, localHosts{}, "", func(context.Context) snapshot { return snapshot{} }, nil)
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
	run := func(extra ...string) (string, error) {
		os.Remove(calls)
		cmd := exec.Command(sh, "docker-local.sh", "run", "sha256:"+strings.Repeat("a", 64))
		cmd.Env = append([]string{"PATH=" + bin + ":/usr/bin:/bin", "DASHBOARD_PROJECTS=" + projectsFile, "DASHBOARD_FEED=" + feed}, extra...)
		out, err := cmd.CombinedOutput()
		got, _ := os.ReadFile(calls)
		return string(out) + string(got), err
	}

	const cmdPrefix = "-container -projects /inputs/projects.json -roots-under /inputs/projects -feed /inputs/feed"
	const shareHost = "DASHBOARD_SHARE_HOST=dash-*.share.example.test"
	const shareDomain = "DASHBOARD_SHARE_DOMAIN=share.example.test"
	const allowHosts = "DASHBOARD_ALLOW_HOSTS=factory-dashboard.kiri.local"
	const shareFlags = " -share-host dash-*.share.example.test -share-domain share.example.test"
	const allowFlag = " -allow-host factory-dashboard.kiri.local"
	for _, c := range []struct {
		name string
		env  []string
		want string
	}{
		{"default", nil, ""},
		{"local name", []string{allowHosts}, " " + cmdPrefix + allowFlag},
		{"share", []string{shareHost, shareDomain}, " " + cmdPrefix + shareFlags},
		{"share and local name", []string{shareHost, shareDomain, allowHosts}, " " + cmdPrefix + allowFlag + shareFlags},
	} {
		t.Run(c.name, func(t *testing.T) {
			out, err := run(c.env...)
			want := "--name factory-dashboard --restart unless-stopped --publish 127.0.0.1:8732:8732 sha256:" + strings.Repeat("a", 64) + c.want + "\n"
			if err != nil || strings.Contains(out, "--context") || !strings.Contains(out, "run --detach") || !strings.HasSuffix(out, want) {
				t.Fatalf("run: %v: %s", err, out)
			}
		})
	}
	out, err := run(shareHost)
	if exit, ok := err.(*exec.ExitError); !ok || exit.ExitCode() != 2 ||
		!strings.Contains(out, "DASHBOARD_SHARE_DOMAIN is required") || strings.Contains(out, "run --detach") {
		t.Fatalf("share host without domain: %v: %s", err, out)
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
