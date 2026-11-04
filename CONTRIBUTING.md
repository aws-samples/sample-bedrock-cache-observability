# Contributing

Thanks for your interest in contributing. This document explains how to propose
changes to this repository.

## Reporting issues

Use the repository's issue tracker to report bugs or request enhancements.
Before opening a new issue, search existing issues to avoid duplicates. A good
report includes:

- The behavior you observed and the behavior you expected.
- Steps to reproduce, including the AWS Region and the models involved.
- Relevant log output, with any account IDs, credentials, or customer data removed.

## Submitting changes

1. Create a branch from `main` for your change.
2. Make your change, and keep it focused on a single topic.
3. Run the unit tests locally (they need no AWS access):

   ```bash
   python test_bedrock_log_processor.py
   python test_dashboard_generator.py
   ```

4. Open a merge request against `main` with a clear description of what changed
   and why.

## Guidelines

- Keep the solution asynchronous and log-based. It must not add code to the
  model-invocation request path.
- Don't commit secrets, real account IDs, or customer data. The IAM policy files
  use `ACCOUNT_ID` and `REGION` placeholders; keep them that way.
- Match the existing style, and update the README when behavior changes.

## Security

If you discover a potential security issue, do not open a public issue. Report
it through your organization's security reporting process.

## License

By contributing, you agree that your contributions are licensed under the terms
in the [LICENSE](LICENSE) file.
