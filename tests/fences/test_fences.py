"""Tests for skills/coordinate/fences/fences.py.

Run: python3 -m unittest discover -s tests/fences -v
Command strings live in cases.json, never on a shell command line.
"""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
FENCES_DIR = os.path.join(REPO, "skills", "coordinate", "fences")
SCRIPT = os.path.join(FENCES_DIR, "fences.py")
RULES = os.path.join(FENCES_DIR, "rules.json")
OVERLAY = os.path.join(REPO, "skills", "coordinate", "templates", "worker-settings.json")

spec = importlib.util.spec_from_file_location("fences", SCRIPT)
fences = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fences)

with open(os.path.join(HERE, "cases.json"), encoding="utf-8") as fh:
    CASES = json.load(fh)


def run_cli(*args):
    return subprocess.run([sys.executable, SCRIPT] + list(args),
                          capture_output=True, text=True)


def entries(patterns):
    return [("Bash(%s)" % p, p) for p in patterns]


def verdict_in(overlay, command):
    return fences.evaluate(command,
                           fences.shell_entries(overlay, "allow"),
                           fences.shell_entries(overlay, "deny")).kind


class MatcherConformance(unittest.TestCase):
    """Documented semantics: https://code.claude.com/docs/en/permissions"""

    def test_pattern_matches(self):
        for case in CASES["pattern_matches"]:
            with self.subTest(pattern=case["pattern"], command=case["command"]):
                self.assertEqual(fences.pattern_matches(case["pattern"], case["command"]),
                                 case["match"])

    def test_evaluate(self):
        for case in CASES["evaluate"]:
            with self.subTest(command=case["command"]):
                v = fences.evaluate(case["command"], entries(case["allow"]), entries(case["deny"]))
                self.assertEqual(v.kind, case["verdict"])

    def test_unparsable_is_never_allow(self):
        for case in CASES["evaluate"]:
            try:
                fences.split_compound(case["command"])
            except fences.Unparsable:
                v = fences.evaluate(case["command"], entries(["*"]), [])
                self.assertNotEqual(v.kind, "allow", case["command"])


class RequiredVerdicts(unittest.TestCase):
    """The verdicts the spec requires, held independently of rules.json examples."""

    def overlay(self, profile, params):
        data, root, rules_path = fences.load_rules(RULES)
        return json.loads(fences.render_text(data, root, rules_path, profile, params))

    def assert_verdicts(self, overlay, table):
        for want in ("allow", "deny", "unmatched"):
            for cmd in table.get(want, []):
                with self.subTest(command=cmd, want=want):
                    self.assertEqual(verdict_in(overlay, cmd), want)

    def test_code(self):
        with open(OVERLAY, encoding="utf-8") as fh:
            overlay = json.load(fh)
        table = CASES["required"]["code"]
        self.assert_verdicts(overlay, table)
        data, _, _ = fences.load_rules(RULES)
        for t in data["vars"]["branch_types"]:
            for tmpl in table["push_allow_templates"]:
                cmd = tmpl.replace("{t}", t)
                with self.subTest(command=cmd):
                    self.assertEqual(verdict_in(overlay, cmd), "allow")

    def test_build(self):
        self.assert_verdicts(self.overlay("build", {"repo": "/srv/r", "scratch": "out"}),
                             CASES["required"]["build"])

    def test_doc(self):
        self.assert_verdicts(self.overlay("doc", {"repo": "/srv/r", "folder": "d"}),
                             CASES["required"]["doc"])


class CheckOnRepository(unittest.TestCase):

    def test_check_passes_as_committed(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = fences.main(["check"])
        self.assertEqual(code, 0, buf.getvalue())

    def test_check_cli_exit_zero(self):
        res = run_cli("check")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)


