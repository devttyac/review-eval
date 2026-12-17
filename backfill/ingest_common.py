#!/usr/bin/env python3
"""Shared helpers for review-eval backfill ingestion scripts.

Standard library only; runs under ``python3 -I -B``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import review_eval_case as rvc  # noqa: E402

_CASE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")


class BackfillError(ValueError):
    """Raised when a backfill input or case fails validation or safety checks."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    target = Path(path)
    if target.is_symlink() or not target.is_file():
        raise BackfillError(f"input file missing or symlink: {target}")
    return sha256_bytes(target.read_bytes())


def ensure_no_symlink_components(path: Path, root: Path) -> Path:
    """Resolve path inside root while rejecting any symlink along root or relative components."""
    root_path = Path(root)
    if root_path.is_symlink():
        raise BackfillError(f"refusing symlink root directory: {root_path}")
    root_resolved = root_path.resolve()
    p = Path(path)
    try:
        rel = p.relative_to(root_path)
    except ValueError:
        try:
            rel = p.resolve().relative_to(root_resolved)
        except ValueError as exc:
            raise BackfillError(f"path escapes root {root_resolved}: {p}") from exc
    cur = root_resolved
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise BackfillError(f"refusing symlink path component: {cur}")
    resolved = cur.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise BackfillError(f"path escapes root {root_resolved}: {resolved}")
    return cur


def check_payload_for_secrets(data: bytes, label: str) -> None:
    """Reject stored diff or artifact bytes containing secret-shaped strings."""
    text = data.decode("utf-8", errors="ignore")
    for pattern in rvc.SECRET_PATTERNS:
        if pattern.search(text):
            raise BackfillError(f"{label}: looks like a secret; remove it")


def validate_case_id(case_id: str) -> str:
    if not isinstance(case_id, str) or not _CASE_ID_RE.match(case_id):
        raise BackfillError(f"invalid case id '{case_id}'")
    return case_id


def build_defect(
    *,
    defect_id: str = "d1",
    path: str,
    expected_finding: str,
    failure_scenario: str,
    defect_class: str = "code",
    severity: str = "important",
    line_start: int | None = None,
    line_end: int | None = None,
    section: str | None = None,
) -> dict:
    defect: dict[str, object] = {
        "id": defect_id,
        "path": path,
        "expected_finding": expected_finding,
        "failure_scenario": failure_scenario,
        "defect_class": defect_class,
        "severity": severity,
    }
    if line_start is not None or line_end is not None:
        if line_start is None or line_end is None:
            raise BackfillError("line_start and line_end must be provided together")
        defect["line_start"] = int(line_start)
        defect["line_end"] = int(line_end)
    if section is not None:
        defect["section"] = section
    return defect


def load_diff_bytes(diff_path: Path) -> bytes:
    target = Path(diff_path)
    if target.is_symlink():
        raise BackfillError(f"diff path cannot be a symlink: {target}")
    if not target.is_file():
        raise BackfillError(f"diff file does not exist: {target}")
    return target.read_bytes()


def validate_and_write_case(
    case: dict,
    cases_dir: Path,
    *,
    diff_bytes: bytes | None = None,
    artifact_bytes: bytes | None = None,
    dry_run: bool = False,
    overwrite: bool = False,
) -> tuple[Path, Path | None]:
    """Validate a case (and optional stored diff/artifact), then write safely inside cases_dir."""
    validate_case_id(case.get("id", ""))
    cases_root = Path(cases_dir)
    if cases_root.is_symlink():
        raise BackfillError(f"cases_dir cannot be a symlink: {cases_root}")

    if diff_bytes is not None and artifact_bytes is not None:
        raise BackfillError("cannot provide both diff_bytes and artifact_bytes")

    change = case.get("reviewer_visible", {}).get("change", {})
    stored_rel: str | None = None
    stored_bytes: bytes | None = None
    if diff_bytes is not None:
        stored_rel = f"diffs/{case['id']}.diff"
        stored_bytes = diff_bytes
        if change.get("kind") == "diff":
            change["diff_path"] = stored_rel
            change["diff_sha256"] = sha256_bytes(diff_bytes)
    elif artifact_bytes is not None:
        stored_rel = change.get("artifact_path")
        if not isinstance(stored_rel, str) or not stored_rel.startswith("artifacts/"):
            raise BackfillError("snapshot case requires change.artifact_path under artifacts/")
        stored_bytes = artifact_bytes
        change["artifact_sha256"] = sha256_bytes(artifact_bytes)

    errors = rvc.validate_case(case)
    if errors:
        raise BackfillError("; ".join(errors))
    if stored_bytes is not None and stored_rel is not None:
        check_payload_for_secrets(stored_bytes, stored_rel)

    case_path = cases_root / f"{case['id']}.json"
    stored_path = (cases_root / stored_rel) if stored_rel is not None else None
    if dry_run:
        return case_path, stored_path

    cases_root.mkdir(parents=True, exist_ok=True)
    ensure_no_symlink_components(case_path, cases_root)
    if case_path.exists() and not overwrite:
        raise BackfillError(f"refusing to overwrite existing case file: {case_path}")

    if stored_path is not None and stored_bytes is not None:
        stored_path.parent.mkdir(parents=True, exist_ok=True)
        ensure_no_symlink_components(stored_path, cases_root)
        if stored_path.exists() and not overwrite:
            raise BackfillError(f"refusing to overwrite existing stored file: {stored_path}")
        _write_file_safe(stored_path, stored_bytes, overwrite=overwrite)
        stored_errs = rvc.check_stored_file(case, cases_root)
        if stored_errs:
            raise BackfillError("; ".join(stored_errs))

    serialized = (json.dumps(case, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    _write_file_safe(case_path, serialized, overwrite=overwrite)
    return case_path, stored_path


def _write_file_safe(target: Path, data: bytes, *, overwrite: bool) -> None:
    if target.is_symlink():
        raise BackfillError(f"refusing to write through symlink: {target}")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    flags |= os.O_TRUNC if overwrite else os.O_EXCL
    fd = os.open(target, flags, 0o644)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
