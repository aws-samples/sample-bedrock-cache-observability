# CDK deployment

This Python CDK application creates the processor and dashboard-generator
Lambdas, IAM permissions, a CloudWatch Logs subscription, an EventBridge
refresh schedule, and optional alarms/SNS notifications. It packages `src/`
directly, preserving the `bedrock_cache_monitor` package and its Lambda handlers.
Deployment-only Lambda helpers handle Bedrock logging and the dashboard lifecycle.

## Install and preview

Use Python 3.11+, a Node.js version supported by the AWS CDK, npm, and AWS
credentials for your target account.

The deploying identity needs CDK bootstrap/deployment permissions, including
CloudFormation and bootstrap asset access, and permission to create the resources
in this stack. Managed mode also requires the Bedrock invocation-logging APIs
and permission to pass the logging role.

From the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,infra]'
npm ci --prefix infra
cp infra/config.example.json infra/config.local.json
```

Edit `infra/config.local.json`, then preview:

```bash
scripts/deploy.sh synth --config infra/config.local.json --region us-east-2 --profile sandbox
scripts/deploy.sh diff --config infra/config.local.json --region us-east-2 --profile sandbox
```

Python CDK dependencies are pinned in `pyproject.toml`; the compatible CLI is
pinned in `infra/package.json` and `infra/package-lock.json`. The wrapper uses
this local CLI, so a global installation is unnecessary.

## Logging ownership

Choose the mode before the first deployment:

| Mode | Configuration | Behavior |
|------|---------------|----------|
| `managed` | Explicitly set `logging_mode` to `managed` after the data-handling review below. Leave `log_group_name` null to create `/aws/bedrock/<stack-name>/invocations`. | Creates the logging role and group, enables text delivery, and disables image, embedding, video, and audio delivery. Refuses to replace an existing, different Bedrock logging configuration. |
| `existing` | The supplied example uses this mode. Set `log_group_name` to the group already receiving Bedrock invocation logs. | Verifies that text delivery is enabled for that group, adds the subscription, and leaves the logging configuration and logging role untouched. |

The JSON example and the application without a configuration file both default
to `existing` mode. A null `log_group_name` uses `/aws/bedrock/invocations` in
that mode. It does not enable logging implicitly.

**Managed mode changes the account-wide Bedrock invocation logging setting for
the selected Region.** Logs capture full prompts and model responses from
supported calls, including traffic outside this workload and potentially
sensitive content. Complete the
[data-handling review](../SECURITY.md#invocation-logging-and-sensitive-data)
before enabling it: approve collection, retention, log-read access, and whether
a customer-managed KMS key is needed.

Use `existing` mode when an account already has logging configured; it preserves
existing S3 destinations and other delivery settings. Review that group's
retention, readers, and encryption with its owner. The log group must have room
for another subscription filter.

The subscription forwards only JSON events whose top-level `schemaType` equals
`ModelInvocationLog`. It excludes unrelated events from processor delivery,
but **does not redact or reduce the content stored in the invocation log
group**: full prompts and model responses still require the data-handling
review above.

Use different stack names and metrics namespaces for parallel installations.
Explicit resource names from the manual instructions are not adopted by the
stack. The dashboard name includes the stack name and Region to avoid collisions
across Regions.

When migrating a manual installation, avoid leaving two processors subscribed
to the same logs and publishing to the same namespace: request and token counts
would be duplicated. Use a separate namespace for parallel verification, then
retire the old processor subscription when switching over.

`logging_mode` cannot be changed on an existing stack. Managed-mode updates
refuse to overwrite logging settings modified outside the stack.

## Bootstrap, deploy, and update

Bootstrap once for each target account/Region:

```bash
scripts/deploy.sh bootstrap --config infra/config.local.json --region us-east-2 --profile sandbox
scripts/deploy.sh deploy --config infra/config.local.json --region us-east-2 --profile sandbox
```

Repeat `diff` and `deploy` with the same stack name, account, Region, and
configuration file to update code or configuration. To change the stack name,
add `--stack-name MyCacheMonitor` consistently to these commands.

The wrapper uses `.venv/bin/python` and runs from the repository root even when
called elsewhere. Set `CDK_PYTHON` to another Python interpreter if needed, or
`CDK_CLI` to another compatible CLI executable. Pass additional CDK options
after `--`, for example:

```bash
scripts/deploy.sh deploy --config infra/config.local.json --region us-east-2 \
  --profile sandbox -- --outputs-file dist/stack-outputs.json
