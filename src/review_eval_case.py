#!/usr/bin/env python3
"""review-eval case format: validation and the reviewer-visible projection.

Standard library only; runs under ``python3 -I -B``.

Structure comes from ``case.schema.json`` (the single structural contract),
enforced here by a small interpreter for the JSON Schema keywords that file
uses. Cross-field rules the schema cannot express are applied afterwards; they
are listed in ``semantic_errors`` and in docs/README.md.

The answer key (label, adapter, healthy flag, defects, provenance) must never
reach a runner. ``reviewer_view`` is the only supported way to hand a case to
a runner: it refuses invalid cases and copies an allowlist, never the answer
key.

CLI::

    python3 -I -B review_eval_case.py [--cases-root DIR] CASE.json [CASE.json ...]

Exit codes: 0 every case valid; 1 at least one case invalid; 2 usage or I/O
error (nothing could be checked for that input).
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import sys
from pathlib import Path, PurePosixPath

SCHEMA_PATH = Path(__file__).resolve().parent / "case.schema.json"

# Words that would tell a reviewer what the case is. Matched as whole hyphen-
# separated tokens of the case id.
LEAKY_ID_TOKENS = {
    "bug", "bugs", "fix", "fixed", "fixes", "defect", "defects", "healthy",
    "control", "synthetic", "planted", "replant", "regression", "broken",
    "vuln", "bypass", "incident", "retro",
}

# Secret-shaped strings. A case file is committed and shared, so any match is
# rejected rather than masked.
SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password|passwd)\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+]{12,}"),
]

MIN_SHA_PREFIX = 7  # a fix SHA prefix this long in visible text counts as a leak

# Which artifact kinds each review type may be given. Documented in docs/README.md.
TASK_ARTIFACT_KINDS = {
    "code_review": {"diff", "config"},
    "security_review": {"diff", "document", "plan", "config"},
    "conformance_review": {"diff", "document", "plan"},
    "document_audit": {"document", "plan"},
    "plan_audit": {"plan"},
    "gaps_review": {"document", "plan"},
}

# Which change kinds can carry each artifact kind: a diff is always a change,
# a whole document or plan can be a change or one stored snapshot.
ARTIFACT_CHANGE_KINDS = {
    "diff": {"git", "diff"},
    "document": {"git", "diff", "snapshot"},
    "plan": {"git", "diff", "snapshot"},
    "config": {"git", "diff", "snapshot"},
}

# The stored file each change kind points at, for the fingerprint check.
STORED_FILE_FIELDS = {"diff": ("diff_path", "diff_sha256"), "snapshot": ("artifact_path", "artifact_sha256")}


class CaseError(ValueError):
    """Raised when a case is invalid and an operation needs a valid one."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def load_schema(path: Path = SCHEMA_PATH) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


# --------------------------------------------------------------------------
# Structural check: interpreter for the JSON Schema subset case.schema.json uses
# --------------------------------------------------------------------------

_SUPPORTED = {
    "$schema", "$id", "$defs", "$ref", "title", "description", "type",
    "properties", "required", "additionalProperties", "enum", "const",
    "pattern", "minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems",
    "items", "oneOf", "default",  # default is an annotation only; never applied
}


