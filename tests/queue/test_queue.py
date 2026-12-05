"""Fixture suite for skills/coordinate/scripts/queue.py.

Run: python3 -m unittest discover -s tests/queue -v
"""

import hashlib
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
SCRIPT = os.path.join(REPO, "skills", "coordinate", "scripts", "queue.py")
FIXTURES = os.path.join(HERE, "fixtures")
TEMPLATE = os.path.join(REPO, "skills", "coordinate", "templates", "records", "tracker.md")
NOW = "2026-12-01 12:00"


def tree_digest(root):
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            with open(path, "rb") as fh:
                out[os.path.relpath(path, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


def sha8(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()[:8]


class QueueTestCase(unittest.TestCase):
    def setUp(self):
        self.before = tree_digest(FIXTURES)
        self.cwd = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.cwd, ignore_errors=True)
        self.assertEqual(self.before, tree_digest(FIXTURES), "fixture tree changed")

    def run_tool(self, *args):
        proc = subprocess.run(
            [sys.executable, "-B", SCRIPT] + list(args),
            cwd=self.cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def queue(self, root, now=NOW, *extra):
        return self.run_tool("--root", root, "--now", now, *extra)

    def fx(self, case):
        return os.path.join(FIXTURES, case)

    def section(self, out, name):
        """Lines of one section (without its header)."""
        lines = out.splitlines()
        heads = [i for i, ln in enumerate(lines) if ln and not ln.startswith(" ")]
        for n, i in enumerate(heads):
            if lines[i].split(" (")[0] == name:
                end = heads[n + 1] if n + 1 < len(heads) else len(lines)
                return lines[i + 1:end]
        return None

    def assertHeld(self, out, item_id, fragment):
        held = "\n".join(self.section(out, "HELD"))
        self.assertIn("  %s  " % item_id, held)
        self.assertIn(fragment, held)
        self.assertNotIn("  %s  " % item_id, "\n".join(self.section(out, "REVIEW")))


class TestReviewGate(QueueTestCase):
    def test_clean(self):
        root = self.fx("clean")
        pin = sha8(os.path.join(root, "work/r1/memo.md"))
        code, out, err = self.queue(root)
        self.assertEqual(code, 0, err)
        self.assertEqual(out, (
            "DECIDE (0)\n"
            "REVIEW (1)\n"
            "  R1  Pricing memo v3  (work/r1/memo.md, pin %s)\n"
            "      gates: Monday mailing\n"
            "HELD (0)\n"
            "IN FLIGHT (0)\n") % pin)

    def test_no_clearance(self):
        code, out, _ = self.queue(self.fx("no-clearance"))
        self.assertEqual(code, 0)
        self.assertHeld(out, "R1", "no Cleared cold-read line")

    def test_commented_clearance_does_not_count(self):
        with open(os.path.join(self.fx("no-clearance"), "work/r1/brief.md")) as fh:
            self.assertIn("Cleared cold-read", fh.read())
        code, out, _ = self.queue(self.fx("no-clearance"))
        self.assertHeld(out, "R1", "no Cleared cold-read line")

    def test_cold_only(self):
        code, out, _ = self.queue(self.fx("cold-only"))
        self.assertEqual(code, 0)
        self.assertHeld(out, "R1", "no Cleared prose-scan line")

    def test_edited_after_clear(self):
        src = self.fx("clean")
        tmp = os.path.join(self.cwd, "proj")
        shutil.copytree(src, tmp)
        doc = os.path.join(tmp, "work/r1/memo.md")
        old = sha8(doc)
        with open(doc, "ab") as fh:
            fh.write(b"x")
        new = sha8(doc)
        self.assertNotEqual(old, new)
        code, out, _ = self.queue(tmp)
        self.assertEqual(code, 0)
        self.assertHeld(out, "R1", "text changed since cold-read (cleared %s, now %s)" % (old, new))
        code, _, err = self.run_tool("cleared", doc)
        self.assertEqual(code, 1)
        self.assertIn("text changed", err)
        code, out, err = self.run_tool("cleared", os.path.join(src, "work/r1/memo.md"))
        self.assertEqual(code, 0, err)

    def test_self_cleared(self):
        code, out, _ = self.queue(self.fx("self-cleared"))
        self.assertEqual(code, 0)
        self.assertHeld(out, "R1", "cold read was by the author (worker-a)")

    def test_no_drafted_line_is_held(self):
        # No Drafted line means no known author, so the non-author rule
        # cannot be checked. The item must be held, not passed.
        tmp = os.path.join(self.cwd, "no-drafted")
        shutil.copytree(self.fx("clean"), tmp)
        brief = os.path.join(tmp, "work", "r1", "brief.md")
        with open(brief) as fh:
            kept = [ln for ln in fh if " Drafted:" not in ln and "continuation note" not in ln]
        with open(brief, "w") as fh:
            fh.writelines(kept)
        code, out, _ = self.queue(tmp)
        self.assertEqual(code, 0)
        self.assertHeld(out, "R1", "no Drafted line")
        self.assertEqual(self.section(out, "REVIEW"), [])
        code, _, err = self.run_tool("cleared", os.path.join(tmp, "work", "r1", "memo.md"))
        self.assertEqual(code, 1)
        self.assertIn("no Drafted line", err)

    def test_checks_override(self):
        code, out, _ = self.queue(self.fx("checks-override"))
        self.assertEqual(code, 0)
        review = "\n".join(self.section(out, "REVIEW"))
        self.assertIn("  R1  Pricing memo v3  (work/r1/memo.md, pin ", review)
        self.assertHeld(out, "R2", "R2  Vendor note: no Cleared cold-read line")
        self.assertHeld(out, "R3", "R3  Budget note: no Cleared figures line")

    def test_checks_override_cleared_cli(self):
        root = self.fx("checks-override")
        r1 = os.path.join(root, "work/r1/memo.md")
        self.assertEqual(self.run_tool("cleared", r1, "--checks", "cold-read,figures")[0], 0)
        self.assertEqual(self.run_tool("cleared", r1, "--checks", "figures")[0], 0)
        self.assertEqual(self.run_tool("cleared", r1)[0], 1)  # default needs prose-scan
        r2 = os.path.join(root, "work/r2/memo.md")
        code, _, err = self.run_tool("cleared", r2, "--checks", "figures")
        self.assertEqual(code, 1)
        self.assertIn("cold-read", err)

    def test_missing_doc(self):
        code, out, _ = self.queue(self.fx("missing-doc"))
        self.assertEqual(code, 0)
        self.assertHeld(out, "R1", "doc not found: work/gone/memo.md")

    def test_malformed_clearance_is_problem_not_clearance(self):
        code, out, _ = self.queue(self.fx("brief-problems"))
        self.assertEqual(code, 2)
        problems = "\n".join(self.section(out, "PROBLEMS"))
        self.assertIn(os.path.join("work", "r1", "brief.md") + ":9: bad pin", problems)
        self.assertHeld(out, "R1", "brief.md has 1 problem(s)")
        code, _, _ = self.run_tool("cleared", os.path.join(self.fx("brief-problems"), "work/r1/memo.md"))
        self.assertEqual(code, 2)


class TestBoard(QueueTestCase):
    def test_malformed(self):
        code, out, _ = self.queue(self.fx("malformed"))
        self.assertEqual(code, 2)
        problems = self.section(out, "PROBLEMS")
        text = "\n".join(problems)
        expected = [
            "tracker.md:5: unknown Kind 'Decied'",
            "tracker.md:8: R2 is missing required field 'Doc'",
            "tracker.md:12: bad Default",
            "tracker.md:16: unknown field key 'Owner'",
            "tracker.md:17: duplicate ID D5",
            "tracker.md:20: duplicate ID D5",
            "tracker.md:23: stray line",
        ]
        for frag in expected:
            self.assertIn(frag, text)
        self.assertEqual(len(problems), len(expected))
        listed = "\n".join(self.section(out, "DECIDE") + self.section(out, "REVIEW"))
        for bad in ("D1", "R2", "D3", "D4", "D5"):
            self.assertNotIn("  %s  " % bad, listed)
        self.assertIn("  D9  Pick a printer", listed)
        self.assertTrue(out.startswith("PROBLEMS (7)\n"))

    def test_paths_must_stay_inside_root(self):
        code, out, _ = self.queue(self.fx("paths"))
        self.assertEqual(code, 2)
        text = "\n".join(self.section(out, "PROBLEMS"))
        self.assertIn("tracker.md:7: Doc must be a path inside the root", text)
        self.assertIn("tracker.md:15: Folder must be a path inside the root", text)
        self.assertIn("duplicate ID T1", text)  # across Queue and In flight
        self.assertEqual(self.section(out, "REVIEW"), [])

    def test_default_due(self):
        root = self.fx("default-due")
        _, out, _ = self.queue(root, "2026-12-02 08:59")
        self.assertIn("default: pick A at 2026-12-02 09:00\n", out)
        self.assertNotIn("[DUE]", out)
        code, out, _ = self.queue(root, "2026-12-02 09:00")
        self.assertEqual(code, 0)
        self.assertIn("default: pick A at 2026-12-02 09:00  [DUE]\n", out)
        self.assertEqual(out.count("[DUE]"), 1)
        _, out, _ = self.queue(root, "2099-01-01 00:00")
        self.assertIn("default: none (outward-facing)\n", out)
        self.assertEqual(out.count("[DUE]"), 1)

    def test_due_date_only(self):
        root = self.fx("due-date-only")
        _, out, _ = self.queue(root, "2026-12-03 23:59")
        self.assertIn("      due: 2026-12-03\n", out)
        _, out, _ = self.queue(root, "2026-12-04 00:00")
        self.assertIn("      due: 2026-12-03  [OVERDUE]\n", out)

    def test_in_flight(self):
        code, out, _ = self.queue(self.fx("in-flight"))
        self.assertEqual(code, 0)
        self.assertEqual(self.section(out, "IN FLIGHT"), [
            "  T1  Pricing memo: drafted: ready to commit (last: Drafted 2026-12-01 11:30)",
            "  T2  Onboarding guide: OVERDUE since 2026-12-01 11:00 (last: In-progress 2026-12-01 10:10)",
            "  T3  Vendor note: running until 2026-12-01 17:00 (no brief.md)",
        ])

    def test_closed_items_not_printed(self):
        code, out, _ = self.queue(self.fx("closed"))
        self.assertEqual(code, 0)
        self.assertNotIn("D1", out)
        self.assertNotIn("R2", out)
        self.assertNotIn("T1", out)
        self.assertIn("  D3  Pick a venue", out)

    def test_other_sections(self):
        code, out, err = self.queue(self.fx("other-sections"))
        self.assertEqual(code, 0, out + err)
        self.assertNotIn("PROBLEMS", out)
        self.assertIn("  D1  Pick vendor A or B\n", out)
        self.assertNotIn("X1", out)

    def test_empty_sections_always_printed(self):
        _, out, _ = self.queue(self.fx("in-flight"))
        self.assertEqual([ln for ln in out.splitlines() if not ln.startswith(" ")],
                         ["DECIDE (0)", "REVIEW (0)", "HELD (0)", "IN FLIGHT (3)"])

    def test_no_board(self):
        code, out, err = self.queue(self.cwd)
        self.assertEqual(code, 2)
        self.assertIn("templates/records/tracker.md", err)

    def test_no_queue_heading(self):
        code, _, err = self.queue(self.fx("no-queue"))
        self.assertEqual(code, 2)
        self.assertIn("templates/records/tracker.md", err)

    def test_template_parses_empty(self):
        proj = os.path.join(self.cwd, "proj")
        os.mkdir(proj)
        shutil.copy(TEMPLATE, os.path.join(proj, "tracker.md"))
        code, out, err = self.queue(proj)
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out, "DECIDE (0)\nREVIEW (0)\nHELD (0)\nIN FLIGHT (0)\n")

    def test_board_flag(self):
        board = os.path.join(self.fx("clean"), "tracker.md")
        code, out, _ = self.run_tool("--root", self.fx("clean"), "--board", board, "--now", NOW)
        self.assertEqual(code, 0)
        self.assertIn("REVIEW (1)", out)

    def test_bad_now(self):
        self.assertEqual(self.queue(self.fx("clean"), "2026-12-1 9:00")[0], 2)


class TestPinAndCleared(QueueTestCase):
    def test_pin(self):
        doc = os.path.join(self.fx("clean"), "work/r1/memo.md")
        code, out, _ = self.run_tool("pin", doc)
        self.assertEqual(code, 0)
        self.assertEqual(out, "%s  %s\n" % (sha8(doc), doc))

    def test_pin_missing(self):
        self.assertEqual(self.run_tool("pin", os.path.join(self.cwd, "nope.md"))[0], 2)

    def test_cleared_exit_codes(self):
        self.assertEqual(self.run_tool("cleared", os.path.join(self.fx("clean"), "work/r1/memo.md"))[0], 0)
        code, _, err = self.run_tool("cleared", os.path.join(self.fx("cold-only"), "work/r1/memo.md"))
        self.assertEqual(code, 1)
        self.assertIn("no Cleared prose-scan line", err)
        doc = os.path.join(self.fx("clean"), "work/r1/memo.md")
        self.assertEqual(self.run_tool("cleared", doc, "--checks", "Bad_Name")[0], 2)
        self.assertEqual(self.run_tool("cleared")[0], 2)

    def test_cleared_missing_doc(self):
        code, _, err = self.run_tool("cleared", os.path.join(self.cwd, "nope.md"))
        self.assertEqual(code, 1)
        self.assertIn("doc not found", err)


class TestScript(unittest.TestCase):
    def test_py_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            py_compile.compile(SCRIPT, cfile=os.path.join(tmp, "queue.pyc"), doraise=True)

    def test_python39_syntax(self):
        import ast
        with open(SCRIPT) as fh:
            src = fh.read()
        try:
            ast.parse(src, feature_version=(3, 9))
        except TypeError:  # feature_version needs 3.8+; always present in CI
            self.skipTest("ast.parse has no feature_version")


if __name__ == "__main__":
    unittest.main()
