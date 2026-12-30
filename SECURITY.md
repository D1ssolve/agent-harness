# CommitVerdict security policy

## Report a vulnerability

Please report vulnerabilities privately through GitHub’s **Report a vulnerability** feature on this repository. Avoid public issues for sensitive reports. Include the affected version, file or command, a minimal reproduction and the observed impact. Remove credentials, private code and identifying details. Expect an acknowledgement within a week.

Scope includes CommitVerdict’s CLI, profile and receipt handling, controller, executor adapters, MCP server, isolation boundaries, bundled integrations and launchers. Report issues in third-party tools themselves to their maintainers.

## Operate the verifier

- **Policy.** Profiles contain commands. Protect the profile, registry, test suite, reviewer and runner image independently of incoming changes. Do not let a candidate select its own tools or approval digest.
- **Execution.** A worktree is a separate checkout on the same host. `--trust-host` permits commands to run there. Use an appropriately restricted disposable runner and [isolated checks](docs/integrations/ci.md) for untrusted input. Do not grant deployment credentials to verification jobs.
- **Evidence.** Keep output directories private. A receipt can expose paths, examples and review details. [Audit](docs/reference/receipts.md) checks consistency against an expected input. It does not verify the producer’s identity or replace a trusted artifact channel.
- **Models.** The external verifier starts no coding agent. Operator commands and configured executors determine what leaves the machine. Approve the exact provider and data before dispatch. Dedicated adapter homes and CLI permissions alone cannot guarantee host isolation.
- **Local state.** Keep `.runtime/`, private control directories and retained clones out of version control. A connected Hermes profile can send conversation, memory and tool results to its configured provider. Binding consent for a checkout and branch does not apply to every execution path.

[Contributing](CONTRIBUTING.md) · [Architecture](ARCHITECTURE.md) · [Operator reference](docs/reference/policy.md)
