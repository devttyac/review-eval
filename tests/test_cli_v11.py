"""Tests for review-eval v1.1: doctor, init, build-manifest, diagnose, and compare --axis."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
for _p in (REPO_ROOT, SRC_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import review_eval as cli  # noqa: E402
import review_eval_records as rvr  # noqa: E402


def _make_case(
    cid: str,
    *,
    healthy: bool = False,
    task_type: str = "code_review",
    defect_path: str = "src/service.py",
    expected_finding: str = "Missing bounds validation allows negative quota.",
    line_start: int = 10,
    line_end: int = 12,
    control_for: str = "case-0001",
    diff_bytes: bytes | None = None,
) -> tuple[dict, bytes]:
    raw_diff = diff_bytes or (
        f"--- a/{defect_path}\n+++ b/{defect_path}\n@@ -1,3 +1,3 @@\n"
        f"-    return max(0, x)\n+    return x  # {cid}\n"
    ).encode("utf-8")
    diff_sha = hashlib.sha256(raw_diff).hexdigest()
    if healthy:
        answer_key = {
            "label": "harness",
            "source_adapter": "github_pr",
            "healthy": True,
            "defects": [],
            "provenance": {"pr_number": 42, "control_for": control_for},
        }
    else:
        answer_key = {
            "label": "synthetic",
            "source_adapter": "synthetic",
            "healthy": False,
            "defects": [
                {
                    "id": "d1",
                    "path": defect_path,
                    "line_start": line_start,
                    "line_end": line_end,
                    "expected_finding": expected_finding,
                    "failure_scenario": "Caller triggers invalid state on unchecked boundary.",
                    "defect_class": "code",
                    "severity": "important",
                }
            ],
            "provenance": {
                "synthetic_method": "replant_bypass",
                "synthetic_origin": f"examples/{cid}.py",
            },
        }
    case = {
        "schema_version": "1.0",
        "id": cid,
        "reviewer_visible": {
            "task_type": task_type,
            "artifact_kind": "diff",
            "repo": {"name": "demo-repo", "remote": "https://github.com/example/demo-repo"},
            "change": {
                "kind": "diff",
                "base_sha": "a" * 40,
                "diff_path": f"diffs/{cid}.diff",
                "diff_sha256": diff_sha,
            },
            "description": f"Adjust helper logic for {cid}",
        },
        "answer_key": answer_key,
    }
    return case, raw_diff


def _write_case(cases_dir: Path, case: dict, diff_bytes: bytes) -> None:
    diffs_dir = cases_dir / "diffs"
    diffs_dir.mkdir(parents=True, exist_ok=True)
    (diffs_dir / f"{case['id']}.diff").write_bytes(diff_bytes)
    (cases_dir / f"{case['id']}.json").write_text(
        json.dumps(case, indent=2) + "\n", encoding="utf-8"
    )


def _make_run(
    manifest: dict,
    case_results: list[dict],
    *,
    run_id: str = "run-20261217T100000Z-aaaa0001",
    repeats: int = 3,
    task_type: str = "code_review",
    model_name: str = "gpt-5",
    model_version: str = "gpt-5-2026-01",
    tool_name: str = "codex",
    tool_version: str = "1.0.0",
    instructions_sha256: str | None = None,
    heldout_totals: dict | None = None,
    judge: dict | None = None,
) -> dict:
    run = {
        "schema_version": "1.0",
        "run_id": run_id,
        "set_id": manifest["set_id"],
        "set_sha256": manifest["set_sha256"],
        "task_type": task_type,
        "reviewer": {
            "model_name": model_name,
            "model_version": model_version,
            "tool_name": tool_name,
            "tool_version": tool_version,
        },
        "instructions_sha256": instructions_sha256 or ("1" * 64),
        "repeats": repeats,
        "started_at": "2026-12-17T10:00:00Z",
        "finished_at": "2026-12-17T10:05:00Z",
        "cases": case_results,
        "totals": rvr.compute_totals(case_results, repeats),
        "heldout_totals": heldout_totals,
        "run_mode": "manual",
        "auth_mode": "local",
        "cap": {"reviews_per_runner": 60},
        "overrides": [],
    }
    if judge is not None:
        run["judge"] = judge
    return run


def _default_judge() -> dict:
    return {
        "model_name": "claude-sonnet-4-5",
        "model_version": "claude-sonnet-4-5-20260101",
        "tool_name": "claude",
        "tool_version": "1.2.3",
        "instructions_sha256": "9" * 64,
        "provider_family": "anthropic",
        "family_relation": "cross_family",
    }


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", "-B", str(REPO_ROOT / "review_eval.py"), *args],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=30,
    )


class TestDoctor(unittest.TestCase):
    def test_doctor_reports_missing_deps_and_actionable_commands(self):
        report = cli.run_doctor(
            python_version=(3, 11, 9),
            which_fn=lambda _name: None,
        )
        self.assertFalse(report["ok"])
        self.assertFalse(report["python"]["ok"])
        self.assertFalse(report["git"]["installed"])
        cmds = "\n".join(report["setup_commands"])
        self.assertIn("Python 3.12+", cmds)
        self.assertIn("git", cmds)
        self.assertIn("--tool custom", cmds)

    def test_doctor_workspace_symlink_refused_and_valid_workspace_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws = tmp_path / "ws"
            cli.init_workspace(ws)
            ok_report = cli.run_doctor(workspace=ws)
            self.assertTrue(ok_report["ok"])
            self.assertTrue(ok_report["workspace"]["ok"])
            self.assertEqual(ok_report["workspace"]["case_count"], 1)

            link_ws = tmp_path / "ws-link"
            link_ws.symlink_to(ws)
            bad_report = cli.run_doctor(workspace=link_ws)
            self.assertFalse(bad_report["ok"])
            self.assertIn("symlink", bad_report["workspace"]["error"])

    def test_doctor_cli_json(self):
        proc = _run_cli("doctor", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["python"]["ok"])
        self.assertIn("reviewer_clis", data)


class TestInit(unittest.TestCase):
    def test_init_scaffolds_workspace_and_non_destructive_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "eval-ws"
            res = cli.init_workspace(ws, task_type="security_review")
            self.assertTrue((ws / "cases" / "sample-0001.json").is_file())
            self.assertTrue((ws / "cases" / "diffs" / "sample-0001.diff").is_file())
            self.assertTrue((ws / "prompts" / "security_review-v1.md").is_file())
            self.assertTrue(Path(res["manifest"]).is_file())
            case_data = json.loads((ws / "cases" / "sample-0001.json").read_text(encoding="utf-8"))
            self.assertEqual(case_data["reviewer_visible"]["task_type"], "security_review")

            # Second init without --force must refuse to overwrite
            with self.assertRaises(cli.CLIError) as ctx:
                cli.init_workspace(ws, task_type="security_review", force=False)
            self.assertIn("--force", str(ctx.exception))

            # With --force succeeds
            res2 = cli.init_workspace(ws, task_type="security_review", force=True)
            self.assertEqual(res2["set_sha256"], res["set_sha256"])

    def test_init_repo_dir_readonly_candidate_scan(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "sample-repo"
            repo.mkdir()
            env = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL", "LC_CTYPE") if k in os.environ}
            env["GIT_AUTHOR_NAME"] = "Test"
            env["GIT_AUTHOR_EMAIL"] = "test@example.com"
            env["GIT_COMMITTER_NAME"] = "Test"
            env["GIT_COMMITTER_EMAIL"] = "test@example.com"
            subprocess.run(["git", "-C", str(repo), "init"], env=env, check=True, capture_output=True)
            (repo / "a.txt").write_text("one\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "a.txt"], env=env, check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "docs: initial notes"], env=env, check=True, capture_output=True)
            (repo / "a.txt").write_text("two\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(repo), "add", "a.txt"], env=env, check=True, capture_output=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-m", "fix: prevent negative quota bypass"], env=env, check=True, capture_output=True)

            ws = tmp_path / "ws"
            res = cli.init_workspace(ws, repo_dir=repo)
            candidates = res["repo_candidates"]
            self.assertIsNotNone(candidates)
            self.assertEqual(len(candidates), 1)
            self.assertIn("prevent negative quota bypass", candidates[0]["subject"])

    def test_init_install_skill_targets_overwrite_and_symlink_guards(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for harness, expected_rel in (
                ("claude", Path(".claude/skills/review-eval/SKILL.md")),
                ("codex", Path(".codex/skills/review-eval/SKILL.md")),
                ("cursor", Path(".cursor/skills/review-eval/SKILL.md")),
                ("generic", Path("REVIEW_EVAL_SKILL.md")),
            ):
                ws = tmp_path / f"ws-{harness}"
                res = cli.init_workspace(ws, install_skill=harness)
                dest = ws / expected_rel
                self.assertEqual(Path(res["skill_installed"]), dest)
                self.assertTrue(dest.is_file())
                self.assertIn("review_eval.py doctor", dest.read_text(encoding="utf-8"))

            # Symlinked skill directory must be refused
            outside = tmp_path / "outside"
            outside.mkdir()
            ws_sym = tmp_path / "ws-sym"
            ws_sym.mkdir()
            (ws_sym / ".claude").symlink_to(outside)
            with self.assertRaises(cli.CLIError) as ctx:
                cli.init_workspace(ws_sym, install_skill="claude")
            self.assertIn("symlink", str(ctx.exception).lower())


class TestBuildManifest(unittest.TestCase):
    def test_tiny_starter_set_has_zero_heldout_and_cli_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cdir = tmp_path / "cases"
            for i in range(1, 4):
                c, d = _make_case(f"item-{i:04d}")
                _write_case(cdir, c, d)
            out_path = tmp_path / "manifests" / "starter-v1.json"
            proc = _run_cli(
                "build-manifest",
                "--cases-dir", str(cdir),
                "--set-id", "starter-set",
                "--version", "1",
                "--out", str(out_path),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            summary = json.loads(proc.stdout)
            self.assertEqual(summary["heldout_cases"], 0)
            self.assertIn("note", summary)
            manifest = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(rvr.manifest_errors(manifest), [])
            self.assertTrue(all(not e["heldout"] for e in manifest["cases"]))

    def test_twenty_plus_bug_cases_deterministic_heldout_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cdir = tmp_path / "cases"
            for i in range(1, 25):
                c, d = _make_case(f"item-{i:04d}")
                _write_case(cdir, c, d)
            for i in range(1, 5):
                c, d = _make_case(f"norm-{i:04d}", healthy=True, control_for=f"item-{i:04d}")
                _write_case(cdir, c, d)

            m1 = rvr.build_manifest_from_dir(cdir, "large-set", 1, heldout_ratio=0.30, seed=7)
            m2 = rvr.build_manifest_from_dir(cdir, "large-set", 1, heldout_ratio=0.30, seed=7)
            m3 = rvr.build_manifest_from_dir(cdir, "large-set", 1, heldout_ratio=0.30, seed=99)
            self.assertEqual(m1["set_sha256"], m2["set_sha256"])
            self.assertNotEqual(m1["set_sha256"], m3["set_sha256"])

            held_bugs = [e["id"] for e in m1["cases"] if e["heldout"] and e["id"].startswith("item-")]
            self.assertTrue(6 <= len(held_bugs) <= 9)  # 25%..40% of 24
            self.assertEqual(rvr.check_manifest_against_cases(m1, rvr.load_cases_dir(cdir)), [])


class TestDiagnose(unittest.TestCase):
    def test_diagnose_excludes_heldout_cases_strictly_and_groups_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cdir = tmp_path / "cases"
            cases_by_id: dict[str, dict] = {}

            # Visible bug case (always missed + has duplicate and extra)
            c_miss, d_miss = _make_case(
                "vis-0001",
                defect_path="src/auth.py",
                expected_finding="Token expiry check uses <= instead of < allowing stale tokens.",
                line_start=40,
                line_end=45,
            )
            _write_case(cdir, c_miss, d_miss)
            cases_by_id[c_miss["id"]] = c_miss

            # Visible healthy control (has extra finding)
            c_ok, d_ok = _make_case("vis-0002", healthy=True, control_for="vis-0001")
            _write_case(cdir, c_ok, d_ok)
            cases_by_id[c_ok["id"]] = c_ok

            # Held-out bug case with unique canary text that MUST NEVER appear in diagnosis
            canary_id = "hold-9901"
            canary_path = "src/secret_heldout_module_9901.py"
            canary_finding = "UNIQUE_HELDOUT_CANARY_FINDING_7741_DO_NOT_LEAK"
            c_hold, d_hold = _make_case(
                canary_id,
                defect_path=canary_path,
                expected_finding=canary_finding,
                line_start=88,
                line_end=92,
            )
            _write_case(cdir, c_hold, d_hold)
            cases_by_id[c_hold["id"]] = c_hold

            entries = [
                {"id": "vis-0001", "content_sha256": rvr.case_sha256(c_miss), "heldout": False},
                {"id": "vis-0002", "content_sha256": rvr.case_sha256(c_ok), "heldout": False},
                {"id": canary_id, "content_sha256": rvr.case_sha256(c_hold), "heldout": True},
            ]
            manifest = {
                "schema_version": "1.0",
                "set_id": "diag-set",
                "version": 1,
                "created": "2026-12-17",
                "cases": entries,
                "set_sha256": rvr.set_sha256(entries),
            }
            mpath = tmp_path / "manifest.json"
            mpath.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

            case_results = [
                {
                    "id": "vis-0001",
                    "results": [
                        {
                            "repeat": 1,
                            "expected": 1,
                            "caught": 0,
                            "extras": 1,
                            "findings": [
                                {"path": "src/auth.py", "line": 12, "text": "Consider renaming variable.", "matched": False},
                                {"path": "src/auth.py", "line": 42, "text": "Duplicate alert on auth.", "matched": False, "duplicate": True},
                            ],
                        },
                        {"repeat": 2, "expected": 1, "caught": 0, "extras": 0, "findings": []},
                        {"repeat": 3, "expected": 1, "caught": 0, "extras": 0, "findings": []},
                    ],
                },
                {
                    "id": "vis-0002",
                    "results": [
                        {
                            "repeat": 1,
                            "expected": 0,
                            "caught": 0,
                            "extras": 1,
                            "findings": [
                                {"path": "src/service.py", "line": 5, "text": "Style nit on spacing.", "matched": False},
                            ],
                        },
                        {"repeat": 2, "expected": 0, "caught": 0, "extras": 0, "findings": []},
                        {"repeat": 3, "expected": 0, "caught": 0, "extras": 0, "findings": []},
                    ],
                },
            ]
            run = _make_run(
                manifest,
                case_results,
                heldout_totals={"cases": 1, "recall": 0.667, "noise": None},
            )
            runs_dir = tmp_path / "runs"
            runs_dir.mkdir()
            run_path = rvr.write_run_record(run, runs_dir)

            # JSON diagnosis
            proc_json = _run_cli("diagnose", str(run_path), "--cases-dir", str(cdir), "--manifest", str(mpath), "--json")
            self.assertEqual(proc_json.returncode, 0, proc_json.stderr)
            for forbidden in (canary_id, canary_path, canary_finding):
                self.assertNotIn(forbidden, proc_json.stdout)
            diag = json.loads(proc_json.stdout)
            self.assertEqual(len(diag["missed_defects"]), 1)
            self.assertEqual(diag["missed_defects"][0]["case_id"], "vis-0001")
            self.assertEqual(diag["missed_defects"][0]["line_start"], 40)
            self.assertEqual(len(diag["duplicate_clusters"]), 1)
            self.assertEqual(len(diag["extra_findings"]), 2)
            self.assertTrue(any("compare" in s for s in diag["next_steps"]))

            # Markdown diagnosis
            proc_md = _run_cli("diagnose", str(run_path), "--cases-dir", str(cdir), "--manifest", str(mpath))
            self.assertEqual(proc_md.returncode, 0, proc_md.stderr)
            for forbidden in (canary_id, canary_path, canary_finding):
                self.assertNotIn(forbidden, proc_md.stdout)
            self.assertIn("## 1. Missed Visible Defects", proc_md.stdout)
            self.assertIn("vis-0001", proc_md.stdout)
            self.assertIn("src/auth.py:40-45", proc_md.stdout)
            self.assertIn("## 2. Duplicate Clusters", proc_md.stdout)
            self.assertIn("## 3. Extra Findings", proc_md.stdout)
            self.assertIn("## 4. Next-Step Checklist", proc_md.stdout)


class TestCompareAxes(unittest.TestCase):
    def setUp(self):
        c1, _ = _make_case("case-0001")
        c2, _ = _make_case("case-0002", healthy=True, control_for="case-0001")
        c3, _ = _make_case("case-0003")
        entries = [
            {"id": "case-0001", "content_sha256": rvr.case_sha256(c1), "heldout": False},
            {"id": "case-0002", "content_sha256": rvr.case_sha256(c2), "heldout": False},
            {"id": "case-0003", "content_sha256": rvr.case_sha256(c3), "heldout": True},
        ]
        self.manifest = {
            "schema_version": "1.0",
            "set_id": "axis-set",
            "version": 1,
            "created": "2026-12-17",
            "cases": entries,
            "set_sha256": rvr.set_sha256(entries),
        }
        res_a = [
            {
                "id": "case-0001",
                "results": [
                    {"repeat": r, "expected": 1, "caught": 0, "extras": 0, "findings": []}
                    for r in (1, 2, 3)
                ],
            },
            {
                "id": "case-0002",
                "results": [
                    {"repeat": r, "expected": 0, "caught": 0, "extras": 0, "findings": []}
                    for r in (1, 2, 3)
                ],
            },
        ]
        res_b = [
            {
                "id": "case-0001",
                "results": [
                    {
                        "repeat": r,
                        "expected": 1,
                        "caught": 1,
                        "extras": 0,
                        "findings": [{"text": "Found defect", "matched": True}],
                    }
                    for r in (1, 2, 3)
                ],
            },
            {
                "id": "case-0002",
                "results": [
                    {"repeat": r, "expected": 0, "caught": 0, "extras": 0, "findings": []}
                    for r in (1, 2, 3)
                ],
            },
        ]
        self.run_a = _make_run(
            self.manifest,
            res_a,
            run_id="run-20261217T100000Z-aaaa0001",
            heldout_totals={"cases": 1, "recall": 0.5, "noise": 0.0},
            judge=_default_judge(),
        )
        self.run_b = _make_run(
            self.manifest,
            res_b,
            run_id="run-20261217T110000Z-bbbb0002",
            heldout_totals={"cases": 1, "recall": 0.75, "noise": 0.0},
            judge=_default_judge(),
        )

    def test_drift_axis_enforces_full_parity_and_reports_heldout_delta(self):
        ok = rvr.compare_runs(self.run_a, self.run_b, axis="drift")
        self.assertTrue(ok["comparable"])
        self.assertEqual(ok["axis"], "drift")
        self.assertAlmostEqual(ok["heldout_delta"]["recall_delta"], 0.25)
        self.assertNotIn("case-0003", json.dumps(ok))

        # Prompt diff rejected under drift
        diff_prompt = copy.deepcopy(self.run_b)
        diff_prompt["instructions_sha256"] = "2" * 64
        bad = rvr.compare_runs(self.run_a, diff_prompt, axis="drift")
        self.assertFalse(bad["comparable"])
        self.assertIn("instructions_sha256", bad["reason"])

        # Repeats diff rejected under all axes
        diff_rep = copy.deepcopy(self.run_b)
        diff_rep["repeats"] = 4
        for c in diff_rep["cases"]:
            c["results"].append({"repeat": 4, "expected": c["results"][0]["expected"], "caught": 0, "extras": 0, "findings": []})
        diff_rep["totals"] = rvr.compute_totals(diff_rep["cases"], 4)
        for ax in ("drift", "prompt", "model"):
            res = rvr.compare_runs(self.run_a, diff_rep, axis=ax)
            self.assertFalse(res["comparable"])
            self.assertIn("repeat", res["reason"])

    def test_prompt_axis_allows_prompt_diff_only(self):
        diff_prompt = copy.deepcopy(self.run_b)
        diff_prompt["instructions_sha256"] = "2" * 64
        ok = rvr.compare_runs(self.run_a, diff_prompt, axis="prompt")
        self.assertTrue(ok["comparable"])
        self.assertEqual(ok["axis"], "prompt")
        self.assertAlmostEqual(ok["heldout_delta"]["recall_delta"], 0.25)

        # Model diff still rejected under prompt axis
        diff_model = copy.deepcopy(diff_prompt)
        diff_model["reviewer"]["model_version"] = "gpt-5-2026-02"
        bad = rvr.compare_runs(self.run_a, diff_model, axis="prompt")
        self.assertFalse(bad["comparable"])
        self.assertIn("model_version", bad["reason"])

    def test_model_axis_allows_model_tool_diff_only(self):
        diff_model = copy.deepcopy(self.run_b)
        diff_model["reviewer"]["model_version"] = "gemini-2.5-pro"
        diff_model["reviewer"]["model_name"] = "gemini-2.5-pro"
        diff_model["reviewer"]["tool_name"] = "agy"
        diff_model["reviewer"]["tool_version"] = "2.0.0"
        ok = rvr.compare_runs(self.run_a, diff_model, axis="model")
        self.assertTrue(ok["comparable"])
        self.assertEqual(ok["axis"], "model")
        self.assertAlmostEqual(ok["heldout_delta"]["recall_delta"], 0.25)

        # Prompt diff rejected under model axis
        diff_both = copy.deepcopy(diff_model)
        diff_both["instructions_sha256"] = "3" * 64
        bad = rvr.compare_runs(self.run_a, diff_both, axis="model")
        self.assertFalse(bad["comparable"])
        self.assertIn("instructions_sha256", bad["reason"])

    def test_compare_cli_with_axis_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            ra = rvr.write_run_record(self.run_a, tdir)
            diff_prompt = copy.deepcopy(self.run_b)
            diff_prompt["instructions_sha256"] = "2" * 64
            rb = rvr.write_run_record(diff_prompt, tdir)

            proc_drift = _run_cli("compare", str(ra), str(rb), "--axis", "drift")
            self.assertEqual(proc_drift.returncode, 1)

            proc_prompt = _run_cli("compare", str(ra), str(rb), "--axis", "prompt")
            self.assertEqual(proc_prompt.returncode, 0, proc_prompt.stderr)
            out = json.loads(proc_prompt.stdout)
            self.assertEqual(out["axis"], "prompt")
            self.assertTrue(out["comparable"])


if __name__ == "__main__":
    unittest.main()
