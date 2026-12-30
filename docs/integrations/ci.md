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

- **Docker.** Choose `"isolation": "docker"`. Provide `docker_verifier.context` and `docker_verifier.image_id` using a local trusted image ID of the form `sha256:` followed by 64 lowercase hex digits. Provision tools in advance. Checks see a read-only snapshot at `/work` without Git metadata or network. Write temporary output to the private `/step` or `/tmp`.
- **Host.** The wrapper never passes `--trust-host`. A profile without isolation therefore stops here. Use the [local exercise](../project/VERIFICATION.md) only for trusted inputs.

Do not expose deployment credentials to the checkout or checks. A missing sandbox blocks the job. [CommitVerdict's own CI workflow](../../.github/workflows/ci.yml) tests the implementation across platforms. The wrapper is the component to integrate into your project.

## Migrate a former Bubblewrap profile

Docker is the sole supported confinement backend for managed and external verification. An old `isolation: bwrap` profile or nonempty `runtimes` is rejected before any step runs; it cannot silently fall back to host execution.

1. Build a trusted Linux image containing the exact tools that the old host runtime directories provided. Inspect the **local immutable** image ID and configure `docker_verifier.context` and `docker_verifier.image_id`; runtime pulls and remote daemons remain disallowed.
2. Set `isolation` to `docker`, remove the old `runtimes` list, and replace host-absolute executable paths with absolute paths in that image. Review the profile and obtain a fresh approval digest and receipt.
3. Managed offline executors may modify their own disposable copy at `/work`. Only regular-file changes in `allowed_paths` are imported by the controller, followed by Git scope verification; changes to ignored-but-unapproved files, Git metadata, symlinks and special files fail closed. A gate or reviewer gets a distinct read-only snapshot. Put build outputs in `/step` (including `HOME=/step/home`) or bounded `/tmp` (the default `TMPDIR`), not the checked tree. Run the controller as a non-root user; the container step uses a matching non-root UID/GID. No host toolchain, Git metadata, Docker socket or user home is mounted. A managed command must operate offline; provider/API access does not belong inside the worker.
4. Native proposal mode keeps its exact no-tool provider adapter outside the container with bounded approved context, then verifies the proposed candidate in Docker. A deterministic reviewer can use the Docker step separately. The controller supervisor retains the run lock through Docker cleanup.
5. Run a positive, negative and unavailable-runner control, and audit the exact candidate. A general nonzero return from a Docker check is opaque; use named test evidence for proven counterexamples. Existing `--trust-host` is only for explicitly trusted local examples, not confinement. Native Windows remains unsupported; WSL2 has not yet been validated.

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

## Named evidence for other toolchains

Go has a specific JSON event parser. A trusted, independently controlled adapter for Python, .NET, a solver or another test tool can instead use `docker_verifier.contract_tests` to explicitly bind a gate to a named test identifier. It must capture candidate stdout/stderr, determine the actual expected assertion/test outcome, and emit **only** one JSON record. Place the executable in the pinned image, not the candidate or writable scratch. The profile's argv and test suite are operator-controlled; this validates the adapter protocol, not truthfulness of a malicious adapter or toolchain.

```json
{
  "docker_verifier": {
    "context": "default",
    "image_id": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "contract_tests": {"behavior": "answer-invariant"}
  },
  "gates": [
    {"name": "behavior", "argv": ["/opt/trusted/behavior-check"]}
  ]
}
```

The adapter must emit a record like `{"protocol":"commitverdict-test-v1","test":"answer-invariant","outcome":"fail"}` and exit 1 **only when the named assertion actually failed**; use outcome `pass` and exit 0 for success, or `error` and exit 2 for infrastructure/setup failures. Missing, unexpected, extra or contradictory output rejects the candidate as `docker_evidence_invalid`. Adapter errors are `docker_adapter_error`. Never relabel an arbitrary nonzero process status as a counterexample. You cannot configure both Go and contract evidence for one gate. Only confirmed named failures may drive Docker calibration, scoped feedback, or reviewed regression drafts. Keep the adapter and its named tests outside candidate control.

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
