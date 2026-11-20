# Bedrock Prompt-Cache Observability (async, log-based)

## Overview

AI agents and workflows often resend the same system instructions, tool
definitions, and conversation history across model calls. Prompt caching can
reduce input token costs when that content is reused, but frequent cache writes
with few reads can limit the benefit. Teams using multiple models or serving
multiple tenants need a shared view of token usage and cache reuse to understand
where caching is effective.

This sample builds that view from Amazon Bedrock **model invocation logs**
delivered to CloudWatch Logs. A subscription filter invokes a Lambda log
processor, which publishes custom CloudWatch metrics for cache read and write
tokens, uncached input tokens, output tokens, request counts, and **cache hit
rate** (the percentage of input tokens read from cache). Metrics are grouped by
model, with workspace and tenant dimensions added from request metadata.

A second Lambda runs on an Amazon EventBridge schedule, hourly by default,
discovers models and workspaces from the published metrics, and rebuilds a
CloudWatch dashboard. Summary tiles show overall token usage, cache read ratio,
cache reads per write, and total requests; charts show request volume and
caching trends by model, plus workspace hit rates when tagged traffic is
present. Optional CloudWatch alarms notify an Amazon SNS topic when request
volume or model cache hit rates cross configured thresholds.

The monitoring pipeline is **asynchronous and outside the request path**.
Model-level monitoring requires no changes to application calls; workspace and
tenant attribution uses metadata tags on requests. Newly observed models appear
after metric discovery and dashboard refresh, without maintaining a model list.

> **Sample code for non-production use.** This repository provides demonstration
> code, not an AWS service or a supported product. It is provided "AS IS" under
> the [LICENSE](LICENSE). Review the code and IAM policies before running it with
> your credentials, and try it in a non-production AWS account first. You are
> responsible for reviewing its security, data handling, and costs before use.
> See [SECURITY.md](SECURITY.md) for reporting potential vulnerabilities.

## Dashboard preview

![CloudWatch dashboard showing token totals, cache read ratio, cache reads per write, total requests, and caching trends by model.](docs/images/bedrock-prompt-cache-dashboard.png)

Example dashboard showing input-token usage, cache reuse, request volume, and
caching trends by model. Values reflect an example workload.

---

## How it flows

```
  Tenant "acme"    ─┐
  Tenant "globex"  ─┤  each Bedrock call tags the tenant:
  Tenant "initech" ─┘      metadata={"tenant": "<id>"}   (OpenAI Responses path)
  ...  (100s)              requestMetadata={"tenant":"<id>"} (Converse path)
                                     │
                                     ▼
                    Bedrock model invocation logging
                    (one shared CloudWatch log group)
                    every call → top-level requestMetadata.tenant
                                     │
                                     ▼
                    Lambda 1: bedrock_log_processor
                    parses each record → computes hit rate, tokens, counts →
                    publishes metrics dimensioned by ModelId / Workspace / Tenant
                                     │
                                     ▼
                    CloudWatch Metrics  (namespace: Bedrock/PromptCaching)
                                     │
                                     ▼
                    Lambda 2: dashboard_generator  (hourly)
                    discovers models/workspaces/tenants → builds ONE dashboard
                    with a Tenant dropdown that auto-populates
                                     │
                                     ▼
                    CloudWatch Dashboard  +  optional Alarms
```

**Scales to hundreds of tenants without per-tenant configuration:** one log
group, one processor Lambda, one dashboard. A new customer just starts sending
their tenant tag and appears automatically — in the metrics and in the dropdown.

---

## Prerequisites

- An **AWS account** with Amazon Bedrock enabled in your target Region, and
  model access for the models you use (Claude, OpenAI GPT-5.6/6, Nova, etc.).
- **Bedrock traffic** — you're already invoking models via `bedrock-runtime`
  (Converse, InvokeModel, or the OpenAI-compatible Responses API on the runtime
  endpoint). *Note: only `bedrock-runtime` traffic is logged — calls made solely
  through the `bedrock-mantle` endpoint are not captured.*
