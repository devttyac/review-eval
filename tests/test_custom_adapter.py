#!/usr/bin/env python3
"""Unit tests for CustomCLIAdapter, CustomCLIJudgeAdapter, and custom CLI validation.

Runs under ``python3 -I -B``.
"""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import review_eval_adapters as rva  # noqa: E402
import review_eval_case as rvc  # noqa: E402
import review_eval_judge as rvj  # noqa: E402
import review_eval_records as rvr  # noqa: E402
import review_eval_runner as rvrun  # noqa: E402


def _sample_view() -> dict:
    case = json.loads((ROOT / "cases" / "sample-0001.json").read_text(encoding="utf-8"))
    return rvc.reviewer_view(case)


class TestCustomCommandValidation(unittest.TestCase):
    def test_valid_stdin_and_argv_templates(self):
        self.assertEqual(rva.validate_custom_command(["my-cli", "--json"]), ["my-cli", "--json"])
        self.assertEqual(
            rva.validate_custom_command(["/usr/local/bin/my-cli", "--prompt", "{PROMPT}"]),
            ["/usr/local/bin/my-cli", "--prompt", "{PROMPT}"],
        )
        self.assertEqual(
            rva.validate_custom_command(["python3", "/opt/reviewer/wrapper.py"]),
            ["python3", "/opt/reviewer/wrapper.py"],
        )

    def test_rejects_shells_and_wrappers(self):
        for bad in (
            ["sh", "-c", "echo ok"],
            ["/bin/bash", "-lc", "cat"],
            ["zsh", "-c", "true"],
            ["cmd.exe", "/c", "dir"],
            ["pwsh", "-Command", "Get-ChildItem"],
            ["sudo", "my-cli"],
            ["env", "my-cli"],
            ["xargs", "my-cli"],
            ["eval", "my-cli"],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    rva.validate_custom_command(bad)

    def test_rejects_inline_interpreter_eval_flags(self):
        for bad in (
            ["python3", "-c", "print(1)"],
            ["/usr/bin/python3.12", "-c", "print(1)"],
            ["node", "-e", "console.log(1)"],
            ["node", "--eval=1+1"],
            ["ruby", "-e", "puts 1"],
            ["perl", "-e", "print 1"],
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    rva.validate_custom_command(bad)

    def test_rejects_malformed_prompt_tokens_and_controls(self):
        for bad in (
            [],
            ["my cli", "--json"],
            ["{PROMPT}"],
            ["my-cli", "--prompt={PROMPT}"],
            ["my-cli", "{PROMPT}", "{PROMPT}"],
            ["my-cli", "bad\x00arg"],
            ["my-cli", "bad\narg"],
            ["my-cli"] + ["--arg"] * rva.MAX_CUSTOM_CMD_ARGS,
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    rva.validate_custom_command(bad)

    def test_parse_custom_command_args_variants(self):
        self.assertEqual(
            rva.parse_custom_command_args(custom_cmd_json='["my-cli", "--json"]'),
            ["my-cli", "--json"],
        )
        self.assertEqual(
            rva.parse_custom_command_args(custom_args=["my-cli", "--prompt", "{PROMPT}"]),
            ["my-cli", "--prompt", "{PROMPT}"],
        )
        with self.assertRaises(ValueError):
            rva.parse_custom_command_args()
        with self.assertRaises(ValueError):
            rva.parse_custom_command_args(custom_cmd_json='["my-cli"]', custom_args=["my-cli"])
        with self.assertRaises(ValueError):
            rva.parse_custom_command_args(custom_cmd_json='{"not": "a list"}')
        with self.assertRaises(ValueError):
            rva.parse_custom_command_args(custom_cmd_json="not-json")


class TestCustomCLIAdapter(unittest.TestCase):
    def test_stdin_mode_scrubbed_env_and_findings_parsing(self):
        calls: list[dict] = []

        def fake_run(cmd, **kwargs):
            calls.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
            if cmd[-1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="my-cli 2.1.0\n", stderr="")
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({"findings": [{"path": "src/quota_guard.py", "line": 2, "text": "Zero limit bug."}]}),
                stderr="",
            )

        adapter = rva.get_adapter(
            "custom",
            command=["my-cli", "review", "--format", "json"],
            model_version="deepseek-r1",
            timeout_sec=30,
            runner=fake_run,
        )
        self.assertIsInstance(adapter, rva.CustomCLIAdapter)
        self.assertTrue(adapter.prompt_via_stdin)

        env_in = {
            "PATH": "/usr/bin",
            "HOME": "/tmp/home",
            "OPENAI_API_KEY": "sk-secret",
            "DEEPSEEK_API_KEY": "ds-secret",
            "UNRELATED_SECRET": "must-not-leak",
        }
        res = adapter.review(
            _sample_view(),
            Path("/tmp"),
            "Review carefully.",
            source_env=env_in,
            auth_mode="local",
        )
        self.assertIsNone(res.error)
        self.assertEqual(len(res.findings), 1)
        self.assertEqual(res.identity.tool_name, "custom")
        self.assertEqual(res.identity.tool_version, "my-cli 2.1.0")
        self.assertEqual(res.identity.model_version, "deepseek-r1")

        review_call = calls[-1]
        self.assertEqual(review_call["cmd"], ["my-cli", "review", "--format", "json"])
        self.assertFalse(review_call["kwargs"]["shell"])
        self.assertIn("Review carefully.", review_call["kwargs"]["input"])
        passed_env = review_call["kwargs"]["env"]
        self.assertNotIn("UNRELATED_SECRET", passed_env)
        self.assertNotIn("OPENAI_API_KEY", passed_env)
        self.assertNotIn("DEEPSEEK_API_KEY", passed_env)

        # In api_key mode, allowlisted provider keys pass while unrelated secrets remain scrubbed.
        adapter.review(
            _sample_view(),
            Path("/tmp"),
            "Review carefully.",
            source_env=env_in,
            auth_mode="api_key",
        )
        api_env = calls[-1]["kwargs"]["env"]
        self.assertEqual(api_env.get("DEEPSEEK_API_KEY"), "ds-secret")
        self.assertNotIn("UNRELATED_SECRET", api_env)

    def test_argv_prompt_token_and_linux_128kb_preflight(self):
        captured: list[dict] = []

        def fake_run(cmd, **kwargs):
            captured.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
            if cmd[-1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="custom-bin 1.0\n", stderr="")
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout='{"findings": []}',
                stderr="",
            )

        adapter = rva.CustomCLIAdapter(
            command=["custom-bin", "--prompt", "{PROMPT}", "--json"],
            model_version="llama-3.3-70b",
            runner=fake_run,
        )
        self.assertFalse(adapter.prompt_via_stdin)
        res = adapter.review(_sample_view(), Path("/tmp"), "Check diff.")
        self.assertIsNone(res.error)
        review_call = captured[-1]
        self.assertEqual(review_call["cmd"][0], "custom-bin")
        self.assertEqual(review_call["cmd"][1], "--prompt")
        self.assertIn("Check diff.", review_call["cmd"][2])
        self.assertEqual(review_call["cmd"][3], "--json")
        self.assertEqual(review_call["kwargs"].get("stdin"), subprocess.DEVNULL)

        # Oversized prompt triggers 128 KB Linux preflight before subprocess execution.
        calls_before = len(captured)
        huge_artifact = "x" * (130 * 1024)
        with mock.patch.object(sys, "platform", "linux"):
            res_huge = adapter.review(_sample_view(), Path("/tmp"), "Check diff.", artifact_text=huge_artifact)
        self.assertIsNotNone(res_huge.error)
        self.assertIn("128 KB", res_huge.error)
        # Only --version ran; the review subprocess was never spawned.
        self.assertEqual(len(captured), calls_before + 1)

    def test_timeout_bounds_enforced(self):
        with self.assertRaises(ValueError):
            rva.CustomCLIAdapter(command=["my-cli"], timeout_sec=5)
        with self.assertRaises(ValueError):
            rva.CustomCLIAdapter(command=["my-cli"], timeout_sec=5000)


class TestCustomCLIJudgeAdapter(unittest.TestCase):
    def test_judge_stdin_and_argv_and_cross_family(self):
        captured: list[dict] = []

        def fake_run(cmd, **kwargs):
            captured.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
            if cmd[-1] == "--version":
                return subprocess.CompletedProcess(cmd, 0, stdout="judge-cli 1.2\n", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout='{"verdict": "matched"}', stderr="")

        judge = rvj.get_judge_adapter(
            "custom",
            command=["judge-cli", "--prompt", "{PROMPT}"],
            model_version="mistral-large",
            runner=fake_run,
        )
        self.assertIsInstance(judge, rvj.CustomCLIJudgeAdapter)
        self.assertEqual(judge.provider_family, "mistral")
        self.assertFalse(judge.prompt_via_stdin)

        finding = {"text": "Zero limit returns zero instead of raising."}
        defect = {
            "id": "d1",
            "path": "src/quota_guard.py",
            "expected_finding": "Zero limit returns zero.",
            "failure_scenario": "Caller passes 0.",
            "defect_class": "code",
            "severity": "important",
        }
        verdict = judge.judge(finding, defect)
        self.assertEqual(verdict, "matched")
        self.assertEqual(captured[-1]["cmd"][0], "judge-cli")
        self.assertEqual(captured[-1]["cmd"][1], "--prompt")
        self.assertIn("Zero limit returns zero", captured[-1]["cmd"][2])
        self.assertFalse(captured[-1]["kwargs"]["shell"])

        # Unknown family without --judge-family fails closed.
        with self.assertRaises(rvj.CrossFamilyError):
            rvj.CustomCLIJudgeAdapter(command=["judge-cli"], model_version="mystery-model-9", runner=fake_run)

        # Explicit provider_family works for unknown model names.
        custom_fam_judge = rvj.CustomCLIJudgeAdapter(
            command=["judge-cli"],
            model_version="mystery-model-9",
            provider_family="acme-llm",
            runner=fake_run,
        )
        self.assertEqual(custom_fam_judge.provider_family, "acme-llm")

    def test_runner_and_judge_cli_end_to_end_with_custom_python_wrapper(self):
        with tempfile.TemporaryDirectory(prefix="review-eval-custom-e2e-") as tmp:
            root = Path(tmp)
            staging_dir = root / "staging"
            runs_dir = root / "runs"
            cases_dir = ROOT / "cases"
            sample_case = json.loads((cases_dir / "sample-0001.json").read_text(encoding="utf-8"))

            manifest_entries = [
                {"id": sample_case["id"], "content_sha256": rvr.case_sha256(sample_case), "heldout": False}
            ]
            manifest = {
                "schema_version": "1.0",
                "set_id": "custom-e2e-set",
                "version": 1,
                "created": "2026-12-17",
                "set_sha256": rvr.set_sha256(manifest_entries),
                "cases": manifest_entries,
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            reviewer_script = root / "fake_reviewer.py"
            reviewer_script.write_text(
                "import json, sys\n"
                "if '--version' in sys.argv:\n"
                "    print('fake-reviewer 1.0')\n"
                "    sys.exit(0)\n"
                "_ = sys.stdin.read()\n"
                "print(json.dumps({'findings': [{'path': 'src/quota_guard.py', 'line': 2, 'text': 'Zero limit accepted.'}]}))\n",
                encoding="utf-8",
            )
            judge_script = root / "fake_judge.py"
            judge_script.write_text(
                "import sys\n"
                "if '--version' in sys.argv:\n"
                "    print('fake-judge 1.0')\n"
                "    sys.exit(0)\n"
                "_ = sys.stdin.read()\n"
                "print('matched')\n",
                encoding="utf-8",
            )

            with contextlib.redirect_stdout(io.StringIO()):
                rc_run = rvrun._main(
                    [
                        "--tool",
                        "custom",
                        "--custom-cmd-json",
                        json.dumps([sys.executable, str(reviewer_script)]),
                        "--model",
                        "deepseek-r1",
                        "--cases-dir",
                        str(cases_dir),
                        "--staging-dir",
                        str(staging_dir),
                        "--manifest",
                        str(manifest_path),
                        "--repeats",
                        "3",
                        "--timeout",
                        "30",
                    ]
                )
            self.assertEqual(rc_run, 0)
            staging_files = list(staging_dir.glob("*.staging.json"))
            self.assertEqual(len(staging_files), 1)

            with contextlib.redirect_stdout(io.StringIO()):
                rc_judge = rvj._main(
                    [
                        "--staging",
                        str(staging_files[0]),
                        "--manifest",
                        str(manifest_path),
                        "--cases-dir",
                        str(cases_dir),
                        "--runs-dir",
                        str(runs_dir),
                        "--judge-tool",
                        "custom",
                        "--custom-arg",
                        sys.executable,
                        "--custom-arg",
                        str(judge_script),
                        "--judge-model",
                        "mistral-large",
                        "--timeout",
                        "30",
                    ]
                )
            self.assertEqual(rc_judge, 0)
            run_files = list(runs_dir.glob("run-*.json"))
            self.assertEqual(len(run_files), 1)
            run_record = json.loads(run_files[0].read_text(encoding="utf-8"))
            self.assertEqual(run_record["reviewer"]["tool_name"], "custom")
            self.assertEqual(run_record["judge"]["tool_name"], "custom")
            self.assertEqual(run_record["judge"]["family_relation"], "cross_family")
            self.assertEqual(run_record["totals"]["recall"], 1.0)

    def test_cli_rejects_custom_flags_on_non_custom_tool_and_shell_cmds(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(
                rvrun._main(
                    [
                        "--tool",
                        "mock",
                        "--custom-cmd-json",
                        '["my-cli"]',
                        "--cases-dir",
                        str(ROOT / "cases"),
                        "--staging-dir",
                        "/tmp",
                        "--case",
                        str(ROOT / "cases" / "sample-0001.json"),
                    ]
                ),
                2,
            )
            self.assertEqual(
                rvrun._main(
                    [
                        "--tool",
                        "custom",
                        "--custom-cmd-json",
                        '["sh", "-c", "echo {}"]',
                        "--cases-dir",
                        str(ROOT / "cases"),
                        "--staging-dir",
                        "/tmp",
                        "--case",
                        str(ROOT / "cases" / "sample-0001.json"),
                    ]
                ),
                1,
            )


if __name__ == "__main__":
    unittest.main()
