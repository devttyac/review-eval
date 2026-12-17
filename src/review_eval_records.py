#!/usr/bin/env python3
"""review-eval case-set manifests and run records: formats, checks and the compare rule.

Standard library only. Reuses the schema checker, secret patterns and answer-key
needles of review_eval_case.py so the two formats follow one set of rules.

    python3 -I -B review_eval_records.py manifest MANIFEST.json [--cases-dir DIR]
    python3 -I -B review_eval_records.py run RUN.json [--manifest MANIFEST.json --cases-dir DIR]
    python3 -I -B review_eval_records.py compare RUN_A.json RUN_B.json
    python3 -I -B review_eval_records.py report RUN.json --cases-dir DIR [--manifest MANIFEST.json]

Exit codes: 0 valid / compared, 1 invalid, 2 usage or read error.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import math
import os
import re
import secrets
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:  # needed under python3 -I, which drops the script's folder
    sys.path.insert(0, str(HERE))

import review_eval_case as rec  # noqa: E402

MANIFEST_SCHEMA_PATH = HERE / "manifest.schema.json"
RUN_SCHEMA_PATH = HERE / "run.schema.json"

HOLDOUT_MIN_BUG_CASES = 20      # from this many bug cases on, a held-out group is required
HOLDOUT_MIN_SHARE = 0.25        # "about one third" of bug cases, enforced as 25%..40%
HOLDOUT_MAX_SHARE = 0.40
MIN_REPEATS = 3
MIN_POWER_BUG_CASES = 20
FLOAT_TOLERANCE = 1e-9


class RecordError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


# --------------------------------------------------------------------------
# Hashes
# --------------------------------------------------------------------------

def canonical_bytes(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def case_sha256(case: dict) -> str:
    return hashlib.sha256(canonical_bytes(case)).hexdigest()


def set_sha256(entries: list[dict]) -> str:
    rows = sorted(({"id": e["id"], "content_sha256": e["content_sha256"], "heldout": e["heldout"]}
                   for e in entries), key=lambda e: e["id"])
    return hashlib.sha256(canonical_bytes(rows)).hexdigest()


def _structural(obj, schema_path: Path, label: str) -> list[str]:
    schema = rec.load_schema(schema_path)
    errors: list[str] = []
    rec._check(obj, schema, schema, label, errors)
    return errors


def _secret_errors(obj, label: str) -> list[str]:
    return [f"{where}: looks like a secret; remove it"
            for where, text in rec._strings(obj, label)
            if any(p.search(text) for p in rec.SECRET_PATTERNS)]


# --------------------------------------------------------------------------
# Manifest
# --------------------------------------------------------------------------

def manifest_errors(manifest) -> list[str]:
    errors = _structural(manifest, MANIFEST_SCHEMA_PATH, "manifest")
    if errors:
        return errors
    ids = [e["id"] for e in manifest["cases"]]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        errors.append(f"manifest.cases: duplicate case ids {dupes}")
    try:
        _dt.date.fromisoformat(manifest["created"])
    except ValueError:
        errors.append("manifest.created: not a real date")
    if manifest["set_sha256"] != set_sha256(manifest["cases"]):
        errors.append("manifest.set_sha256: does not match the case list; recompute it, and raise version")
    errors.extend(_secret_errors(manifest, "manifest"))
    return errors


def holdout_errors(manifest: dict, cases_by_id: dict) -> list[str]:
    """Once a set has 20 bug cases, about one third of them (25%..40%) must be held out."""
    bug_ids = [e["id"] for e in manifest["cases"] if not cases_by_id[e["id"]]["answer_key"]["healthy"]]
    held = [e["id"] for e in manifest["cases"] if e["heldout"] and e["id"] in bug_ids]
    if len(bug_ids) < HOLDOUT_MIN_BUG_CASES:
        return []
    share = len(held) / len(bug_ids)
    if not HOLDOUT_MIN_SHARE <= share <= HOLDOUT_MAX_SHARE:
        return [f"manifest.cases: {len(bug_ids)} bug cases need about one third held out "
                f"({HOLDOUT_MIN_SHARE:.0%}-{HOLDOUT_MAX_SHARE:.0%}); {len(held)} are held out ({share:.0%})"]
    return []


def check_manifest_against_cases(manifest: dict, cases_by_id: dict) -> list[str]:
    """Every listed case exists, is valid, matches its content hash; the held-out rule holds."""
    errors = manifest_errors(manifest)
    if errors:
        return errors
    for e in manifest["cases"]:
        case = cases_by_id.get(e["id"])
        if case is None:
            errors.append(f"manifest.cases: no case file for '{e['id']}'")
            continue
        if case.get("id") != e["id"]:
            errors.append(f"manifest.cases: file for '{e['id']}' holds case '{case.get('id')}'")
            continue
        if case_sha256(case) != e["content_sha256"]:
            errors.append(f"manifest.cases: '{e['id']}' changed since the set was made (content hash differs)")
        errors.extend(f"case {e['id']}: {m}" for m in rec.validate_case(case))
    if not errors:
        errors.extend(holdout_errors(manifest, cases_by_id))
    return errors


def load_cases_dir(cases_dir: Path) -> dict:
    cases = {}
    for path in sorted(Path(cases_dir).glob("*.json")):
        with open(path, encoding="utf-8") as fh:
            case = json.load(fh)
        if isinstance(case, dict) and isinstance(case.get("id"), str):
            cid = case["id"]
            if cid in cases:
                raise RecordError([f"cases_dir: duplicate case id '{cid}' in {path.name}"])
            cases[cid] = case
    return cases


# --------------------------------------------------------------------------
# Run record: scores
# --------------------------------------------------------------------------

def repeat_scores(case_results: list[dict], repeat: int) -> dict:
    """Recall = caught / expected over bug cases; Noise = extras per healthy case.
    Failed review cells ('error' in r) are excluded as not-run, never counted as misses."""
    rows = [r for c in case_results for r in c["results"] if r["repeat"] == repeat and "error" not in r]
    expected = sum(r["expected"] for r in rows if r["expected"] > 0)
    caught = sum(r["caught"] for r in rows if r["expected"] > 0)
    healthy = [r for r in rows if r["expected"] == 0]
    return {
        "recall": caught / expected if expected else None,
        "noise": sum(r["extras"] for r in healthy) / len(healthy) if healthy else None,
    }


def _mean(values):
    vals = [v for v in values if v is not None]
    return statistics.fmean(vals) if vals else None


def _stdev(values):
    vals = [v for v in values if v is not None]
    return statistics.stdev(vals) if len(vals) >= 2 else None


def compute_totals(case_results: list[dict], repeats: int) -> dict:
    per = [repeat_scores(case_results, n) for n in range(1, repeats + 1)]
    return {
        "per_repeat": per,
        "recall": _mean(p["recall"] for p in per),
        "noise": _mean(p["noise"] for p in per),
        "recall_stdev": _stdev(p["recall"] for p in per),
        "noise_stdev": _stdev(p["noise"] for p in per),
    }


def _same(a, b) -> bool:
    if a is None or b is None:
        return a is b
    return math.isclose(a, b, rel_tol=0, abs_tol=FLOAT_TOLERANCE)


# --------------------------------------------------------------------------
# Run record: validation
# --------------------------------------------------------------------------

def _parse_utc(value: str) -> _dt.datetime | None:
    if not isinstance(value, str) or not value.endswith("Z"):
        return None
    try:
        return _dt.datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        return None


_OPENAI_REASONING_RE = re.compile(r"\bo[134](?:[-_ ]|$)")


def infer_provider_family(tool_name: str, model_name: str = "", model_version: str = "") -> str:
    """Infer the model provider family from model identifiers first, then tool_name."""
    model_text = f"{model_name} {model_version}".strip().lower()
    tool_text = tool_name.strip().lower()
    for text in (model_text, tool_text):
        if not text:
            continue
        if "claude" in text or "anthropic" in text:
            return "anthropic"
        if "gemini" in text or "agy" in text or "google" in text:
            return "google"
        if "gpt" in text or "codex" in text or "openai" in text or _OPENAI_REASONING_RE.search(text):
            return "openai"
        if "llama" in text or "meta" in text:
            return "meta"
        if "deepseek" in text:
            return "deepseek"
        if "qwen" in text or "alibaba" in text:
            return "alibaba"
        if "mistral" in text or "mixtral" in text or "codestral" in text:
            return "mistral"
        if "cohere" in text or "command-r" in text:
            return "cohere"
        if "grok" in text or "xai" in text:
            return "xai"
    if tool_text == "mock" or model_name.strip().lower().startswith("mock"):
        return "mock"
    return "unknown"


def run_errors(run) -> list[str]:
    errors = _structural(run, RUN_SCHEMA_PATH, "run")
    if errors:
        return errors
    if rec.TASK_TYPE_RE.fullmatch(run["task_type"]) is None:
        errors.append(
            f"run.task_type: invalid task_type slug {run['task_type']!r} "
            "(must match ^[a-z][a-z0-9_-]{1,63}$)"
        )
    n = run["repeats"]
    if n < MIN_REPEATS:
        errors.append(f"run.repeats: at least {MIN_REPEATS} repeats are required (got {n})")
    started_dt = _parse_utc(run["started_at"])
    finished_dt = _parse_utc(run["finished_at"])
    if started_dt is None:
        errors.append("run.started_at: not a real UTC timestamp")
    if finished_dt is None:
        errors.append("run.finished_at: not a real UTC timestamp")
    if started_dt is not None and finished_dt is not None and finished_dt < started_dt:
        errors.append("run.finished_at: is before started_at")
    if run["run_mode"] == "scheduled" and run["overrides"]:
        errors.append("run.overrides: a scheduled run has no overrides; it stops and needs a new approved run")
    prev_cap = run["cap"]["reviews_per_runner"]
    for i, o in enumerate(run["overrides"]):
        where = f"run.overrides[{i}]"
        if not o["reason"].strip() or "\n" in o["reason"]:
            errors.append(f"{where}.reason: needs a one-line reason")
        if o["override_value"] <= o["cap_value"]:
            errors.append(f"{where}: override_value must be above cap_value")
        if o["cap_value"] != prev_cap:
            errors.append(f"{where}.cap_value: must equal the cap in force ({prev_cap})")
        override_dt = _parse_utc(o["time"])
        if override_dt is None:
            errors.append(f"{where}.time: not a real UTC timestamp")
        elif started_dt is not None and finished_dt is not None and not started_dt <= override_dt <= finished_dt:
            errors.append(f"{where}.time: outside the run")
        prev_cap = o["override_value"]
    if "seeds" in run and len(run["seeds"]) != n:
        errors.append(f"run.seeds: needs one seed per repeat ({n})")
    if "judge" in run:
        judge = run["judge"]
        for field in ("model_name", "model_version", "tool_name", "tool_version", "provider_family"):
            if not judge[field].strip():
                errors.append(f"run.judge.{field}: must not be blank")
        rev = run["reviewer"]
        rev_family = infer_provider_family(rev["tool_name"], rev["model_name"], rev["model_version"])
        judge_family = judge["provider_family"].strip().lower()
        inferred_judge = infer_provider_family(
            judge["tool_name"], judge["model_name"], judge["model_version"]
        )
        if judge_family == "unknown":
            errors.append("run.judge.provider_family: must not be 'unknown'")
        elif inferred_judge not in ("unknown", "mock") and judge_family != inferred_judge:
            errors.append(
                f"run.judge.provider_family: '{judge_family}' does not match inferred family '{inferred_judge}'"
            )
        same_family = rev_family != "unknown" and judge_family == rev_family
        relation = judge.get("family_relation")
        if same_family:
            if relation != "same_family":
                errors.append(
                    f"run.judge.provider_family: judge family '{judge_family}' must differ from reviewer family '{rev_family}' "
                    "unless judge.family_relation is 'same_family'"
                )
        elif relation == "same_family":
            errors.append(
                "run.judge.family_relation: cannot be 'same_family' when judge family differs from reviewer family"
            )
    if len(run["totals"]["per_repeat"]) != n:
        errors.append(f"run.totals.per_repeat: needs one entry per repeat ({n})")
    ids = [c["id"] for c in run["cases"]]
    if len(ids) != len(set(ids)):
        errors.append("run.cases: duplicate case ids")
    for i, c in enumerate(run["cases"]):
        where = f"run.cases[{i}]"
        if sorted(r["repeat"] for r in c["results"]) != list(range(1, n + 1)):
            errors.append(f"{where}.results: needs exactly repeats 1..{n}")
        expected_counts = {r["expected"] for r in c["results"]}
        if len(expected_counts) > 1:
            errors.append(f"{where}.results: expected differs between repeats")
        for j, r in enumerate(c["results"]):
            rw = f"{where}.results[{j}]"
            if r["caught"] > r["expected"]:
                errors.append(f"{rw}: caught is more than expected")
            if any(f["matched"] and f.get("duplicate", False) for f in r["findings"]):
                errors.append(f"{rw}: a finding cannot be both matched and duplicate")
            matched = sum(1 for f in r["findings"] if f["matched"])
            duplicates = sum(1 for f in r["findings"] if f.get("duplicate", False))
            if matched != r["caught"]:
                errors.append(f"{rw}: caught ({r['caught']}) differs from matched findings ({matched})")
            if len(r["findings"]) - matched - duplicates != r["extras"]:
                errors.append(f"{rw}: extras ({r['extras']}) differs from unmatched findings (excluding duplicates)")
            if "error" in r and not r["error"].strip():
                errors.append(f"{rw}.error: error message must not be blank")
            if "error" in r and r["findings"]:
                errors.append(f"{rw}: a failed review has no findings")
    if not errors:
        want = compute_totals(run["cases"], n)
        got = run["totals"]
        for k in ("recall", "noise", "recall_stdev", "noise_stdev"):
            if not _same(got[k], want[k]):
                errors.append(f"run.totals.{k}: {got[k]} does not match the case results ({want[k]})")
        for idx, (g, w) in enumerate(zip(got["per_repeat"], want["per_repeat"])):
            for k in ("recall", "noise"):
                if not _same(g[k], w[k]):
                    errors.append(f"run.totals.per_repeat[{idx}].{k}: does not match the case results")
    errors.extend(_secret_errors(run, "run"))
    return errors


def check_run_against_set(run: dict, manifest: dict, cases_by_id: dict) -> list[str]:
    """The run belongs to this exact set, lists only visible cases, and holds no answer-key text."""
    errors = run_errors(run) + manifest_errors(manifest)
    if errors:
        return errors
    if run["set_id"] != manifest["set_id"] or run["set_sha256"] != manifest["set_sha256"]:
        return ["run.set_sha256: the run was made on a different set or set version"]
    visible = {e["id"] for e in manifest["cases"] if not e["heldout"]}
    held = {e["id"] for e in manifest["cases"] if e["heldout"]}
    listed = {c["id"] for c in run["cases"]}
    if listed & held:
        errors.append(f"run.cases: held-out cases must be reported as a total only: {sorted(listed & held)}")
    if visible - listed:
        errors.append(f"run.cases: visible cases with no result: {sorted(visible - listed)}")
    if listed - visible - held:
        errors.append(f"run.cases: cases not in the set: {sorted(listed - visible - held)}")
    if held and run["heldout_totals"] is None:
        errors.append("run.heldout_totals: the set has held-out cases, so their total is required")
    if not held and run["heldout_totals"] is not None:
        errors.append("run.heldout_totals: the set has no held-out cases")
    if held and run["heldout_totals"] is not None and run["heldout_totals"]["cases"] != len(held):
        errors.append(f"run.heldout_totals.cases: the set holds out {len(held)} cases")
    run_strings = list(rec._strings(run, "run"))
    for hid in held:  # a held-out id anywhere would let a reader find its result
        if any(hid in text for _, text in run_strings):
            errors.append(f"run: names held-out case '{hid}'")
    for c in run["cases"]:
        case = cases_by_id.get(c["id"])
        if case is None:
            continue
        if case["reviewer_visible"]["task_type"] != run["task_type"]:
            errors.append(f"run.cases: '{c['id']}' is a {case['reviewer_visible']['task_type']} case")
        n_defects = len(case["answer_key"]["defects"])
        if any(r["expected"] != n_defects for r in c["results"]):
            errors.append(f"run.cases: '{c['id']}' expected must be {n_defects}")
    for cid, case in cases_by_id.items():
        for name, needle in rec._answer_key_needles(case):
            if name.endswith(".section"):
                continue  # a reviewer may name the same heading; that is a finding, not a leak
            low = needle.lower()
            for where, text in run_strings:
                if low in text.lower():
                    errors.append(f"{where}: holds answer-key text ({cid} {name})")
    return errors


# --------------------------------------------------------------------------
# Immutability: write once, never overwrite
# --------------------------------------------------------------------------

def new_run_id(now: _dt.datetime | None = None) -> str:
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return f"run-{now.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(4)}"


def write_run_record(run: dict, runs_dir: Path) -> Path:
    """Write a valid record as <runs_dir>/<run_id>.json, read-only. Refuses to replace any file."""
    errors = run_errors(run)
    if errors:
        raise RecordError(errors)
    runs_dir = Path(runs_dir)
    target = runs_dir / f"{run['run_id']}.json"
    data = json.dumps(run, indent=2, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n"
    try:
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o444)
    except FileExistsError:
        raise RecordError([f"run.run_id: {run['run_id']} already exists; a run record is never "
                           "overwritten, so a new run needs a new id"]) from None
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return target


def load_run_record(path: Path) -> dict:
    """Read a stored record; its file name must be its run_id."""
    path = Path(path)
    with open(path, encoding="utf-8") as fh:
        run = json.load(fh)
    errors = run_errors(run)
    if not errors and path.stem != run["run_id"]:
        errors.append(f"run.run_id: file {path.name} holds run {run['run_id']}; records are never renamed or copied over")
    if errors:
        raise RecordError(errors)
    return run


# --------------------------------------------------------------------------
# Compare rule
# --------------------------------------------------------------------------

def _spread(run: dict, metric: str) -> float | None:
    vals = [p[metric] for p in run["totals"]["per_repeat"] if p[metric] is not None]
    return (max(vals) - min(vals)) if vals else None


def compare_runs(a: dict, b: dict) -> dict:
    """Comparable only on the same (resolved model ID, tool version, prompt hash, set hash)
    and task type, with no failed reviews and N >= 3 repeats.
    Changes are measured as paired per-case flips against max(spread, one case flip).
    Under 20 bug cases, reports 'insufficient power' instead of a verdict."""
    for name, run in (("a", a), ("b", b)):
        errs = run_errors(run)
        if errs:
            return {"comparable": False, "reason": f"run {name} is not a valid record: {errs[0]}"}
    if a["set_sha256"] != b["set_sha256"]:
        return {"comparable": False, "reason": "different case sets (set_sha256 differs)"}
    if a["task_type"] != b["task_type"]:
        return {"comparable": False, "reason": "different task types"}
    failed = [run["run_id"] for run in (a, b)
              if any("error" in r for c in run["cases"] for r in c["results"])]
    if failed:
        return {"comparable": False, "reason": f"partial run (failed reviews) in {failed}"}
    identity_diffs = []
    if a["reviewer"]["model_version"] != b["reviewer"]["model_version"]:
        identity_diffs.append("resolved model ID (model_version)")
    if a["reviewer"]["tool_name"] != b["reviewer"]["tool_name"]:
        identity_diffs.append("tool_name")
    if a["reviewer"]["tool_version"] != b["reviewer"]["tool_version"]:
        identity_diffs.append("tool_version")
    if a["instructions_sha256"] != b["instructions_sha256"]:
        identity_diffs.append("prompt hash (instructions_sha256)")
    if ("judge" in a) != ("judge" in b):
        identity_diffs.append("judge identity (present in only one run)")
    elif "judge" in a and "judge" in b:
        for field in ("model_version", "tool_name", "tool_version", "instructions_sha256", "provider_family"):
            if a["judge"][field] != b["judge"][field]:
                identity_diffs.append(f"judge.{field}")
        if a["judge"].get("family_relation") != b["judge"].get("family_relation"):
            identity_diffs.append("judge.family_relation")
    if identity_diffs:
        return {"comparable": False, "reason": f"comparison identity differs: {', '.join(identity_diffs)}"}
    by_id_a = {c["id"]: c["results"] for c in a["cases"]}
    by_id_b = {c["id"]: c["results"] for c in b["cases"]}
    if set(by_id_a) != set(by_id_b):
        return {"comparable": False, "reason": "different visible case lists"}

    bug_ids = sorted(cid for cid, res in by_id_a.items() if res and res[0]["expected"] > 0)
    healthy_ids = sorted(cid for cid, res in by_id_a.items() if res and res[0]["expected"] == 0)

    def _caught_in_run(results: list[dict]) -> bool:
        """Return True if the case's aggregate catch rate across repeats is >= 0.5.
        For single-defect cases this is majority-caught across repeats; for multi-defect
        cases it evaluates total caught / total expected defects across all repeats."""
        total_exp = sum(r["expected"] for r in results)
        total_caught = sum(r["caught"] for r in results)
        return total_exp > 0 and (total_caught / total_exp) >= 0.5

    gained = [cid for cid in bug_ids if not _caught_in_run(by_id_a[cid]) and _caught_in_run(by_id_b[cid])]
    lost = [cid for cid in bug_ids if _caught_in_run(by_id_a[cid]) and not _caught_in_run(by_id_b[cid])]
    net_flips = len(gained) - len(lost)

    metrics = []
    for m in ("recall", "noise"):
        va, vb = a["totals"][m], b["totals"][m]
        sa, sb = _spread(a, m), _spread(b, m)
        row = {"metric": m, "a": va, "b": vb}
        if m == "recall":
            if va is None or vb is None or not bug_ids:
                row.update(delta=None, spread=None, one_case_flip=None, threshold=None, verdict="not measured")
            else:
                delta = net_flips / len(bug_ids)
                spread = max(sa, sb) if sa is not None and sb is not None else None
                one_case_flip = 1.0 / len(bug_ids)
                threshold = None if spread is None else max(spread, one_case_flip)
                if len(bug_ids) < MIN_POWER_BUG_CASES:
                    verdict = "insufficient power"
                elif threshold is not None and abs(delta) > threshold + FLOAT_TOLERANCE:
                    verdict = "real change"
                else:
                    verdict = "no reliable change"
                row.update(delta=delta, spread=spread, one_case_flip=one_case_flip,
                           threshold=threshold, verdict=verdict)
        else:
            if va is None or vb is None or not healthy_ids:
                row.update(delta=None, spread=None, one_case_flip=None, threshold=None, verdict="not measured")
            else:
                delta = vb - va
                spread = max(sa, sb) if sa is not None and sb is not None else None
                one_case_flip = 1.0 / len(healthy_ids)
                threshold = None if spread is None else max(spread, one_case_flip)
                if len(bug_ids) < MIN_POWER_BUG_CASES:
                    verdict = "insufficient power"
                elif threshold is not None and abs(delta) > threshold + FLOAT_TOLERANCE:
                    verdict = "real change"
                else:
                    verdict = "no reliable change"
                row.update(delta=delta, spread=spread, one_case_flip=one_case_flip,
                           threshold=threshold, verdict=verdict)
        metrics.append(row)
    return {
        "comparable": True,
        "bug_cases": len(bug_ids),
        "paired_flips": {"gained": gained, "lost": lost, "net": net_flips},
        "metrics": metrics,
    }


# --------------------------------------------------------------------------
# Public-PR split report (Condition (a)13)
# --------------------------------------------------------------------------

def is_public_pr_case(case: dict) -> bool:
    """Return True for cases sourced from public pull requests."""
    key = case.get("answer_key", {})
    if key.get("source_adapter") == "github_pr":
        return True
    prov = key.get("provenance", {})
    return "pr_number" in prov or "fix_pr_number" in prov


def _summarize_split(case_results: list[dict], repeats: int) -> dict:
    totals = compute_totals(case_results, repeats)
    bug_cases = sum(1 for c in case_results if c["results"] and c["results"][0]["expected"] > 0)
    healthy_cases = sum(1 for c in case_results if c["results"] and c["results"][0]["expected"] == 0)
    failed_cells = sum(1 for c in case_results for r in c["results"] if "error" in r)
    return {
        "cases": len(case_results),
        "bug_cases": bug_cases,
        "healthy_cases": healthy_cases,
        "failed_cells": failed_cells,
        "recall": totals["recall"],
        "noise": totals["noise"],
        "recall_stdev": totals["recall_stdev"],
        "noise_stdev": totals["noise_stdev"],
        "per_repeat": totals["per_repeat"],
    }


def split_by_source_report(run: dict, cases_by_id: dict, manifest: dict | None = None) -> dict:
    """Report visible recall, noise, and case counts separately for public_pr vs non_public cases.

    Failed cells ('error' in result) are excluded as not-run. Held-out cases are never
    included in visible splits and appear only through heldout_totals."""
    errors = check_run_against_set(run, manifest, cases_by_id) if manifest is not None else run_errors(run)
    if errors:
        raise RecordError(errors)

    public_pr_results: list[dict] = []
    non_public_results: list[dict] = []
    for entry in run["cases"]:
        cid = entry["id"]
        case = cases_by_id.get(cid)
        if case is None:
            raise RecordError([f"run.cases: no case file for '{cid}'"])
        if is_public_pr_case(case):
            public_pr_results.append(entry)
        else:
            non_public_results.append(entry)

    repeats = run["repeats"]
    return {
        "run_id": run["run_id"],
        "set_id": run["set_id"],
        "set_sha256": run["set_sha256"],
        "task_type": run["task_type"],
        "repeats": repeats,
        "overall": _summarize_split(run["cases"], repeats),
        "public_pr": _summarize_split(public_pr_results, repeats),
        "non_public": _summarize_split(non_public_results, repeats),
        "heldout_totals": run["heldout_totals"],
    }


# --------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------

def _load_json(path: str):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _report(name: str, errors: list[str]) -> int:
    if errors:
        print(f"INVALID {name}")
        for e in errors:
            print(f"  - {e}")
        return 1
    print(f"OK {name}")
    return 0


USAGE = ("usage: review_eval_records.py manifest MANIFEST.json [--cases-dir DIR]\n"
         "       review_eval_records.py run RUN.json [--manifest MANIFEST.json --cases-dir DIR]\n"
         "       review_eval_records.py compare RUN_A.json RUN_B.json\n"
         "       review_eval_records.py report RUN.json --cases-dir DIR [--manifest MANIFEST.json]")


def _main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("manifest", "run", "compare", "report"):
        print(USAGE, file=sys.stderr)
        return 2
    cmd, rest = argv[0], argv[1:]
    opts = {}
    positional = []
    i = 0
    while i < len(rest):
        if rest[i] in ("--cases-dir", "--manifest"):
            if i + 1 >= len(rest):
                print(USAGE, file=sys.stderr)
                return 2
            opts[rest[i]] = rest[i + 1]
            i += 2
        else:
            positional.append(rest[i])
            i += 1
    try:
        if cmd == "manifest" and len(positional) == 1:
            m = _load_json(positional[0])
            if "--cases-dir" in opts:
                return _report(positional[0], check_manifest_against_cases(m, load_cases_dir(Path(opts["--cases-dir"]))))
            return _report(positional[0], manifest_errors(m))
        if cmd == "run" and len(positional) == 1:
            run = _load_json(positional[0])
            if ("--manifest" in opts) != ("--cases-dir" in opts):
                print(USAGE, file=sys.stderr)
                return 2
            if "--manifest" in opts:
                return _report(positional[0], check_run_against_set(
                    run, _load_json(opts["--manifest"]), load_cases_dir(Path(opts["--cases-dir"]))))
            errors = run_errors(run)
            if not errors and Path(positional[0]).stem != run["run_id"]:
                errors.append("run.run_id: the file name must be the run_id")
            return _report(positional[0], errors)
        if cmd == "compare" and len(positional) == 2:
            result = compare_runs(_load_json(positional[0]), _load_json(positional[1]))
            print(json.dumps(result, indent=2))
            return 0 if result["comparable"] else 1
        if cmd == "report" and len(positional) == 1 and "--cases-dir" in opts:
            run = _load_json(positional[0])
            cases = load_cases_dir(Path(opts["--cases-dir"]))
            manifest = _load_json(opts["--manifest"]) if "--manifest" in opts else None
            result = split_by_source_report(run, cases, manifest=manifest)
            if Path(positional[0]).stem != run["run_id"]:
                return _report(positional[0], ["run.run_id: the file name must be the run_id"])
            print(json.dumps(result, indent=2))
            return 0
    except RecordError as exc:
        return _report(positional[0], exc.errors)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"ERROR: cannot read: {exc.__class__.__name__}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as exc:
        print(f"INVALID: not valid JSON (line {exc.lineno})")
        return 1
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
