# ADR-001: Unattended Authentication and Host-Local Kill Switch

## Status

Proposed (pending maintainer approval)

## Date

2026-12-15

## Context

Unattended scheduler runs execute review evaluations without an interactive operator at the keyboard. Sharing interactive subscription credentials risks exhausting interactive rate-limit windows or violating usage boundaries. Synced directories also introduce split-brain risk if multiple machines read or clear emergency stop markers. The runner needs isolated credentials, strict environment hygiene, and reliable local execution controls.

## Decision

1. **Dedicated API-key or key-proxy authentication:** Unattended scheduled runs authenticate exclusively through dedicated API keys or a local key-proxy. Every run record logs its `auth_mode`.
2. **Zero interactive subscription window draw:** Unattended runs must never draw on an interactive subscription window, such as an interactive Claude Pro window.
3. **Scrubbed subprocess environment:** Each reviewer subprocess runs with a scrubbed environment containing only the exact variables required by its CLI (`src/review_eval_adapters.py`).
4. **Host-local unsynced kill switch:** The kill switch file resides strictly on host-local unsynced storage, never inside any synced folder or repository checkout.
5. **Pre-run and per-cell kill-switch checks:** The scheduler checks the kill switch before starting a run and before each review cell. When present, the scheduler halts cleanly without modifying completed records.
6. **Host-local single-instance lockfile:** A single-instance lockfile on host-local unsynced storage prevents overlapping scheduled runs on the runner host. Stale-lock cleanup requires explicit PID and process liveness verification before clearing.

## Rejected Alternatives

- **Do not build:** Leaving unattended auth and stop controls unspecified risks silent quota drain, overlapping runs, and leaked credentials.
- **Share interactive subscription credentials:** Reusing an operator's interactive session for scheduled jobs exhausts interactive capacity and couples unattended failures to interactive work.
- **Store the kill switch inside a synced folder:** Sync latency, conflict copies, or stale propagation can re-enable or delay an emergency stop.

## Consequences

- Operators must provision dedicated non-interactive API or key-proxy credentials before enabling scheduled runs.
- Emergency halts require direct local shell access or a local control hook on the runner host.
- Scrubbed environments prevent accidental credential leakage to untrusted reviewed artifacts.

### Reversibility

Operators can disable the scheduler trigger and revert to manual runs at any time with zero schema changes. Existing immutable run records remain valid because `auth_mode` is already part of the run schema.

## Verification/Gates

- Pre-run assertions reject any `run_mode: scheduled` invocation configured with an interactive `auth_mode`.
- Unit tests in `tests/test_runner.py` confirm scrubbed subprocess environments pass only allowlisted CLI variables.
- Canary tests verify that creating the host-local kill switch halts execution before the next cell and preserves prior state.
- Concurrency tests confirm the host-local lockfile blocks overlapping scheduler launches while safely clearing verified stale PIDs.
- Path validation rejects kill-switch or lockfile locations inside the repository checkout or any synced directory tree.
