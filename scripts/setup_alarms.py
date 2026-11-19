"""
Create CloudWatch alarms on the Bedrock cache metrics, plus an SNS topic for
notifications. Alarms watch METRICS (never logs) -- these use the dimensioned
metrics the wrapper / log processor already publish, so nothing extra is needed.

Examples created:
  1. Total requests exceed a threshold  (metric-math sum of RequestCount).
  2. Cache hit rate drops below a floor  (per-model CacheHitRate).

Alarms cannot watch a raw SEARCH expression directly; an alarm needs a single
resolvable series. For account-wide "total requests" we use a metric-math
expression that sums RequestCount across a provided list of models. For hit
rate we alarm per model (one alarm per model), which is the standard pattern.

Usage:
  python scripts/setup_alarms.py --discover --request-threshold 1000 --hitrate-floor 50
  python scripts/setup_alarms.py --models a,b --email you@example.com --deploy

Without --deploy it prints what it would create (dry run).

Requires: boto3.
"""

from __future__ import annotations

import argparse
import os

NAMESPACE = os.environ.get("METRICS_NAMESPACE", "Bedrock/PromptCaching")
DEFAULT_REGION = os.environ.get("REGION", "us-east-2")
TOPIC_NAME = os.environ.get("ALARM_TOPIC_NAME", "BedrockCacheAlarms")


def _short_name(model_id: str) -> str:
    """A clean, alarm-name-safe short label for a model id.

    Model ids contain dots and colons (e.g. 'openai.gpt-5.6-luna',
    'openai.gpt-oss-20b-1:0'). Splitting on '.' mangles versioned names, so
    instead drop a leading provider prefix and sanitize the rest.
    """
    s = model_id
    for prefix in ("us.anthropic.", "us.openai.", "anthropic.", "openai.", "us."):
        if s.startswith(prefix):
            s = s[len(prefix):]
            break
    # Alarm names allow a broad charset, but keep it tidy: strip the ':0' suffix
    # and replace remaining separators with dashes.
    s = s.replace(":", "-")
    return s


def ensure_sns_topic(sns, email=None):
    """Create (idempotent) the SNS topic; optionally subscribe an email."""
    arn = sns.create_topic(Name=TOPIC_NAME)["TopicArn"]
    if email:
        sns.subscribe(TopicArn=arn, Protocol="email", Endpoint=email)
        print(f"  Subscribed {email} (confirm via the email link before alerts fire).")
    return arn


def total_requests_alarm_spec(models, threshold, region, topic_arn):
    """Metric-math alarm: SUM of RequestCount across the given models > threshold.

    Uses a math expression over one metric query per model so the alarm has a
    single resulting series to evaluate.
    """
    queries = []
    ids = []
    for i, m in enumerate(models):
        mid = f"m{i}"
        ids.append(mid)
        queries.append({
            "Id": mid,
            "MetricStat": {
                "Metric": {"Namespace": NAMESPACE, "MetricName": "RequestCount",
                           "Dimensions": [{"Name": "ModelId", "Value": m}]},
                "Period": 300, "Stat": "Sum",
            },
            "ReturnData": False,
        })
    queries.append({
        "Id": "total",
        "Expression": " + ".join(ids) if ids else "0",
        "Label": "Total requests (all models)",
        "ReturnData": True,
    })
    return {
        "AlarmName": "BedrockCache-TotalRequestsHigh",
        "AlarmDescription": (f"Total Bedrock requests across {len(models)} model(s) "
                             f"exceeded {threshold} in a 5-minute period."),
        "Metrics": queries,
        "EvaluationPeriods": 1,
        "Threshold": float(threshold),
        "ComparisonOperator": "GreaterThanThreshold",
        "TreatMissingData": "notBreaching",
        "AlarmActions": [topic_arn],
        "OKActions": [topic_arn],
    }


def hitrate_alarm_spec(model, floor, region, topic_arn):
    """Per-model alarm: CacheHitRate below a floor (a caching-regression signal)."""
    short = _short_name(model)
    return {
        "AlarmName": f"BedrockCache-LowHitRate-{short}",
        "AlarmDescription": (f"Cache hit rate for {model} dropped below {floor}% "
                             f"(possible cache misconfiguration or cost regression)."),
        "Namespace": NAMESPACE,
        "MetricName": "CacheHitRate",
        "Dimensions": [{"Name": "ModelId", "Value": model}],
        "Statistic": "Average",
        "Period": 300,
        "EvaluationPeriods": 3,        # 15 min sustained, to avoid flapping
        "DatapointsToAlarm": 3,
        "Threshold": float(floor),
        "ComparisonOperator": "LessThanThreshold",
        "TreatMissingData": "notBreaching",
        "AlarmActions": [topic_arn],
        "OKActions": [topic_arn],
    }


def discover_models(region):
    import boto3
    cw = boto3.client("cloudwatch", region_name=region)
    models = set()
    paginator = cw.get_paginator("list_metrics")
    for page in paginator.paginate(Namespace=NAMESPACE, MetricName="RequestCount"):
        for m in page.get("Metrics", []):
            dims = {d["Name"]: d["Value"] for d in m.get("Dimensions", [])}
            # Only the plain [ModelId] schema, to avoid summing a model twice
            # across its workspace/tenant copies.
            if set(dims.keys()) == {"ModelId"}:
                models.add(dims["ModelId"])
    return sorted(models)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--models", help="comma-separated model IDs")
    p.add_argument("--discover", action="store_true", help="discover models from metrics")
    p.add_argument("--request-threshold", type=float, default=1000,
                   help="alarm when total requests/5min exceed this")
    p.add_argument("--hitrate-floor", type=float, default=50,
                   help="alarm when a model's hit rate drops below this %%")
    p.add_argument("--email", help="email to subscribe to the SNS topic")
    p.add_argument("--region", default=DEFAULT_REGION)
    p.add_argument("--deploy", action="store_true", help="actually create the resources")
    args = p.parse_args(argv)

    models = [m.strip() for m in args.models.split(",")] if args.models else []
    if args.discover:
        import boto3  # noqa: F401  (ensure available before discovery)
        models = list(dict.fromkeys(models + discover_models(args.region)))

    if not models:
        print("No models given or discovered; nothing to alarm on.")
        return 1

    print(f"Models: {models}")
    print(f"Planned alarms:")
    print(f"  - BedrockCache-TotalRequestsHigh  (> {args.request_threshold} req / 5min)")
    for m in models:
        print(f"  - BedrockCache-LowHitRate-{_short_name(m)}  (< {args.hitrate_floor}%)")

    if not args.deploy:
        print("\n(dry run -- rerun with --deploy to create these)")
        return 0

    import boto3
    sns = boto3.client("sns", region_name=args.region)
    cw = boto3.client("cloudwatch", region_name=args.region)

    topic_arn = ensure_sns_topic(sns, args.email)
    print(f"SNS topic: {topic_arn}")

    cw.put_metric_alarm(**total_requests_alarm_spec(
        models, args.request_threshold, args.region, topic_arn))
    print("Created BedrockCache-TotalRequestsHigh")

    for m in models:
        cw.put_metric_alarm(**hitrate_alarm_spec(
            m, args.hitrate_floor, args.region, topic_arn))
        print(f"Created BedrockCache-LowHitRate-{_short_name(m)}")

    print("\nDone. If you subscribed an email, confirm it before alerts fire.")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
