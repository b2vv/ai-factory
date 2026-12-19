#!/bin/sh
# Reproducible global connection of the installed AI Factory skills to an agent's skill
# discovery directory. The managed kit is the single source of truth: this creates SYMLINKS
# that point at the kit's skill directories, never copies skill bodies, never edits provenance,
# and contains no secrets or machine-specific absolute paths.
#
# SOURCE  = <this repo>/skills  (derived from the script's own location; portable).
# TARGET  = the discovery directory an agent reads, e.g. ~/.claude/skills (which itself may be
#           a symlink to a shared ~/.agents/skills tree). Pass it explicitly or set
#           AF_SKILLS_TARGET; default is the first existing of ~/.claude/skills or ~/.agents/skills.
#
# Safety contract (matches the reviewed connection procedure):
#   - ADDITIVE by default: only skills ABSENT from the target are connected (new symlink).
#   - Connected grouped skills get a relative flat alias when that name is free.
#   - NEVER overwrites or deletes a local skill. A same-named target that differs in content is
#     reported as CONFLICT and skipped (local customization preserved).
#   - A same-named IDENTICAL target is reported and skipped unless --adopt-identical is given,
#     in which case the original is MOVED ASIDE (reversible) into <target>/.superseded-<ts>/
#     and replaced by a symlink to the kit — never deleted.
#   - Snapshot/vendor trees (synced/, .trash, dot-dirs) and non-skill entries are ignored.
#   - The whole discovery directory symlink is never repointed.
#
# Usage:
#   tools/connect-skills.sh [--adopt-identical] [--dry-run] [--python PATH] [TARGET_DIR]
#
set -eu

