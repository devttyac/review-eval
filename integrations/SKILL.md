---
name: review-eval
description: Run, score, diagnose, and tune AI code/doc/config/plan reviewers with held-out isolation, cross-family judging, and paired comparison.
---

# `review-eval` Skill (Universal Agent Workflow)

Use this skill in Claude Code, Codex, Antigravity, Cursor, or any `AGENTS.md`-compatible coding agent to benchmark and improve AI reviewers without overfitting.

## Non-Negotiable Safety & Scientific Rules

1. **Held-out isolation:** Never open, inspect, summarize, or tune against held-out cases (`"heldout": true` in the manifest). Only inspect visible cases via `diagnose`, and use aggregate `heldout_totals` / `heldout_delta` solely to verify non-regression.
2. **No silent spend:** Before running a live reviewer (`run`) or live judge (`judge`), preview the review count (`cases × repeats`) and spend cap (`--cap`, default 60, hard ceiling 90) and get explicit user confirmation.
3. **Immutable runs:** Never edit, overwrite, or delete finalized `0444` run records in `runs/`. Every new experiment produces a new `run_id`.
4. **No secret leakage:** Never place API keys, tokens, or credentials in case files, diffs, manifests, prompts, or run records.
5. **Cross-family judging:** Use a judge from a different model provider family than the reviewer (only pass `--allow-same-family` if the user explicitly opts in).

---

## Step 0: Environment & Workspace Check (Always Run First)

Always start by running `doctor`:

```sh
python3 -I -B review_eval.py doctor
```

If the user already has a workspace directory, pass `--workspace`:

```sh
python3 -I -B review_eval.py doctor --workspace ./eval-workspace
```

Inspect the output and guide the user step-by-step on any missing prerequisite before proceeding:
- **Python `< 3.12`:** Install Python 3.12+ (zero third-party packages required; 100% stdlib).
- **`git` missing:** Install Git (needed for git-based cases and repository commit scanning).
- **No reviewer CLI (`codex`, `agy`, `claude`) found:** Either install one of those CLIs, use `--tool mock` for offline dry runs, or pass `--tool custom --custom-cmd-json '[...]'` for any custom CLI.
- **Workspace missing:** Run Step 1 (`init`) below.

---

## Step 1: Initialize a Workspace (`init`)

Scaffold `cases/`, `manifests/`, `staging/`, `runs/`, `prompts/<task_type>-v1.md`, a synthetic starter case (`sample-0001`), and a starter manifest:

```sh
python3 -I -B review_eval.py init --target ./eval-workspace --task-type code_review
```

Optional flags:
- `--repo-dir /path/to/repo`: Read-only scan of the last 20 non-merge bug-fix commits (`git log`) to list candidate regression cases.
- `--install-skill {none,claude,codex,cursor,generic}`: Copy this skill file into the target harness folder (refuses symlinks and existing files unless `--force` is passed).
- `--task-type <slug>`: Any lowercase slug matching `^[a-z][a-z0-9_-]{1,63}$` (for example `code_review`, `security_review`, `sql_review`, `doc_review`, `pr_review`).

---

## Step 2: Add & Validate Cases (`add-case` / `validate-case`)

Populate the evaluation set from any of the four supported sources (mix bug cases with healthy control cases to measure both recall and noise):

1. **Local git regression (`git_trace`):**
   ```sh
   python3 -I -B review_eval.py add-case --source git_trace \
     --spec spec.json --cases-dir ./eval-workspace/cases --repo-dir /path/to/repo
   ```
2. **Recorded pull request (`github_pr`, offline):**
   ```sh
   python3 -I -B review_eval.py add-case --source github_pr \
     --spec spec.json --cases-dir ./eval-workspace/cases --diff pr.diff
   ```
3. **Incident retrospective (`retrospective`):**
   ```sh
   python3 -I -B review_eval.py add-case --source retrospective \
     --spec spec.json --cases-dir ./eval-workspace/cases --diff missed.diff
   ```
4. **Synthetic / planted defect (`synthetic`):**
   ```sh
   python3 -I -B review_eval.py add-case --source synthetic \
     --spec spec.json --cases-dir ./eval-workspace/cases --diff planted.diff
   ```

