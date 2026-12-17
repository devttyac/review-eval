# review-eval — Design Conditions for Steps 2–4 and the Scheduler

Requirements and design status, approved by the project maintainer. Steps 1–4 (`review_eval_case.py`, `review_eval_records.py`, `review_eval_adapters.py`, `review_eval_runner.py`, `review_eval_judge.py`) and the 4 proposed scheduler ADRs exist. CLI envelopes are mock-tested pending live calibration, and scheduler code is unbuilt. Each item is a binding condition.

## (a) Adopted architect conditions

**Isolation**
1. A reviewer gets an exported copy of the pre-fix tree with no `.git` folder. The export leaves out retrospective notes, the eval workspace, agent memory, and project policy instructions.
2. The reviewer process runs with a scrubbed environment: only the variables the tool needs.
3. A leak test runs on the real exported tree before every run. It fails the run if any answer-key text, fix SHA or retrospective name is present.

**Failures and partial runs**
4. A failed cell (one case, one repeat) is recorded as "not run", never as a miss.
5. A partial run is never comparable. It may resume only under the same run id, with the same resolved model ID, within 24 hours of its start.
6. Each runner has a circuit breaker: it stops after 2 consecutive failures or one HTTP 429. There is no fallback to another provider.

**Accounts and identity**
7. An unattended run must not draw on an interactive Claude Pro window.
8. Every run records the resolved model ID and the tool version. Runs are compared only on the tuple (resolved model ID, tool version, prompt hash, set hash).

**Variance rule**
9. At least 3 repeats per run.
10. Changes are measured as paired per-case flips: the same case, caught in one run and missed in the other.
11. A change counts only if it exceeds max(spread across repeats, one case flip).
12. Under 20 bug cases, the report prints "insufficient power" in place of any verdict.
13. Cases from public PRs are reported separately, because the model may have seen them in training.

**Judge**
14. The judge is a different model family from the reviewer being scored.
15. Deterministic matching runs first (path plus line range or section); the model judges only what remains.
16. The judge's output is enum-only, such as `matched` or `not_matched`, with no free text.
17. The judge is calibrated on about 20 labelled findings before its first scored run.
18. The judge's identity (model ID, tool version, prompt hash) is recorded in the run.

**Placement**
19. Only the designated runner host writes run records.
20. Code reaches any downstream mirror one way only, through a hash-checked sync. Case data is never shared.
21. A run sends at most one alert, holding counts and case ids only.
22. The kill switch and the lockfile are host-local and never inside a synced folder.

**Order**
23. Runners: `claude` and `agy` first, then `codex`.
24. Task types: open user-defined `task_type` slugs (`^[a-z][a-z0-9_-]{1,63}$` — e.g., `code_review`, `security_review`, `sql_review`, `doc_review`, `pr_review`); `code_review` first, any other reviewer type on the same schema.

## (b) Spend cap design

1. The cap counts **reviews per runner per run**, not tokens or dollars.
2. The cap number is never guessed. It is calibrated from a 3-review `agy` pilot (completed 2026-12-15) and a later `codex` check.
3. **Manual runs:**
   - A soft cap pauses between reviews and asks yes or no.
   - A `--cap` flag sets the cap for that run.
4. **Hard ceiling:** host-local and unsynced. No override passes it.
5. **Scheduled runs** have no override. At the cap the run stops, is marked incomplete, and sends one alert. Continuing needs a new approved run.
6. Only the interactive operator at the keyboard can raise a cap. A model, agent, runner or synced file cannot.
7. Every override is recorded in the run record: the cap in force, the override value, the time and a one-line reason.
8. A run that completes all its cases is comparable even if overridden. A run that stops short never is.

**Calibrated values (locked 2026-12-15):**
- **Pilot basis:** 3-review `agy` pilot (`1.9%` of 5-hour quota for 3 parallel blind reviews, `~0.63%` per review, `28.8s` wall-clock, `3/3` recall).
- **Manual soft cap:** `60` reviews per runner per run (overridable with `--cap`; covers `20` bug cases × `3` repeats).
- **Host-local hard ceiling:** `90` reviews per runner per run (unsynced; no override in scheduled mode or past the ceiling).

**Implemented so far** (`src/run.schema.json`, `src/review_eval_records.py`, `src/review_eval_runner.py`):
- Each run records `run_mode` (`manual` or `scheduled`), `auth_mode`, `cap.reviews_per_runner` and an `overrides[]` list. Each override holds `cap_value`, `override_value`, `time` and `reason`.
- The validator rejects:
  - an override without a one-line reason;
  - an override that does not raise the cap;
  - an override of a cap that is not in force;
  - an override timed outside the run;
  - any override in a scheduled run.
- `src/review_eval_runner.py` enforces the `60` manual soft cap + override chain, the host-local `90` hard ceiling (`DEFAULT_HARD_CEILING`), and zero overrides in scheduled mode (`src/review_eval_adapters.py` remains mock-tested pending live CLI calibration).

## (c) Scheduler

1. **Stage 1:** a weekly deterministic harvest that writes proposals only.
2. **Stage 2:** a weekly drift check of CLI versions and resolved model IDs. It alerts once and asks for approval.
3. **Stage 3:** a monthly scheduled re-run, on `agy` and `codex` only. It starts only when there are about 20 bug cases, a cap has been set, and their terms have been checked for automated use.
4. `claude` stays out of unattended runs unless the operator approves each run.
5. Runs execute on the designated runner host through the host scheduler, off-hours. Each writes a heartbeat file, and a missed run appears in the scheduled digest.

**Case-harvest boundary (locked 2026-12-15):**
- Keep retrospective records strictly for real incidents and review misses (`review_miss: "yes"`).
- Keep review agents strictly read-only (never write retrospective records).
- Have the orchestrator log high-signal review catches separately as `review-eval` candidate cases.

## (d) Architecture decision records required before any scheduler code

No scheduler code may be written until these four records exist and are approved:

1. Run record and comparability.
2. Isolation, leakage and prompt injection.
3. Unattended execution and spend control.
4. Placement and sync.

Each record must have these sections:
- **Context:** the forces and constraints.
- **Decision.**
- **Rejected alternatives:** always including "do not build".
- **Reversibility:** how to back out, and what that costs.
- **Verification plan:** the tests or canaries that prove the decision holds.

## Open discrepancies (current code versus these conditions)

- **Compare rule (resolved in Step 1):** `src/review_eval_records.py`, `src/run.schema.json`, and `docs/README.md` now enforce `N >= 3` repeats, paired per-case flips, the `max(spread, one flip)` threshold, and `"insufficient power"` under 20 bug cases.
- **Comparison key (resolved in Step 1):** `compare_runs` in `src/review_eval_records.py` now refuses comparisons when `model_version` (resolved model ID), `tool_name`, `tool_version`, `instructions_sha256`, `set_sha256`, or `task_type` differ.
- **Failed cells (resolved in Step 1):** `repeat_scores` and `compute_totals` in `src/review_eval_records.py` now exclude cells with `error` set as `"not run"` instead of counting them as misses or healthy cases.
- **Public-PR separation (resolved in Step 4):** `split_by_source_report` and the `report` command in `src/review_eval_records.py` report `public_pr` and `non_public` splits separately. Held-out cases stay isolated.
