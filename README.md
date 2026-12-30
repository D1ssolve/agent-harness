# CommitVerdict

[Русский](README.ru.md) · [Documentation](docs/README.md) · [Architecture](ARCHITECTURE.md) · [Changes](CHANGELOG.md) · [MIT](LICENSE)

**The coding agent says “done.” CommitVerdict asks for evidence.**

An independent acceptance gate for Git commits and patches from any author or coding agent. Define the rules once, check the actual candidate, and keep a receipt for the exact accepted SHA. No LLM account is required to verify an existing change.

- **Protect acceptance criteria:** connect requirements to independent checks and a separate review, rather than accepting a green test report or an agent's assertion alone.
- **Fail closed:** an out-of-scope diff, failed required check, missing evidence or inconsistent receipt blocks acceptance.
- **Make the decision reproducible:** keep checks and approvals under operator control; audit the result against the expected input and policy.

```text
Operator: requirements + invariants + test policy + limits
                         |
Commit / patch  ------>  [Admission + scope check]
                         |
                         v
                  [Independent checks]
                         |
                  [Separate review]
                         |
                  [Evidence interlock] ---- reject ---> No accepted SHA
                         |
                         v
                  Accepted SHA + receipt ---> Audit ---> Your merge decision
```

The [P&ID-inspired engineering flow](docs/architecture/PID.md) documents the interlocks and controlled feedback loop. External `verify` is one attempt; registered jobs may retry only within their policy, rerunning the checks on the new candidate.

**1.2.0 release candidate (unpublished)** · Python 3.11+ · Git · Linux and macOS · [Evidence and previous verified snapshot](docs/project/PROGRESS.md)

## 60-second quickstart

Install the current preview into an isolated environment (requires [pipx](https://pipx.pypa.io/) and Git):

```sh
pipx install git+https://github.com/D1ssolve/commitverdict.git
commitverdict demo --summary
```

From a trusted checkout, you can instead run `python3 -m commitverdict demo --summary` directly. It needs no account, API key, model, Docker daemon or network after installation. For automation, use the default JSON output (`commitverdict demo`).

**What the demo shows:** a synthetic pagination fixture, not a live coding-agent run.

| Candidate | Visible test | Independent check | Verdict |
| --- | --- | --- | --- |
| Defect: offset 0 | pass | fails on a partial page | rejected |
| Fix: offset 3 | pass | pass | accepted, receipt audit consistent |

The visible test only checks eight items. The first candidate returns zero pages for one item. CommitVerdict records the rejected candidate and demonstrates the known fix under independent checks. The report shows the requested and accepted Git SHAs.

## Engineering methods in 1.2.0

| Method | What you actually get | Maturity |
| --- | --- | --- |
| P&ID and fail-closed v2 | Explicit stages, required gates, scoped diffs, audit bound to the candidate SHA | Core; merged 1.1.1 passed 43 CI checks; 1.2.0 consolidates isolation in Docker |
| SDD and invariants | Structured criteria, rule-to-check mappings, risk admission and approvals | Core; Markdown line coverage and strict coverage option; review required |
| Ontology / JSON-LD | A machine-readable graph of criteria, invariants and checks | Implemented export, not an inference engine |
| Logical-fallacy challenges | Ambiguity prompts and counter-scenarios for identity, concurrency, thresholds and other keyword categories | Expanded bounded heuristic; flags sources, not a general fallacy detector |
| Counterexample-guided synthesis (CEGIS) | A recursive, bounded staged search rechecks previous invariants; managed retries and reviewed registry drafts reuse examples | Tested on synthetic controls, not arbitrary program synthesis |
| Mutation and calibration | Known-defect/reference controls; operator-supplied mutation gates; .NET report adapters | Calibration implemented; real FsCheck/Stryker.NET scoped pilot passed |
| Z3 / Lean 4 | Optional solver/proof commands for the pagination formula | Real scoped Z3/Lean positive/negative calibration passed on 1.0.1; not general program proofs |
| Agent integration | Codex, Claude Code, OpenCode and optional local routes; separate profiles and evidence | Adapters implemented; generic stale-SHA board test; one scoped live Codex comparison, not a quality benchmark |

Read the [method-to-evidence guide](docs/guides/engineering-methods.md) for definitions, implementation boundaries and reproducible examples.

**Live evidence (1.1.0):** on a public wtui logging task, both runs produced the same correct patch; CommitVerdict recorded a verdict for its exact SHA. A separate known-bad control passed the visible check but was rejected by an independent invariant. The trial used Go/WASM, not native Go, and does not establish improved model quality. [Detailed evidence](docs/project/PROGRESS.md).

## Verify an existing PR or patch

Install CommitVerdict in your trusted runner rather than the incoming branch. With an external operator profile, local checkout containing the Git history, full base and candidate SHAs, and a new private output directory, run:

```sh
commitverdict preflight --profile "$OPERATOR_PROFILE"
commitverdict verify --profile "$OPERATOR_PROFILE" --repo "$CHECKOUT" \
  --base "$BASE_SHA" --candidate "$HEAD_SHA" --output "$RUN_DIR"
commitverdict audit --profile "$OPERATOR_PROFILE" --base "$BASE_SHA" \
  --candidate "$HEAD_SHA" --receipt "$RUN_DIR/receipt.json"
```

Use an isolated profile for untrusted code; do not grant host execution to pull requests. Start with the [running Git example](docs/project/VERIFICATION.md), then follow the [PR integration checklist](docs/project/PR.md). Verification is only as meaningful as the independent requirements and checks you configure.

## Choose your workflow

| I want to… | Start here |
| --- | --- |
| Check a commit or patch I already have | [Verify a change and audit its receipt](docs/project/VERIFICATION.md) |
| Define what must stay true | [Requirements, invariants and risk](docs/reference/policy.md) |
| Find out why a candidate failed | [Decisions and recovery](docs/reference/receipts.md) |
| Ask an executor to produce a change | [Registered jobs](docs/guides/jobs.md) · [Codex, Claude Code and OpenCode](docs/integrations/executors.md) |
| Block unverified changes in CI | [CI setup](docs/integrations/ci.md) · [.NET checks](integrations/dotnet/README.md) |
| Measure whether tests catch known defects | [Evaluation and calibration](docs/guides/evaluation.md) |
| Embed verification in an application | [Python API](docs/reference/python.md) |

## Install the command

Create a fresh virtual environment and install from the repository root.

```sh
python3 -m venv "$HOME/.venvs/commitverdict"
. "$HOME/.venvs/commitverdict/bin/activate"
python3 -m pip install .
commitverdict --version
commitverdict --help
```

The selected distribution name is `commitverdict`; a package-index release has not been published yet (see the [release checklist](docs/project/RELEASE.md)). After publication, the intended command is `pipx install commitverdict`. The public command is `commitverdict`. The [CLI reference](docs/reference/cli.md) also works with `python3 -m commitverdict`. The examples, CI wrapper and optional [Hermes integration](docs/integrations/hermes.md) live in the source checkout.

## Before using real code

Keep the profile, tests and approval records outside the incoming change. A Git worktree separates files but still shares the host. Use isolated checks for untrusted changes. `--trust-host` explicitly permits host execution. A receipt records what ran. It cannot certify the quality of a test or authenticate its own origin.

Only `accepted` with the expected SHA qualifies for promotion. Publication and merge are separate decisions. See [Security](SECURITY.md), [Contributing](CONTRIBUTING.md) and [Roadmap](docs/project/ROADMAP.md).