def _type_ok(value, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    raise ValueError(f"unsupported schema type {name!r}")


def _resolve(schema_root: dict, ref: str) -> dict:
    if not ref.startswith("#/"):
        raise ValueError(f"unsupported $ref {ref!r}")
    node = schema_root
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def _check(value, schema: dict, root: dict, where: str, errors: list[str]) -> None:
    unknown = set(schema) - _SUPPORTED
    if unknown:
        raise ValueError(f"schema uses unsupported keywords {sorted(unknown)} at {where}")

    if "$ref" in schema:
        _check(value, _resolve(root, schema["$ref"]), root, where, errors)
        return

    if "oneOf" in schema:
        branch_errors = []
        for branch in schema["oneOf"]:
            errs: list[str] = []
            _check(value, branch, root, where, errs)
            branch_errors.append(errs)
        passing = [e for e in branch_errors if not e]
        if len(passing) == 1:
            return
        if len(passing) > 1:
            errors.append(f"{where}: matches more than one allowed shape")
            return
        errors.extend(min(branch_errors, key=len))
        return

    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_type_ok(value, t) for t in types):
            errors.append(f"{where}: expected {' or '.join(types)}, got {type(value).__name__}")
            return

    if "const" in schema and value != schema["const"]:
        errors.append(f"{where}: must be {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: must be one of {schema['enum']}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{where}: shorter than {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{where}: longer than {schema['maxLength']} characters")
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            errors.append(f"{where}: does not match the required format")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{where}: below minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{where}: above maximum {schema['maximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{where}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{where}: more than {schema['maxItems']} items")
        if "items" in schema:
            for i, item in enumerate(value):
                _check(item, schema["items"], root, f"{where}[{i}]", errors)

    if isinstance(value, dict):
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{where}: missing required field '{key}'")
        if schema.get("additionalProperties") is False:
            for key in value:
                if key not in props:
                    errors.append(f"{where}: unknown field '{key}'")
        for key, sub in props.items():
            if key in value:
                _check(value[key], sub, root, f"{where}.{key}", errors)


def structural_errors(case, schema: dict | None = None) -> list[str]:
    schema = schema or load_schema()
    errors: list[str] = []
    _check(case, schema, schema, "case", errors)
    return errors


# --------------------------------------------------------------------------
# Cross-field rules the schema cannot express
# --------------------------------------------------------------------------

def _bad_rel_path(p: str) -> bool:
    if p.startswith("/") or "\\" in p or re.match(r"^[A-Za-z]:", p):
        return True
    return any(part in ("..", "") for part in PurePosixPath(p).parts) or ".." in p.split("/")


def _strings(node, path="case"):
    """Yield (path, string) for every string value in a JSON tree."""
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from _strings(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _strings(v, f"{path}[{i}]")


def semantic_errors(case: dict) -> list[str]:
    """Rules applied only to a structurally valid case."""
    errors: list[str] = []
    visible = case["reviewer_visible"]
    key = case["answer_key"]
    defects = key["defects"]
    prov = key["provenance"]

    # Case id must be neutral.
    tokens = set(case["id"].split("-"))
    leaky = sorted(tokens & LEAKY_ID_TOKENS)
    if leaky:
        errors.append(f"case.id: contains words that reveal the answer: {leaky}")

    # Change endpoints.
    change = visible["change"]
    if change["kind"] == "git" and change["base_sha"] == change["head_sha"]:
        errors.append("case.reviewer_visible.change: base_sha and head_sha are the same commit")

    # Review type, artifact kind and change kind must fit together.
    task, artifact = visible["task_type"], visible["artifact_kind"]
    if artifact not in TASK_ARTIFACT_KINDS[task]:
        errors.append(f"case.reviewer_visible.artifact_kind: a {task} case cannot review a '{artifact}' "
                      f"(allowed: {sorted(TASK_ARTIFACT_KINDS[task])})")
    if change["kind"] not in ARTIFACT_CHANGE_KINDS[artifact]:
        errors.append(f"case.reviewer_visible.change.kind: a '{artifact}' artifact cannot be given as a '{change['kind']}'")

    # Healthy flag and defect list must agree.
    if key["healthy"] and defects:
        errors.append("case.answer_key: a healthy case must have no defects")
    if not key["healthy"] and not defects:
        errors.append("case.answer_key: a case that is not healthy needs at least one defect")

    # Label and adapter must agree on synthetic.
    if (key["label"] == "synthetic") != (key["source_adapter"] == "synthetic"):
        errors.append("case.answer_key: label 'synthetic' and source_adapter 'synthetic' must be used together")

    # Defects.
    seen = set()
    for i, d in enumerate(defects):
        where = f"case.answer_key.defects[{i}]"
        if d["id"] in seen:
            errors.append(f"{where}.id: duplicate defect id '{d['id']}'")
        seen.add(d["id"])
        has_lines = "line_start" in d or "line_end" in d
        if ("line_start" in d) != ("line_end" in d):
            errors.append(f"{where}: line_start and line_end must be given together")
        elif has_lines and d["line_end"] < d["line_start"]:
            errors.append(f"{where}: line_end is before line_start")
        if artifact == "diff" and not has_lines:
            errors.append(f"{where}: a defect in a diff needs line_start and line_end")
        if artifact in ("document", "plan") and "section" not in d:
            errors.append(f"{where}: a defect in a {artifact} needs a section anchor")
        if artifact == "config" and not has_lines and "section" not in d:
            errors.append(f"{where}: a defect in a config needs line_start/line_end or a section")
        if _bad_rel_path(d["path"]):
            errors.append(f"{where}.path: must be a relative path inside the repo")
        if "\n" in d["expected_finding"] or "\r" in d["expected_finding"]:
            errors.append(f"{where}.expected_finding: must be one line")

    # Provenance a bug case needs, by adapter. Healthy cases carry control_for instead.
    adapter = key["source_adapter"]
    if not key["healthy"]:
        need = {
            "github_pr": ["pr_number"],
            "git_trace": ["fix_sha"],
            "retrospective": ["retro_file", "reviewer_that_missed", "confidence"],
            "synthetic": ["synthetic_method", "synthetic_origin"],
        }[adapter]
        for field in need:
            if field not in prov:
                errors.append(f"case.answer_key.provenance: source_adapter '{adapter}' needs '{field}'")
    elif adapter == "synthetic":
        errors.append("case.answer_key: a synthetic case plants a defect, so it cannot be healthy")
    if "control_for" in prov and not key["healthy"]:
        errors.append("case.answer_key.provenance.control_for: only a healthy case can be a control")
    if "control_for" in prov and prov["control_for"] == case["id"]:
        errors.append("case.answer_key.provenance.control_for: a case cannot be its own control")
    if "retro_file" in prov and _bad_rel_path(prov["retro_file"]):
        errors.append("case.answer_key.provenance.retro_file: must be a relative path inside the repo")
    if "synthetic_origin" in prov and isinstance(prov["synthetic_origin"], str):
        origin = prov["synthetic_origin"]
        # The schema pattern cannot catch a trailing newline (Python's $ matches before it), so check here.
        if "\n" in origin or "\r" in origin or not origin.strip():
            errors.append("case.answer_key.provenance.synthetic_origin: must be one non-blank line of text")
    if "fix_sha" in prov and change["kind"] == "git" and prov["fix_sha"] in (change["base_sha"], change["head_sha"]):
        errors.append("case.answer_key.provenance.fix_sha: the fix cannot be the reviewed change itself")

    if change["kind"] in STORED_FILE_FIELDS:
        path_field = STORED_FILE_FIELDS[change["kind"]][0]
        if _bad_rel_path(change[path_field]):
            errors.append(f"case.reviewer_visible.change.{path_field}: must stay inside the cases folder")
    if change["kind"] == "snapshot" and "source_path" in change and _bad_rel_path(change["source_path"]):
        errors.append("case.reviewer_visible.change.source_path: must be a relative path inside the repo")

    # Leak check: no answer-key text may appear in anything a reviewer sees.
    errors.extend(leak_errors(case))

    # Secret check over the whole case.
    for where, text in _strings(case):
        if any(p.search(text) for p in SECRET_PATTERNS):
            errors.append(f"{where}: looks like a secret; cases are committed, so remove it")

    return errors


def _answer_key_needles(case: dict) -> list[tuple[str, str]]:
    """Answer-key text that must never appear in reviewer-visible text."""
    key = case["answer_key"]
    prov = key["provenance"]
    needles: list[tuple[str, str]] = []
    if "fix_sha" in prov:
        needles.append(("provenance.fix_sha", prov["fix_sha"][:MIN_SHA_PREFIX]))
    for field in ("retro_file", "synthetic_origin", "notes", "reviewer_that_missed"):
        if field in prov:
            needles.append((f"provenance.{field}", prov[field]))
    if "retro_file" in prov:
        needles.append(("provenance.retro_file name", PurePosixPath(prov["retro_file"]).stem))
    for i, d in enumerate(key["defects"]):
        needles.append((f"defects[{i}].expected_finding", d["expected_finding"]))
        needles.append((f"defects[{i}].failure_scenario", d["failure_scenario"]))
        if "section" in d:
            needles.append((f"defects[{i}].section", d["section"]))
    return [(n, t) for n, t in needles if len(t.strip()) >= MIN_SHA_PREFIX]


def leak_errors(case: dict) -> list[str]:
    visible_texts = [("case.id", case["id"])] + list(_strings(case["reviewer_visible"], "case.reviewer_visible"))
    errors = []
    for needle_name, needle in _answer_key_needles(case):
        low = needle.lower()
        for where, text in visible_texts:
            if low in text.lower():
                errors.append(f"{where}: reveals answer-key text from {needle_name}")
    return errors


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------

def validate_case(case, schema: dict | None = None) -> list[str]:
    """Return every error for one case; an empty list means valid."""
    errors = structural_errors(case, schema)
    if errors:
        return errors
    return semantic_errors(case)


def check_stored_file(case: dict, cases_root: Path) -> list[str]:
    """For a stored diff or snapshot, confirm the file exists inside cases_root and matches its SHA-256."""
    change = case["reviewer_visible"]["change"]
    if change["kind"] not in STORED_FILE_FIELDS:
        return []
    path_field, hash_field = STORED_FILE_FIELDS[change["kind"]]
    root = cases_root.resolve()
    cur = root
    for part in Path(change[path_field]).parts:
        cur = cur / part
        if cur.is_symlink():
            return [f"case.reviewer_visible.change.{path_field}: resolves outside the cases folder"]
    target = root / change[path_field]
    try:
        resolved = target.resolve(strict=True)
    except (FileNotFoundError, RuntimeError):
        return [f"case.reviewer_visible.change.{path_field}: no file at {change[path_field]}"]
    if root not in resolved.parents:
        return [f"case.reviewer_visible.change.{path_field}: resolves outside the cases folder"]
    raw_bytes = resolved.read_bytes()
    digest = hashlib.sha256(raw_bytes).hexdigest()
    if digest != change[hash_field]:
        return [f"case.reviewer_visible.change.{hash_field}: does not match the stored file"]
    text = raw_bytes.decode("utf-8", errors="ignore")
    if any(p.search(text) for p in SECRET_PATTERNS):
        return [f"case.reviewer_visible.change.{path_field}: looks like a secret; remove it"]
    return []


check_diff_file = check_stored_file  # name used before snapshots existed


def reviewer_view(case, schema: dict | None = None) -> dict:
    """The only data a runner may receive: id, task_type, artifact_kind, repo, change, description. Refuses an invalid case."""
    errors = validate_case(case, schema)
    if errors:
        raise CaseError(errors)
    visible = case["reviewer_visible"]
    view = {
        "id": case["id"],
        "task_type": visible["task_type"],
        "artifact_kind": visible["artifact_kind"],
        "repo": copy.deepcopy(visible["repo"]),
        "change": copy.deepcopy(visible["change"]),
    }
    if "description" in visible:
        view["description"] = visible["description"]
    return view


def _main(argv: list[str]) -> int:
    args = list(argv)
    cases_root = None
    if args[:1] == ["--cases-root"]:
        if len(args) < 2:
            print("usage: review_eval_case.py [--cases-root DIR] CASE.json [...]", file=sys.stderr)
            return 2
        cases_root = Path(args[1])
        args = args[2:]
    if not args:
        print("usage: review_eval_case.py [--cases-root DIR] CASE.json [...]", file=sys.stderr)
        return 2
    schema = load_schema()
    worst = 0
    for name in args:
        try:
            with open(name, encoding="utf-8") as fh:
                case = json.load(fh)
        except (OSError, UnicodeDecodeError) as exc:
            print(f"ERROR {name}: cannot read: {exc.__class__.__name__}", file=sys.stderr)
            worst = 2
            continue
        except json.JSONDecodeError as exc:
            print(f"INVALID {name}: not valid JSON (line {exc.lineno})")
            worst = max(worst, 1)
            continue
        errors = validate_case(case, schema)
        if not errors and cases_root is not None:
            errors = check_stored_file(case, cases_root)
        if errors:
            worst = max(worst, 1)
            print(f"INVALID {name}")
            for e in errors:
                print(f"  - {e}")
        else:
            print(f"OK {name}")
    return worst


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
