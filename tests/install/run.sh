#!/bin/bash
# Temp-HOME test suite for install.sh. No network: the two third-party repos
# are replaced by local fixture repos through the PCS_* overrides.
#
#   /bin/bash tests/install/run.sh
#
# Every install.sh execution goes through run_pcs, which refuses any HOME that
# is the real home or is not under the temp root this script created.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO="$(cd "$HERE/../.." && pwd -P)"
INSTALL="$REPO/install.sh"
# shellcheck source=tests/install/lib.sh
. "$HERE/lib.sh"

REAL_HOME="$(pcs_real_home)" || { echo "abort: cannot determine the real home" >&2; exit 97; }
ROOT="$(mktemp -d "${TMPDIR:-/tmp}/pcs-test.XXXXXX")" || exit 97
ROOT="$(cd "$ROOT" && pwd -P)"
cleanup() { rm -rf "$ROOT"; }
trap cleanup EXIT

# From here on nothing may see the real home, not even git.
mkdir -p "$ROOT/home"
export HOME="$ROOT/home"
if ! pcs_guard "$HOME" "$ROOT" "$REAL_HOME"; then
  echo "abort: HOME ($HOME) is the real home or not under $ROOT" >&2
  exit 97
fi
unset PCS_SKIP_LIBRARY PCS_PRINT_LISTS
export GIT_CONFIG_NOSYSTEM=1

PASS=0
FAIL=0
N=0
OUT="$ROOT/out.txt"

ok() { PASS=$((PASS + 1)); printf 'PASS %s\n' "$*"; }
bad() {
  FAIL=$((FAIL + 1)); printf 'FAIL %s\n' "$*"
  if [[ -f "$OUT" ]]; then
    { grep -E '^(conflict|update|deleted|orphan) ' "$OUT"; tail -n 4 "$OUT"; } | sed 's/^/     | /' | tail -n 15
  fi
}
check() { # label, then a command
  local label="$1"; shift
  if "$@"; then ok "$label"; else bad "$label"; fi
}
scenario() { N=$((N + 1)); printf '\n== %d. %s\n' "$N" "$*"; }

g() { git -c user.name=pcs-test -c user.email=pcs-test -c commit.gpgsign=false "$@"; }

# Run an install.sh copy with a guarded HOME. Output goes to $OUT; returns its exit code.
run_pcs() {
  local script="$1" h="$2"
  shift 2
  if ! pcs_guard "$h" "$ROOT" "$REAL_HOME"; then
    echo "refusing to run install.sh with HOME=$h" > "$OUT"
    return 99
  fi
  (export HOME="$h"; cd "$h" && /bin/bash "$script" "$@") > "$OUT" 2>&1
}
pcs() { run_pcs "$INSTALL" "$@"; }

