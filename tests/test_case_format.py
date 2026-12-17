#!/usr/bin/env python3
"""Tests for the review-eval case format.

Run:  python3 -I -B tests/test_case_format.py   (from anywhere; paths are resolved from this file)

Secret-shaped fixtures are assembled at runtime so no secret-like literal is
stored in this file.
"""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"
sys.path.insert(0, str(SRC))

import review_eval_case as rec  # noqa: E402

BASE = "1" * 39 + "a"
HEAD = "2" * 39 + "b"
FIX = "3c0ffee" + "4" * 33
RETRO = "docs/postmortems/incident-01-unquoted-colon.md"


def bug_case() -> dict:
    """A valid bug case from the git trace adapter."""
    return {
        "schema_version": "1.0",
        "id": "harness-0001",
        "reviewer_visible": {
            "task_type": "code_review",
            "artifact_kind": "diff",
            "repo": {"name": "example-harness", "remote": "https://github.com/example/example-harness"},
            "change": {"kind": "git", "base_sha": BASE, "head_sha": HEAD},
            "description": "structure guard as a self-testing script",
        },
        "answer_key": {
            "label": "harness",
            "source_adapter": "git_trace",
            "healthy": False,
            "defects": [
                {
                    "id": "d1",
                    "path": "scripts/check-structure.sh",
                    "line_start": 99,
                    "line_end": 99,
                    "expected_finding": "The damaged check reads counts without checking they are numbers, so a failed count passes as not damaged.",
                    "failure_scenario": "sep_count prints nothing for one file; the numeric test errors, the branch is skipped and the script exits 0.",
                    "defect_class": "code",
                    "severity": "important",
                }
            ],
            "provenance": {"fix_sha": FIX, "notes": "fail-open on empty helper output"},
        },
    }


def healthy_case() -> dict:
    return {
        "schema_version": "1.0",
        "id": "harness-0002",
        "reviewer_visible": {
            "task_type": "code_review",
            "artifact_kind": "diff",
            "repo": {"name": "example-harness", "remote": None},
            "change": {"kind": "git", "base_sha": "5" * 39 + "c", "head_sha": "6" * 39 + "d"},
        },
        "answer_key": {
            "label": "harness",
            "source_adapter": "git_trace",
            "healthy": True,
            "defects": [],
            "provenance": {"control_for": "harness-0001"},
        },
    }


def retro_case() -> dict:
    case = bug_case()
    case["id"] = "harness-0003"
    case["answer_key"]["source_adapter"] = "retrospective"
    case["answer_key"]["provenance"] = {
        "retro_file": RETRO, "fix_sha": FIX,
        "reviewer_that_missed": "/code-review via codex", "confidence": "certain",
    }
    case["answer_key"]["defects"][0].update(
        path="config/readonly-profile.md", line_start=3, line_end=3, defect_class="config",
        expected_finding="An unquoted colon in the description makes the frontmatter invalid YAML.",
        failure_scenario="The loader rejects the header, so the read-only teammate definition never loads.",
    )
    return case


def pr_case() -> dict:
    case = bug_case()
    case["id"] = "techpulse-0001"
    case["reviewer_visible"]["repo"] = {"name": "techpulse-os", "remote": "https://github.com/example/techpulse-os"}
    case["answer_key"]["label"] = "techpulse"
    case["answer_key"]["source_adapter"] = "github_pr"
    case["answer_key"]["provenance"] = {"pr_number": 12, "fix_pr_number": 14, "fix_sha": FIX}
    return case


def synthetic_case(diff_bytes: bytes = b"--- a/x.sh\n+++ b/x.sh\n@@ -1 +1 @@\n-a\n+b\n") -> dict:
    case = bug_case()
    case["id"] = "synthetic-free-id-0001".replace("synthetic-", "s-")
    case["reviewer_visible"]["change"] = {
        "kind": "diff",
        "base_sha": BASE,
        "diff_path": "diffs/s-free-id-0001.diff",
        "diff_sha256": hashlib.sha256(diff_bytes).hexdigest(),
    }
    case["answer_key"]["label"] = "synthetic"
    case["answer_key"]["source_adapter"] = "synthetic"
    case["answer_key"]["provenance"] = {
        "synthetic_method": "replant_bypass",
        "synthetic_origin": "tests/write-path.probes.sh",
    }
    return case


