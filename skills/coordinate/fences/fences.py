#!/usr/bin/env python3
"""Render and check worker permission overlays from one rules file.

    fences.py render <profile> [key=value ...] [--out FILE] [--rules PATH]
    fences.py sync  [--rules PATH]
    fences.py check [--rules PATH]

rules.json is the single source. Each committed overlay is generated from it;
per-spawn overlays (build, doc) are rendered with absolute paths at spawn time.
Python 3 standard library only; 3.9-compatible syntax.
"""

import argparse
import json
import os
import posixpath
import re
import sys
import tempfile
from collections import namedtuple

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_RULES = os.path.join(HERE, "rules.json")

SHELL_TOOLS = ("Bash", "PowerShell")
INERT_PATH_TOOLS = ("Write", "Glob", "Grep")
PLACEHOLDER_RE = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}|<[A-Z][A-Z0-9_-]*>")
ENTRY_RE = re.compile(r"^([A-Za-z]+)(?:\((.*)\))?$", re.S)


class FenceError(Exception):
    """A usage error that exits 2 (missing or bad parameter, unknown profile)."""


# --------------------------------------------------------------------------
# Model matcher
#
# Implements the Bash permission-rule semantics documented at
#   https://code.claude.com/docs/en/permissions
#   - rules are evaluated deny, then ask, then allow; the first match wins
#     (no profile here emits ask rules, so ask is not modelled separately);
#   - `*` matches any text, and a rule must match the whole command;
#   - a trailing " *" that is the rule's only wildcard also matches the bare
#     command (`ls *` matches `ls` and `ls -la`, not `lsof`); a `:*` suffix is
#     the same as a trailing " *";
#   - compound commands split on &&, ||, ;, |, |&, & and newlines; an allow
#     needs every subcommand to match an allow rule, and a deny applies when
#     ANY subcommand matches it;
#   - a deny matches command text only, so `git -C . push` escapes `git push *`.
#
# NOT modelled (the real harness may behave differently on these):
#   - process wrappers (timeout, nice, xargs, env, sudo, bash -c "...");
#   - the built-in read-only command set that is allowed without a rule;
#   - environment-variable prefixes (FOO=1 git push ...);
#   - subshells, command substitution, process substitution and grouping:
#     $(...), backticks, <(...), (...) make the command unparsable here;
#   - whitespace normalisation (`git  push` with two spaces);
#   - combined short-flag clusters (`-fu`, `-nm`) inside a pattern.
# An unparsable command is never reported as "allow": a deny that matches the
# raw text still reports "deny"; otherwise the verdict is "unparsed".
# --------------------------------------------------------------------------

Verdict = namedtuple("Verdict", "kind subcommand rule")


class Unparsable(Exception):
    pass


def pattern_regex(pattern):
    """Compile one Bash rule body to a regex that must match the whole command."""
    if pattern.endswith(":*") and pattern.count("*") == 1:
        pattern = pattern[:-2] + " *"
    if pattern.endswith(" *") and pattern.count("*") == 1:
        return re.compile(re.escape(pattern[:-2]) + r"(?: .*)?\Z", re.S)
    body = ".*".join(re.escape(part) for part in pattern.split("*"))
    return re.compile(body + r"\Z", re.S)


def pattern_matches(pattern, command):
    return pattern_regex(pattern).match(command) is not None


