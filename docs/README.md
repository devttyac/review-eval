# review-eval — Format, Runner, Judge, and Backfill Reference (schema 1.0)

A case is one artifact given to a reviewer — a code change, a document, a plan or a config — plus a hidden answer key that says which defects a good review should find. A healthy case has an empty answer key and measures noise. The format supports any user-defined reviewer type (`task_type` slug; see "Any Reviewer Type"). It works the same for every reviewer CLI (`claude`, `agy`, `codex`, `custom`, or `mock`); nothing in it depends on a vendor.

## Files

| File | Role |
|---|---|
| `src/case.schema.json` | Structural contract (JSON Schema 2020-12). Single source of truth for fields, types and formats. |
| `src/review_eval_case.py` | Standard-library validator, cross-field rules and the reviewer projection. Runs under `python3 -I -B`. |
| `tests/test_case_format.py` | Valid cases, every invalid shape, projection safety and CLI exit codes. |
| `src/manifest.schema.json`, `src/run.schema.json` | Case-set manifest and run-record formats. |
| `src/review_eval_records.py` | Manifest and run-record checks, score recomputation, write-once storage and the compare rule. |
| `src/review_eval_adapters.py` | Scrubbed-env subprocess adapters (`claude`, `agy`, `codex`, `custom`, plus `mock`). `AgyAdapter` (`agy 1.5.31+`) and `CodexAdapter` (`codex-cli 0.177.4+`) are calibrated; `CustomCLIAdapter` plugs in any stdin or `{PROMPT}` CLI with strict `shell=False` and no-eval validation; `ClaudeAdapter` remains mock-tested pending live calibration. |
| `src/review_eval_runner.py` | Step 2 isolated export, pre-run leak gate, circuit breaker, 60/90 spend cap, and 24h staging resume. |
| `src/review_eval_judge.py` | Step 3 deterministic-first matcher, enum-only judge (`claude`, `agy`, `codex`, `custom`, `manual`, `mock`), same-family opt-in (`family_relation`), duplicate-defect filtering, and 0444 scorer. |
| `docs/diagnose-and-tune.md` | Closed-loop `diagnose` -> `tune` -> `compare` workflow across any reviewer type with strict held-out isolation. |
| `tests/test_records.py` | Valid and invalid manifests and runs, held-out rule, immutability, compare rule, CLI. |
| `tests/test_runner.py` | Export isolation, leak gate, scrubbed env, circuit breaker, spend cap, 24h resume, mock CLI run, Linux 128 KB `-p` limit. |
| `tests/test_judge.py` | Deterministic/LLM/manual judge scoring, duplicate-defect filtering, same-family opt-in, 0444 run finalization, prompt-injection hardening. |
| `backfill/` | Source-adapter ingestion scripts (`ingest_retrospective.py`, `ingest_git_trace.py`, `ingest_github_pr.py`, `ingest_synthetic.py`) with strict validation and no-overwrite safety. |
| `tests/test_backfill.py` | Unit tests for all four `backfill/` source adapters using synthetic fixtures. |
| `cases/` | Saved cases, one JSON file each; stored diffs under `cases/diffs/`, stored document versions under `cases/artifacts/`. |

## The two halves of a case

**`reviewer_visible`** — the only part a runner may see:

- `task_type` (required): open user-defined reviewer slug matching `^[a-z][a-z0-9_-]{1,63}$` (2–64 characters, lowercase ASCII — for example `code_review`, `security_review`, `sql_review`, `doc_review`, or `pr_review`). `code_review` is the documented default; the validator does not fill it in. The field exists because the runners, repeat runs, cost gate and report are shared, while instructions and case sets are grouped per task type.
- `artifact_kind` (required): what is under review — `diff`, `document`, `plan` or `config`. It decides how defects must be anchored (rule 11) and must fit the change kind (rule 12).
- `repo`: `name`, and `remote` as a public `https` URL with no credentials, query or fragment (or `null`).
- `change`: one of three shapes. SHAs are full, lowercase, 40 characters.
  - `{kind: git, base_sha, head_sha}` — a change between two commits.
  - `{kind: diff, base_sha, diff_path, diff_sha256}` — a stored diff under `diffs/`.
  - `{kind: snapshot, artifact_path, artifact_sha256, source_path?, source_sha?}` — one stored version of a whole document, plan or config under `artifacts/`, for reviews that judge a document as it stands rather than a change to it. `source_path` and `source_sha` say where it came from, when known.