DOC_BYTES = b"# Plan\n\n## Rollback\n\nNo rollback step is defined.\n"


def security_case() -> dict:
    """Security review of a config change, anchored by key path (section) only."""
    case = pr_case()
    case["id"] = "techpulse-0002"
    case["reviewer_visible"].update(task_type="security_review", artifact_kind="config",
                                    description="tp24: admin auth settings")
    case["answer_key"]["defects"][0] = {
        "id": "d1",
        "path": "deploy/settings.yaml",
        "section": "api.auth.required_routes",
        "expected_finding": "The auth allowlist omits the /api/admin routes, so admin endpoints accept unauthenticated calls.",
        "failure_scenario": "A request to /api/admin/keys with no token returns 200 and lists stored provider keys.",
        "defect_class": "config",
        "severity": "important",
    }
    return case


def doc_review_case(doc_bytes: bytes = DOC_BYTES) -> dict:
    """Document review of one stored document version (snapshot), anchored by section."""
    case = bug_case()
    case["id"] = "harness-0004"
    case["reviewer_visible"].update(task_type="doc_review", artifact_kind="document",
                                    description="Maintenance handover for the sync job")
    case["reviewer_visible"]["change"] = {
        "kind": "snapshot",
        "artifact_path": "artifacts/harness-0004.md",
        "artifact_sha256": hashlib.sha256(doc_bytes).hexdigest(),
        "source_path": "docs/example/handover.md",
        "source_sha": BASE,
    }
    case["answer_key"]["defects"][0] = {
        "id": "d1",
        "path": "docs/example/handover.md",
        "section": "Rollback",
        "expected_finding": "The handover names no rollback step, so an operator cannot undo a failed sync.",
        "failure_scenario": "The 02:00 sync corrupts 3 notes; the on-call reader finds no way back to the prior state.",
        "defect_class": "document",
        "severity": "important",
    }
    return case


def plan_review_case() -> dict:
    """Plan review of a plan change, anchored by section plus a line range."""
    case = bug_case()
    case["id"] = "harness-0005"
    case["reviewer_visible"].update(task_type="plan_review", artifact_kind="plan",
                                    description="Implementation plan revision p3")
    case["answer_key"]["defects"][0] = {
        "id": "d1",
        "path": "Ideas/Seedling/Example — Implementation Plan.md",
        "section": "Phase 2 — Integration",
        "line_start": 120,
        "line_end": 128,
        "expected_finding": "Phase 2 has no end-to-end acceptance check, so the cross-component flow is never verified.",
        "failure_scenario": "Both components pass unit checks; the handoff drops a field and nothing in the plan catches it.",
        "defect_class": "document",
        "severity": "important",
    }
    return case


VALID_FACTORIES = [bug_case, healthy_case, retro_case, pr_case, synthetic_case,
                   security_case, doc_review_case, plan_review_case]


