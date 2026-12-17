#!/usr/bin/env python3
"""Tests for review-eval case-set manifests, run records and the compare rule.

Run:  python3 -I -B tests/test_records.py   (from anywhere; paths are resolved from this file)
"""

from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "src"
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(HERE))

import review_eval_case as rec  # noqa: E402
import review_eval_records as rr  # noqa: E402
import test_case_format as tcf  # noqa: E402

SHA_I = "a" * 64  # instructions hash
RUN_ID = "run-20261215T101500Z-0a1b2c3d"


def cases_by_id(factories=(tcf.bug_case, tcf.healthy_case, tcf.retro_case, tcf.pr_case)) -> dict:
    return {c["id"]: c for c in (f() for f in factories)}


def make_manifest(cases: dict, heldout=(), set_id="harness-set", version=1) -> dict:
    entries = [{"id": cid, "content_sha256": rr.case_sha256(c), "heldout": cid in heldout}
               for cid, c in sorted(cases.items())]
    return {"schema_version": "1.0", "set_id": set_id, "version": version, "created": "2026-12-15",
            "cases": entries, "set_sha256": rr.set_sha256(entries)}


def finding(matched: bool, n: int) -> dict:
    return {"path": "src/module.py", "line": 10 + n,
            "text": f"Reviewer comment number {n}: this branch can return early without closing the handle.",
            "matched": matched}


def result(repeat, expected, caught, extras) -> dict:
    fs = [finding(True, i) for i in range(caught)] + [finding(False, 50 + i) for i in range(extras)]
    return {"repeat": repeat, "expected": expected, "caught": caught, "extras": extras, "findings": fs}


# Per case: (expected, [(caught, extras) for repeat 1, repeat 2, repeat 3])
SCORES = {
    "harness-0001": (1, [(1, 0), (1, 1), (1, 0)]),
    "harness-0002": (0, [(0, 1), (0, 0), (0, 0)]),
    "harness-0003": (1, [(1, 0), (0, 0), (1, 0)]),
    "techpulse-0001": (1, [(0, 0), (1, 0), (1, 0)]),
}


def make_run(manifest=None, scores=SCORES, repeats=3, heldout_totals=None, run_id=RUN_ID) -> dict:
    manifest = manifest or make_manifest(cases_by_id())
    case_results = [{"id": cid, "results": [result(n + 1, exp, c, x) for n, (c, x) in enumerate(per[:repeats])]}
                    for cid, (exp, per) in scores.items()]
    return {
        "schema_version": "1.0", "run_id": run_id, "set_id": manifest["set_id"],
        "set_sha256": manifest["set_sha256"], "task_type": "code_review",
        "reviewer": {"model_name": "example-model", "model_version": "example-model-2026-11-01",
                     "tool_name": "codex", "tool_version": "0.177.4"},
        "instructions_sha256": SHA_I, "repeats": repeats, "seeds": list(range(repeats)),
        "started_at": "2026-12-15T10:15:00Z", "finished_at": "2026-12-15T10:42:10Z",
        "cases": case_results, "totals": rr.compute_totals(case_results, repeats),
        "heldout_totals": heldout_totals,
        "run_mode": "manual", "auth_mode": "keyproxy", "cap": {"reviews_per_runner": 8}, "overrides": [],
        "usage": {"input_tokens": 120000, "output_tokens": 9000, "cost_usd": None, "note": "cost not reported by the tool"},
    }


def big_set(n_bug=30, n_held=10) -> tuple[dict, dict]:
    cases = {}
    for i in range(n_bug):
        c = tcf.bug_case()
        c["id"] = f"harness-{1000 + i}"
        cases[c["id"]] = c
    held = [f"harness-{1000 + i}" for i in range(n_held)]
    return cases, make_manifest(cases, heldout=held)


def mutate(obj, fn):
    obj = copy.deepcopy(obj)
    fn(obj)
    return obj


class ManifestFormat(unittest.TestCase):
    def test_valid_manifest_and_against_cases(self):
        cases = cases_by_id()
        m = make_manifest(cases)
        self.assertEqual(rr.manifest_errors(m), [])
        self.assertEqual(rr.check_manifest_against_cases(m, cases), [])

    def test_set_hash_covers_ids_content_and_heldout_flags_but_not_order(self):
        cases = cases_by_id()
        m = make_manifest(cases)
        reordered = list(reversed(m["cases"]))
        self.assertEqual(rr.set_sha256(reordered), m["set_sha256"])
        flipped = mutate(m["cases"], lambda e: e[0].update(heldout=True))
        self.assertNotEqual(rr.set_sha256(flipped), m["set_sha256"])
        edited = dict(cases)
        edited["harness-0001"] = mutate(cases["harness-0001"], lambda c: c["reviewer_visible"].update(description="other title"))
        self.assertNotEqual(make_manifest(edited)["set_sha256"], m["set_sha256"])

    def test_edited_or_missing_case_is_refused(self):
        cases = cases_by_id()
        m = make_manifest(cases)
        edited = dict(cases)
        edited["harness-0001"] = mutate(cases["harness-0001"], lambda c: c["reviewer_visible"].update(description="edited title"))
        self.assertTrue(any("content hash" in e for e in rr.check_manifest_against_cases(m, edited)))
        missing = {k: v for k, v in cases.items() if k != "harness-0002"}
        self.assertTrue(any("no case file" in e for e in rr.check_manifest_against_cases(m, missing)))
        invalid = dict(cases)
        invalid["harness-0002"] = mutate(cases["harness-0002"], lambda c: c["answer_key"].update(healthy="yes"))
        m2 = make_manifest(invalid)
        self.assertTrue(any(e.startswith("case harness-0002") for e in rr.check_manifest_against_cases(m2, invalid)))

    def test_holdout_rule(self):
        cases, m = big_set(30, 10)
        self.assertEqual(rr.check_manifest_against_cases(m, cases), [])
        for held, ok in ((0, False), (7, False), (8, True), (12, True), (13, False), (15, False)):
            with self.subTest(held=held):
                cs, mm = big_set(30, held)
                errs = rr.check_manifest_against_cases(mm, cs)
                self.assertEqual(not errs, ok, errs)
        cs, mm = big_set(19, 0)  # under 20 bug cases: no held-out group required
        self.assertEqual(rr.check_manifest_against_cases(mm, cs), [])


