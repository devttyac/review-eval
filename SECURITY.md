# Security Policy

## Security Model

`review-eval` executes LLM-based reviewer and judge CLIs over untrusted diffs, documents, and repository snapshots. The codebase is pure Python 3.12 standard library (`python3 -I -B`) and enforces the following defense-in-depth invariants:

1. **No shell execution or inline eval (`shell=False`):**
   - Every subprocess adapter (`claude`, `agy`, `codex`, `custom`) invokes executables via `subprocess.run(..., shell=False)`.
   - `CustomCLIAdapter` and `CustomCLIJudgeAdapter` explicitly reject shell wrappers (`sh`, `bash`, `zsh`, `cmd`, `pwsh`, `sudo`, `env`, `xargs`, `eval`, `exec`), inline interpreter eval flags (`python -c`, `node -e`, `ruby -e`, `perl -e`), NUL/newline bytes, and malformed `{PROMPT}` tokens.
2. **Scrubbed environment allowlist:**
   - Child processes receive only a minimal `BASE_ENV_ALLOWLIST` plus tool-specific variables.
   - Provider API keys are stripped unless `--auth-mode api_key` is explicitly selected.
3. **Workspace & leak isolation:**
   - Exported workspaces are read-only (`0444`/`0555`), reject symlink escapes, and case-insensitively strip `.git`, `.claude`, `.codex`, `.agents`, `.gemini`, `.mcp.json`, `Retrospectives`, `review-eval`, and policy/instruction files (`CLAUDE.md`, `AGENTS.md`, `GEMINI.md`, and `.local`/`.override` variants).
   - A pre-run leak gate aborts execution if any answer-key needle, fix SHA, or provenance marker appears in the exported tree or reviewer projection.
4. **Prompt-injection hardening:**
   - Untrusted case metadata, artifacts, and reviewer findings are stripped of Unicode `Cf` / Tag-block / control characters and wrapped in nonce-tagged spotlight delimiters (`<untrusted_artifact nonce="...">`, `<untrusted_reviewer_finding nonce="...">`).
   - Judge outputs are parsed strictly as enum-only verdicts (`matched` or `not_matched`), failing closed on free text or malformed JSON.
5. **Bounded execution & immutability:**
   - CLI timeouts are bounded (`10..1800` seconds), Linux single-argument prompts are preflight-checked against the 128 KB `MAX_ARG_STRLEN` limit, spend caps and circuit breakers halt runaway runs, and finalized run records are written atomically with `0444` read-only permissions (refusing symlinks and overwrites).
6. **Secret scanning:**
   - Case files, manifests, run records, and ingested diffs are scanned for common API key, token, password, and private-key patterns and rejected on match.

## Supported Versions

Security fixes are applied to the latest `main` branch release.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report vulnerabilities privately via GitHub Security Advisories ("Report a vulnerability" under the repository's **Security** tab) with:

- A clear description of the issue and affected component (`src/`, `backfill/`, or CLI adapter).
- Minimal reproduction steps or a failing `unittest` case.
- Expected vs. actual security behavior.

We aim to acknowledge reports within 72 hours and provide a fix or mitigation plan promptly.
