# Axiom 1.0.0 · Verification guide

Axiom accepts a particular change against operator-defined rules. A successful run is evidence for those rules only. The caller owns publication and merge. See the [flow and interlocks](../architecture/PID.md).

## Start offline

Use Python 3.11+ and Git on Linux or macOS. From a trusted checkout run `python3 -m axiom` or install the checkout in a fresh virtual environment with `python3 -m pip install .`. The distribution is `axiom-engineering`. Use `axiom` as the sole installed CLI. Internal controller code resides in `harness`. Avoid mixing old and new distributions in one environment.

```sh
python3 -m axiom --version
python3 -m axiom demo
python3 -m axiom evaluate interlocks > /tmp/axiom-controls.json
python3 -m axiom preflight --profile examples/verification/pages.json
python3 -m axiom graph --profile examples/verification/pages.json
```

The benchmark runs five intentionally wrong solutions and their references through the disposable controller. Each wrong solution should pass visible examples and fail a held-out assertion. The cases cover event identity, optimistic concurrency, pagination, terminal states and tenant separation. These synthetic tests do not measure model accuracy or provider costs.

## Reproduce a SHA check

This example reads one decimal digit from a disposable repository. Use `--trust-host` **only for trusted repositories and commands**. The option explicitly permits local execution. Preflight and graph use the same policy validation but never run checks. The example profile references the trusted [gate](../../examples/verification/pages.py) installed at /opt/axiom/pages.py. The setup below substitutes your absolute paths.

```sh
set -eu
work=$(mktemp -d)
repo="$work/source"
git init -q "$repo"
git -C "$repo" config user.name Fixture
git -C "$repo" config user.email fixture@localhost
echo 0 > "$repo/offset.txt"
git -C "$repo" add offset.txt
git -C "$repo" commit -qm base
base=$(git -C "$repo" rev-parse HEAD)
echo 3 > "$repo/offset.txt"
git -C "$repo" commit -qam candidate
sha=$(git -C "$repo" rev-parse HEAD)
python3 - "$work/profile.json" <<'PY'
import json, pathlib, sys
d = pathlib.Path('examples/verification').resolve()
profile = json.loads((d / 'pages.json').read_text())
for check in [*profile['gates'], profile['reviewer']]:
    check['argv'][:3] = [sys.executable, '-I', str(d / 'pages.py')]
pathlib.Path(sys.argv[1]).write_text(json.dumps(profile))
PY
python3 -m axiom verify --profile "$work/profile.json" --trust-host \
  --repo "$repo" --base "$base" --candidate "$sha" --output "$work/first"
git -C "$repo" diff --binary "$base" "$sha" > "$work/update.patch"
python3 -m axiom verify --profile "$work/profile.json" --trust-host \
  --repo "$repo" --base "$base" --patch "$work/update.patch" --output "$work/second"
python3 -m axiom audit --profile "$work/profile.json" --base "$base" --candidate "$sha" \
  --receipt "$work/first/receipt.json"
echo 1 > "$repo/offset.txt"
git -C "$repo" commit -qam negative
bad=$(git -C "$repo" rev-parse HEAD)
python3 -m axiom calibrate --profile "$work/profile.json" --trust-host --repo "$repo" \
  --base "$base" --bad "$bad" --good "$sha" --expect-failure minimal --output "$work/calibration"
```

Use full lowercase commit IDs present in the local Git object store. The candidate must descend from the base. A patch of up to 8 MiB is applied to the pinned base and committed privately. Its accepted SHA belongs to the private clone. The original checkout stays untouched. Each output directory must be new and disjoint from the source. Keep it private and retain it to keep the candidate. Inspect `run/state.json` and `run/accepted-1` after success.

## Receipts and calibration