- `description` (optional): neutral text the reviewer would have had at the time, such as the change title.

**`answer_key`** — never shown to a runner; read only by the scorer:

- `label`: `techpulse`, `harness` or `synthetic`.
- `source_adapter`: `github_pr`, `git_trace`, `retrospective` or `synthetic`.
- `healthy` (boolean) and `defects[]`. Each defect has `id` (`d1`…), `path`, an anchor (`line_start` and `line_end` as a pair, `section`, or both — see rule 11), a one-line `expected_finding`, a `failure_scenario` with made-up values, `defect_class` (`code`, `config`, `document`, `process`) and `severity` (`important`, `minor`).
- `provenance`: `fix_sha`, `pr_number`, `fix_pr_number`, `retro_file`, `synthetic_method` (`replant_bypass`, `remove_fix`), `synthetic_origin`, `control_for`, `reviewer_that_missed` (1–120 characters: the review that ran on the introducing change and missed the defect), `confidence` (`certain`, `probable`: how sure the source is that this change introduced the defect), `notes`.

Cases from a retrospective take their fields from its `review_miss` block. That block has no severity, so the retrospective adapter (step 2) sets `severity: important` on every retrospective defect: a miss worth a retrospective is one users or the team would feel.

The case `id` sits outside both halves and is shown to runners, so it must be neutral.

## Rules the validator enforces beyond the schema

1. A healthy case has no defects; any other case has at least one.
2. `label: synthetic` and `source_adapter: synthetic` go together, and a synthetic case is never healthy.
3. A bug case needs its adapter's provenance: `github_pr` → `pr_number`; `git_trace` → `fix_sha`; `retrospective` → `retro_file`, `reviewer_that_missed` and `confidence`; `synthetic` → `synthetic_method` and `synthetic_origin`. `synthetic_origin` must be one non-blank line of free text (1–120 characters, no newline) and never the reviewed file's path, which the leak gate bans.
4. Only a healthy case may name `control_for`, and never itself.
5. `line_end` is not before `line_start`; defect ids are unique; `expected_finding` is one line.
6. Paths are relative and stay inside the repo or the cases folder.
7. The fix is not the reviewed change: `fix_sha` differs from `base_sha` and `head_sha`.
8. **No leak.** The case id and every `reviewer_visible` string must not contain the first 7 characters of `fix_sha`, the retrospective path or name, `synthetic_origin`, `notes`, `reviewer_that_missed`, any `expected_finding`, any `failure_scenario` or any defect `section`.
9. **No secrets.** Any string that looks like a key, token, password assignment or private key block rejects the whole case.
10. The id must not contain words that reveal the answer, such as `fix`, `bug`, `healthy`, `control` or `synthetic`.
11. **Anchors by artifact kind.** A defect in a `diff` needs `line_start`/`line_end`. A defect in a `document` or `plan` needs a `section` (the heading text); lines are optional. A defect in a `config` needs lines or a `section` (a key path such as `api.auth.required_routes`). `line_start` and `line_end` always come together.
12. **Task type slug, artifact and change kind fit together.** `task_type` must match `^[a-z][a-z0-9_-]{1,63}$` and may pair with any `artifact_kind` (`diff`, `document`, `plan`, or `config`). A `diff` artifact must be a `git` or `diff` change, never a `snapshot`.

## Handing a case to a runner

Call `reviewer_view(case)`. It refuses an invalid case and returns a copy of an allowlist: `id`, `task_type`, `artifact_kind`, `repo`, `change` and `description`. No other path is supported for giving a case to a reviewer.

## Any Reviewer Type

Every reviewer type uses the same case format (`task_type` accepts any user-defined slug matching `^[a-z][a-z0-9_-]{1,63}$`); what changes is what the reviewer receives (`artifact_kind`) and how a defect is anchored. Adding a new `task_type` slug needs no schema or code change: the scorer matches findings by path plus line range or section, whichever the defect has.

