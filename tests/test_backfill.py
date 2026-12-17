#!/usr/bin/env python3
"""Unit tests for backfill/ source adapters (purely synthetic fixtures).

Run: ``python3 -I -B tests/test_backfill.py``
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
BACKFILL = ROOT / "backfill"
for _p in (SRC, BACKFILL):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import ingest_common as ic  # noqa: E402
import ingest_git_trace as igt  # noqa: E402
import ingest_github_pr as igpr  # noqa: E402
import ingest_retrospective as iret  # noqa: E402
import ingest_synthetic as isyn  # noqa: E402
import review_eval_case as rvc  # noqa: E402


SAMPLE_DIFF = (
    "diff --git a/src/quota_guard.py b/src/quota_guard.py\n"
    "--- a/src/quota_guard.py\n"
    "+++ b/src/quota_guard.py\n"
    "@@ -1,3 +1,3 @@\n"
    "-if limit <= 0:\n"
    "+if limit < 0:\n"
    "     raise ValueError('bad limit')\n"
)


class TestRetrospectiveIngestion(unittest.TestCase):
    def _base_record(self, **overrides):
        rec = {
            "case_id": "synth-alpha-0001",
            "review_miss": "yes",
            "review_type": "code_review",
            "repo": "example-service",
            "base_sha": "1" * 40,
            "path_line": "src/quota_guard.py:12",
            "defect_class": "code",
            "expected_finding": "Boundary check allows zero limit instead of rejecting non-positive inputs.",
            "failure_scenario": "Passing zero passes validation and runs unbounded.",
            "retro_file": "notes/sample-postmortem.md",
            "reviewer_that_missed": "prior-code-review",
            "confidence": "certain",
            "description": "Adjust limit validation boundary",
        }
        rec.update(overrides)
        return rec

    def test_valid_retrospective_with_diff_and_important_severity(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diff_file = root / "input.diff"
            diff_file.write_text(SAMPLE_DIFF, encoding="utf-8")
            cases_dir = root / "cases"
            case = iret.build_retrospective_case(
                self._base_record(),
                cases_dir=cases_dir,
                diff_path=diff_file,
            )
            self.assertEqual(case["answer_key"]["source_adapter"], "retrospective")
            self.assertEqual(case["answer_key"]["defects"][0]["severity"], "important")
            self.assertEqual(case["reviewer_visible"]["artifact_kind"], "diff")
            self.assertEqual(rvc.validate_case(case), [])
            self.assertEqual(rvc.check_stored_file(case, cases_dir), [])
            self.assertTrue((cases_dir / "synth-alpha-0001.json").is_file())
            self.assertTrue((cases_dir / "diffs" / "synth-alpha-0001.diff").is_file())

    def test_frontmatter_parser_and_dry_run(self):
        meta = iret.parse_frontmatter(
            '---\nreview_miss: "yes"\nreview_type: code_review\nreviewer_that_missed: "prior-review"\nconfidence: certain\n---\n\n# Body\n'
        )
        self.assertEqual(meta["review_miss"], "yes")
        self.assertEqual(meta["review_type"], "code_review")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diff_file = root / "input.diff"
            diff_file.write_text(SAMPLE_DIFF, encoding="utf-8")
            cases_dir = root / "cases"
            iret.build_retrospective_case(
                self._base_record(),
                cases_dir=cases_dir,
                diff_path=diff_file,
                dry_run=True,
            )
            self.assertFalse(cases_dir.exists())

    def test_skips_non_miss_and_unsupported_review_type(self):
        with self.assertRaises(ic.BackfillError) as ctx1:
            iret.build_retrospective_case(self._base_record(review_miss="no", head_sha="2" * 40))
        self.assertIn("skipped:", str(ctx1.exception))

        for bad_type in ("other", "Bad Case", "../x", "a"):
            with self.subTest(review_type=bad_type):
                with self.assertRaises(ic.BackfillError) as ctx2:
                    iret.build_retrospective_case(self._base_record(review_type=bad_type, head_sha="2" * 40))
                self.assertIn("skipped:", str(ctx2.exception))

        custom_case = iret.build_retrospective_case(
            self._base_record(review_type="sql_review", head_sha="2" * 40)
        )
        self.assertEqual(custom_case["reviewer_visible"]["task_type"], "sql_review")
        self.assertEqual(rvc.validate_case(custom_case), [])

    def test_ambiguous_artifact_kind_refuses_to_guess(self):
        with self.assertRaises(ic.BackfillError) as ctx:
            iret.build_retrospective_case(
                self._base_record(
                    review_type="doc_review",
                    defect_class="process",
                    path_line="docs/notes.md",
                    section="Overview",
                    head_sha="2" * 40,
                )
            )
        self.assertIn("ambiguous artifact_kind", str(ctx.exception))


class TestGitTraceGithubPrSyntheticAdapters(unittest.TestCase):
    def test_git_trace_local_repo_and_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", str(repo)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test User"], check=True)

            target = repo / "src" / "guard.py"
            target.parent.mkdir(parents=True)
            target.write_text("def ok(x):\n    return x > 0\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "base"], check=True, capture_output=True)
            base_sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

            target.write_text("def ok(x):\n    return x >= 0\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "commit", "-am", "relax guard"], check=True, capture_output=True)
            head_sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

            spec_path = root / "spec.json"
            spec_path.write_text(
                json.dumps(
                    {
                        "case_id": "synth-trace-0001",
                        "label": "harness",
                        "repo": "example-repo",
                        "base_sha": base_sha,
                        "head_sha": head_sha,
                        "fix_sha": "f" * 40,
                        "path": "src/guard.py",
                        "line_start": 2,
                        "line_end": 2,
                        "expected_finding": "Guard allows zero instead of requiring strictly positive values.",
                        "failure_scenario": "Passing zero bypasses the positive check.",
                        "description": "Update guard threshold",
                    }
                ),
                encoding="utf-8",
            )
            cases_dir = root / "cases"
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    str(BACKFILL / "ingest_git_trace.py"),
                    "--spec",
                    str(spec_path),
                    "--cases-dir",
                    str(cases_dir),
                    "--repo-dir",
                    str(repo),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            case = json.loads((cases_dir / "synth-trace-0001.json").read_text(encoding="utf-8"))
            self.assertEqual(case["answer_key"]["source_adapter"], "git_trace")
            self.assertEqual(rvc.validate_case(case), [])
            self.assertEqual(rvc.check_stored_file(case, cases_dir), [])

    def test_github_pr_bug_and_healthy_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diff_file = root / "pr.diff"
            diff_file.write_text(SAMPLE_DIFF, encoding="utf-8")
            cases_dir = root / "cases"

            bug_case = igpr.build_github_pr_case(
                {
                    "case_id": "synth-pr-0001",
                    "label": "techpulse",
                    "repo": "example-service",
                    "remote": "https://github.com/example/example-service",
                    "pr_number": 42,
                    "fix_pr_number": 43,
                    "base_sha": "1" * 40,
                    "path": "src/quota_guard.py",
                    "line_start": 1,
                    "line_end": 3,
                    "expected_finding": "Zero limit passes validation instead of raising ValueError.",
                    "failure_scenario": "Limit of 0 proceeds unchecked.",
                    "description": "Allow zero limit in quota guard",
                },
                cases_dir=cases_dir,
                diff_path=diff_file,
            )
            self.assertEqual(bug_case["answer_key"]["source_adapter"], "github_pr")
            self.assertFalse(bug_case["answer_key"]["healthy"])
            self.assertEqual(rvc.validate_case(bug_case), [])

            healthy_case = igpr.build_github_pr_case(
                {
                    "case_id": "synth-pr-0002",
                    "label": "techpulse",
                    "healthy": True,
                    "control_for": "synth-pr-0001",
                    "repo": "example-service",
                    "remote": "https://github.com/example/example-service",
                    "pr_number": 44,
                    "base_sha": "1" * 40,
                    "head_sha": "2" * 40,
                    "description": "Add helper docstrings",
                },
                cases_dir=cases_dir,
            )
            self.assertTrue(healthy_case["answer_key"]["healthy"])
            self.assertEqual(healthy_case["answer_key"]["defects"], [])
            self.assertEqual(rvc.validate_case(healthy_case), [])

    def test_synthetic_adapter_rejects_path_leak_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            diff_file = root / "syn.diff"
            diff_file.write_text(SAMPLE_DIFF, encoding="utf-8")
            cases_dir = root / "cases"

            good = isyn.build_synthetic_case(
                {
                    "case_id": "synth-beta-0001",
                    "repo": "example-service",
                    "base_sha": "1" * 40,
                    "synthetic_method": "replant_bypass",
                    "synthetic_origin": "Planted off-by-one boundary reversal from quota lesson.",
                    "path": "src/quota_guard.py",
                    "line_start": 1,
                    "line_end": 3,
                    "expected_finding": "Zero limit bypasses validation when <= becomes <.",
                    "failure_scenario": "Passing limit=0 skips ValueError.",
                    "description": "Adjust guard comparison",
                },
                cases_dir=cases_dir,
                diff_path=diff_file,
            )
            self.assertEqual(rvc.validate_case(good), [])

            # Refuses overwrite by default.
            with self.assertRaises(ic.BackfillError) as ctx_ow:
                isyn.build_synthetic_case(
                    {
                        "case_id": "synth-beta-0001",
                        "repo": "example-service",
                        "base_sha": "1" * 40,
                        "synthetic_method": "replant_bypass",
                        "synthetic_origin": "Planted off-by-one boundary reversal from quota lesson.",
                        "path": "src/quota_guard.py",
                        "line_start": 1,
                        "line_end": 3,
                        "expected_finding": "Zero limit bypasses validation when <= becomes <.",
                        "failure_scenario": "Passing limit=0 skips ValueError.",
                        "description": "Adjust guard comparison",
                    },
                    cases_dir=cases_dir,
                    diff_path=diff_file,
                )
            self.assertIn("refusing to overwrite", str(ctx_ow.exception))

            # Rejects leak when synthetic_origin appears in description.
            with self.assertRaises(ic.BackfillError):
                isyn.build_synthetic_case(
                    {
                        "case_id": "synth-beta-0002",
                        "repo": "example-service",
                        "base_sha": "1" * 40,
                        "head_sha": "2" * 40,
                        "synthetic_method": "remove_fix",
                        "synthetic_origin": "reverted guard fix from lesson seven",
                        "path": "src/quota_guard.py",
                        "line_start": 1,
                        "line_end": 3,
                        "expected_finding": "Zero limit bypasses validation when <= becomes <.",
                        "failure_scenario": "Passing limit=0 skips ValueError.",
                        "description": "reverted guard fix from lesson seven",
                    }
                )

            # Rejects symlink input diff.
            link_diff = root / "link.diff"
            link_diff.symlink_to(diff_file)
            with self.assertRaises(ic.BackfillError):
                isyn.build_synthetic_case(
                    {
                        "case_id": "synth-beta-0003",
                        "repo": "example-service",
                        "base_sha": "1" * 40,
                        "synthetic_method": "remove_fix",
                        "synthetic_origin": "Planted boundary regression.",
                        "path": "src/quota_guard.py",
                        "line_start": 1,
                        "line_end": 3,
                        "expected_finding": "Zero limit bypasses validation.",
                        "failure_scenario": "Passing limit=0 skips ValueError.",
                    },
                    cases_dir=cases_dir,
                    diff_path=link_diff,
                )

    def test_security_hardening_git_option_injection_relative_symlink_and_diff_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # D2-PI-03: reject git CLI option injection in base_sha / head_sha.
            with self.assertRaises(ic.BackfillError):
                igt.extract_git_diff(root, "--output=/tmp/pwn", "1" * 40)

            # D2-PI-05: reject symlinked diffs/ dir even when cases_dir is a relative Path.
            outside_dir = root / "outside"
            outside_dir.mkdir()
            rel_cases = Path("rel_cases")
            orig_cwd = Path.cwd()
            try:
                import os

                os.chdir(root)
                (root / "rel_cases").mkdir()
                (root / "rel_cases" / "diffs").symlink_to(outside_dir)
                diff_src = root / "src.diff"
                diff_src.write_text(SAMPLE_DIFF, encoding="utf-8")
                with self.assertRaises(ic.BackfillError) as ctx_sym:
                    isyn.build_synthetic_case(
                        {
                            "case_id": "synth-beta-0004",
                            "repo": "example-service",
                            "base_sha": "1" * 40,
                            "synthetic_method": "remove_fix",
                            "synthetic_origin": "Planted boundary regression.",
                            "path": "src/quota_guard.py",
                            "line_start": 1,
                            "line_end": 3,
                            "expected_finding": "Zero limit bypasses validation.",
                            "failure_scenario": "Passing limit=0 skips ValueError.",
                        },
                        cases_dir=rel_cases,
                        diff_path=diff_src,
                    )
                self.assertIn("symlink", str(ctx_sym.exception))
            finally:
                os.chdir(orig_cwd)

            # D6-01: reject stored diff containing secret-shaped string.
            secret_diff = root / "secret.diff"
            fake_sk = "sk-" + "testsecretvalue1234567890abcdef"
            secret_diff.write_text(f"+API_KEY = '{fake_sk}'\n", encoding="utf-8")
            with self.assertRaises(ic.BackfillError) as ctx_sec:
                isyn.build_synthetic_case(
                    {
                        "case_id": "synth-beta-0005",
                        "repo": "example-service",
                        "base_sha": "1" * 40,
                        "synthetic_method": "remove_fix",
                        "synthetic_origin": "Planted boundary regression.",
                        "path": "src/quota_guard.py",
                        "line_start": 1,
                        "line_end": 3,
                        "expected_finding": "Zero limit bypasses validation.",
                        "failure_scenario": "Passing limit=0 skips ValueError.",
                    },
                    cases_dir=root / "clean_cases",
                    diff_path=secret_diff,
                )
            self.assertIn("secret", str(ctx_sec.exception))


if __name__ == "__main__":
    unittest.main()
