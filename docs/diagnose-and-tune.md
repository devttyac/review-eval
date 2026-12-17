# Closed-Loop `diagnose` -> `tune` -> `compare` Workflow

`review-eval` is designed not just to benchmark reviewers, but to improve them systematically without overfitting to your evaluation set. The closed loop applies identically across any reviewer type (open user-defined `task_type` slugs matching `^[a-z][a-z0-9_-]{1,63}$`) and across any built-in (`claude`, `agy`, `codex`, `mock`) or custom (`--tool custom`) CLI harness.

## Any Reviewer Type

Define any `task_type` slug that matches your team's reviewers (`^[a-z][a-z0-9_-]{1,63}$`) and pair it with any `artifact_kind` (`diff`, `document`, `plan`, or `config`):

| Example `task_type` | Typical Artifact | Anchor Type | Primary Failure Modes |
|---|---|---|---|
| `code_review` | `diff` / `config` | `path` + `line_start..line_end` | Missed edge cases, shallow style nitpicks (noise), missing regression checks |
| `security_review` | `diff` / `document` / `config` | lines or `section` | Missed auth/injection/path-traversal boundaries, generic security boilerplate |
| `sql_review` | `diff` / `document` | lines or `section` | Unbounded scans, missing index/transaction guards, unsafe dynamic SQL |
| `doc_review` | `document` / `plan` (`snapshot`) | `section` (lines optional) | Unverified claims, broken cross-references, missing rollback/failure modes |
| `pr_review` | `diff` (`git` or `diff`) | `path` + `line_start..line_end` | Uncovered edge cases, regressions, or noisy non-blocking nits |
| `<custom_slug>` | any `artifact_kind` | lines and/or `section` | Any domain-specific reviewer rubric your team evaluates |

## Held-Out Isolation Rule (Non-Negotiable)

Once a case set reaches 20 bug cases, `review_eval_records.py` requires **25%–40%** of bug cases to be marked `"heldout": true` in the manifest.

- **Visible cases** appear per-case in the immutable run record (`runs/<run_id>.json`) and are used during `diagnose`.
- **Held-out cases** never appear individually in any run record — only as an aggregate `heldout_totals` (`cases`, `recall`, `noise`).
- Never inspect held-out answer keys, diffs, or per-case misses while tuning instructions. Tuning strictly against visible misses and verifying against `heldout_totals` prevents prompt overfitting.

## Phase 1: Baseline Run

Run the reviewer instructions (file `instructions-v1.md`) over a pinned manifest with at least 3 repeats (`--repeats 3`), then score with a cross-family judge:

```sh
# 1. Execute blind reviews (any built-in or custom CLI)
python3 -I -B src/review_eval_runner.py \
  --tool custom \
  --custom-cmd-json '["my-reviewer-cli", "--json"]' \
  --model deepseek-r1 \
  --cases-dir cases \
  --manifest manifests/code-review-v1.json \
  --staging-dir staging \
  --instructions-file prompts/code-review-v1.md \
  --repeats 3 \
  --timeout 180

# 2. Score with a cross-family judge into an immutable 0444 run record
python3 -I -B src/review_eval_judge.py \
  --staging staging/<run_id>.staging.json \
  --manifest manifests/code-review-v1.json \
  --cases-dir cases \
  --runs-dir runs \
  --judge-tool custom \
  --custom-cmd-json '["my-judge-cli", "--json"]' \
  --judge-model mistral-large \
  --timeout 180

# 3. Inspect public vs. private/local split and aggregate metrics
python3 -I -B src/review_eval_records.py report runs/<run_id_v1>.json \
  --cases-dir cases \
  --manifest manifests/code-review-v1.json
```

## Phase 2: Diagnose (Visible Cases Only)

Inspect the baseline run record (`runs/<run_id_v1>.json`) strictly on **visible** cases:

1. **False negatives (missed defects):** Identify visible bug cases where `caught < expected` across repeats. Categorize whether the miss is:
   - *Rubric gap* — the instructions never asked the reviewer to check that defect class (e.g. symlink traversal, silent zero-limit fallback, missing rollback step).
   - *Anchoring / formatting gap* — the reviewer described the issue but omitted `path`, `line`, or `section`, or wrapped output in invalid JSON.
   - *Consistency gap* — caught in 1/3 repeats but missed in 2/3 repeats (high `recall_stdev`).
2. **False positives (noise):** Inspect visible healthy control cases (`expected == 0`) with `extras > 0`. Identify recurring speculative or style-only findings that inflate `noise`.
3. **Do not inspect held-out cases.** Only note baseline `heldout_totals.recall` and `heldout_totals.noise` as your generalization benchmark.

## Phase 3: Tune

Create a new, versioned instructions file (`prompts/code-review-v2.md`) targeting the diagnosed defect classes:

- Make **minimal, generalizable rule changes** (add a concrete checklist item or explicit severity/evidence bar rather than naming specific files or case symptoms).
- Keep the prompt concise so it stays well below the Linux 128 KB single-argument limit for argv-based CLIs (`{PROMPT}` or `-p`).
- Never modify existing cases or manifests mid-experiment — `instructions_sha256` must be the only variable that changes between baseline and tuned runs (or, when comparing models/harnesses, keep `instructions_sha256` fixed and vary only the model/tool).

## Phase 4: Re-Run and Compare

Re-run the exact same manifest, model, tool, and repeat count using `prompts/code-review-v2.md`, score with the same judge family/instructions, and evaluate the delta:

```sh
python3 -I -B src/review_eval_records.py report runs/<run_id_v2>.json \
  --cases-dir cases \
  --manifest manifests/code-review-v1.json
```

For identical-configuration regression checks (same `(model_version, tool_name, tool_version, instructions_sha256, set_sha256, task_type)`), run the paired comparator:

```sh
python3 -I -B src/review_eval_records.py compare runs/<run_id_a>.json runs/<run_id_b>.json
```

### Promotion Gate

Promote `instructions-v2.md` only when all four conditions hold:

1. **Visible recall improves** (or holds steady while noise drops) beyond repeat variance (`max(recall_stdev, 1 case flip)`).
2. **Held-out recall does not regress** (`heldout_totals.recall` improves or stays within repeat variance) — proving the edit generalized rather than overfit to visible cases.
3. **Healthy-case noise stays bounded** on both visible and held-out sets.
4. **Zero failed cells** across all repeats (`status == "completed"`).
