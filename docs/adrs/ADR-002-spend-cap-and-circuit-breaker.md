# ADR-002: Spend Cap, Circuit Breaker, and Alerting

## Status

Accepted (2026-12-18)

## Date

2026-12-15 (updated 2026-12-18)

## Context

Unattended evaluation loops can burn substantial quota or money if a broken runner retries indefinitely. Token and dollar estimates drift across providers, model tiers, and billing updates. Automated fallback across providers also invalidates paired comparisons across runs. The scheduler needs predictable volume limits, deterministic failure isolation, and leak-free notifications.

## Decision

1. **Reviews-per-runner counting:** Spend caps count reviews per runner per run (`cap.reviews_per_runner`), never tokens or estimated dollars.
2. **Calibrated thresholds:** Thresholds come from the 2026-12-15 three-review `agy` pilot, pending a later `codex` calibration check. That pilot used `1.9%` of 5-hour quota (`~0.63%` per review), `28.8s` wall-clock, and `3/3` recall:
   - **Manual soft cap:** `60` reviews per runner per run (covers `20` bug cases × `3` repeats). Manual runs pause between reviews for interactive confirmation or a `--cap` override.
   - **Host-local hard ceiling:** `90` reviews per runner per run, stored unsynced and enforced by `DEFAULT_HARD_CEILING` in `src/review_eval_runner.py`. No override may exceed this ceiling.
3. **Zero overrides in scheduled mode:** Scheduled runs reject all cap overrides in both `src/review_eval_runner.py` and `src/review_eval_records.py` (`src/run.schema.json`). Upon reaching the cap, a scheduled run halts, records an incomplete non-comparable run, and emits one alert.
4. **Interactive human override authority:** Only a human operator at the keyboard may raise a manual cap. Every override records `cap_value`, `override_value`, `time`, and a one-line `reason` in `overrides[]`. Models, agents, runners, or synced files cannot raise caps.
5. **Per-runner circuit breaker with zero fallback:** A runner stops after `2` consecutive failures or `1` HTTP `429` response. Failed cells record `"not run"`, never misses. A failing runner never falls back to another provider or model. Partial runs are non-comparable and resume only under the same `run_id` and resolved `model_version` within `24` hours.
6. **One-alert-per-run cap:** Each run sends at most one alert containing aggregate counts and neutral case IDs only, routed through the host's pluggable redacted telemetry and alert sink. Alerts never include answer-key text, diffs, findings, or retrospective excerpts.

## Rejected Alternatives

- **Do not build:** Uncapped runs can exhaust provider quotas overnight or mask systemic CLI failures behind silent retries.
- **Token or dollar budget caps:** Provider metering differs across tools, and pricing shifts break reproducible run budgets.
- **Automatic cross-provider fallback:** Switching models mid-run breaks the comparability tuple `(model_version, tool_name, tool_version, instructions_sha256, set_sha256)`.

## Consequences

- Scheduled runs terminate early rather than exceeding `60` reviews per runner, preserving quota at the cost of incomplete runs on larger sets.
- Raising the hard ceiling requires an explicit local code or unsynced config update by the maintainer.
- Single-alert payloads prevent alert storms and eliminate answer-key leakage through notification channels.

### Reversibility

Maintainers can recalibrate `60` and `90` after the `codex` pilot by updating the runner constants and local hard ceiling. Existing run records preserve historical `cap` and `overrides[]` fields without migration.

## Verification/Gates

- `tests/test_records.py` verifies rejection of overrides lacking a reason, non-increasing overrides, out-of-window timestamps, and any override in `run_mode: scheduled`.
- `tests/test_runner.py` verifies pauses at the `60` soft cap, hard rejection past `90`, and clean stops without fallback.
- Circuit-breaker tests verify immediate runner halt after `2` consecutive failures or `1` HTTP `429`, marking failed cells as `"not run"`.
- Alert schema validation confirms each run emits at most one notification containing only numeric counts and neutral case IDs.