- **Bedrock model invocation logging — MUST be enabled, to CloudWatch Logs.**
  This is the foundation of the whole solution: it's **OFF by default**, and
  without it Bedrock writes no logs for the processor Lambda to read. Turn it on
  in **deploy step 1** below (or Bedrock console → Settings → Model invocation
  logging), with these choices:
  - **Logging destination:** choose **"CloudWatch Logs only"** (or **"Both S3 and
    CloudWatch Logs"**). Our processor attaches a CloudWatch Logs *subscription
    filter*, so the logs must reach CloudWatch. **"S3 only" will NOT work** — there
    is no log stream for the filter to trigger on.
  - **Data types:** enable at least **Text** (that's where the token/usage data
    lives). Image / Embedding / Video are not needed for cache metrics.
- **Operator permissions (your own credentials).** Whoever runs the deploy needs
  rights to create: a CloudWatch Logs log group, IAM roles + role policies, two
  Lambda functions, a CloudWatch Logs subscription filter, an EventBridge rule,
  and (optional) CloudWatch alarms + an SNS topic. We do **not** ship a policy for
  this — it's your deploying identity (typically an admin or a scoped deploy role).
- **Role policies we DO provide** (in this repo — attach these to the roles the
  deploy creates; replace the placeholders described in
  [Manual deployment](#manual-deployment) first):

  | File | Attached to | Purpose |
  |------|-------------|---------|
  | `policies/iam_bedrock_logging_trust.json` | `BedrockInvocationLoggingRole` (trust) | lets **Bedrock** assume the role to write logs |
  | `policies/iam_bedrock_logging_policy.json` | `BedrockInvocationLoggingRole` (permissions) | write to the invocation log group |
  | `policies/iam_lambda_trust.json` | both Lambda roles (trust) | lets **Lambda** assume the role |
  | `policies/iam_lambda_policy.json` | `BedrockCacheLogProcessorRole` (permissions) | `PutMetricData` in the configured namespace + own logs |
  | `policies/iam_generator_policy.json` | `BedrockDashboardGeneratorRole` (permissions) | `ListMetrics` + `PutDashboard`/`GetDashboard` on the named dashboard + own logs |

  (The two `*_trust.json` files are **trust policies** — who may assume the role;
  the three `*_policy.json` files are **permission policies** — what the role may
  do at runtime. Deploy step 1–3 below shows exactly which file goes where.)
- **Tooling:** AWS CLI v2 configured for the account/Region, Python 3.11+
  for local development and helper scripts, and `zip` to package the Lambdas.
- **A tagging convention:** decide the `requestMetadata` key you'll use for
  tenant (default here: `tenant`) and, optionally, one for workspace/team
  (default: `team`).

---

## Repository layout

```text
.
├── .github/
│   └── workflows/
│       └── tests.yml
├── docs/
│   └── images/
│       └── bedrock-prompt-cache-dashboard.png
├── src/
│   └── bedrock_cache_monitor/
│       ├── __init__.py
│       ├── bedrock_log_processor.py
│       └── dashboard_generator.py
├── tests/
│   ├── test_bedrock_log_processor.py
│   └── test_dashboard_generator.py
├── scripts/
│   ├── deploy.sh
│   └── setup_alarms.py
├── infra/
│   ├── app.py
│   ├── stack.py
│   ├── config.py
│   ├── config.example.json
│   ├── package.json
│   ├── package-lock.json
│   ├── handlers/
│   └── README.md
├── policies/
│   └── iam_*.json
├── cdk.json
├── pyproject.toml
├── README.md
├── CONTRIBUTING.md
├── CODE_OF_CONDUCT.md
├── SECURITY.md
├── NOTICE
└── LICENSE
```

| Path | Role |
|------|------|
| `docs/images/` | Dashboard screenshot used in this README. |
| `src/bedrock_cache_monitor/bedrock_log_processor.py` | **Lambda 1.** Reads invocation logs → publishes cache metrics. |
| `src/bedrock_cache_monitor/dashboard_generator.py` | **Lambda 2** (and CLI). Builds/refreshes the dashboard from live metrics. |
| `tests/` | Unit tests for the Lambdas (run locally, no AWS needed). |
| `scripts/setup_alarms.py` | Creates CloudWatch alarms (total requests, low hit rate) + SNS topic. |
| `scripts/deploy.sh` | Wrapper for CDK synthesis, preview, bootstrap, deployment, and cleanup. |
| `infra/` | Python CDK stack, deployment configuration, and lifecycle handlers. |
| `policies/` | IAM trust/permission policies for the roles below. |
| `pyproject.toml` | Python package metadata, dependencies, and test configuration. |
| `dist/` (generated, ignored) | Deployment archives created by the packaging commands below. |

## Local development

Run from the repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pytest
```

The editable install makes the `src/` package importable and installs `boto3`
for the helpers. For local use without the test tools, install with
`python -m pip install -e .` instead.

GitHub Actions runs the tests on pushes and pull requests, installing
`.[dev,infra]` to include the CDK synthesis checks. The live AWS smoke test
requires a separate explicit opt-in and does not run in this workflow.

Build a dashboard locally without calling AWS:

```bash
python -m bedrock_cache_monitor.dashboard_generator --models a,b --workspaces x,y
```

---

## Deployment with CDK (recommended)

The CDK stack packages the Lambda code and manages the roles, subscription,
dashboard lifecycle, refresh schedule, and optional alarms. It supports either
creating Bedrock invocation logging or attaching to existing logging.

The supplied JSON example uses `logging_mode: "existing"`, matching
`DeploymentConfig`'s default. Set `log_group_name` to the group already receiving
text invocation logs; null uses `/aws/bedrock/invocations`. Existing mode does
not enable logging. To create logging explicitly, choose `logging_mode: "managed"`
after the review below. Choose `log_retention_days` against your customer's
retention policy: the default is 30 days and 1 day is available for newly created
groups; existing groups' retention is unchanged.

> **Account-wide prompt logging:** `managed` mode changes the account-wide
> Bedrock invocation logging setting for the selected Region. It captures full
> prompts and model responses from supported calls, including traffic outside
> this workload and potentially sensitive content. Complete the
> [data-handling review](SECURITY.md#invocation-logging-and-sensitive-data),
> including retention, log-read access, and encryption, before enabling it.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,infra]'
npm ci --prefix infra
cp infra/config.example.json infra/config.local.json

# Review and edit the configuration before deploying.
scripts/deploy.sh synth --config infra/config.local.json --region us-east-2 --profile sandbox
scripts/deploy.sh bootstrap --config infra/config.local.json --region us-east-2 --profile sandbox
scripts/deploy.sh diff --config infra/config.local.json --region us-east-2 --profile sandbox
scripts/deploy.sh deploy --config infra/config.local.json --region us-east-2 --profile sandbox
```

If logging is already enabled, choose `existing` mode and its log group in the
configuration file. Managed mode refuses to overwrite another logging
configuration. The CDK installer does not require editing the sample policy
JSON files.

For sensitive prompt/response content in managed mode, consider setting
`kms_key_arn` to a customer-managed symmetric KMS key. Configure its key policy
before deploying; see the [encryption guide](infra/README.md#customer-managed-encryption-for-invocation-logs).
The default is null. Existing-mode encryption is configured by the log group's owner.

See [the CDK guide](infra/README.md) for configuration, updates, retained
resources, and the opt-in AWS smoke test. Run `python -m pytest` for local
checks; installing `.[infra]` also enables stack synthesis tests.

## Manual deployment

Run from the repository root. Before attaching the IAM policies, replace these
placeholder values in the policy JSON files and commands:

| Placeholder | Value |
|-------------|-------|
| `ACCOUNT_ID` | Your AWS account ID. |
| `REGION` | Your target AWS Region; examples use `us-east-2`. |
| `DASHBOARD_NAME` | In `policies/iam_generator_policy.json`, the generator Lambda's `DASHBOARD_NAME` value; the commands below use `BedrockPromptCache`. |

Keep the environment variable **names** `REGION`, `METRICS_NAMESPACE`, and
`DASHBOARD_NAME` unchanged when substituting their values. The dashboard ARN is
`arn:aws:cloudwatch::ACCOUNT_ID:dashboard/DASHBOARD_NAME`, with an empty Region
field. Its name must match the generator's environment value.

Both deployment paths use `Bedrock/PromptCaching` by default. The manual
processor policy restricts `PutMetricData` to that namespace, matching CDK's
namespace condition. If you choose a custom namespace, update the policy's
`cloudwatch:namespace` condition and both Lambdas' `METRICS_NAMESPACE` values
together. Set the same environment variable when running `scripts/setup_alarms.py`.
CDK derives the condition and both Lambda environment values from
`metrics_namespace` in its deployment configuration.

The Lambda archives preserve the `bedrock_cache_monitor/` package directory.
When updating an existing deployment, update its handler setting to the
package-qualified name shown below along with its code archive.

### 1. Create the log group + enable Bedrock invocation logging

> **Account-wide prompt logging:** enabling Bedrock invocation logging changes
> the account-wide setting for the selected Region. It captures full prompts
> and model responses from supported calls, including traffic outside this
> workload and potentially sensitive content. Complete the
> [data-handling review](SECURITY.md#invocation-logging-and-sensitive-data)
> and configure log retention and access before enabling logging.

```bash
aws logs create-log-group --log-group-name "/aws/bedrock/invocations" --region REGION

# Role Bedrock assumes to write logs (edit the JSONs to your account/region first)
aws iam create-role --role-name BedrockInvocationLoggingRole \
  --assume-role-policy-document file://policies/iam_bedrock_logging_trust.json
aws iam put-role-policy --role-name BedrockInvocationLoggingRole \
  --policy-name WriteInvocationLogs --policy-document file://policies/iam_bedrock_logging_policy.json

# Turn logging ON. The `cloudWatchConfig` block = "CloudWatch Logs" destination
# (required for our subscription filter). `textDataDeliveryEnabled` = the "Text"
# data type. To ALSO archive to S3 ("Both"), add an "s3Config" block — but
# CloudWatch is the one this solution reads from; S3-only would NOT work.
aws bedrock put-model-invocation-logging-configuration --region REGION \
  --logging-config '{"cloudWatchConfig":{"logGroupName":"/aws/bedrock/invocations","roleArn":"arn:aws:iam::ACCOUNT_ID:role/BedrockInvocationLoggingRole"},"textDataDeliveryEnabled":true}'
```

### 2. Deploy Lambda 1 — the log processor

```bash
# Execution role: read its own logs + PutMetricData
aws iam create-role --role-name BedrockCacheLogProcessorRole \
  --assume-role-policy-document file://policies/iam_lambda_trust.json
aws iam put-role-policy --role-name BedrockCacheLogProcessorRole \
  --policy-name ProcessorPermissions --policy-document file://policies/iam_lambda_policy.json

# Package + create
mkdir -p dist
(cd src && zip ../dist/processor.zip bedrock_cache_monitor/__init__.py bedrock_cache_monitor/bedrock_log_processor.py)
aws lambda create-function --function-name BedrockCacheLogProcessor \
  --runtime python3.13 --handler bedrock_cache_monitor.bedrock_log_processor.lambda_handler \
  --role arn:aws:iam::ACCOUNT_ID:role/BedrockCacheLogProcessorRole \
  --zip-file fileb://dist/processor.zip --timeout 60 --memory-size 256 --region REGION \
  --environment "Variables={METRICS_NAMESPACE=Bedrock/PromptCaching,WORKSPACE_METADATA_KEY=team,TENANT_METADATA_KEY=tenant,MAX_DIMENSION_VALUES=100,REGION=REGION}"

# Let CloudWatch Logs invoke it, then subscribe the log group
aws lambda add-permission --function-name BedrockCacheLogProcessor \
  --statement-id AllowCWLogsInvoke --action lambda:InvokeFunction \
  --principal logs.amazonaws.com \
  --source-arn "arn:aws:logs:REGION:ACCOUNT_ID:log-group:/aws/bedrock/invocations:*" --region REGION
aws logs put-subscription-filter --log-group-name "/aws/bedrock/invocations" \
  --filter-name "ToCacheProcessor" --filter-pattern '{ $.schemaType = "ModelInvocationLog" }' \
  --destination-arn "arn:aws:lambda:REGION:ACCOUNT_ID:function:BedrockCacheLogProcessor" --region REGION
```

Both the manual and CDK subscriptions forward only JSON events whose top-level
`schemaType` equals `ModelInvocationLog`; unrelated events are excluded from the
processor. This filter controls forwarding, **not log storage or redaction**.
The invocation log group still stores full prompts and model responses; its
retention, encryption, and read permissions remain part of the
[data-handling review](SECURITY.md#invocation-logging-and-sensitive-data).

### 3. Deploy Lambda 2 — the dashboard generator (self-refreshing)

```bash
aws iam create-role --role-name BedrockDashboardGeneratorRole \
  --assume-role-policy-document file://policies/iam_lambda_trust.json
aws iam put-role-policy --role-name BedrockDashboardGeneratorRole \
  --policy-name GeneratorPermissions --policy-document file://policies/iam_generator_policy.json

mkdir -p dist
(cd src && zip ../dist/generator.zip bedrock_cache_monitor/__init__.py bedrock_cache_monitor/dashboard_generator.py bedrock_cache_monitor/bedrock_log_processor.py)
aws lambda create-function --function-name BedrockDashboardGenerator \
  --runtime python3.13 --handler bedrock_cache_monitor.dashboard_generator.lambda_handler \
  --role arn:aws:iam::ACCOUNT_ID:role/BedrockDashboardGeneratorRole \
  --zip-file fileb://dist/generator.zip --timeout 60 --memory-size 256 --region REGION \
  --environment "Variables={REGION=REGION,METRICS_NAMESPACE=Bedrock/PromptCaching,DASHBOARD_NAME=BedrockPromptCache}"

# Refresh hourly via EventBridge
aws events put-rule --name BedrockDashboardHourly --schedule-expression "rate(1 hour)" --region REGION
aws lambda add-permission --function-name BedrockDashboardGenerator \
  --statement-id AllowEventBridgeInvoke --action lambda:InvokeFunction \
  --principal events.amazonaws.com \
  --source-arn "arn:aws:events:REGION:ACCOUNT_ID:rule/BedrockDashboardHourly" --region REGION
aws events put-targets --rule BedrockDashboardHourly \
  --targets "Id=1,Arn=arn:aws:lambda:REGION:ACCOUNT_ID:function:BedrockDashboardGenerator" --region REGION

# Build it once now (don't wait for the first hourly tick)
aws lambda invoke --function-name BedrockDashboardGenerator --region REGION /dev/stdout
```

### 4. (Optional) Alarms

```bash
python scripts/setup_alarms.py --discover --request-threshold 1000 --hitrate-floor 50 \
  --email you@example.com --region REGION --deploy
```

For CDK deployment, configure nonempty `alarm_models` and `alert_email` instead.
The default empty `alarm_models` creates no alarms or SNS topic. The sample SNS
topic is **not configured with a customer-managed KMS key** in either deployment
path; CDK's `kms_key_arn` applies only to the invocation log group.

Deployment success does not mean email delivery is ready. After deploying:

1. Open the subscription confirmation email from **AWS Notifications** and
   choose **Confirm subscription**. Check spam folders if it is missing; use
   the SNS console's **Request confirmation** action to resend it.
2. Get `TOPIC_ARN` from the CDK `AlarmTopicArn` output or the manual helper's
   `SNS topic:` output. Check that the intended email endpoint has a real
   `SubscriptionArn`, rather than `PendingConfirmation`:

   ```bash
   aws sns list-subscriptions-by-topic --topic-arn TOPIC_ARN \
     --region REGION --profile PROFILE
   ```

3. Publish a test message and verify its arrival in the recipient's inbox:

   ```bash
   aws sns publish --topic-arn TOPIC_ARN \
     --message "Bedrock cache monitor notification test" --region REGION --profile PROFILE
   ```

4. Verify the CloudWatch alarm's actions are enabled and its **In alarm** action
   targets that topic. In a designated test stack, select an alarm that is
   currently `OK` or `INSUFFICIENT_DATA`, then trigger a test transition:

   ```bash
   aws cloudwatch set-alarm-state --alarm-name ALARM_NAME --state-value ALARM \
     --state-reason "Notification delivery test" --region REGION --profile PROFILE
   ```

   Check the alarm's **History** for the notification action and verify the
   alarm email arrives. Actions run when the state changes, so setting an
   already-`ALARM` alarm to `ALARM` is not a delivery test. The metric alarm
   returns to its evaluated state, often quickly; these alarms also notify on
   transitions to `OK`. Test messages go to all confirmed subscribers.

The publish test verifies the SNS email path; the alarm transition also verifies
CloudWatch-to-SNS delivery. See AWS's
[email confirmation guide](https://docs.aws.amazon.com/cost-management/latest/userguide/ad-SNS.html)
and [alarm state testing reference](https://docs.aws.amazon.com/cli/latest/reference/cloudwatch/set-alarm-state.html).

---

## Tagging traffic per tenant (the ONE thing you add to calls)

Add a tenant tag to each Bedrock call. Everything downstream is automatic.

**OpenAI Responses path** (GPT-5.6 / GPT-6, via `bedrock-runtime`) — use the
OpenAI-native `metadata` field. Bedrock copies it to top-level `requestMetadata`
in the log, which the processor reads:

```python
client.responses.create(
    model="us.openai.gpt-6-astra",
    input=...,
    metadata={"tenant": "acme-corp"},   # <-- verified: lands in requestMetadata
)
```

**Converse path** (Claude, Nova, ...) — use the native `requestMetadata`
parameter:

```python
client.converse(
    modelId="us.anthropic.claude-haiku-4-5-20251001-v1:0",
    messages=...,
    requestMetadata={"tenant": "acme-corp"},
)
```

Then filter the dashboard with the **Tenant** dropdown at the top. New tenants
appear after their valid tags pass the processor's cardinality cap and their
metrics are discovered.

> Enforce the tag in a shared client wrapper so no call site forgets it — an
> untagged call still records metrics, just without a Tenant dimension.

Workspace and tenant tags must be strings matching `[A-Za-z0-9._:/+@-]{1,64}`
(1–64 ASCII characters from that allow-list). Invalid values are rejected
without trimming, converting, or sanitizing identifiers. The processor omits
only the invalid dimension and keeps model aggregates and any other valid tag's
metrics. The dashboard skips invalid historical workspace/tenant values during
discovery and validates workspace values before constructing SEARCH expressions.

If CloudWatch rejects a metric-data chunk, the processor logs only the error
code and datapoint count, skips that chunk, and attempts the remaining chunks.
Its `datapoints` result counts successfully published data only. Check these
warnings when investigating missing metrics.

### Dimension cardinality cap

After the [tag validation](#tagging-traffic-per-tenant-the-one-thing-you-add-to-calls)
above, the processor admits at most `max_dimension_values` distinct Workspace
values and, independently, that many Tenant values **per Lambda execution
environment**. CDK defaults to 100 for each dimension and accepts integers
0–1000. For manual deployment, set the processor's `MAX_DIMENSION_VALUES`
environment variable to the same range; it defaults to 100 and invalid settings
fail initialization. Set the value to 0 to publish only model aggregates.

The first valid values observed are admitted across all models. Admission state
persists across warm invocations with no eviction or time-based reset. At the
cap, previously admitted values continue to publish normally. A new Workspace
value omits `[ModelId, Workspace]`; a new Tenant value omits both `[Tenant]`
and `[ModelId, Tenant]`. Each record still contributes all six `[ModelId]`
aggregate metrics and any other admitted tag's metrics. Invalid tags do not
consume slots, and overflow values are never merged into an `"other"` tenant.
The processor warns once per overflowing dimension per execution environment,
logging only the dimension name and cap.

Cold starts begin with empty state, and concurrent execution environments have
independent caps. Repeated invocations in one warm environment share its cap,
but new environments can admit additional values over time. Different
environments can admit different sets, so a tenant's detail can be partial.
The cap bounds local state and local tag admission; it does not bound the
account's total metric series, the ModelId count, or spending. Callers who
generate many valid identifiers can fill available slots before legitimate
tenants arrive. Use trusted, stable tags and a centrally enforced allow-list
when a fixed approved set is required. See the [cost caveat](#notes--caveats).

### How this scales to 100s or 1000s of customers

The tenant ID is a **value in a tag, not a piece of infrastructure** — so scale
is handled by data, not by deploying anything per customer. A customer does not
require a separate Lambda, log group, or dashboard. Choose the
[cardinality cap](#dimension-cardinality-cap) for the detail you need.

**The `tenant` value is dynamic.** In practice you don't hardcode `"acme-corp"` —
you pass whatever tenant identifier your app already has for the current request:

```python
# In your request handler, tenant_id comes from your auth/session/JWT/routing.
def call_bedrock(tenant_id: str, user_input: str):
    client.responses.create(
        model="us.openai.gpt-6-astra",
        input=user_input,
        metadata={"tenant": tenant_id},   # same one line, any tenant value
    )
```

**What happens as customers grow, step by step:**

1. Customer #1 (`acme`) makes a call tagged `tenant=acme` → Bedrock logs it →
   if the tag is valid and admitted, the processor publishes metrics under a
   `Tenant=acme` dimension → the generator (next hourly run) sees `acme` and adds
   it to the dropdown.
2. Another customer (`initech`) does the same → if its tag is admitted, a
   `Tenant=initech` dimension appears and is discovered automatically.
3. Once an environment's Tenant cap is full, a new customer's calls contribute
   model aggregates and any admitted Workspace metrics, without tenant detail.
   The generator discovers the published Tenant values, including values from
   previous execution environments; the dropdown is not a complete tenant roster.

**One shared stack serves them all:** one log group, one processor Lambda, one
generator Lambda, one dashboard. Adding customers can increase metric series
and processing/log volume; review the costs and cap before expanding traffic.

**What DOES grow with customer count (plan for these):**

- **Custom-metric cost.** Caller-influenced metadata can create new billable
  series even when every identifier is syntactically valid. The
  [dimension cap](#dimension-cardinality-cap) drops new tag schemas on overflow
  while preserving aggregates; it has no account-wide spending guarantee.
  Review the [billing and retention caveat](#notes--caveats) and enforce an
  approved tag set at a trusted boundary when necessary.
- **The dropdown becomes unwieldy** past a few dozen tenants. At high scale, switch
  to **per-tenant dashboards** by extending the generator. This sample currently
  creates one shared dashboard. Splitting dashboards does not reduce published
  metric cardinality.
- **No hard isolation.** All tenants' metrics share one account/namespace, so
  anyone with CloudWatch read access sees all tenants. That's fine for *your*
  internal view of your customers. If a tenant must see **only** their own data,
  that requires namespace-per-tenant or account-per-tenant — a different model than
  this shared-dimension approach.
- **Tag hygiene at scale.** With many call sites/services, enforce the tag in one
  trusted shared client wrapper. Calls with missing, invalid, or over-cap tags
  remain in model aggregates but under-report tenant/workspace detail.

---

## Metrics reference

Namespace **`Bedrock/PromptCaching`**, published by the log processor:

| Metric | Meaning |
|--------|---------|
| `CacheHitRate` | `cacheRead / (cacheRead + cacheWrite + uncachedInput)` × 100 |
| `CacheReadInputTokens` / `CacheWriteInputTokens` | provider cache token counts |
| `InputTokens` | non-cached (fresh) input tokens |
| `OutputTokens` | generated tokens |
| `RequestCount` | 1 per call; **Sum** = request volume |

Each is published under `[ModelId]`, and — when tagged — also `[ModelId,
Workspace]`, `[Tenant]`, and `[ModelId, Tenant]`, so you can group by model,
workspace, or tenant without double-counting.

**Raw vs. calculated:** Bedrock natively emits raw token *counts* (under
`AWS/Bedrock`); this project computes the *rates and ratios* (hit rate, read
ratio, reads-per-write, aggregates) that Bedrock does not provide.

**Cost economics:** cache reads ≈ 90% cheaper than normal input; cache writes ≈
1.25× normal input. Caching pays off once reads are ~20% of tokens through the
cache (roughly a >12% hit rate at a 5-min TTL).

---

## Interpreting the metrics ("is that good or bad?")

**Cache hit rate (%)** — `read / (read + write + uncached)`.
- Break-even is ~**12–20%**; above that caching pays off. **~80% is strong.**
- It won't be ~99% in practice: every new session starts **cold (0%, a write)**,
  later calls are **warm (~99%, reads)**, so a healthy mix averages below 99%. A
  flat 99% would actually suggest almost no new traffic.
- **Below ~15%** → barely breaking even → check whether the cached prefix is changing between requests.
- Note it's an average of per-call rates; for a rigorous ratio use **Cache read ratio**.

**Cache reads per write** — `read tokens / write tokens`. **The cost metric.**
- **> 1** means you read more than you write — the write-once/read-many payoff.
  Healthy agentic/RAG workloads land around 5×–15×.
- **~1 or below** → you're paying the 1.25× write premium without recouping it in
  reads → caching may be *costing* you. This is where you catch wasteful caching.

**Cache read / write token lines** — healthy shape is one **write spike** then
repeated **reads** (a sawtooth). Repeated writes with few reads = the prefix keeps
changing or expiring; check the prefix content and TTL.

**Uncached input tokens** — the fresh part of each request. No absolute "good"
value; watch the trend. Rising uncached input at flat request volume can mean
prefixes stopped matching. `Total prompt tokens = Uncached + CacheRead + CacheWrite`.

**Request count** — volume/context; also what the total-requests alarm watches.

### If the hit rate is low: check what's in the cached prefix

A cacheable request is a **contiguous prefix** in this order:
**Model → Tools → System → Messages → (trailing user input)**. Any change to an
earlier segment invalidates the cache for everything after it.

| Segment | What it is | Common cause of unexpected misses |
|---------|-----------|-----------------------------------|
| **Model** | the model id/version | switching models between requests |
| **Tools** | tool/function definitions | tools added, edited, or **serialized in a different order** |
| **System** | system prompt + large static context | a timestamp or request ID injected into the prompt |
| **Messages** | the conversation turns | earlier turns rewritten instead of appended |

Tools and System are *supposed* to be stable — that's what makes them cacheable.
If the hit rate stays low and writes stay high, compare a few consecutive request
bodies in the invocation log group for these segments.

> This solution reports *that* a workload is missing the cache (low hit rate,
> high writes). It does not attribute *which* segment changed per request.

---

## Cleanup

For a CDK deployment, use `scripts/deploy.sh destroy` with the same configuration,
stack name, Region, and profile used to deploy. This runs `cdk destroy`, which
**retains the invocation log group and its full prompts and model responses**;
destroying the stack does not delete that content. Existing-mode logging and its
log group are untouched. See [the CDK guide](infra/README.md#destroy) for logging
ownership and other retained resources.

If that content should be removed, explicitly delete the invocation log group
after checking with its owner that other workloads no longer need it and any
remaining Bedrock log delivery has been disabled or redirected. Use the deployed
stack's `InvocationLogGroupName` output (record it before destroying the stack)
and the same Region/profile:

```bash
aws logs delete-log-group --log-group-name INVOCATION_LOG_GROUP --region REGION --profile PROFILE
```

Deletion removes all streams and log events in that group. Separately remove
any exported or S3 copies according to your customer's data-deletion policy.

For a manual deployment:

```bash
aws bedrock delete-model-invocation-logging-configuration --region REGION
aws logs delete-subscription-filter --log-group-name /aws/bedrock/invocations --filter-name ToCacheProcessor --region REGION
aws lambda delete-function --function-name BedrockCacheLogProcessor --region REGION
aws lambda delete-function --function-name BedrockDashboardGenerator --region REGION
aws events remove-targets --rule BedrockDashboardHourly --ids 1 --region REGION
aws events delete-rule --name BedrockDashboardHourly --region REGION
aws logs delete-log-group --log-group-name /aws/bedrock/invocations --region REGION
# then delete the two IAM roles + the BedrockInvocationLoggingRole, and any alarms/SNS topic
```

Previously published custom metrics cannot be explicitly deleted. Stopping
publication leaves their datapoints to expire under CloudWatch's retention
schedule; see the [billing and retention caveat](#notes--caveats).

---

## Notes & caveats

- **Region-scoped.** Metrics and dashboards live in one Region. For multi-Region
  traffic, deploy per Region, or funnel all Regions' `PutMetricData` to one
  "metrics home" Region (add a `Region` dimension to slice within it).
- **Coverage.** `bedrock-runtime` calls are logged (incl. OpenAI Responses on the
  runtime endpoint). Traffic sent only through `bedrock-mantle` is not.
- **Cost at scale.** For each of the six metric names, CloudWatch treats a unique
  namespace and dimension combination as a separate custom metric. This sample
  emits `[ModelId]`, `[ModelId, Workspace]`, `[Tenant]`, and `[ModelId, Tenant]`;
  it does not emit a combined ModelId/Workspace/Tenant schema. Caller-influenced
  `requestMetadata` can create many distinct values accidentally or
  adversarially. The [validator and cardinality cap](#dimension-cardinality-cap)
  reject unsafe tags and drop new over-cap tag schemas while keeping model
  aggregates, but cold starts, concurrency, and additional ModelId values can
  still increase total series. Changing dashboard layout does not reduce that
  publication cost. CloudWatch custom metrics cannot be explicitly deleted;
  their stored data expires under the
  [retention schedule](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch_concepts.html#metrics-retention),
  with aggregated datapoints retained for up to 15 months. Retention does not
  mean ongoing metric charges for that whole period:
  [custom metrics are prorated hourly and metered only when sent](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch_billing.html).
  Stop publication to stop creating new datapoints; logs, Lambda, API, and
  dashboard charges are separate. Check
  [current regional pricing](https://aws.amazon.com/cloudwatch/pricing/) and
  monitor usage rather than treating this cap as a budget limit.
- **Isolation.** All tenants share one account/namespace — fine for an internal
  view of your customers. Tenants needing to see only their own data require
  namespace-per-tenant or account-per-tenant.
- **Async, not real-time.** Metrics appear shortly after calls (log delivery +
  Lambda), not synchronously. This plane measures; it does not serve cached
  responses.
