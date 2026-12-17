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

[Demo](#above-the-fold-demo) · [Quick Start](#quick-start) · [Agent Skill](#drop-in-agent-skill) · [Walkthrough](#5-step-end-to-end-walkthrough) · [Architecture](#architecture) · [Contributing](#contributing)

</div>

---

## Above-the-Fold Demo

![Terminal recording of review-eval validating cases/sample-0001.json and running the offline unit test suite](assets/demo.gif)

*Reproducible via [Charmbracelet VHS](https://github.com/charmbracelet/vhs): `vhs assets/demo.tape` (script in [`assets/demo.tape`](assets/demo.tape)).*

> Caption: Validating the bundled sample case and running the offline unit test suite with zero third-party dependencies.

---

## Why review-eval?

Teams routinely upgrade reviewer prompts, models, or CLI agents without measuring whether real bug detection improved or false alarms spiked. `review-eval` removes guesswork by running any reviewer CLI against frozen, answer-keyed cases in an isolated read-only workspace, pairing deterministic matching with cross-family judging and held-out sets to prove gains across any review domain.

---

## Key Features

| Feature | What It Does | Why It Matters |
|---|---|---|
| **Turnkey CLI + Program Pack** | Single `review_eval.py` entrypoint (`doctor`, `init`, `add-case`, `build-manifest`, `run`, `judge`, `report`, `diagnose`, `compare`) over standalone `src/` and `backfill/` scripts. | Start in 60 seconds while keeping every stage scriptable in CI. |
| **Drop-In Agent Skill** | Ships [`integrations/SKILL.md`](integrations/SKILL.md) for Claude Code, Codex, Antigravity, Cursor, and `AGENTS.md` agents. | Lets your agent verify setup, flag missing dependencies, and run the eval loop safely. |
| **Any CLI, Any Model** | Calibrated adapters for `agy` (`1.5.31`) and `codex-cli` (`0.177.4`), `CustomCLIAdapter` (`--tool custom`) for any CLI, plus mock and manual modes. | Benchmarks prompts or models across vendors with no harness lock-in. |
| **Any Reviewer Type** | Evaluates any `task_type` slug (`^[a-z][a-z0-9_-]{1,63}$`, e.g. `code_review`, `security_review`, `sql_review`, `doc_review`) over `diff`, `config`, `document`, or `plan` artifacts. | Fits any code, SQL, security, or document review rubric in one schema (`1.0`). |
| **Blind, Isolated Execution** | Exports read-only (`0444`/`0555`) workspaces, strips `.git` and agent configs, and runs pre-run leak gates. | Blocks reviewers from reading answer keys, git history, or hidden hints. |
| **Deterministic-First, Cross-Family Judging** | Matches by path, line window, or section overlap first; routes ambiguous findings to an enum-only (`matched`/`not_matched`) cross-family judge. | Cuts judging cost and eliminates same-family self-grading bias. |
| **Held-Out Isolation & Axis Compare** | Enforces 25%–40% held-out splits, restricts `diagnose` to visible cases, writes `0444` runs, and compares via `--axis prompt`, `model`, or `drift`. | Diagnose visible misses and tune prompts without overfitting. |
| **Zero-Dependency Security** | Pure Python 3.12+ (`python3 -I -B`) with `shell=False`, scrubbed env allowlists, symlink/path guards, nonce spotlighting, and spend caps. | Minimizes supply-chain risk and contains prompt injection. |

---

## Quick Start

Requires Python 3.12+ with zero third-party packages. Go from clone to your first isolated run in three commands:

```bash
# 1. Clone the repository
git clone https://github.com/devttyac/review-eval.git && cd review-eval

# 2. Check prerequisites and scaffold an eval workspace (scans ../my-app for candidate bug-fix commits)
python3 -I -B review_eval.py doctor && \
  python3 -I -B review_eval.py init --target ../my-app-eval --repo-dir ../my-app

# 3. Run a 3-repeat blind benchmark (offline mock shown; swap --tool mock for codex, agy, or custom)
python3 -I -B review_eval.py run \
  --tool mock \
  --cases-dir ../my-app-eval/cases \
  --manifest ../my-app-eval/manifests/code-review-starter-v1.json \
  --staging-dir ../my-app-eval/staging \
  --repeats 3
```

Expected output from `doctor`:

```text
review-eval doctor: OK
  Python: OK (3.12+, requires >=3.12)
  git:    OK (git version ...)
  Reviewer CLIs:
    - codex: OK (codex-cli 0.177.4)
    - agy: OK (1.5.31+)
    - claude: not found
```

Step 2 creates `cases/`, `manifests/`, `staging/`, `runs/`, `prompts/code_review-v1.md`, a synthetic starter case (`sample-0001.json`), and a starter manifest. Step 3 writes a resumable staging record under `../my-app-eval/staging/` ready for `review_eval.py judge`. To benchmark your own reviewer CLI immediately, replace `--tool mock` with `--tool custom --custom-cmd-json '["my-reviewer-cli", "--json"]'`.

---

## Drop-In Agent Skill

Let your coding agent run the full eval loop. [`integrations/SKILL.md`](integrations/SKILL.md) instructs the agent to run `review_eval.py doctor` first, guide missing prerequisites, confirm spend caps before live calls, enforce held-out isolation, and gate prompt promotions.

Install during `init` with `--install-skill <target>` (or copy [`integrations/SKILL.md`](integrations/SKILL.md) directly):

```bash
python3 -I -B review_eval.py init --target ../my-app-eval --install-skill claude
```

| Agent / Harness | `--install-skill` | Installed Path (inside `--target`) |
|---|---|---|
| **Claude Code / Antigravity** | `claude` | `.claude/skills/review-eval/SKILL.md` |
| **Codex CLI** | `codex` | `.codex/skills/review-eval/SKILL.md` |
| **Cursor** | `cursor` | `.cursor/skills/review-eval/SKILL.md` |
| **Other (`AGENTS.md`)** | `generic` | `REVIEW_EVAL_SKILL.md` |

Then prompt your agent: *"Run the `review-eval` skill on `../my-app-eval`."*

---

## 5-Step End-to-End Walkthrough

Without a repeatable eval loop, teams tweak AI reviewer prompts by gut feel—fixing one missed bug often breaks recall elsewhere or floods PRs with false alarms. Turning every slipped production bug into a permanent regression case lets you test each prompt edit, linter rule, or model upgrade against real past misses, healthy controls, and held-out guardrails before rollout, compounding review quality over time instead of oscillating.

Full methodology in [docs/diagnose-and-tune.md](docs/diagnose-and-tune.md):

```bash
# Step 1: Initialize a workspace and ingest real regression cases + healthy controls
python3 -I -B review_eval.py init --target ../my-app-eval --repo-dir ../my-app --task-type code_review
python3 -I -B review_eval.py add-case --source git_trace --spec spec.json --cases-dir ../my-app-eval/cases --repo-dir ../my-app

# Step 2: Freeze a versioned manifest with a deterministic 30% held-out split
python3 -I -B review_eval.py build-manifest \
  --cases-dir ../my-app-eval/cases \
  --set-id my-app-code-review \
  --version 1 \
  --out ../my-app-eval/manifests/my-app-code-review-v1.json \
  --heldout-ratio 0.30 \
  --seed 0

# Step 3: Run blind isolated reviews across 3+ repeats
python3 -I -B review_eval.py run \
  --tool codex --model gpt-5 \
  --cases-dir ../my-app-eval/cases \
  --manifest ../my-app-eval/manifests/my-app-code-review-v1.json \
  --staging-dir ../my-app-eval/staging \
  --instructions-file ../my-app-eval/prompts/code_review-v1.md \
  --repeats 3 --cap 60 --timeout 180

# Step 4: Score with a cross-family judge and inspect split recall/noise
python3 -I -B review_eval.py judge \
  --staging ../my-app-eval/staging/<run_v1>.staging.json \
  --manifest ../my-app-eval/manifests/my-app-code-review-v1.json \
  --cases-dir ../my-app-eval/cases \
  --runs-dir ../my-app-eval/runs \
  --judge-tool custom --custom-cmd-json '["my-judge-cli", "--json"]' \
  --judge-model mistral-large --timeout 180

python3 -I -B review_eval.py report ../my-app-eval/runs/<run_v1>.json \
  --cases-dir ../my-app-eval/cases \
  --manifest ../my-app-eval/manifests/my-app-code-review-v1.json

# Step 5: Diagnose visible misses only, tune linter or prompts/code_review-v2.md, re-run, and compare
python3 -I -B review_eval.py diagnose ../my-app-eval/runs/<run_v1>.json \
  --cases-dir ../my-app-eval/cases \
  --manifest ../my-app-eval/manifests/my-app-code-review-v1.json

# After editing prompts/code_review-v2.md and running + judging <run_v2>:
python3 -I -B review_eval.py compare \
  ../my-app-eval/runs/<run_v1>.json \
  ../my-app-eval/runs/<run_v2>.json \
  --axis prompt
```

Example `diagnose` output (held-out case IDs, paths, and findings are never exposed):

```markdown
# Run Diagnosis: `run-2026-04-12-v1`

- **Set:** `my-app-code-review` (`code_review`, 3 repeats, 14 visible cases)
- **Visible totals:** recall `0.714` (stdev `0.041`), noise `0.190` (stdev `0.025`)
- **Held-out aggregate (isolated — never inspected per case):** 6 cases, recall `0.667`, noise `0.167`

## 1. Missed Visible Defects

- **case-0007** (def-1, `high`, `always_missed`, caught 0/3): `auth/session.py:42` — Missing constant-time token comparison

## 2. Duplicate Clusters (by Case)

None.

## 3. Extra Findings (by Case)

- **case-0012** (healthy control, 2 extra finding(s)):
  - repeat 1 `api/health.py:18`: Style nit on log message wording

## 4. Next-Step Checklist

- [ ] Prefer deterministic checks (linter/typecheck/static rule) before adding prompt text.
- [ ] Draft a new versioned prompt file (e.g. `prompts/code_review-v2.md`) and re-run with identical manifest, model, repeats, and judge.
- [ ] Run `compare --axis prompt` and promote only if visible metrics improve and `heldout_delta` does not regress.
```

**Controlled comparison axes (`compare --axis`):**
- `--axis prompt`: Allows `instructions_sha256` to differ while enforcing parity on `model_version`, `tool_name`, `tool_version`, `set_sha256`, `task_type`, `repeats`, and `judge`.
- `--axis model`: Allows `model_version`, `tool_name`, and `tool_version` to differ while holding `instructions_sha256`, `set_sha256`, `task_type`, `repeats`, and `judge` fixed.
- `--axis drift` (default): Enforces full identity parity for longitudinal regression checks on the same prompt and model.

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

1. **Cases & Manifests (`src/review_eval_case.py`, `src/review_eval_records.py`):** Separates `reviewer_visible` artifacts from hidden `answer_key` data, validates schemas (`src/*.schema.json`), scans for secrets, and locks `set_sha256` with 25%–40% held-out cases (`>= 20` bugs).
2. **Blind Runner (`src/review_eval_runner.py`, `src/review_eval_adapters.py`):** Exports a symlink-free `0444`/`0555` workspace, strips `.git` and agent configs, runs a pre-run leak gate, and invokes any CLI (`shell=False`, scrubbed env, bounded `--timeout`) across `>= 3` repeats under spend caps.
3. **Cross-Family Judge (`src/review_eval_judge.py`):** Matches deterministically first (`±line_window` or section overlap), sends ambiguous findings to a cross-family enum-only judge with nonce spotlighting, and writes immutable `0444` runs to `runs/<run_id>.json`.
4. **Report, Diagnose & Compare (`src/review_eval_records.py`):** Splits `public_pr` vs `non_public` cases, restricts `diagnose` to visible cases only, and runs axis-aware paired comparisons with aggregate-only `heldout_delta`.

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
<summary>Standalone Program Pack (src/ and backfill/) for custom pipelines and CI</summary>

Every underlying script remains directly runnable without `review_eval.py`:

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

#### 4. Records, manifests, diagnosis, reports, and comparison (`src/review_eval_records.py`)
```bash
python3 -I -B src/review_eval_records.py manifest FILE [--cases-dir DIR]
python3 -I -B src/review_eval_records.py build-manifest --cases-dir DIR --set-id ID --version N --out FILE [--heldout-ratio 0.30] [--seed 0]
python3 -I -B src/review_eval_records.py run FILE [--manifest FILE --cases-dir DIR]
python3 -I -B src/review_eval_records.py report RUN.json --cases-dir DIR [--manifest FILE]
python3 -I -B src/review_eval_records.py diagnose RUN.json --cases-dir DIR [--manifest FILE] [--json]
python3 -I -B src/review_eval_records.py compare RUN_A.json RUN_B.json [--axis {drift,prompt,model}]
```

#### 5. Backfill ingestion (`backfill/`)
All four scripts (`ingest_github_pr.py`, `ingest_synthetic.py`, `ingest_retrospective.py`, `ingest_git_trace.py`) share a non-destructive `--spec` / `--cases-dir` interface:
```bash
python3 -I -B backfill/ingest_github_pr.py --spec SPEC.json --cases-dir cases [--diff FILE] [--dry-run] [--overwrite]
python3 -I -B backfill/ingest_synthetic.py --spec SPEC.json --cases-dir cases [--diff FILE] [--dry-run] [--overwrite]
python3 -I -B backfill/ingest_retrospective.py --spec SPEC.json --cases-dir cases [--artifact FILE] [--dry-run] [--overwrite]
python3 -I -B backfill/ingest_git_trace.py --spec SPEC.json --cases-dir cases --repo-dir DIR [--dry-run] [--overwrite]
```

</details>

<details>
<summary>Adapter calibration status and environment allowlists</summary>

- **Calibrated live adapters:** `AgyAdapter` / `AgyJudgeAdapter` (`agy 1.5.31`) and `CodexAdapter` / `CodexJudgeAdapter` (`codex-cli 0.177.4`).
- **Universal custom adapters:** `CustomCLIAdapter` / `CustomCLIJudgeAdapter` execute any non-shell CLI binary via `shell=False`, rejecting shell wrappers (`sh`, `bash`, `zsh`, `cmd`, `pwsh`, `sudo`, `env`, `xargs`, `eval`, `exec`), inline eval flags (`-c`, `-e`, `--eval`, `-r`), NUL/newlines, and >64 arguments.
- **Mock-tested / offline adapters:** `ClaudeAdapter` / `ClaudeJudgeAdapter` fail closed on live subprocess calls unless `allow_uncalibrated=True`; `ManualJudgeAdapter` and `MockAdapter` / `MockJudgeAdapter` operate fully offline.
- **Scrubbed environment allowlist (`src/review_eval_adapters.py`):** Passes only `PATH, LANG, LC_ALL, LC_CTYPE, TERM, TMPDIR, TMP, TEMP` plus tool config vars (`HOME, XDG_CONFIG_HOME, XDG_CACHE_HOME`, `CLAUDE_CONFIG_DIR`, `CODEX_HOME`). Provider keys (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`, `MISTRAL_API_KEY`, `DEEPSEEK_API_KEY`, `COHERE_API_KEY`, `XAI_API_KEY`) pass **only** when `--auth-mode api_key` is set.

</details>

---

## FAQ

<details>
<summary>How does review-eval prevent prompt overfitting?</summary>

Once a manifest contains at least 20 bug cases, `build-manifest` and `src/review_eval_records.py` require 25%–40% of them to be marked held-out. Run records publish only aggregate `heldout_totals`, `diagnose` strips all held-out cases with a post-serialization canary check, and `compare` reports aggregate-only `heldout_delta` so you diagnose failures strictly on visible cases while checking held-out totals for regressions.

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
2. Validate the sample case and run the full offline test suite (129 tests):
   `python3 -I -B review_eval.py validate-case --cases-root cases cases/sample-0001.json && python3 -I -B -m unittest discover -s tests -p "test_*.py" -v`
3. Open a pull request describing the change, rationale, and observed test output.

## License

Released under the [MIT License](LICENSE).
