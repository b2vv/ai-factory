package main

import (
	"fmt"
	"regexp"
	"strings"
)

var pipSeparators = regexp.MustCompile(`[-_.]+`)

func pipName(s string) string { return pipSeparators.ReplaceAllString(strings.ToLower(s), "-") }

const distribution = `[a-zA-Z0-9](?:[a-zA-Z0-9._-]*[a-zA-Z0-9])?`
const specifier = `(===|==|!=|~=|<=|>=|<|>)\s*([a-zA-Z0-9*+!._-]+)`

var requirement = regexp.MustCompile(`^(` + distribution + `)(?:\[\s*` + distribution + `(?:\s*,\s*` + distribution + `)*\s*\])?\s*(?:` + specifier + `((?:\s*,\s*` + specifier + `)*))?$`)
var include = regexp.MustCompile(`^(?:-[rc]\s*|--(?:requirement|constraint)(?:=|\s+))\S.*$`)
var editable = regexp.MustCompile(`^(?:-e\s*|--editable(?:=|\s+))\S.*$`)
var location = regexp.MustCompile(`^(?:` + distribution + `(?:\[[^\]]+\])?\s*@\s*)?(?:[a-zA-Z][a-zA-Z0-9+.\-]*:\S+|[.~]?\.?/\S*|[^\s]+/(?:\S+)?|\S+\.(?:whl|zip|tar\.gz))$`)
var pipHash = regexp.MustCompile(`^--hash=[a-zA-Z0-9_-]+:[a-fA-F0-9]+$`)
var marker = regexp.MustCompile(`^[a-zA-Z_()"'].*(?:[=<>!~]|\bin\b).+$`)

func (l *lockfile) pip(r *run, file string, data []byte) {
	var joined strings.Builder
	line, start := 0, 0
	more := false
	for raw := range strings.Lines(strings.TrimPrefix(string(data), "\ufeff")) {
		line++
		if !more {
			start = line
		}
		var s string
		s, more = strings.CutSuffix(strings.TrimRight(raw, "\r\n"), `\`)
		joined.WriteString(s)
		if more {
			continue
		}
		s = strings.TrimSpace(joined.String())
		joined.Reset()
		if s == "" || strings.HasPrefix(s, "#") {
			continue
		}
		for i := 1; i < len(s); i++ {
			if s[i] == '#' && (s[i-1] == ' ' || s[i-1] == '\t') {
				s = strings.TrimSpace(s[:i])
				break
			}
		}
		bad := fmt.Sprintf("invalid %q line %d", file, start)
		gap := func(reason string) { r.gap(file, fmt.Sprint(start), "", reason) }
		switch {
		case include.MatchString(s):
			gap("include")
		case editable.MatchString(s), location.MatchString(s):
			gap("local or url")
		case s == "-r" || s == "-c" || s == "-e" || s == "--requirement" || s == "--constraint" || s == "--editable":
			fail(2, bad)
		case strings.HasPrefix(s, "--"):
			gap("option")
		default:
			if i := strings.Index(s, "--hash"); i >= 0 {
				trust(i > 0 && strings.ContainsAny(s[i-1:i], " \t"), bad)
				for hash := range strings.FieldsSeq(s[i:]) {
					trust(pipHash.MatchString(hash), bad)
				}
				s = s[:i]
			}
			spec, condition, has := strings.Cut(s, ";")
			trust(!has || marker.MatchString(strings.TrimSpace(condition)), bad)
			m := requirement.FindStringSubmatch(strings.TrimSpace(spec))
			trust(m != nil, bad)
			if m[2] != "==" || strings.Contains(m[3], "*") || m[4] != "" {
				gap("not pinned")
			} else {
				l.required[pair{pipName(m[1]), m[3]}] = true
			}
		}
	}
	trust(!more, fmt.Sprintf("unfinished %q line %d", file, line))
}
