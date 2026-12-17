# ADR-004: Staged Schedule Topology and Automated-Use Terms

## Status

Proposed (pending maintainer approval)

## Date

2026-12-15

## Context

Launching full monthly evaluation sweeps before assembling enough bug cases wastes quota and produces underpowered verdicts. Under `20` bug cases, `compare_runs` returns `"insufficient power"` instead of a meaningful verdict. Tool versions and resolved model IDs also shift silently over time, invalidating longitudinal comparisons. Additionally, runner terms of service differ regarding unattended automation.

## Decision

1. **Staged off-hours schedule topology:** All scheduled jobs run off-hours on the designated runner host through the host scheduler in three gated stages:
   - **Stage 1 — Weekly deterministic harvest:** Scans eligible sources and writes draft candidate proposals only. An operator must approve every candidate before it becomes an active case.
   - **Stage 2 — Weekly drift check:** Inspects installed CLI `tool_version` and resolved `model_version` values against the current baseline. On drift, it sends one alert and requests operator approval before re-baselining.
   - **Stage 3 — Monthly scheduled re-run:** Executes monthly only on `agy` and `codex` after three mandatory gates pass:
     1. At least `20` bug cases exist in the active set (satisfying power and the `25%`–`40%` held-out rule).
     2. Calibrated spend caps and hard ceilings are active.
     3. Automated-use terms of service for each scheduled runner are explicitly verified.
2. **Case-harvest boundary enforcement:** Stage 1 preserves the locked 2026-12-15 harvest boundary. Retrospective records remain strictly for real incidents and review misses (`review_miss: "yes"`). Review agents remain strictly read-only, while the orchestrator logs high-signal review catches separately as candidate cases.
3. **Explicit `claude` exclusion:** `claude` stays out of all unattended scheduled runs. Running `claude` requires explicit per-run operator approval.
4. **Heartbeat and missed-run observability:** Every scheduled stage writes a host-local heartbeat file upon completion. Missed runs surface automatically in the scheduled digest.

## Rejected Alternatives

- **Do not build:** Relying strictly on manual runs leaves CLI and model drift undetected until an ad-hoc benchmark fails.
- **Enable all stages immediately across all runners:** Launching monthly sweeps before reaching `20` bug cases produces underpowered runs and risks violating unverified runner terms.
- **Auto-promote harvested cases without human review:** Automated ingestion without approval risks fixture bugs and answer-key leakage into reviewer inputs.

## Consequences

- Stage 3 stays dormant until the dataset reaches `20` approved bug cases and terms checks are recorded.
- Weekly drift alerts require periodic operator sign-off when CLI packages or backend model IDs update.
- Keeping `claude` manual protects interactive windows while trading off automated longitudinal tracking for that runner.

### Reversibility

Operators can pause or remove any individual stage in the host scheduler without affecting Stages 1–2 or manual CLI runs. Adding `claude` to Stage 3 later requires a new ADR amendment documenting verified automated-use terms and non-interactive billing.

## Verification/Gates

- Stage 1 dry-run tests verify the harvester writes candidate proposal files only and never mutates active manifests or cases.
- Stage 2 tests verify version or model ID changes trigger at most one drift alert and block automatic baseline updates.
- Stage 3 pre-flight checks block execution unless `bug_case_count >= 20`, `cap.reviews_per_runner` is set, and the terms-verified flag is present.
- Scheduler configuration validation enforces the `agy` and `codex` allowlist and rejects `claude` in `run_mode: scheduled`.
- Digest checks verify recent host-local heartbeat timestamps and flag overdue stages.