first_backup() {
  local d
  for d in "$1"/.claude/.pcs/backup/*/; do
    if [[ -d "$d" ]]; then echo "$d"; return 0; fi
  done
  return 1
}
new_home() { local h="$ROOT/$1"; rm -rf "$h"; mkdir -p "$h"; echo "$h"; }
has() { grep -qE -- "$1" "$OUT"; }
rc_is() { [[ "$1" == "$2" ]]; }
same_text() { [[ "$1" == "$2" ]]; }

# A plan right after a successful write must have nothing left to do.
clean_plan() {
  local script="${2:-$INSTALL}"
  run_pcs "$script" "$1" plan && has '^summary: 0 new, 0 update, .* 0 conflict$'
}

# ---------------------------------------------------------------------------
# Fixture repos.

build_fixtures() {
  local kind p fx="$ROOT/fx"
  mkdir -p "$fx/matt" "$fx/library/commands"
  echo "MIT fixture licence (matt)" > "$fx/matt/LICENSE"
  echo "MIT fixture licence (library)" > "$fx/library/LICENSE"
  echo "not a shipped team" > "$fx/library/README.md"
  while read -r kind p; do
    case "$kind" in
      matt)
        mkdir -p "$fx/matt/skills/$p"
        printf -- '---\nname: %s\n---\nfixture skill %s\n' "$(basename "$p")" "$p" > "$fx/matt/skills/$p/SKILL.md"
        ;;
      team)
        mkdir -p "$fx/library/$p/skills/example"
        printf 'fixture %s\n' "$p" > "$fx/library/$p/skills/example/SKILL.md"
        ;;
      command)
        printf 'Read product-team/skills/example/SKILL.md for %s.\n' "$p" > "$fx/library/commands/$p.md"
        ;;
    esac
  done < <(PCS_PRINT_LISTS=1 /bin/bash "$INSTALL")
  # The new library layout keeps role skills under skills/.
  mkdir -p "$fx/library/c-level-advisor/skills/ceo-advisor"
  echo "fixture ceo" > "$fx/library/c-level-advisor/skills/ceo-advisor/SKILL.md"
  mkdir -p "$fx/matt/unrelated" && echo x > "$fx/matt/unrelated/x"
  for p in matt library; do
    g -C "$fx/$p" init -q
    g -C "$fx/$p" add -A
    g -C "$fx/$p" commit -qm fixture
    git -C "$fx/$p" config uploadpack.allowAnySHA1InWant true
    git -C "$fx/$p" config uploadpack.allowFilter true
  done
  PCS_MATT_REPO="file://$fx/matt"
  PCS_MATT_SHA="$(git -C "$fx/matt" rev-parse HEAD)"
  PCS_LIBRARY_REPO="file://$fx/library"
  PCS_LIBRARY_SHA="$(git -C "$fx/library" rev-parse HEAD)"
  export PCS_MATT_REPO PCS_MATT_SHA PCS_LIBRARY_REPO PCS_LIBRARY_SHA
}

# Copy the working tree (not the index: new files may be uncommitted) without .git.
copy_repo() {
  local dest="$1" item
  mkdir -p "$dest"
  for item in "$REPO"/* "$REPO"/.[!.]*; do
    [[ -e "$item" ]] || continue
    case "$(basename "$item")" in .git | .claude) continue ;; esac
    cp -R "$item" "$dest/"
  done
}

REPO_SKILLS=()
for d in "$REPO"/skills/*/; do REPO_SKILLS+=("$(basename "$d")"); done
REPO_AGENTS=()
for f in "$REPO"/agents/*.md; do REPO_AGENTS+=("$(basename "$f" .md)"); done

build_fixtures
MATT_COUNT="$(PCS_PRINT_LISTS=1 /bin/bash "$INSTALL" | grep -c '^matt ')"
CMD_COUNT="$(PCS_PRINT_LISTS=1 /bin/bash "$INSTALL" | grep -c '^command ')"
UNIT_COUNT=$((${#REPO_SKILLS[@]} + ${#REPO_AGENTS[@]} + MATT_COUNT + 1 + CMD_COUNT))
HEAD_SHA="$(git -C "$REPO" rev-parse HEAD 2> /dev/null || echo unknown)"

# The seeded personal layer of scenarios 2, 3 and 8.
seed_personal() {
  local h="$1"
  mkdir -p "$h/.claude/agents" "$h/.claude/skills/coordinate" "$h/.claude-skills/c-level-advisor/ceo-advisor"
  printf -- '---\nname: architect\ndescription: mine\nmodel: fable\neffort: high\n---\n\nAn older architect body.\n' \
    > "$h/.claude/agents/architect.md"
  printf -- '---\nname: architect-reviewer\nmodel: fable\n---\n\nLocal only.\n' > "$h/.claude/agents/architect-reviewer.md"
  printf 'old coordinate\n' > "$h/.claude/skills/coordinate/SKILL.md"
  printf 'old notes\n' > "$h/.claude/skills/coordinate/NOTES.md"
  printf 'old-layout ceo\n' > "$h/.claude-skills/c-level-advisor/ceo-advisor/SKILL.md"
  ln -s "$h/.claude-skills/c-level-advisor/ceo-advisor" "$h/.claude/skills/ceo-advisor"
}

# ---------------------------------------------------------------------------
scenario "fresh HOME installs everything; a second run changes nothing"
h="$(new_home t1)"
pcs "$h"; rc=$?
check "1a exit 0" rc_is "$rc" 0
missing=""
for s in "${REPO_SKILLS[@]}"; do
  [[ -f "$h/.claude/skills/$s/SKILL.md" && -f "$h/.claude/skills/$s/.pcs-origin" ]] || missing="$missing skill:$s"
done
for a in "${REPO_AGENTS[@]}"; do [[ -f "$h/.claude/agents/$a.md" ]] || missing="$missing agent:$a"; done
check "1b every repo skill (with .pcs-origin) and agent present${missing:+ (missing:$missing)}" same_text "$missing" ""
check "1c manifest starts with the repo commit" same_text "$(head -n 1 "$h/.claude/.pcs/manifest")" "commit $HEAD_SHA"
check "1d manifest has one line per unit ($UNIT_COUNT)" same_text "$(grep -c '^unit ' "$h/.claude/.pcs/manifest")" "$UNIT_COUNT"
check "1e .pcs-origin only in this repo's skills" same_text \
  "$(find "$h/.claude/skills" -name .pcs-origin | wc -l | tr -d ' ')" "${#REPO_SKILLS[@]}"
check "1f .pcs-origin names unit and commit" same_text "$(cat "$h/.claude/skills/teach-me/.pcs-origin")" "unit skill:teach-me
commit $HEAD_SHA"
check "1g library marker and commands present" test -f "$h/.claude-skills/.installed-by-portable-claude-skills" -a -f "$h/.claude/commands/prd.md"
check "1h command paths anchored at ~/.claude-skills" grep -q '[~]/.claude-skills/product-team/skills/example' "$h/.claude/commands/prd.md"
before="$(snapshot "$h")"
pcs "$h"; rc=$?
check "1i second run exits 0" rc_is "$rc" 0
check "1j second run leaves a byte-identical tree" same_text "$(snapshot "$h")" "$before"
check "1k plan after install is clean" clean_plan "$h"

# ---------------------------------------------------------------------------
scenario "seeded personal layer: conflicts, nothing written"
h="$(new_home t2)"
seed_personal "$h"
before="$(snapshot "$h")"
pcs "$h"; rc=$?
check "2a install exits 3" rc_is "$rc" 3
check "2b tree byte-identical" same_text "$(snapshot "$h")" "$before"
check "2c conflict agent:architect" has '^conflict +agent:architect +not installed by this installer'
check "2d conflict skill:coordinate" has '^conflict +skill:coordinate +not installed by this installer'
check "2e conflict library" has '^conflict +library +not installed by this installer'
check "2f library conflict names the symlink" has 'link +\.claude/skills/ceo-advisor -> '
check "2g local-only agent is not a unit" bash -c "! grep -q 'architect-reviewer' '$OUT'"
install_out="$(grep -E '^(conflict|new|same|update|skip|deleted|orphan) ' "$OUT")"
pcs "$h" plan; rc=$?
check "2h plan exits 3" rc_is "$rc" 3
check "2i plan gives the same verdicts" same_text "$(grep -E '^(conflict|new|same|update|skip|deleted|orphan) ' "$OUT")" "$install_out"
check "2j plan wrote nothing" same_text "$(snapshot "$h")" "$before"

# ---------------------------------------------------------------------------
scenario "skip list plus adopt resolves the seeded conflicts"
h="$(new_home t3)"
seed_personal "$h"
printf '# mine\nagent:compliance\n\nagent:visionary-architect   # keep mine\nlibrary\n' > "$h/.claude/pcs.skip"
reviewer_before="$(git hash-object "$h/.claude/agents/architect-reviewer.md")"
lib_before="$(snapshot "$h/.claude-skills")"
pcs "$h" adopt agent:architect skill:coordinate; rc=$?
check "3a adopt exits 0" rc_is "$rc" 0
check "3b architect body equals the repo body" same_text "$(body_of "$h/.claude/agents/architect.md")" "$(body_of "$REPO/agents/architect.md")"
check "3c model: fable kept" grep -qx 'model: fable' "$h/.claude/agents/architect.md"
check "3d effort: high kept" grep -qx 'effort: high' "$h/.claude/agents/architect.md"
check "3e repo model pin not written" bash -c "! grep -qx 'model: opus' '$h/.claude/agents/architect.md'"
check "3f backup path printed" has 'backup: .*/\.claude/\.pcs/backup/'
bdir="$(first_backup "$h")"
check "3g old architect in backup" grep -q 'An older architect body' "${bdir}.claude/agents/architect.md"
check "3h old coordinate in backup" test -f "${bdir}.claude/skills/coordinate/NOTES.md"
check "3i coordinate replaced by the repo version" same_text "$(cat "$h/.claude/skills/coordinate/SKILL.md")" "$(cat "$REPO/skills/coordinate/SKILL.md")"
check "3j architect-reviewer untouched" same_text "$(git hash-object "$h/.claude/agents/architect-reviewer.md")" "$reviewer_before"
check "3k symlink untouched" same_text "$(readlink "$h/.claude/skills/ceo-advisor")" "$h/.claude-skills/c-level-advisor/ceo-advisor"
pcs "$h"; rc=$?
check "3l next install exits 0" rc_is "$rc" 0
check "3m compliance.md still absent" test ! -e "$h/.claude/agents/compliance.md"
check "3n ~/.claude-skills unchanged" same_text "$(snapshot "$h/.claude-skills")" "$lib_before"
check "3o skip shown in plan" has '^skip +library +listed in pcs.skip'
check "3p plan after install is clean" clean_plan "$h"

# ---------------------------------------------------------------------------
scenario "owned then deleted by the user stays deleted; orphans are left alone"
h="$(new_home t4)"
pcs "$h" > /dev/null
rm "$h/.claude/agents/developer.md"
rm -rf "$h/.claude/skills/teach-me" "$h/.claude/commands/okr.md"
echo "unit skill:retired-skill 0123456789abcdef0123456789abcdef01234567" >> "$h/.claude/.pcs/manifest"
pcs "$h"; rc=$?
check "4a install exits 0" rc_is "$rc" 0
check "4b agent stays deleted" test ! -e "$h/.claude/agents/developer.md"
check "4c skill stays deleted" test ! -e "$h/.claude/skills/teach-me"
check "4d command stays deleted" test ! -e "$h/.claude/commands/okr.md"
check "4e reported as deleted" has '^deleted +agent:developer '
check "4f orphan reported" has '^orphan +skill:retired-skill '
check "4g ownership of deleted and orphan units kept" bash -c "grep -q '^unit agent:developer ' '$h/.claude/.pcs/manifest' && grep -q '^unit skill:retired-skill ' '$h/.claude/.pcs/manifest'"
pcs "$h"; rc=$?
check "4h third run still exits 0 and does not restore" bash -c "[ $rc = 0 ] && [ ! -e '$h/.claude/agents/developer.md' ]"

# ---------------------------------------------------------------------------
scenario "owned then edited: conflict, then adopt"
h="$(new_home t5)"
pcs "$h" > /dev/null
echo "my local note" >> "$h/.claude/agents/qa-engineer.md"
before="$(snapshot "$h")"
pcs "$h"; rc=$?
check "5a install exits 3" rc_is "$rc" 3
check "5b reason is edited locally" has '^conflict +agent:qa-engineer +edited locally'
check "5c nothing written" same_text "$(snapshot "$h")" "$before"
pcs "$h" adopt agent:qa-engineer; rc=$?
check "5d adopt exits 0" rc_is "$rc" 0
check "5e file equals the repo file" same_text "$(cat "$h/.claude/agents/qa-engineer.md")" "$(cat "$REPO/agents/qa-engineer.md")"
bdir="$(first_backup "$h")"
check "5f edited version in backup" grep -q 'my local note' "${bdir}.claude/agents/qa-engineer.md"
check "5g plan after adopt is clean" clean_plan "$h"

# ---------------------------------------------------------------------------
scenario "pin edits are not modifications"
h="$(new_home t6)"
pcs "$h" > /dev/null
a="$h/.claude/agents/architect.md"
sed -e 's/^model: .*/model: haiku/' "$a" > "$a.tmp" && mv "$a.tmp" "$a"
awk 'NR == 1 { print; print "effort: low"; next } { print }' "$a" > "$a.tmp" && mv "$a.tmp" "$a"
copy="$ROOT/repo-copy6"
copy_repo "$copy"
printf '\nA new paragraph from upstream.\n' >> "$copy/agents/architect.md"
run_pcs "$copy/install.sh" "$h"; rc=$?
check "6a install exits 0" rc_is "$rc" 0
check "6b reported as update" has '^update +agent:architect '
check "6c new body written" same_text "$(body_of "$a")" "$(body_of "$copy/agents/architect.md")"
check "6d model: haiku kept" grep -qx 'model: haiku' "$a"
check "6e effort: low kept" grep -qx 'effort: low' "$a"
check "6f plan from the copy is clean" clean_plan "$h" "$copy/install.sh"

# ---------------------------------------------------------------------------
scenario "an unowned file identical to the incoming one is same"
h="$(new_home t7)"
mkdir -p "$h/.claude/agents" "$h/.claude/skills"
cp "$REPO/agents/developer.md" "$h/.claude/agents/developer.md"
cp -R "$REPO/skills/teach-me" "$h/.claude/skills/teach-me"
pcs "$h" plan; rc=$?
check "7a plan exits 0" rc_is "$rc" 0
check "7b agent:developer is same" has '^same +agent:developer '
check "7c skill:teach-me is same" has '^same +skill:teach-me '
pcs "$h"; rc=$?
check "7d install exits 0" rc_is "$rc" 0
check "7e now owned" grep -q '^unit agent:developer ' "$h/.claude/.pcs/manifest"

# ---------------------------------------------------------------------------
scenario "library changes that would break symlinks are refused"
h="$(new_home t8)"
seed_personal "$h"
before="$(snapshot "$h")"
pcs "$h" adopt library; rc=$?
check "8a adopt library exits 3" rc_is "$rc" 3
check "8b the link is named" has '\.claude/skills/ceo-advisor -> .*c-level-advisor/ceo-advisor'
check "8c nothing written" same_text "$(snapshot "$h")" "$before"
echo "0000000000000000000000000000000000000000" > "$h/.claude-skills/.installed-by-portable-claude-skills"
rm -rf "$h/.claude/agents/architect.md" "$h/.claude/skills/coordinate"
before="$(snapshot "$h")"
pcs "$h"; rc=$?
check "8d update over a breaking link exits 3" rc_is "$rc" 3
check "8e reason names the count" has '^conflict +library +would break 1 symlinks'
check "8f nothing written" same_text "$(snapshot "$h")" "$before"
rm "$h/.claude/skills/ceo-advisor"
ln -s "../../.claude-skills/c-level-advisor/skills/ceo-advisor" "$h/.claude/skills/ceo-advisor"
pcs "$h"; rc=$?
check "8g a relative link that survives allows the update" rc_is "$rc" 0
check "8h library replaced at the pinned sha" same_text "$(cat "$h/.claude-skills/.installed-by-portable-claude-skills")" "$PCS_LIBRARY_SHA"

# ---------------------------------------------------------------------------
scenario "check DIR reports drift of stamped skills and pasted blocks"
r="$ROOT/repo-copy9"
copy_repo "$r"
g -C "$r" init -q
g -C "$r" add -A
g -C "$r" commit -qm one
c1="$(git -C "$r" rev-parse HEAD)"
echo "changed upstream" >> "$r/skills/teach-me/SKILL.md"
g -C "$r" commit -qam two
c2="$(git -C "$r" rev-parse HEAD)"
p="$ROOT/project9"
mkdir -p "$p/old/teach-me" "$p/new/teach-me" "$p/coord/coordinate" "$p/bogus/x" "$p/node_modules/m/teach-me"
printf 'unit skill:teach-me\ncommit %s\n' "$c1" > "$p/old/teach-me/.pcs-origin"
printf 'unit skill:teach-me\ncommit %s\n' "$c2" > "$p/new/teach-me/.pcs-origin"
printf 'unit skill:coordinate\ncommit %s\n' "$c1" > "$p/coord/coordinate/.pcs-origin"
printf 'unit skill:../etc\ncommit nothex\n' > "$p/bogus/x/.pcs-origin"
printf 'unit skill:teach-me\ncommit %s\n' "$c1" > "$p/node_modules/m/teach-me/.pcs-origin"
printf '# Project\n<!-- pcs:block xo-sessions v0 -->\nold text\n<!-- /pcs:block -->\n<!-- pcs:block nope v1 -->\nx\n<!-- /pcs:block -->\n' > "$p/CLAUDE.md"
h="$(new_home t9)"
run_pcs "$r/install.sh" "$h" check "$p"; rc=$?
check "9a check exits 1 on drift" rc_is "$rc" 1
check "9b older differing commit is behind" has "^behind +$p/old/teach-me/.pcs-origin"
check "9c current commit is current" has "^current +$p/new/teach-me/.pcs-origin"
check "9d unchanged skill at an older commit is current" has "^current +$p/coord/coordinate/.pcs-origin"
check "9e untrusted origin is unknown-base" has "^unknown-base +$p/bogus/x/.pcs-origin"
check "9f node_modules skipped" bash -c "! grep -q node_modules '$OUT'"
check "9g old block version is behind" has "^behind +$p/CLAUDE.md \\(block xo-sessions v0, latest v1\\)"
check "9h unknown block id" has "^unknown-block +$p/CLAUDE.md \\(block nope"
check "9i check wrote nothing into HOME" same_text "$(ls -A "$h")" ""
p2="$ROOT/project9b"
mkdir -p "$p2/s/teach-me"
printf 'unit skill:teach-me\ncommit %s\n' "$c2" > "$p2/s/teach-me/.pcs-origin"
cp "$REPO/skills/setup-multiagent/templates/CLAUDE-multi-session.md" "$p2/CLAUDE.md"
run_pcs "$r/install.sh" "$h" check "$p2"; rc=$?
check "9j all current exits 0" rc_is "$rc" 0
check "9k pasted block is current" has "^current +$p2/CLAUDE.md \\(block multi-session v1"
p3="$ROOT/project9c"
mkdir -p "$p3/s/teach-me"
printf 'unit skill:teach-me\ncommit %s\n' "$c1" > "$p3/s/teach-me/.pcs-origin"
nogit="$ROOT/repo-copy9-nogit"
copy_repo "$nogit"
run_pcs "$nogit/install.sh" "$h" check "$p3"; rc=$?
check "9l outside a git checkout the base is unknown" bash -c "[ $rc = 1 ] && grep -q '^unknown-base ' '$OUT'"

# ---------------------------------------------------------------------------
scenario "blocks.lock matches the source files"
lock_ok=1
while read -r id ver hash path; do
  [[ -n "$id" ]] || continue
  fver="$(block_version "$REPO/$path" "$id")"
  fhash="$(block_body "$REPO/$path" "$id" | git hash-object --no-filters --stdin)"
  if [[ "$fver" != "$ver" ]]; then
    lock_ok=0
    echo "     block $id: marker says $fver but blocks.lock says $ver; make them agree"
  elif [[ "$fhash" != "$hash" ]]; then
    lock_ok=0
    echo "     block $id in $path changed but its version did not:"
    echo "     bump the version in the marker and in blocks.lock, and set the hash to $fhash"
  fi
done < "$REPO/blocks.lock"
check "10a every block hash and version matches" rc_is "$lock_ok" 1
check "10b both blocks are listed" same_text "$(awk '{ print $1 }' "$REPO/blocks.lock" | sort | tr '\n' ' ')" "multi-session xo-sessions "

# ---------------------------------------------------------------------------
scenario "PCS_SKIP_LIBRARY=1 installs no library and no commands"
h="$(new_home t11)"
PCS_SKIP_LIBRARY=1 pcs "$h"; rc=$?
check "11a exit 0" rc_is "$rc" 0
check "11b no ~/.claude-skills" test ! -e "$h/.claude-skills"
check "11c no commands" bash -c "[ ! -d '$h/.claude/commands' ] || [ -z \"\$(ls -A '$h/.claude/commands')\" ]"
check "11d no library or command units owned" bash -c "! grep -qE '^unit (library|command:)' '$h/.claude/.pcs/manifest'"
h="$(new_home t11b)"
pcs "$h" > /dev/null
PCS_SKIP_LIBRARY=1 pcs "$h"; rc=$?
check "11e skipping after a full install exits 0" rc_is "$rc" 0
check "11f library ownership is kept" grep -q '^unit library ' "$h/.claude/.pcs/manifest"
check "11g command ownership is kept" grep -q '^unit command:prd ' "$h/.claude/.pcs/manifest"

# ---------------------------------------------------------------------------
scenario "usage errors"
h="$(new_home t12)"
pcs "$h" frobnicate; rc=$?
check "12a unknown verb exits 2" rc_is "$rc" 2
pcs "$h" plan extra; rc=$?
check "12b plan with arguments exits 2" rc_is "$rc" 2
pcs "$h" adopt skill:no-such-skill; rc=$?
check "12c adopt of an unknown unit exits 2" rc_is "$rc" 2
check "12d usage errors wrote nothing" same_text "$(ls -A "$h")" ""

# ---------------------------------------------------------------------------
scenario "the harness refuses unsafe HOMEs"
pcs "$REAL_HOME" plan; rc=$?
check "13a real home refused before install.sh runs" rc_is "$rc" 99
check "13b refusal message" has '^refusing to run install.sh'
outside="$(mktemp -d)"
pcs "$outside" plan; rc=$?
rmdir "$outside"
check "13c a temp dir this harness did not create is refused" rc_is "$rc" 99
check "13d guard rejects the real home" bash -c "! (. '$HERE/lib.sh'; pcs_guard '$REAL_HOME' '$ROOT' '$REAL_HOME')"

# ---------------------------------------------------------------------------
scenario "a failed fetch writes nothing"
h="$(new_home t14)"
PCS_LIBRARY_SHA=1111111111111111111111111111111111111111 pcs "$h"; rc=$?
check "14a exits non-zero" bash -c "[ $rc != 0 ]"
check "14b HOME still empty" same_text "$(ls -A "$h")" ""

# ---------------------------------------------------------------------------
scenario "symlinked targets are never followed or replaced"
h="$(new_home t15)"
mkdir -p "$h/.claude/skills" "$h/.claude/agents" "$h/elsewhere/teach-me"
echo "mine" > "$h/elsewhere/teach-me/SKILL.md"
ln -s "$h/elsewhere/teach-me" "$h/.claude/skills/teach-me"
ln -s "$h/nowhere.md" "$h/.claude/agents/developer.md"
before="$(snapshot "$h")"
pcs "$h"; rc=$?
check "15a install exits 3" rc_is "$rc" 3
check "15b live link is a symlink conflict" has '^conflict +skill:teach-me +symlink$'
check "15c dangling link is a symlink conflict" has '^conflict +agent:developer +symlink$'
pcs "$h" adopt skill:teach-me; rc=$?
check "15d adopt of a symlinked unit exits 3" rc_is "$rc" 3
pcs "$h" adopt --all; rc=$?
check "15e adopt --all with a symlink conflict exits 3" rc_is "$rc" 3
check "15f links and tree unchanged" same_text "$(snapshot "$h")" "$before"

# ---------------------------------------------------------------------------
scenario "adopt --all adopts every conflict that is not skip-listed"
h="$(new_home t16)"
seed_personal "$h"
printf 'library\n' > "$h/.claude/pcs.skip"
pcs "$h" adopt --all; rc=$?
check "16a adopt --all exits 0" rc_is "$rc" 0
check "16b both conflicts adopted" bash -c "grep -q '^\[portable-claude-skills\] adopted agent:architect' '$OUT' && grep -q 'adopted skill:coordinate' '$OUT'"
check "16c backup written" test -f "$(first_backup "$h").claude/agents/architect.md"
check "16d library untouched" test ! -e "$h/.claude-skills/.installed-by-portable-claude-skills"
pcs "$h"; rc=$?
check "16e next install exits 0" rc_is "$rc" 0
check "16f plan after install is clean" clean_plan "$h"

# ---------------------------------------------------------------------------
scenario "adopt refuses a skip-listed unit"
h="$(new_home t17)"
seed_personal "$h"
printf 'agent:architect\n' > "$h/.claude/pcs.skip"
before="$(snapshot "$h")"
pcs "$h" adopt agent:architect; rc=$?
check "17a exits 3" rc_is "$rc" 3
check "17b says why" has 'refusing agent:architect: it is listed in pcs.skip'
check "17c nothing written" same_text "$(snapshot "$h")" "$before"

# ---------------------------------------------------------------------------
scenario "check with no DIR"
h="$(new_home t18)"
pcs "$h" check; rc=$?
check "18a empty HOME: exits 1" rc_is "$rc" 1
check "18b empty HOME: nothing written" same_text "$(ls -A "$h")" ""
pcs "$h" > /dev/null
pcs "$h" check; rc=$?
check "18c after install: exits 0" rc_is "$rc" 0
check "18d prints the installed commit" has "^installed commit: $HEAD_SHA$"
check "18e prints the repo HEAD" has "^repo HEAD: +$HEAD_SHA$"

# ---------------------------------------------------------------------------
scenario "HOME that is itself a git repo with CRLF attributes"
h="$(new_home t19)"
g -C "$h" init -q
git -C "$h" config core.autocrlf true
printf '* text eol=crlf\n' > "$h/.gitattributes"
pcs "$h"; rc=$?
check "19a install exits 0" rc_is "$rc" 0
before="$(snapshot "$h")"
pcs "$h"; rc=$?
check "19b second run exits 0" rc_is "$rc" 0
check "19c second run byte-identical" same_text "$(snapshot "$h")" "$before"
check "19d plan is clean" clean_plan "$h"

# ---------------------------------------------------------------------------
scenario "a Finder .DS_Store inside an installed skill is not a local edit"
h="$(new_home t20)"
pcs "$h" > /dev/null
printf 'finder metadata\n' > "$h/.claude/skills/teach-me/.DS_Store"
pcs "$h"; rc=$?
check "20a install exits 0" rc_is "$rc" 0
check "20b skill reported as same, not conflict" has '^same +skill:teach-me '
check "20c the .DS_Store file is left alone" test -f "$h/.claude/skills/teach-me/.DS_Store"

printf '\n%d passed, %d failed\n' "$PASS" "$FAIL"
[[ "$FAIL" == 0 ]]