Each external result is written atomically to `OUTPUT/receipt.json`. Audit compares a trusted v2 external receipt with the current base, candidate or exact patch bytes, engine version, profile, isolation, required checks and invariant evidence. Use the same arguments as verify except replace --repo and --output with --receipt and omit --trust-host. Exit 0 means consistent. Audit does not authenticate the file, read the checkout, re-run tests or detect a forged history. Require a trusted origin for the evidence and fetch fresh commit IDs from the CI event. A patch receipt identifies the private commit. Verify again before promotion if the target commit differs.

Calibrate runs two commits under one policy. The selected invariant gate must fail with exit 1 on the negative control and pass on an accepted reference. A timeout, a skipped control or a generic Docker error is insufficient. Keep known counterexamples and reference tests in the trusted suite. A failed test that returns 1 for infrastructure failures makes that test unsuitable for calibration.

## Operator contract

Start with [pages.json](../../examples/verification/pages.json). Store the profile outside the target repository, on trusted storage. Never load policy, tools, test expectations or approvals from an incoming patch. External profiles allow literal allowed_paths, gates, optional conditional_gates with paths, reviewer, verification, isolation, runtimes, docker_verifier, step_seconds and total_seconds. Commands take an absolute executable followed by arguments. Success requires exit code zero. Set a nonzero exit on missing tests or inconclusive results. Default external deadlines are 60 seconds per step and 300 seconds total.

* **standard** requires a goal, unique criteria, a nonempty invariant registry and named checks. Each invariant has a unique id and a check. Optional paths select a subset of allowed files. Conditional gates must cover that subset. Every criterion needs a one-based mapping. Every allowed file needs coverage. Additional project-wide rules may omit the criterion index.
* **advanced** additionally requires operator-reviewed alternative interpretations, scenarios and a resolution of `resolved`. Each criterion must be covered through a reviewed invariant with a one-based criterion index. The review binds to spec_sha256. Editing the specification invalidates it.
* **critical** also requires isolation, suite_id, separate unconditional gates named by acceptance_check and mutation_check, and the approval_sha256 reported by preflight. Require independent tests and mutation results in those commands. A command name alone cannot prove test quality. Review all commands, scope, suite and policy before storing this value. A digest detects drift. It provides no authentication. Protect the profile from changes, pin suite contents separately and keep the approval record outside the candidate. A changed command requires renewed review.

For persistent rules use `verification.registry` with an absolute `path` outside the project and `sha256` of the exact file bytes. The [example](../../examples/verification/registry.json) contains reusable rules without task-specific criterion numbers. The controller intersects literal paths or directory prefixes ending in `/**` with the operator's allowed files, merges matching rules, and rejects shadowed IDs and digest mismatches. Local allowed_paths and conditional gates always use literal paths. A changed registry requires a new pin. Advanced and critical invariants need review cases as well as the mandatory criterion coverage.

The maximum declared risk across the whole registered scope applies before execution. A task cannot lower it. For untrusted changes use a disposable host and an operator-provisioned `isolation: docker` profile with docker_verifier containing context and immutable image_id, or Linux `bwrap` with approved runtime mounts. Docker external checks and review see a read-only copy without .git. Include trusted tools in the image and use writable scratch for build output. No automatic host fallback is allowed.

## Requirements, feedback and evidence

`axiom spec spec.md` imports OpenSpec Requirement and Scenario headings, checkboxes and Spec Kit FR bullets. A JSON input must contain goal and criteria. This is a draft extractor, not a full spec parser. Review omitted prose. Heuristics flag placeholders, vague thresholds, event identity, concurrency and boundaries. Criterion zero is the goal. The suggested misinterpretations and counterexamples require human judgment. Placeholders block admission. Use `axiom graph --profile FILE` for local JSON-LD links between criteria, invariants and named checks. The graph contains requirements and paths. Treat it as private.

`axiom run JOB --control /absolute/control --request-id ticket-123` invokes the existing registered job mechanism. Add verification to the job to opt in. The CLI returns run_id, status and the controller summary. Use a new request ID for a new task. The registered goal must match the executor task or native baseline. Interactive v2 requests require the same goal, criteria and scope. Keep the existing direct adapter limit of one attempt. Native proposal mode and dynamic reviewer paths may change command fingerprints. For critical checks prefer a separate static external profile on the final candidate.

