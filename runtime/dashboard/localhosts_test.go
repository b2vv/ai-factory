package main

import (
	"context"
	"net/http/httptest"
	"os"
	"os/exec"
	"strings"
	"testing"
)

func TestParseLocalHostsRefusesNonLocalNames(t *testing.T) {
	for _, value := range []string{
		"*.example.com", "*.com", "*", "*.local", "*.kiri", "dash.example.com", "example.com",
		"Dash.kiri.local", "dash.kiri.local:443", "kiri.local", "localhost", "test", "dash.kiri.local,",
		"*.kiri.local.example.com", "dash.kiri.local.example.com", "*.*.kiri.local", "a.*.kiri.local", "https://dash.test",
	} {
		if _, err := parseLocalHosts([]string{value}); err == nil {
			t.Errorf("%q accepted", value)
		}
	}
	allow, err := parseLocalHosts([]string{"factory-dashboard.kiri.local,dash.localhost", "*.app.test"})
	if err != nil {
		t.Fatal(err)
	}
	for name, want := range map[string]bool{
		"factory-dashboard.kiri.local": true, "dash.localhost": true, "a.app.test": true, "a.b.app.test": true,
		"app.test": false, "other.kiri.local": false, "factory-dashboard.kiri.local:443": false,
		"evil.example.com": false, "a.app.test.example.com": false,
	} {
		if allow.match(name) != want {
			t.Errorf("match(%q) = %v, want %v", name, !want, want)
		}
	}
	if empty, _ := parseLocalHosts(nil); !empty.empty() {
		t.Fatal("no flag must mean an empty allowlist")
	}
}

func TestAllowedLocalHost(t *testing.T) {
	const local = "127.0.0.1:8732"
	read := func(context.Context) snapshot { return snapshot{} }
	allow, err := parseLocalHosts([]string{"factory-dashboard.kiri.local", "*.app.test"})
	if err != nil {
		t.Fatal(err)
	}
	strict := dashboard(local, localHosts{}, read, nil)
	open := dashboard(local, allow, read, nil)
	for _, tc := range []struct {
		name           string
		allowed        bool
		host, origin   string
		extra, value   string
		strict, opened int
	}{
		{"loopback unchanged", true, local, "", "", "", 200, 200},
		{"loopback origin unchanged", true, local, "http://" + local, "", "", 200, 200},
		{"allowed host", true, "factory-dashboard.kiri.local", "", "", "", 403, 200},
		{"allowed host same https origin", true, "factory-dashboard.kiri.local", "https://factory-dashboard.kiri.local", "", "", 403, 200},
		{"allowed wildcard host", true, "dash.app.test", "https://dash.app.test", "", "", 403, 200},
		{"foreign origin on allowed host", false, "factory-dashboard.kiri.local", "https://evil.example.com", "", "", 403, 403},
		{"http origin on allowed host", false, "factory-dashboard.kiri.local", "http://factory-dashboard.kiri.local", "", "", 403, 403},
		{"other allowed name as origin", false, "factory-dashboard.kiri.local", "https://dash.app.test", "", "", 403, 403},
		{"loopback origin on allowed host", false, "factory-dashboard.kiri.local", "http://" + local, "", "", 403, 403},
		{"cross-site fetch on allowed host", false, "factory-dashboard.kiri.local", "", "Sec-Fetch-Site", "cross-site", 403, 403},
		{"proxy header on allowed host", false, "factory-dashboard.kiri.local", "", "X-Forwarded-For", "203.0.113.7", 403, 403},
		{"foreign host", false, "evil.example.com", "", "", "", 403, 403},
		{"allowed host with port", false, "factory-dashboard.kiri.local:443", "", "", "", 403, 403},
		{"unlisted kiri name", false, "other.kiri.local", "", "", "", 403, 403},
	} {
		for _, pair := range []struct {
			label string
			want  int
			open  bool
		}{{"default", tc.strict, false}, {"allowlist", tc.opened, true}} {
			r := httptest.NewRequest("GET", "http://"+local+"/api/status", nil)
			r.Host = tc.host
			if tc.origin != "" {
				r.Header.Set("Origin", tc.origin)
			}
			if tc.extra != "" {
				r.Header.Set(tc.extra, tc.value)
			}
			w := httptest.NewRecorder()
			if pair.open {
				open.ServeHTTP(w, r)
			} else {
				strict.ServeHTTP(w, r)
			}
			if w.Code != pair.want {
				t.Errorf("%s (%s): %d, want %d", tc.name, pair.label, w.Code, pair.want)
			}
		}
	}
	two := httptest.NewRequest("GET", "http://"+local+"/api/status", nil)
	two.Host = "factory-dashboard.kiri.local"
	two.Header.Add("Origin", "https://factory-dashboard.kiri.local")
	two.Header.Add("Origin", "https://evil.example.com")
	w := httptest.NewRecorder()
	open.ServeHTTP(w, two)
	if w.Code != 403 {
		t.Errorf("two Origin values on an allowed host: %d", w.Code)
	}
}

// TestAllowHostRefusedAtStartup runs the binary: a wildcard on a public suffix, or the flag with the
// share listener or a publisher, must stop it before it reads any config or listens.
func TestAllowHostRefusedAtStartup(t *testing.T) {
	if os.Getenv("DASHBOARD_MAIN_CHILD") == "1" {
		os.Args = append([]string{"factory-dashboard"}, strings.Split(os.Getenv("DASHBOARD_MAIN_ARGS"), " ")...)
		main()
		return
	}
	for _, args := range []string{
		"-allow-host *.example.com -port 0",
		"-allow-host *.local -port 0",
		"-allow-host dash.example.com -port 0",
		"-allow-host dash.kiri.local -publish",
		"-allow-host dash.kiri.local -probe",
		"-allow-host dash.kiri.local -list-projects",
	} {
		cmd := exec.Command(os.Args[0], "-test.run=^TestAllowHostRefusedAtStartup$")
		cmd.Env = append(os.Environ(), "DASHBOARD_MAIN_CHILD=1", "DASHBOARD_MAIN_ARGS="+args, "DASHBOARD_PROJECTS=")
		out, err := cmd.CombinedOutput()
		if err == nil {
			t.Errorf("%s: started; output %s", args, out)
			continue
		}
		if !strings.Contains(string(out), "allow-host") && !strings.Contains(string(out), "invalid arguments") {
			t.Errorf("%s: refused for another reason: %s", args, out)
		}
	}
}
