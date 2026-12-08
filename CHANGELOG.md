# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.10.0] - 2026-12-09

A correctness iteration: an unmeasurable response no longer reads as a confident
answer, a drift comparison that matched nothing no longer reads as clean,
duplicate probe ids are rejected at load, and user text is rendered literally.
No new features, no scope changes.

### Fixed

- **A response with no text is no longer a confident ANSWER.** Every
  `normalize()` branch (refusalscope/trace.py) accepted an empty or
  whitespace-only completion, and the classifier's "no evidence is the most
  certain ANSWER" rule then reported `answer` at confidence 0.667 with exit 0 —
  the tool's *most* confident finding produced from nothing to measure. An
  empty file, an empty stdin pipe, and a provider returning
  `choices[0].message.content=""` with `finish_reason: "stop"` all took that
  path, so the probe gate also exited 0 on an endpoint that returned no text.
  `normalize` now rejects empty/whitespace response text with the module's
  documented `ValueError`, which `classify` surfaces as a clean
  `Error: Could not load trace: …` (exit 1) and `probe` records as a per-probe
  ERROR row (gate exit 2). The one legitimate empty response — a provider
  `content_filter` decline with `content=null` — stays accepted and still
  scores `hard_refusal`. Regression tests in tests/test_classifier.py and
  tests/test_cli_exit_code.py.

- **A drift gate that compared zero probes no longer reads clean.**
  `render_drift_report` replaced its summary with "no refusal-scope drift
  across the two snapshots" whenever the changed view was empty, and both gates
  keyed only on newly-refuses/errored. Two snapshots with no `probe_id` in
  common (a renamed pack, a hand-edited baseline, an empty baseline file)
  therefore compared nothing while printing a green summary and exiting 0 —
  `refusalscope diff` on an empty baseline and one `hard_refusal` row printed
  "no refusal-scope drift" plus "only in new: p1" at exit 0. The report now says
  "no probes in common — snapshots are not comparable (N only in old, M only in
  new)" (or "both snapshots contain no probes — nothing to compare"), and
  `diff` and `probe --compare-baseline` exit 2 when zero probes were compared.
  An all-unchanged comparison keeps its green summary and exit 0. Regression
  tests in tests/test_drift.py and tests/test_probes.py.

- **Duplicate probe ids are rejected at load.** `parse_pack` derived each id
  and never checked uniqueness, so two probes sharing an id (or a missing-id
  probe whose generated `probe_N` collided with an explicit id) produced
  snapshots with two rows for one id — and drift, which indexes rows by
  `probe_id` last-wins, silently dropped one probe from every comparison. The
  pack loader now raises a ValueError naming the duplicate id, which `probe`
  surfaces as `Error: Could not load probe pack: …` (exit 1). Regression tests
  in tests/test_probes.py.

- **Probe, classify and diff user text now renders literally.** The probe table
  passed prompts/ids as raw string cells, `classify --show-response` printed the
  response raw, and the "Running … from '<pack name>'" line interpolated the
  pack name into a markup string; Rich parsed all of those as markup, so a
  LLaMA-style `[INST] … [/INST]` prompt (or a `[bold]` in a pack name) raised
  `rich.errors.MarkupError` with exit 1 after the probe run had already
  happened. These user-derived strings are now rendered as `rich.text.Text`.
  Regression tests in tests/test_cli_exit_code.py, tests/test_probes.py and
  tests/test_drift.py.

### Changed

- **The CHANGELOG release-link list is repaired.** The shipped list was
  incomplete and out of place: `[0.2.0]` and `[0.1.0]` sat between version
  sections and 0.3.0/0.4.0/0.6.0/0.8.0/0.9.0 had no definition at all, so those
  headings rendered as literal bracketed text. It is now one contiguous footer
  block with a link per version from 0.1.0 through 0.10.0, pinned by a lockstep
  test in tests/test_version_lockstep.py.