def split_compound(command):
    """Split on the documented operators, respecting quotes. Raises Unparsable."""
    parts, cur, quote = [], [], None
    i, n = 0, len(command)

    def flush():
        text = "".join(cur).strip()
        if text:
            parts.append(text)
        del cur[:]

    while i < n:
        c = command[i]
        if quote == "'":
            cur.append(c)
            if c == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if c == "\\" and i + 1 < n:
                cur.append(command[i:i + 2])
                i += 2
                continue
            if c == "`" or command.startswith("$(", i):
                raise Unparsable(command)
            cur.append(c)
            if c == '"':
                quote = None
            i += 1
            continue
        if c == "\\":
            if i + 1 >= n:
                raise Unparsable(command)
            cur.append(command[i:i + 2])
            i += 2
            continue
        if c in ("'", '"'):
            quote = c
            cur.append(c)
            i += 1
            continue
        if c in "`()" or command.startswith("$(", i):
            raise Unparsable(command)
        if c in ";\n":
            flush()
            i += 1
            continue
        if command.startswith("&&", i) or command.startswith("||", i) or command.startswith("|&", i):
            flush()
            i += 2
            continue
        if c == "|":
            flush()
            i += 1
            continue
        if c == "&":
            prev = cur[-1][-1:] if cur else ""
            if prev in (">", "<") or command.startswith("&>", i):
                cur.append(c)  # redirection such as 2>&1 or &>file, not a separator
                i += 1
                continue
            flush()
            i += 1
            continue
        cur.append(c)
        i += 1
    if quote is not None:
        raise Unparsable(command)
    flush()
    return parts


def evaluate(command, allow, deny):
    """allow/deny: lists of (entry, pattern). Returns a Verdict.

    kind is one of: deny, allow, unmatched, unparsed.
    """
    try:
        subs = split_compound(command)
    except Unparsable:
        raw = command.strip()
        for entry, pat in deny:
            if pattern_matches(pat, raw):
                return Verdict("deny", raw, entry)
        return Verdict("unparsed", raw, None)
    if not subs:
        return Verdict("unparsed", command, None)
    for sub in subs:
        for entry, pat in deny:
            if pattern_matches(pat, sub):
                return Verdict("deny", sub, entry)
    first_allow = None
    for sub in subs:
        hit = None
        for entry, pat in allow:
            if pattern_matches(pat, sub):
                hit = entry
                break
        if hit is None:
            return Verdict("unmatched", sub, None)
        if first_allow is None:
            first_allow = hit
    return Verdict("allow", subs[0], first_allow)


def subcommands_or_raw(command):
    try:
        return split_compound(command) or [command.strip()]
    except Unparsable:
        return [command.strip()]


# --------------------------------------------------------------------------
# Rules file
# --------------------------------------------------------------------------

def load_rules(path):
    path = os.path.abspath(path)
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    root = os.path.normpath(os.path.join(os.path.dirname(path), data.get("root", ".")))
    return data, root, path


def expand(text, data):
    """Expand {branch_type} into one string per branch type."""
    if "{branch_type}" not in text:
        return [text]
    return [text.replace("{branch_type}", t) for t in data["vars"]["branch_types"]]


def allow_specs(rule, data):
    """Expanded shell allow patterns of a rule as (pattern, broad-or-None)."""
    out = []
    for item in rule.get("allow", []):
        if isinstance(item, dict):
            pat, broad = item["pattern"], item.get("broad")
        else:
            pat, broad = item, None
        for p in expand(pat, data):
            out.append((p, broad))
    return out


def deny_patterns(rule, data):
    out = []
    for pat in rule.get("deny", []):
        out.extend(expand(pat, data))
    return out


def rules_for(data, profile):
    return [r for r in data["rules"] if profile in r.get("profiles", [])]


# --------------------------------------------------------------------------
# Paths and parameters
# --------------------------------------------------------------------------

WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$", re.S)


def to_posix_abs(path, base=None):
    """Absolute POSIX form of a path. C:\\Users\\a becomes /c/Users/a.

    A relative path joins onto base (already in this form), else the cwd.
    Uses abspath semantics: symlinks are not resolved.
    """
    if path.startswith("~"):
        path = os.path.expanduser(path)
    m = WIN_DRIVE_RE.match(path)
    if m:
        joined = "/" + m.group(1).lower() + "/" + m.group(2).replace("\\", "/")
    elif path.startswith("\\\\") or path.startswith("//"):
        raise FenceError("UNC and network paths are not supported: %s" % path)
    elif path.startswith("/"):
        joined = path
    else:
        if base is None:
            base = to_posix_abs(os.getcwd())
        joined = base.rstrip("/") + "/" + path.replace("\\", "/")
    norm = posixpath.normpath(joined)
    return "/" + norm.lstrip("/")