| Example `task_type` | Usual artifact and change | Defect anchor | Example sources that fit |
|---|---|---|---|
| `code_review` | `diff` as `git` or `diff` | path + lines | Git fix traces, PRs, retrospective notes, synthetic re-plants |
| `security_review` | any; usually `diff`, `config`, or `document` | lines, or section for documents/configs | Security review reports: findings with fixes become defects |
| `sql_review` | `diff` or `snapshot` of queries/migrations | path + lines or section | Query performance or schema-migration postmortems |
| `doc_review` | `document` or `plan`, usually a `snapshot` | section (lines optional) | Design docs, runbooks, architecture plans |
| `pr_review` | `diff` as `git` or `diff` | path + lines | Historical pull requests and follow-up fix PRs |
| `<custom_slug>` | any valid `artifact_kind` (`diff`, `document`, `plan`, `config`) | lines and/or section per `artifact_kind` | Any team-specific reviewer rubric |

**Closest ready-made format.** Seeded conformance-verifier trials already work the way this eval does: cases sat in a visible folder, their expected answers sat outside every reviewer's view, and both were fingerprinted before the run. Converting each trial case is mostly mechanical: the fixture becomes a `snapshot` or `diff`, the expected answer becomes the defect list. The trial also showed the cost of a bad fixture — three mismatches came from defects in the fixtures, not the reviewer — so converted cases need the same checking as new ones.

**Known limit: the reviewed version often cannot be recovered.** Many historical reports cite only a file path and report date rather than a content fingerprint (SHA-256) or commit SHA. When a repository's git history consists mostly of automated snapshots and the file has changed since, the exact reviewed version may not be recoverable. A report becomes a case only if its version can be proven: a named commit, a stored copy, or a historical commit whose SHA-256 matches a cited fingerprint (it then becomes a `snapshot`). A path-and-date-only report can at best be matched to the commit nearest its date, which is a guess; such cases need `confidence: probable` and operator approval, or are skipped. A case built on the wrong version would score the reviewer against text it never saw.

## Retrospective adapter (design note, built in step 2)

The adapter reads only retrospectives whose `review_miss` is `"yes"`. It maps any valid retrospective `review_type` slug (`^[a-z][a-z0-9_-]{1,63}$`) one-to-one to `task_type` (for example `code_review`, `security_review`, `sql_review`, `doc_review`, `pr_review`). A retrospective whose `review_type` is `"other"`, missing, or not a valid slug is skipped and reported, never guessed. It sets `source_adapter: retrospective`, copies `reviewer_that_missed` and `confidence` into provenance, sets `severity: important` (above), and takes `artifact_kind` from `defect_class` and the path; when that is ambiguous it asks rather than guesses.

## Case sets and run records

Two more formats sit beside the case: a **manifest** fixes which cases make up a set, and a **run record** stores what one reviewer did on that set. Both are checked by `src/review_eval_records.py` against `src/manifest.schema.json` and `src/run.schema.json`, using the same checker as the case format.

**Manifest:**
- **Fields:** `set_id`, `version` (raised on every change), `created` (date) and `cases[]`. Each case entry has `id`, `content_sha256` and `heldout`. The manifest also carries `set_sha256`.
- **Hashes:** `content_sha256` is the SHA-256 of the case's canonical JSON: sorted keys, no spaces, UTF-8. `set_sha256` covers each case's id, content hash and held-out flag, sorted by id. So editing any case, adding or removing one, or moving one in or out of the held-out group gives a new set hash.
- **Held-out rule:** once a set has 20 bug cases, about one third of them must be held out. The validator accepts 25% to 40%. Held-out cases are reported as one total, never per case. The rule applies to bug cases. Healthy cases may also be held out, but nothing enforces it.
- **Against the case files** (`--cases-dir`): every listed case must exist, be valid and still match its content hash.

**Run record:** one reviewer (one model through one tool), one set and one review type.
- **Identity:** `run_id`, plus `set_id` and `set_sha256`.
- **Reviewer:** `model_name`, exact `model_version`, `tool_name` and `tool_version`.
- **Inputs:** `instructions_sha256` (the exact prompt and review instructions) and `task_type`.
- **Repeats:** `repeats` (at least 3 per run), and `seeds` only if the tool takes them.
- **Timing and cost:** `started_at` and `finished_at` in UTC, and optional `usage` (tokens, `cost_usd`, note).
- **Results:** per-case, per-repeat results and the `totals`.

A per-repeat result holds:
- the number of known defects (`expected`);
- the judge's counts (`caught` and `extras`);
- the reviewer's own findings, each marked `matched` or not.

It holds no answer-key text: no expected finding, failure scenario, defect list or provenance.

Scores:
- **Recall:** caught ÷ expected over bug cases.
- **Noise:** extras per healthy case.
- **Failed cells:** any cell with `error` set is excluded as "not run", never counted as a miss or a healthy case.

