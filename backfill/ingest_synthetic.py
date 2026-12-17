#!/usr/bin/env python3
"""Backfill adapter for ``synthetic`` planted-defect cases."""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ingest_common as ic  # noqa: E402


def build_synthetic_case(
    spec: dict,
    *,
    cases_dir: Path | None = None,
    diff_path: Path | None = None,
    dry_run: bool = False,
    overwrite: bool = False,
) -> dict:
    """Build and validate a ``synthetic`` planted-defect case (never healthy)."""
    case_id = ic.validate_case_id(str(spec.get("case_id", "")))
    method = str(spec.get("synthetic_method", "")).strip()
    origin = str(spec.get("synthetic_origin", ""))
    if method not in ("replant_bypass", "remove_fix"):
        raise ic.BackfillError("synthetic_method must be 'replant_bypass' or 'remove_fix'")
    if not origin.strip() or "\n" in origin or "\r" in origin:
        raise ic.BackfillError("synthetic_origin must be one non-blank line of text")

    base_sha = str(spec.get("base_sha", "")).strip()
    head_sha = spec.get("head_sha")
    diff_bytes = ic.load_diff_bytes(diff_path) if diff_path is not None else None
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
        raise ic.BackfillError("synthetic case requires either --diff or head_sha")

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
        "synthetic_method": method,
        "synthetic_origin": origin,
    }
    if spec.get("fix_sha"):
        provenance["fix_sha"] = str(spec["fix_sha"])
    if spec.get("confidence"):
        provenance["confidence"] = str(spec["confidence"])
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
            "label": "synthetic",
            "source_adapter": "synthetic",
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
        elif arg in ("--spec", "--cases-dir", "--diff"):
            if i + 1 >= len(argv):
                print("usage: ingest_synthetic.py --spec FILE --cases-dir DIR [--diff FILE] [--dry-run] [--overwrite]", file=sys.stderr)
                return 2
            opts[arg] = argv[i + 1]
            i += 2
        else:
            print(f"unknown argument: {arg}", file=sys.stderr)
            return 2

    if "--spec" not in opts or "--cases-dir" not in opts:
        print("usage: ingest_synthetic.py --spec FILE --cases-dir DIR [--diff FILE] [--dry-run] [--overwrite]", file=sys.stderr)
        return 2

    try:
        spec_path = Path(opts["--spec"])
        if spec_path.is_symlink() or not spec_path.is_file():
            raise ic.BackfillError(f"spec file missing or symlink: {spec_path}")
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        case = build_synthetic_case(
            spec,
            cases_dir=Path(opts["--cases-dir"]),
            diff_path=Path(opts["--diff"]) if "--diff" in opts else None,
            dry_run=dry_run,
            overwrite=overwrite,
        )
    except (ic.BackfillError, KeyError, json.JSONDecodeError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({"id": case["id"], "source_adapter": "synthetic", "dry_run": dry_run}))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