def _set(path, value):
    def fn(obj):
        node = obj
        for p in path[:-1]:
            node = node[p]
        node[path[-1]] = value
    return fn


def _del(path):
    def fn(obj):
        node = obj
        for p in path[:-1]:
            node = node[p]
        del node[path[-1]]
    return fn


MANIFEST_INVALID = [
    ("not an object", lambda m: None, "expected object"),
    ("wrong schema version", _set(("schema_version",), "2.0"), "schema_version"),
    ("missing set hash", _del(("set_sha256",)), "missing required field 'set_sha256'"),
    ("stale set hash", _set(("set_sha256",), "0" * 64), "does not match the case list"),
    ("version zero", _set(("version",), 0), "version"),
    ("bad date format", _set(("created",), "15/12/2026"), "created"),
    ("impossible date", _set(("created",), "2026-02-30"), "not a real date"),
    ("empty case list", _set(("cases",), []), "fewer than 1"),
    ("heldout as string", _set(("cases", 0, "heldout"), "no"), "heldout"),
    ("short content hash", _set(("cases", 0, "content_sha256"), "abc"), "content_sha256"),
    ("unknown entry field", _set(("cases", 0, "healthy"), True), "unknown field 'healthy'"),
    ("unknown top field", _set(("notes",), "x"), "unknown field 'notes'"),
    ("bad set id", _set(("set_id",), "Set One"), "set_id"),
]

RUN_INVALID = [
    ("wrong schema version", _set(("schema_version",), "0.9"), "schema_version"),
    ("bad run id", _set(("run_id",), "run-1"), "run_id"),
    ("missing model version", _del(("reviewer", "model_version")), "missing required field 'model_version'"),
    ("invalid task type spaces", _set(("task_type",), "Bad Case"), "task_type"),
    ("invalid task type traversal", _set(("task_type",), "../x"), "task_type"),
    ("invalid task type too short", _set(("task_type",), "a"), "task_type"),
    ("invalid task type trailing newline", _set(("task_type",), "sql_review\n"), "task_type"),
    ("short instructions hash", _set(("instructions_sha256",), "abc"), "instructions_sha256"),
    ("repeats zero", _set(("repeats",), 0), "repeats"),
    ("repeats two rejected", _set(("repeats",), 2), "repeats"),
    ("seed count wrong", _set(("seeds",), [1]), "one seed per repeat"),
    ("finished before started", _set(("finished_at",), "2026-12-15T09:00:00Z"), "before started_at"),
    ("impossible started_at date", _set(("started_at",), "2026-02-30T10:15:00Z"), "not a real UTC timestamp"),
    ("impossible finished_at date", _set(("finished_at",), "2026-02-30T10:42:10Z"), "not a real UTC timestamp"),
    ("local time not UTC", _set(("started_at",), "2026-12-15 10:15"), "started_at"),
    ("missing repeat", lambda r: r["cases"][0]["results"].pop(), "fewer than 3 items"),
    ("duplicate repeat", _set(("cases", 0, "results", 2, "repeat"), 2), "repeats 1..3"),
    ("caught above expected", lambda r: r["cases"][0]["results"][0].update(caught=2), "caught is more than expected"),
    ("caught disagrees with findings", lambda r: r["cases"][0]["results"][0]["findings"].clear(), "matched findings"),
    ("extras disagree with findings", _set(("cases", 1, "results", 0, "extras"), 3), "unmatched findings"),
    ("expected changes between repeats", _set(("cases", 0, "results", 1, "expected"), 2), "expected differs"),
    ("recall not from results", _set(("totals", "recall"), 0.9), "totals.recall"),
    ("noise not from results", _set(("totals", "per_repeat", 0, "noise"), 0.0), "per_repeat[0].noise"),
    ("stdev not from results", _set(("totals", "recall_stdev"), 0.5), "recall_stdev"),
    ("recall above one", _set(("totals", "recall"), 1.5), "above maximum"),
    ("negative cost", _set(("usage", "cost_usd"), -1), "cost_usd"),
    ("answer-key field in record", _set(("cases", 0, "expected_finding"), "x" * 20), "unknown field 'expected_finding'"),
    ("defect list in record", _set(("cases", 0, "results", 0, "defects"), []), "unknown field 'defects'"),
    ("duplicate case", lambda r: r["cases"].append(copy.deepcopy(r["cases"][0])), "duplicate case ids"),
    ("secret in usage note", _set(("usage", "note"), "api_" + "key = " + "Qw7" * 6), "looks like a secret"),
    ("missing auth_mode", _del(("auth_mode",)), "missing required field 'auth_mode'"),
    ("unknown auth_mode", _set(("auth_mode",), "cookie"), "auth_mode"),
    ("missing cap", _del(("cap",)), "missing required field 'cap'"),
    ("cap zero", _set(("cap", "reviews_per_runner"), 0), "reviews_per_runner"),
    ("cap in dollars", _set(("cap", "usd"), 5), "unknown field 'usd'"),
    ("missing overrides list", _del(("overrides",)), "missing required field 'overrides'"),
    ("unknown run_mode", _set(("run_mode",), "cron"), "run_mode"),
    ("override without reason", _set(("overrides",), [{"cap_value": 8, "override_value": 10, "time": "2026-12-15T10:20:00Z"}]),
     "missing required field 'reason'"),
    ("override with blank reason", _set(("overrides",), [{"cap_value": 8, "override_value": 10, "time": "2026-12-15T10:20:00Z", "reason": "   "}]),
     "one-line reason"),
    ("override not above cap", _set(("overrides",), [{"cap_value": 8, "override_value": 8, "time": "2026-12-15T10:20:00Z", "reason": "pilot"}]),
     "must be above cap_value"),
    ("override of a cap not in force", _set(("overrides",), [{"cap_value": 5, "override_value": 10, "time": "2026-12-15T10:20:00Z", "reason": "pilot"}]),
     "cap in force"),
    ("override outside the run", _set(("overrides",), [{"cap_value": 8, "override_value": 10, "time": "2026-12-16T10:20:00Z", "reason": "pilot"}]),
     "outside the run"),
    ("override impossible date", _set(("overrides",), [{"cap_value": 8, "override_value": 10, "time": "2026-02-30T10:20:00Z", "reason": "pilot"}]),
     "not a real UTC timestamp"),
    ("override in a scheduled run", lambda r: r.update(run_mode="scheduled", overrides=[
        {"cap_value": 8, "override_value": 10, "time": "2026-12-15T10:20:00Z", "reason": "finish set"}]), "scheduled run has no overrides"),
    ("failed review with findings", _set(("cases", 0, "results", 0, "error"), "timeout"), "failed review has no findings"),
    ("empty error string", lambda r: r["cases"][1]["results"][0].update(error=""), "error"),
    ("whitespace-only error string", lambda r: r["cases"][1]["results"][0].update(error="   "), "must not be blank"),
]


