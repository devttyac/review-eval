# ADR-004: Staged Schedule Topology and Automated-Use Terms

## Status

Accepted (2026-12-18)

## Date

2026-12-15 (updated 2026-12-18)

## Context

Launching full monthly evaluation sweeps before assembling enough bug cases wastes quota and produces underpowered verdicts. Under `20` bug cases, `compare_runs` returns `"insufficient power"` instead of a meaningful verdict. Tool versions and resolved model IDs also shift silently over time, invalidating longitudinal comparisons. Additionally, runner terms of service differ regarding unattended automation.

## Decision

1. **Single monthly job with three sequential gated phases:** All unattended scheduled evaluation runs on the designated runner host execute as one consolidated monthly job through the host scheduler in three sequential gated phases:
   - **Phase 1 — Deterministic harvest:** Scans eligible sources and writes draft candidate proposals only. An operator must approve every candidate before it becomes an active case.
   - **Phase 2 — Drift check:** Inspects installed CLI `tool_version` and resolved `model_version` values against the current baseline. On drift, it marks `action_required`, emits one neutral alert, and halts Phase 3 until the operator approves re-baselining.
   - **Phase 3 — Gated `agy` / `codex` re-run:** Executes only after all four mandatory gates pass:
     1. At least `20` bug cases exist in the active set (satisfying power and the `25%`–`40%` held-out rule).
     2. Calibrated spend caps (`60` soft cap) and the host-local hard ceiling (`90`) are active.
     3. Automated-use terms of service for each scheduled runner are explicitly verified.
     4. Zero unacknowledged version or model drift exists from Phase 2.
     If Phase 3 is gated off (for example `< 20` active bug cases, pending drift approval, or unverified terms), Phases 1–2 still complete cleanly without failing the monthly run.
2. **Case-harvest boundary enforcement:** Phase 1 preserves the locked 2026-12-15 harvest boundary. Retrospective records remain strictly for real incidents and review misses (`review_miss: "yes"`). Review agents remain strictly read-only, while the orchestrator logs high-signal review catches separately as candidate cases.
3. **Explicit `claude` exclusion:** `claude` stays out of all unattended scheduled runs. Running `claude` requires explicit per-run operator approval.
4. **OS permission compliance and pluggable 3-state telemetry:** Host schedulers must comply with OS permission boundaries (for example, never deploying raw macOS `launchd` agents targeting protected user `Documents` directories). Instead of a bespoke host-local heartbeat or custom digest, the outer scheduler wrapper emits one structured 3-state telemetry event (`succeeded`, `completed_with_errors`, `failed`) to a pluggable redacted telemetry sink upon exit on every exit path, paired with an off-box SLA watchdog that alerts on missed monthly runs.

## Rejected Alternatives

- **Do not build:** Relying strictly on manual runs leaves CLI and model drift undetected until an ad-hoc benchmark fails.
- **Enable all stages immediately across all runners:** Launching monthly sweeps before reaching `20` bug cases produces underpowered runs and risks violating unverified runner terms.
- **Auto-promote harvested cases without human review:** Automated ingestion without approval risks fixture bugs and answer-key leakage into reviewer inputs.

## Consequences

- Phase 3 stays dormant until the dataset reaches `20` approved bug cases, automated-use terms checks are recorded, and Phase 2 confirms zero unacknowledged drift.
- Skipping Phase 3 when gated off leaves Phases 1–2 as a clean `succeeded` monthly run (with `action_required` when harvest candidates or drift await review).
- Drift, cap-reached, and circuit-breaker halts surface as `completed_with_errors` with neutral error codes, while kill-switch halts, lockfile contention, leak-gate aborts, and runner errors surface as `failed`.
- Keeping `claude` manual protects interactive windows while trading off automated longitudinal tracking for that runner.

### Reversibility

Operators can disable the monthly job in the host scheduler or keep Phase 3 gated off without affecting manual CLI runs or Phases 1–2. Adding `claude` to Phase 3 later requires a new ADR amendment documenting verified automated-use terms and non-interactive billing.

## Verification/Gates

- Phase 1 dry-run tests verify the harvester writes candidate proposal files only and never mutates active manifests or cases.
- Phase 2 tests verify version or model ID changes trigger at most one neutral drift alert, mark `action_required`, halt Phase 3, and block automatic baseline updates.
- Sequential phase-gating checks verify Phase 3 skips cleanly without failing the monthly run when `< 20` active bug cases exist, when drift is unacknowledged, or when terms are unverified.
- Outer-wrapper telemetry tests verify 3-state emission (`succeeded`, `completed_with_errors`, `failed`) across every exit path, including kill-switch halt, lockfile contention, leak-gate abort, and off-box SLA watchdog detection of missed runs.
- Scheduler configuration validation enforces OS permission compliance, the `agy` and `codex` allowlist, and rejection of `claude` in `run_mode: scheduled`.
