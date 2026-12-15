package main

import (
	"context"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"slices"
	"strings"
	"testing"
)

func TestShareHostInput(t *testing.T) {
	const domain = "share.example.test"
	for _, invalid := range []string{"", "localhost", domain, ".share.example.test", "an.dash.share.example.test",
		"a.share.example.test:443", "https://a.share.example.test", "a.share.example.test.", "-a.share.example.test", "a-.share.example.test",
		"a.other.example.test", "A.share.example.test", "a.share.example.test/x"} {
		if validShareHost(invalid, domain) {
			t.Fatalf("accepted invalid host %q", invalid)
		}
	}
	if !validShareHost("dash-01.share.example.test", domain) {
		t.Fatal("rejected exact share hostname")
	}
	for _, invalid := range []string{"", "test", "localhost", "*.example.test", "Example.test", "example..test", ".example.test",
		"example.test.", "https://example.test", "example.test:443", "-x.example.test", strings.Repeat("a.", 101) + "test"} {
		for _, label := range []string{"a", "*"} {
			if validShareHost(label+"."+invalid, invalid) {
				t.Fatalf("accepted invalid share domain %q with label %q", invalid, label)
			}
		}
	}
}

func TestShareHostPattern(t *testing.T) {
	const domain = "share.example.test"
	for _, valid := range []string{"*.share.example.test", "dash-*.share.example.test", "d*.share.example.test", "factory-dashboard-share-*.share.example.test"} {
		if !validShareHost(valid, domain) {
			t.Fatalf("rejected host pattern %q", valid)
		}
	}
	for _, invalid := range []string{"**.share.example.test", "*x*.share.example.test", "-*.share.example.test", "da*sh.share.example.test", "dash-**.share.example.test",
		"*dash.share.example.test", "dash-*.*.example.test", "dash-*.other.example.test", "Dash-*.share.example.test",
		strings.Repeat("a", 63) + "*.share.example.test"} {
		if validShareHost(invalid, domain) {
			t.Fatalf("accepted invalid host pattern %q", invalid)
		}
	}
}

func TestDashboardWholeLabelWildcard(t *testing.T) {
	const (
		domain = "share.example.test"
		local  = "127.0.0.1:8732"
		kiri   = "localhost:8732"
	)
	h := dashboard(local, localHosts{}, "*."+domain, func(context.Context) snapshot { return snapshot{} }, nil)
	for _, c := range []struct {
		name string
		host string
		want int
	}{
		{"generated name", "factory-dashboard-k3x9q1." + domain, http.StatusOK},
		{"reserved name", "reserved." + domain, http.StatusOK},
		{"one character", "9." + domain, http.StatusOK},
		{"63 characters", strings.Repeat("a", 63) + "." + domain, http.StatusOK},
		{"64 characters", strings.Repeat("a", 64) + "." + domain, http.StatusForbidden},
		{"two labels", "a.b." + domain, http.StatusForbidden},
		{"domain alone", domain, http.StatusForbidden},
		{"other domain", "reserved.other.example.test", http.StatusForbidden},
		{"uppercase", "A." + domain, http.StatusForbidden},
		{"port", "a." + domain + ":443", http.StatusForbidden},
		{"literal wildcard", "*." + domain, http.StatusForbidden},
		{"leading hyphen", "-a." + domain, http.StatusForbidden},
		{"trailing hyphen", "a-." + domain, http.StatusForbidden},
		{"underscore", "a_b." + domain, http.StatusForbidden},
	} {
		t.Run(c.name, func(t *testing.T) {
			direct := httptest.NewRequest(http.MethodGet, "http://"+local+"/api/status", nil)
			direct.Host = c.host
			forwarded := httptest.NewRequest(http.MethodGet, "http://"+kiri+"/api/status", nil)
			forwarded.Header.Set("X-Forwarded-Host", c.host)
			forwarded.Header.Set("X-Forwarded-Proto", "https")
			for _, r := range []*http.Request{direct, forwarded} {
				w := httptest.NewRecorder()
				h.ServeHTTP(w, r)
				if w.Code != c.want {
					t.Errorf("Host %q, X-Forwarded-Host %q: HTTP %d, want %d", r.Host, r.Header.Get("X-Forwarded-Host"), w.Code, c.want)
				}
			}
		})
	}
}

