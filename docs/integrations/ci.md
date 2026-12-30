# Use CommitVerdict in CI

[Documentation](../README.md) · [Example walkthrough](../project/VERIFICATION.md) · [CI wrapper](../../integrations/ci/verify.sh)

Use an installed copy of CommitVerdict and a trusted runner to check an incoming commit. Keep the operator profile, test runners and wrapper outside the target checkout. Run from the trusted directory. A pipeline that lets an incoming change replace its own test commands cannot provide independent evidence.

## Prepare the runner

| Environment variable | Value supplied by the operator or CI event |
| --- | --- |
| `COMMITVERDICT_BIN` | Absolute path to the installed `commitverdict` executable |
| `CHECKOUT` | Local Git repository containing both commits and their ancestry |
| `OPERATOR_PROFILE` | Trusted external [v2 profile](../reference/policy.md) with isolation |
| `BASE_SHA` | Full base commit ID from the event |
| `HEAD_SHA` | Full commit ID being considered for promotion |
| `PRIVATE_DIR` | Existing private writable directory outside the repository |

Export these six variables. Run this command from the trusted CommitVerdict checkout.

```sh
sh integrations/ci/verify.sh
```

The wrapper creates a unique directory under `PRIVATE_DIR`, prints its location to stderr and saves the verification output in `decision.json`. The receipt is `result/receipt.json`. A failed verification stops the script. After success, `audit` compares evidence with the same base, head and policy. Its JSON goes to stdout.

Only a successful job with a consistent audit for the **current** SHA qualifies for promotion. Compare the current head again before publishing. If the merge, rebase or squash produces a new commit, run verification on it. Block on missing results, stale identity or any nonzero exit. Keep private records out of public logs.

## Isolation choices

- **Linux Bubblewrap.** Choose `"isolation": "bwrap"` on a supported host. Configure additional trusted runtime directories in `runtimes` only as needed. Checks run offline. Keep secrets, personal directories and sockets out of mounted paths.
- **Docker.** Choose `"isolation": "docker"`. Provide `docker_verifier.context` and `docker_verifier.image_id` using a local trusted image ID of the form `sha256:` followed by 64 lowercase hex digits. Provision tools in advance. Checks see a read-only snapshot at `/work` without Git metadata or network. Write temporary output to `/tmp`.
- **Host.** The wrapper never passes `--trust-host`. A profile without isolation therefore stops here. Use the [local exercise](../project/VERIFICATION.md) only for trusted inputs.

Do not expose deployment credentials to the checkout or checks. A missing sandbox blocks the job. [CommitVerdict's own CI workflow](../../.github/workflows/ci.yml) tests the implementation across platforms. The wrapper is the component to integrate into your project.

## Boards and external runners

A task board such as Multica can invoke a trusted CI job and record the expected SHA, decision and a private reference to the receipt. It does not need to send credentials or task history to CommitVerdict.

For a board that can read the current revision pair, use the optional [current-revision wrapper](../../integrations/ci/verify-current.sh) in addition to the environment above. Set `CURRENT_REVISIONS_BIN` to an absolute, operator-owned executable. It must take no arguments and print the authoritative current base and head as one line, two full lowercase Git commit hashes separated by one space. It must return nonzero when either revision cannot be read. Resolve the actual board/PR references, not just a detached CI checkout or a cached event. The resolver is external trusted code, never candidate-controlled. Keep any necessary read credentials outside the candidate and use the least access required.

```sh
sh integrations/ci/verify-current.sh
```

The wrapper checks both revisions immediately before verification, then repeats the observation after the exact-SHA verification and receipt audit. A stale pair or unreadable resolver produces exit 3 and no success JSON. The private original receipt may still be accepted for its original SHA, but **does not authorize the changed pair**. Rerun verification on the new pair; do not rewrite the old receipt to match it.

A successful output is evidence for the observed pair, not a lock on the external board: the references can change again. The caller must bind the result to that pair and have its promotion system compare the current expected revision(s) atomically at the actual promotion. Reverify a newly created merge SHA where applicable. Never turn this script into an unconditional merge button.

The accompanying generic board fixture exercises this boundary using real local Git commits and the actual verifier/auditor, with a controlled branch update during a check. It does not call Multica or prove compatibility with a live Multica deployment.

[.NET report adapter](../../integrations/dotnet/README.md) · [Failure diagnosis](../reference/receipts.md)
