#!/usr/bin/env bash
# Install this repo's skills and agents, plus the pinned third-party skills they
# reference, into the user-level Claude Code directories.
#
#   ~/.claude/skills/<name>/   this repo's skills + selected Matt Pocock skills
#   ~/.claude/agents/          this repo's agents
#   ~/.claude/commands/        selected slash commands from alirezarezvani/claude-skills
#   ~/.claude-skills/          alirezarezvani/claude-skills reference library (read on demand)
#
# Ownership: every installed entry is a unit (skill:<name>, agent:<name>,
# command:<name>, library). The installer records the units it owns, with a
# content hash, in ~/.claude/.pcs/manifest. It updates a unit only while the
# installed copy still matches that hash. A unit you edited, or an entry it did
# not create, is a conflict: the run then writes nothing and exits 3. A unit you
# deleted stays deleted. List unit ids in ~/.claude/pcs.skip to opt out of them.
#
# Usage:
#   bash install.sh                      install or update (all or nothing)
#   bash install.sh plan                 show what would happen; write nothing
#   bash install.sh adopt <unit>...      overwrite named conflicts, with a backup
#   bash install.sh adopt --all          adopt every current conflict
#   bash install.sh check [DIR...]       read-only drift report
#   PCS_SKIP_LIBRARY=1 bash install.sh   skip the ~/.claude-skills library and its commands
#
# Exit codes: 0 ok, 1 drift found by check, 2 usage, 3 conflicts (nothing written).
set -euo pipefail

# Third-party sources are pinned so a new upstream commit never reaches your
# sessions unreviewed. Bump a SHA deliberately, then re-run install.sh.
# The PCS_* overrides exist for the test suite (local fixture repos).
MATT_REPO="${PCS_MATT_REPO:-https://github.com/mattpocock/skills}"
MATT_SHA="${PCS_MATT_SHA:-6fd947921b935b7e1e69293a200400f0fdd5c15f}"
MATT_SKILLS=(
  productivity/grilling productivity/grill-me productivity/writing-for-agents
  engineering/codebase-design engineering/domain-modeling engineering/diagnosing-bugs
  engineering/tdd engineering/triage engineering/to-spec engineering/to-tickets
  engineering/improve-codebase-architecture engineering/setup-matt-pocock-skills
  misc/setup-pre-commit misc/migrate-to-shoehorn
)

LIBRARY_REPO="${PCS_LIBRARY_REPO:-https://github.com/alirezarezvani/claude-skills}"
LIBRARY_SHA="${PCS_LIBRARY_SHA:-19392f7a08264ed00486a251f5b2098321771f94}"
LIBRARY_TEAMS=(
  engineering-team engineering product-team marketing-skill c-level-advisor
  project-management business-growth finance ra-qm-team markdown-html
)
# `tdd` is left out on purpose: Matt Pocock's `tdd` skill owns that name.
LIBRARY_COMMANDS=(
  a11y-audit changelog code-to-prd competitive-matrix financial-health focused-fix
  google-workspace okr persona pipeline plugin-audit prd project-health retro rice
  saas-health seo-auditor sprint-health sprint-plan tech-debt user-story
)

# Internal: lets the test suite build fixture repos without duplicating the lists.
if [[ "${PCS_PRINT_LISTS:-0}" == "1" ]]; then
  for s in "${MATT_SKILLS[@]}"; do echo "matt $s"; done
  for s in "${LIBRARY_TEAMS[@]}"; do echo "team $s"; done
  for s in "${LIBRARY_COMMANDS[@]}"; do echo "command $s"; done
  exit 0
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
CLAUDE_DIR="${HOME}/.claude"
LIBRARY_DIR="${HOME}/.claude-skills"
STATE_DIR="${CLAUDE_DIR}/.pcs"
MANIFEST="${STATE_DIR}/manifest"
SKIP_FILE="${CLAUDE_DIR}/pcs.skip"
MARKER_NAME=".installed-by-portable-claude-skills"
SKIP_LIBRARY="${PCS_SKIP_LIBRARY:-0}"

