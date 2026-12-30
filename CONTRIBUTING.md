# Contributing to CommitVerdict

[Documentation](docs/README.md) · [Architecture](ARCHITECTURE.md) · [Security](SECURITY.md)

## Develop locally

Use a trusted Git checkout with Python 3.11+ on Linux or macOS. The runtime has no third-party Python dependencies. Use a fresh virtual environment for packaging. Keep local environments, credentials, generated receipts and private profiles out of version control.

```sh
python3 -m commitverdict demo
python3 -m unittest discover -s tests -v
```

Install the Go SDK for Go fixtures. Some tests require Hermes or Docker. Read skip reasons. The [CI workflow](.github/workflows/ci.yml) also runs dedicated real Docker isolation and Go evidence jobs. A skipped test is not a passing integration test.

Enable the repository secret scan before committing.

```sh
pipx install pre-commit
pre-commit install
```

The hook uses [.gitleaks.toml](.gitleaks.toml). Never commit local tokens, private model content, approval records or `.runtime/`.

## Change checklist

- Add deterministic tests for changed behaviour, including refusal and recovery where appropriate. Use fixtures for adapters. Live calls need separate authorisation for the provider and context.
- Preserve operator profiles and independent checks. Review approval invalidation when changing engine versions, policy fields or gate commands.
- Keep [English](README.md) and [Russian](README.ru.md) entry points aligned. Put runnable examples in [guides](docs/README.md), field definitions in the reference and historical results in [release evidence](docs/project/PROGRESS.md).
- Run `python3 -m unittest discover -s tests -p test_documentation.py -v` for documentation changes. This executes the trusted temporary Git walkthrough. Review shell blocks before running a contributor's changes.
- Add a decision record for architecture changes. Record changes in [CHANGELOG.md](CHANGELOG.md) and update [the roadmap](docs/project/ROADMAP.md) when scope changes.
- For changes to bundled Hermes integration files, see [profile refresh](docs/integrations/hermes.md). Updating a checkout alone does not update an installed private profile.

Contributions are licensed under the repository’s [MIT license](LICENSE). See [NOTICE](NOTICE) for separately installed tools.