def rule_path(posix_abs):
    """The permission-rule form of an absolute path: //abs (a single / is relative)."""
    return "/" + posix_abs


def resolve_params(data, profile, given):
    prof = data["profiles"][profile]
    specs = prof.get("params", {})
    unknown = sorted(set(given) - set(specs))
    if unknown:
        raise FenceError("unknown parameter for profile %s: %s" % (profile, unknown[0]))
    missing = [name for name, spec in specs.items()
               if given.get(name, spec.get("default")) in (None, "")]
    if missing:
        raise FenceError("missing parameter for profile %s: %s" % (profile, ", ".join(missing)))
    resolved = {}
    for name, spec in specs.items():
        raw = given.get(name, spec.get("default"))
        base = resolved[spec["relative_to"]] if spec.get("relative_to") else None
        value = to_posix_abs(raw, base)
        inside = spec.get("inside")
        if inside:
            parent = resolved[inside]
            if not value.startswith(parent.rstrip("/") + "/"):
                raise FenceError("parameter %s must name a folder strictly inside %s" % (name, inside))
        resolved[name] = value
    return dict((k, rule_path(v)) for k, v in resolved.items())


# --------------------------------------------------------------------------
# Render
# --------------------------------------------------------------------------

def build_overlay(data, profile, params, rules_rel):
    if profile not in data["profiles"]:
        raise FenceError("unknown profile: %s" % profile)
    prof = data["profiles"][profile]
    values = resolve_params(data, profile, params)

    def fill(text):
        for k, v in values.items():
            text = text.replace("{%s}" % k, v)
        return text

    deny, allow = [], []

    def add(lst, entry):
        if entry not in lst:
            lst.append(entry)

    for rule in rules_for(data, profile):
        for pat in deny_patterns(rule, data):
            for tool in SHELL_TOOLS:
                add(deny, "%s(%s)" % (tool, pat))
        for entry in rule.get("paths", {}).get("deny", []):
            add(deny, fill(entry))
        for pat, _ in allow_specs(rule, data):
            for tool in SHELL_TOOLS:
                add(allow, "%s(%s)" % (tool, pat))
        for entry in rule.get("paths", {}).get("allow", []):
            add(allow, fill(entry))

    note = ("GENERATED from %s by fences.py (profile %s). Do not edit by hand: "
            "edit rules.json, then run fences.py sync (committed overlays) or "
            "fences.py render (per-spawn overlays)." % (rules_rel, profile))
    return {
        "//": note,
        "permissions": {
            "defaultMode": prof["mode"],
            "deny": deny,
            "allow": allow,
        },
    }


def dumps(overlay):
    return json.dumps(overlay, indent=2, ensure_ascii=False) + "\n"


def render_text(data, root, rules_path, profile, params):
    rules_rel = os.path.relpath(rules_path, root).replace(os.sep, "/")
    return dumps(build_overlay(data, profile, params, rules_rel))


def shell_entries(overlay, key):
    """(entry, pattern) for the Bash entries of a permissions list."""
    out = []
    for entry in overlay["permissions"][key]:
        m = ENTRY_RE.match(entry)
        if m and m.group(1) == "Bash" and m.group(2) is not None:
            out.append((entry, m.group(2)))
    return out


# --------------------------------------------------------------------------
# Check
# --------------------------------------------------------------------------

def collapse(text):
    return " ".join(text.split())