log() { printf '[portable-claude-skills] %s\n' "$*"; }
err() { printf '[portable-claude-skills] %s\n' "$*" >&2; }

usage() {
  cat >&2 <<'EOF'
usage: bash install.sh                  install or update (all or nothing)
       bash install.sh plan             print the plan; write nothing
       bash install.sh adopt UNIT...    overwrite the named units, keeping a backup
       bash install.sh adopt --all      adopt every unit currently in conflict
       bash install.sh check [DIR...]   read-only drift report
EOF
}

WORK=""
cleanup() { if [[ -n "$WORK" ]]; then rm -rf "$WORK"; fi; }
trap cleanup EXIT

# --------------------------------------------------------------------------
# Hashing. --no-filters keeps the result independent of any surrounding repo's
# attributes (the home directory may itself be a git repo).

hash_stdin() { git hash-object --no-filters --stdin; }
hash_file() { git hash-object --no-filters -- "$1"; }

# Print a file without the `model:` and `effort:` lines of its frontmatter.
# Those keys are machine-owned pins, so changing them is not an edit.
strip_pins() {
  awk 'NR == 1 && $0 == "---" { fm = 1; print; next }
       fm == 1 && $0 == "---" { fm = 2; print; next }
       fm == 1 && /^(model|effort)[ \t]*:/ { next }
       { print }' "$1"
}

# Print incoming file $2 with the model/effort lines of existing file $1.
merge_pins() {
  awk -v ex="$1" '
    BEGIN {
      n = 0
      while ((getline line < ex) > 0) {
        n++
        if (n == 1) { if (line != "---") break; continue }
        if (line == "---") break
        if (line ~ /^model[ \t]*:/) pm = line
        else if (line ~ /^effort[ \t]*:/) pe = line
      }
      close(ex)
    }
    NR == 1 && $0 == "---" { fm = 1; print; next }
    fm == 1 && $0 == "---" {
      if (pm != "" && !sm) print pm
      if (pe != "" && !se) print pe
      fm = 2; print; next
    }
    fm == 1 && /^model[ \t]*:/  { print (pm != "" ? pm : $0); sm = 1; next }
    fm == 1 && /^effort[ \t]*:/ { print (pe != "" ? pe : $0); se = 1; next }
    { print }' "$2"
}

# Hash a directory: sorted "<path><TAB><blob hash>" lines, top-level .pcs-origin excluded.
# .DS_Store is excluded too: macOS Finder writes one into any folder it shows,
# and that must not turn an untouched skill into a "local edit" conflict.
dir_hash() {
  local d="$1" tmp="$WORK/dirhash"
  (
    cd "$d"
    find . -type f ! -path ./.pcs-origin ! -name .DS_Store | sed 's#^\./##' | LC_ALL=C sort > "$tmp.files"
    find . -type l | sed 's#^\./##' | LC_ALL=C sort > "$tmp.links"
    if [[ -s "$tmp.files" ]]; then
      # Absolute paths: inside a git checkout, --stdin-paths resolves relative
      # paths from the repo top level, not from the current directory.
      awk -v d="$PWD" '{ print d "/" $0 }' "$tmp.files" |
        git hash-object --no-filters --stdin-paths > "$tmp.hashes"
      paste "$tmp.files" "$tmp.hashes"
    fi
    while IFS= read -r p; do
      printf '%s\t%s\n' "$p" "$(readlink "$p" | hash_stdin)"
    done < "$tmp.links"
  ) | LC_ALL=C sort | hash_stdin
}

# Hash whatever sits at a target path, as the given unit kind would.
target_hash() {
  local kind="$1" path="$2"
  case "$kind" in
    dir) if [[ -d "$path" ]]; then dir_hash "$path"; else echo type-mismatch; fi ;;
    agent) if [[ -f "$path" ]]; then strip_pins "$path" | hash_stdin; else echo type-mismatch; fi ;;
    file) if [[ -f "$path" ]]; then hash_file "$path"; else echo type-mismatch; fi ;;
  esac
}