In a retryable job the controller replays **all** applicable gates on each new candidate. It exposes up to twelve recent operator-approved examples as HARNESS_COUNTEREXAMPLES. These are illustrative inputs linked to a failed gate. They are not extracted from private logs. Use synthetic data only. Failures, review and time limits can still stop a run. The independent `harness.synthesis.refine` helper supports finite CEGIS searches with trusted accepts/refute callbacks. Pass result.examples to child searches to preserve inherited cases. An inconclusive oracle must raise. Model-assisted repair provides no general proof of convergence.

Existing jobs without verification retain v1. Version 2 adds mode, admission, contract and verification digests, suite ID, per-attempt invariant results, approved examples and unverified_properties. The latter lists applicable rules lacking passing evidence. Other rejection reasons can still block acceptance. Never infer success from an empty list. A rejected run has no accepted SHA. A live user worktree stays on the separate checked path.

A v2 receipt includes engine_version, environment, suite_id, registry_sha256, verification_sha256, contract_sha256 and the candidate for each attempt. Checks retain raw result and normalized status. Exit 0 is passed, 1 is failed, 3 is unknown and other exits are error. Missing evidence is never a pass. The controller distinguishes not_run and not_applicable. The Docker runner can collapse a command failure into docker_check_failed. A gate may declare `example.observations` keyed by exit code, for example `{"exit_1": "duplicate"}`. Only the selected, operator-supplied observation is disclosed as actual. It is a mapping, not a captured execution trace. Keep all examples non-sensitive.

## CI, Multica and custom gates

The [POSIX CI wrapper](../../integrations/ci/verify.sh) runs verify followed by audit. Set AXIOM_BIN to the absolute installed command, CHECKOUT, OPERATOR_PROFILE, BASE_SHA, HEAD_SHA and PRIVATE_DIR to operator-controlled values. Run with `sh integrations/ci/verify.sh` from a trusted source. It intentionally has no host-trust option. Run the installed trusted binary from outside the checkout. Pin the base and head from trusted orchestration metadata. Fetch both commits first. Give the runner no deployment credentials. For example, in a shell step with a pre-provisioned isolated profile:

```sh
axiom verify --repo "$CHECKOUT" --base "$BASE_SHA" --candidate "$HEAD_SHA" \
  --profile "$OPERATOR_PROFILE" --output "$PRIVATE_DIR/run-$JOB_ID" > "$PRIVATE_DIR/receipt.json"
```

Only exit 0 and decision accepted for the **current** requested SHA allow promotion. Exit 1 means a failed decision, 2 indicates invalid invocation or input. Treat any other failure as blocking. Publish the status and SHA to the board, retain the receipt privately and recheck if head moves. No board credentials or network calls are required by the verifier.

The example uses pages = floor((n + k) / 4). It checks the smallest page count covering each n from 0 to 16 and mutates the offset through the other decimal digits. To add a formal gate use the same trusted Python argv prefix as minimal, followed by `"z3", "/absolute/path/to/z3"` or `"lean", "/absolute/path/to/lean"`. Add a distinct check name and invariant per obligation. The Z3 query asks whether any nonnegative count violates coverage or minimality. Only unsat passes. Lean 4 checks a generated theorem for that digit using omega. Both statements describe the formula, not arbitrary implementations.

See the [.NET gate adapter](../../integrations/dotnet/README.md). FsCheck properties can run through a trusted dotnet test project. For Stryker.NET configure a failure threshold and verify a nonempty report. For TLC use a pinned specification, configuration and state bounds. Wrap these tools as ordinary gates with absolute executables and enforce their result semantics in trusted code. These external suites are operator-supplied, not bundled or automatically installed.