func TestDashboardTunnel(t *testing.T) {
	const (
		local   = "127.0.0.1:8732"
		kiri    = "localhost:8732"
		public  = "dash.share.example.test"
		pattern = "dash-*.share.example.test"
		random  = "dash-k3x9q1.share.example.test"
		other   = "dash-z1.share.example.test"
		allowed = "factory-dashboard.kiri.local"
	)
	allow, err := parseLocalHosts(hostValues{allowed})
	if err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name, shareHost, authority string
		forwarded, proto, origin   []string
		extra                      http.Header
		want                       int
	}{
		{name: "Kiri localhost", authority: kiri, forwarded: []string{public}, proto: []string{"https"}, want: 200},
		{name: "Kiri IPv4", authority: local, forwarded: []string{public}, proto: []string{"https"}, want: 200},
		{name: "with forwarded IP", authority: kiri, forwarded: []string{public}, proto: []string{"https"}, extra: http.Header{"X-Forwarded-For": {"203.0.113.7"}}, want: 200},
		{name: "with forwarded prefix", authority: kiri, forwarded: []string{public}, proto: []string{"https"}, extra: http.Header{"X-Forwarded-Prefix": {"/dashboard"}}, want: 200},
		{name: "random suffix", shareHost: pattern, authority: kiri, forwarded: []string{random}, proto: []string{"https"}, want: 200},
		{name: "same HTTPS origin", shareHost: pattern, authority: kiri, forwarded: []string{random}, proto: []string{"https"}, origin: []string{"https://" + random}, want: 200},
		{name: "other matching origin", shareHost: pattern, authority: kiri, forwarded: []string{random}, proto: []string{"https"}, origin: []string{"https://" + other}, want: 403},
		{name: "different origin under wildcard domain", shareHost: "*.share.example.test", authority: kiri, forwarded: []string{random}, proto: []string{"https"}, origin: []string{"https://" + other}, want: 403},
		{name: "HTTP origin", authority: kiri, forwarded: []string{public}, proto: []string{"https"}, origin: []string{"http://" + public}, want: 403},
		{name: "two origins", authority: kiri, forwarded: []string{public}, proto: []string{"https"}, origin: []string{"https://" + public, "https://" + public}, want: 403},
		{name: "other forwarded host", authority: local, forwarded: []string{other}, proto: []string{"https"}, want: 403},
		{name: "HTTP forwarded proto", authority: local, forwarded: []string{public}, proto: []string{"http"}, want: 403},
		{name: "missing forwarded proto", authority: local, forwarded: []string{public}, want: 403},
		{name: "two forwarded protos", authority: local, forwarded: []string{public}, proto: []string{"https", "https"}, want: 403},
		{name: "two forwarded hosts", authority: local, forwarded: []string{public, public}, proto: []string{"https"}, want: 403},
		{name: "other port", authority: "localhost:8733", forwarded: []string{public}, proto: []string{"https"}, want: 403},
		{name: "foreign authority", authority: other, forwarded: []string{public}, proto: []string{"https"}, want: 403},
		{name: "literal forwarded wildcard", shareHost: pattern, authority: local, forwarded: []string{pattern}, proto: []string{"https"}, want: 403},
		{name: "literal Host wildcard", shareHost: pattern, authority: pattern, want: 403},
		{name: "empty suffix", shareHost: pattern, authority: "dash-.share.example.test", want: 403},
		{name: "hyphen in suffix", shareHost: pattern, authority: "dash-a-b.share.example.test", want: 403},
		{name: "dot in suffix", shareHost: pattern, authority: "dash-a.b.share.example.test", want: 403},
		{name: "uppercase suffix", shareHost: pattern, authority: "dash-ABC.share.example.test", want: 403},
		{name: "other prefix", shareHost: pattern, authority: "other-abc.share.example.test", want: 403},
		{name: "suffix too long", shareHost: pattern, authority: "dash-" + strings.Repeat("a", 33) + ".share.example.test", want: 403},
		{name: "forwarded IP only", authority: local, extra: http.Header{"X-Forwarded-For": {"203.0.113.7"}}, want: 403},
		{name: "matching Host", authority: public, origin: []string{"https://" + public}, want: 200},
		{name: "matching Host with wrong Origin", authority: public, origin: []string{"https://" + other}, want: 403},
		{name: "matching Host cross-site API", authority: public, extra: http.Header{"Sec-Fetch-Site": {"cross-site"}}, want: 403},
		{name: "ordinary loopback", authority: local, want: 200},
		{name: "ordinary allowed local name", authority: allowed, origin: []string{"https://" + allowed}, want: 200},
		{name: "proxied allowed local name", authority: allowed, forwarded: []string{public}, proto: []string{"https"}, want: 403},
	} {
		t.Run(c.name, func(t *testing.T) {
			shareHost := c.shareHost
			if shareHost == "" {
				shareHost = public
			}
			h := dashboard(local, allow, shareHost, func(context.Context) snapshot { return snapshot{} }, nil)
			r := httptest.NewRequest("GET", "http://"+local+"/api/status", nil)
			r.Host = c.authority
			for key, values := range c.extra {
				r.Header[key] = values
			}
			r.Header["X-Forwarded-Host"] = c.forwarded
			r.Header["X-Forwarded-Proto"] = c.proto
			r.Header["Origin"] = c.origin
			// A missing header has no map entry on a request from the server.
			for key, values := range r.Header {
				if len(values) == 0 {
					delete(r.Header, key)
				}
			}
			w := httptest.NewRecorder()
			h.ServeHTTP(w, r)
			if w.Code != c.want {
				t.Errorf("HTTP %d, want %d: %s", w.Code, c.want, w.Body.String())
			}
			if r.Host != c.authority || !slices.Equal(r.Header.Values("Origin"), c.origin) {
				t.Errorf("handler modified the original request: %s, %v", r.Host, r.Header.Values("Origin"))
			}
		})
	}
}