incoming_hash() {
  local kind="$1" src="$2"
  case "$kind" in
    dir) dir_hash "$src" ;;
    agent) strip_pins "$src" | hash_stdin ;;
    file) hash_file "$src" ;;
    library) printf '%s\n' "$LIBRARY_SHA" ;;
  esac
}

# --------------------------------------------------------------------------
# State files.

repo_commit() {
  local top
  if ! top="$(git -C "$REPO_DIR" rev-parse --show-toplevel 2>/dev/null)"; then
    echo unknown; return
  fi
  top="$(cd "$top" && pwd -P)"
  # Only trust HEAD when this script sits at the top of its own checkout;
  # a plain copy inside some other repo must not borrow that repo's HEAD.
  if [[ "$top" == "$REPO_DIR" ]]; then
    git -C "$REPO_DIR" rev-parse HEAD 2>/dev/null || echo unknown
  else
    echo unknown
  fi
}

manifest_commit() {
  if [[ -f "$MANIFEST" ]]; then
    awk '$1 == "commit" { print $2; exit }' "$MANIFEST"
  fi
}

# Print the manifest hash of a unit; fail when the unit is not owned.
manifest_hash() {
  [[ -f "$MANIFEST" ]] || return 1
  awk -v id="$1" '$1 == "unit" && $2 == id { print $3; f = 1; exit } END { exit !f }' "$MANIFEST"
}

manifest_units() {
  if [[ -f "$MANIFEST" ]]; then awk '$1 == "unit" { print $2 }' "$MANIFEST"; fi
}

is_skipped() {
  [[ -f "$SKIP_FILE" ]] || return 1
  awk -v id="$1" '{ sub(/#.*/, ""); gsub(/^[ \t]+|[ \t]+$/, "") }
                  $0 == id { f = 1; exit } END { exit !f }' "$SKIP_FILE"
}

# Write the manifest atomically; leave it untouched when nothing changed.
# Reads "unit <id> <hash>" lines on stdin.
write_manifest() {
  local commit="$1" tmp
  mkdir -p "$STATE_DIR"
  tmp="$STATE_DIR/manifest.tmp.$$"
  { echo "commit $commit"; LC_ALL=C sort -u; } > "$tmp"
  if [[ -f "$MANIFEST" ]] && cmp -s "$tmp" "$MANIFEST"; then
    rm -f "$tmp"
  else
    mv "$tmp" "$MANIFEST"
  fi
}

# --------------------------------------------------------------------------
# Units. Parallel arrays (bash 3.2 has no associative arrays).

U_ID=(); U_KIND=(); U_SRC=(); U_TGT=(); U_ORIGIN=(); U_HASH=(); U_STATE=(); U_REASON=()
BREAKS=()