Validate any case file (and its stored diff/snapshot SHA-256):

```sh
python3 -I -B review_eval.py validate-case --cases-root ./eval-workspace/cases ./eval-workspace/cases/sample-0001.json
```

---

## Step 3: Build a Pinned Manifest (`build-manifest`)

Freeze the case set into a versioned manifest with a deterministic held-out split (`25%–40%` for `>= 20` bug cases; `0` for tiny starter sets `< 5` cases):

```sh
python3 -I -B review_eval.py build-manifest \
  --cases-dir ./eval-workspace/cases \
  --set-id code-review-set \
  --version 1 \
  --out ./eval-workspace/manifests/code-review-set-v1.json \
  --heldout-ratio 0.30 \
  --seed 0
```

Whenever cases change, bump `--version` and write a new manifest file — never mutate a manifest in place.

---

## Step 4: Dry-Run Cost Preview & Spend-Cap Gate

Before launching `run`, calculate and confirm with the user:
- Total reviews = `len(manifest.cases) × repeats` (minimum `repeats = 3`).
- Reviewer CLI (`claude`, `agy`, `codex`, `custom`, or `mock` for a zero-cost smoke test).
- Soft cap (`--cap`, default `60`, hard ceiling `90`).
- Judge CLI (must be a different provider family from the reviewer).

Wait for explicit user approval before running paid or live CLI calls.

---

## Step 5: Run Blind Reviews (`run`)

Execute isolated reviews (the runner strips `.git`, agent folders, policy files, and all answer-key data before invoking the reviewer):

```sh
python3 -I -B review_eval.py run \
  --tool codex \
  --model gpt-5 \
  --cases-dir ./eval-workspace/cases \
  --manifest ./eval-workspace/manifests/code-review-set-v1.json \
  --staging-dir ./eval-workspace/staging \
  --instructions-file ./eval-workspace/prompts/code_review-v1.md \
  --repeats 3 \
  --cap 60 \
  --timeout 180
```

---

## Step 6: Score with a Cross-Family Judge (`judge`)

Score the raw staging file into an immutable `0444` run record:

```sh
python3 -I -B review_eval.py judge \
  --staging ./eval-workspace/staging/<run_id>.staging.json \
  --manifest ./eval-workspace/manifests/code-review-set-v1.json \
  --cases-dir ./eval-workspace/cases \
  --runs-dir ./eval-workspace/runs \
  --judge-tool claude \
  --judge-model claude-sonnet-4-5 \
  --timeout 180
```

---

## Step 7: Inspect Split Report (`report`)

Review visible overall, `public_pr`, and `non_public` recall/noise alongside aggregate `heldout_totals`:

```sh
python3 -I -B review_eval.py report ./eval-workspace/runs/<run_id>.json \
  --cases-dir ./eval-workspace/cases \
  --manifest ./eval-workspace/manifests/code-review-set-v1.json
```

---

## Step 8: Diagnose Visible Misses Only (`diagnose`)

Generate a visible-only diagnosis (strictly excludes all held-out cases):

```sh
python3 -I -B review_eval.py diagnose ./eval-workspace/runs/<run_id>.json \
  --cases-dir ./eval-workspace/cases \
  --manifest ./eval-workspace/manifests/code-review-set-v1.json
```

Pass `--json` for machine-readable output.

---

## Step 9: Propose Edits & Offer Next Step

Based strictly on the visible diagnosis:
1. **Prefer deterministic checks first:** If a missed defect class can be caught by a linter, type checker, or static rule, recommend adding that deterministic check instead of bloating the prompt.
2. **Edit prompt rules generally:** Draft a new versioned file (`prompts/<task_type>-v2.md`) with generalizable rubric rules, deduplication guidance, or evidence/severity bars — never mention case IDs, filenames, or specific symptoms from the eval set.
3. **Offer two explicit choices** (waiting for user approval before editing files or running live calls):
   - **(a) Apply improvements only:** Write the approved lint/hook or prompt edits without running a live evaluation yet.
   - **(b) Apply improvements + run a measurement A/B run:** Write the approved edits, preview the Step 4 cost/spend cap, and execute Step 5 (`run`) -> Step 6 (`judge`) -> Step 10 (`compare --axis prompt`) with the exact same manifest, model, tool, repeats, and judge (changing only `--instructions-file`).

