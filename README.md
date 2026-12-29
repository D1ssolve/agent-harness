# Axiom

**Verify a change against explicit invariants, with or without a coding agent.** Run a registered workflow, submit an existing commit or patch, or compare controls offline. The controller checks a pinned candidate and returns a decision with evidence.

**1.0.0** · [Run a complete example](docs/project/VERIFICATION.md) · [P&ID](docs/architecture/PID.md) · [Example profile](examples/verification/pages.json) · [Release notes](CHANGELOG.md)

Run from a trusted checkout on Linux or macOS with Python 3.11+ and Git. The demo needs no API keys, Docker or agent account.

```sh
python3 -m axiom demo
python3 -m axiom evaluate interlocks
```

The demo rejects a plausible patch that loses the final partial page, passes a counterexample into the next search step, then verifies and audits the corrected commit. Look for `"passed": true`.

| Task | Command |
| --- | --- |
| Draft a contract from a requirements document | `axiom spec spec.md` |
| Check an operator policy and its dependencies | `axiom preflight --profile FILE` and `axiom graph --profile FILE` |
| Check a commit or Git patch from any tool | `axiom verify` |
| Validate a new check against a known defect and a reference | `axiom calibrate` |
| Check a private receipt against current inputs | `axiom audit` |
| Start a registered job or compare controls | `axiom run` and `axiom evaluate` |

Install with `python3 -m pip install .` inside a fresh virtual environment. Use `axiom` as the CLI. Read the [operator guide](docs/project/VERIFICATION.md) before running untrusted code. Existing jobs without verification produce v1 receipts. External verification uses v2.

## Optional agent integrations

