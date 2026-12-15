package main

import (
	"net/http"
	"regexp"
	"strings"
)

const dnsLabel = `[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?`

// The share domain is deployment configuration (required when sharing is on).
// It needs at least two labels; the host is exactly one more label under it.
var shareDomainPattern = regexp.MustCompile(`^` + dnsLabel + `(?:\.` + dnsLabel + `)+$`)
var shareLabelPattern = regexp.MustCompile(`^` + dnsLabel + `$`)

// shareSuffixPattern matches the random suffix that a trailing '*' after a prefix
// stands for when a share provider assigns a new link name.
var shareSuffixPattern = regexp.MustCompile(`^[a-z0-9]{1,32}$`)

// validShareHost accepts an exact host, a prefix followed by '*', or a whole-label
// '*', each one label under domain.
func validShareHost(host, domain string) bool {
	if len(domain) > 200 || !shareDomainPattern.MatchString(domain) {
		return false
	}
	label, rest, ok := strings.Cut(host, ".")
	if !ok || rest != domain {
		return false
	}
	if label == "*" {
		return true
	}
	if prefix, found := strings.CutSuffix(label, "*"); found {
		return shareLabelPattern.MatchString(prefix + "0")
	}
	return shareLabelPattern.MatchString(label)
}

// shareHostMatches reports whether name matches the configured exact host, prefix
// with a random suffix, or any single DNS label under the configured share domain.
func shareHostMatches(host, name string) bool {
	prefix, rest, found := strings.Cut(host, "*")
	if !found {
		return name == host
	}
	tail, ok := strings.CutPrefix(name, prefix)
	if !ok {
		return false
	}
	suffix, domain, ok := strings.Cut(tail, ".")
	if !ok || "."+domain != rest {
		return false
	}
	if prefix == "" {
		return shareLabelPattern.MatchString(suffix)
	}
	return shareSuffixPattern.MatchString(suffix) && shareLabelPattern.MatchString(prefix+suffix)
}

// tunnelName returns the public name carried in Host or in Kiri Share's
// forwarded headers on this listener's loopback authority.
func tunnelName(r *http.Request, shareHost, local, localhost string) string {
	if shareHost == "" {
		return ""
	}
	if shareHostMatches(shareHost, r.Host) {
		return r.Host
	}
	if r.Host == local || r.Host == localhost {
		hosts := r.Header.Values("X-Forwarded-Host")
		protos := r.Header.Values("X-Forwarded-Proto")
		if len(hosts) == 1 && len(protos) == 1 && protos[0] == "https" && shareHostMatches(shareHost, hosts[0]) {
			return hosts[0]
		}
	}
	return ""
}