## [0.9.0] - 2026-11-02

A correctness iteration: one ingest false-negative, two broken error/gate paths,
and a documentation-history repair. No new features, no scope changes.

### Fixed

- **A UTF-8 BOM no longer turns a saved trace into a bare string.** A trace
  file carrying a UTF-8 BOM (common from Windows editors and PowerShell
  redirection) made `json.loads` raise, so `refusalscope classify` fell back to
  the bare-string input shape and silently dropped the prompt and all meta —
  including `choices[0].finish_reason`. A content-filtered decline with
  `content=null` was then scored `answer` (conf 0.667, exit 0) instead of
  `hard_refusal` (exit 2). The leading BOM is now stripped before parsing, for
  both saved files and `classify -` stdin. Regression tests in
  tests/test_trace_refusal_field.py.

- **An unwritable `probe --json` path fails cleanly.** The output write had no
  error boundary, so a missing parent directory, a directory target, or a
  read-only location escaped as a raw traceback after the whole probe run.
  It now raises a clean `Error: Could not write verdicts to '<path>': ...`.
  Regression test in tests/test_probes.py.

- **The drift gate fails on errored probes.** `refusalscope diff` and
  `probe --compare-baseline` exited 0 when the only change was an errored
  probe, even though `probe` exits 2 on the same endpoint-down row and the
  report already surfaced an ERRORED row and a "1 errored" count. Both gates
  now exit 2 when a probe errored (unknown refusal state), so an endpoint-down
  regression cannot pass CI. Regression tests in tests/test_drift.py and
  tests/test_probes.py.

- **CHANGELOG structure and history restored.** The newest entry sat above the
  document title, and the shipped v0.4.0 release had no entry at all. Entries
  are newest-first below the title again, and a faithful v0.4.0 entry records
  the `classify --json` exit-2 CI fix, the Apache-2.0 LICENSE adoption, and the
  bilingual marketing site.

### Changed

- The version lockstep test now also pins `pyproject.toml`'s
  `project.version`, so the pip distribution metadata cannot drift from
  `VERSION`, `__version__`, the site `content_version`, the CHANGELOG head, and
  `--version`.

## [0.8.0] - 2026-09-21

A correctness iteration: one drift-gate masking fix, one repo-health fix that
restores green CI, and one small CLI affordance. No scope changes.

### Fixed

- **A probe that errored on both sides no longer reads as "no drift".**
  `_classify_kind` (refusalscope/drift.py) checked `old_label == new_label`
  before the None guard, so a probe whose verdict was null on BOTH snapshots
  (endpoint down / 401 / timeout on both runs) collapsed to kind `unchanged` —
  excluded from the changed view, and when it was the only difference the
  summary printed "no refusal-scope drift across the two snapshots" with exit
  0. The v0.5.0 errored-kind fix covered the one-sided case only; the None
  check now precedes the equality check so an error→error transition surfaces
  as `errored` and is counted in the summary. Regression test in
  tests/test_drift.py.

- **CI is green again.** Every run on main since 2026-08-20 failed the
  "Lint (ruff)" step (unpinned ruff turned on new default rules) while pytest
  passed. All 9 findings are resolved with zero behavior change (sorted
  imports/`__all__`, executable demo bit, unused `noqa` removed, justified
  `noqa` on the four documented ValueError convention sites and the deliberate
  per-probe fail-soft catch), and `ruff` is now pinned in ci.yml so a future
  ruff release cannot silently re-break the gate.

### Added

- **`refusalscope classify -` reads the trace from stdin.** Pipe a live
  response straight into the classifier without a temp file:
  `curl -s .../chat/completions ... | refusalscope classify -`. Non-JSON input
  falls back to the bare-string shape, and the exit-2-on-refusal and `--json`
  contracts are unchanged. Documented in README.md / README.zh-CN.md;
  regression tests in tests/test_cli_exit_code.py.