**Current integration:** Hermes Agent as a chat interface and Oh My OpenAgent (OmO) as the native coding executor. A first registered Codex CLI adapter passed mock/controller tests and [one live public wtui task](docs/evaluations/codex-wtui-live.json) with independent Docker verification. Registered direct Claude Code and OpenCode V2 adapters are available for configured jobs; controller fixtures pass. [A live OpenCode/oMLX trial](docs/evaluations/opencode-omlx-wtui-live.json) completed but the independent Docker gate rejected the local-model patch; Claude live validation is pending. [Executor and workflow roadmap](docs/project/ROADMAP.md#executor-and-workflow-direction).

[![CI](https://github.com/D1ssolve/agent-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/D1ssolve/agent-harness/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776ab.svg)

English · [Русский](README.ru.md) · [Watch demo](#demo) · [Quick start](#quick-start-with-hermes) · [Architecture](ARCHITECTURE.md) · [Contributing](CONTRIBUTING.md)

## Demo

[![Watch the 40-second Axiom walkthrough: Hermes request, Docker verification, and accepted commit](docs/assets/agent-harness-demo-cover.jpg)](docs/assets/agent-harness-demo-ru.mp4?raw=true)

[Watch the 40-second walkthrough (Russian captions, MP4)](docs/assets/agent-harness-demo-ru.mp4?raw=true) · [Read the live cloud + Docker verification report](https://github.com/D1ssolve/agent-harness/blob/4bf7b30a99b8fc561b2092f17a9c78944e7ff352/docs/evaluations/cloud-docker-mvp.md)

## Lean workflow

[![Watch the lean engineering flow and the measured wtui pilot](docs/assets/agent-harness-lean-flow-cover.jpg)](docs/assets/agent-harness-lean-flow.mp4?raw=true)

![Hermes coordinates, OmO implements, the controller verifies](docs/assets/lean-flow.svg)

Prefer a bounded direct run without mandatory delegation; native delegation remains governed by the selected workflow and operator permissions. Retrieve skills only when needed and reserve additional model review for policy-driven checks. [Workflow and reproducible benchmark](docs/evaluations/lean-workflow.md) · [Pilot results](docs/evaluations/wtui-lean-benchmark.json). The latest cloud comparison is incomplete due to provider rate limiting; no end-to-end cost savings are claimed.

## What you get

- **Patch verification** — the controller can require builds, tests, and a separate review, then records which checks passed against an exact commit SHA.
- **Docker sandbox for verification:** in a registered cloud job, the model proposes a patch without tools; Docker checks a read-only copy of the candidate without network access. [Configure this mode](https://github.com/D1ssolve/agent-harness/blob/4bf7b30a99b8fc561b2092f17a9c78944e7ff352/docs/project/TASK_CONTRACT.md#проверки-предложения-в-docker-desktop).
- **Git worktree integration:** work in a selected checkout or use a separate copy for isolated acceptance. In a selected worktree, `checked` reports what ran; it does not imply an `accepted` commit.

Your working interface is the [Hermes Agent](https://github.com/NousResearch/hermes-agent) chat. Hermes keeps memory across sessions and sends every text request, including its background experience review, to the `omo-native` model provider. The provider talks to [OmO](https://github.com/code-yeongyu/oh-my-openagent) over local RPC, and OmO picks the cloud model and credentials from its own profile. Hermes needs no API key of its own.

Engineering work goes through an MCP server (`harness/server.py`) that runs OmO in a working copy and then runs build, tests and review **outside** the model process. The model proposes a change; the controller decides whether it is accepted.

```text
You → Hermes (chat + memory + skills)
       ├─ answer or experience review → omo-native → OmO RPC → model from the OmO profile
       └─ engineering task → omo_engineer → OmO in a working copy
                                    ↓
                          build → tests → review
                                    ↓
                          status and SHA → Hermes → you
```

## Prerequisites for Hermes and OmO

- macOS or Linux (the controller uses POSIX `flock` and process groups).
- Python 3.11+ (Hermes v0.23.6 itself supports 3.11–3.14) and Git.
- [OmO](https://github.com/code-yeongyu/oh-my-openagent) installed and signed in by you. OmO is distributed under the Sustainable Use License and is **not** part of this repository; see [NOTICE](NOTICE).
- Hermes Agent v0.23.6: either an existing install, or `python3 -I harness/setup_hermes.py install`, which clones the pinned release into `.runtime/`.
- Optional: [Serena](https://github.com/oraios/serena) in `~/.omo/agent/mcp.json` for symbol-level code navigation in engineering runs; `go` / `dotnet` for the matching checks.

The package itself has no third-party dependencies.

## Quick start with Hermes

```sh
git clone https://github.com/D1ssolve/agent-harness.git ~/dev/axiom
cd ~/dev/axiom
python3 -I harness/setup_hermes.py connect-omo   # private Hermes profile in .runtime/
./hermes
```

`connect-omo` installs the bundled provider, skills and `/omo` commands into the private profile and backs up its config before any change. To prepare the sample project used below, run `python3 harness/controller/demo.py --name omo-demo --allow-native` once.

1. Tell the chat: "Remember a rule for my Go projects: report the test command and its result."
2. Open a new session with `/new` and ask "What do I want to see in Go reports?" Hermes injects the saved memory (`.runtime/hermes-home/memories/MEMORY.md`).
3. For an engineering task: "Hand OmO a task in project omo-demo. Fix Sum in calc.go, keep the signature, wait for the checks and report the result." Success is status `accepted` plus the candidate SHA.
4. Memory and skills belong to this project's profile. Ask Hermes to remember a rule or turn a repeatable procedure into a skill; automatic background review is off by default in new lean profiles (existing operator choices remain), and `/refine` reviews the current conversation on request.

OmO receives the dialogue with Hermes' system context, saved memory, tool descriptions and tool results. With a cloud model in OmO, that context goes to its provider; limits and cost belong to your OmO account.

The plain chat uses an OmO session without file tools. An engineering call gives OmO `read`/`edit`/`write` in its working copy and, when Serena is configured in `~/.omo/agent/mcp.json`, Serena's read-only tools (`find_symbol`, `find_referencing_symbols`, `get_symbols_overview`, `search_for_pattern`, `get_diagnostics_for_file`) via `tool_search`. The controller runs builds and tests. User extension and skill discovery is disabled; OmO's own package provides the built-in commands and skills exposed through the engineering MCP. A permission request from OmO itself fails the task.

## One command in any repository

To make `hermes` open the chat from any folder in Terminal and IDE terminals, run once in zsh:

```zsh
source ~/dev/axiom/wtui-hermes.zsh --install
```

This defines the function now and appends a loader to `.zshrc` (backing it up first). Use `hermes` for a new chat or `hermes --continue` to resume. Service subcommands such as `hermes doctor` call the installed CLI.

The working copy is chosen from the current folder:

| Where `hermes` runs | Binding | Consent refused |
|---|---|---|
| a git repository or subfolder | the repository root (`git rev-parse --show-toplevel`) | plain chat with registered projects |
| outside git, or a submodule | none | — |
| a layout claimed by a workspace extension | the checkout the extension selects | as the extension defines |

The chat header shows the path and branch. On first use, confirm that the OmO model may process this working copy; the choice is stored per checkout and branch in the controller's private directory. Scripts can pass `--allow-omo-context`. Without consent the registered projects (e.g. `omo-demo`) stay available. With `--worktree`, Hermes creates its own worktree without a binding.

Then say "Continue the current task, taking my uncommitted edits into account." Hermes hands it to OmO directly in the bound working copy; changes are immediately visible in your IDE. direct, goal and ultrawork modes are available there; cancellation or failure leaves edits in place.

After the run the controller checks the working copy: whitespace errors in staged and unstaged diffs, Go build and test when `go.mod` is at the root, .NET build and test (no restore) for a root solution or C# project. `checked` lists the checks that actually ran. Independent review, acceptance by SHA and automatic rollback belong to isolated jobs; commits stay with you.

## OmO modes from Hermes

Say "For omo-demo pick an OmO mode, fix Sum and verify" or "Use goal for this task in omo-demo". Hermes fetches modes through `omo_workflows` and chooses by goal and project permissions. Manual check: `python3 -I harness/server.py .runtime/control --call omo_workflows omo-demo`.

| Request | Mode |
|---|---|
| Small concrete edit | direct |
| Measurable goal with follow-up turns | /goal |
| Complex implementation | $ultrawork |
| Explicit written plan | $ulw-plan |
| Execute an approved plan | $ulw-execute |
| Milestones with evidence | $ulw-loop |
| Research or a graph of dependent work | $ulw-research or $mass-ulw |

The sample project allows the first three. The others need extra tools that the operator grants per mode in `native_workflow_tools` (e.g. `"mass-ulw": ["workflow"]`). Delegation may call additional models, and `bash`/`eval` give code your user's permissions. For ulw-execute also pass `plan`, the basename of `.omo/plans/<plan>.md` in the base commit.

In a bound worktree, run `hermes --omo-workflows=ulw-plan,ulw-execute,mass-ulw` once to allow those modes for the branch; `--omo-workflows=none` revokes them.

## Dialogue with OmO

| Event | What Hermes does |
|---|---|
| New task | Classifies intent, calls `omo_workflows`, sends `omo_engineer` with the same `intent`, keeps `run_id`. |
| OmO asks a structured question | `omo_wait` returns text and options; Hermes asks you via `clarify` and forwards the reply with `omo_answer`. |
| OmO finished a turn and waits | Your reply goes back through `omo_resume`; process and working copy stay the same. |
| Work is ready | Hermes calls `omo_finish`, waits for the status and reports the SHA on `accepted`. |

With `intent` the session stays open between turns by default (`keep_open=false` for a single shot). Answers must arrive before the question or turn `deadline`. [Design and limits](docs/adr/0004-interactive-rpc.md)

### Chat commands

Restart the chat after setup so Hermes discovers them. To update the provider, skills and commands of an existing profile without rewriting its YAML, run `python3 -I harness/setup_hermes.py refresh-omo`.

| Command | Action |
|---|---|
| `/omo list [page]` | 15 engineering runs per page; in a bound worktree, those of this worktree and branch. |
| `/omo status <ID>` | State, time of the last event, pending question or pause text. |
| `/omo resume <ID> [message]` | Select a run for this chat, or send a message to an idle session. |
| `/omo finish <ID>` | Send the idle result to external checks. |
| `/omo_new [--workflow M] [--plan P] <task>` | Start a new interactive task (add `--project omo-demo` outside a bound repo). Without text, cancels the selected run. |

## User extensions

Personal workflows live outside this repository as extensions: a directory with an `extension.json` manifest. Register one or more with

```sh
python3 -I harness/setup_hermes.py extension /path/to/extension [...]
```

The command backs up the profile config, records the directories in `.runtime/extensions.json`, seeds missing skills, links and enables Hermes plugins, and registers MCP servers through `hermes config set`. Manifest fields:

| Field | Effect |
|---|---|
| `workspace`, `strict`, `label` | A Python file with `select(path)` returning a checkout root or `None`; asked before the repository binding. `strict` makes a refused consent abort the chat and forbids `--worktree`. |
| `toolsets` | Added to `hermes chat --toolsets`. |
| `skills` | `{"category/name": "dir with SKILL.md"}`, installed when absent. |
| `plugins` | `{"name": "Hermes plugin dir"}`, linked into the profile and enabled. |
| `mcp_servers` | `{"name": {"script": "...", "env": ["VAR"]}}`, run as `python -I script <control>` with `HARNESS_ROOT` and the listed variables. |

Extensions may use `harness.workspace` (`binding`, `select_workspace`, `session_binding`, `scope_dir`) and `harness.server.verified_run`. The author's extensions for wtui task folders and a career profile (LinkedIn drafts, achievement capture) live in a separate `agent-harness-extensions` repository.

## Controller demo without a model

```sh
python3 -I harness/server.py .runtime/control --call omo_health
run_id=$(python3 -I harness/server.py .runtime/control --call job_start demo | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
python3 -I harness/server.py .runtime/control --call job_status "$run_id"
```

Repeat `job_status` until the run settles; an accepted run's `worktree` points at a clean checkout. `job_cancel` and `job_resume` take the same UUID. Over MCP, pass `request_id` to deduplicate after a dropped connection. On a fresh install create the demo once with `python3 harness/controller/demo.py --control .runtime/control`.

```sh
python3 -m unittest discover -s tests -v
```

## Routing to other models

For an OpenAI-compatible server set `model.url` (with `/v1`) and the exact `model.id`:

```json
{"model":{"url":"http://192.168.1.10:8000/v1","id":"served-model-id"}}
```

`python3 harness/controller/demo.py --name local-demo --local-config /path/to/local.json` registers a separate model job; add `--cloud-config` for hybrid. A key, if needed, lives in `model.key_file`. The order of `routes` defines escalation; the reviewer runs in a separate process. `max_attempts`, `step_seconds`, `total_seconds` and optional `max_cost_usd` bound a job; history is in `.runtime/control/runs/<run_id>/run/state.json`.

## Repository layout

```text
hermes, wtui-hermes.zsh      entry points: Hermes chat and the zsh function
harness/                     Python package, standard library only
  server.py                  stdio MCP "engineering": omo_*, job_*
  setup_hermes.py            Hermes profile setup, connect-omo, extensions, chat launcher
  workspace.py               binding to a repository checkout, consent
  controller/                job loop: loop, live_worktree, worker, native_task, demo
  omo/                       OmO RPC client: native, omo_chat, chat_bridge, dialogue, workflows
integrations/hermes/         what is installed into the Hermes profile
  model-providers/omo-native model provider (copied together with harness/omo)
  plugins/omo-sessions       /omo chat commands
  skills/                    omo-delegate
tests/                       unittest, no live model
docs/                        adr/, evaluations/, research/, project/
.runtime/                    Hermes profile, controller state and runs (not in git)
```

## Further reading

- [Architecture and isolation boundaries](ARCHITECTURE.md)
- [Progress log](docs/project/PROGRESS.md) and [acceptance criteria](docs/project/PLAN.md)
- [RPC transport decision](docs/adr/0001-session-transport.md), [Hermes over OmO](docs/adr/0002-hermes-over-omo.md)
- [Security policy](SECURITY.md), [contributing](CONTRIBUTING.md)

Project documents under `docs/` are written in Russian.

## License

MIT, see [LICENSE](LICENSE). Third-party components are described in [NOTICE](NOTICE).