class CheckNegativeCases(unittest.TestCase):
    """Each mutation runs `check --rules` on a temp copy of the skills tree."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fences-test-")
        shutil.copytree(os.path.join(REPO, "skills"), os.path.join(self.tmp, "skills"))
        self.rules = os.path.join(self.tmp, "skills", "coordinate", "fences", "rules.json")
        self.overlay = os.path.join(self.tmp, "skills", "coordinate", "templates", "worker-settings.json")
        with open(self.rules, encoding="utf-8") as fh:
            self.data = json.load(fh)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rule(self, rule_id):
        return [r for r in self.data["rules"] if r["id"] == rule_id][0]

    def save(self):
        with open(self.rules, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2)

    def check(self):
        res = run_cli("check", "--rules", self.rules)
        return res.returncode, res.stdout

    def test_copy_passes_unchanged(self):
        code, out = self.check()
        self.assertEqual(code, 0, out)

    def test_removed_deny_names_rule(self):
        self.rule("no-merge-in")["deny"].remove("git pull *")
        self.save()
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('FENCE no-merge-in [code]: "git pull origin main"', out)
        self.assertIn("expected deny", out)

    def test_removed_force_deny_names_rule(self):
        # The "+refspec" spelling is caught by this one pattern only, so
        # removing it must fail the check and name the rule.
        self.rule("no-force-push")["deny"].remove("git push * +*")
        self.save()
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('FENCE no-force-push [code]: "git push origin +feat/claude/x"', out)

    def test_removed_refspec_deny_names_rule(self):
        self.rule("no-push-refspec")["deny"].remove("git push *:*")
        self.save()
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('FENCE no-push-refspec [code]: "git push origin feat/x:master"', out)

    def test_write_rule_fails_lint(self):
        self.rule("guard")["paths"]["deny"].append("Write(**/.gitignore)")
        self.save()
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('FENCE guard [code,build,doc]: Write rule "Write(**/.gitignore)" never matches', out)

    def test_broken_anchor_fails(self):
        self.rule("no-force-push")["anchor"]["quote"] = "Force-push whenever convenient."
        self.save()
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("FENCE no-force-push [code,build]: anchor quote not found", out)

    def test_hand_edited_overlay_is_stale(self):
        with open(self.overlay, encoding="utf-8") as fh:
            overlay = json.load(fh)
        overlay["permissions"]["allow"].append("Bash(git pull *)")
        with open(self.overlay, "w", encoding="utf-8") as fh:
            json.dump(overlay, fh, indent=2)
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("FENCE overlay [code]", out)
        self.assertIn("stale", out)

    def test_broad_allow_without_reason_fails(self):
        allow = self.rule("build-tools")["allow"]
        allow[allow.index({"pattern": "ls *", "broad": "Directory listing is read-only."})] = "ls *"
        self.save()
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('FENCE build-tools [build]: allow "ls *" is broad', out)

    def test_allow_without_example_fails(self):
        self.rule("pr-flow")["allow"].append("gh pr checks *")
        self.save()
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('FENCE pr-flow [code]: allow "gh pr checks *" has no allow example', out)

    def test_dropped_upstream_push_allow_fails(self):
        self.rule("push-typed-branch")["allow"].remove("git push -u origin {branch_type}/*")
        self.save()
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn('FENCE branch-types [code]: "git push -u origin ci/claude/x" was unmatched', out)


class Render(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="fences-render-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def render(self, *args):
        out = os.path.join(self.tmp, "o-%d.json" % len(os.listdir(self.tmp)))
        res = run_cli("render", *(list(args) + ["--out", out]))
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), out)
        with open(out, "rb") as fh:
            return fh.read()

    def test_doc_render(self):
        repo = os.path.join(self.tmp, "repo")
        raw = self.render("doc", "folder=deliverables/t1", "repo=%s" % repo)
        overlay = json.loads(raw.decode("utf-8"))
        perms = overlay["permissions"]
        self.assertEqual(perms["defaultMode"], "dontAsk")
        expected = "Edit(//%s/deliverables/t1/**)" % fences.to_posix_abs(repo).lstrip("/")
        self.assertEqual(perms["allow"], [expected])
        self.assertIn("Bash(git)", perms["deny"])
        self.assertIn("Bash(git *)", perms["deny"])
        self.assertIn("generated", overlay["//"].lower())
        self.assertIn("rules.json", overlay["//"])

    def test_build_without_scratch_exits_2(self):
        res = run_cli("render", "build", "repo=%s" % self.tmp)
        self.assertEqual(res.returncode, 2)
        self.assertIn("scratch", res.stderr)

    def test_bare_build_names_every_missing_key(self):
        res = run_cli("render", "build")
        self.assertEqual(res.returncode, 2)
        self.assertIn("repo", res.stderr)
        self.assertIn("scratch", res.stderr)

    def test_render_without_out_writes_temp_file(self):
        res = run_cli("render", "code")
        self.assertEqual(res.returncode, 0, res.stderr)
        path = res.stdout.strip()
        try:
            self.assertTrue(os.path.isfile(path))
            self.assertTrue(path.startswith(os.path.realpath(tempfile.gettempdir()))
                            or path.startswith(tempfile.gettempdir()))
        finally:
            shutil.rmtree(os.path.dirname(path), ignore_errors=True)

    def test_folder_outside_repo_exits_2(self):
        res = run_cli("render", "doc", "repo=%s" % self.tmp, "folder=../elsewhere")
        self.assertEqual(res.returncode, 2)
        self.assertIn("folder", res.stderr)

    def test_renders_are_byte_identical(self):
        params = {
            "code": [],
            "build": ["repo=%s" % self.tmp, "scratch=out/s"],
            "doc": ["repo=%s" % self.tmp, "folder=d/t1"],
        }
        for profile, args in params.items():
            with self.subTest(profile=profile):
                self.assertEqual(self.render(profile, *args), self.render(profile, *args))
        with open(OVERLAY, "rb") as fh:
            self.assertEqual(self.render("code"), fh.read())

    def test_build_paths_are_double_slash(self):
        overlay = json.loads(self.render("build", "repo=/srv/r", "scratch=out").decode("utf-8"))
        allow = overlay["permissions"]["allow"]
        self.assertIn("Read(//srv/r/**)", allow)
        self.assertIn("Edit(//srv/r/out/**)", allow)
        self.assertFalse([e for e in allow if e.startswith("Write(")])


class WindowsPaths(unittest.TestCase):

    def test_drive_path(self):
        self.assertEqual(fences.to_posix_abs("C:\\Users\\a"), "/c/Users/a")
        self.assertEqual(fences.rule_path(fences.to_posix_abs("C:\\Users\\a")), "//c/Users/a")
        self.assertEqual(fences.to_posix_abs("D:/work/repo/"), "/d/work/repo")

    def test_relative_to_drive_repo(self):
        data, _, _ = fences.load_rules(RULES)
        got = fences.resolve_params(data, "doc", {"repo": "C:\\Users\\a\\repo",
                                                  "folder": "deliverables\\t1"})
        self.assertEqual(got["folder"], "//c/Users/a/repo/deliverables/t1")
        self.assertEqual(got["repo"], "//c/Users/a/repo")

    def test_escape_from_repo_rejected(self):
        data, _, _ = fences.load_rules(RULES)
        with self.assertRaises(fences.FenceError):
            fences.resolve_params(data, "doc", {"repo": "C:\\r", "folder": "..\\x"})

    def test_unc_rejected(self):
        with self.assertRaises(fences.FenceError):
            fences.to_posix_abs("\\\\server\\share")


class CommittedOverlay(unittest.TestCase):

    def test_no_write_and_all_branch_types(self):
        with open(OVERLAY, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("Write(", text)
        overlay = json.loads(text)
        allow = overlay["permissions"]["allow"]
        self.assertEqual(overlay["permissions"]["defaultMode"], "acceptEdits")
        data, _, _ = fences.load_rules(RULES)
        self.assertEqual(data["vars"]["branch_types"],
                         ["feat", "fix", "refactor", "docs", "test", "chore", "perf", "build", "ci"])
        for t in data["vars"]["branch_types"]:
            for tool in ("Bash", "PowerShell"):
                with self.subTest(type=t, tool=tool):
                    self.assertIn("%s(git push origin %s/*)" % (tool, t), allow)
                    self.assertIn("%s(git push -u origin %s/*)" % (tool, t), allow)

    def test_build_overlay_template_deleted(self):
        path = os.path.join(REPO, "skills", "coordinate", "templates", "worker-settings-build.json")
        self.assertFalse(os.path.exists(path))


if __name__ == "__main__":
    unittest.main()
