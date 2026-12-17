#!/usr/bin/env python3
"""review-eval turnkey top-level CLI entrypoint.

Standard library only (Python 3.12+); runs under ``python3 -I -B review_eval.py``.
All underlying modules under ``src/`` and ``backfill/`` remain directly runnable standalone.

Subcommands:
    doctor          Check Python >= 3.12, git, reviewer CLIs, and optional workspace
    init            Scaffold a workspace, starter case + manifest, optional repo scan & skill install
    build-manifest  Build and pin a versioned case-set manifest from a cases directory
    diagnose        Generate a visible-only run diagnosis (strictly excludes held-out cases)
    validate-case   Validate one or more case JSON files and stored diffs/snapshots
    add-case        Ingest a case from git_trace, github_pr, retrospective, or synthetic
    run             Execute blind isolated reviews into staging
    judge           Score a staging run with a cross-family judge into a 0444 run record
    report          Show public_pr vs non_public split and aggregate held-out totals
    compare         Compare two finalized runs along --axis {drift,prompt,model}
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parent
SRC_DIR = REPO_ROOT / "src"
BACKFILL_DIR = REPO_ROOT / "backfill"
SKILL_SOURCE_PATH = REPO_ROOT / "integrations" / "SKILL.md"
SAMPLE_CASE_PATH = REPO_ROOT / "cases" / "sample-0001.json"
SAMPLE_DIFF_PATH = REPO_ROOT / "cases" / "diffs" / "sample-0001.diff"

for _p in (SRC_DIR, BACKFILL_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import review_eval_case as rvc  # noqa: E402
import review_eval_judge as rvj  # noqa: E402
import review_eval_records as rvr  # noqa: E402
import review_eval_runner as rvrun  # noqa: E402

_MIN_PYTHON = (3, 12)
_PROBE_ENV_KEYS = ("PATH", "LANG", "LC_ALL", "LC_CTYPE")
_REVIEWER_CLIS = ("codex", "agy", "claude")
_WORKSPACE_DIRS = ("cases", "manifests", "staging", "runs", "prompts")
_SKILL_TARGETS: dict[str, Path] = {
    "claude": Path(".claude") / "skills" / "review-eval" / "SKILL.md",
    "codex": Path(".codex") / "skills" / "review-eval" / "SKILL.md",
    "cursor": Path(".cursor") / "skills" / "review-eval" / "SKILL.md",
    "generic": Path("REVIEW_EVAL_SKILL.md"),
}
_ADD_CASE_SOURCES = ("git_trace", "github_pr", "retrospective", "synthetic")
_BUGFIX_GREP = r"fix\|bug\|regression\|hotfix\|revert\|security\|vuln"


class CLIError(RuntimeError):
    """Raised when a top-level CLI operation fails validation or safety checks."""


def _scrubbed_env() -> dict[str, str]:
    return {k: os.environ[k] for k in _PROBE_ENV_KEYS if k in os.environ}


def _probe_binary(
    name: str,
    *,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> dict[str, object]:
    exe = which_fn(name)
    if not exe:
        return {"installed": False, "path": None, "version": None}
    version: str | None = None
    try:
        proc = run_fn(
            [exe, "--version"],
            env=_scrubbed_env(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
            timeout=5,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if out:
            version = out.splitlines()[0][:120]
    except (OSError, subprocess.TimeoutExpired):
        version = None
    return {"installed": True, "path": exe, "version": version}


def _atomic_write_bytes(target: Path, data: bytes, *, force: bool = False) -> None:
    if target.is_symlink():
        raise CLIError(f"refusing to write through symlink: {target}")
    if target.exists() and not force:
        raise CLIError(f"file already exists (pass --force to overwrite): {target}")
    parent = target.parent
    if parent.is_symlink():
        raise CLIError(f"refusing to write into symlinked directory: {parent}")
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".rev-", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _check_safe_subpath(root: Path, rel: Path) -> Path:
    """Resolve root / rel while refusing symlinks along every segment and path traversal."""
    if root.is_symlink():
        raise CLIError(f"refusing symlinked target root: {root}")
    if rel.is_absolute() or ".." in rel.parts:
        raise CLIError(f"path traversal refused: {rel}")
    resolved_root = root.resolve()
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise CLIError(f"refusing symlink in target path: {cur}")
    candidate = (resolved_root / rel).resolve()
    if candidate != resolved_root and resolved_root not in candidate.parents:
        raise CLIError(f"path escapes target directory: {rel}")
    return cur


# --------------------------------------------------------------------------
# doctor
# --------------------------------------------------------------------------

def run_doctor(
    *,
    workspace: Path | None = None,
    python_version: tuple[int, int, int] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> dict[str, object]:
    """Check Python >= 3.12, git, reviewer CLIs, and optional workspace health."""
    py_ver = python_version if python_version is not None else tuple(sys.version_info[:3])
    py_ok = py_ver[:2] >= _MIN_PYTHON

    git_info = _probe_binary("git", which_fn=which_fn, run_fn=run_fn)
    cli_info = {
        tool: _probe_binary(tool, which_fn=which_fn, run_fn=run_fn)
        for tool in _REVIEWER_CLIS
    }

    setup_commands: list[str] = []
    if not py_ok:
        setup_commands.append(
            "Install Python 3.12+ (https://www.python.org/downloads/ or your OS package manager)"
        )
    if not git_info["installed"]:
        setup_commands.append(
            "Install git (e.g. `sudo apt install git` or `brew install git`)"
        )
    installed_clis = [t for t, info in cli_info.items() if info["installed"]]
    if not installed_clis:
        setup_commands.append(
            "Install a reviewer CLI (`codex`, `agy`, or `claude`), or run with `--tool mock` / `--tool custom --custom-cmd-json '[...]'`"
        )

    ws_report: dict[str, object] | None = None
    ws_ok = True
    if workspace is not None:
        ws = Path(workspace)
        if ws.is_symlink():
            ws_ok = False
            ws_report = {"path": str(ws), "ok": False, "error": "workspace path is a symlink"}
        elif not ws.is_dir():
            ws_ok = False
            ws_report = {"path": str(ws), "ok": False, "error": "workspace directory does not exist"}
            setup_commands.append(f"python3 -I -B review_eval.py init --target {ws}")
        else:
            missing_dirs: list[str] = []
            symlink_dirs: list[str] = []
            for name in _WORKSPACE_DIRS:
                sub = ws / name
                if sub.is_symlink():
                    symlink_dirs.append(name)
                elif not sub.is_dir():
                    missing_dirs.append(name)

            cases_dir = ws / "cases"
            manifests_dir = ws / "manifests"
            case_count = len(list(cases_dir.glob("*.json"))) if cases_dir.is_dir() and not cases_dir.is_symlink() else 0
            manifest_files = sorted(manifests_dir.glob("*.json")) if manifests_dir.is_dir() and not manifests_dir.is_symlink() else []
            manifest_checks: list[dict[str, object]] = []
            manifest_errors_found = False

            if manifest_files and cases_dir.is_dir() and not cases_dir.is_symlink():
                try:
                    cases_by_id = rvr.load_cases_dir(cases_dir)
                except (rvr.RecordError, OSError, json.JSONDecodeError) as exc:
                    cases_by_id = {}
                    manifest_errors_found = True
                    manifest_checks.append({"file": "cases/", "ok": False, "errors": [str(exc)]})
                for mf in manifest_files:
                    if mf.is_symlink():
                        manifest_errors_found = True
                        manifest_checks.append({"file": mf.name, "ok": False, "errors": ["manifest is a symlink"]})
                        continue
                    try:
                        mdata = json.loads(mf.read_text(encoding="utf-8"))
                        errs = rvr.check_manifest_against_cases(mdata, cases_by_id)
                    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                        errs = [str(exc)]
                    if errs:
                        manifest_errors_found = True
                    manifest_checks.append({"file": mf.name, "ok": not errs, "errors": errs})

            ws_ok = not missing_dirs and not symlink_dirs and bool(manifest_files) and not manifest_errors_found
            ws_report = {
                "path": str(ws),
                "ok": ws_ok,
                "missing_dirs": missing_dirs,
                "symlink_dirs": symlink_dirs,
                "case_count": case_count,
                "manifests": manifest_checks,
            }
            if missing_dirs:
                setup_commands.append(f"python3 -I -B review_eval.py init --target {ws}")
            elif not manifest_files:
                setup_commands.append(
                    f"python3 -I -B review_eval.py build-manifest --cases-dir {ws}/cases "
                    f"--set-id starter-set --version 1 --out {ws}/manifests/starter-set-v1.json"
                )

    overall_ok = py_ok and bool(git_info["installed"]) and ws_ok
    return {
        "ok": overall_ok,
        "python": {
            "ok": py_ok,
            "version": ".".join(str(x) for x in py_ver),
            "required": f">={_MIN_PYTHON[0]}.{_MIN_PYTHON[1]}",
        },
        "git": git_info,
        "reviewer_clis": cli_info,
        "workspace": ws_report,
        "setup_commands": setup_commands,
    }


def format_doctor_text(report: dict[str, object]) -> str:
    py = report["python"]
    git = report["git"]
    clis = report["reviewer_clis"]
    assert isinstance(py, dict) and isinstance(git, dict) and isinstance(clis, dict)

    lines = [
        f"review-eval doctor: {'OK' if report['ok'] else 'ACTION REQUIRED'}",
        f"  Python: {'OK' if py['ok'] else 'FAIL'} ({py['version']}, requires {py['required']})",
        f"  git:    {'OK' if git['installed'] else 'MISSING'}"
        + (f" ({git['version']})" if git.get("version") else ""),
        "  Reviewer CLIs:",
    ]
    for name, info in clis.items():
        status = f"OK ({info['version'] or info['path']})" if info["installed"] else "not found"
        lines.append(f"    - {name}: {status}")

    ws = report.get("workspace")
    if isinstance(ws, dict):
        lines.append(f"  Workspace ({ws['path']}): {'OK' if ws['ok'] else 'NEEDS SETUP'}")
        if ws.get("error"):
            lines.append(f"    - error: {ws['error']}")
        else:
            lines.append(f"    - cases: {ws['case_count']}")
            if ws.get("missing_dirs"):
                lines.append(f"    - missing dirs: {', '.join(ws['missing_dirs'])}")
            if ws.get("symlink_dirs"):
                lines.append(f"    - symlink dirs refused: {', '.join(ws['symlink_dirs'])}")
            manifests = ws.get("manifests", [])
            if not manifests:
                lines.append("    - manifests: none found")
            else:
                for m in manifests:
                    mstatus = "OK" if m["ok"] else f"INVALID ({'; '.join(m['errors'])})"
                    lines.append(f"    - manifest {m['file']}: {mstatus}")

    cmds = report.get("setup_commands", [])
    if cmds:
        lines.append("  Next setup commands:")
        for c in cmds:
            lines.append(f"    $ {c}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# init
# --------------------------------------------------------------------------

def _starter_prompt(task_type: str) -> str:
    return (
        f"# {task_type} Instructions (v1)\n\n"
        f"Review the provided change for {task_type} defects.\n\n"
        "Rules:\n"
        "1. Report only concrete, verifiable functional, security, data-integrity, or configuration defects.\n"
        "2. Anchor every finding to the exact file path and line range (or section heading for documents/plans).\n"
        "3. Emit at most one finding per distinct root-cause defect (no duplicates).\n"
        "4. Skip speculative nits and pure style preferences.\n"
    )


def scan_repo_candidates(
    repo_dir: Path,
    *,
    limit: int = 20,
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[dict[str, str]]:
    """Read-only git log scan listing candidate bug-fix commits."""
    rdir = Path(repo_dir)
    if rdir.is_symlink() or not rdir.is_dir():
        raise CLIError(f"repo_dir missing, not a directory, or symlink: {rdir}")
    proc = run_fn(
        [
            "git",
            "-C",
            str(rdir),
            "log",
            "-n",
            str(limit),
            "--no-merges",
            f"--grep={_BUGFIX_GREP}",
            "-i",
            "--format=%H\t%cs\t%s",
        ],
        env=_scrubbed_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=15,
    )
    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or "git log failed"
        raise CLIError(f"repo scan failed: {err}")
    candidates: list[dict[str, str]] = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3:
            candidates.append({"sha": parts[0], "date": parts[1], "subject": parts[2]})
    return candidates


def init_workspace(
    target: Path,
    *,
    repo_dir: Path | None = None,
    task_type: str = "code_review",
    install_skill: str = "none",
    force: bool = False,
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> dict[str, object]:
    """Scaffold a review-eval workspace, starter case + manifest, optional repo scan & skill install."""
    if not isinstance(task_type, str) or rvc.TASK_TYPE_RE.fullmatch(task_type) is None:
        raise CLIError(
            f"invalid --task-type {task_type!r} (must match {rvc.TASK_TYPE_RE.pattern})"
        )
    if install_skill != "none" and install_skill not in _SKILL_TARGETS:
        raise CLIError(
            f"invalid --install-skill {install_skill!r} (expected one of none, {', '.join(_SKILL_TARGETS)})"
        )

    tdir = Path(target)
    if tdir.is_symlink():
        raise CLIError(f"refusing symlinked target directory: {tdir}")
    if tdir.exists() and not tdir.is_dir():
        raise CLIError(f"target exists and is not a directory: {tdir}")
    tdir.mkdir(parents=True, exist_ok=True)

    # Create standard subdirectories (refusing any symlinked child)
    for rel in ("cases", "cases/diffs", "manifests", "staging", "runs", "prompts"):
        sub = _check_safe_subpath(tdir, Path(rel))
        sub.mkdir(parents=True, exist_ok=True)

    # Write starter prompt
    prompt_path = _check_safe_subpath(tdir, Path("prompts") / f"{task_type}-v1.md")
    _atomic_write_bytes(prompt_path, _starter_prompt(task_type).encode("utf-8"), force=force)

    # Copy synthetic sample-0001 case + diff
    if not SAMPLE_CASE_PATH.is_file() or not SAMPLE_DIFF_PATH.is_file():
        raise CLIError("starter sample case or diff missing from repository")
    sample_diff_dest = _check_safe_subpath(tdir, Path("cases") / "diffs" / "sample-0001.diff")
    _atomic_write_bytes(sample_diff_dest, SAMPLE_DIFF_PATH.read_bytes(), force=force)

    sample_case = json.loads(SAMPLE_CASE_PATH.read_text(encoding="utf-8"))
    sample_case["reviewer_visible"]["task_type"] = task_type
    case_errs = rvc.validate_case(sample_case)
    if case_errs:
        raise CLIError(f"starter case failed validation: {'; '.join(case_errs)}")
    sample_case_dest = _check_safe_subpath(tdir, Path("cases") / "sample-0001.json")
    _atomic_write_bytes(
        sample_case_dest,
        (json.dumps(sample_case, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        force=force,
    )

    # Build starter manifest
    set_slug = task_type.replace("_", "-")
    set_id = f"{set_slug}-starter"
    if len(set_id) > 64:
        set_id = set_id[:64].rstrip("-")
    manifest_dest = _check_safe_subpath(tdir, Path("manifests") / f"{set_id}-v1.json")
    if manifest_dest.exists() and not force:
        raise CLIError(f"file already exists (pass --force to overwrite): {manifest_dest}")
    manifest = rvr.build_manifest_from_dir(
        tdir / "cases",
        set_id,
        1,
        heldout_ratio=0.30,
        seed=0,
        output_path=manifest_dest,
    )

    # Optional read-only repo scan
    candidates: list[dict[str, str]] | None = None
    if repo_dir is not None:
        candidates = scan_repo_candidates(repo_dir, run_fn=run_fn)

    # Optional skill installation
    skill_installed_path: str | None = None
    if install_skill != "none":
        if not SKILL_SOURCE_PATH.is_file() or SKILL_SOURCE_PATH.is_symlink():
            raise CLIError(f"skill template missing or symlinked: {SKILL_SOURCE_PATH}")
        rel_skill = _SKILL_TARGETS[install_skill]
        dest_skill = _check_safe_subpath(tdir, rel_skill)
        _atomic_write_bytes(dest_skill, SKILL_SOURCE_PATH.read_bytes(), force=force)
        skill_installed_path = str(dest_skill)

    return {
        "target": str(tdir),
        "task_type": task_type,
        "prompt_file": str(prompt_path),
        "starter_case": str(sample_case_dest),
        "manifest": str(manifest_dest),
        "set_sha256": manifest["set_sha256"],
        "skill_installed": skill_installed_path,
        "repo_candidates": candidates,
    }


# --------------------------------------------------------------------------
# add-case router
# --------------------------------------------------------------------------

def _run_add_case(rest: list[str]) -> int:
    usage = (
        "usage: review_eval.py add-case --source {git_trace,github_pr,retrospective,synthetic} [ADAPTER_ARGS...]\n"
        "       review_eval.py add-case {git_trace,github_pr,retrospective,synthetic} [ADAPTER_ARGS...]"
    )
    if not rest:
        print(usage, file=sys.stderr)
        return 2
    source: str | None = None
    forwarded: list[str] = []
    if rest[0] in _ADD_CASE_SOURCES:
        source = rest[0]
        forwarded = rest[1:]
    else:
        i = 0
        while i < len(rest):
            if rest[i] == "--source":
                if i + 1 >= len(rest):
                    print(usage, file=sys.stderr)
                    return 2
                source = rest[i + 1]
                i += 2
            else:
                forwarded.append(rest[i])
                i += 1
    if source not in _ADD_CASE_SOURCES:
        print(usage, file=sys.stderr)
        return 2

    if source == "git_trace":
        import ingest_git_trace as mod
    elif source == "github_pr":
        import ingest_github_pr as mod
    elif source == "retrospective":
        import ingest_retrospective as mod
    else:
        import ingest_synthetic as mod
    return mod._main(forwarded)


# --------------------------------------------------------------------------
# CLI dispatch
# --------------------------------------------------------------------------

USAGE = (
    "usage: review_eval.py <subcommand> [options]\n\n"
    "Subcommands:\n"
    "  doctor          [--workspace DIR] [--json]\n"
    "  init            --target DIR [--repo-dir REPO] [--task-type SLUG]\n"
    "                  [--install-skill {none,claude,codex,cursor,generic}] [--force]\n"
    "  build-manifest  --cases-dir DIR --set-id ID --version N --out FILE [--heldout-ratio 0.30] [--seed 0]\n"
    "  diagnose        RUN.json --cases-dir DIR [--manifest MANIFEST.json] [--json]\n"
    "  validate-case   [--cases-root DIR] CASE.json [CASE.json ...]\n"
    "  add-case        --source {git_trace,github_pr,retrospective,synthetic} [options]\n"
    "  run             [review_eval_runner.py options]\n"
    "  judge           [review_eval_judge.py options]\n"
    "  report          RUN.json --cases-dir DIR [--manifest MANIFEST.json]\n"
    "  compare         RUN_A.json RUN_B.json [--axis {drift,prompt,model}]"
)


def _cmd_doctor(rest: list[str]) -> int:
    workspace: Path | None = None
    as_json = False
    i = 0
    while i < len(rest):
        if rest[i] == "--workspace":
            if i + 1 >= len(rest):
                print(USAGE, file=sys.stderr)
                return 2
            workspace = Path(rest[i + 1])
            i += 2
        elif rest[i] == "--json":
            as_json = True
            i += 1
        else:
            print(f"ERROR: unknown doctor option: {rest[i]}", file=sys.stderr)
            return 2
    report = run_doctor(workspace=workspace)
    if as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_doctor_text(report), end="")
    return 0 if report["ok"] else 1


def _cmd_init(rest: list[str]) -> int:
    target: Path | None = None
    repo_dir: Path | None = None
    task_type = "code_review"
    install_skill = "none"
    force = False
    i = 0
    while i < len(rest):
        arg = rest[i]
        if arg == "--force":
            force = True
            i += 1
        elif arg in ("--target", "--repo-dir", "--task-type", "--install-skill"):
            if i + 1 >= len(rest):
                print(USAGE, file=sys.stderr)
                return 2
            val = rest[i + 1]
            if arg == "--target":
                target = Path(val)
            elif arg == "--repo-dir":
                repo_dir = Path(val)
            elif arg == "--task-type":
                task_type = val
            elif arg == "--install-skill":
                install_skill = val
            i += 2
        else:
            print(f"ERROR: unknown init option: {arg}", file=sys.stderr)
            return 2
    if target is None:
        print("ERROR: init requires --target DIR", file=sys.stderr)
        return 2
    try:
        result = init_workspace(
            target,
            repo_dir=repo_dir,
            task_type=task_type,
            install_skill=install_skill,
            force=force,
        )
    except (CLIError, rvr.RecordError, rvc.CaseError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


def _main(argv: list[str]) -> int:
    if not argv:
        print(USAGE, file=sys.stderr)
        return 2
    if argv[0] in ("-h", "--help"):
        print(USAGE)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "doctor":
        return _cmd_doctor(rest)
    if cmd == "init":
        return _cmd_init(rest)
    if cmd in ("build-manifest", "diagnose", "report", "compare"):
        return rvr._main([cmd, *rest])
    if cmd == "validate-case":
        return rvc._main(rest)
    if cmd == "add-case":
        return _run_add_case(rest)
    if cmd == "run":
        return rvrun._main(rest)
    if cmd == "judge":
        return rvj._main(rest)
    print(f"ERROR: unknown subcommand: {cmd}\n\n{USAGE}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
