#!/bin/bash
# Scan tracked files for things a public repo must not carry: absolute home
# paths, email addresses, and secret-looking file names.
#
#   bash tests/leak-scan.sh                  scan; exit 1 on any finding
#   bash tests/leak-scan.sh --words FILE     also deny each word in FILE
#                                            (one per line, case-insensitive;
#                                            keep that file private, never commit it)
#
# Paths listed in tests/leak-scan.allow (shell globs, one per line) are skipped
# for content checks. Each entry there says why.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
ALLOW="$REPO/tests/leak-scan.allow"
WORDS=""

while (($# > 0)); do
  case "$1" in
    --words)
      [[ $# -ge 2 && -f "$2" ]] || { echo "usage: leak-scan.sh [--words FILE]" >&2; exit 2; }
      WORDS="$2"; shift 2 ;;
    *) echo "usage: leak-scan.sh [--words FILE]" >&2; exit 2 ;;
  esac
done

# Generic placeholders that documentation may use in example paths.
# shellcheck disable=SC2016  # literal $USER placeholders, not expansions
PLACEHOLDER='(alice|bob|you|your-?name|user|username|name|me|example|runner|USER|<[^>]*>|\$USER|\$\{USER\})'
HOME_RE='/(Users|home)/[^/[:space:]"'"'"'`)]+/'
EMAIL_RE='[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}'
# git@host is an SSH remote, not a person; example domains are placeholders.
EMAIL_OK='^(git@|[^@]+@(example\.(com|org|net)|users\.noreply\.github\.com)$|noreply@)'

allowed() {
  local f="$1" pat
  [[ -f "$ALLOW" ]] || return 1
  while IFS= read -r pat; do
    pat="${pat%%#*}"
    pat="$(printf '%s' "$pat" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
    [[ -n "$pat" ]] || continue
    # shellcheck disable=SC2254
    case "$f" in $pat) return 0 ;; esac
  done < "$ALLOW"
  return 1
}

findings=0
report() { findings=$((findings + 1)); printf '%s\n' "$*"; }

files=()
while IFS= read -r f; do files+=("$f"); done < <(git -C "$REPO" ls-files)

for f in "${files[@]}"; do
  base="$(basename "$f" | tr '[:upper:]' '[:lower:]')"
  case "$base" in
    .env | .env.* | *.pem | *.key | *token* | *secret*)
      report "$f: file name looks like a secret" ;;
  esac
  [[ -f "$REPO/$f" ]] || continue
  path="$REPO/$f"

  # The private deny list applies everywhere, allowlisted paths included.
  if [[ -n "$WORDS" ]]; then
    while IFS= read -r w; do
      w="$(printf '%s' "$w" | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//')"
      [[ -n "$w" && "${w:0:1}" != "#" ]] || continue
      if grep -qiF -- "$w" "$path"; then
        report "$f: contains a denied word (line $(grep -niF -- "$w" "$path" | head -n 1 | cut -d: -f1))"
      fi
    done < "$WORDS"
  fi

  if allowed "$f"; then continue; fi

  while IFS= read -r hit; do
    [[ -n "$hit" ]] || continue
    match="${hit#*:}"
    if printf '%s\n' "$match" | grep -qE "^/(Users|home)/${PLACEHOLDER}/"; then continue; fi
    report "$f:${hit%%:*}: home path $match"
  done < <(grep -noIE "$HOME_RE" "$path" || true)

  while IFS= read -r hit; do
    [[ -n "$hit" ]] || continue
    match="${hit#*:}"
    if printf '%s\n' "$match" | grep -qE "$EMAIL_OK"; then continue; fi
    report "$f:${hit%%:*}: email address $match"
  done < <(grep -noIE "$EMAIL_RE" "$path" || true)
done

if ((findings > 0)); then
  echo "leak-scan: $findings finding(s)" >&2
  exit 1
fi
echo "leak-scan: clean (${#files[@]} tracked files)"