func TestDashboardRejectsExtraForwardedHeadersOutsideTunnel(t *testing.T) {
	const local = "127.0.0.1:8732"
	for _, listener := range []struct{ name, shareHost string }{
		{"default", ""},
		{"share configured", "dash.share.example.test"},
	} {
		t.Run(listener.name, func(t *testing.T) {
			h := dashboard(local, localHosts{}, listener.shareHost, func(context.Context) snapshot { return snapshot{} }, nil)
			for _, header := range []string{"X-Forwarded-Prefix", "X-Forwarded-Path"} {
				r := httptest.NewRequest(http.MethodGet, "http://"+local+"/api/status", nil)
				r.Header.Set(header, "")
				w := httptest.NewRecorder()
				h.ServeHTTP(w, r)
				if w.Code != http.StatusForbidden {
					t.Errorf("%s: HTTP %d, want %d", header, w.Code, http.StatusForbidden)
				}
			}
		})
	}
}

func TestDashboardTunnelOverHTTP(t *testing.T) {
	const public = "dash-k3x9.share.example.test"
	server := httptest.NewUnstartedServer(nil)
	defer server.Close()
	local := server.Listener.Addr().String()
	_, port, err := net.SplitHostPort(local)
	if err != nil {
		t.Fatal(err)
	}
	if port == "8732" {
		t.Fatal("test requires a listener on a non-default port")
	}
	localhost := net.JoinHostPort("localhost", port)
	server.Config.Handler = dashboard(local, localHosts{}, "dash-*.share.example.test", func(context.Context) snapshot { return snapshot{} }, nil)
	server.Start()

	for _, c := range []struct {
		name, authority string
		headers         http.Header
		want            int
	}{
		{"localhost on listener port", localhost, http.Header{"X-Forwarded-Host": {public}, "X-Forwarded-Proto": {"https"}}, http.StatusOK},
		{"localhost on default port", "localhost:8732", http.Header{"X-Forwarded-Host": {public}, "X-Forwarded-Proto": {"https"}}, http.StatusForbidden},
		{"duplicate forwarded host with mixed casing", localhost, http.Header{"X-Forwarded-Host": {public}, "x-forwarded-host": {public}, "X-Forwarded-Proto": {"https"}}, http.StatusForbidden},
		{"public authority with port", public + ":8732", nil, http.StatusForbidden},
		{"IPv6 loopback on listener port", net.JoinHostPort("::1", port), http.Header{"X-Forwarded-Host": {public}, "X-Forwarded-Proto": {"https"}}, http.StatusForbidden},
		{"IPv6 loopback on default port", "[::1]:8732", http.Header{"X-Forwarded-Host": {public}, "X-Forwarded-Proto": {"https"}}, http.StatusForbidden},
	} {
		t.Run(c.name, func(t *testing.T) {
			r, err := http.NewRequest(http.MethodGet, server.URL+"/api/status", nil)
			if err != nil {
				t.Fatal(err)
			}
			r.Host = c.authority
			// Assign the map directly so Header.Set does not canonicalize the raw spellings.
			r.Header = c.headers
			resp, err := server.Client().Do(r)
			if err != nil {
				t.Fatal(err)
			}
			defer resp.Body.Close()
			if resp.StatusCode != c.want {
				t.Errorf("HTTP %d, want %d", resp.StatusCode, c.want)
			}
		})
	}
}