Both are worked out per repeat, then averaged. Their spread across repeats (`recall_stdev`, `noise_stdev`, and repeat min-to-max range) is computed from completed repeats. The validator recomputes every total from the case results, so a hand-edited score is rejected.

**What is checked against the set:**
- the set hash matches;
- every visible case has a result;
- no held-out case appears anywhere, not even its id, apart from the `heldout_totals` count;
- each case's `expected` equals its number of defects;
- no answer-key text appears in any finding or note.

**Immutability:** `write_run_record` writes `<run_id>.json` once, read-only, with an exclusive create.
- It refuses to replace any existing file or to write through a symbolic link.
- A changed or repeated run gets a new id from `new_run_id()`, which combines a UTC timestamp with 8 random hex characters.
- `load_run_record` refuses a record whose file name is not its own `run_id`.

**Compare rule** (`compare_runs`):
1. Two runs are comparable only if they have at least 3 repeats (`N >= 3`), no failed review cells (no partial runs), and match on `(model_version, tool_name, tool_version, instructions_sha256, set_sha256)` and `task_type`. Otherwise the result is `"not comparable"`, with the reason.
2. Changes are measured as paired per-case flips (gained vs lost cases between the two runs).
3. A change counts as real only if it exceeds `max(spread across repeats, one case flip)`. Under 20 bug cases, the verdict is `"insufficient power"`.
4. Cases from public PRs are reported separately in step 4 so training exposure does not mask private-case performance.

## Commands

```sh
python3 -I -B src/review_eval_case.py --cases-root cases cases/sample-0001.json
python3 -I -B tests/test_case_format.py
python3 -I -B src/review_eval_records.py manifest MANIFEST.json --cases-dir cases
python3 -I -B src/review_eval_records.py run RUN.json --manifest MANIFEST.json --cases-dir cases
python3 -I -B src/review_eval_records.py compare RUN_A.json RUN_B.json
python3 -I -B tests/test_records.py
```

Exit codes: `0` every case valid; `1` at least one invalid; `2` usage or read error. `--cases-root` also checks that a stored diff or snapshot exists inside the cases folder and matches its `diff_sha256` or `artifact_sha256`.

## Limits

- The leak check finds copied text, not paraphrase: a description that explains the bug in other words passes. Write descriptions from the reviewed change only.
- Answer-key text shorter than 7 characters, such as a `reviewer_that_missed` of just `codex`, is not leak-checked, to avoid false matches on common words.
- The secret check is pattern-based and can miss an unusual secret format.
- A `snapshot` names its source file in `source_path`, so the defect's `path` is visible to the reviewer by design; only the section and the finding text are leak-checked for snapshots.
- Section matching is by heading text. If a document's headings are renamed between the reviewed version and the answer key, the scorer will miss the match; anchors must be taken from the stored version.
- Steps 1–4 (contracts, isolated runner, `AgyAdapter`, `AgyJudgeAdapter`, `ManualJudgeAdapter`, duplicate-defect filtering, same-family `family_relation` recording, `report` split, and `backfill/` source-adapter ingestion scripts) are implemented. `AgyAdapter` and `AgyJudgeAdapter` run `agy --output-format json --model <model> --disable-slash-commands --sandbox --json-schema S -p P` (stdin `DEVNULL`, `shell=False`, no `--seed`, with a Linux 128 KB `-p` single-argument preflight). They read structured findings/verdicts only from `structured_output` when `status == "SUCCESS"`. Any main model available on the CLI tool may act as judge; cross-family judging is enforced by default, while same-family judging requires explicit opt-in (`--allow-same-family`) and records `judge.family_relation: "same_family"`. Duplicate findings matching an already-caught defect in the same repeat are marked `matched: false, duplicate: true` and count as neither `caught` nor `extras` (noise). `ClaudeAdapter`, `CodexAdapter`, `ClaudeJudgeAdapter`, and `CodexJudgeAdapter` remain mock-tested pending live CLI flag reconciliation; scheduled automation (Stages 1–3) remains deferred.
- The compare rule's threshold (`max(spread across repeats, one case flip)` with `N >= 3` repeats and `>= 20` bug cases for power) is a conservative floor for small repeat counts rather than a parametric significance test.
- Read-only file permissions and the exclusive create stop accidental overwrites by these tools; they do not stop someone deliberately deleting or editing a record. Committing records to git is the stronger record.
