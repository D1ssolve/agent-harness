# Security policy

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's "Report a vulnerability"
(Security Advisories) on this repository. Do not open a public issue for a
security problem. Include the affected file or command, the steps to reproduce,
and the impact you observed. Expect an acknowledgement within a week.

## Scope

In scope:

- the MCP server and controller in `harness/` (path handling, worktree binding,
  consent checks, approvals, the tool allowlist passed to OmO);
- the Hermes integration in `integrations/hermes/`;
- the launchers `hermes` and `wtui-hermes.zsh`.

Out of scope: vulnerabilities in OmO or Hermes Agent themselves. Report those
to their maintainers.

## Data handling

The harness sends code and chat context to whichever model your OmO profile is
configured to use. Before the first run in a repository it asks for consent and
stores that consent per checkout and branch under `.runtime/control/`. Keep
`.runtime/` private: it holds the Hermes profile, controller state and run logs,
and it is excluded from git.

Never commit API keys or tokens. The repository ships a gitleaks configuration
and a pre-commit hook (see CONTRIBUTING.md).