add_unit() {
  local id="$1" i
  for ((i = 0; i < ${#U_ID[@]}; i++)); do
    if [[ "${U_ID[$i]}" == "$id" ]]; then err "duplicate unit id: $id"; exit 1; fi
  done
  U_ID+=("$id"); U_KIND+=("$2"); U_SRC+=("$3"); U_TGT+=("$4"); U_ORIGIN+=("$5")
  U_HASH+=(""); U_STATE+=(""); U_REASON+=("")
}

unit_index() {
  local i
  for ((i = 0; i < ${#U_ID[@]}; i++)); do
    if [[ "${U_ID[$i]}" == "$1" ]]; then echo "$i"; return 0; fi
  done
  return 1
}

# Shallow-fetch a single pinned commit, optionally limited to some top-level dirs.
fetch_pinned() {
  local url="$1" sha="$2" dest="$3"
  shift 3
  rm -rf "$dest"
  git init -q "$dest"
  git -C "$dest" remote add origin "$url"
  git -C "$dest" fetch -q --depth 1 --filter=blob:none origin "$sha"
  if (($# > 0)); then
    git -C "$dest" sparse-checkout set --cone "$@"
  fi
  git -C "$dest" checkout -q FETCH_HEAD
}

# Build the full incoming set in $WORK before anything is decided or written,
# so a failed fetch leaves the machine untouched.
stage_units() {
  local s n b command
  WORK="$(mktemp -d)"
  mkdir -p "$WORK/stage/skills" "$WORK/stage/commands"

  for s in "$REPO_DIR"/skills/*/; do
    [[ -d "$s" ]] || continue
    s="${s%/}"; n="$(basename "$s")"
    add_unit "skill:$n" dir "$s" "$CLAUDE_DIR/skills/$n" "$n"
  done
  for s in "$REPO_DIR"/agents/*.md; do
    [[ -f "$s" ]] || continue
    n="$(basename "$s" .md)"
    add_unit "agent:$n" agent "$s" "$CLAUDE_DIR/agents/$n.md" ""
  done

  log "fetching Matt Pocock skills @ ${MATT_SHA:0:7}"
  fetch_pinned "$MATT_REPO" "$MATT_SHA" "$WORK/matt" skills
  for s in "${MATT_SKILLS[@]}"; do
    b="$(basename "$s")"
    cp -R "$WORK/matt/skills/$s" "$WORK/stage/skills/$b"
    cp "$WORK/matt/LICENSE" "$WORK/stage/skills/$b/LICENSE"
    add_unit "skill:$b" dir "$WORK/stage/skills/$b" "$CLAUDE_DIR/skills/$b" ""
  done

  if [[ "$SKIP_LIBRARY" == "1" ]]; then
    log "PCS_SKIP_LIBRARY=1: skipping ~/.claude-skills and its commands"
    return 0
  fi

  log "fetching alirezarezvani/claude-skills library @ ${LIBRARY_SHA:0:7}"
  fetch_pinned "$LIBRARY_REPO" "$LIBRARY_SHA" "$WORK/library" "${LIBRARY_TEAMS[@]}" commands
  mkdir -p "$WORK/stage/library"
  cp "$WORK/library/LICENSE" "$WORK/stage/library/LICENSE"
  for s in "${LIBRARY_TEAMS[@]}"; do
    cp -R "$WORK/library/$s" "$WORK/stage/library/$s"
  done
  add_unit library library "$WORK/stage/library" "$LIBRARY_DIR" ""

  # Upstream commands use paths relative to the library root (`product-team/skills/...`).
  # Installed globally they run from any repo, so anchor those paths at ~/.claude-skills.
  local teams_pattern
  teams_pattern="$(IFS='|'; echo "${LIBRARY_TEAMS[*]}")"
  for command in "${LIBRARY_COMMANDS[@]}"; do
    # The second expression fixes an upstream stale path (focused-fix moved under skills/).
    sed -E -e "s#(^|[^A-Za-z0-9_./~-])(${teams_pattern})/#\1~/.claude-skills/\2/#g" \
      -e "s#~/\.claude-skills/engineering/focused-fix#~/.claude-skills/engineering/skills/focused-fix#g" \
      "$WORK/library/commands/$command.md" > "$WORK/stage/commands/$command.md"
    add_unit "command:$command" file "$WORK/stage/commands/$command.md" \
      "$CLAUDE_DIR/commands/$command.md" ""
  done
}

# --------------------------------------------------------------------------
# Decisions.

# Lexically normalise an absolute path (no symlink resolution; portable).
normpath() {
  local p="$1" out="" seg
  local IFS=/
  local -a parts
  read -r -a parts <<< "$p"
  for seg in ${parts[@]+"${parts[@]}"}; do
    case "$seg" in
      '' | .) ;;
      ..) out="${out%/*}" ;;
      *) out="$out/$seg" ;;
    esac
  done
  printf '%s\n' "${out:-/}"
}

# Fill BREAKS with symlinks in ~/.claude/{skills,agents,commands} that point
# into ~/.claude-skills at a path the incoming library tree does not have.
library_breaks() {
  local incoming="$1" d l tgt abs rel lib_lex lib_phys
  BREAKS=()
  lib_lex="$(normpath "$LIBRARY_DIR")"
  lib_phys="$(normpath "$(cd "$HOME" && pwd -P)/.claude-skills")"
  for d in "$CLAUDE_DIR/skills" "$CLAUDE_DIR/agents" "$CLAUDE_DIR/commands"; do
    [[ -d "$d" ]] || continue
    for l in "$d"/* "$d"/.[!.]*; do
      [[ -L "$l" ]] || continue
      tgt="$(readlink "$l")"
      case "$tgt" in
        /*) abs="$(normpath "$tgt")" ;;
        *) abs="$(normpath "$d/$tgt")" ;;
      esac
      case "$abs" in
        "$lib_lex"/*) rel="${abs#"$lib_lex"/}" ;;
        "$lib_phys"/*) rel="${abs#"$lib_phys"/}" ;;
        "$lib_lex" | "$lib_phys") continue ;;
        *) continue ;;
      esac
      if [[ ! -e "$incoming/$rel" && ! -L "$incoming/$rel" ]]; then
        BREAKS+=("${l#"$HOME"/} -> $tgt")
      fi
    done
  done
}

set_state() { U_STATE[$1]="$2"; U_REASON[$1]="$3"; }

decide_library() {
  local i="$1" owned="$2" marker="$LIBRARY_DIR/$MARKER_NAME"
  if [[ -L "$LIBRARY_DIR" ]]; then
    set_state "$i" conflict "symlink"; return
  fi
  if [[ ! -e "$LIBRARY_DIR" ]]; then
    if [[ "$owned" == 1 ]]; then
      set_state "$i" deleted "removed by you; not restored"; return
    fi
    set_state "$i" new "pinned @ ${LIBRARY_SHA:0:7}"
  elif [[ -f "$marker" && ! -L "$marker" ]]; then
    if [[ "$(head -n 1 "$marker")" == "$LIBRARY_SHA" ]]; then
      set_state "$i" same "pinned @ ${LIBRARY_SHA:0:7}"; return
    fi
    set_state "$i" update "$(head -n 1 "$marker" | cut -c1-7) -> ${LIBRARY_SHA:0:7}"
  else
    library_breaks "${U_SRC[$i]}"
    set_state "$i" conflict "not installed by this installer (no marker)"
    if ((${#BREAKS[@]} > 0)); then
      U_REASON[i]="${U_REASON[$i]}; adopting would break ${#BREAKS[@]} symlinks"
    fi
    return
  fi
  library_breaks "${U_SRC[$i]}"
  if ((${#BREAKS[@]} > 0)); then
    set_state "$i" conflict "would break ${#BREAKS[@]} symlinks"
  fi
}

decide_unit() {
  local i="$1" id="${U_ID[$1]}" kind="${U_KIND[$1]}" t="${U_TGT[$1]}"
  local mh="" owned=0 th
  if mh="$(manifest_hash "$id")"; then owned=1; fi
  if is_skipped "$id"; then set_state "$i" skip "listed in pcs.skip"; return; fi
  if [[ "$kind" == library ]]; then decide_library "$i" "$owned"; return; fi
  # Symlink first: a dangling link would otherwise look absent.
  if [[ -L "$t" ]]; then set_state "$i" conflict "symlink"; return; fi
  if [[ ! -e "$t" ]]; then
    if [[ "$owned" == 1 ]]; then
      set_state "$i" deleted "removed by you; not restored"
    else
      set_state "$i" new "not installed yet"
    fi
    return
  fi
  th="$(target_hash "$kind" "$t")"
  if [[ "$th" == "${U_HASH[$i]}" ]]; then
    set_state "$i" same "up to date"
  elif [[ "$owned" == 1 && "$th" == "$mh" ]]; then
    set_state "$i" update "unchanged since last install"
  elif [[ "$owned" == 1 ]]; then
    set_state "$i" conflict "edited locally"
  else
    set_state "$i" conflict "not installed by this installer"
  fi
}

# Decide every shipped unit, then add manifest units that are no longer shipped.
plan_units() {
  local i id n="${#U_ID[@]}"
  for ((i = 0; i < n; i++)); do
    U_HASH[i]="$(incoming_hash "${U_KIND[$i]}" "${U_SRC[$i]}")"
    decide_unit "$i"
  done
  while IFS= read -r id; do
    [[ -n "$id" ]] || continue
    if unit_index "$id" > /dev/null; then continue; fi
    add_unit "$id" none "" "" ""
    i=$((${#U_ID[@]} - 1))
    U_HASH[i]="$(manifest_hash "$id")"
    if [[ "$SKIP_LIBRARY" == "1" && ("$id" == library || "$id" == command:*) ]]; then
      set_state "$i" skip "PCS_SKIP_LIBRARY=1"
    else
      set_state "$i" orphan "no longer shipped; left alone"
    fi
  done < <(manifest_units)
}

count_state() {
  local i c=0
  for ((i = 0; i < ${#U_ID[@]}; i++)); do
    if [[ "${U_STATE[$i]}" == "$1" ]]; then c=$((c + 1)); fi
  done
  echo "$c"
}

print_plan() {
  local i s
  for ((i = 0; i < ${#U_ID[@]}; i++)); do
    printf '%-9s %-44s %s\n' "${U_STATE[$i]}" "${U_ID[$i]}" "${U_REASON[$i]}"
    if [[ "${U_KIND[$i]}" == library && "${U_STATE[$i]}" == conflict ]]; then
      library_breaks "${U_SRC[$i]}"
      for s in ${BREAKS[@]+"${BREAKS[@]}"}; do printf '%-9s %-44s %s\n' "" "  link" "$s"; done
    fi
  done
  printf 'summary: %s new, %s update, %s same, %s skip, %s deleted, %s orphan, %s conflict\n' \
    "$(count_state new)" "$(count_state update)" "$(count_state same)" "$(count_state skip)" \
    "$(count_state deleted)" "$(count_state orphan)" "$(count_state conflict)"
}

# Manifest lines after a successful install run.
manifest_lines_after_install() {
  local i
  for ((i = 0; i < ${#U_ID[@]}; i++)); do
    case "${U_STATE[$i]}" in
      new | update | same) echo "unit ${U_ID[$i]} ${U_HASH[$i]}" ;;
      deleted | orphan | skip)
        # Keep what we already owned, so a skip or a deletion is never undone later.
        manifest_hash "${U_ID[$i]}" > /dev/null 2>&1 &&
          echo "unit ${U_ID[$i]} $(manifest_hash "${U_ID[$i]}")"
        ;;
    esac
  done
  return 0
}

# --------------------------------------------------------------------------
# Writing.

# Write one unit to its target. $2: file to take agent pins from ("" for none).
apply_unit() {
  local i="$1" pins="$2" kind="${U_KIND[$1]}" src="${U_SRC[$1]}" t="${U_TGT[$1]}"
  local tmp="${t}.pcs-new.$$" old
  mkdir -p "$(dirname "$t")"
  rm -rf "$tmp"
  case "$kind" in
    dir)
      cp -R "$src" "$tmp"
      if [[ -n "${U_ORIGIN[$i]}" ]]; then
        printf 'unit skill:%s\ncommit %s\n' "${U_ORIGIN[$i]}" "$COMMIT" > "$tmp/.pcs-origin"
      fi
      ;;
    agent)
      if [[ -n "$pins" ]]; then merge_pins "$pins" "$src" > "$tmp"; else cp "$src" "$tmp"; fi
      ;;
    file) cp "$src" "$tmp" ;;
    library)
      cp -R "$src" "$tmp"
      printf '%s\n' "$LIBRARY_SHA" > "$tmp/$MARKER_NAME"
      ;;
  esac
  if [[ -e "$t" ]]; then
    old="${t}.pcs-old.$$"
    mv "$t" "$old"
    mv "$tmp" "$t"
    rm -rf "$old"
  else
    mv "$tmp" "$t"
  fi
}

# --------------------------------------------------------------------------
# Verbs.

cmd_install() {
  local i
  stage_units
  plan_units
  print_plan
  if [[ "$(count_state conflict)" != 0 ]]; then
    err "conflicts found: nothing was written."
    err "resolve each one: 'bash install.sh adopt <unit>' overwrites it (with a backup),"
    err "or add the unit id to ~/.claude/pcs.skip to keep yours."
    exit 3
  fi
  for ((i = 0; i < ${#U_ID[@]}; i++)); do
    case "${U_STATE[$i]}" in
      new) apply_unit "$i" "" ;;
      update) apply_unit "$i" "${U_TGT[$i]}" ;;
    esac
  done
  manifest_lines_after_install | write_manifest "$COMMIT"
  log "done: $(count_state new) installed, $(count_state update) updated, $(count_state same) unchanged"
}

cmd_plan() {
  stage_units
  plan_units
  print_plan
  if [[ "$(count_state conflict)" != 0 ]]; then exit 3; fi
}

cmd_adopt() {
  local i id rel pins backup="" ts targets=() refused=0
  if (($# == 0)); then usage; exit 2; fi
  if [[ "$1" == "--all" && $# -gt 1 ]]; then usage; exit 2; fi
  stage_units
  plan_units

  if [[ "$1" == "--all" ]]; then
    for ((i = 0; i < ${#U_ID[@]}; i++)); do
      if [[ "${U_STATE[$i]}" == conflict ]]; then targets+=("$i"); fi
    done
  else
    for id in "$@"; do
      if ! i="$(unit_index "$id")" || [[ "${U_KIND[$i]}" == none ]]; then
        err "unknown unit: $id (run 'bash install.sh plan' to list units)"
        exit 2
      fi
      targets+=("$i")
    done
  fi
  if ((${#targets[@]} == 0)); then
    log "nothing to adopt"
    return 0
  fi

  for i in "${targets[@]}"; do
    id="${U_ID[$i]}"
    if is_skipped "$id"; then
      err "refusing $id: it is listed in pcs.skip"; refused=1; continue
    fi
    if [[ -L "${U_TGT[$i]}" ]]; then
      err "refusing $id: ${U_TGT[$i]#"$HOME"/} is a symlink; remove or repoint it yourself"
      refused=1; continue
    fi
    if [[ "${U_KIND[$i]}" == library ]]; then
      library_breaks "${U_SRC[$i]}"
      if ((${#BREAKS[@]} > 0)); then
        err "refusing library: it would break ${#BREAKS[@]} symlinks:"
        for rel in "${BREAKS[@]}"; do err "  $rel"; done
        refused=1
      fi
    fi
  done
  if [[ "$refused" == 1 ]]; then
    err "nothing was written."
    exit 3
  fi

  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  backup="$STATE_DIR/backup/$ts"
  if [[ -e "$backup" ]]; then backup="$backup-$$"; fi

  local lines="$WORK/adopt-manifest"
  if [[ -f "$MANIFEST" ]]; then awk '$1 == "unit"' "$MANIFEST" > "$lines"; else : > "$lines"; fi
  for i in "${targets[@]}"; do
    id="${U_ID[$i]}"
    pins=""
    if [[ -e "${U_TGT[$i]}" ]]; then
      rel="${U_TGT[$i]#"$HOME"/}"
      mkdir -p "$(dirname "$backup/$rel")"
      cp -R "${U_TGT[$i]}" "$backup/$rel"
      pins="$backup/$rel"
      log "backed up ~/$rel"
    fi
    if [[ "${U_KIND[$i]}" != agent ]]; then pins=""; fi
    apply_unit "$i" "$pins"
    awk -v id="$id" '$2 != id' "$lines" > "$lines.tmp"
    mv "$lines.tmp" "$lines"
    echo "unit $id ${U_HASH[$i]}" >> "$lines"
    log "adopted $id"
  done
  local commit
  commit="$(manifest_commit)"
  write_manifest "${commit:-$COMMIT}" < "$lines"
  if [[ -d "$backup" ]]; then log "backup: $backup"; fi
}

# Classify one .pcs-origin file against this checkout.
check_origin() {
  local f="$1" name sha status
  name="$(awk '$1 == "unit" { sub(/^skill:/, "", $2); print $2; exit }' "$f")"
  sha="$(awk '$1 == "commit" { print $2; exit }' "$f")"
  # The file is untrusted input: accept only a plain name and a hex sha.
  if ! [[ "$name" =~ ^[A-Za-z0-9._-]+$ && "$name" != . && "$name" != .. && "$sha" =~ ^[0-9a-f]{7,40}$ ]]; then
    status=unknown-base
  elif [[ "$COMMIT" == unknown ]] || ! git -C "$REPO_DIR" cat-file -e "${sha}^{commit}" 2>/dev/null; then
    status=unknown-base
  else
    local rc=0
    git -C "$REPO_DIR" diff --quiet "$sha" HEAD -- "skills/$name" || rc=$?
    case "$rc" in
      0) status=current ;;
      1) status=behind ;;
      *) status=unknown-base ;;
    esac
  fi
  printf '%-13s %s (skill:%s @ %s)\n' "$status" "$f" "$name" "${sha:0:7}"
  [[ "$status" == current ]]
}

# Classify every pcs:block marker in one markdown file against blocks.lock.
check_blocks() {
  local f="$1" line id ver want status ok=0
  while IFS= read -r line; do
    id="$(printf '%s\n' "$line" | awk '{ print $3 }')"
    ver="$(printf '%s\n' "$line" | awk '{ print $4 }')"
    want=""
    if [[ -f "$REPO_DIR/blocks.lock" ]]; then
      want="$(awk -v id="$id" '$1 == id { print $2; exit }' "$REPO_DIR/blocks.lock")"
    fi
    if [[ -z "$want" ]]; then
      status=unknown-block
    elif [[ "$want" == "$ver" ]]; then
      status=current
    else
      status=behind
    fi
    printf '%-13s %s (block %s %s, latest %s)\n' "$status" "$f" "$id" "$ver" "${want:-none}"
    if [[ "$status" != current ]]; then ok=1; fi
  done < <(grep -oE '<!-- pcs:block [A-Za-z0-9._-]+ v[0-9]+ -->' "$f" || true)
  return "$ok"
}

cmd_check() {
  local dir f drift=0 found=0
  if (($# == 0)); then
    stage_units
    plan_units
    printf 'installed commit: %s\n' "$(manifest_commit | grep . || echo none)"
    printf 'repo HEAD:        %s\n' "$COMMIT"
    print_plan
    if [[ "$(count_state new)" != 0 || "$(count_state update)" != 0 ||
      "$(count_state conflict)" != 0 ]]; then
      exit 1
    fi
    return 0
  fi
  for dir in "$@"; do
    if [[ ! -d "$dir" ]]; then err "not a directory: $dir"; exit 2; fi
    while IFS= read -r f; do
      found=1
      check_origin "$f" || drift=1
    done < <(find "$dir" \( -name .git -o -name node_modules \) -prune -o -type f -name .pcs-origin -print)
    while IFS= read -r f; do
      if grep -qE '<!-- pcs:block [A-Za-z0-9._-]+ v[0-9]+ -->' "$f"; then
        found=1
        check_blocks "$f" || drift=1
      fi
    done < <(find "$dir" \( -name .git -o -name node_modules \) -prune -o -type f -name '*.md' -print)
  done
  if [[ "$found" == 0 ]]; then log "no stamped skills or pasted blocks found"; fi
  exit "$drift"
}

COMMIT="$(repo_commit)"

if (($# == 0)); then
  cmd_install
  exit 0
fi
verb="$1"
shift
case "$verb" in
  plan) if (($# > 0)); then usage; exit 2; fi; cmd_plan ;;
  adopt) cmd_adopt "$@" ;;
  check) cmd_check "$@" ;;
  *) usage; exit 2 ;;
esac
