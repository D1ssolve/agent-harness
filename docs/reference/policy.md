# Operator policy and invariants

[Documentation](../README.md) · [Example profile](../../examples/verification/pages.json) · [CLI](cli.md)

The operator defines what a candidate may change and which independent checks must pass. A profile contains executable commands. Store it separately from the target repository, with the test suite and approvals under operator control.

## Start with a testable requirement

For pagination, “use complete groups of four” can drop a partial page. State the expected result for five items and the empty input before selecting a test. Check the [example](../../examples/verification/pages.py) against a known defect and a reference using [calibration](../guides/evaluation.md).

`commitverdict spec DOCUMENT` accepts a JSON object with exactly `goal` and `criteria`, or drafts one from a bounded Markdown subset. Besides a title, Requirement/Scenario headings and checkboxes it recognizes OpenSpec ADDED/MODIFIED sections, uppercase MUST/SHALL/SHOULD clauses, Given/When/Then scenario bodies, and Spec Kit FR/NFR/SC bullets with simple continuations. REMOVED/RENAMED sections, fenced or indented material, HTML comments and unrecognized material are explicitly uncovered rather than silently imported.

The draft includes the hash of the exact source bytes (`source_sha256`), the proposed `spec`, `spec_sha256`, and `coverage` (Markdown only): one-based source line classifications, per-criterion source lines, and uncovered intervals. `spec --strict-coverage DOCUMENT` stops with exit 1 on any uncovered material. A syntactically complete coverage report does not mean semantically complete requirements; read the original source. Empty or duplicate criteria yield an invalid draft, not success. The JSON input is a directly supplied draft, not a Markdown extraction.

Findings include possible misinterpretations of identity, concurrency, thresholds, authorisation, quantifiers and boundaries. Index `0` identifies the goal. The separate draft-only review prompts cover exceptions, alternatives, recovery, vagueness and exact opposite MUST/SHALL polarity. They do not prove contradictions or alter admission. Unresolved placeholders such as `TBD` block admission. A clean report cannot establish that the operator picked the right meaning; review is still required.

## External profile

| Field | Contract |
| --- | --- |
| `allowed_paths` | Nonempty list of literal relative filenames. Include both names for a rename. |
| `gates` | Nonempty list of mandatory checks. Each has a unique `name` and `argv` with an absolute executable. |
| `conditional_gates` | Optional checks with `name`, `argv` and `paths`. The actual diff activates them. |
| `reviewer` | A separate named command after the required checks. Give it a distinct name. |
| `verification` | The v2 contract described below. |
| `isolation` | `none` by default, or `docker` with a pinned verifier (sole isolation backend). See [CI](../integrations/ci.md). |
| `runtimes`, `docker_verifier` | Former nonempty host runtime mounts are rejected; Docker context, image ID, optional bounded executable tmpfs, named Go test evidence or trusted adapter test contract ([CI guide](../integrations/ci.md)). |
| `step_seconds`, `total_seconds` | Positive deadlines. The total includes preparing and checking the candidate. |

The external CLI supplies its own executor placeholder, repository and attempt limit. Keep `repo`, `routes`, `executor` and `max_attempts` out of this profile. [Registered jobs](../guides/jobs.md) provision them separately.

## Map criteria to evidence

`verification.spec` contains a nonempty goal and a list of unique criteria. Each entry in `verification.invariants` needs a unique `id` and a `check` naming a gate. The reviewer cannot serve as that gate. Number criteria from **1**. Every criterion must have a mapping and every allowed file must be covered.

```json
{
  "id": "PAGES-1",
  "criterion": 1,
  "paths": ["offset.txt"],
  "check": "minimal",
  "example": {"input": 5, "expected": 2}
}
```

Omit `paths` for a rule that covers the full allowed scope. A conditional check must cover all files of its rule. Optional `description`, `risk` and `example` give context. A compact example can map a code such as `exit_1` or `docker_test_failed` to an operator-defined observation in `observations`. Only include synthetic values safe to show the next executor. A mapped observation is a label supplied by the operator.

## Choose the risk level

The highest risk across the profile and all loaded invariants applies before execution. A small diff cannot lower it.

| Level | Additional admission conditions |
| --- | --- |
| `standard` | Complete mapping, valid commands and no unresolved placeholders. This is the default. |
| `advanced` | Set `verification.review.spec_sha256` to the reviewed specification digest. Each entry of `review.cases` has an invariant `id`, `interpretation`, `scenario` and `resolution` of `resolved`. Cover each criterion and each invariant whose effective risk requires review. |
| `critical` | Also configure isolation, a `suite_id` and distinct mandatory gates named by `acceptance_check` and `mutation_check`. Set `approval_sha256` after operator review. |

Run `preflight` to see the digests and remaining issues. Resolve the cases in the source requirements. Recheck commands, suite, scope, isolation and deadlines before recording approval. The digest binds these settings and the engine version. Pin the contents of the tools and suite independently. A digest cannot establish authorship or test quality.

## Share project rules

Use `verification.registry` with an absolute `path` outside the target repository and `sha256` of the exact file bytes. The [registry example](../../examples/verification/registry.json) adds a rule for `offset.txt`. Shared rules have no task-specific `criterion`. Keep local mappings.

The registry accepts literal paths and directory prefixes ending in `/**`. CommitVerdict intersects each rule with the allowed files, drops nonmatching rules and rejects duplicate or shadowed IDs. A changed file needs a reviewed digest. Run the following from the CommitVerdict checkout to inspect the standalone example profile.

```sh
python3 -m commitverdict preflight --profile examples/verification/pages.json
python3 -m commitverdict graph --profile examples/verification/pages.json
```

These commands do not execute the gates or test whether their binaries exist. The [Git walkthrough](../project/VERIFICATION.md) sets runnable paths. Keep the graph private if it exposes internal requirements.

## Reuse a reviewed regression across tasks

Given a trusted, rejected current-engine external v2 receipt, the original
operator profile, and an invariant ID with an operator-authored synthetic
example, draft one portable rule:

```sh
commitverdict regression-draft --repo REPO --profile ORIGINAL_PROFILE \
  --receipt FAILED_RECEIPT --invariant INV-ID --output NEW_PRIVATE_REGISTRY.json
```

The command requires exact source-profile fingerprints and the explicit
`exit_1` outcome for a trusted host test or `docker_test_failed` for a configured named Docker test from the expected applicable gate in the single rejected
attempt; skipped, cancelled, infrastructure and inconclusive results do not
qualify. A failed gate alone cannot prove the specific profile example was executed or was the case that failed. The operator reviews that link before any reuse. It copies the example's input and expected value from the **trusted
profile**, never from arbitrary receipt counterexamples, hidden test output,
review messages or command logs. The new rule retains source paths and risk,
removes task-specific criterion numbering, and writes a new private registry.
The receipt must come from a trusted artifact channel: the command checks
structural consistency, not producer authenticity.

Review the resulting file, the returned hash of the source gate arguments and
the trusted test suite. In a different task, explicitly pin the registry's
exact SHA-256 via `verification.registry` and supply the same independently
controlled behavioral gate under its named check. Keep that gate and the test
suite version pinned independently; a matching command name alone does not
establish semantics. Calibrate with a known defect and reference when needed.
This is an operator-reviewed carry-forward of a regression rule, not automatic
activation, automated test invention or disclosure of a hidden case.