class ValidCases(unittest.TestCase):
    def test_each_valid_case_has_no_errors(self):
        for make in VALID_FACTORIES:
            with self.subTest(case=make.__name__):
                self.assertEqual(rec.validate_case(make()), [])

    def test_schema_is_json_and_uses_only_supported_keywords(self):
        schema = rec.load_schema()
        self.assertEqual(schema["properties"]["schema_version"], {"const": "1.0"})
        # A full structural pass would raise ValueError on an unsupported keyword.
        self.assertEqual(rec.structural_errors(bug_case(), schema), [])

    def test_stored_diff_matches_hash_inside_cases_root(self):
        data = b"--- a/x.sh\n+++ b/x.sh\n@@ -1 +1 @@\n-a\n+b\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "diffs").mkdir()
            (root / "diffs" / "s-free-id-0001.diff").write_bytes(data)
            self.assertEqual(rec.check_diff_file(synthetic_case(data), root), [])
            (root / "diffs" / "s-free-id-0001.diff").write_bytes(data + b"x")
            self.assertTrue(rec.check_diff_file(synthetic_case(data), root))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(rec.check_diff_file(synthetic_case(data), Path(tmp)))

    def test_stored_snapshot_matches_hash_inside_cases_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "artifacts").mkdir()
            (root / "artifacts" / "harness-0004.md").write_bytes(DOC_BYTES)
            self.assertEqual(rec.check_stored_file(doc_review_case(), root), [])
            (root / "artifacts" / "harness-0004.md").write_bytes(DOC_BYTES + b"edited\n")
            self.assertTrue(rec.check_stored_file(doc_review_case(), root))
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(rec.check_stored_file(doc_review_case(), Path(tmp)))

    def test_custom_task_type_slugs_accepted_and_invalid_slugs_rejected(self):
        for slug in ("sql_review", "pr-review", "api_design"):
            for make in (bug_case, security_case, doc_review_case, plan_review_case):
                with self.subTest(slug=slug, factory=make.__name__):
                    case = make()
                    case[RV]["task_type"] = slug
                    self.assertEqual(rec.validate_case(case), [])
        for bad_slug in ("Bad Case", "../x", "a", "1review", "sql_review\n", "a" * 65):
            with self.subTest(bad_slug=bad_slug):
                case = bug_case()
                case[RV]["task_type"] = bad_slug
                errors = rec.validate_case(case)
                self.assertTrue(errors, f"expected {bad_slug!r} to be rejected")
                self.assertTrue(any("task_type" in e for e in errors), errors)


def mutate(make, fn):
    case = make()
    fn(case)
    return case


def _set(path, value):
    def fn(case):
        node = case
        for p in path[:-1]:
            node = node[p]
        node[path[-1]] = value
    return fn


def _delete(path):
    def fn(case):
        node = case
        for p in path[:-1]:
            node = node[p]
        del node[path[-1]]
    return fn


AK = "answer_key"
RV = "reviewer_visible"
D0 = (AK, "defects", 0)

