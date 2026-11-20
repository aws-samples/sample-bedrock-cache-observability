# Contributing

Thanks for your interest in contributing. This document explains how to propose
changes to this repository.

## Code of conduct

Contributors must follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Reporting issues

Use the repository's issue tracker to report bugs or request enhancements.
Before opening a new issue, search existing issues to avoid duplicates. A good
report includes:

- The behavior you observed and the behavior you expected.
- Steps to reproduce, including the AWS Region and the models involved.
- Relevant log output, with any account IDs, credentials, or customer data removed.

## Submitting changes

1. Create a branch from `main` for your change.
2. Set up a local environment from the repository root:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   python -m pip install -e ".[dev]"
   ```

   For infrastructure changes, install `".[dev,infra]"` and run
   `npm ci --prefix infra` to install the pinned CDK CLI.

3. Make your change, and keep it focused on a single topic.
4. Run the unit tests locally (they need no AWS access):

   ```bash
   python -m pytest
   ```

5. Open a merge request against `main` with a clear description of what changed
   and why.

## Guidelines

- Keep the solution asynchronous and log-based. It must not add code to the
  model-invocation request path.
- Don't commit secrets, real account IDs, or customer data. The IAM policy files
  use `ACCOUNT_ID`, `REGION`, and `DASHBOARD_NAME` placeholders; keep them that way.
- Put runtime code in `src/bedrock_cache_monitor/`, unit tests in `tests/`,
  operational helpers in `scripts/`, and IAM policies in `policies/`.
- Put CDK resources and deployment-only handlers in `infra/`, and pipeline
  integration/smoke tests in `tests/integration/`.
- Run infrastructure and SDK integration tests locally for deployment changes.
  Live AWS smoke tests require the explicit flags documented in `infra/README.md`.
- Keep generated deployment archives in `dist/`; it is ignored by Git.
- Match the existing style, and update the README when behavior changes.

## Security

If you discover a potential security issue, do not open a public issue. Report
it privately using the [security reporting instructions](SECURITY.md).

## License

By contributing, you agree that your contributions are licensed under the terms
in the [LICENSE](LICENSE) file.