adopt_identical=0
dry_run=0
target=""
python=python3
while [ "$#" -gt 0 ]; do
  arg=$1
  shift
  case "$arg" in
    --adopt-identical) adopt_identical=1 ;;
    --dry-run) dry_run=1 ;;
    --python)
      [ "$#" -gt 0 ] || exit 2
      case "$1" in /*) python=$1 ;; *) echo "absolute interpreter required" >&2; exit 2 ;; esac
      shift ;;
    --*) echo "unknown option: $arg" >&2; exit 2 ;;
    *) target="$arg" ;;
  esac
done

newline='
'
resolve_directory() {
  # Keep even a trailing newline in the resolved directory name.
  resolved_dir=$(CDPATH= cd -P -- "$1" && pwd -P && printf '.') || return
  resolved_dir=${resolved_dir%"$newline."}
}

check_target_path() {
  "$python" -I -B -c '
import sys
import unicodedata

if any(unicodedata.category(char) == "Cc" for char in sys.argv[1]):
    sys.exit("target path must not contain control characters")
' "$1"
}

# Compare device and inode along a physical directory's ancestor chain.
directory_within() {
  ancestor=$1
  while :; do
    [ "$ancestor" -ef "$2" ] && return 0
    [ "$ancestor" = / ] && return 1
    ancestor=${ancestor%/*}
    ancestor=${ancestor:-/}
  done
}

# SOURCE: the kit's skills dir, relative to this script. No hardcoded machine path.
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
resolve_directory "$script_dir/../skills"
src=$resolved_dir

# TARGET discovery dir: arg > env > first existing default. Resolve through a dir symlink.
if [ -z "$target" ]; then
  target="${AF_SKILLS_TARGET:-}"
fi
if [ -z "$target" ]; then
  for d in "$HOME/.claude/skills" "$HOME/.agents/skills"; do
    [ -e "$d" ] && { target="$d"; break; }
  done
fi
[ -n "$target" ] || { echo "no TARGET discovery dir found; pass one explicitly" >&2; exit 2; }
check_target_path "$target"
# Follow a directory symlink to its real location so we add entries in the real tree.
resolve_directory "$target"
if [ "$resolved_dir" != "$target" ]; then
  check_target_path "$resolved_dir"
fi
target=$resolved_dir

refuse_source_overlap() {
  echo 'target links would overlap the kit skills source' >&2
  exit 2
}
[ "$src" -ef "$src" ] || { echo 'cannot compare kit directory identity' >&2; exit 2; }
if directory_within "$target" "$src"; then
  refuse_source_overlap
fi

# One kit per home (T15 A17, T30 A6): skills of another kit than the one bound to this home are not connected.
kit_root=$(CDPATH= cd -- "$script_dir/.." && pwd -P)
owner="$HOME/.agents/.ai-factory-instructions/owner.json"
if [ -f "$owner" ]; then
  bound=$("$python" -I -B -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("root","") if isinstance(d,dict) else "")' "$owner") \
    || { echo "unreadable home binding: $owner" >&2; exit 2; }
  if [ "$bound" != "$kit_root" ]; then
    echo "home already bound to another managed root: $bound" >&2; exit 3
  fi
fi

ts=$(date +%Y%m%d-%H%M%S)
hold="$target/.superseded-$ts"
connected=0; skipped_identical=0; conflicts=0; already=0

# Validate complete path records before serializing them as lines for the shell.
# A failure in any batch aborts the assignment before any links can be planned.
skill_files=$(find "$src" \( -path "$src/synced" -o -name '.*' \) -prune \
  -o -name SKILL.md -type f -exec "$python" -I -B -c '
import os
import sys
import unicodedata

paths = sys.argv[1:]
if any(unicodedata.category(char) == "Cc" for path in paths for char in path):
    sys.exit("source skill paths must not contain control characters")
sys.stdout.buffer.writelines(os.fsencode(path) + b"\n" for path in paths)
' {} +)
planned_aliases=$newline

blocked_parent() {
  parent_dir=${1%/*}
  while [ "$parent_dir" != "$target" ]; do
    if [ -L "$parent_dir" ] || { [ -e "$parent_dir" ] && [ ! -d "$parent_dir" ]; }; then
      return 0
    fi
    parent_dir=${parent_dir%/*}
  done
  return 1
}

check_source_overlap() {
  destination=$1
  # These destinations are already preserved by the link loop.
  if [ -L "$destination" ] || blocked_parent "$destination"; then
    return 0
  fi
  existing=$destination
  while [ ! -d "$existing" ]; do
    existing=${existing%/*}
  done
  resolve_directory "$existing"
  if directory_within "$resolved_dir" "$src" ||
     { [ "$existing" = "$destination" ] && directory_within "$src" "$resolved_dir"; }; then
    refuse_source_overlap
  fi
}

# An ancestor target can be used when all its destinations are disjoint from
# the source. Check the entire inventory before writing any unrelated links.
if directory_within "$src" "$target"; then
  while IFS= read -r skill_md; do
    [ -n "$skill_md" ] || continue
    rel=${skill_md#"$src"/}
    rel_dir=${rel%/SKILL.md}
    check_source_overlap "$target/$rel_dir"
    if [ "$adopt_identical" = 1 ]; then
      check_source_overlap "$hold/$rel_dir"
    fi
  done <<EOF
$skill_files
EOF
fi

connect_flat_alias() {
  alias_name=${rel_dir##*/}
  [ "$alias_name" != "$rel_dir" ] || return 0
  alias_path="$target/$alias_name"

  # Every source path reserves its first component, regardless of processing order.
  case "$newline$skill_files" in
    *"$newline$src/$alias_name/"*)
      echo "CONFLICT $alias_name (flat alias for $rel_dir; name reserved by kit)"
      return 0 ;;
  esac
  case "$planned_aliases" in
    *"$newline$alias_name$newline"*)
      echo "CONFLICT $alias_name (flat alias for $rel_dir; name already assigned)"
      return 0 ;;
  esac
  if [ -L "$alias_path" ] && [ "$(readlink "$alias_path")" = "$rel_dir" ]; then
    return 0
  fi
  if [ -e "$alias_path" ] || [ -L "$alias_path" ]; then
    echo "CONFLICT $alias_name (flat alias for $rel_dir; existing entry preserved)"
    return 0
  fi
  if [ "$dry_run" = 0 ]; then
    # Create the link at this exact path, even if a directory appeared after the check.
    "$python" -I -B -c 'import os, sys; os.symlink(sys.argv[1], sys.argv[2])' "$rel_dir" "$alias_path"
  fi
  planned_aliases="$planned_aliases$alias_name$newline"
  echo "ALIAS $alias_name -> $rel_dir"
}