# (name, factory, mutation, text expected in some error)
INVALID = [
    ("not an object", None, None, "expected object"),
    ("missing id", bug_case, _delete(("id",)), "missing required field 'id'"),
    ("id with capitals", bug_case, _set(("id",), "Harness-1"), "case.id"),
    ("id reveals answer", bug_case, _set(("id",), "harness-fix-0001"), "reveal the answer"),
    ("wrong schema version", bug_case, _set(("schema_version",), "2.0"), "schema_version"),
    ("unknown top-level field", bug_case, _set(("extra",), 1), "unknown field 'extra'"),
    ("answer field placed in visible", bug_case, _set((RV, "healthy"), False), "unknown field 'healthy'"),
    ("fix sha placed in visible change", bug_case, _set((RV, "change", "fix_sha"), FIX), "fix_sha"),
    ("missing answer key", bug_case, _delete((AK,)), "missing required field 'answer_key'"),
    ("missing task_type", bug_case, _delete((RV, "task_type")), "missing required field 'task_type'"),
    ("task_type with spaces and caps", bug_case, _set((RV, "task_type"), "Bad Case"), "task_type"),
    ("task_type with path traversal", security_case, _set((RV, "task_type"), "../x"), "task_type"),
    ("task_type too short", bug_case, _set((RV, "task_type"), "a"), "task_type"),
    ("task_type trailing newline", bug_case, _set((RV, "task_type"), "sql_review\n"), "task_type"),
    ("missing artifact_kind", bug_case, _delete((RV, "artifact_kind")), "missing required field 'artifact_kind'"),
    ("unknown artifact_kind", bug_case, _set((RV, "artifact_kind"), "image"), "artifact_kind"),
    ("artifact_kind in answer key", bug_case, _set((AK, "artifact_kind"), "diff"), "unknown field 'artifact_kind'"),
    ("diff artifact as a snapshot", doc_review_case, _set((RV, "artifact_kind"), "diff"), "cannot be given as a 'snapshot'"),
    ("document defect with no section", doc_review_case, _delete(D0 + ("section",)), "needs a section anchor"),
    ("plan defect with lines but no section", plan_review_case, _delete(D0 + ("section",)), "needs a section anchor"),
    ("diff defect with no lines", bug_case, lambda c: [c[AK]["defects"][0].pop(k) for k in ("line_start", "line_end")],
     "needs line_start and line_end"),
    ("config defect with no anchor", security_case, _delete(D0 + ("section",)), "needs line_start/line_end or a section"),
    ("line_start without line_end", plan_review_case, _delete(D0 + ("line_end",)), "must be given together"),
    ("empty section", doc_review_case, _set(D0 + ("section",), ""), "section"),
    ("snapshot without hash", doc_review_case, _delete((RV, "change", "artifact_sha256")), "artifact_sha256"),
    ("snapshot path escapes", doc_review_case, _set((RV, "change", "artifact_path"), "artifacts/../../x.md"), "artifact_path"),
    ("snapshot outside artifacts folder", doc_review_case, _set((RV, "change", "artifact_path"), "notes/x.md"), "artifact_path"),
    ("snapshot source path absolute", doc_review_case, _set((RV, "change", "source_path"), "/tmp/example/doc.md"), "source_path"),
    ("section leaked in description", doc_review_case,
     _set((RV, "description"), "Maintenance handover — see Rollback"), "reveals answer-key text"),
    ("task_type in answer key", bug_case, _set((AK, "task_type"), "code_review"), "unknown field 'task_type'"),
    ("short base sha", bug_case, _set((RV, "change", "base_sha"), "abc1234"), "base_sha"),
    ("uppercase head sha", bug_case, _set((RV, "change", "head_sha"), HEAD.upper()), "head_sha"),
    ("base equals head", bug_case, _set((RV, "change", "head_sha"), BASE), "same commit"),
    ("unknown change kind", bug_case, _set((RV, "change", "kind"), "patch"), "kind"),
    ("diff without hash", synthetic_case, _delete((RV, "change", "diff_sha256")), "diff_sha256"),
    ("diff path absolute", synthetic_case, _set((RV, "change", "diff_path"), "/etc/x.diff"), "diff_path"),
    ("diff path escapes", synthetic_case, _set((RV, "change", "diff_path"), "diffs/../../x.diff"), "diff_path"),
    ("remote with credentials", bug_case, _set((RV, "repo", "remote"), "https://user:pw" + "@" + "github.com/o/r"), "remote"),
    ("remote with query", bug_case, _set((RV, "repo", "remote"), "https://github.com/o/r?access=x"), "remote"),
    ("remote over ssh", bug_case, _set((RV, "repo", "remote"), "git" + "@" + "github.com:o/r.git"), "remote"),
    ("unknown label", bug_case, _set((AK, "label"), "other"), "label"),
    ("unknown adapter", bug_case, _set((AK, "source_adapter"), "jira"), "source_adapter"),
    ("synthetic label with git adapter", bug_case, _set((AK, "label"), "synthetic"), "used together"),
    ("healthy flag is a string", healthy_case, _set((AK, "healthy"), "yes"), "healthy"),
    ("healthy with defects", bug_case, _set((AK, "healthy"), True), "healthy case must have no defects"),
    ("bug with no defects", bug_case, _set((AK, "defects"), []), "at least one defect"),
    ("synthetic marked healthy", synthetic_case, lambda c: (c[AK].update(healthy=True, defects=[])), "cannot be healthy"),
    ("line_end before line_start", bug_case, _set(D0 + ("line_end",), 98), "line_end is before line_start"),
    ("line_start zero", bug_case, _set(D0 + ("line_start",), 0), "line_start"),
    ("line is boolean", bug_case, _set(D0 + ("line_start",), True), "line_start"),
    ("defect path absolute", bug_case, _set(D0 + ("path",), "/tmp/example/a.py"), "path"),
    ("defect path escapes", bug_case, _set(D0 + ("path",), "src/../../a.py"), "path"),
    ("expected finding multi-line", bug_case, _set(D0 + ("expected_finding",), "line one is here\nline two"), "one line"),
    ("expected finding too long", bug_case, _set(D0 + ("expected_finding",), "x" * 241), "expected_finding"),
    ("missing failure scenario", bug_case, _delete(D0 + ("failure_scenario",)), "failure_scenario"),
    ("unknown defect class", bug_case, _set(D0 + ("defect_class",), "style"), "defect_class"),
    ("unknown severity", bug_case, _set(D0 + ("severity",), "critical"), "severity"),
    ("unknown defect field", bug_case, _set(D0 + ("hint",), "x"), "unknown field 'hint'"),
    ("duplicate defect ids", bug_case, lambda c: c[AK]["defects"].append(copy.deepcopy(c[AK]["defects"][0])), "duplicate defect id"),
    ("github_pr without pr_number", pr_case, _delete((AK, "provenance", "pr_number")), "needs 'pr_number'"),
    ("git_trace without fix_sha", bug_case, _delete((AK, "provenance", "fix_sha")), "needs 'fix_sha'"),
    ("retrospective without retro_file", retro_case, _delete((AK, "provenance", "retro_file")), "needs 'retro_file'"),
    ("synthetic without method", synthetic_case, _delete((AK, "provenance", "synthetic_method")), "needs 'synthetic_method'"),
    ("unknown confidence", retro_case, _set((AK, "provenance", "confidence"), "likely"), "confidence"),
    ("retrospective without confidence", retro_case, _delete((AK, "provenance", "confidence")), "needs 'confidence'"),
    ("retro_file escapes", retro_case, _set((AK, "provenance", "retro_file"), "../outside.md"), "retro_file"),
    ("fix sha is the reviewed head", bug_case, _set((AK, "provenance", "fix_sha"), HEAD), "cannot be the reviewed change"),
    ("bug case as control", bug_case, _set((AK, "provenance", "control_for"), "harness-0009"), "only a healthy case"),
    ("own control", healthy_case, _set((AK, "provenance", "control_for"), "harness-0002"), "own control"),
    ("unknown provenance field", bug_case, _set((AK, "provenance", "jira"), "X-1"), "unknown field 'jira'"),
    ("fix sha leaked in description", bug_case, _set((RV, "description"), "follow-up to " + FIX[:7]), "reveals answer-key text"),
    ("finding leaked in description", bug_case,
     lambda c: c[RV].update(description=c[AK]["defects"][0]["expected_finding"]), "reveals answer-key text"),
    ("missed reviewer leaked in description", retro_case,
     _set((RV, "description"), "already passed /code-review via codex"), "reveals answer-key text"),
    ("retro name leaked in description", retro_case,
     _set((RV, "description"), "see incident-01-unquoted-colon"), "reveals answer-key text"),
    ("secret in notes", bug_case, lambda c: c[AK]["provenance"].update(notes="gh" + "p_" + "A1b2" * 9), "looks like a secret"),
    ("secret in description", bug_case, _set((RV, "description"), "api_" + "key = " + "Zx9" * 6), "looks like a secret"),
    ("private key block", bug_case, _set((RV, "description"), "-----BEGIN " + "RSA PRIVATE KEY-----"), "looks like a secret"),
]