```

Create `dist/` before requesting that output file.

The stack outputs the Lambda names, invocation log group, dashboard name,
metrics namespace, metadata keys, logging mode, refresh rule, and optional SNS
topic ARN. Deployment invokes the generator once, and code/configuration updates
invoke it again. If no metrics exist yet, the dashboard shows a waiting message
until a scheduled refresh discovers them. The generator owns its body, so
infrastructure updates preserve the generated charts.

## Configuration

| Key | Default | Meaning |
|-----|---------|---------|
| `logging_mode` | `existing` | `managed` or `existing`, as described above; the JSON example also uses `existing`. |
| `log_group_name` | null | Managed: derive a name from the stack. Existing: `/aws/bedrock/invocations`. |
| `kms_key_arn` | null | Optional existing customer-managed KMS key ARN for the managed invocation log group. Key IDs and alias ARNs are rejected. Requires `managed` mode; existing-group encryption is configured separately by its owner. |
| `metrics_namespace` | `Bedrock/PromptCaching` | Shared by the processor, generator, and stack alarms. Use a separate namespace for smoke stacks. Allows letters, digits, `_`, `.`, `/`, and `-`, up to 255 characters; `AWS/` is reserved. |
| `workspace_metadata_key` | `team` | Invocation metadata key used for workspace metrics. |
| `tenant_metadata_key` | `tenant` | Invocation metadata key used for tenant metrics. |
| `max_dimension_values` | 100 | Integer 0–1000: separate caps on distinct Workspace and Tenant values per processor execution environment. Set 0 for model aggregates only. |
| `log_retention_days` | 30 | Retention for newly created log groups; choices: 1, 7, 14, 30, 90, 365. Existing groups are unchanged. |
| `refresh_minutes` | 60 | Dashboard schedule, from 1 to 1440 minutes. |
| `alarm_models` | [] | Explicit model IDs to alarm on, up to 10; an empty list creates no alarms or SNS topic. |
| `alert_email` | null | Optional SNS email subscription; requires `alarm_models` and email confirmation. |
| `request_threshold` | 1000 | Total requests across the configured alarm models per five-minute period. |
| `hitrate_floor` | 50 | Per-model hit-rate floor, sustained for three five-minute periods. |

The supplied [`config.example.json`](config.example.json) uses `existing` mode
and requires a group already receiving text invocation logs. To choose
`managed` explicitly, change `logging_mode` after the data-handling review and
choose `log_retention_days` against your customer's retention policy: the default
is 30 days and 1 day is available. Existing groups' retention is unchanged by the
stack; check it separately.

Dashboard discovery remains dynamic. Stack alarms cover the configured
`alarm_models`; add model IDs and redeploy to extend coverage. The existing
`scripts/setup_alarms.py` helper is still available for operator-managed alarms;
set `METRICS_NAMESPACE` when using it with a custom namespace. Do not use it to
manage the same alarms as the CDK stack.

`max_dimension_values` becomes the processor's `MAX_DIMENSION_VALUES` environment
variable. Valid tags are admitted in first-seen order across models, with
separate Workspace/Tenant sets retained across warm invocations. New values
beyond a full cap omit only their tag's metric schemas; model aggregates and the
other admitted tag's metrics remain. Known values continue to publish, and
values are never evicted or merged into a catch-all tenant. Cold starts and
concurrent execution environments each have independent caps, so this setting
does not bound account-wide cardinality or spending. See the
[validator, cap scope, and overflow behavior](../README.md#dimension-cardinality-cap)
and [cost guidance](../README.md#notes--caveats) before choosing a value.

### Confirm and test alarm notifications

Set nonempty `alarm_models` and an `alert_email` to request email notifications.
The stack's SNS topic is not configured with a customer-managed KMS key;
`kms_key_arn` encrypts only the managed invocation log group.

After `cdk deploy`, the recipient must confirm the SNS subscription using the
link in the AWS Notifications email. Use the `AlarmTopicArn` output to check
that the email endpoint has a subscription ARN rather than
`PendingConfirmation`. Then test an SNS publish and a CloudWatch alarm state
transition in a designated test stack, verifying receipt of both messages.
Follow the [confirmation and delivery steps](../README.md#4-optional-alarms);
a successful deployment alone does not verify delivery.

### Customer-managed encryption for invocation logs

CloudWatch Logs encrypts log data at rest by default. For sensitive prompts and
model responses, consider a customer-managed KMS key when your policy requires
control over key access, lifecycle, or audit. To use one with this stack, select
`managed` mode and set `kms_key_arn` in your local configuration:

```json
{
  "logging_mode": "managed",
  "kms_key_arn": "arn:aws:kms:REGION:ACCOUNT_ID:key/KEY_ID"
}
```

Replace the placeholders with your key's actual ARN. The key must already exist,
be enabled, support symmetric encryption, and be in the deployment Region.
Single-Region and multi-Region key ARNs are accepted; use the local replica ARN
for a multi-Region key. Configuration validation checks ARN syntax, not the
key's existence, type, state, or permissions.

Before deployment, have the key owner add this statement to the **existing key
policy**, preserving its administration and IAM-delegation statements:

```json
{
  "Sid": "AllowInvocationLogEncryption",
  "Effect": "Allow",
  "Principal": {
    "Service": "logs.REGION.amazonaws.com"
  },
  "Action": [
    "kms:Encrypt",
    "kms:Decrypt",
    "kms:ReEncrypt*",
    "kms:GenerateDataKey*",
    "kms:Describe*"
  ],
  "Resource": "*",
  "Condition": {
    "ArnEquals": {
      "kms:EncryptionContext:aws:logs:arn": "arn:aws:logs:REGION:ACCOUNT_ID:log-group:/aws/bedrock/STACK_NAME/invocations"
    }
  }
}
```

Use the deployment Region, account, and stack name. If `log_group_name` is set,
substitute that exact group name in the encryption-context ARN, without a `:*`
suffix. Adjust the ARN partition and regional service-principal DNS suffix for
other AWS partitions. In a key policy, `Resource: "*"` refers to the key whose
policy contains the statement; the condition limits use to this log group.

The CloudFormation deployment role also needs `kms:DescribeKey` on the key to
create or update the encrypted group. The stack gives the managed Bedrock
logging role inline KMS read/write permissions scoped to this key and
`kms:ViaService = logs.<region>.<dns-suffix>`; the key policy must allow the
account's IAM delegation for those permissions to work. Grant approved log
readers or other writers the required KMS permissions via CloudWatch Logs as
well. See the
[CloudWatch Logs KMS permissions guide](https://docs.aws.amazon.com/AmazonCloudWatch/latest/logs/encrypt-log-data-kms.html#cmk-permissions)
for caller permissions. Missing service-principal or caller permissions can
block deployment or log delivery.

The stack imports the key by ARN; it does not create a key or edit its policy.
Only the managed invocation log group receives this key, not the Lambda or
provider log groups. With `kms_key_arn: null`, default CloudWatch Logs encryption
is unchanged. In `existing` mode, have the group owner configure encryption
outside this stack; supplying a key in that mode fails validation.

Associating or changing a key affects newly ingested data, not older events;
an association change can take up to five minutes. Keep previous keys enabled
and preserve decrypt permissions for retained events. Removing the key setting
does not decrypt older events, and destroying the stack does not delete the
imported key or the retained invocation log group.

## Tests

Run local runtime, configuration, lifecycle, synthesis, and pipeline integration
checks:

```bash
python -m pytest
```

The integration test in `tests/integration/test_log_pipeline.py` exercises both
runtime handlers with SDK request/response validation. It verifies token
values, all four dimension schemas, model/workspace/tenant discovery, and the
generated dashboard without AWS access.

The live test in `tests/integration/test_aws_smoke.py` is skipped unless explicitly
enabled. Deploy a designated test stack with a separate namespace, for example
`Smoke/BedrockPromptCaching`, then run:

```bash
AWS_PROFILE=sandbox python -m pytest tests/integration/test_aws_smoke.py -v \
  --run-aws-smoke --smoke-stack BedrockCacheMonitorSmoke --smoke-region us-east-2
