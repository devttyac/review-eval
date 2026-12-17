#!/usr/bin/env python3
"""Backfill adapter for retrospective notes and approved JSONL backfill drafts.

Enforces docs/README.md rules:
- Ingests only rows/notes where ``review_miss == "yes"``.
- Maps ``review_type`` 1:1 to ``task_type``; skips ``"other"`` or missing.
- Sets ``source_adapter: "retrospective"`` and ``severity: "important"``.
- Derives ``artifact_kind`` from ``defect_class`` and path when unambiguous,
  or raises ``BackfillError`` rather than guessing.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import ingest_common as ic  # noqa: E402

VALID_TASK_TYPES = {
    "code_review",
    "security_review",
    "conformance_review",
    "document_audit",
    "plan_audit",
    "gaps_review",
}
_DOC_EXTENSIONS = {".md", ".markdown", ".rst", ".txt"}
_CONFIG_EXTENSIONS = {".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf"}
_CODE_EXTENSIONS = {".py", ".sh", ".bash", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".sql"}


def infer_artifact_kind(defect_class: str, path: str, explicit: str | None = None) -> str:
    """Infer artifact_kind from defect_class + path, or fail closed if ambiguous."""
    if explicit is not None:
        return explicit
    suffix = Path(path).suffix.lower()
    if defect_class == "config" or suffix in _CONFIG_EXTENSIONS:
        return "config"
    if defect_class == "document":
        if "plan" in path.lower():
            return "plan"
        return "document"
    if defect_class == "code" and suffix in _CODE_EXTENSIONS:
        return "diff"
    if suffix in _DOC_EXTENSIONS:
        raise ic.BackfillError(
            f"ambiguous artifact_kind for path '{path}' (document vs plan); specify artifact_kind explicitly"
        )
    raise ic.BackfillError(
        f"ambiguous artifact_kind for defect_class '{defect_class}' and path '{path}'; specify explicitly"
    )


def parse_frontmatter(markdown_text: str) -> dict[str, str]:
    """Extract simple scalar YAML frontmatter key/value pairs without external deps."""
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == "---":
            break
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        cleaned = val.strip().strip('"').strip("'")
        meta[key.strip()] = cleaned
    return meta


def parse_path_and_line(path_line: str) -> tuple[str, int | None]:
    raw = path_line.strip()
    if ":" in raw:
        head, tail = raw.rsplit(":", 1)
        if tail.isdigit() and int(tail) >= 1:
            return head.strip(), int(tail)
    return raw, None


def build_retrospective_case(
    record: dict,
    *,
    cases_dir: Path | None = None,
    diff_path: Path | None = None,
    artifact_file: Path | None = None,
    overwrite: bool = False,
    dry_run: bool = False,
) -> dict:
    """Convert one approved retrospective record into a validated case dict (or skip)."""
    review_miss = str(record.get("review_miss", "")).strip().lower()
    if review_miss != "yes":
        raise ic.BackfillError(f"skipped: review_miss is '{review_miss or 'missing'}', expected 'yes'")

    review_type = str(record.get("review_type", "")).strip()
    if review_type not in VALID_TASK_TYPES:
        raise ic.BackfillError(f"skipped: review_type '{review_type or 'missing'}' is not a supported task_type")

    case_id = ic.validate_case_id(str(record.get("case_id", "")))
    retro_file = str(record.get("retro_file", "")).strip()
    reviewer_that_missed = str(record.get("reviewer_that_missed", "")).strip()
    confidence = str(record.get("confidence", "")).strip()
    if not retro_file or not reviewer_that_missed or confidence not in ("certain", "probable"):
        raise ic.BackfillError("retrospective case requires retro_file, reviewer_that_missed, and confidence")

    path_line = str(record.get("path") or record.get("path_line") or "").strip()
    defect_path, parsed_line = parse_path_and_line(path_line)
    defect_class = str(record.get("defect_class", "code")).strip()
    artifact_kind = infer_artifact_kind(
        defect_class,
        defect_path,
        explicit=record.get("artifact_kind"),
    )

    line_start = record.get("line_start", parsed_line)
    line_end = record.get("line_end", parsed_line)
    section = record.get("section")
    defect = ic.build_defect(
        defect_id="d1",
        path=defect_path,
        expected_finding=str(record["expected_finding"]),
        failure_scenario=str(record["failure_scenario"]),
        defect_class=defect_class,
        severity="important",  # docs/README.md: retrospective adapter sets severity=important
        line_start=line_start,
        line_end=line_end,
        section=section,
    )

    diff_bytes = ic.load_diff_bytes(diff_path) if diff_path is not None else None
    artifact_bytes = ic.load_diff_bytes(artifact_file) if artifact_file is not None else None

    if diff_bytes is not None:
        base_sha = str(record.get("base_sha", ""))
        change: dict[str, object] = {
            "kind": "diff",
            "base_sha": base_sha,
            "diff_path": f"diffs/{case_id}.diff",
            "diff_sha256": ic.sha256_bytes(diff_bytes),
        }
    elif artifact_bytes is not None:
        change = {
            "kind": "snapshot",
            "artifact_path": f"artifacts/{case_id}{Path(defect_path).suffix or '.md'}",
            "artifact_sha256": ic.sha256_bytes(artifact_bytes),
            "source_path": defect_path,
        }
        if record.get("source_sha"):
            change["source_sha"] = str(record["source_sha"])
    else:
        change = {
            "kind": "git",
            "base_sha": str(record.get("base_sha", "")),
            "head_sha": str(record.get("head_sha", "")),
        }

    provenance: dict[str, object] = {
        "retro_file": retro_file,
        "reviewer_that_missed": reviewer_that_missed,
        "confidence": confidence,
    }
    if record.get("fix_sha"):
        provenance["fix_sha"] = str(record["fix_sha"])
    if record.get("notes"):
        provenance["notes"] = str(record["notes"])

    visible: dict[str, object] = {
        "task_type": review_type,
        "artifact_kind": artifact_kind,
        "repo": {"name": str(record.get("repo", "example-repo")), "remote": record.get("remote")},
        "change": change,
    }
    if record.get("description"):
        visible["description"] = str(record["description"])

    case = {
        "schema_version": "1.0",
        "id": case_id,
        "reviewer_visible": visible,
        "answer_key": {
            "label": str(record.get("label", "harness")),
            "source_adapter": "retrospective",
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
            artifact_bytes=artifact_bytes,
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
        elif arg in ("--spec", "--cases-dir", "--diff", "--artifact"):
            if i + 1 >= len(argv):
                print("usage: ingest_retrospective.py --spec FILE --cases-dir DIR [--diff FILE | --artifact FILE] [--dry-run] [--overwrite]", file=sys.stderr)
                return 2
            opts[arg] = argv[i + 1]
            i += 2
        else:
            print(f"unknown argument: {arg}", file=sys.stderr)
            return 2

    if "--spec" not in opts or "--cases-dir" not in opts:
        print("usage: ingest_retrospective.py --spec FILE --cases-dir DIR [--diff FILE | --artifact FILE] [--dry-run] [--overwrite]", file=sys.stderr)
        return 2

    try:
        spec_path = Path(opts["--spec"])
        if spec_path.is_symlink() or not spec_path.is_file():
            raise ic.BackfillError(f"spec file missing or symlink: {spec_path}")
        record = json.loads(spec_path.read_text(encoding="utf-8"))
        case = build_retrospective_case(
            record,
            cases_dir=Path(opts["--cases-dir"]),
            diff_path=Path(opts["--diff"]) if "--diff" in opts else None,
            artifact_file=Path(opts["--artifact"]) if "--artifact" in opts else None,
            dry_run=dry_run,
            overwrite=overwrite,
        )
    except (ic.BackfillError, json.JSONDecodeError, OSError) as exc:
        print(f"SKIP/ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps({"id": case["id"], "source_adapter": "retrospective", "dry_run": dry_run}))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
