# Verify a pull request before merging

[README](../../README.md) · [Runnable Git walkthrough](VERIFICATION.md) · [CI runner](../integrations/ci.md)

The goal is a verdict for a **specific commit**, not a declaration that a repository is generally safe. A PR is ready for promotion only after the current candidate passes the checks and the receipt audit agrees.

## Set up once, outside the candidate

1. Install the verifier in a trusted environment. Choose a separate operator directory for the profile, acceptance tests, reviewer, and evidence. Protect these from PR edits.
2. Adapt the [sample profile](../../examples/verification/pages.json) with the actual paths and trusted check commands. Map each criterion to an independent gate. The sample is a synthetic fixture, not a generic policy protecting every repository.
3. Use [supported isolation](../integrations/ci.md) for incoming code. Never pass `--trust-host` for a contributor PR; a missing or unusable sandbox must block checks.
4. Calibrate a gate on a known defective candidate and a correct reference. A receipt cannot establish that the test itself is meaningful.

## For each PR

- Obtain the full lowercase base and head SHAs from your trusted event or review metadata. Fetch enough ancestry into the local Git checkout so both SHAs exist; the checked candidate must descend from the selected base. If the merge base or expected head changes, update the trusted task and verify anew rather than relaxing the ancestry requirement.
- Provision a private output path that does not yet exist, outside the target repository. The repository and output path must be disjoint. Define the variables **outside the incoming branch**.
- Run:

```sh
set -eu
commitverdict preflight --profile "$OPERATOR_PROFILE"
commitverdict verify --profile "$OPERATOR_PROFILE" --repo "$CHECKOUT" \
  --base "$BASE_SHA" --candidate "$HEAD_SHA" --output "$RUN_DIR"
commitverdict audit --profile "$OPERATOR_PROFILE" --base "$BASE_SHA" \
  --candidate "$HEAD_SHA" --receipt "$RUN_DIR/receipt.json"
```

The verifier rejects a failed check, out-of-scope change or missing approval rather than marking it accepted. For CI, the [wrapper](../../integrations/ci/verify.sh) supplies the same sequence on a trusted runner and creates the private output path.

Read the receipt and compare `accepted_sha` with the current head. Require decision `accepted` and audit `consistent`. Stop on any unexpected exit, missing receipt, stale SHA, or evidence produced by an untrusted party. Re-run verification if squash, merge or rebase produces a new candidate. Publish and merge separately as authorized.

Do not run verification with deployed secrets or publish private evidence in CI logs. See [security](../../SECURITY.md), [policy](../reference/policy.md), and [receipt interpretation](../reference/receipts.md).