```

Use that stack name during deployment with `--stack-name BedrockCacheMonitorSmoke`.
Managed mode is suitable for a fresh sandbox account/Region. Existing mode can
attach a separate monitoring stack to logging already configured in that Region.

The live test reads the stack outputs, verifies subscription and schedule
wiring, tests the deployed filter against invocation and unrelated events using
CloudWatch Logs' filter engine, writes a synthetic invocation record to a unique
log stream, checks all 24 emitted metric series, invokes the deployed generator,
and verifies its dashboard includes the test model and workspace and a tenant selector. It
allows up to 20 minutes because metric discovery can lag publication.

The test removes its log stream in a `finally` block. Synthetic metrics remain
until CloudWatch expires them; custom-metric and Lambda charges can apply. It
does not invoke a Bedrock model, verify Bedrock's own log delivery, wait for the
hourly schedule to fire, or test email delivery.

The test identity needs: CloudFormation stack reads; Lambda configuration reads
and generator invocation; EventBridge rule/target reads; CloudWatch metric and
dashboard reads; and `logs:TestMetricFilter`, subscription reads, log-stream
creation, event writes, and deletion in the test invocation log group.

The opt-in Bedrock logging lifecycle test sends the custom resource's Create
and Delete events directly to its handler. It verifies all five delivery flags
against the Bedrock API and checks that logging is disabled after Delete. Run
it in a dedicated sandbox account and Region with invocation logging disabled
and no other Bedrock traffic. Supply a test log group and a Bedrock logging role
that can write to it. The test identity needs the Bedrock logging configuration
get, put, and delete permissions and `iam:PassRole` for the logging role.

```bash
AWS_PROFILE=sandbox RUN_AWS_LOGGING_LIFECYCLE=1 LOGGING_TEST_REGION=us-east-2 \
  LOGGING_TEST_GROUP=/aws/bedrock/lifecycle-test LOGGING_TEST_ROLE_ARN=ROLE_ARN \
  python -m pytest tests/integration/test_aws_logging_lifecycle.py -v