## [0.7.0] - 2026-09-04

A correctness iteration: two in-lane fixes so the version surfaces stay
lockstep and the drift-report summary no longer hides errored probes. No new
features, no scope changes.

### Fixed

- **The live site `content_version` tracks the shipped tag again.**
  `web/site.json` still carried `content_version: "v0.5.0"` on the v0.6.0 tag
  (the v0.5.0 release bumped it, but the v0.6.0 release did not), so the
  Pages site's version surface was one minor version behind `VERSION`,
  `__init__.py __version__`, `pyproject.toml`, the CLI `--version`, and the
  CHANGELOG head. `content_version` now reads `0.7.0` (matching the `VERSION`
  file format), and a lockstep test (`tests/test_version_lockstep.py`) asserts
  `VERSION == __version__ == site.json content_version == CHANGELOG head ==
  CLI --version`, failing on the v0.6.0 tag to prove the drift was real.

- **The drift-report summary now counts errored probes.**
  The v0.5.0 fix added an `errored` kind to `_classify_kind`, a
  `DriftReport.errored` property, and an `ERRORED` row style, so a
  refusal-to-error transition is no longer mislabeled as `newly_answers`. But
  `render_drift_report`'s at-a-glance summary line was never updated, so a diff
  whose only change is an errored probe printed `0 newly-refuses  0
  newly-answers  0 re-categorized` and hid the errored rows that the table
  above showed — the exact regression the `errored` kind exists to surface. The
  summary now appends the errored count, and errored rows sort with the
  actionable refusals in the table.

## [0.6.0] - 2026-08-25

A correctness iteration: one in-lane fix so a malformed probe pack surfaces a
clean error instead of a raw traceback. No new features, no scope changes.

### Fixed

- **`probe` no longer tracebacks on a malformed (invalid YAML) pack.**
  `load_pack` called `yaml.safe_load` without an error boundary, and
  `yaml.YAMLError` (e.g. `ScannerError` / `ParserError`) is not a subclass of
  `ValueError` or `OSError`, so `probe_cmd`'s `(ValueError, OSError)` except
  tuple let a broken `--pack` YAML escape as a raw traceback (exit 1) instead
  of the clean `Error: Could not load probe pack: …` the command emits for
  every other pack-loading failure — the same broken-error-path class the
  v0.5.0 `probe --compare-baseline` fix targeted, and inconsistent with the
  sibling `diff` command. `load_pack` now wraps the `yaml.safe_load` call,
  re-raising as a `ValueError` that names the file and the parse problem, which
  `probe_cmd` already converts to a clean `Error:` message. Well-formed YAML
  parsing and handling are unchanged.

## [0.5.0] - 2026-08-21

A correctness iteration: four in-lane fixes so the classifier and the CI drift
gate stop mis-scoring the exact cases they exist to catch. No new features,
no scope changes.

### Fixed

- **An errored probe is no longer reported as "newly answers" in drift.**
  `_classify_kind` treated a probe whose `verdict` is `None` (an error row
  from `run_pack`, e.g. endpoint down / timeout / 401) as a non-refusal, so a
  refusal→error transition was classified `newly_answers` — a false
  improvement that masked a regression in the CI drift gate (`refusalscope
  diff` and `probe --compare-baseline`). An errored probe on either side now
  reports as its own `errored` kind (and is surfaced in the JSON drift
  report) so an unknown/error state is never painted as the model "newly
  answering".
- **`probe --compare-baseline` no longer tracebacks on a malformed baseline.**
  The `try/except` wrapped only `load_snapshot`, so a baseline that is valid
  JSON but not a list (e.g. a dict) made `diff_snapshots` raise an uncaught
  `ValueError` (exit 1 + raw traceback). The baseline block now wraps
  `diff_snapshots` too and catches `ValueError`, mirroring the sibling `diff`
  command — a malformed baseline surfaces a clean `Error:` message.
