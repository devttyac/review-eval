<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/hero-light.svg">
  <img alt="Four-stage review-eval workflow: 1. Blind Defect Tests without leaking answers, 2. Any CLI or Model benchmarked on identical cases, 3. Recall vs. Noise across repeated runs, and 4. Proven Improvements before adopting prompt or model changes" src="assets/hero-light.svg" width="840">
</picture>

# review-eval

**A blind, repeatable test harness that proves whether AI code and document reviewers catch real defects before you trust a new prompt, model, or CLI tool.**

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Python 3.12 Stdlib](https://img.shields.io/badge/python-3.12%20stdlib-3776AB.svg)](.github/workflows/ci.yml)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-zero-brightgreen.svg)](#quick-start)
[![Security Policy](https://img.shields.io/badge/security-defense--in--depth-informational.svg)](SECURITY.md)

[Demo](#above-the-fold-demo) · [Quick Start](#quick-start) · [Architecture](#architecture) · [Workflow](#closed-loop-diagnose-tune-and-compare) · [Contributing](#contributing)

</div>

---

## Above-the-Fold Demo

![Terminal recording of review-eval validating cases/sample-0001.json and running the offline unit test suite](assets/demo.gif)

*Reproducible via [Charmbracelet VHS](https://github.com/charmbracelet/vhs): `vhs assets/demo.tape` (script in [`assets/demo.tape`](assets/demo.tape)).*

> Caption: Validating the bundled sample case and running the 116-test offline suite with zero third-party dependencies.

---

## Why review-eval?

Teams routinely upgrade reviewer prompts, models, or CLI agents without measuring whether real bug detection improved or false alarms spiked. `review-eval` removes guesswork by running any reviewer CLI against frozen, answer-keyed cases in an isolated read-only workspace, pairing deterministic matching with cross-family judging and held-out sets to prove gains across any review domain.

---

## Key Features

| Feature | What It Does | Why It Matters |
|---|---|---|
| **Any CLI, Any Model** | Ships calibrated adapters for `agy` (`1.5.31`) and `codex-cli` (`0.177.4`), a `CustomCLIAdapter` (`--tool custom`) for any local or API CLI, plus mock and manual modes. | Benchmarks and compares prompts or models across vendors without locking you into one harness. |
| **Any Reviewer Type** | Evaluates any user-defined `task_type` slug (`^[a-z][a-z0-9_-]{1,63}$`, e.g. `code_review`, `security_review`, `sql_review`, `doc_review`, `pr_review`) over `diff`, `config`, `document`, or `plan` artifacts. | Adapts to any team's code, SQL, security, or document review rubrics in one schema (`1.0`). |
| **Blind, Isolated Execution** | Exports read-only (`0444`/`0555`) workspaces, strips repo metadata and agent instructions, and runs pre-run leak gates before invoking any subprocess. | Prevents reviewers from reading answer keys, git history, or hidden hints. |
| **Deterministic-First, Cross-Family Judging** | Matches findings by path, line window, or section overlap first, then routes remaining findings to an enum-only (`matched` / `not_matched`) cross-family judge. | Cuts judging cost and blocks self-grading bias from the same model family. |
| **Closed-Loop Tuning & Held-Out Guardrails** | Splits manifests into visible and 25%–40% held-out cases, writes immutable `0444` run records, and compares paired repeats (`N >= 3`). | Lets you diagnose visible misses and tune prompts without overfitting to the test set. |
| **Zero-Dependency Security** | Runs on pure Python 3.12 (`python3 -I -B`) with `shell=False`, scrubbed environment allowlists, nonce spotlighting, spend caps, and circuit breakers. | Minimizes supply-chain risk and contains prompt injection from untrusted diffs or documents. |

---

## Quick Start

Requires Python 3.12 with no external packages. Verify the harness in three steps:

```bash
# 1. Validate the bundled sample case and diff hash
python3 -I -B src/review_eval_case.py --cases-root cases cases/sample-0001.json

# 2. Run the full offline unit test suite
python3 -I -B -m unittest discover -s tests -p "test_*.py" -v

# 3. Execute a 3-repeat offline mock benchmark
python3 -I -B src/review_eval_runner.py --tool mock --cases-dir cases --staging-dir staging --case cases/sample-0001.json --repeats 3
```

Expected output from steps 1 and 2:

```text
OK cases/sample-0001.json
Ran 116 tests in 1.1s — OK
```

Step 3 writes a resumable staging record under `staging/` ready for `src/review_eval_judge.py`. To plug in your own reviewer CLI immediately, switch `--tool mock` to `--tool custom --custom-cmd-json '["my-reviewer-cli", "--json"]'`.

---

## Architecture

```mermaid
graph LR
  accDescr: Closed-loop review-eval architecture from Cases and Manifest through Isolated Runner for any CLI, Cross-Family Judge, immutable 0444 Run plus Report and Compare, and Diagnose and Tune feeding versioned instructions back into the runner.
  Cases["Cases + Manifest"] -->|"reviewer_view (0444/0555)"| Runner["Isolated Runner (any CLI)"]
  Runner -->|"staging.json (N>=3)"| Judge["Cross-Family Judge"]
  Judge -->|"matched / not_matched"| Records["0444 Run + Report/Compare"]
  Records -->|"visible misses only"| Tune["Diagnose & Tune"]
  Tune -->|"versioned prompt / model"| Runner
```

*Closed-loop evaluation pipeline: blind read-only execution feeds cross-family judging and immutable `0444` run records, while `Diagnose & Tune` inspects visible misses only and re-tests against held-out cases.*

1. **Case & Manifest Validation (`src/review_eval_case.py`, `src/review_eval_records.py`):** Splits each case into `reviewer_visible` artifacts and a hidden `answer_key`, enforces JSON schemas (`src/*.schema.json`), scans for secrets, and locks `set_sha256` with 25%–40% held-out cases once a set reaches 20 bugs.
2. **Isolated Blind Execution (`src/review_eval_runner.py`, `src/review_eval_adapters.py`):** Exports a symlink-free `0444`/`0555` workspace, strips `.git` and agent configs, runs a pre-run leak gate, and invokes any CLI (`shell=False`, scrubbed env, bounded `--timeout`) across `>= 3` repeats under circuit-breaker and spend caps.
3. **Deterministic-First & Cross-Family Judging (`src/review_eval_judge.py`):** Resolves clear matches deterministically (`±line_window` or section overlap), sends ambiguous findings to a cross-family enum-only judge with nonce spotlighting, deduplicates findings, and writes immutable `0444` runs to `runs/<run_id>.json`.
4. **Report, Diagnose, Tune & Compare (`src/review_eval_records.py`):** Separates `public_pr` from `non_public` cases to expose training-data contamination, and compares paired runs so only verified gains ship.

### Any Reviewer Type

Define any `task_type` slug matching `^[a-z][a-z0-9_-]{1,63}$` (2–64 chars) over any `artifact_kind` (`diff`, `config`, `document`, or `plan`):

| Example `task_type` | Typical Artifacts | Primary Use |
|---|---|---|
| `code_review` | `diff`, `config` | Logic bugs, regressions, unsafe config changes |
| `security_review` | `diff`, `config`, `document`, `plan` | Injection, auth bypass, secret exposure, control gaps |
| `sql_review` | `diff`, `document` | Unbounded scans, missing transactions, unsafe SQL |
| `doc_review` | `document`, `plan` | Unverified claims, broken links, missing rollback steps |
| `pr_review` | `diff`, `config` | PR regression checks and blocking-vs-nit calibration |
| `<custom_slug>` | `diff`, `config`, `document`, `plan` | Any domain-specific reviewer rubric |

<details>
<summary>CLI reference, CustomCLIAdapter flags, and backfill scripts</summary>

#### 1. Validate cases (`src/review_eval_case.py`)
```bash
python3 -I -B src/review_eval_case.py [--cases-root DIR] CASE.json [...]
```
Exit codes: `0` valid, `1` schema/integrity error, `2` usage or I/O error.

#### 2. Run blind benchmark (`src/review_eval_runner.py`)
| Flag | Default | Purpose |
|---|---|---|
| `--tool {claude,agy,codex,custom,mock}` | required | Reviewer CLI adapter (`custom` uses `CustomCLIAdapter`) |
| `--cases-dir DIR`, `--staging-dir DIR` | required | Case library and atomic resumable staging directory (`<= 24h`) |
| `--manifest FILE` or `--case FILE ...` | required | Locked manifest or ad-hoc case list |
| `--custom-cmd-json JSON` / `--custom-arg ARG` | none | Command template for `--tool custom`; pass prompt via stdin or standalone `{PROMPT}` token |
| `--model VERSION`, `--instructions-file FILE` | none | Model identifier and versioned reviewer prompt file |
| `--repeats N` | `3` | Repeats per case (`3..20`) |
| `--timeout SEC` | `120` | Per-invocation subprocess timeout (`10..1800`) |
| `--auth-mode {api_key,keyproxy,subscription,local}` | `local` | Environment allowlist profile (`api_key` enables provider keys) |
| `--cap N` | `60` | Soft spend cap in calls (hard ceiling `90`) |
| `--run-mode {manual,scheduled}`, `--resume FILE`, `--source-repo DIR`, `--runs-dir DIR` | `manual` | Execution mode, staging resume, git source repo, and runs directory |

#### 3. Judge staging results (`src/review_eval_judge.py`)
| Flag | Default | Purpose |
|---|---|---|
| `--staging FILE`, `--manifest FILE`, `--cases-dir DIR`, `--runs-dir DIR` | required | Staging input, locked manifest, cases, and immutable `0444` output dir |
| `--judge-tool {claude,agy,codex,custom,manual,mock}` | required | Judge adapter (`custom` uses `CustomCLIJudgeAdapter`; `manual` requires `--judge-verdicts FILE`) |
| `--custom-cmd-json JSON` / `--custom-arg ARG` | none | Command template for `--judge-tool custom` |
| `--judge-model VERSION`, `--judge-family FAMILY` | none | Judge model version and provider family for cross-family enforcement |
| `--allow-same-family` | off | Explicit opt-in to bypass cross-family requirement |
| `--line-window N` | `5` | Deterministic line-overlap tolerance (`±N` lines) |
| `--timeout SEC` | `120` | Per-call judge timeout (`10..1800`) |
| `--judge-instructions-file FILE` | none | Custom judge prompt template |

#### 4. Records, reports, and comparison (`src/review_eval_records.py`)
```bash
python3 -I -B src/review_eval_records.py manifest FILE [--cases-dir DIR]
python3 -I -B src/review_eval_records.py run FILE [--manifest FILE --cases-dir DIR]
python3 -I -B src/review_eval_records.py report RUN.json --cases-dir DIR [--manifest FILE]
python3 -I -B src/review_eval_records.py compare RUN_A.json RUN_B.json
```

#### 5. Backfill ingestion (`backfill/`)
All four scripts (`ingest_github_pr.py`, `ingest_synthetic.py`, `ingest_retrospective.py`, `ingest_git_trace.py`) share a non-destructive `--spec` / `--cases-dir` interface:
```bash
python3 -I -B backfill/ingest_github_pr.py --spec SPEC.json --cases-dir cases [--diff FILE] [--dry-run] [--overwrite]
```
Script-specific source flags: `--diff FILE` on `ingest_github_pr.py` and `ingest_synthetic.py`, `--artifact FILE` on `ingest_retrospective.py`, and `--repo-dir DIR` on `ingest_git_trace.py`.

</details>

<details>
<summary>Adapter calibration status and environment allowlists</summary>

- **Calibrated live adapters:** `AgyAdapter` / `AgyJudgeAdapter` (`agy 1.5.31`) and `CodexAdapter` / `CodexJudgeAdapter` (`codex-cli 0.177.4`).
- **Universal custom adapters:** `CustomCLIAdapter` / `CustomCLIJudgeAdapter` execute any non-shell CLI binary via `shell=False`, rejecting shell wrappers (`sh`, `bash`, `zsh`, `cmd`, `pwsh`, `sudo`, `env`, `xargs`, `eval`, `exec`), inline eval flags (`-c`, `-e`, `--eval`, `-r`), NUL/newlines, and >64 arguments.
- **Mock-tested / offline adapters:** `ClaudeAdapter` / `ClaudeJudgeAdapter` fail closed on live subprocess calls unless `allow_uncalibrated=True`; `ManualJudgeAdapter` and `MockAdapter` / `MockJudgeAdapter` operate fully offline.
- **Scrubbed environment allowlist (`src/review_eval_adapters.py`):** Passes only `PATH, LANG, LC_ALL, LC_CTYPE, TERM, TMPDIR, TMP, TEMP` plus tool config vars (`HOME, XDG_CONFIG_HOME, XDG_CACHE_HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`). Provider keys (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `MISTRAL_API_KEY`, `DEEPSEEK_API_KEY`, `COHERE_API_KEY`, `XAI_API_KEY`) pass **only** when `--auth-mode api_key` is set.

</details>

---

## Closed-Loop Diagnose, Tune, and Compare

Without a repeatable eval loop, teams tweak AI reviewer prompts by gut feel—fixing one missed bug often breaks recall elsewhere or floods PRs with false alarms. Turning every slipped production bug into a permanent regression case lets you prove each prompt edit or model upgrade against real past misses, clean controls, and held-out guardrails before rollout, compounding review quality over time instead of oscillating.

`review-eval` runs this loop in four stages (full guide in [docs/diagnose-and-tune.md](docs/diagnose-and-tune.md)):

1. **Baseline:** Lock an immutable `0444` baseline over real past misses and clean cases (`N >= 3` repeats).
2. **Diagnose:** Inspect visible misses, duplicate splits, and noise clusters **only**—leaving held-out cases untouched to prevent overfitting.
3. **Tune:** Route each gap to the right lever: a deterministic linter or hook for syntax traps, or a targeted prompt/rule edit in your reviewer instructions.
4. **Verify:** Re-run on the same model and promote only if visible recall/noise improves and `heldout_totals` does not regress.

> **In practice:** On day 1, a team freezes 20 past PR bugs and 10 clean diffs, locks a baseline, and trims two noisy prompt rules triggering false alarms. Months later, when a race condition slips into production, they add that diff as a permanent case, tune the rubric (or add a linter check), and ship only after it passes with zero regression on held-out totals.

```bash
# 1. Run baseline with any CLI adapter (example: custom CLI)
python3 -I -B src/review_eval_runner.py --tool custom --custom-cmd-json '["my-reviewer-cli", "--json"]' --model deepseek-r1 --cases-dir cases --staging-dir staging --manifest manifests/code-review-v1.json --instructions-file prompts/code-review-v1.md --timeout 180

# 2. Score with a cross-family judge
python3 -I -B src/review_eval_judge.py --staging staging/<run_id>.staging.json --manifest manifests/code-review-v1.json --cases-dir cases --runs-dir runs --judge-tool custom --custom-cmd-json '["my-judge-cli", "--json"]' --judge-model mistral-large --timeout 180

# 3. Diagnose visible misses (splits public_pr vs non_public)
python3 -I -B src/review_eval_records.py report runs/<run_id>.json --cases-dir cases --manifest manifests/code-review-v1.json

# 4. Tune prompts/code-review-v2.md, re-run & judge, then inspect visible + heldout_totals delta
python3 -I -B src/review_eval_records.py report runs/<run_v2>.json --cases-dir cases --manifest manifests/code-review-v1.json

# Optional: paired drift/regression check across two identical-configuration runs
python3 -I -B src/review_eval_records.py compare runs/<run_a>.json runs/<run_b>.json
```

**Promotion & comparison gates:**
- **Prompt/model tuning (`report`):** Promote a tuned prompt (`prompts/code-review-v2.md`) or new model only when visible recall improves without a false-alarm spike and aggregate `heldout_totals` does not regress.
- **Identical-configuration regression check (`compare`):** Enforces `N >= 3` repeats, zero failed cells, and identical identity metadata (`model_version`, `tool_name`, `tool_version`, `instructions_sha256`, `set_sha256`, `task_type`, `judge`), marks manifests with fewer than 20 bug cases as `insufficient power`, and evaluates paired visible case flips against `max(repeat_spread, 1 case flip)`.

---

## FAQ

<details>
<summary>How does review-eval prevent prompt overfitting?</summary>

Once a manifest contains at least 20 bug cases, `src/review_eval_records.py` requires 25%–40% of them to be marked held-out. Run records publish only aggregate `heldout_totals`—never per-case IDs or findings—so you diagnose failures strictly on visible cases while checking held-out totals for regressions.

</details>

<details>
<summary>How do I wrap a local model or custom API script?</summary>

Pass `--tool custom` with `--custom-cmd-json '["my-cli", "--flag"]'` or repeatable `--custom-arg`. `CustomCLIAdapter` sends the prompt over stdin by default, or substitutes a standalone `{PROMPT}` argument (with Linux 128 KB `MAX_ARG_STRLEN` preflight). See [docs/diagnose-and-tune.md](docs/diagnose-and-tune.md) for examples.

</details>

<details>
<summary>Where are the schemas, design conditions, and security invariants documented?</summary>

See [docs/README.md](docs/README.md) for the schema reference, [docs/design-conditions.md](docs/design-conditions.md) for architectural guardrails, and [SECURITY.md](SECURITY.md) for the six defense-in-depth invariants and vulnerability reporting process.

</details>

---

## Contributing

1. Fork the repository and create a feature branch (`git checkout -b feat/your-change`).
2. Validate the sample case and run the full test suite:
   `python3 -I -B src/review_eval_case.py --cases-root cases cases/sample-0001.json && python3 -I -B -m unittest discover -s tests -p "test_*.py" -v`
3. Open a pull request describing the change, rationale, and observed test output.

## License

Released under the [MIT License](LICENSE).