class RunFormat(unittest.TestCase):
    def test_valid_run(self):
        self.assertEqual(rr.run_errors(make_run()), [])
        self.assertEqual(rr.check_run_against_set(make_run(), make_manifest(cases_by_id()), cases_by_id()), [])

    def test_overridden_complete_run_is_valid_and_comparable(self):
        chained = [{"cap_value": 8, "override_value": 10, "time": "2026-12-15T10:20:00Z", "reason": "finish the last two cases"},
                   {"cap_value": 10, "override_value": 12, "time": "2026-12-15T10:30:00Z", "reason": "one retry after a timeout"}]
        b = mutate(make_run(run_id="run-20261215T111500Z-0000000c"), _set(("overrides",), chained))
        self.assertEqual(rr.run_errors(b), [])
        self.assertTrue(rr.compare_runs(make_run(), b)["comparable"])
        sched = mutate(make_run(), lambda r: r.update(run_mode="scheduled", auth_mode="api_key"))
        self.assertEqual(rr.run_errors(sched), [])

    def test_scores_by_hand(self):
        t = make_run()["totals"]
        self.assertAlmostEqual(t["per_repeat"][0]["recall"], 2 / 3)
        self.assertAlmostEqual(t["per_repeat"][1]["recall"], 2 / 3)
        self.assertAlmostEqual(t["per_repeat"][2]["recall"], 3 / 3)
        self.assertEqual([p["noise"] for p in t["per_repeat"]], [1.0, 0.0, 0.0])
        self.assertAlmostEqual(t["recall"], (2 / 3 + 2 / 3 + 1.0) / 3)
        self.assertAlmostEqual(t["noise"], 1 / 3)
        single_cases = [{"id": cid, "results": [result(1, exp, per[0][0], per[0][1])]} for cid, (exp, per) in SCORES.items()]
        single = rr.compute_totals(single_cases, 1)
        self.assertIsNone(single["recall_stdev"])

    def test_failed_cells_excluded_as_not_run(self):
        r = make_run()
        # Repeat 1: harness-0001 fails (not run); remaining bug cases are harness-0003 (1/1) and techpulse-0001 (0/1) => recall 0.5
        r["cases"][0]["results"][0] = {"repeat": 1, "expected": 1, "caught": 0, "extras": 0, "findings": [], "error": "timeout"}
        # Repeat 2: healthy case harness-0002 fails (not run) => no healthy cases ran in repeat 2 => noise None
        r["cases"][1]["results"][1] = {"repeat": 2, "expected": 0, "caught": 0, "extras": 0, "findings": [], "error": "timeout"}
        totals = rr.compute_totals(r["cases"], 3)
        self.assertAlmostEqual(totals["per_repeat"][0]["recall"], 0.5)
        self.assertIsNone(totals["per_repeat"][1]["noise"])
        self.assertAlmostEqual(totals["noise"], 0.5)  # mean of [1.0, None, 0.0]
        r["totals"] = totals
        self.assertEqual(rr.run_errors(r), [])

    def test_minimum_three_repeats_required(self):
        for bad_n in (1, 2):
            with self.subTest(repeats=bad_n):
                run_bad = make_run(repeats=bad_n)
                errs = rr.run_errors(run_bad)
                self.assertTrue(any("repeats" in e or "minimum 3" in e for e in errs), errs)

    def test_duplicate_case_id_across_files_raises_in_load_cases_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            cases_dir = Path(tmp)
            c = tcf.bug_case()
            (cases_dir / "a.json").write_text(json.dumps(c), encoding="utf-8")
            (cases_dir / "b.json").write_text(json.dumps(c), encoding="utf-8")
            with self.assertRaises(rr.RecordError) as ctx:
                rr.load_cases_dir(cases_dir)
            self.assertIn("duplicate case id", str(ctx.exception))

    def test_invalid_manifests(self):
        base = make_manifest(cases_by_id())
        for name, fn, expect in MANIFEST_INVALID:
            with self.subTest(case=name):
                m = ["not", "a", "manifest"] if name == "not an object" else mutate(base, fn)
                errs = rr.manifest_errors(m)
                self.assertTrue(any(expect in e for e in errs), f"{name}: {errs}")

    def test_invalid_runs(self):
        for name, fn, expect in RUN_INVALID:
            with self.subTest(case=name):
                errs = rr.run_errors(mutate(make_run(), fn))
                self.assertTrue(any(expect in e for e in errs), f"{name}: {errs}")

    def test_custom_task_type_slugs_in_run_records(self):
        for slug in ("sql_review", "pr-review", "api_design"):
            with self.subTest(slug=slug):
                r = mutate(make_run(), _set(("task_type",), slug))
                self.assertEqual(rr.run_errors(r), [])

    def test_run_must_match_its_set(self):
        cases = cases_by_id()
        m = make_manifest(cases)
        checks = [
            ("other set version", mutate(make_run(), _set(("set_sha256",), "b" * 64)), m, "different set"),
            ("missing visible case", mutate(make_run(), lambda r: r["cases"].pop()), None, "no result"),
            ("expected count wrong", mutate(make_run(), lambda r: [x.update(expected=0, caught=0, findings=[f for f in x["findings"] if not f["matched"]]) for x in r["cases"][0]["results"]]), None, "expected must be 1"),
            ("answer-key text in a finding", mutate(make_run(), lambda r: r["cases"][0]["results"][0]["findings"][0].update(
                text=cases["harness-0001"]["answer_key"]["defects"][0]["expected_finding"])), None, "holds answer-key text"),
        ]
        for name, run, manifest, expect in checks:
            with self.subTest(case=name):
                if manifest is None:
                    run["totals"] = rr.compute_totals(run["cases"], run["repeats"])
                errs = rr.check_run_against_set(run, manifest or m, cases)
                self.assertTrue(any(expect in e for e in errs), f"{name}: {errs}")

    def test_heldout_cases_reported_as_total_only(self):
        cases = cases_by_id()
        m = make_manifest(cases, heldout=("techpulse-0001",))
        visible = {k: v for k, v in SCORES.items() if k != "techpulse-0001"}
        ht = {"cases": 1, "recall": 0.5, "noise": None}
        good = make_run(m, scores=visible, heldout_totals=ht)
        self.assertEqual(rr.check_run_against_set(good, m, cases), [])
        leaked = make_run(m, heldout_totals=ht)  # lists the held-out case
        self.assertTrue(any("total only" in e for e in rr.check_run_against_set(leaked, m, cases)))
        no_total = make_run(m, scores=visible)
        self.assertTrue(any("total is required" in e for e in rr.check_run_against_set(no_total, m, cases)))
        named = mutate(good, lambda r: r["usage"].update(note="skipped detail for techpulse-0001"))
        self.assertTrue(any("names held-out case" in e for e in rr.check_run_against_set(named, m, cases)))
        wrong_count = mutate(good, lambda r: r["heldout_totals"].update(cases=3))
        self.assertTrue(any("holds out 1" in e for e in rr.check_run_against_set(wrong_count, m, cases)))


