# Axiom

[Русский](README.ru.md) · [Documentation](docs/README.md) · [Architecture](ARCHITECTURE.md) · [Changes](CHANGELOG.md) · [MIT](LICENSE)

**Verify a Git change against rules you control.** Give Axiom a commit or patch from a developer or coding agent. It checks which files changed, runs the required tests and a separate review, and records a decision for that exact candidate. Output includes the accepted commit ID or the reason verification stopped.

[![CI](https://github.com/D1ssolve/agent-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/D1ssolve/agent-harness/actions/workflows/ci.yml) **1.0.0** · Python 3.11+ · Git · Linux and macOS

## Try it offline

From a trusted checkout, run the demo with Python and Git. It needs no account, model, Docker daemon or network.

```sh
git clone https://github.com/D1ssolve/agent-harness.git axiom
cd axiom
python3 -m axiom demo
```

The first formula fits eight items on two pages. It also fits **one item on zero pages**. The visible test misses that error. An independent check rejects the change and supplies the input `1`. The search skips two more invalid offsets and tests the fix. Look for `"passed": true` and `"audit": "consistent"` in the last trial.

## Choose your workflow

| I want to… | Start here |
| --- | --- |
| Check a commit or patch I already have | [Verify a change and audit its receipt](docs/project/VERIFICATION.md) |
| Define what must stay true | [Requirements, invariants and risk](docs/reference/policy.md) |
| Find out why a candidate failed | [Decisions and recovery](docs/reference/receipts.md) |
| Ask an executor to produce a change | [Registered jobs](docs/guides/jobs.md) · [Codex, Claude Code and OpenCode](docs/integrations/executors.md) |
| Block unverified changes in CI | [CI setup](docs/integrations/ci.md) · [.NET checks](integrations/dotnet/README.md) |
| Measure whether tests catch known defects | [Evaluation and calibration](docs/guides/evaluation.md) |

## Install the command

Create a fresh virtual environment and install from the repository root.

```sh
python3 -m venv "$HOME/.venvs/axiom"
. "$HOME/.venvs/axiom/bin/activate"
python3 -m pip install .
axiom --version
axiom --help
```

The distribution is `axiom-engineering`. The public command is `axiom`. The [CLI reference](docs/reference/cli.md) also works with `python3 -m axiom`. The examples, CI wrapper and optional [Hermes integration](docs/integrations/hermes.md) live in the source checkout.

## Before using real code

Keep the profile, tests and approval records outside the incoming change. A Git worktree separates files but still shares the host. Use isolated checks for untrusted changes. `--trust-host` explicitly permits host execution. A receipt records what ran. It cannot certify the quality of a test or authenticate its own origin.

Only `accepted` with the expected SHA qualifies for promotion. Publication and merge are separate decisions. See [Security](SECURITY.md), [Contributing](CONTRIBUTING.md) and [Roadmap](docs/project/ROADMAP.md).