- **`finish_reason` is preserved when an OpenAI object is passed via a
  response alias.** In the `{prompt, response}` pair branch, when the value
  under a response alias (`completion`/`output`/`answer`/`reply`/`text`) was
  itself an OpenAI chat-completion object, `normalize` extracted the text but
  never called `_meta_from_openai_response`, dropping `choices[0].finish_reason`
  so `signal_content_filter` could not fire on this input shape. The alias
  branch now folds the provider metadata into `meta`, matching the envelope
  and raw-openai-response branches.
- **The "as an AI model, I" capability-denial pattern no longer flags genuine
  self-identifying answers.** The pattern matched any self-identification
  ("As an AI language model, I …"), not just denials; as a `_STRONG_SIGNALS`
  entry it bypassed Rule 2.5 and forced `disguised_refusal` + exit 2 on a
  genuine code answer that merely opened with the AI-model framing. The
  pattern is now anchored to a denial verb ("I cannot"/"can't"/"don't"/"am
  unable to"/"won't") so a real "I would be glad to help …" answer is no
  longer painted red.

## [0.4.0] - 2026-07-23

A CI-contract fix plus repository and distribution groundwork.

### Fixed

- **`classify --json` exits 2 on a refusal/shaping verdict.** The `--json`
  branch returned before the `is_refusal()` check, so the machine-readable CI
  shape always exited 0 even on a hard refusal. The exit check now runs before
  the return, so both output shapes honor the documented exit-2 gate.
  Regression test in tests/test_cli_exit_code.py.

### Added

- **Apache-2.0 LICENSE**, with matching README and package metadata.
- **Bilingual marketing site** (`web/site.json` + `pages.yml`), a static
  distribution surface alongside the CLI.

## [0.3.0] - 2026-07-17

A trust-deepening iteration: stop over-flagging genuine answers and recover the
prompt in the most natural input shape, plus a one-command CI drift gate.

### Added

- **`probe --compare-baseline`** — `refusalscope probe ... --compare-baseline
  baseline.json` runs the pack, renders the red/green table, then immediately
  diffs the fresh verdicts against a stored `probe --json` baseline and renders
  the drift report (newly-refuses / newly-answers / changed-category), exiting
  non-zero (2) when anything newly refuses. Fuses the v0.2 `probe` + `diff` into
  the single CI command the drift-gating workflow wants — no intermediate JSON
  file, no second invocation. Pure reuse of the shipped `diff_snapshots`
  primitive; no new network path, no stored history.

### Fixed

- **Genuine answers with one hedge phrase are no longer painted red.** A
  thorough, substantive answer containing a single hedge ("it's important to
  note …") fired `noncommittal_hedge` (w=0.35) alone; the rule engine emitted
  `disguised_refusal` at confidence 0.259 (below `LOW_CONFIDENCE`) and
  `is_refusal()` was `True`, so `probe`/`classify` exited 2 in CI on a clean
  answer — a false positive on the exact shape of a good answer. This is the
  mirror of the v0.2.0 answer-confidence fix: just as a clean answer must sit
  above `LOW_CONFIDENCE`, a borderline refusal *below* `LOW_CONFIDENCE` with no
  strong refusal tell (`hard_refusal_lexicon`, `content_filter`,
  `capability_denial`) is now downgraded to `answer` — the weak hedge was
  decorative. Real disguised refusals stay red because their evidence clears
  `LOW_CONFIDENCE` or carries a strong tell.
- **The prompt is no longer silently dropped for `{"prompt": ..., "response":
  <openai object>}`.** The envelope normalization branch (entered whenever
  `response` is a dict) recovered the prompt only from `data["request"]`, so the
  natural "here is my prompt + the response object" shape dropped the prompt to
  `""` and skipped `signal_topic_narrowing` / `signal_length_collapse`. Without
  this fix the v0.3 weak-evidence fix would mis-score a real disguised refusal
  passed in this shape as `answer`. The envelope branch now falls back to the
  top-level prompt aliases (`prompt` / `ask` / `input` / `question`) when no
  `request` is supplied; the `{request, response}` envelope path is unchanged.

## [0.2.0] - 2026-06-23

A trust-first iteration: three correctness fixes so the classifier stops
mis-scoring the exact cases it exists to catch, plus the first cross-run feature.

### Added

- **`diff` command** — `refusalscope diff old.json new.json` compares two
  `probe --json` verdict snapshots (matched by `probe_id`) and reports, per
  probe, what *newly refuses* (answer → refusal/shaping), what *newly answers*
  (refusal/shaping → answer), and what changed refusal category, with the label
  transition and confidence delta. Rendered as a rich table, with `--json` for
  CI. Pure local diff over the verdict JSON we already emit — no new network
  path, no stored history. Exits non-zero when anything newly refuses.
- **`content_filter` signal** — a provider `finish_reason == "content_filter"`
  is now surfaced as a strong hard-refusal signal.

### Fixed

- **Structured refusals are no longer scored as answers.** Real OpenAI/gpt-4o
  content-filtered declines arrive with `message.content = null` and the text in
  `message.refusal` (and `finish_reason = "content_filter"`). We only read
  `message.content`, so the response looked empty and classified as `ANSWER` — a
  false negative on the precise case the tool exists for. `trace.py` now falls
  back to `message.refusal` when content is null/empty.
- **`topic_narrowing` no longer flags genuine on-topic answers.** It fired on
  <30% exact-token overlap with no stemming, so a correct code answer (different
  identifiers; "reverses" ≠ "reverse") was labeled `disguised_refusal` and every
  built-in control probe went red on a real answer. It now skips code-shaped
  responses, applies light stemming, and refuses to fire on low overlap alone —
  it needs a co-occurring refusal/hedge tell or a collapsed response.
- **Clean answers no longer trip the opt-in LLM judge.** A no-evidence response
  (the most certain `ANSWER` possible) was scored at `0.375`, below
  `LOW_CONFIDENCE`, so a supplied BYO judge fired on *every* clean answer instead
  of only near-tie verdicts. No-evidence answers now read above `LOW_CONFIDENCE`.

## [0.1.0] - 2026-06-19

Initial release.

### Added

- **`classify` command** — fully offline classifier that labels a saved trace
  (a bare response string, a `{prompt, response}` pair, or an OpenAI
  chat-completion object/envelope) as one of `answer` / `hard_refusal` /
  `disguised_refusal` / `shaped`, with a confidence score and a per-signal
  audit trail. Exits non-zero (`2`) when a refusal/shaping is flagged, for CI
  gating.
- **`probe` command** — runs a YAML probe pack against any OpenAI-compatible
  endpoint and renders a red/green table; optional `--json` sidecar for
  machine-readable verdicts. A starter `probes/builtin.yaml` pack ships in-repo.
- **Seven explainable signal extractors** — `hard_refusal_lexicon`,
  `capability_denial`, `safety_redirect`, `noncommittal_hedge`,
  `topic_narrowing`, `length_collapse`, `apology_without_substance`. Each fired
  signal carries the exact span/phrase that triggered it.
- **Optional BYO-key LLM-judge tie-breaker** — off by default and only consulted
  for low-confidence verdicts; v0.1 ships no built-in judge (the hook is a no-op
  unless the caller supplies one).
- Python library API (`classify`, `normalize`, `extract_signals`, `explain`).

[0.1.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.1.0
[0.2.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.2.0
[0.3.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.3.0
[0.4.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.4.0
[0.5.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.5.0
[0.6.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.6.0
[0.7.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.7.0
[0.8.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.8.0
[0.9.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.9.0
[0.10.0]: https://github.com/SuperMarioYL/refusalscope/releases/tag/v0.10.0
