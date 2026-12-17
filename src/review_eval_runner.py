#!/usr/bin/env python3
"""review-eval isolated runner, leak gate, circuit breaker, spend cap, and staging resume.

Standard library only; runs under ``python3 -I -B``.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import review_eval_adapters as rva  # noqa: E402
import review_eval_case as rvc  # noqa: E402
import review_eval_records as rvr  # noqa: E402

DEFAULT_MANUAL_SOFT_CAP = 60
DEFAULT_HARD_CEILING = 90
DEFAULT_REPEATS = 3
MAX_CONSECUTIVE_FAILURES = 2
RESUME_WINDOW_SECONDS = 24 * 3600
STAGING_SCHEMA_VERSION = "1.0-raw-staging"
DEFAULT_INSTRUCTIONS = "Review the provided change strictly for functional, security, and configuration defects."

FORBIDDEN_SEGMENT_NAMES = {
    ".git",
    ".claude",
    ".codex",
    ".agents",
    ".gemini",
    ".mcp.json",
    "retrospectives",
    "review-eval",
}
FORBIDDEN_POLICY_FILES = {
    "claude.md",
    "claude.local.md",
    "agents.md",
    "agents.override.md",
    "gemini.md",
    "gemini.local.md",
}


class RunnerError(RuntimeError):
    pass


class LeakDetectedError(RunnerError):
    pass


class CircuitBreakerError(RunnerError):
    pass


class SpendCapError(RunnerError):
    pass


class ResumeError(RunnerError):
    pass


def _utc_now(now: _dt.datetime | None = None) -> _dt.datetime:
    if now is None:
        return _dt.datetime.now(_dt.timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=_dt.timezone.utc)
    return now.astimezone(_dt.timezone.utc)


def _format_utc(dt: _dt.datetime) -> str:
    return _utc_now(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(value: str) -> _dt.datetime:
    parsed = rvr._parse_utc(value)
    if parsed is None:
        raise ResumeError(f"invalid UTC timestamp: {value!r}")
    return parsed


def _is_forbidden_relpath(rel_parts: tuple[str, ...]) -> bool:
    folded = tuple(part.casefold() for part in rel_parts)
    if any(part in FORBIDDEN_SEGMENT_NAMES for part in folded):
        return True
    for i in range(len(folded) - 1):
        if folded[i] == ".claude" and folded[i + 1] == "agent-memory":
            return True
    return bool(folded and folded[-1] in FORBIDDEN_POLICY_FILES)


def _chmod_readonly_tree(root: Path) -> None:
    """Lock exported workspace files to 0444 and directories to 0555."""
    if not root.exists() or root.is_symlink():
        return
    for cur_root, dirs, files in os.walk(root, topdown=False, followlinks=False):
        cur_path = Path(cur_root)
        for fname in files:
            fpath = cur_path / fname
            if not fpath.is_symlink():
                os.chmod(fpath, 0o444)
        for dname in dirs:
            dpath = cur_path / dname
            if not dpath.is_symlink():
                os.chmod(dpath, 0o555)
    os.chmod(root, 0o555)


def _restore_writable_tree(root: Path) -> None:
    """Restore 0700 permissions on an exported workspace so TemporaryDirectory can remove it."""
    try:
        if not root.exists() or root.is_symlink():
            return
        os.chmod(root, 0o700)
    except OSError:
        return
    for cur_root, dirs, files in os.walk(root, topdown=True, followlinks=False):
        cur_path = Path(cur_root)
        for dname in dirs:
            dpath = cur_path / dname
            if not dpath.is_symlink():
                try:
                    os.chmod(dpath, 0o700)
                except OSError:
                    pass
        for fname in files:
            fpath = cur_path / fname
            if not fpath.is_symlink():
                try:
                    os.chmod(fpath, 0o700)
                except OSError:
                    pass


@dataclass(frozen=True)
class ExportedWorkspace:
    workspace_dir: Path
    view: dict
    artifact_text: str | None


def export_isolated_workspace(
    case: dict,
    cases_root: Path,
    dest_dir: Path,
    source_repo: Path | None = None,
) -> ExportedWorkspace:
    """Create a leak-stripped workspace using only reviewer_view() and verified stored artifacts."""
    view = rvc.reviewer_view(case)
    stored_errs = rvc.check_stored_file(case, cases_root)
    if stored_errs:
        raise RunnerError("; ".join(stored_errs))

    dest_dir.mkdir(parents=True, exist_ok=True)
    if source_repo is not None:
        src_root = source_repo.resolve()
        for cur_root, dirs, files in os.walk(src_root, topdown=True, followlinks=False):
            cur_path = Path(cur_root)
            rel_dir = cur_path.relative_to(src_root)
            kept_dirs = []
            for dname in sorted(dirs):
                dpath = cur_path / dname
                rel_parts = (rel_dir / dname).parts
                if _is_forbidden_relpath(rel_parts):
                    continue
                if dpath.is_symlink():
                    raise LeakDetectedError(f"symlink escape risk rejected during export: {Path(*rel_parts)}")
                kept_dirs.append(dname)
            dirs[:] = kept_dirs

            target_dir = dest_dir / rel_dir
            target_dir.mkdir(parents=True, exist_ok=True)
            for fname in sorted(files):
                fpath = cur_path / fname
                rel_parts = (rel_dir / fname).parts
                if _is_forbidden_relpath(rel_parts):
                    continue
                if fpath.is_symlink():
                    try:
                        resolved = fpath.resolve(strict=True)
                    except (OSError, RuntimeError):
                        raise LeakDetectedError(f"dangling symlink rejected during export: {Path(*rel_parts)}") from None
                    if src_root not in resolved.parents:
                        raise LeakDetectedError(f"symlink escapes source repo: {Path(*rel_parts)}")
                    raise LeakDetectedError(f"symlink rejected in isolated export: {Path(*rel_parts)}")
                shutil.copy2(fpath, target_dir / fname)

    artifact_text: str | None = None
    change = view["change"]
    if change["kind"] in rvc.STORED_FILE_FIELDS:
        path_field = rvc.STORED_FILE_FIELDS[change["kind"]][0]
        stored_file = cases_root.resolve() / change[path_field]
        artifact_text = stored_file.read_text(encoding="utf-8")
        artifact_dest = dest_dir / ".eval-artifact" / change[path_field]
        artifact_dest.parent.mkdir(parents=True, exist_ok=True)
        artifact_dest.write_text(artifact_text, encoding="utf-8")

    _chmod_readonly_tree(dest_dir)
    return ExportedWorkspace(workspace_dir=dest_dir, view=view, artifact_text=artifact_text)


def _leak_needles_for_workspace(case: dict) -> list[tuple[str, str]]:
    needles = list(rvc._answer_key_needles(case))
    prov = case.get("answer_key", {}).get("provenance", {})
    if "fix_sha" in prov and isinstance(prov["fix_sha"], str):
        needles.append(("provenance.fix_sha_full", prov["fix_sha"]))
    if "retro_file" in prov and isinstance(prov["retro_file"], str):
        retro_path = prov["retro_file"]
        needles.append(("provenance.retro_file_basename", Path(retro_path).name))
        if Path(retro_path).stem:
            needles.append(("provenance.retro_file_stem", Path(retro_path).stem))
    deduped: list[tuple[str, str]] = []
    seen = set()
    for name, value in needles:
        cleaned = value.strip()
        if not cleaned:
            continue
        if len(cleaned) < rvc.MIN_SHA_PREFIX and name not in ("provenance.retro_file_basename", "provenance.retro_file_stem"):
            continue
        key = (name, cleaned.lower())
        if key not in seen:
            seen.add(key)
            deduped.append((name, cleaned))
    return deduped


def scan_exported_workspace_for_leaks(case: dict, workspace_dir: Path) -> None:
    """Pre-run leak gate over exported files; raises LeakDetectedError on any hit."""
    root = workspace_dir.resolve()
    needles = [(name, val.lower()) for name, val in _leak_needles_for_workspace(case)]

    for cur_root, dirs, files in os.walk(root, topdown=True, followlinks=False):
        cur_path = Path(cur_root)
        rel_dir = cur_path.relative_to(root)
        for dname in dirs:
            dpath = cur_path / dname
            rel_parts = (rel_dir / dname).parts
            if dpath.is_symlink():
                raise LeakDetectedError(f"exported tree contains symlink directory: {Path(*rel_parts)}")
            if _is_forbidden_relpath(rel_parts):
                raise LeakDetectedError(f"forbidden directory in exported tree: {Path(*rel_parts)}")
        for fname in files:
            fpath = cur_path / fname
            rel_parts = (rel_dir / fname).parts
            rel_str = str(Path(*rel_parts))
            if fpath.is_symlink():
                raise LeakDetectedError(f"exported tree contains symlink file: {rel_str}")
            if _is_forbidden_relpath(rel_parts):
                raise LeakDetectedError(f"forbidden policy file in exported tree: {rel_str}")
            rel_low = rel_str.lower()
            for name, low in needles:
                if low in rel_low:
                    raise LeakDetectedError(f"exported path '{rel_str}' leaks {name}")
            raw_text = fpath.read_bytes().decode("utf-8", errors="ignore")
            content = raw_text.lower()
            for name, low in needles:
                if low in content:
                    raise LeakDetectedError(f"exported file '{rel_str}' leaks {name}")
            if any(p.search(raw_text) for p in rvc.SECRET_PATTERNS):
                raise LeakDetectedError(f"exported file '{rel_str}' contains a secret-shaped string")


class CircuitBreaker:
    """Stops a runner after 2 consecutive failures or 1 HTTP 429; zero fallback."""

    def __init__(self, max_consecutive_failures: int = MAX_CONSECUTIVE_FAILURES):
        self.max_consecutive_failures = max_consecutive_failures
        self.consecutive_failures = 0
        self.tripped = False
        self.trip_reason: str | None = None

    def record_success(self) -> None:
        self.consecutive_failures = 0

    def record_failure(self, error: str, *, http_429: bool = False) -> None:
        self.consecutive_failures += 1
        if http_429:
            self.tripped = True
            self.trip_reason = f"circuit breaker tripped on HTTP 429: {error}"
            raise CircuitBreakerError(self.trip_reason)
        if self.consecutive_failures >= self.max_consecutive_failures:
            self.tripped = True
            self.trip_reason = (
                f"circuit breaker tripped after {self.consecutive_failures} consecutive failures: {error}"
            )
            raise CircuitBreakerError(self.trip_reason)

    def to_dict(self) -> dict:
        return {
            "tripped": self.tripped,
            "consecutive_failures": self.consecutive_failures,
            "trip_reason": self.trip_reason,
        }


PromptFn = Callable[[int, int, int], tuple[int, str] | None]


def interactive_cap_prompt(current_cap: int, hard_ceiling: int, completed_reviews: int) -> tuple[int, str] | None:
    """Ask the interactive operator whether to raise the soft cap."""
    answer = input(
        f"Spend cap reached ({completed_reviews}/{current_cap} reviews, hard ceiling {hard_ceiling}). Raise cap? [y/N]: "
    ).strip().lower()
    if answer not in ("y", "yes"):
        return None
    raw_cap = input(f"New cap (>{current_cap}, <={hard_ceiling}): ").strip()
    reason = input("One-line reason (3-200 chars): ").strip()
    try:
        new_cap = int(raw_cap)
    except ValueError as exc:
        raise SpendCapError("new cap must be an integer") from exc
    return new_cap, reason


class SpendCapController:
    """Enforces manual soft cap + override chain and host-local unsynced hard ceiling."""

    def __init__(
        self,
        *,
        run_mode: str = "manual",
        soft_cap: int = DEFAULT_MANUAL_SOFT_CAP,
        hard_ceiling: int = DEFAULT_HARD_CEILING,
        completed_reviews: int = 0,
        overrides: list[dict] | None = None,
        prompt_fn: PromptFn | None = None,
        now_fn: Callable[[], _dt.datetime] | None = None,
    ):
        if run_mode not in ("manual", "scheduled"):
            raise SpendCapError(f"invalid run_mode '{run_mode}'")
        if soft_cap < 1 or hard_ceiling < 1:
            raise SpendCapError("caps must be positive integers")
        if soft_cap > hard_ceiling:
            raise SpendCapError(
                f"requested cap ({soft_cap}) exceeds host-local hard ceiling ({hard_ceiling})"
            )
        if run_mode == "scheduled" and overrides:
            raise SpendCapError("scheduled runs cannot contain cap overrides")

        self.run_mode = run_mode
        self.initial_cap = soft_cap
        self.hard_ceiling = hard_ceiling
        self.completed_reviews = completed_reviews
        self.overrides: list[dict] = list(overrides or [])
        self.current_cap = self.overrides[-1]["override_value"] if self.overrides else soft_cap
        if self.current_cap > self.hard_ceiling:
            raise SpendCapError(
                f"override cap ({self.current_cap}) exceeds host-local hard ceiling ({self.hard_ceiling})"
            )
        self.prompt_fn = prompt_fn or interactive_cap_prompt
        self.now_fn = now_fn or (lambda: _utc_now())
        self.halt_reason: str | None = None

    def before_review(self) -> bool:
        if self.completed_reviews >= self.hard_ceiling:
            self.halt_reason = f"host-local hard ceiling reached ({self.hard_ceiling}); no override passes it"
            return False
        if self.completed_reviews < self.current_cap:
            return True
        if self.run_mode == "scheduled":
            self.halt_reason = f"scheduled spend cap reached ({self.current_cap}); overrides forbidden"
            return False

        decision = self.prompt_fn(self.current_cap, self.hard_ceiling, self.completed_reviews)
        if not decision:
            self.halt_reason = f"manual spend cap reached ({self.current_cap}); operator declined override"
            return False
        new_cap, reason = decision
        if not isinstance(new_cap, int) or isinstance(new_cap, bool):
            raise SpendCapError("override_value must be an integer")
        if new_cap <= self.current_cap:
            raise SpendCapError(f"override_value ({new_cap}) must exceed current cap ({self.current_cap})")
        if new_cap > self.hard_ceiling:
            raise SpendCapError(
                f"override_value ({new_cap}) exceeds host-local hard ceiling ({self.hard_ceiling})"
            )
        cleaned_reason = reason.strip()
        if not (3 <= len(cleaned_reason) <= 200) or "\n" in cleaned_reason or "\r" in cleaned_reason:
            raise SpendCapError("override reason must be a single line of 3..200 characters")

        self.overrides.append(
            {
                "cap_value": self.current_cap,
                "override_value": new_cap,
                "time": _format_utc(self.now_fn()),
                "reason": cleaned_reason,
            }
        )
        self.current_cap = new_cap
        return True

    def record_attempt(self) -> None:
        self.completed_reviews += 1


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_staging_for_resume(
    staging_path: Path,
    expected_model_version: str,
    runs_dir: Path | None = None,
    now: _dt.datetime | None = None,
) -> dict:
    """Validate and load an incomplete staging run within the 24h resume window."""
    if staging_path.is_symlink():
        raise ResumeError(f"staging file cannot be a symlink: {staging_path}")
    if not staging_path.is_file():
        raise ResumeError(f"staging file does not exist: {staging_path}")
    state = json.loads(staging_path.read_text(encoding="utf-8"))
    if state.get("schema_version") != STAGING_SCHEMA_VERSION:
        raise ResumeError("unexpected staging schema_version")
    run_id = state.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise ResumeError("staging file missing run_id")
    if runs_dir is not None and (Path(runs_dir) / f"{run_id}.json").exists():
        raise ResumeError(f"finalized immutable run already exists for {run_id}; cannot resume or overwrite")
    if state.get("status") == "completed":
        raise ResumeError(f"staging run {run_id} is already completed")

    recorded_model = state.get("reviewer", {}).get("model_version")
    if recorded_model != expected_model_version:
        raise ResumeError(
            f"model_version mismatch on resume: staging has {recorded_model!r}, current is {expected_model_version!r}"
        )

    started_dt = _parse_utc(state["started_at"])
    now_dt = _utc_now(now)
    elapsed = (now_dt - started_dt).total_seconds()
    if elapsed < 0:
        raise ResumeError("resume timestamp is earlier than staging started_at")
    if elapsed > RESUME_WINDOW_SECONDS:
        raise ResumeError(f"resume window exceeded ({elapsed:.0f}s > {RESUME_WINDOW_SECONDS}s / 24h)")
    return state


def _select_cases(
    cases_dir: Path,
    case_paths: list[Path] | None = None,
    manifest_path: Path | None = None,
) -> tuple[str, str, list[dict]]:
    if manifest_path is not None:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        cases_by_id = rvr.load_cases_dir(cases_dir)
        errs = rvr.check_manifest_against_cases(manifest, cases_by_id)
        if errs:
            raise RunnerError("; ".join(errs))
        ordered = [cases_by_id[entry["id"]] for entry in manifest["cases"]]
        return manifest["set_id"], manifest["set_sha256"], ordered

    if not case_paths:
        raise RunnerError("specify --manifest or at least one --case")

    cases: list[dict] = []
    entries: list[dict] = []
    for p in case_paths:
        case = json.loads(p.read_text(encoding="utf-8"))
        errs = rvc.validate_case(case) + rvc.check_stored_file(case, cases_dir)
        if errs:
            raise RunnerError(f"{p}: " + "; ".join(errs))
        cases.append(case)
        entries.append({"id": case["id"], "content_sha256": rvr.case_sha256(case), "heldout": False})
    return "adhoc-set", rvr.set_sha256(entries), cases


def run_evaluation(
    *,
    adapter: rva.ReviewerAdapter,
    cases_dir: Path,
    staging_dir: Path,
    case_paths: list[Path] | None = None,
    manifest_path: Path | None = None,
    source_repo: Path | None = None,
    source_env: dict[str, str] | None = None,
    instructions: str = DEFAULT_INSTRUCTIONS,
    repeats: int = DEFAULT_REPEATS,
    seeds: list[int] | None = None,
    run_mode: str = "manual",
    auth_mode: str = "local",
    soft_cap: int = DEFAULT_MANUAL_SOFT_CAP,
    hard_ceiling: int = DEFAULT_HARD_CEILING,
    prompt_fn: PromptFn | None = None,
    resume_path: Path | None = None,
    runs_dir: Path | None = None,
    now_fn: Callable[[], _dt.datetime] | None = None,
) -> tuple[dict, Path]:
    """Execute or resume a staged Step 2 evaluation run with strict isolation and spend control."""
    now_clock = now_fn or (lambda: _utc_now())
    if repeats < rvr.MIN_REPEATS or repeats > 20:
        raise RunnerError(f"repeats must be between {rvr.MIN_REPEATS} and 20")
    if seeds is not None and len(seeds) != repeats:
        raise RunnerError("seeds length must equal repeats")
    if auth_mode not in ("api_key", "keyproxy", "subscription", "local"):
        raise RunnerError(f"invalid auth_mode '{auth_mode}'")

    raw_env = dict(source_env) if source_env is not None else dict(os.environ)
    version_env = {k: v for k, v in raw_env.items() if k not in rva.PROVIDER_API_KEY_ENV_VARS}
    identity = adapter.resolve_identity(instructions, source_env=version_env)
    reviewer_dict = identity.to_reviewer_dict()

    if resume_path is not None:
        state = load_staging_for_resume(
            resume_path,
            expected_model_version=reviewer_dict["model_version"],
            runs_dir=runs_dir,
            now=now_clock(),
        )
        run_id = state["run_id"]
        staging_file = resume_path
        set_id, set_hash, cases = _select_cases(cases_dir, case_paths=case_paths, manifest_path=manifest_path)
        if state["set_sha256"] != set_hash:
            raise ResumeError("set_sha256 changed since staging run started")
        if state["instructions_sha256"] != identity.instructions_sha256:
            raise ResumeError("instructions_sha256 changed since staging run started")
        if state["reviewer"]["tool_name"] != reviewer_dict["tool_name"]:
            raise ResumeError("tool_name mismatch on resume")
        if state["reviewer"]["tool_version"] != reviewer_dict["tool_version"]:
            raise ResumeError(
                f"tool_version mismatch on resume: staging has {state['reviewer']['tool_version']!r}, "
                f"current is {reviewer_dict['tool_version']!r}"
            )
        saved_seeds = state.get("seeds")
        if saved_seeds is not None:
            if seeds is not None and list(seeds) != saved_seeds:
                raise ResumeError("seeds mismatch on resume")
            seeds = list(saved_seeds)
        elif seeds is not None:
            raise ResumeError("cannot add seeds on resume when staging run had none")
        repeats = state["repeats"]
        run_mode = state["run_mode"]
        auth_mode = state.get("auth_mode", auth_mode)
        if auth_mode not in ("api_key", "keyproxy", "subscription", "local"):
            raise RunnerError(f"invalid auth_mode '{auth_mode}'")
        soft_cap = state["cap"]["reviews_per_runner"]
        completed_count = sum(
            1 for c in state["cases"] for r in c["results"] if "status" in r
        )
        cap_ctrl = SpendCapController(
            run_mode=run_mode,
            soft_cap=soft_cap,
            hard_ceiling=hard_ceiling,
            completed_reviews=completed_count,
            overrides=state.get("overrides", []),
            prompt_fn=prompt_fn,
            now_fn=now_clock,
        )
        breaker = CircuitBreaker()
    else:
        set_id, set_hash, cases = _select_cases(cases_dir, case_paths=case_paths, manifest_path=manifest_path)
        task_types = {c["reviewer_visible"]["task_type"] for c in cases}
        if len(task_types) != 1:
            raise RunnerError(f"all cases in a run must share one task_type (got {sorted(task_types)})")
        task_type = next(iter(task_types))
        run_id = rvr.new_run_id(now_clock())
        if runs_dir is not None and (Path(runs_dir) / f"{run_id}.json").exists():
            raise RunnerError(f"finalized run already exists for {run_id}")
        cap_ctrl = SpendCapController(
            run_mode=run_mode,
            soft_cap=soft_cap,
            hard_ceiling=hard_ceiling,
            completed_reviews=0,
            overrides=[],
            prompt_fn=prompt_fn,
            now_fn=now_clock,
        )
        breaker = CircuitBreaker()
        started = _format_utc(now_clock())
        state = {
            "schema_version": STAGING_SCHEMA_VERSION,
            "run_id": run_id,
            "set_id": set_id,
            "set_sha256": set_hash,
            "task_type": task_type,
            "reviewer": reviewer_dict,
            "instructions_sha256": identity.instructions_sha256,
            "repeats": repeats,
            "started_at": started,
            "updated_at": started,
            "finished_at": None,
            "status": "in_progress",
            "halt_reason": None,
            "run_mode": run_mode,
            "auth_mode": auth_mode,
            "cap": {"reviews_per_runner": soft_cap},
            "overrides": [],
            "circuit_breaker": breaker.to_dict(),
            "cases": [
                {"id": c["id"], "expected": len(c["answer_key"]["defects"]), "results": []}
                for c in cases
            ],
        }
        if seeds is not None:
            state["seeds"] = list(seeds)
        staging_file = staging_dir / f"{run_id}.staging.json"
        _write_json_atomic(staging_file, state)

    if run_mode == "scheduled" and auth_mode in ("subscription", "local"):
        raise RunnerError(f"scheduled runs cannot use auth_mode '{auth_mode}' (ADR-001)")
    if run_mode == "scheduled" and getattr(adapter, "tool_name", "") == "claude":
        raise RunnerError("scheduled runs cannot use tool 'claude' (ADR-004)")

    if auth_mode != "api_key":
        effective_env = version_env
    else:
        effective_env = raw_env

    case_by_id = {c["id"]: c for c in cases}
    results_by_id = {entry["id"]: entry for entry in state["cases"]}

    halted = False
    for case_entry in state["cases"]:
        cid = case_entry["id"]
        case = case_by_id[cid]
        done_repeats = {r["repeat"]: r for r in case_entry["results"]}
        for rep in range(1, repeats + 1):
            existing = done_repeats.get(rep)
            if existing is not None and existing.get("status") == "completed":
                continue
            try:
                if not cap_ctrl.before_review():
                    state["halt_reason"] = cap_ctrl.halt_reason
                    halted = True
                    break
            except SpendCapError as exc:
                state["halt_reason"] = str(exc)
                halted = True
                break

            with tempfile.TemporaryDirectory(prefix=f"review-eval-{cid}-r{rep}-") as tmp_dir:
                workspace_dir = Path(tmp_dir) / "workspace"
                try:
                    exported = export_isolated_workspace(
                        case=case,
                        cases_root=cases_dir,
                        dest_dir=workspace_dir,
                        source_repo=source_repo,
                    )
                    scan_exported_workspace_for_leaks(case, exported.workspace_dir)
                    seed_val = seeds[rep - 1] if seeds is not None else None
                    res = adapter.review(
                        view=exported.view,
                        workspace_dir=exported.workspace_dir,
                        instructions=instructions,
                        artifact_text=exported.artifact_text,
                        repeat=rep,
                        seed=seed_val,
                        source_env=effective_env,
                        auth_mode=auth_mode,
                    )
                finally:
                    _restore_writable_tree(workspace_dir)

            cap_ctrl.record_attempt()
            cell = {
                "repeat": rep,
                "expected": len(case["answer_key"]["defects"]),
                "status": "error" if res.error else "completed",
                "findings": [] if res.error else res.findings,
                "http_429": res.http_429,
            }
            if res.error:
                cell["error"] = res.error

            if existing is not None:
                case_entry["results"] = [r for r in case_entry["results"] if r["repeat"] != rep]
            case_entry["results"].append(cell)
            case_entry["results"].sort(key=lambda r: r["repeat"])
            results_by_id[cid] = case_entry

            state["overrides"] = list(cap_ctrl.overrides)
            state["updated_at"] = _format_utc(now_clock())

            if res.error:
                try:
                    breaker.record_failure(res.error, http_429=res.http_429)
                except CircuitBreakerError as exc:
                    state["circuit_breaker"] = breaker.to_dict()
                    state["halt_reason"] = str(exc)
                    state["status"] = "incomplete"
                    state["finished_at"] = _format_utc(now_clock())
                    _write_json_atomic(staging_file, state)
                    halted = True
                    break
            else:
                breaker.record_success()

            state["circuit_breaker"] = breaker.to_dict()
            _write_json_atomic(staging_file, state)

        if halted:
            break

    state["overrides"] = list(cap_ctrl.overrides)
    state["circuit_breaker"] = breaker.to_dict()
    state["updated_at"] = _format_utc(now_clock())
    state["finished_at"] = _format_utc(now_clock())
    all_completed = (
        not halted
        and all(
            len(entry["results"]) == repeats and all(r.get("status") == "completed" for r in entry["results"])
            for entry in state["cases"]
        )
    )
    if not halted:
        state["halt_reason"] = None
    state["status"] = "completed" if all_completed else "incomplete"
    _write_json_atomic(staging_file, state)
    return state, staging_file


USAGE = (
    "usage: review_eval_runner.py --tool {claude,agy,codex,custom,mock} --cases-dir DIR --staging-dir DIR\n"
    "                             (--manifest MANIFEST.json | --case CASE.json [...])\n"
    "                             [--custom-cmd-json JSON | --custom-arg ARG ...]\n"
    "                             [--source-repo DIR] [--model VERSION] [--repeats N]\n"
    "                             [--run-mode {manual,scheduled}] [--auth-mode {api_key,keyproxy,subscription,local}]\n"
    "                             [--cap N] [--timeout SEC] [--instructions-file FILE]\n"
    "                             [--resume STAGING.json] [--runs-dir DIR]"
)


def _main(argv: list[str]) -> int:
    opts: dict[str, object] = {"case": [], "custom_arg": []}
    i = 0
    while i < len(argv):
        flag = argv[i]
        if flag in (
            "--tool",
            "--cases-dir",
            "--staging-dir",
            "--manifest",
            "--custom-cmd-json",
            "--source-repo",
            "--model",
            "--repeats",
            "--run-mode",
            "--auth-mode",
            "--cap",
            "--timeout",
            "--instructions-file",
            "--resume",
            "--runs-dir",
        ):
            if i + 1 >= len(argv):
                print(USAGE, file=sys.stderr)
                return 2
            opts[flag] = argv[i + 1]
            i += 2
        elif flag == "--case":
            if i + 1 >= len(argv):
                print(USAGE, file=sys.stderr)
                return 2
            case_list = opts["case"]
            assert isinstance(case_list, list)
            case_list.append(argv[i + 1])
            i += 2
        elif flag == "--custom-arg":
            if i + 1 >= len(argv):
                print(USAGE, file=sys.stderr)
                return 2
            custom_args = opts["custom_arg"]
            assert isinstance(custom_args, list)
            custom_args.append(argv[i + 1])
            i += 2
        else:
            print(USAGE, file=sys.stderr)
            return 2

    tool = opts.get("--tool")
    cases_dir_raw = opts.get("--cases-dir")
    staging_dir_raw = opts.get("--staging-dir")
    if not isinstance(tool, str) or not isinstance(cases_dir_raw, str) or not isinstance(staging_dir_raw, str):
        print(USAGE, file=sys.stderr)
        return 2

    manifest_raw = opts.get("--manifest")
    case_list = opts["case"]
    assert isinstance(case_list, list)
    if manifest_raw is None and not case_list:
        print(USAGE, file=sys.stderr)
        return 2

    try:
        repeats = int(str(opts.get("--repeats", DEFAULT_REPEATS)))
        soft_cap = int(str(opts.get("--cap", DEFAULT_MANUAL_SOFT_CAP)))
        raw_timeout = opts.get("--timeout")
        timeout_int = int(str(raw_timeout).strip(), 10) if raw_timeout is not None else None
    except ValueError:
        print(USAGE, file=sys.stderr)
        return 2

    instructions = DEFAULT_INSTRUCTIONS
    if isinstance(opts.get("--instructions-file"), str):
        try:
            instructions = Path(str(opts["--instructions-file"])).read_text(encoding="utf-8")
        except OSError as exc:
            print(f"ERROR: cannot read instructions file: {exc.__class__.__name__}", file=sys.stderr)
            return 2

    custom_cmd_json = opts.get("--custom-cmd-json")
    custom_args = opts["custom_arg"]
    assert isinstance(custom_args, list)
    if tool != "custom" and (custom_cmd_json is not None or custom_args):
        print(USAGE, file=sys.stderr)
        return 2

    adapter_kwargs: dict[str, object] = {}
    if isinstance(opts.get("--model"), str):
        adapter_kwargs["model_version"] = str(opts["--model"])
    try:
        if tool == "custom":
            adapter_kwargs["command"] = rva.parse_custom_command_args(
                custom_cmd_json=str(custom_cmd_json) if isinstance(custom_cmd_json, str) else None,
                custom_args=[str(a) for a in custom_args] if custom_args else None,
            )
        if timeout_int is not None:
            validated_timeout = rva.validate_timeout_sec(timeout_int)
            if tool != "mock":
                adapter_kwargs["timeout_sec"] = validated_timeout
        adapter = rva.get_adapter(tool, **adapter_kwargs)
        state, staging_file = run_evaluation(
            adapter=adapter,
            cases_dir=Path(cases_dir_raw),
            staging_dir=Path(staging_dir_raw),
            case_paths=[Path(p) for p in case_list] if case_list else None,
            manifest_path=Path(str(manifest_raw)) if isinstance(manifest_raw, str) else None,
            source_repo=Path(str(opts["--source-repo"])) if isinstance(opts.get("--source-repo"), str) else None,
            instructions=instructions,
            repeats=repeats,
            run_mode=str(opts.get("--run-mode", "manual")),
            auth_mode=str(opts.get("--auth-mode", "local")),
            soft_cap=soft_cap,
            hard_ceiling=DEFAULT_HARD_CEILING,
            resume_path=Path(str(opts["--resume"])) if isinstance(opts.get("--resume"), str) else None,
            runs_dir=Path(str(opts["--runs-dir"])) if isinstance(opts.get("--runs-dir"), str) else None,
        )
    except (ValueError, RunnerError, rvc.CaseError, rvr.RecordError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"ERROR: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 2

    summary = {
        "run_id": state["run_id"],
        "status": state["status"],
        "halt_reason": state["halt_reason"],
        "staging_file": str(staging_file),
        "cases": len(state["cases"]),
        "repeats": state["repeats"],
    }
    print(json.dumps(summary, indent=2))
    return 0 if state["status"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