```

## Destroy

```bash
scripts/deploy.sh destroy --config infra/config.local.json --region us-east-2 --profile sandbox
```

Destroy removes the monitoring functions, subscription, schedule, dashboard,
and stack-owned alarms/SNS resources. Existing-mode logging is untouched.
Managed-mode logging is disabled only if the configuration still matches the
stack's settings; externally modified settings are preserved.

`cdk destroy` retains all newly created log groups, including the invocation log
group **and its full prompts and model responses**. Destroying the stack does
not delete that content. The managed Bedrock logging role, including its embedded
log-write policy, is retained too, so preserved logging can still write to its
destination.

An imported customer-managed KMS key is also outside the stack's lifecycle.
Keep it enabled and preserve decrypt permissions while retained invocation logs
need to remain readable.

If the content should be removed, record the `InvocationLogGroupName` stack
output before destroy. Coordinate with the log group's owner and affected
workloads, and disable or redirect any remaining Bedrock log delivery before
explicitly deleting the group:

```bash
aws logs delete-log-group --log-group-name INVOCATION_LOG_GROUP --region REGION --profile PROFILE
```

Use the recorded group name and deployment Region/profile. This removes all
streams and events in that group; separately remove S3/exported/downstream copies
under the customer's deletion policy. Delete other retained groups and the
logging role separately when no longer needed. The CDK bootstrap stack is
separate and is not deleted by destroying this monitoring stack.