class Immutability(unittest.TestCase):
    def test_write_once_never_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = rr.write_run_record(make_run(), Path(tmp))
            self.assertEqual(path.name, RUN_ID + ".json")
            self.assertFalse(os.stat(path).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
            before = path.read_bytes()
            changed = make_run(scores={**SCORES, "harness-0002": (0, [(0, 5), (0, 5), (0, 5)])})
            with self.assertRaises(rr.RecordError) as ctx:
                rr.write_run_record(changed, Path(tmp))
            self.assertIn("never overwritten", str(ctx.exception))
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(rr.load_run_record(path)["run_id"], RUN_ID)

    def test_refuses_to_write_through_a_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "outside.txt"
            outside.write_text("keep", encoding="utf-8")
            (Path(tmp) / (RUN_ID + ".json")).symlink_to(outside)
            with self.assertRaises(rr.RecordError):
                rr.write_run_record(make_run(), Path(tmp))
            self.assertEqual(outside.read_text(encoding="utf-8"), "keep")

    def test_new_run_gets_new_id(self):
        ids = {rr.new_run_id() for _ in range(50)}
        self.assertEqual(len(ids), 50)
        for i in ids:
            self.assertRegex(i, r"^run-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")

    def test_invalid_record_is_not_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(rr.RecordError):
                rr.write_run_record(mutate(make_run(), _set(("totals", "recall"), 0.1)), Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_renamed_record_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = rr.write_run_record(make_run(), Path(tmp))
            other = Path(tmp) / "run-20261215T101500Z-ffffffff.json"
            other.write_bytes(path.read_bytes())
            with self.assertRaises(rr.RecordError):
                rr.load_run_record(other)


class CompareRule(unittest.TestCase):
    def _power_manifest(self, n_bug=20, n_healthy=2):
        cases = {}
        for i in range(n_bug):
            c = tcf.bug_case()
            c["id"] = f"harness-{2000 + i}"
            cases[c["id"]] = c
        for i in range(n_healthy):
            c = tcf.healthy_case()
            c["id"] = f"harness-{3000 + i}"
            cases[c["id"]] = c
        return make_manifest(cases)

    def _power_run(self, manifest, per_case_repeats, run_id):
        scores = {}
        for e in manifest["cases"]:
            cid = e["id"]
            exp = 1 if cid.startswith("harness-2") else 0
            scores[cid] = (exp, per_case_repeats(cid))
        return make_run(manifest=manifest, scores=scores, repeats=3, run_id=run_id)

    def verdict(self, result, metric):
        return next(m for m in result["metrics"] if m["metric"] == metric)

    def test_under_20_bug_cases_prints_insufficient_power(self):
        steady_a = {
            "harness-0001": (1, [(0, 0), (0, 0), (0, 0)]),
            "harness-0002": (0, [(0, 0), (0, 0), (0, 0)]),
            "harness-0003": (1, [(0, 0), (0, 0), (0, 0)]),
            "techpulse-0001": (1, [(0, 0), (0, 0), (0, 0)]),
        }
        steady_b = {
            "harness-0001": (1, [(1, 0), (1, 0), (1, 0)]),
            "harness-0002": (0, [(0, 0), (0, 0), (0, 0)]),
            "harness-0003": (1, [(1, 0), (1, 0), (1, 0)]),
            "techpulse-0001": (1, [(1, 0), (1, 0), (1, 0)]),
        }
        a = make_run(scores=steady_a, run_id="run-20261215T101500Z-00000001")
        b = make_run(scores=steady_b, run_id="run-20261215T111500Z-00000002")
        r = rr.compare_runs(a, b)
        self.assertTrue(r["comparable"])
        self.assertEqual(r["bug_cases"], 3)
        self.assertEqual(r["paired_flips"]["net"], 3)
        self.assertEqual(self.verdict(r, "recall")["verdict"], "insufficient power")
        self.assertEqual(self.verdict(r, "noise")["verdict"], "insufficient power")

    def test_paired_flips_and_threshold_with_20_bug_cases(self):
        m = self._power_manifest(20, 2)
        base_a = self._power_run(m, lambda cid: [(0, 0), (0, 0), (0, 0)], "run-20261215T101500Z-00000003")

        # 1 flip out of 20 with spread 0 => delta == 1/20 == max(0, 1/20) => no reliable change
        one_flip = self._power_run(
            m,
            lambda cid: [(1, 0), (1, 0), (1, 0)] if cid == "harness-2000" else [(0, 0), (0, 0), (0, 0)],
            "run-20261215T111500Z-00000004",
        )
        r1 = rr.compare_runs(base_a, one_flip)
        self.assertTrue(r1["comparable"])
        self.assertEqual(r1["paired_flips"], {"gained": ["harness-2000"], "lost": [], "net": 1})
        self.assertEqual(self.verdict(r1, "recall")["verdict"], "no reliable change")

        # 2 flips out of 20 with spread 0 => 2/20 > 1/20 => real change
        two_flips = self._power_run(
            m,
            lambda cid: [(1, 0), (1, 0), (1, 0)] if cid in ("harness-2000", "harness-2001") else [(0, 0), (0, 0), (0, 0)],
            "run-20261215T121500Z-00000005",
        )
        r2 = rr.compare_runs(base_a, two_flips)
        self.assertEqual(r2["paired_flips"], {"gained": ["harness-2000", "harness-2001"], "lost": [], "net": 2})
        self.assertEqual(self.verdict(r2, "recall")["verdict"], "real change")

        # Repeat spread = 0.15 in run_b (per-repeat recall: 3/20, 0/20, 3/20 => 2/20 net flips <= 0.15 => no reliable change)
        noisy_two = self._power_run(
            m,
            lambda cid: [(1, 0), (0, 0), (1, 0)] if cid in ("harness-2000", "harness-2001")
            else ([(1, 0), (0, 0), (0, 0)] if cid == "harness-2002" else [(0, 0), (0, 0), (0, 0)]),
            "run-20261215T131500Z-00000006",
        )
        r3 = rr.compare_runs(base_a, noisy_two)
        rec3 = self.verdict(r3, "recall")
        self.assertAlmostEqual(rec3["spread"], 0.15)
        self.assertEqual(rec3["verdict"], "no reliable change")

        # 4 flips out of 20 (0.20 > 0.15 spread: r1=7/20, r2=4/20, r3=4/20 => spread 0.15) => real change
        four_flips = self._power_run(
            m,
            lambda cid: [(1, 0), (1, 0), (1, 0)] if cid in ("harness-2000", "harness-2001", "harness-2002", "harness-2003")
            else ([(1, 0), (0, 0), (0, 0)] if cid in ("harness-2004", "harness-2005", "harness-2006") else [(0, 0), (0, 0), (0, 0)]),
            "run-20261215T141500Z-00000007",
        )
        r4 = rr.compare_runs(base_a, four_flips)
        self.assertAlmostEqual(self.verdict(r4, "recall")["spread"], 0.15)
        self.assertEqual(self.verdict(r4, "recall")["verdict"], "real change")

    def test_not_comparable(self):
        a = make_run()
        other_set = mutate(make_run(run_id="run-20261215T111500Z-00000008"), _set(("set_sha256",), "c" * 64))
        self.assertFalse(rr.compare_runs(a, other_set)["comparable"])
        other_task = mutate(make_run(run_id="run-20261215T111500Z-00000009"), _set(("task_type",), "security_review"))
        self.assertFalse(rr.compare_runs(a, other_task)["comparable"])
        partial = make_run(run_id="run-20261215T111500Z-0000000a")
        partial["cases"][1]["results"][1] = {"repeat": 2, "expected": 0, "caught": 0, "extras": 0, "findings": [], "error": "timeout"}
        partial["totals"] = rr.compute_totals(partial["cases"], 3)
        self.assertEqual(rr.run_errors(partial), [])
        self.assertIn("partial run", rr.compare_runs(a, partial)["reason"])

    def test_refuses_differing_model_tool_version_or_prompt(self):
        a = make_run()
        diff_model = mutate(make_run(run_id="run-20261215T111500Z-0000000b"),
                            lambda r: r["reviewer"].update(model_version="example-model-2026-12-01"))
        res_m = rr.compare_runs(a, diff_model)
        self.assertFalse(res_m["comparable"])
        self.assertIn("model_version", res_m["reason"])

        diff_tool = mutate(make_run(run_id="run-20261215T111500Z-0000000d"),
                           lambda r: r["reviewer"].update(tool_version="0.178.0"))
        res_t = rr.compare_runs(a, diff_tool)
        self.assertFalse(res_t["comparable"])
        self.assertIn("tool_version", res_t["reason"])

        diff_tool_name = mutate(make_run(run_id="run-20261215T111500Z-0000000f"),
                                lambda r: r["reviewer"].update(tool_name="claude"))
        res_tn = rr.compare_runs(a, diff_tool_name)
        self.assertFalse(res_tn["comparable"])
        self.assertIn("tool_name", res_tn["reason"])

        diff_prompt = mutate(make_run(run_id="run-20261215T111500Z-0000000e"),
                             _set(("instructions_sha256",), "f" * 64))
        res_p = rr.compare_runs(a, diff_prompt)
        self.assertFalse(res_p["comparable"])
        self.assertIn("instructions_sha256", res_p["reason"])


class CommandLine(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", "-B", str(SRC / "review_eval_records.py"), *args],
                              capture_output=True, text=True, timeout=60)

    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases_dir = root / "cases"
            cases_dir.mkdir()
            cases = cases_by_id()
            for cid, c in cases.items():
                (cases_dir / f"{cid}.json").write_text(json.dumps(c), encoding="utf-8")
            m = make_manifest(cases)
            (root / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
            run_path = rr.write_run_record(make_run(m), root)
            self.assertEqual(self.cli("manifest", str(root / "manifest.json"), "--cases-dir", str(cases_dir)).returncode, 0)
            self.assertEqual(self.cli("run", str(run_path), "--manifest", str(root / "manifest.json"),
                                      "--cases-dir", str(cases_dir)).returncode, 0)
            (cases_dir / "harness-0001.json").write_text(json.dumps(mutate(cases["harness-0001"], lambda c: c["reviewer_visible"].update(description="edited title"))), encoding="utf-8")
            r = self.cli("manifest", str(root / "manifest.json"), "--cases-dir", str(cases_dir))
            self.assertEqual(r.returncode, 1)
            self.assertIn("changed since the set was made", r.stdout)
            self.assertEqual(self.cli("compare", str(run_path), str(run_path)).returncode, 0)
            self.assertEqual(self.cli("run", str(root / "missing.json")).returncode, 2)
            self.assertEqual(self.cli("run", str(run_path), "--manifest", str(root / "manifest.json")).returncode, 2)
            self.assertEqual(self.cli().returncode, 2)


class PublicPRSplitReport(unittest.TestCase):
    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-I", "-B", str(SRC / "review_eval_records.py"), *args],
            capture_output=True,
            text=True,
            timeout=60,
        )

    def _pr_healthy_case(self, case_id: str = "techpulse-0003", control_for: str = "techpulse-0001") -> dict:
        c = tcf.healthy_case()
        c["id"] = case_id
        c["reviewer_visible"]["repo"] = {"name": "techpulse-os", "remote": "https://github.com/example/techpulse-os"}
        c["answer_key"]["label"] = "techpulse"
        c["answer_key"]["source_adapter"] = "github_pr"
        c["answer_key"]["provenance"] = {"pr_number": 15, "control_for": control_for}
        return c

    def test_mixed_public_pr_and_non_public_run(self):
        cases = cases_by_id()
        cases["techpulse-0003"] = self._pr_healthy_case()
        manifest = make_manifest(cases)
        scores = {
            "harness-0001": (1, [(1, 0), (1, 1), (1, 0)]),
            "harness-0002": (0, [(0, 1), (0, 0), (0, 0)]),
            "harness-0003": (1, [(1, 0), (0, 0), (1, 0)]),
            "techpulse-0001": (1, [(0, 0), (1, 0), (1, 0)]),
            "techpulse-0003": (0, [(0, 0), (0, 1), (0, 1)]),
        }
        run = make_run(manifest, scores=scores)
        report = rr.split_by_source_report(run, cases, manifest=manifest)

        self.assertEqual(report["run_id"], run["run_id"])
        self.assertEqual(report["overall"]["cases"], 5)
        self.assertEqual(report["overall"]["bug_cases"], 3)
        self.assertEqual(report["overall"]["healthy_cases"], 2)
        self.assertAlmostEqual(report["overall"]["recall"], 7 / 9)
        self.assertAlmostEqual(report["overall"]["noise"], 3 / 6)

        # public_pr: techpulse-0001 (bug: 0,1,1) + techpulse-0003 (healthy: noise 0,1,1)
        pub = report["public_pr"]
        self.assertEqual(pub["cases"], 2)
        self.assertEqual(pub["bug_cases"], 1)
        self.assertEqual(pub["healthy_cases"], 1)
        self.assertEqual(pub["failed_cells"], 0)
        self.assertAlmostEqual(pub["recall"], 2 / 3)
        self.assertAlmostEqual(pub["noise"], 2 / 3)
        self.assertEqual([p["recall"] for p in pub["per_repeat"]], [0.0, 1.0, 1.0])

        # non_public: harness-0001 (1,1,1) + harness-0003 (1,0,1) + harness-0002 (healthy: noise 1,0,0)
        priv = report["non_public"]
        self.assertEqual(priv["cases"], 3)
        self.assertEqual(priv["bug_cases"], 2)
        self.assertEqual(priv["healthy_cases"], 1)
        self.assertEqual(priv["failed_cells"], 0)
        self.assertAlmostEqual(priv["recall"], 5 / 6)
        self.assertAlmostEqual(priv["noise"], 1 / 3)

    def test_single_source_runs_public_only_and_private_only(self):
        # Public-PR-only run
        pub_cases = {"techpulse-0001": tcf.pr_case(), "techpulse-0003": self._pr_healthy_case()}
        pub_manifest = make_manifest(pub_cases, set_id="pub-only")
        pub_scores = {
            "techpulse-0001": (1, [(1, 0), (1, 0), (0, 0)]),
            "techpulse-0003": (0, [(0, 0), (0, 1), (0, 0)]),
        }
        pub_report = rr.split_by_source_report(
            make_run(pub_manifest, scores=pub_scores), pub_cases, manifest=pub_manifest
        )
        self.assertEqual(pub_report["public_pr"]["cases"], 2)
        self.assertAlmostEqual(pub_report["public_pr"]["recall"], 2 / 3)
        self.assertAlmostEqual(pub_report["public_pr"]["noise"], 1 / 3)
        self.assertEqual(pub_report["non_public"]["cases"], 0)
        self.assertIsNone(pub_report["non_public"]["recall"])
        self.assertIsNone(pub_report["non_public"]["noise"])

        # Non-public-only run
        priv_cases = {"harness-0001": tcf.bug_case(), "harness-0002": tcf.healthy_case()}
        priv_manifest = make_manifest(priv_cases, set_id="priv-only")
        priv_scores = {
            "harness-0001": (1, [(1, 0), (0, 0), (1, 0)]),
            "harness-0002": (0, [(0, 0), (0, 0), (0, 0)]),
        }
        priv_report = rr.split_by_source_report(
            make_run(priv_manifest, scores=priv_scores), priv_cases, manifest=priv_manifest
        )
        self.assertEqual(priv_report["non_public"]["cases"], 2)
        self.assertAlmostEqual(priv_report["non_public"]["recall"], 2 / 3)
        self.assertAlmostEqual(priv_report["non_public"]["noise"], 0.0)
        self.assertEqual(priv_report["public_pr"]["cases"], 0)
        self.assertIsNone(priv_report["public_pr"]["recall"])
        self.assertIsNone(priv_report["public_pr"]["noise"])

    def test_failed_cells_excluded_in_splits_and_heldout_isolated(self):
        cases = cases_by_id()
        held_pub = tcf.pr_case()
        held_pub["id"] = "techpulse-9001"
        cases["techpulse-9001"] = held_pub
        held_priv = tcf.bug_case()
        held_priv["id"] = "harness-9002"
        cases["harness-9002"] = held_priv

        manifest = make_manifest(cases, heldout=("techpulse-9001", "harness-9002"))
        run = make_run(manifest, heldout_totals={"cases": 2, "recall": 0.5, "noise": None})
        # Fail repeat 1 of techpulse-0001 (public_pr); repeats 2 and 3 both caught -> recall 1.0
        for c in run["cases"]:
            if c["id"] == "techpulse-0001":
                c["results"][0] = {"repeat": 1, "expected": 1, "caught": 0, "extras": 0, "findings": [], "error": "timeout"}
        run["totals"] = rr.compute_totals(run["cases"], 3)

        report = rr.split_by_source_report(run, cases, manifest=manifest)
        self.assertEqual(report["public_pr"]["cases"], 1)
        self.assertEqual(report["public_pr"]["failed_cells"], 1)
        self.assertIsNone(report["public_pr"]["per_repeat"][0]["recall"])
        self.assertAlmostEqual(report["public_pr"]["recall"], 1.0)
        self.assertEqual(report["non_public"]["cases"], 3)
        self.assertEqual(report["heldout_totals"], {"cases": 2, "recall": 0.5, "noise": None})

        serialized = json.dumps(report)
        self.assertNotIn("techpulse-9001", serialized)
        self.assertNotIn("harness-9002", serialized)

        # Missing visible case metadata raises RecordError.
        incomplete_cases = {k: v for k, v in cases.items() if k != "techpulse-0001"}
        with self.assertRaises(rr.RecordError):
            rr.split_by_source_report(run, incomplete_cases)

    def test_cli_report_subcommand(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cases_dir = root / "cases"
            cases_dir.mkdir()
            cases = cases_by_id()
            for cid, c in cases.items():
                (cases_dir / f"{cid}.json").write_text(json.dumps(c), encoding="utf-8")
            manifest = make_manifest(cases)
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            run_path = rr.write_run_record(make_run(manifest), root)

            ok = self.cli("report", str(run_path), "--cases-dir", str(cases_dir), "--manifest", str(manifest_path))
            self.assertEqual(ok.returncode, 0)
            payload = json.loads(ok.stdout)
            self.assertEqual(payload["public_pr"]["cases"], 1)
            self.assertEqual(payload["non_public"]["cases"], 3)

            ok_no_manifest = self.cli("report", str(run_path), "--cases-dir", str(cases_dir))
            self.assertEqual(ok_no_manifest.returncode, 0)

            renamed_path = root / "renamed.json"
            renamed_path.write_text(run_path.read_text(encoding="utf-8"), encoding="utf-8")
            renamed = self.cli("report", str(renamed_path), "--cases-dir", str(cases_dir))
            self.assertEqual(renamed.returncode, 1)
            self.assertIn("file name must be the run_id", renamed.stdout)

            bad_usage = self.cli("report", str(run_path))
            self.assertEqual(bad_usage.returncode, 2)

            other_manifest = mutate(manifest, _set(("set_id",), "other-set"))
            other_manifest["set_sha256"] = rr.set_sha256(other_manifest["cases"])
            other_manifest_path = root / "other_manifest.json"
            other_manifest_path.write_text(json.dumps(other_manifest), encoding="utf-8")
            mismatch = self.cli("report", str(run_path), "--cases-dir", str(cases_dir), "--manifest", str(other_manifest_path))
            self.assertEqual(mismatch.returncode, 1)


class SameFamilyAndDuplicateFindingRules(unittest.TestCase):
    def test_duplicate_finding_excluded_from_extras_and_cannot_also_be_matched(self):
        run = make_run()
        rep0 = run["cases"][0]["results"][0]
        rep0["findings"].append(
            {"path": "src/module.py", "line": 10, "text": "Duplicate of d1", "matched": False, "duplicate": True}
        )
        # caught stays 1, extras stays 0 because duplicate is neither caught nor extras.
        self.assertEqual(rr.run_errors(run), [])

        bad = copy.deepcopy(run)
        bad["cases"][0]["results"][0]["findings"][-1]["matched"] = True
        bad["cases"][0]["results"][0]["caught"] = 2
        errs = rr.run_errors(bad)
        self.assertTrue(any("both matched and duplicate" in e for e in errs))

    def test_same_family_requires_family_relation_and_blocks_cross_family_compare(self):
        manifest = make_manifest(cases_by_id())
        run_a = make_run(manifest=manifest, run_id="run-20261215T100000Z-11111111")
        run_a["judge"] = {
            "model_name": "gpt-5-codex",
            "model_version": "gpt-5-codex",
            "tool_name": "codex",
            "tool_version": "0.177.4",
            "instructions_sha256": "b" * 64,
            "provider_family": "openai",
            "family_relation": "same_family",
        }
        self.assertEqual(rr.run_errors(run_a), [])

        missing_rel = copy.deepcopy(run_a)
        del missing_rel["judge"]["family_relation"]
        self.assertTrue(any("family_relation" in e for e in rr.run_errors(missing_rel)))

        wrong_rel = copy.deepcopy(run_a)
        wrong_rel["judge"]["provider_family"] = "anthropic"
        wrong_rel["judge"]["tool_name"] = "claude"
        wrong_rel["judge"]["model_name"] = "claude-sonnet"
        wrong_rel["judge"]["model_version"] = "claude-sonnet"
        self.assertTrue(any("cannot be 'same_family'" in e for e in rr.run_errors(wrong_rel)))

        run_cross = copy.deepcopy(run_a)
        run_cross["run_id"] = "run-20261215T110000Z-22222222"
        run_cross["judge"] = {
            "model_name": "claude-sonnet",
            "model_version": "claude-sonnet-4",
            "tool_name": "claude",
            "tool_version": "2.0.0",
            "instructions_sha256": "b" * 64,
            "provider_family": "anthropic",
            "family_relation": "cross_family",
        }
        cmp_res = rr.compare_runs(run_a, run_cross)
        self.assertFalse(cmp_res["comparable"])
        self.assertIn("judge.family_relation", cmp_res["reason"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
