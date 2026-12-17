#!/usr/bin/env python3
"""Backfill adapter for ``git_trace`` cases (local git diff or stored diff file)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ingest_common as ic  # noqa: E402

_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")
_GIT_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "LC_CTYPE")


def _validate_sha40(value: str, name: str) -> str:
    if not isinstance(value, str) or not _SHA40_RE.match(value):
        raise ic.BackfillError(f"{name} must be a 40-char lowercase hex SHA")
    return value


def extract_git_diff(repo_dir: Path, base_sha: str, head_sha: str) -> bytes:
    """Run ``git diff --no-ext-diff`` with shell=False, validated SHAs, and scrubbed env."""
    repo_path = Path(repo_dir)
    if repo_path.is_symlink() or not repo_path.is_dir():
        raise ic.BackfillError(f"repo_dir missing, not a directory, or symlink: {repo_path}")
    b_sha = _validate_sha40(base_sha, "base_sha")
    h_sha = _validate_sha40(head_sha, "head_sha")
    scrubbed_env = {k: os.environ[k] for k in _GIT_ENV_KEYS if k in os.environ}
    proc = subprocess.run(
        ["git", "-C", str(repo_path), "diff", "--no-ext-diff", f"{b_sha}..{h_sha}", "--"],
        env=scrubbed_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        shell=False,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ic.BackfillError(f"git diff failed for {b_sha}..{h_sha}: {err or 'empty diff'}")
    return proc.stdout


def build_git_trace_case(
    spec: dict,
    *,
    cases_dir: Path | None = None,
    diff_path: Path | None = None,
    repo_dir: Path | None = None,
    dry_run: bool = False,
    overwrite: bool = False,
) -> dict:
    """Build and validate a ``git_trace`` case from a spec dict + diff/git commits."""
    case_id = ic.validate_case_id(str(spec.get("case_id", "")))
    label = str(spec.get("label", "harness")).strip()
    if label not in ("harness", "techpulse"):
        raise ic.BackfillError(f"git_trace label must be 'harness' or 'techpulse', got '{label}'")

    base_sha = _validate_sha40(str(spec.get("base_sha", "")).strip(), "base_sha")
    fix_sha = _validate_sha40(str(spec.get("fix_sha", "")).strip(), "fix_sha")
    head_sha = spec.get("head_sha")
    if head_sha is not None:
        head_sha = _validate_sha40(str(head_sha).strip(), "head_sha")

    diff_bytes: bytes | None = None
    if diff_path is not None:
        diff_bytes = ic.load_diff_bytes(diff_path)
    elif repo_dir is not None and head_sha:
        diff_bytes = extract_git_diff(repo_dir, base_sha, str(head_sha))

    if diff_bytes is not None:
        change: dict[str, object] = {
            "kind": "diff",
            "base_sha": base_sha,
            "diff_path": f"diffs/{case_id}.diff",
            "diff_sha256": ic.sha256_bytes(diff_bytes),
        }
    elif head_sha:
        change = {"kind": "git", "base_sha": base_sha, "head_sha": str(head_sha)}
    else:
        raise ic.BackfillError("git_trace requires either --diff / repo_dir+head_sha or head_sha")

    defect = ic.build_defect(
        defect_id=str(spec.get("defect_id", "d1")),
        path=str(spec["path"]),
        expected_finding=str(spec["expected_finding"]),
        failure_scenario=str(spec["failure_scenario"]),
        defect_class=str(spec.get("defect_class", "code")),
        severity=str(spec.get("severity", "important")),
        line_start=spec.get("line_start"),
        line_end=spec.get("line_end"),
        section=spec.get("section"),
    )

    provenance: dict[str, object] = {
        "fix_sha": fix_sha,
        "confidence": str(spec.get("confidence", "certain")),
        "reviewer_that_missed": str(
            spec.get("reviewer_that_missed", "unknown: git history records no review of this change")
        ),
    }
    if spec.get("notes"):
        provenance["notes"] = str(spec["notes"])

    visible: dict[str, object] = {
        "task_type": str(spec.get("task_type", "code_review")),
        "artifact_kind": str(spec.get("artifact_kind", "diff")),
        "repo": {"name": str(spec.get("repo", "example-repo")), "remote": spec.get("remote")},
        "change": change,
    }
    if spec.get("description"):
        visible["description"] = str(spec["description"])

    case = {
        "schema_version": "1.0",
        "id": case_id,
        "reviewer_visible": visible,
        "answer_key": {
            "label": label,
            "source_adapter": "git_trace",
            "healthy": False,
            "defects": [defect],
            "provenance": provenance,
        },
    }

    if cases_dir is not None:
        ic.validate_and_write_case(
            case,
            cases_dir,
            diff_bytes=diff_bytes,
            dry_run=dry_run,
            overwrite=overwrite,
        )
    else:
        errs = ic.rvc.validate_case(case)
        if errs:
            raise ic.BackfillError("; ".join(errs))
    return case


def _main(argv: list[str]) -> int:
    opts: dict[str, str] = {}
    dry_run = False
    overwrite = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--dry-run":
            dry_run = True
            i += 1
        elif arg == "--overwrite":
            overwrite = True
            i += 1
        elif arg in ("--spec", "--cases-dir", "--diff", "--repo-dir"):
            if i + 1 >= len(argv):
                print("usage: ingest_git_trace.py --spec FILE --cases-dir DIR [--diff FILE | --repo-dir DIR] [--dry-run] [--overwrite]", file=sys.stderr)
                return 2
            opts[arg] = argv[i + 1]
            i += 2
        else:
            print(f"unknown argument: {arg}", file=sys.stderr)
            return 2

    if "--spec" not in opts or "--cases-dir" not in opts:
        print("usage: ingest_git_trace.py --spec FILE --cases-dir DIR [--diff FILE | --repo-dir DIR] [--dry-run] [--overwrite]", file=sys.stderr)
        return 2

    try:
        spec_path = Path(opts["--spec"])
        if spec_path.is_symlink() or not spec_path.is_file():
            raise ic.BackfillError(f"spec file missing or symlink: {spec_path}")
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        case = build_git_trace_case(
            spec,
            cases_dir=Path(opts["--cases-dir"]),
            diff_path=Path(opts["--diff"]) if "--diff" in opts else None,
            repo_dir=Path(opts["--repo-dir"]) if "--repo-dir" in opts else None,
            dry_run=dry_run,
            overwrite=overwrite,
        )
    except (ic.BackfillError, KeyError, json.JSONDecodeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({"id": case["id"], "source_adapter": "git_trace", "dry_run": dry_run}))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