# Iterate kit skills by their SKILL.md, deriving the skill directory (relative to src).
while IFS= read -r skill_md; do
  [ -n "$skill_md" ] || continue
  rel=${skill_md#"$src"/}            # e.g. arch/code-review/SKILL.md
  rel_dir=${rel%/SKILL.md}           # e.g. arch/code-review
  kit_dir="$src/$rel_dir"
  tgt_dir="$target/$rel_dir"

  if blocked_parent "$tgt_dir"; then
    echo "CONFLICT $rel_dir (target parent is a symlink or not a directory; preserved)"
    conflicts=$((conflicts+1)); continue
  fi
  if [ -L "$tgt_dir" ]; then
    if [ ! -d "$tgt_dir" ] || [ ! -f "$tgt_dir/SKILL.md" ]; then
      echo "CONFLICT $rel_dir (dangling or missing skill target; preserved)"; conflicts=$((conflicts+1)); continue
    fi
    resolved=$(CDPATH= cd -- "$tgt_dir" && pwd -P)
    expected=$(CDPATH= cd -- "$kit_dir" && pwd -P)
    if [ "$resolved" != "$expected" ]; then
      echo "CONFLICT $rel_dir (symlink targets another location; preserved)"; conflicts=$((conflicts+1)); continue
    fi
    echo "ALREADY  $rel_dir -> $(readlink "$tgt_dir")"; already=$((already+1))
    connect_flat_alias
    continue
  fi
  if [ ! -e "$tgt_dir" ]; then
    if [ "$dry_run" = 1 ]; then echo "CONNECT  $rel_dir (new)"; else
      mkdir -p "$(dirname -- "$tgt_dir")"; ln -s "$kit_dir" "$tgt_dir"; echo "CONNECT  $rel_dir"
    fi
    connected=$((connected+1))
    connect_flat_alias
    continue
  fi
  # target exists as a real dir: compare the SKILL.md content
  if [ -f "$tgt_dir/SKILL.md" ] && cmp -s "$tgt_dir/SKILL.md" "$kit_dir/SKILL.md"; then
    if [ "$adopt_identical" = 1 ]; then
      backup="$hold/$rel_dir"
      if blocked_parent "$backup" || [ -e "$backup" ] || [ -L "$backup" ]; then
        echo "CONFLICT $rel_dir (backup path unavailable; preserved)"
        conflicts=$((conflicts+1)); continue
      fi
      if [ "$dry_run" = 1 ]; then echo "ADOPT    $rel_dir (identical -> kit, move aside)"; else
        mkdir -p "$(dirname -- "$backup")"; mv "$tgt_dir" "$backup"; ln -s "$kit_dir" "$tgt_dir"
        echo "ADOPT    $rel_dir (original kept in ${hold##*/})"
      fi
      connected=$((connected+1))
      connect_flat_alias
    else
      echo "IDENTICAL $rel_dir (skipped; use --adopt-identical to point at kit)"; skipped_identical=$((skipped_identical+1))
    fi
    continue
  fi
  echo "CONFLICT $rel_dir (target differs; preserved, not overwritten)"; conflicts=$((conflicts+1))
done <<EOF
$skill_files
EOF

echo "---"
echo "source(kit): $src"
echo "target:      $target"
echo "done. (counts above are per-line; run with --dry-run to preview)"
