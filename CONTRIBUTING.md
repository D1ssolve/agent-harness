# Contributing

## Setup

The harness uses only the Python standard library (3.11 or newer), Git, and the
build tools of the projects it checks. No install step is needed to run the
tests:

```sh
python3 -m unittest discover -s tests
```

A few tests need the interpreter of an installed Hermes and are skipped
otherwise. Go-based tests need `go` on `PATH`.

Enable the secret scan before your first commit:

```sh
pipx install pre-commit   # or: brew install pre-commit
pre-commit install
```

The hook runs [gitleaks](https://github.com/gitleaks/gitleaks) with
`.gitleaks.toml`. You can also scan the working tree directly:
`gitleaks detect --no-git --source .`.

## Changes

- Keep the package dependency-free; `pyproject.toml` declares no dependencies.
- Preserve existing profiles, approvals and acceptance tests. A change to
  `harness/omo` or `integrations/hermes` is deployed to an existing profile with
  `python3 -I harness/setup_hermes.py refresh-omo`.
- Add a test next to the existing ones for new behavior. Tests must not depend on
  timing luck or on a live model; use the fake OmO executable in
  `tests/test_omo_chat.py`.
- Do not commit absolute paths of your machine or anything under `.runtime/`.
- Record notable verification results in `docs/project/PROGRESS.md`.

By contributing you agree that your contribution is licensed under the MIT
License of this repository.
