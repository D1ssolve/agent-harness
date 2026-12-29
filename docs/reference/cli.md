# Axios CLI

[Documentation](../README.md) · [Working Git example](../project/VERIFICATION.md)

Use `axios` after installation or `python3 -m axios` from a trusted checkout. Run `axios COMMAND --help` to inspect the parser. Values in uppercase below stand for your own inputs.

## Commands

| Invocation | Result |
| --- | --- |
| `axios --version` | Installed engine version |
| `axios demo` | Offline search with a rejected candidate, a counterexample and a verified fix |
| `axios spec DOCUMENT` | Draft requirements, findings and `spec_sha256` |
| `axios preflight --profile FILE` | Admission issues, effective risk and `approval_sha256` |
| `axios graph --profile FILE` | JSON-LD links from criteria to invariants and checks |
| `axios verify --profile FILE --repo REPO --base BASE --candidate HEAD --output NEW` | One independent decision and a private receipt |
| `axios audit --profile FILE --base BASE --candidate HEAD --receipt FILE` | Offline comparison with trusted evidence |
| `axios calibrate --profile FILE --repo REPO --base BASE --bad BAD --good GOOD --expect-failure CHECK --output NEW` | Negative and positive controls for a named invariant check |
| `axios run JOB --control DIR --request-id KEY` | Wait for a registered job and print its summary and `run_id` |
| `axios evaluate --help` | List [evaluation tools](../guides/evaluation.md) |

Use exactly one of `--candidate HEAD` and `--patch FILE` for `verify` and `audit`. Only `verify` and `calibrate` take `--trust-host`. This flag is required for an unconfined profile. It grants host execution and cannot satisfy Critical isolation.

`run` accepts an optional request ID. Reuse it for a retransmission of the same job. Choose a fresh key for a new task. Axios reads `DIR/jobs/JOB.json`. [Managed jobs](../guides/jobs.md) have a different schema from external profiles.

## Exit codes

| Code | Meaning for the main commands |
| --- | --- |
| `0` | The requested operation succeeded. Only `verify` or an accepted isolated job establishes candidate acceptance. |
| `1` | The operation did not meet its condition. Examples include admission issues, failed calibration and inconsistent evidence. |
| `2` | Argument, input or execution error handled by the CLI. Read stderr. |

The evaluation subcommands have their own result formats. Block promotion on every unexpected exit, missing receipt or mismatched SHA. A structured error can arrive before an output directory exists. `graph` can emit data even if admission would fail. Check the exit status and run `preflight` before execution.

## Limits

The reader accepts profiles, registries and specifications up to 1 MiB each, patches up to 8 MiB and receipts up to 16 MiB. Commit IDs are full lowercase hex strings of 40 or 64 characters. External verification uses one attempt with defaults of 60 seconds per step and 300 seconds total.

[Policy](policy.md) · [Receipt interpretation](receipts.md) · [CI](../integrations/ci.md)
