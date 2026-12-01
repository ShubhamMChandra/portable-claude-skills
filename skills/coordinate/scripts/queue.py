#!/usr/bin/env python3
"""Print the XO queue and gate Review items on pinned clearances.

Read-only. Standard library only. Python 3.9+.

Commands:
  queue.py [--root DIR] [--board PATH] [--now "YYYY-MM-DD HH:MM"]
  queue.py pin FILE
  queue.py cleared FILE [--checks a,b]

Exit codes: 0 ok; 1 not cleared (cleared only); 2 problems, usage or parse errors.
"""

import argparse
import datetime
import hashlib
import os
import re
import sys

TEMPLATE_HINT = "copy skills/coordinate/templates/records/tracker.md to start one"

STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ID_RE = r"[A-Za-z][A-Za-z0-9-]*"
CHECK_RE = re.compile(r"^[a-z][a-z0-9-]*$")
PIN_RE = re.compile(r"^[0-9a-f]{8}$")

ITEM_RE = re.compile(r"^- \[([ xX])\](?: (.*))?$")
QUEUE_HEAD_RE = re.compile(r"^(" + ID_RE + r") (\S+): (.*\S.*)$")
FLIGHT_HEAD_RE = re.compile(r"^(" + ID_RE + r"): (.*\S.*)$")
FIELD_RE = re.compile(r"^(?: {2,}|\t)[ \t]*- (.*)$")
KEYVAL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9-]*):(?: (.*))?$")

DEFAULT_AT_RE = re.compile(r"^(.*\S) at (\S+ \S+)$")
DEFAULT_NONE_RE = re.compile(r"^none \((.*\S.*)\)$")

LOG_RE = re.compile(
    r"^- (\S+ \S+) (Drafted|In-progress|Disagreements|Assumes|Cleared (\S+)):(?: (.*))?$"
)
LOG_FIELDS = ("by", "pin", "record")

FIELDS = {
    "Decide": {"required": ("Gates", "Default"), "optional": ("Due",)},
    "Review": {"required": ("Gates", "Doc"), "optional": ("Checks", "Due")},
    "flight": {"required": ("Folder", "Started", "Until"), "optional": ("Record", "Model")},
}

DEFAULT_CHECKS = ("cold-read", "prose-scan")


class UsageError(Exception):
    pass


# ---------------------------------------------------------------- helpers


def parse_stamp(text):
    """Strict YYYY-MM-DD HH:MM. Returns datetime or None."""
    if not STAMP_RE.match(text):
        return None
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def parse_due(text):
    """YYYY-MM-DD (23:59 that day) or YYYY-MM-DD HH:MM. Returns datetime or None."""
    if DATE_RE.match(text):
        try:
            day = datetime.datetime.strptime(text, "%Y-%m-%d")
        except ValueError:
            return None
        return day.replace(hour=23, minute=59)
    return parse_stamp(text)


