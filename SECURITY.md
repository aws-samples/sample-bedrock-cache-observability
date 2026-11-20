# Security

## Reporting a vulnerability

Report potential security vulnerabilities privately through the
[AWS vulnerability reporting process](https://aws.amazon.com/security/vulnerability-reporting/).
Follow that page's instructions for submitting your report.

Do not disclose potential vulnerabilities in public issues, discussions, or pull
requests. Use the repository's issue tracker for ordinary bugs and feature requests.

## Using this sample

This is demonstration code for non-production use. Review the code and IAM
policies before running it with your credentials, and try it in a non-production
AWS account first. Assess security, data handling, and costs for your intended use.
The sample is provided "AS IS" under the [LICENSE](LICENSE).

Workspace and Tenant tags can be influenced by callers. The
[dimension validator and cardinality cap](README.md#dimension-cardinality-cap)
limit accepted identifiers and new tag values per processor execution
environment, retaining model aggregates on overflow. Cold starts and concurrent
environments admit independent sets; this is not an account-wide metric or
spending limit. Use trusted, stable metadata and enforce an approved tag set
at a trusted boundary when required. See the
[custom-metric billing and retention caveat](README.md#notes--caveats).

## Invocation logging and sensitive data

**Managed logging changes the account-wide Bedrock invocation logging setting
for the selected Region.** It captures full prompts and model responses from
supported calls, including traffic outside this workload and potentially
sensitive content. The manual enable-logging command has the same scope.
Tenant/workspace tags do not limit which calls are logged or isolate the stored
content. See the
[Bedrock invocation logging documentation](https://docs.aws.amazon.com/bedrock/latest/userguide/model-invocation-logging.html)
for supported calls and destinations.

The example configuration and `DeploymentConfig` default to
`logging_mode: "existing"`, which attaches to already configured logging without
changing its settings. Choose `managed` explicitly only after a data-handling
review with the account owner and the owners of all affected workloads:

- Review what prompts, responses, and metadata can contain, including customer
  data, personal information, secrets, and regulated content. Confirm that
  collecting and storing this data is permitted by customer agreements and
  privacy/security requirements, and approve the destination, readers,
  retention, and deletion process before enabling logging.
- Choose `log_retention_days` against your customer's retention policy. The
  default is 30 days; 1 day is available, with supported values 1, 7, 14, 30, 90,
  and 365. This setting applies to newly created log groups. Existing-mode
  invocation groups keep their current retention; have their owner review and
  configure it separately. Retention expiration is not immediate deletion.
- Restrict log-read access to approved operator roles with least-privilege IAM
  permissions on the required log groups/streams. Review `logs:GetLogEvents`,
  `logs:FilterLogEvents`, Logs Insights query permissions, and export permissions;
  broad CloudWatch Logs read access can expose other workloads' content. Also
  review subscription destinations and exported copies. A tenant tag or
  dashboard filter is not an access-control boundary.
- CloudWatch Logs encrypts data at rest by default. Consider a customer-managed
  KMS key when customer policy requires control over key access, lifecycle, or
  audit. Scope the key policy to the log group and required service/operator
  access. In managed mode, set `kms_key_arn` to an existing symmetric key in the
  deployment Region and configure its key policy before deploying. The stack
  imports the key and does not change its policy or lifecycle. In `existing`
  mode, use a preconfigured encrypted invocation log group and leave
  `kms_key_arn` null. Verify key permissions before attaching the monitor; the
  [CDK encryption guide](infra/README.md#customer-managed-encryption-for-invocation-logs)
  includes the regional CloudWatch Logs service-principal permissions.
  Associating a key affects newly ingested data, so configure encryption before
  collecting sensitive content. Preserve keys and decrypt permissions while
  retained log data still needs to be read, including after stack destruction.

Refer to the CloudWatch Logs guidance on
[retention](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/Working-with-log-groups-and-streams.html),
[IAM permissions](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/permissions-reference-cwl.html),
and [KMS encryption](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/encrypt-log-data-kms.html)
when reviewing those controls.

## Removing logged content

`cdk destroy` (including `scripts/deploy.sh destroy`) retains newly created log
groups, including the invocation log group and its full prompts and model
responses. Existing-mode logging and its group are untouched. Disabling Bedrock
logging stops future collection; it does not delete stored content.

Record the `InvocationLogGroupName` stack output before destroying the stack. If
the content should be removed, coordinate with its owner and affected workloads,
disable or redirect any remaining delivery, then explicitly delete the group:

```bash
aws logs delete-log-group --log-group-name INVOCATION_LOG_GROUP --region REGION --profile PROFILE
```

Use the actual group name and deployment Region/profile. This deletes all
streams and events in the group. Separately review S3 destinations, exports,
and downstream copies for deletion under the customer's policy. See
[Cleanup](README.md#cleanup) and the [CDK destroy guide](infra/README.md#destroy)
for the other retained resources.