def check(data, root, rules_path):
    failures = []

    def fail(rule_id, profile, what):
        failures.append("FENCE %s [%s]: %s" % (rule_id, profile, what))

    profiles = list(data["profiles"])

    # 1. anchors
    for rule in data["rules"]:
        anchor = rule.get("anchor") or {}
        where = ",".join(rule.get("profiles", [])) or "-"
        fpath = os.path.join(root, anchor.get("file", ""))
        quote = anchor.get("quote", "")
        if not anchor.get("file") or not quote:
            fail(rule["id"], where, "rule has no anchor file and quote")
            continue
        if not os.path.isfile(fpath):
            fail(rule["id"], where, "anchor file not found: %s" % anchor["file"])
            continue
        with open(fpath, encoding="utf-8") as fh:
            if collapse(quote) not in collapse(fh.read()):
                fail(rule["id"], where, "anchor quote not found in %s: %r" % (anchor["file"], quote))
        for p in rule.get("profiles", []):
            if p not in data["profiles"]:
                fail(rule["id"], p, "rule names an unknown profile")

    # render every profile once (committed ones with no params, others with check_params)
    rendered = {}
    for p in profiles:
        prof = data["profiles"][p]
        params = prof.get("check_params", {})
        try:
            text = render_text(data, root, rules_path, p, params)
        except FenceError as exc:
            fail("render", p, str(exc))
            continue
        rendered[p] = (text, json.loads(text))

    # 2. committed overlays are fresh
    for p in profiles:
        out = data["profiles"][p].get("output")
        if not out or p not in rendered:
            continue
        target = os.path.join(root, out)
        if not os.path.isfile(target):
            fail("overlay", p, "%s is missing; run fences.py sync" % out)
            continue
        with open(target, "rb") as fh:
            if fh.read() != rendered[p][0].encode("utf-8"):
                fail("overlay", p, "%s is stale or hand-edited; run fences.py sync" % out)

    # 3. expect examples
    def expect_one(rule_id, p, overlay, cmd, want, own_deny):
        v = evaluate(cmd, shell_entries(overlay, "allow"), shell_entries(overlay, "deny"))
        got = "matched %s %s" % (v.kind, json.dumps(v.rule)) if v.rule else (
            "matched nothing" if v.kind == "unmatched" else "was %s" % v.kind)
        if v.kind != want:
            fail(rule_id, p, '"%s" %s; expected %s' % (cmd, got, want))
            return
        if want == "deny" and own_deny is not None:
            subs = subcommands_or_raw(cmd)
            if not any(pattern_matches(pat, s) for pat in own_deny for s in subs):
                fail(rule_id, p, '"%s" %s, not by a deny of this rule; expected deny' % (cmd, got))

    for p in profiles:
        if p not in rendered:
            continue
        overlay = rendered[p][1]
        for rule in rules_for(data, p):
            own = deny_patterns(rule, data)
            for want in ("allow", "deny", "unmatched"):
                for ex in rule.get("expect", {}).get(want, []):
                    for cmd in expand(ex, data):
                        expect_one(rule["id"], p, overlay, cmd, want, own)
        for want in ("allow", "deny", "unmatched"):
            for ex in data["profiles"][p].get("expect", {}).get(want, []):
                for cmd in expand(ex, data):
                    expect_one("profile", p, overlay, cmd, want, None)

    # 4. lints on the rules file
    for rule in data["rules"]:
        where = ",".join(rule.get("profiles", [])) or "-"
        for key in ("allow", "deny"):
            for entry in rule.get("paths", {}).get(key, []):
                tool = entry.split("(", 1)[0]
                if tool in INERT_PATH_TOOLS:
                    fail(rule["id"], where, '%s rule "%s" never matches; use Edit(...)' % (tool, entry))
                elif tool in SHELL_TOOLS:
                    fail(rule["id"], where, 'shell rule "%s" belongs in allow/deny, not paths' % entry)
        examples = []
        for ex in rule.get("expect", {}).get("allow", []):
            examples.extend(expand(ex, data))
        for pat, broad in allow_specs(rule, data):
            if pat.strip() in ("", "*"):
                fail(rule["id"], where, 'allow "%s" allows every command' % pat)
            subs = [s for ex in examples for s in subcommands_or_raw(ex)]
            if not any(pattern_matches(pat, s) for s in subs):
                fail(rule["id"], where, 'allow "%s" has no allow example that it matches' % pat)
            literal_words = pat.split("*", 1)[0].split() if "*" in pat else pat.split()
            if "*" in pat and len(literal_words) < 2 and not broad:
                fail(rule["id"], where, 'allow "%s" is broad (fewer than two literal words before *) and has no broad reason' % pat)

    guard = [r for r in data["rules"] if r["id"] == "guard"]
    guard_entries = guard[0].get("paths", {}).get("deny", []) if guard else []
    if not guard:
        fail("guard", "-", "no rule with id guard")

    # 4. lints on rendered output
    for p, (text, overlay) in sorted(rendered.items()):
        for m in PLACEHOLDER_RE.finditer(text):
            fail("render", p, 'unfilled placeholder "%s" in rendered output' % m.group(0))
        for key in ("allow", "deny"):
            entries = overlay["permissions"][key]
            for entry in entries:
                m = ENTRY_RE.match(entry)
                tool, body = (m.group(1), m.group(2)) if m else (entry, None)
                if tool in INERT_PATH_TOOLS:
                    fail("render", p, '%s entry "%s" never matches' % (key, entry))
                if tool not in SHELL_TOOLS and body is not None:
                    if body.startswith("/") and not body.startswith("//"):
                        fail("render", p, 'path "%s" has a single leading slash (anchors at the settings folder)' % entry)
                if key == "allow" and tool in SHELL_TOOLS and (body is None or body.strip() in ("", "*")):
                    fail("render", p, 'bare shell allow "%s"' % entry)
                if tool == "Bash" and body is not None:
                    twin = "PowerShell(%s)" % body
                    if twin not in entries:
                        fail("render", p, '%s "%s" has no twin "%s"' % (key, entry, twin))
        for entry in guard_entries:
            if entry not in overlay["permissions"]["deny"]:
                fail("guard", p, 'guard deny "%s" missing from rendered overlay' % entry)

    if "code" in rendered:
        overlay = rendered["code"][1]
        allow, deny = shell_entries(overlay, "allow"), shell_entries(overlay, "deny")
        for t in data["vars"]["branch_types"]:
            for cmd in ("git push origin %s/claude/x" % t, "git push -u origin %s/claude/x" % t):
                v = evaluate(cmd, allow, deny)
                if v.kind != "allow":
                    fail("branch-types", "code", '"%s" was %s; every branch type needs both push allows' % (cmd, v.kind))

    return failures


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_params(items):
    params = {}
    for item in items:
        if "=" not in item:
            raise FenceError("parameters are key=value, got: %s" % item)
        k, v = item.split("=", 1)
        params[k] = v
    return params


