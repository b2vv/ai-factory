package main

import (
	"fmt"
	"go/version"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

var goWord = regexp.MustCompile("^\"(?:[^\"\\\\]|\\\\.)*\"|^`[^`]*`|^[^\\s`\"()]+")
var goVersion = regexp.MustCompile(`^v[0-9]+(\.[0-9]+){0,2}([-+][a-zA-Z0-9.+-]+)?$`)
var goRelease = regexp.MustCompile(`^1\.[0-9]+(\.[0-9]+|(?:rc|beta)[0-9]+)?$`)

func (l *lockfile) gomod(r *run, file string, data []byte) {
	type request struct {
		pkg      pair
		line     int
		indirect bool
	}
	requires := map[string]request{}
	modern := false
	replacements := map[pair]bool{}
	block, line := "", 0
	for raw := range strings.Lines(string(data)) {
		line++
		bad := fmt.Sprintf("invalid %q line %d", file, line)
		var fields []string
		s := strings.TrimSpace(strings.TrimPrefix(raw, "\ufeff"))
		for s != "" && !strings.HasPrefix(s, "//") {
			word := goWord.FindString(s)
			if s[0] == '(' || s[0] == ')' {
				word = s[:1]
			}
			trust(word != "", bad)
			s = strings.TrimSpace(s[len(word):])
			if word[0] == '"' || word[0] == '`' {
				v, err := strconv.Unquote(word)
				trust(err == nil && filled(v) && !strings.ContainsAny(v, " \t\r\n()"), bad)
				word = v
			}
			fields = append(fields, word)
		}
		if len(fields) == 0 {
			continue
		}
		if fields[0] == ")" {
			trust(block != "" && len(fields) == 1, bad)
			block = ""
			continue
		}
		op := block
		if block == "" {
			op, fields = fields[0], fields[1:]
			if len(fields) == 1 && fields[0] == "(" {
				trust(slices.Contains([]string{"require", "replace", "exclude", "retract", "tool", "godebug", "ignore"}, op), bad)
				block = op
				continue
			}
		}
		trust(!slices.Contains(fields, "(") && !slices.Contains(fields, ")"), bad)
		switch op {
		case "module", "toolchain", "tool", "ignore", "godebug", "exclude", "retract":
		case "go":
			trust(len(fields) == 1 && goRelease.MatchString(fields[0]), bad)
			modern = version.Compare("go"+fields[0], "go1.17") >= 0
		case "require":
			trust(len(fields) == 2 && goVersion.MatchString(fields[1]) && fields[0] != "=>", bad)
			name := fields[0]
			if _, ok := requires[name]; ok {
				r.gap(file, fmt.Sprint(line), name, "duplicate require")
				requires[name] = request{}
				continue
			}
			requires[name] = request{pair{name, fields[1]}, line, indirectComment(s)}
		case "replace":
			i := slices.Index(fields, "=>")
			trust((i == 1 || i == 2 && goVersion.MatchString(fields[1])) && (len(fields) == i+2 || len(fields) == i+3 && goVersion.MatchString(fields[i+2])) && fields[i+1] != "=>", bad)
			version := ""
			if i == 2 {
				version = fields[1]
			}
			replacements[pair{fields[0], version}] = true
		default:
			fail(2, bad)
		}
	}
	trust(block == "", fmt.Sprintf("unfinished block in %q line %d", file, line))
	if len(requires) == 0 {
		r.Missed[file] = "no external packages"
	}
	if !modern && len(requires) > 0 {
		r.gap(file, "go", "", "indirect modules not checked (go below 1.17)")
	}
	for _, req := range requires {
		p := req.pkg
		if req.line == 0 || !modern && req.indirect {
			continue
		}
		if replacements[p] || replacements[pair{p.name, ""}] {
			r.gap(file, fmt.Sprint(req.line), p.name, "replaced module")
		} else {
			l.required[p] = true
		}
	}
}

var cargoField = regexp.MustCompile(`^(name|version|source|checksum)\s*=\s*"([^"\s]+)"$`)
var metadataRow = regexp.MustCompile(`^"[^"]+"\s*=\s*"[^"]+"$`)

func cargoLine(raw string) (string, bool) {
	quoted := false
	for i, c := range raw {
		if c == '"' {
			quoted = !quoted
		}
		if c == '#' && !quoted {
			raw = raw[:i]
			break
		}
	}
	return strings.TrimSpace(raw), quoted
}

func (l *lockfile) cargo(r *run, file string, data []byte) {
	section, line, start := "", 0, 0
	var pkg pair
	source, array, replaced := "", false, false
	finish := func() {
		if section != "[[package]]" && section != "[[patch.unused]]" {
			return
		}
		trust(pkg.name != "" && pkg.version != "", fmt.Sprintf("incomplete package in %q line %d", file, start))
		if section == "[[patch.unused]]" {
			return
		}
		if replaced || source == "" || strings.HasPrefix(source, "git+") {
			r.gap(file, fmt.Sprint(start), pkg.name, "local or git package")
		} else {
			l.required[pkg] = true
		}
	}
	for raw := range strings.Lines(string(data)) {
		line++
		s, quoted := cargoLine(strings.TrimPrefix(raw, "\ufeff"))
		if s == "" {
			continue
		}
		bad := fmt.Sprintf("invalid %q line %d", file, line)
		if array {
			trust(s[0] != '[', bad)
			array = quoted || !strings.HasSuffix(s, "]")
			continue
		}
		switch s {
		case "[[package]]", "[[patch.unused]]", "[metadata]":
			finish()
			section, start, pkg, source, replaced = s, line, pair{}, "", false
			continue
		}
		if section == "[metadata]" {
			trust(metadataRow.MatchString(s), bad)
			continue
		}
		key, value, _ := strings.Cut(s, "=")
		value = strings.TrimSpace(value)
		if section == "" {
			trust(strings.TrimSpace(key) == "version" && (value == "3" || value == "4"), bad)
			section = "header"
			continue
		}
		trust(section == "[[package]]" || section == "[[patch.unused]]", bad)
		switch strings.TrimSpace(key) {
		case "replace":
			trust(len(value) > 2 && value[0] == '"' && value[len(value)-1] == '"', bad)
			replaced = true
		case "dependencies":
			trust(strings.HasPrefix(value, "["), bad)
			array = quoted || !strings.HasSuffix(value, "]")
		default:
			m := cargoField.FindStringSubmatch(s)
			trust(m != nil, bad)
			switch m[1] {
			case "name":
				trust(pkg.name == "", bad)
				pkg.name = m[2]
			case "version":
				trust(pkg.version == "", bad)
				pkg.version = m[2]
			case "source":
				proto, rest, _ := strings.Cut(m[2], "+")
				trust(source == "" && rest != "" && (proto == "registry" || proto == "sparse" || proto == "git"), bad)
				source = m[2]
			}
		}
	}
	trust(section != "" && !array, fmt.Sprintf("incomplete %q line %d", file, max(1, line)))
	finish()
}

func indirectComment(s string) bool {
	words := strings.Fields(strings.TrimPrefix(s, "//"))
	return len(words) > 0 && (words[0] == "indirect" || words[0] == "indirect;")
}