def pin_of(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()[:8]


def read_text(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    return raw.decode("utf-8-sig")


def strip_comments(text):
    """Blank HTML comments, keeping newlines so line numbers hold.

    Returns (text, line of an unterminated comment or None)."""
    out = []
    i = 0
    unterminated = None
    while True:
        start = text.find("<!--", i)
        if start < 0:
            out.append(text[i:])
            break
        out.append(text[i:start])
        end = text.find("-->", start + 4)
        if end < 0:
            unterminated = text.count("\n", 0, start) + 1
            out.append(re.sub(r"[^\n]", " ", text[start:]))
            break
        out.append(re.sub(r"[^\n]", " ", text[start:end + 3]))
        i = end + 3
    return "".join(out), unterminated


def sections(lines, names):
    """Yield (name, [(lineno, line)]) for each `## <name>` section in names."""
    found = []
    current = None
    for idx, line in enumerate(lines, 1):
        if line.startswith("## "):
            title = line[3:].strip()
            current = (title, idx, []) if title in names else None
            if current is not None:
                found.append(current)
            continue
        if current is not None:
            current[2].append((idx, line))
    return found


def display(path, root):
    try:
        rel = os.path.relpath(path, root)
    except ValueError:
        return path
    return path if rel.startswith("..") else rel


def safe_rel(value):
    """A relative path that stays inside the root, or None."""
    if os.path.isabs(value) or value.startswith("~"):
        return None
    norm = os.path.normpath(value)
    if norm == ".." or norm.startswith(".." + os.sep) or norm.startswith("../"):
        return None
    return norm


# ---------------------------------------------------------------- brief log


class Entry(object):
    def __init__(self, line, stamp, stamp_text, kind, check, text, fields):
        self.line = line
        self.stamp = stamp
        self.stamp_text = stamp_text
        self.kind = kind
        self.check = check
        self.text = text
        self.fields = fields


class Brief(object):
    def __init__(self, path):
        self.path = path
        self.exists = False
        self.has_log = False
        self.entries = []
        self.problems = []  # (line, message)


def parse_brief(path):
    brief = Brief(path)
    if not os.path.isfile(path):
        return brief
    brief.exists = True
    text, unterminated = strip_comments(read_text(path))
    if unterminated is not None:
        brief.problems.append((unterminated, "unterminated HTML comment"))
    lines = [ln.rstrip() for ln in text.splitlines()]
    secs = sections(lines, ("Log",))
    if not secs:
        return brief
    brief.has_log = True
    for extra in secs[1:]:
        brief.problems.append((extra[1], "second ## Log section"))
    for _title, _head, body in secs:
        in_entry = False
        for lineno, line in body:
            if not line.strip():
                continue
            if line[0] in " \t":
                if not in_entry:
                    brief.problems.append((lineno, "indented line outside a log entry"))
                continue
            entry, err = parse_log_line(lineno, line)
            if err:
                brief.problems.append((lineno, err))
                in_entry = False
                continue
            brief.entries.append(entry)
            in_entry = True
    return brief


def parse_log_line(lineno, line):
    m = LOG_RE.match(line)
    if not m:
        return None, "not a log entry: expected '- YYYY-MM-DD HH:MM <Kind>: <text>'"
    stamp_text, kind_full, check, rest = m.group(1), m.group(2), m.group(3), m.group(4)
    stamp = parse_stamp(stamp_text)
    if stamp is None:
        return None, "bad timestamp '%s'" % stamp_text
    if check is not None and not CHECK_RE.match(check):
        return None, "bad check name '%s'" % check
    kind = "Cleared" if check is not None else kind_full
    parts = (rest or "").split(" | ")
    text = parts[0].strip()
    if not text:
        return None, "log entry has no text"
    fields = {}
    for part in parts[1:]:
        kv = KEYVAL_RE.match(part.strip())
        if not kv or kv.group(1) not in LOG_FIELDS:
            return None, "unknown or malformed field '%s'" % part.strip()
        key, value = kv.group(1), (kv.group(2) or "").strip()
        if key in fields:
            return None, "duplicate field '%s'" % key
        if not value:
            return None, "empty field '%s'" % key
        fields[key] = value
    if "pin" in fields and not PIN_RE.match(fields["pin"]):
        return None, "bad pin '%s' (need 8 lowercase hex digits)" % fields["pin"]
    if kind == "Drafted" and "by" not in fields:
        return None, "Drafted entry needs 'by'"
    if kind == "Cleared":
        for key in ("by", "pin"):
            if key not in fields:
                return None, "Cleared entry needs '%s'" % key
    return Entry(lineno, stamp, stamp_text, kind, check, text, fields), None


def required_checks(checks):
    base = list(checks) if checks else list(DEFAULT_CHECKS)
    return ["cold-read"] + [c for c in base if c != "cold-read"]


def gate(doc_path, doc_display, checks):
    """Return (pin or None, reason or None, brief or None)."""
    if not os.path.isfile(doc_path):
        return None, "doc not found: %s" % doc_display, None
    current = pin_of(doc_path)
    brief_path = os.path.join(os.path.dirname(doc_path), "brief.md")
    brief = parse_brief(brief_path)
    if not brief.exists:
        return current, "no brief.md beside the doc", brief
    if not brief.has_log:
        return current, "brief.md has no ## Log section", brief
    if brief.problems:
        return current, "brief.md has %d problem(s)" % len(brief.problems), brief
    # Without a Drafted line the author is unknown, so the non-author rule
    # below could never fire. Hold instead of assuming.
    if not any(e.kind == "Drafted" for e in brief.entries):
        return current, "no Drafted line, so the author is unknown", brief
    required = required_checks(checks)
    newest = {}
    for e in brief.entries:
        if e.kind == "Cleared":
            newest[e.check] = e
    for check in required:
        if check not in newest:
            return current, "no Cleared %s line" % check, brief
    for check in required:
        old = newest[check].fields["pin"]
        if old != current:
            return current, "text changed since %s (cleared %s, now %s)" % (check, old, current), brief
    reader = newest["cold-read"].fields["by"].strip().lower()
    for e in brief.entries:
        if e.kind == "Drafted" and e.fields["by"].strip().lower() == reader:
            return current, "cold read was by the author (%s)" % newest["cold-read"].fields["by"].strip(), brief
    return current, None, brief


# ---------------------------------------------------------------- board


class Item(object):
    def __init__(self, section, line, item_id, kind, title):
        self.section = section
        self.line = line
        self.id = item_id
        self.kind = kind  # Decide, Review, or flight
        self.title = title
        self.fields = {}
        self.problems = []  # (line, message)


def parse_board(board_path):
    """Return (items, problems) where problems are (line, message)."""
    text, unterminated = strip_comments(read_text(board_path))
    problems = []
    if unterminated is not None:
        problems.append((unterminated, "unterminated HTML comment"))
    lines = [ln.rstrip() for ln in text.splitlines()]
    secs = sections(lines, ("Queue", "In flight"))
    if not any(title == "Queue" for title, _h, _b in secs):
        raise UsageError("no '## Queue' section in %s; %s" % (board_path, TEMPLATE_HINT))
    seen = set()
    items = []
    for title, head, body in secs:
        if title in seen:
            problems.append((head, "second '## %s' section" % title))
        seen.add(title)
        current = None  # Item, "skip" (closed or malformed head), or None
        for lineno, line in body:
            if not line.strip():
                continue
            fm = FIELD_RE.match(line)
            if line[0] in " \t":
                if current == "skip":
                    continue
                if current is None:
                    problems.append((lineno, "field line outside an item"))
                    continue
                if not fm:
                    current.problems.append((lineno, "stray line in item (fields are '  - Key: value')"))
                    continue
                add_field(current, lineno, fm.group(1))
                continue
            im = ITEM_RE.match(line)
            if not im:
                problems.append((lineno, "stray line in '## %s'" % title))
                current = None
                continue
            if im.group(1) in "xX":
                current = "skip"
                continue
            current = new_item(title, lineno, (im.group(2) or "").strip(), problems)
            if current is None:
                current = "skip"  # its fields belong to the reported item line
            else:
                items.append(current)
    for it in items:
        check_fields(it)
    by_id = {}
    for it in items:
        by_id.setdefault(it.id, []).append(it)
    for item_id, group in by_id.items():
        if len(group) > 1:
            lines_txt = ", ".join(str(g.line) for g in group)
            for g in group:
                g.problems.append((g.line, "duplicate ID %s (lines %s)" % (item_id, lines_txt)))
    return items, problems


def new_item(section, lineno, head, problems):
    if section == "Queue":
        m = QUEUE_HEAD_RE.match(head)
        if not m:
            problems.append((lineno, "malformed Queue item: expected '- [ ] <ID> <Decide|Review>: <title>'"))
            return None
        item_id, kind, title = m.group(1), m.group(2), m.group(3).strip()
        if kind not in ("Decide", "Review"):
            problems.append((lineno, "unknown Kind '%s' for %s (Decide or Review)" % (kind, item_id)))
            return None
        return Item(section, lineno, item_id, kind, title)
    m = FLIGHT_HEAD_RE.match(head)
    if not m:
        problems.append((lineno, "malformed In flight item: expected '- [ ] <ID>: <title>'"))
        return None
    return Item(section, lineno, m.group(1), "flight", m.group(2).strip())


def add_field(item, lineno, content):
    kv = KEYVAL_RE.match(content)
    if not kv:
        item.problems.append((lineno, "malformed field '%s' (expected 'Key: value')" % content))
        return
    key, value = kv.group(1), (kv.group(2) or "").strip()
    spec = FIELDS[item.kind]
    if key not in spec["required"] and key not in spec["optional"]:
        item.problems.append((lineno, "unknown field key '%s' for %s" % (key, item.id)))
        return
    if key in item.fields:
        item.problems.append((lineno, "duplicate field '%s' for %s" % (key, item.id)))
        return
    if not value:
        item.problems.append((lineno, "empty field '%s' for %s" % (key, item.id)))
        return
    item.fields[key] = (lineno, value)


def check_fields(item):
    spec = FIELDS[item.kind]
    for key in spec["required"]:
        if key not in item.fields and not any(("'%s'" % key) in msg for _l, msg in item.problems):
            item.problems.append((item.line, "%s is missing required field '%s'" % (item.id, key)))
    parsed = {}
    for key, (lineno, value) in item.fields.items():
        if key in ("Started", "Until"):
            stamp = parse_stamp(value)
            if stamp is None:
                item.problems.append((lineno, "bad %s '%s' (YYYY-MM-DD HH:MM)" % (key, value)))
            parsed[key] = stamp
        elif key == "Due":
            due = parse_due(value)
            if due is None:
                item.problems.append((lineno, "bad Due '%s' (YYYY-MM-DD or YYYY-MM-DD HH:MM)" % value))
            parsed[key] = due
        elif key == "Default":
            if DEFAULT_NONE_RE.match(value):
                parsed[key] = None
            else:
                m = DEFAULT_AT_RE.match(value)
                at = parse_stamp(m.group(2)) if m else None
                if at is None:
                    item.problems.append((lineno, "bad Default '%s' ('<action> at YYYY-MM-DD HH:MM' or 'none (<reason>)')" % value))
                parsed[key] = at
        elif key in ("Doc", "Folder"):
            rel = safe_rel(value)
            if rel is None:
                item.problems.append((lineno, "%s must be a path inside the root: '%s'" % (key, value)))
            parsed[key] = rel
        elif key == "Checks":
            names = [c.strip() for c in value.split(",")]
            bad = [c for c in names if not CHECK_RE.match(c)]
            if bad:
                item.problems.append((lineno, "bad check name(s) %s" % ", ".join("'%s'" % b for b in bad)))
            parsed[key] = names
    item.parsed = parsed


# ---------------------------------------------------------------- report


def flag(cond, text):
    return "  [%s]" % text if cond else ""


def run_queue(args):
    root = os.path.abspath(args.root)
    board = os.path.abspath(args.board) if args.board else os.path.join(root, "tracker.md")
    if args.now:
        now = parse_stamp(args.now)
        if now is None:
            raise UsageError("--now must be 'YYYY-MM-DD HH:MM', got '%s'" % args.now)
    else:
        now = datetime.datetime.now()
    if not os.path.isfile(board):
        raise UsageError("board not found: %s; %s" % (board, TEMPLATE_HINT))
    items, board_problems = parse_board(board)
    board_disp = display(board, root)

    for it in items:
        board_problems.extend(it.problems)
    problems = ["%s:%d: %s" % (board_disp, ln, msg) for ln, msg in sorted(board_problems)]
    decide, review, held, flight = [], [], [], []
    brief_seen = set()

    def brief_problems(brief):
        if brief is None or brief.path in brief_seen:
            return
        brief_seen.add(brief.path)
        disp = display(brief.path, root)
        for ln, msg in brief.problems:
            problems.append("%s:%d: %s" % (disp, ln, msg))

    for it in items:
        if it.problems:
            continue
        f = dict((k, v[1]) for k, v in it.fields.items())
        due_line = None
        if "Due" in f:
            due_line = "      due: %s%s" % (f["Due"], flag(now > it.parsed["Due"], "OVERDUE"))
        if it.kind == "Decide":
            at = it.parsed["Default"]
            out = ["  %s  %s" % (it.id, it.title),
                   "      gates: %s" % f["Gates"],
                   "      default: %s%s" % (f["Default"], flag(at is not None and now >= at, "DUE"))]
            if due_line:
                out.append(due_line)
            decide.append(out)
        elif it.kind == "Review":
            doc = it.parsed["Doc"]
            pin, reason, brief = gate(os.path.join(root, doc), doc, it.parsed.get("Checks"))
            brief_problems(brief)
            if reason:
                out = ["  %s  %s: %s" % (it.id, it.title, reason)]
            else:
                out = ["  %s  %s  (%s, pin %s)" % (it.id, it.title, doc, pin),
                       "      gates: %s" % f["Gates"]]
            if due_line:
                out.append(due_line)
            (held if reason else review).append(out)
        else:
            folder = it.parsed["Folder"]
            brief = parse_brief(os.path.join(root, folder, "brief.md"))
            brief_problems(brief)
            started, until = it.parsed["Started"], it.parsed["Until"]
            if any(e.kind == "Drafted" and e.stamp >= started for e in brief.entries):
                status = "drafted: ready to commit"
            elif now > until:
                status = "OVERDUE since %s" % f["Until"]
            else:
                status = "running until %s" % f["Until"]
            if brief.entries:
                last = brief.entries[-1]
                kind = "Cleared %s" % last.check if last.kind == "Cleared" else last.kind
                status += " (last: %s %s)" % (kind, last.stamp_text)
            elif not brief.exists:
                status += " (no brief.md)"
            flight.append(["  %s  %s: %s" % (it.id, it.title, status)])

    out = []
    if problems:
        out.append("PROBLEMS (%d)" % len(problems))
        out.extend("  " + p for p in problems)
    for name, group in (("DECIDE", decide), ("REVIEW", review), ("HELD", held), ("IN FLIGHT", flight)):
        out.append("%s (%d)" % (name, len(group)))
        for block in group:
            out.extend(block)
    sys.stdout.write("\n".join(out) + "\n")
    return 2 if problems else 0


def run_pin(argv):
    p = argparse.ArgumentParser(prog="queue.py pin")
    p.add_argument("file")
    a = p.parse_args(argv)
    if not os.path.isfile(a.file):
        raise UsageError("file not found: %s" % a.file)
    sys.stdout.write("%s  %s\n" % (pin_of(a.file), a.file))
    return 0


def run_cleared(argv):
    p = argparse.ArgumentParser(prog="queue.py cleared")
    p.add_argument("file")
    p.add_argument("--checks", default=None)
    a = p.parse_args(argv)
    checks = None
    if a.checks is not None:
        checks = [c.strip() for c in a.checks.split(",")]
        bad = [c for c in checks if not CHECK_RE.match(c)]
        if bad:
            raise UsageError("bad check name(s): %s" % ", ".join(bad))
    pin, reason, brief = gate(a.file, a.file, checks)
    if brief is not None and brief.problems:
        for ln, msg in brief.problems:
            sys.stderr.write("%s:%d: %s\n" % (brief.path, ln, msg))
        return 2
    if reason:
        sys.stderr.write("not cleared: %s\n" % reason)
        return 1
    sys.stdout.write("cleared %s  %s\n" % (pin, a.file))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv and argv[0] == "pin":
            return run_pin(argv[1:])
        if argv and argv[0] == "cleared":
            return run_cleared(argv[1:])
        p = argparse.ArgumentParser(prog="queue.py", description="Print the XO queue.")
        p.add_argument("--root", default=".")
        p.add_argument("--board", default=None)
        p.add_argument("--now", default=None)
        return run_queue(p.parse_args(argv))
    except UsageError as exc:
        sys.stderr.write("queue.py: %s\n" % exc)
        return 2
    except (OSError, UnicodeDecodeError) as exc:
        sys.stderr.write("queue.py: cannot read: %s\n" % exc)
        return 2


if __name__ == "__main__":
    sys.exit(main())