---

## Step 10: Compare, Report Gains & Adopt Only If Verified (`compare`)

Run the axis-aware comparator:

```sh
# Prompt tuning comparison (allows instructions_sha256 to differ; enforces model/tool/set/repeats/judge parity)
python3 -I -B review_eval.py compare \
  ./eval-workspace/runs/<run_v1>.json \
  ./eval-workspace/runs/<run_v2>.json \
  --axis prompt
```

Other supported axes:
- `--axis drift` (default): Strict full parity for longitudinal model/tool drift checks.
- `--axis model`: Allows `model_version` / `tool_name` / `tool_version` to differ while keeping `instructions_sha256`, `set_sha256`, `task_type`, `repeats`, and `judge` fixed.

### Mandatory 3-Part Gains & Statistics Report

After any measurement A/B run, always present a 3-part **Gains & Statistics Report**:

1. **Plain-English Gains Summary + `KEEP` / `REVERT` verdict:** Lead with the outcome in everyday language — clear `KEEP` or `REVERT` recommendation, previously missed bugs now caught, percentage clutter/noise reduction, and whether secret held-out accuracy held steady.
2. **Before-vs-After Statistics Table:** Side-by-side baseline vs. tuned table covering:
   - **Visible recall**
   - **Held-out recall (aggregate only)**
   - **Duplicates delta**
   - **Extras delta**
   - **Paired per-case flips**
   - **Runtime / quota cost**
3. **How to Interpret These Stats (Reader's Guide):** Include brief plain-English guidance so any reader can verify the verdict:
   - **Visible vs. held-out recall (overfitting guard):** Visible recall measures gains on cases you inspected; held-out recall is the blind check. If visible rises while held-out drops, the prompt memorized examples instead of generalizing.
   - **Duplicates vs. genuine secondary extras:** Duplicates are repeated reports of the same defect (pure clutter to cut). Extras mix false-positive noise with genuine secondary bugs outside the original answer key (separate real secondary bugs from noise rather than blindly penalizing them).
   - **Repeat consistency (`stdev`):** Standard deviation across `N >= 3` repeats measures reliability; a delta counts as real signal only when paired flips exceed `max(stdev, 1 case flip)`.
   - **`±line_window` proximity artifacts:** Deterministic matching pairs a finding to ground truth within `±line_window` lines of the anchor; a real finding slightly outside that window can look like both a miss and an extra until the cross-family judge resolves it or line anchoring improves.

**Adoption gate (`KEEP` vs. `REVERT`):** Recommend `KEEP` only when:
1. Visible recall improves (or holds steady while noise drops) beyond repeat variance.
2. `heldout_delta` shows no regression in held-out recall or noise.
3. Both runs completed with zero failed cells.

---

## Standalone Program Pack (`src/` and `backfill/`)

Every underlying module remains directly runnable without `review_eval.py`:

| Script | Purpose |
|---|---|
| `python3 -I -B src/review_eval_case.py [--cases-root DIR] CASE.json ...` | Validate case schema, leak rules, secrets, and stored diff/snapshot SHA-256 |
| `python3 -I -B src/review_eval_records.py manifest\|build-manifest\|run\|compare\|report\|diagnose ...` | Manifest creation/validation, run validation, axis-aware compare, split report, visible-only diagnosis |
| `python3 -I -B src/review_eval_runner.py ...` | Isolated blind review runner with leak gate, spend cap, circuit breaker, and 24h staging resume |
| `python3 -I -B src/review_eval_judge.py ...` | Deterministic-first + cross-family enum-only judge finalizing `0444` run records |
| `python3 -I -B backfill/ingest_git_trace.py ...` | Ingest local git bug-fix regression cases |
| `python3 -I -B backfill/ingest_github_pr.py ...` | Ingest offline recorded pull request cases |
| `python3 -I -B backfill/ingest_retrospective.py ...` | Ingest incident retrospective miss cases |
| `python3 -I -B backfill/ingest_synthetic.py ...` | Ingest synthetic planted-defect cases |
