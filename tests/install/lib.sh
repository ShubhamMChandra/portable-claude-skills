# shellcheck shell=bash
# Helpers for tests/install/run.sh. Sourced, not executed.

# The invoking account's real home, from the account database (not from $HOME,
# which a caller may already have changed). Printed as a physical path.
pcs_real_home() {
  local u h
  u="$(id -un)"
  case "$u" in
    '' | *[!A-Za-z0-9._-]*) return 1 ;;
  esac
  h="$(eval "printf '%s' ~$u")"
  (cd "$h" 2> /dev/null && pwd -P) || printf '%s\n' "$h"
}

# Succeed only when $1 is an existing directory strictly under $2 (the temp root
# this harness created) and is not the real home $3.
pcs_guard() {
  local h="$1" root="$2" real="$3" hp
  [[ -n "$h" && -n "$root" && -n "$real" && -d "$h" ]] || return 1
  hp="$(cd "$h" && pwd -P)" || return 1
  [[ "$hp" != "$real" ]] || return 1
  case "$hp" in
    "$root"/*) return 0 ;;
  esac
  return 1
}

# Print the text strictly between the opening marker of block $2 and the next
# closing marker, in file $1.
block_body() {
  awk -v id="$2" '
    index($0, "<!-- pcs:block " id " ") == 1 { inb = 1; next }
    inb && $0 == "<!-- /pcs:block -->" { exit }
    inb { print }' "$1"
}

# Print the version on the opening marker of block $2 in file $1.
block_version() {
  awk -v id="$2" 'index($0, "<!-- pcs:block " id " ") == 1 { print $4; exit }' "$1"
}

# Describe a tree without following symlinks: type, path, content hash or link target.
snapshot() {
  (
    cd "$1" || exit 1
    find . -print | LC_ALL=C sort | while IFS= read -r p; do
      if [[ -L "$p" ]]; then
        printf 'L %s -> %s\n' "$p" "$(readlink "$p")"
      elif [[ -d "$p" ]]; then
        printf 'D %s\n' "$p"
      else
        printf 'F %s %s\n' "$p" "$(git hash-object --no-filters -- "$p")"
      fi
    done
  )
}

# Print a markdown file without its frontmatter.
body_of() {
  awk 'NR == 1 && $0 == "---" { fm = 1; next }
       fm == 1 && $0 == "---" { fm = 2; next }
       fm == 1 { next }
       { print }' "$1"
}