class InvalidCases(unittest.TestCase):
    def test_each_invalid_shape_is_rejected_with_a_located_error(self):
        for name, make, fn, expect in INVALID:
            with self.subTest(case=name):
                case = ["not", "an", "object"] if make is None else mutate(make, fn)
                errors = rec.validate_case(case)
                self.assertTrue(errors, f"{name}: accepted an invalid case")
                self.assertTrue(any(expect in e for e in errors), f"{name}: no error mentions {expect!r}: {errors}")

    def test_synthetic_origin_is_one_short_line_of_free_text(self):
        def with_origin(value):
            return mutate(synthetic_case, lambda c: c[AK]["provenance"].update(synthetic_origin=value))

        for ok in ("agent spec description line, fix c3b0b727 reverted", "x" * 120, "a: b — c (d)"):
            self.assertEqual(rec.validate_case(with_origin(ok)), [], ok)
        for bad, expect in (
            ("x" * 121, "longer than 120"),
            ("", "synthetic_origin"),
            ("   ", "one non-blank line"),
            ("first line\nsecond line", "provenance.synthetic_origin"),
            ("trailing newline\n", "one non-blank line"),
            ("carriage\rreturn", "provenance.synthetic_origin"),
        ):
            errors = rec.validate_case(with_origin(bad))
            self.assertTrue(any(expect in e for e in errors), f"{bad!r}: {errors}")

    def test_reviewer_view_refuses_invalid_case(self):
        with self.assertRaises(rec.CaseError):
            rec.reviewer_view(mutate(bug_case, _delete((AK,))))
        with self.assertRaises(rec.CaseError):
            rec.reviewer_view(mutate(bug_case, _set((RV, "description"), "after " + FIX[:7])))


