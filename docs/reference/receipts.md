# Decisions, evidence and recovery

[Documentation](../README.md) · [Git walkthrough](../project/VERIFICATION.md) · [Policy](policy.md)

A verification receipt records one controller decision. For `verify`, read `OUTPUT/receipt.json` and keep the private `OUTPUT/run/` directory. A registered job returns a summary with `run_id` and, when available, `verification_receipt`. Registered jobs without `verification` produce v1. External verification requires v2.

## Decide what to do next

| Result | Operator action |
| --- | --- |
| `accepted` | Compare `accepted_sha` with the intended revision, review evidence and apply the project's publication rules. |
| `checked` | Inspect the current worktree. To obtain a verified commit, commit the intended changes and submit that SHA separately. |
| `queued` / `running` | Poll the existing managed run. Check for pending questions. |
| `interrupted` | Inspect state and resume the same managed run within its original limits. |
| `exhausted` | Inspect `reason` for attempt, time, budget or repeated failure. Change the input or policy deliberately before a new run. |
| `failed` / `error` / `cancelled` | Stop promotion. Resolve policy, infrastructure or cancellation first. A malformed request can fail before creating a receipt. |

The CLI uses `decision` for external verification and `status` for a managed summary. A failed gate can yield `exhausted` even with one attempt. The word “rejected” in a walkthrough describes the outcome.

## Read a v2 receipt

1. Identify the input with `base_sha` and either `requested_candidate` or `patch_sha256`. For a patch, the accepted SHA belongs to the private clone. Keep it until the result has been inspected.
2. Inspect `admission`, `engine_version`, `contract_sha256`, `verification_sha256`, `registry_sha256`, `suite_id` and `environment`. A profile hash cannot detect a replacement executable at an unchanged path.
3. For each attempt compare `candidate_sha`, `changed_paths`, `invariants` and ordered `checks`. External checks have an executor result of `not_run` because the caller supplied the change.
4. Find the first required check that did not pass. `unverified_properties` lists rules without passing evidence for the final attempt. Even an empty list cannot override a failed review.

| Check status | Raw result | Meaning |
| --- | --- | --- |
| `passed` | `pass` | Command returned zero |
| `failed` | `exit_1` or `docker_test_failed` | Failed check; for structured Docker Go evidence, the expected named test reached a failure event or trusted named adapter reported failure. |
| `error` | `docker_check_failed`, `docker_build_failed`, `docker_evidence_invalid`, `docker_adapter_error`, `launch_error` | Opaque command failure, compile/setup failure, missing or inconsistent events, adapter setup error, or runner failure. None confirms a named invariant violation. |
| `unknown` | `exit_3` or `no_result` | Insufficient evidence |
| `error` | Other errors | Inspect execution and time limits |
| `not_run` | `not_run` | No result from this step |
| `not_applicable` | `not_applicable` | The changed paths did not activate this conditional check |

## Troubleshoot from the first cause

| Signal | Check next |
| --- | --- |
| `explicit_host_trust_required` | Configure isolation. Reserve host execution for a trusted fixture. |
| `profile_must_be_outside_repository` / `output_must_be_disjoint` | Move the operator profile and new output directory outside the target tree. |
| `registry_mismatch` / `spec_review_required` | Compare the actual rule bytes or edited criteria with the reviewed version. Reassess changes before updating a pin. |
| `empty_candidate` / `scope_violation` | Inspect `git diff --name-only --no-renames BASE HEAD`. Check both sides of a rename. |
| `time_budget` | Check checkout time, command durations and remaining deadline. A new attempt shares the original deadline. |
| `stale_candidate` / `stale_policy` | Verify the intended revision again under the approved profile. |
| `incomplete_evidence` / `not_accepted` | Check required gates, ordered results and independent review. Never repair a receipt by editing it. |

## Audit boundaries

`commitverdict audit` accepts a trusted, accepted **external v2** receipt for the installed engine version. It compares supplied identity, policy, scope, isolation and evidence without executing commands or reading the candidate checkout. Success returns `consistent`. It cannot authenticate a forged document or prove the tests were sufficient. Use a trusted artifact store. Recheck the exact revision after changes.

[CI enforcement](../integrations/ci.md) · [Managed run recovery](../guides/jobs.md)
