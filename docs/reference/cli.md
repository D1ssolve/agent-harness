# CommitVerdict CLI

[Documentation](../README.md) · [Working Git example](../project/VERIFICATION.md)

Use `commitverdict` after installation or `python3 -m commitverdict` from a trusted checkout. Run `commitverdict COMMAND --help` to inspect the parser. Values in uppercase below stand for your own inputs.

## Commands

| Invocation | Result |
| --- | --- |
| `commitverdict --version` | Installed engine version |
| `commitverdict demo` | Offline search with a rejected candidate, a counterexample and a verified fix (JSON) |
| `commitverdict demo --summary` | Compact report of actual synthetic demo observations and candidate SHAs |
| `commitverdict spec DOCUMENT [--strict-coverage]` | Draft requirements, source line coverage, review findings and `spec_sha256` |
| `commitverdict preflight --profile FILE` | Admission issues, effective risk and `approval_sha256` |
| `commitverdict graph --profile FILE` | JSON-LD links from criteria to invariants and checks |
| `commitverdict verify --profile FILE --repo REPO --base BASE --candidate HEAD --output NEW` | One independent decision and a private receipt |
| `commitverdict audit --profile FILE --base BASE --candidate HEAD --receipt FILE` | Offline comparison with trusted evidence |
| `commitverdict calibrate --profile FILE --repo REPO --base BASE --bad BAD --good GOOD --expect-failure CHECK --output NEW` | Negative and positive controls for a named invariant check |
| `commitverdict regression-draft --profile FILE --receipt FILE --repo REPO --invariant ID --output NEW` | Draft a private registry rule for an operator-authored example linked to a failed gate, not activate it |
| `commitverdict run JOB --control DIR --request-id KEY` | Wait for a registered job and print its summary and `run_id` |
| `commitverdict evaluate --help` | List [evaluation tools](../guides/evaluation.md) |

Use exactly one of `--candidate HEAD` and `--patch FILE` for `verify` and `audit`. Only `verify` and `calibrate` take `--trust-host`. This flag is required for an unconfined profile. It grants host execution and cannot satisfy Critical isolation.

`run` accepts an optional request ID. Reuse it for a retransmission of the same job. Choose a fresh key for a new task. CommitVerdict reads `DIR/jobs/JOB.json`. [Managed jobs](../guides/jobs.md) have a different schema from external profiles.

## Exit codes

| Code | Meaning for the main commands |
| --- | --- |
| `0` | The requested operation succeeded. Only `verify` or an accepted isolated job establishes candidate acceptance. |
| `1` | The operation did not meet its condition. Examples include admission issues, failed calibration and inconsistent evidence. |
| `2` | Argument, input or execution error handled by the CLI. Read stderr. |

`spec --strict-coverage` returns 1 if any nonblank Markdown fragment is unclassified or excluded; a draft with no valid criteria also returns 1. It is not a proof of semantic completeness or an approval. A successful `regression-draft` creates one new private JSON file and its SHA-256; it does not change a profile or accept a candidate.

The evaluation subcommands have their own result formats. Block promotion on every unexpected exit, missing receipt or mismatched SHA. A structured error can arrive before an output directory exists. `graph` can emit data even if admission would fail. Check the exit status and run `preflight` before execution.

## Limits

The reader accepts profiles, registries and specifications up to 1 MiB each, patches up to 8 MiB and receipts up to 16 MiB. Commit IDs are full lowercase hex strings of 40 or 64 characters. External verification uses one attempt with defaults of 60 seconds per step and 300 seconds total.

[Policy](policy.md) · [Receipt interpretation](receipts.md) · [CI](../integrations/ci.md)