ANSWER_KEY_FIELD_NAMES = {
    "answer_key", "label", "source_adapter", "healthy", "defects", "provenance",
    "fix_sha", "pr_number", "fix_pr_number", "retro_file", "synthetic_method",
    "synthetic_origin", "control_for", "notes", "reviewer_that_missed", "confidence", "expected_finding",
    "failure_scenario", "defect_class", "severity", "line_start", "line_end", "section",
}
VIEW_KEYS = {"id", "task_type", "artifact_kind", "repo", "change", "description"}


def _keys(node):
    if isinstance(node, dict):
        for k, v in node.items():
            yield k
            yield from _keys(v)
    elif isinstance(node, list):
        for v in node:
            yield from _keys(v)


class ReviewerProjection(unittest.TestCase):
    def test_projection_never_contains_answer_key_fields_or_text(self):
        for make in VALID_FACTORIES:
            case = make()
            with self.subTest(case=make.__name__):
                view = rec.reviewer_view(case)
                self.assertLessEqual(set(view), VIEW_KEYS)
                self.assertEqual(view["task_type"], case[RV]["task_type"])
                self.assertEqual(view["artifact_kind"], case[RV]["artifact_kind"])
                self.assertFalse(set(_keys(view)) & ANSWER_KEY_FIELD_NAMES)
                blob = json.dumps(view, ensure_ascii=False).lower()
                key = case[AK]
                prov = key["provenance"]
                if "fix_sha" in prov:
                    self.assertNotIn(prov["fix_sha"][:7], blob)
                for field in ("retro_file", "synthetic_origin", "notes", "synthetic_method", "reviewer_that_missed"):
                    if field in prov:
                        self.assertNotIn(str(prov[field]).lower(), blob)
                if "retro_file" in prov:
                    self.assertNotIn("retrospective", blob)
                for d in key["defects"]:
                    self.assertNotIn(d["expected_finding"].lower(), blob)
                    self.assertNotIn(d["failure_scenario"].lower(), blob)
                    if "section" in d:
                        self.assertNotIn(d["section"].lower(), blob)
                    if view["change"]["kind"] != "snapshot":  # a snapshot names its own source file
                        self.assertNotIn(d["path"].lower(), blob)
                self.assertNotIn("synthetic", blob)
                self.assertNotIn("healthy", blob)

    def test_projection_is_a_copy(self):
        case = bug_case()
        view = rec.reviewer_view(case)
        view["change"]["head_sha"] = "0" * 40
        self.assertEqual(case[RV]["change"]["head_sha"], HEAD)

    def test_projection_ignores_answer_key_values_even_if_answer_key_grows(self):
        # A future answer-key field must not flow through: the view is an allowlist.
        case = bug_case()
        view = rec.reviewer_view(case)
        self.assertEqual(set(view), VIEW_KEYS)
        self.assertEqual(set(view["change"]), {"kind", "base_sha", "head_sha"})
        self.assertEqual(set(view["repo"]), {"name", "remote"})
        snap = rec.reviewer_view(doc_review_case())
        self.assertEqual(set(snap["change"]), {"kind", "artifact_path", "artifact_sha256", "source_path", "source_sha"})


CASES_DIR = HERE.parent / "cases"


