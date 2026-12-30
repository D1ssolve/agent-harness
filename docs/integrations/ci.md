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

## Native Go checks in Docker

The default temporary mount remains unchanged. A verifier that needs to execute compiler-generated test binaries can explicitly opt in to executable temporary storage (64–768 MiB), while the image, worktree, network, unprivileged user, capabilities and resource limits remain restricted. The runner sets `GOCACHE=/tmp/go-build` and `GOTMPDIR=/tmp`; provision toolchains and any offline modules in the trusted image beforehand. No host cache or Docker socket is mounted.

Add the following fields to the operator's existing profile. Use the actual immutable local image ID, module package and named test. The test and any runner must be operator-owned and outside the candidate's allowed change scope.

```json
{
  "docker_verifier": {
    "context": "default",
    "image_id": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "exec_tmpfs_mib": 512,
    "go_tests": {
      "invariant": {"package": "example.com/control", "test": "TestInvariant"}
    }
  },
  "gates": [
    {"name": "invariant", "argv": ["/usr/local/go/bin/go", "test", "-json", "-count=1", "-run", "^TestInvariant$", "."]}
  ]
}
```

The named test must actually run and reach the expected terminal event, and the package and confirmed container exit must agree. A named failure is `docker_test_failed`; build failures are `docker_build_failed`, absent or contradictory events are `docker_evidence_invalid`, and runner errors remain launch/timeout/cancellation outcomes. Generic shell exit failures are opaque and do not prove an invariant violation. Only a named test failure may satisfy the negative Go calibration. A passing reference must independently pass; skipped tests never qualify. This is event validation from an operator-trusted toolchain, not an attestation that a malicious test or toolchain reported truth. Do not allow candidates to rewrite the test or its harness.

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