func TestTunnelDetails(t *testing.T) {
	useProjects(t,
		projectConfig{ID: "confirmed", Name: "Confirmed", Root: t.TempDir()},
		projectConfig{ID: "unconfirmed", Name: "Unconfirmed", Root: t.TempDir()},
	)
	const host = "dash.share.example.test"
	h := dashboard("127.0.0.1:8732", localHosts{}, host, nil, func(id string) (project, feedRecord) {
		if id == "confirmed" {
			return project{DetailToken: "fixture-token"}, feedRecord{Markdown: "Fixture report"}
		}
		return project{}, feedRecord{Markdown: "Unconfirmed report"}
	})
	for id, want := range map[string]int{"confirmed": 200, "unconfirmed": 404, "unknown": 404} {
		r := httptest.NewRequest("GET", "http://localhost:8732/api/details/"+id, nil)
		r.Header.Set("X-Forwarded-Host", host)
		r.Header.Set("X-Forwarded-Proto", "https")
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		if w.Code != want {
			t.Errorf("%s: HTTP %d, want %d", id, w.Code, want)
		}
		if want == 200 && (w.Header().Get("X-Dashboard-Detail-Token") != "fixture-token" || w.Body.String() != "Fixture report") {
			t.Errorf("confirmed detail: %s %q", w.Header().Get("X-Dashboard-Detail-Token"), w.Body.String())
		}
	}
}

func TestShareFlagsAtStartup(t *testing.T) {
	if os.Getenv("DASHBOARD_SHARE_FLAG_CHILD") == "1" {
		os.Args = append([]string{"factory-dashboard"}, strings.Fields(os.Getenv("DASHBOARD_SHARE_FLAG_ARGS"))...)
		main()
		return
	}
	const host = "-share-host dash.share.example.test"
	const domain = "-share-domain share.example.test"
	const share = host + " " + domain
	for _, c := range []struct {
		args, diagnostic string
		code             int
	}{
		{host, "must be set together", 1},
		{domain, "must be set together", 1},
		{"-share-host= -share-domain=", "must be set together", 1},
		{"-share-host dash.other.example.test " + domain, "must be set together", 1},
		{share + " -publish", "apply only when serving", 1},
		{share + " -publish-transition", "apply only when serving", 1},
		{share + " -publish-queue", "apply only when serving", 1},
		{share + " -probe", "apply only when serving", 1},
		{share + " -list-projects", "apply only when serving", 1},
		{"-share-auth", "flag provided but not defined: -share-auth", 2},
		{"-share-digest unused", "flag provided but not defined: -share-digest", 2},
	} {
		t.Run(c.args, func(t *testing.T) {
			cmd := exec.Command(os.Args[0], "-test.run=^TestShareFlagsAtStartup$")
			cmd.Env = append(os.Environ(), "DASHBOARD_SHARE_FLAG_CHILD=1", "DASHBOARD_SHARE_FLAG_ARGS="+c.args, "DASHBOARD_PROJECTS=")
			out, err := cmd.CombinedOutput()
			if exit, ok := err.(*exec.ExitError); !ok || exit.ExitCode() != c.code || !strings.Contains(string(out), c.diagnostic) {
				t.Errorf("exit: %v, output: %s", err, out)
			}
		})
	}
}