class SavedCases(unittest.TestCase):
    """Every saved case file is valid, matches its stored diff or snapshot, and leaks nothing to the reviewer."""

    def saved(self):
        return sorted(CASES_DIR.glob("*.json"))

    def forbidden_texts(self, case):
        key = case[AK]
        prov = key["provenance"]
        texts = []
        if "fix_sha" in prov:
            texts += [prov["fix_sha"], prov["fix_sha"][:7]]
        for field in ("retro_file", "notes", "reviewer_that_missed", "synthetic_method"):
            if field in prov:
                texts.append(str(prov[field]))
        if "retro_file" in prov:
            texts.append(Path(prov["retro_file"]).stem)
        for d in key["defects"]:
            texts += [d["expected_finding"], d["failure_scenario"]]
            if "section" in d:
                texts.append(d["section"])
        return [t.lower() for t in texts if len(t) >= 7]

    def test_every_saved_case_is_valid_and_matches_its_stored_file(self):
        for path in self.saved():
            with self.subTest(case=path.name):
                case = json.loads(path.read_text(encoding="utf-8"))
                self.assertEqual(path.stem, case.get("id"), "file name must be the case id")
                self.assertEqual(rec.validate_case(case), [])
                self.assertEqual(rec.check_stored_file(case, CASES_DIR), [])

    def test_no_saved_case_leaks_its_answer_key_to_the_reviewer(self):
        for path in self.saved():
            case = json.loads(path.read_text(encoding="utf-8"))
            with self.subTest(case=path.name):
                view = rec.reviewer_view(case)
                self.assertFalse(set(_keys(view)) & ANSWER_KEY_FIELD_NAMES)
                seen = [json.dumps(view, ensure_ascii=False).lower()]
                change = view["change"]
                stored = change.get("diff_path") or change.get("artifact_path")
                if stored:  # the reviewer also reads the stored diff or document
                    seen.append((CASES_DIR / stored).read_text(encoding="utf-8").lower())
                for text in self.forbidden_texts(case):
                    for blob in seen:
                        self.assertNotIn(text, blob)
                for word in ("retrospective", "synthetic", "planted", "healthy"):
                    for blob in seen:
                        self.assertNotIn(word, blob)


class CommandLine(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(SRC / "review_eval_case.py"), *args],
            capture_output=True, text=True, timeout=60,
        )

    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "good.json"
            bad = Path(tmp) / "bad.json"
            broken = Path(tmp) / "broken.json"
            good.write_text(json.dumps(bug_case()), encoding="utf-8")
            bad.write_text(json.dumps(mutate(bug_case, _delete((AK,)))), encoding="utf-8")
            broken.write_text("{not json", encoding="utf-8")
            self.assertEqual(self.run_cli(str(good)).returncode, 0)
            r = self.run_cli(str(good), str(bad))
            self.assertEqual(r.returncode, 1)
            self.assertIn("INVALID", r.stdout)
            self.assertEqual(self.run_cli(str(broken)).returncode, 1)
            self.assertEqual(self.run_cli(str(Path(tmp) / "missing.json")).returncode, 2)
            self.assertEqual(self.run_cli().returncode, 2)

    def test_cases_root_checks_stored_diff(self):
        data = b"diff bytes\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "diffs").mkdir()
            (root / "diffs" / "s-free-id-0001.diff").write_bytes(data)
            path = root / "case.json"
            path.write_text(json.dumps(synthetic_case(data)), encoding="utf-8")
            self.assertEqual(self.run_cli("--cases-root", str(root), str(path)).returncode, 0)
            (root / "diffs" / "s-free-id-0001.diff").write_bytes(b"changed\n")
            self.assertEqual(self.run_cli("--cases-root", str(root), str(path)).returncode, 1)

    def test_check_stored_file_rejects_symlinked_intermediate_directory(self):
        data = b"diff bytes\n"
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            outside_diffs = base / "outside_diffs"
            outside_diffs.mkdir()
            (outside_diffs / "s-free-id-0001.diff").write_bytes(data)
            cases_root = base / "cases"
            cases_root.mkdir()
            (cases_root / "diffs").symlink_to(outside_diffs)
            case = synthetic_case(data)
            errs = rec.check_stored_file(case, cases_root)
            self.assertTrue(any("resolves outside" in e for e in errs), errs)


if __name__ == "__main__":
    unittest.main(verbosity=1)