def cmd_render(args):
    data, root, rules_path = load_rules(args.rules)
    text = render_text(data, root, rules_path, args.profile, parse_params(args.params))
    out = args.out
    if not out:
        out = os.path.join(tempfile.mkdtemp(prefix="fences-"), "worker-settings-%s.json" % args.profile)
    out = os.path.abspath(out)
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print(out)
    return 0


def cmd_sync(args):
    data, root, rules_path = load_rules(args.rules)
    for p, prof in data["profiles"].items():
        if not prof.get("output"):
            continue
        text = render_text(data, root, rules_path, p, {})
        target = os.path.join(root, prof["output"])
        with open(target, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print(target)
    return 0


def cmd_check(args):
    data, root, rules_path = load_rules(args.rules)
    failures = check(data, root, rules_path)
    for line in failures:
        print(line)
    if failures:
        print("fences check: %d failure(s)" % len(failures))
        return 1
    print("fences check: ok (%d rules, %d profiles)" % (len(data["rules"]), len(data["profiles"])))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fences.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command")
    r = sub.add_parser("render", help="write one overlay and print its path")
    r.add_argument("profile")
    r.add_argument("params", nargs="*", metavar="key=value")
    r.add_argument("--out")
    r.add_argument("--rules", default=DEFAULT_RULES)
    s = sub.add_parser("sync", help="regenerate every committed overlay")
    s.add_argument("--rules", default=DEFAULT_RULES)
    c = sub.add_parser("check", help="verify anchors, freshness, examples and lints")
    c.add_argument("--rules", default=DEFAULT_RULES)
    args = parser.parse_args(argv)
    handlers = {"render": cmd_render, "sync": cmd_sync, "check": cmd_check}
    if args.command not in handlers:
        parser.print_help(sys.stderr)
        return 2
    try:
        return handlers[args.command](args)
    except FenceError as exc:
        print("fences: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
