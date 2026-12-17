# ADR-003: Single-Writer Execution, One-Way Vendoring, and Leak-Proof Isolation

## Status

Proposed (pending maintainer approval)

## Date

2026-12-15

## Context

Multi-host file synchronization creates race conditions when two machines write evaluation results simultaneously. Reviewers also risk data contamination if they inspect git history, answer keys, or retrospective notes during evaluation. In addition, the public showcase repository must publish tooling and documentation without exposing private evaluation cases or incident text.

## Decision

1. **Single designated runner host:** Only one designated runner host executes scheduled evaluations and writes run records. Downstream machines act solely as read-only consumers of synced code.
2. **Immutable `0444` run records:** `write_run_record` creates `<run_id>.json` once using exclusive creation (`O_CREAT | O_EXCL`), refuses symbolic links or overwrites, and applies `0444` read-only permissions. `load_run_record` rejects records whose filename differs from `run_id`.
3. **One-way hash-checked vendoring:** Code moves from the canonical workspace to downstream mirrors in one direction only through a hash-checked sync. Downstream mirrors never push records, configs, or overrides back to the runner host.
4. **Leak-proof checkout invariants:** Every reviewer receives an exported copy of the pre-fix tree with no `.git` directory. The export excludes retrospective notes, the eval workspace, agent memory, and project policy instructions. A scrubbed environment, an isolated read-only workspace, and enum-only judge output contain prompt-injection attempts from untrusted artifacts.
5. **Mandatory pre-run leak gate:** Before executing any review, `src/review_eval_runner.py` scans the real exported tree. It aborts the run if any answer-key text, `fix_sha` prefix, or retrospective name appears.
6. **Strict showcase repository exclusion:** Real evaluation cases, held-out sets, and retrospective text never enter the public showcase repository. The showcase repository contains only schemas, runner and validator source, tests, documentation, and sanitized sample fixtures.

## Rejected Alternatives

- **Do not build:** Uncoordinated multi-host writes corrupt run logs, and live git checkouts leak fix commits directly to reviewers.
- **Active-active multi-host execution:** Running the scheduler on multiple hosts splits quota tracking and introduces sync conflicts on manifests and run histories.
- **Passing live git worktrees to reviewers:** Git metadata, reflogs, and commit messages expose future fixes and distort recall scores.

## Consequences

- Evaluation capacity scales vertically on one runner host rather than horizontally across multiple workstations.
- Updating code on downstream mirrors requires running the explicit one-way hash-checked vendoring step.
- Separating private datasets from the showcase repo requires maintaining an external or private case directory for real runs.

### Reversibility

Operators can reassign the designated runner role to another host. Disable the old host scheduler, move the unsynced local ceiling and lockfile, and update the vendoring target. No run-record format changes are required.

## Verification/Gates

- `tests/test_records.py` verifies `0444` file permissions, exclusive creation, symlink refusal, and `run_id`-to-filename enforcement.
- `tests/test_runner.py` verifies exported trees omit `.git` and excluded directories, and confirms the pre-run leak gate aborts on injected answer-key strings.
- Vendoring scripts verify manifest SHA-256 checksums before and after copying code to downstream mirrors.
- Pre-publish checks scan the showcase repository tree to confirm zero real case files or retrospective excerpts are staged.
