# Axiom 0.2.0 · Verification guide

Axiom accepts a particular change against operator-defined rules. A successful run is evidence for those rules only. The caller owns publication and merge. See the [flow and interlocks](../architecture/PID.md).

## Start offline

Use Python 3.11+ and Git on Linux or macOS. From a trusted checkout run `python3 -m harness` or install the checkout in a fresh virtual environment with `python3 -m pip install .`. The distribution is `axiom-agent-harness`. The commands `axiom` and `harness` share an entry point. The import package stays `harness`. Avoid mixing old and new distributions in one environment.

```sh
python3 -m harness --version
python3 -m harness evaluate interlocks > /tmp/axiom-controls.json
python3 -m harness preflight --profile examples/verification/pages.json --trust-host
python3 -m harness graph --profile examples/verification/pages.json --trust-host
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
python3 -m harness verify --profile "$work/profile.json" --trust-host \
  --repo "$repo" --base "$base" --candidate "$sha" --output "$work/first"
git -C "$repo" diff --binary "$base" "$sha" > "$work/update.patch"
python3 -m harness verify --profile "$work/profile.json" --trust-host \
  --repo "$repo" --base "$base" --patch "$work/update.patch" --output "$work/second"
```

Use full lowercase commit IDs present in the local Git object store. The candidate must descend from the base. A patch of up to 8 MiB is applied to the pinned base and committed privately. Its accepted SHA belongs to the private clone. The original checkout stays untouched. Each output directory must be new and disjoint from the source. Keep it private and retain it to keep the candidate. Inspect `run/state.json` and `run/accepted-1` after success.

## Operator contract

Start with [pages.json](../../examples/verification/pages.json). Store the profile outside the target repository, on trusted storage. Never load policy, tools, test expectations or approvals from an incoming patch. External profiles allow literal allowed_paths, gates, optional conditional_gates with paths, reviewer, verification, isolation, runtimes, docker_verifier, step_seconds and total_seconds. Commands take an absolute executable followed by arguments. Success requires exit code zero. Set a nonzero exit on missing tests or inconclusive results. Default external deadlines are 60 seconds per step and 300 seconds total.

* **standard** requires a goal, unique criteria, a nonempty invariant registry and named checks. Each invariant has a unique id and a check. Optional paths select a subset of allowed files. Conditional gates must cover that subset. A missing criterion index makes the rule apply to the whole specification.
* **advanced** additionally requires operator-reviewed alternative interpretations, scenarios and a resolution of `resolved`. Each criterion must be covered through a reviewed invariant with a one-based criterion index. The review binds to spec_sha256. Editing the specification invalidates it.
* **critical** also requires isolation, suite_id and the approval_sha256 reported by preflight. Review all commands, scope, suite and policy before storing this value. A digest detects drift. It provides no authentication. Protect the profile from changes, pin suite contents separately and keep the approval record outside the candidate. A changed command requires renewed review.

The maximum declared risk across the whole registered scope applies before execution. A task cannot lower it. For untrusted changes use a disposable host and an operator-provisioned `isolation: docker` profile with docker_verifier containing context and immutable image_id, or Linux `bwrap` with approved runtime mounts. Docker external checks and review see a read-only copy without .git. Include trusted tools in the image and use writable scratch for build output. No automatic host fallback is allowed.

## Requirements, feedback and evidence

`axiom spec spec.md` imports OpenSpec Requirement and Scenario headings, checkboxes and Spec Kit FR bullets. A JSON input must contain goal and criteria. This is a draft extractor, not a full spec parser. Review omitted prose. Heuristics flag placeholders, vague thresholds, event identity, concurrency and boundaries. Criterion zero is the goal. The suggested misinterpretations and counterexamples require human judgment. Placeholders block admission. Use `axiom graph --profile FILE` for local JSON-LD links between criteria, invariants and named checks. The graph contains requirements and paths. Treat it as private.

`axiom run JOB --control /absolute/control --request-id ticket-123` invokes the existing registered job mechanism. Add verification to the job to opt in. The CLI returns run_id, status and the controller summary. Use a new request ID for a new task. The registered goal must match the executor task or native baseline. Interactive v2 requests require the same goal, criteria and scope. Keep the existing direct adapter limit of one attempt. Native proposal mode and dynamic reviewer paths may change command fingerprints. For critical checks prefer a separate static external profile on the final candidate.

In a retryable job the controller replays **all** applicable gates on each new candidate. It exposes up to twelve recent operator-approved examples as HARNESS_COUNTEREXAMPLES. These are illustrative inputs linked to a failed gate. They are not extracted from private logs. Use synthetic data only. Failures, review and time limits can still stop a run. The independent `harness.synthesis.refine` helper supports finite CEGIS searches with trusted accepts/refute callbacks. Pass result.examples to child searches to preserve inherited cases. An inconclusive oracle must raise. Model-assisted repair provides no general proof of convergence.

Existing jobs without verification retain v1. Version 2 adds mode, admission, contract and verification digests, suite ID, per-attempt invariant results, approved examples and unverified_properties. The latter lists applicable rules lacking passing evidence. Other rejection reasons can still block acceptance. Never infer success from an empty list. A rejected run has no accepted SHA. A live user worktree stays on the separate checked path.

## CI, Multica and custom gates

Run the installed trusted binary from outside the checkout. Pin the base and head from trusted orchestration metadata. Fetch both commits first. Give the runner no deployment credentials. For example, in a shell step with a pre-provisioned isolated profile:

```sh
axiom verify --repo "$CHECKOUT" --base "$BASE_SHA" --candidate "$HEAD_SHA" \
  --profile "$OPERATOR_PROFILE" --output "$PRIVATE_DIR/run-$JOB_ID" > "$PRIVATE_DIR/receipt.json"
```

Only exit 0 and decision accepted for the **current** requested SHA allow promotion. Exit 1 means a failed decision, 2 indicates invalid invocation or input. Treat any other failure as blocking. Publish the status and SHA to the board, retain the receipt privately and recheck if head moves. No board credentials or network calls are required by the verifier.

The example uses pages = floor((n + k) / 4). It checks the smallest page count covering each n from 0 to 16 and mutates the offset through the other decimal digits. To add a formal gate use the same trusted Python argv prefix as minimal, followed by `"z3", "/absolute/path/to/z3"` or `"lean", "/absolute/path/to/lean"`. Add a distinct check name and invariant per obligation. The Z3 query asks whether any nonnegative count violates coverage or minimality. Only unsat passes. Lean 4 checks a generated theorem for that digit using omega. Both statements describe the formula, not arbitrary implementations.

FsCheck properties can run through a trusted dotnet test project. For Stryker.NET configure a failure threshold and verify a nonempty report. For TLC use a pinned specification, configuration and state bounds. Wrap these tools as ordinary gates with absolute executables and enforce their result semantics in trusted code. These external suites are operator-supplied, not bundled or automatically installed.
