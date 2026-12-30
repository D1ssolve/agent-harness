# CommitVerdict

[Русский](README.ru.md) · [Documentation](docs/README.md) · [Architecture](ARCHITECTURE.md) · [Changes](CHANGELOG.md) · [MIT](LICENSE)

**Your coding agent says it is done. Verify the exact Git change before you merge.**

A green test report can miss a bug or a weakened acceptance check. CommitVerdict runs the operator's required checks and independent review against a commit or patch, then records which exact candidate passed or why verification stopped. It works without a model, with gates you control.

[CI](.github/workflows/ci.yml) · **1.0.1** · Python 3.11+ · Git · Linux and macOS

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
