package main

import (
	"errors"
	"regexp"
	"strings"
)

// localSuffixes are the only name suffixes -allow-host accepts: names that public DNS never
// resolves (.localhost and .test are reserved by RFC 6761; .kiri.local is the local Kiri
// router's own zone). A public domain is therefore never allowed, exact or by wildcard.
var localSuffixes = []string{".localhost", ".test", ".kiri.local"}

var localNamePattern = regexp.MustCompile(`^` + dnsLabel + `(?:\.` + dnsLabel + `)+$`)

// localHosts is the main listener's opt-in allowlist of extra local names, such as the name a
// local router gives the container (factory-dashboard.kiri.local). Empty means only the
// loopback authority is accepted, as before.
type localHosts struct {
	exact    map[string]bool
	wildcard []string // ".suffix" for each "*.suffix" entry
}

// localDomain reports whether name ends in a local-only suffix with at least one label before it.
func localDomain(name string) bool {
	if len(name) > 253 || !localNamePattern.MatchString(name) {
		return false
	}
	for _, suffix := range localSuffixes {
		if strings.HasSuffix(name, suffix) && len(name) > len(suffix) {
			return true
		}
	}
	return false
}

// parseLocalHosts reads -allow-host values: each is one or more comma-separated entries, either
// an exact lowercase hostname without a port, or "*." followed by a name. Both must sit under a
// local-only suffix: "*.kiri.local" and "*.app.test" are accepted, "*.local" and "*.example.com"
// are not.
func parseLocalHosts(values []string) (localHosts, error) {
	allow := localHosts{exact: map[string]bool{}}
	for _, value := range values {
		for _, entry := range strings.Split(value, ",") {
			if rest, wild := strings.CutPrefix(entry, "*."); wild {
				if !localDomain(rest) && !localDomain("x."+rest) {
					return localHosts{}, errors.New("-allow-host: a wildcard must be *.<name> under .localhost, .test or .kiri.local")
				}
				allow.wildcard = append(allow.wildcard, "."+rest)
				continue
			}
			if !localDomain(entry) {
				return localHosts{}, errors.New("-allow-host: each entry must be a lowercase hostname without a port under .localhost, .test or .kiri.local")
			}
			allow.exact[entry] = true
		}
	}
	return allow, nil
}

func (a localHosts) empty() bool { return len(a.exact) == 0 && len(a.wildcard) == 0 }

// match reports whether a request's Host is an allowed name. A wildcard stands for one or more
// labels; the Host must carry no port.
func (a localHosts) match(name string) bool {
	if a.exact[name] {
		return true
	}
	for _, suffix := range a.wildcard {
		if strings.HasSuffix(name, suffix) && localNamePattern.MatchString(name) {
			return true
		}
	}
	return false
}

// hostValues collects a repeatable string flag.
type hostValues []string

func (h *hostValues) String() string     { return strings.Join(*h, ",") }
func (h *hostValues) Set(v string) error { *h = append(*h, v); return nil }
