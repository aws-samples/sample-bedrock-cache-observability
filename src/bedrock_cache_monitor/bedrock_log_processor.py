"""
Bedrock invocation-log processor (Lambda) -- the "native, no request-path
plumbing" measurement plane.

Instead of wrapping every Bedrock call, this reads what Bedrock ALREADY records
when you enable model invocation logging, and republishes the same derived cache
metrics the dashboard uses. Because Bedrock logs every invocation itself, this
covers ANY model -- including one launched after this code was deployed -- with
zero application changes and nothing in the request path.

How it fits the hybrid:
  - MEASUREMENT plane (this file): passive, universal, after-the-fact. Computes
    hit rate / tokens / request counts / (optionally) workspace from logs.
  - OPTIMIZATION plane (unified_bedrock_cache.py): synchronous, in-path. The only
    place that can SERVE a cached response. Adopt where you want savings.

IMPORTANT COVERAGE LIMITATION (per AWS docs):
  Model invocation logging captures calls through the `bedrock-runtime` endpoint
  only (Converse, ConverseStream, InvokeModel, InvokeModelWithResponseStream,
  incl. the OpenAI-compatible APIs on that endpoint). Calls through
  `bedrock-mantle` (the Responses API path used by GPT-5.6) are NOT logged, so
  those won't appear here. Keep the in-path wrapper for mantle-only models.

  Also: the cache token counts are NOT top-level fields. They live inside
  `output.outputBodyJson.usage` (the raw Converse `usage` block). This module
  digs them out; it degrades to 0 when a model/response omits them.

Deploy as a Lambda with a CloudWatch Logs subscription on your Bedrock
invocation log group.
Handler: `bedrock_cache_monitor.bedrock_log_processor.lambda_handler`.
Env: METRICS_NAMESPACE (default Bedrock/PromptCaching), WORKSPACE_METADATA_KEY
(default "team"), TENANT_METADATA_KEY (default "tenant"), MAX_DIMENSION_VALUES
(default 100, separate Workspace/Tenant caps per execution environment), REGION.

Requires: boto3 (provided by the Lambda runtime).
"""

from __future__ import annotations

import base64
import gzip
import json
import logging
import os
import re

from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

DEFAULT_NAMESPACE = os.environ.get("METRICS_NAMESPACE", "Bedrock/PromptCaching")
# requestMetadata key to use as the Workspace dimension (team / app / env).
WORKSPACE_KEY = os.environ.get("WORKSPACE_METADATA_KEY", "team")
# requestMetadata key to use as the Tenant dimension (per-customer grouping).
TENANT_KEY = os.environ.get("TENANT_METADATA_KEY", "tenant")
DIMENSION_VALUE_PATTERN = re.compile(r"[A-Za-z0-9._:/+@-]{1,64}")


def _dimension_value(value) -> str | None:
    """Keep safe tag identifiers exactly as supplied; reject all other values."""
    if isinstance(value, str) and DIMENSION_VALUE_PATTERN.fullmatch(value):
        return value
    return None


def _max_dimension_values() -> int:
    """Validate manual deployment configuration before any metrics are sent."""
    message = "MAX_DIMENSION_VALUES must be an integer between 0 and 1000."
    try:
        limit = int(os.environ.get("MAX_DIMENSION_VALUES", "100"))
    except ValueError:
        raise ValueError(message) from None
    if not 0 <= limit <= 1000:
        raise ValueError(message)
    return limit


class _DimensionValueLimiter:
    """Admit first-seen valid identifiers, without eviction or tenant merging."""

    def __init__(self, limit: int):
        self.limit = limit
        self.values: dict[str, set[str]] = {"Workspace": set(), "Tenant": set()}
        self.overflowed: set[str] = set()

    def admit(self, dimension: str, value: str | None) -> str | None:
        if value is None:
            return None
        seen = self.values[dimension]
        if value in seen:
            return value
        if len(seen) >= self.limit:
            if dimension not in self.overflowed:
                logger.warning("Dimension cap reached: dimension=%s limit=%d; omitting new values.",
                               dimension, self.limit)
                self.overflowed.add(dimension)
            return None
        seen.add(value)
        return value


# Survives warm invocations; each new execution environment has its own empty cap.
# Never evict values: doing so would allow unlimited churn within this environment.
_DIMENSION_LIMITER = _DimensionValueLimiter(_max_dimension_values())


def _safe_int(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def extract_cache_usage(record: dict) -> dict:
    """Pull token counts from one ModelInvocationLog record.

    The cache counts are nested in output.outputBodyJson.usage; the plain input
    token count is at input.inputTokenCount. We reconcile both so the derived
    numbers match the in-path wrapper's definitions.

    Returns dict with cacheRead, cacheWrite, uncachedInput, output.
    """
    output = record.get("output", {}) or {}
    body = output.get("outputBodyJson", {}) or {}
    usage = body.get("usage", {}) or {}

    cache_read = _safe_int(usage.get("cacheReadInputTokens")
                           or usage.get("cacheReadInputTokenCount"))
    cache_write = _safe_int(usage.get("cacheWriteInputTokens")
                            or usage.get("cacheWriteInputTokenCount"))

    # Prefer the usage block's own inputTokens (non-cached) when present; fall
    # back to the top-level inputTokenCount the log always carries.
    uncached = usage.get("inputTokens")
    if uncached is None:
        uncached = (record.get("input", {}) or {}).get("inputTokenCount", 0)
    uncached = _safe_int(uncached)

    out_tokens = usage.get("outputTokens")
    if out_tokens is None:
        out_tokens = output.get("outputTokenCount", 0)
    out_tokens = _safe_int(out_tokens)

    return {"cacheRead": cache_read, "cacheWrite": cache_write,
            "uncachedInput": uncached, "output": out_tokens}


def compute_hit_rate(usage: dict) -> float:
    total = usage["cacheRead"] + usage["cacheWrite"] + usage["uncachedInput"]
    if total == 0:
        return 0.0
    return round((usage["cacheRead"] / total) * 100.0, 2)


def workspace_of(record: dict) -> str | None:
    """Derive the Workspace dimension from the caller's requestMetadata.

    Bedrock lets callers tag requests with arbitrary key-values (requestMetadata);
    we read a configurable key (default "team"). Absent or invalid values omit
    the Workspace dimension while preserving model aggregates.
    """
    md = record.get("requestMetadata")
    return _dimension_value(md.get(WORKSPACE_KEY)) if isinstance(md, dict) else None


def tenant_of(record: dict) -> str | None:
    """Derive the Tenant dimension from the caller's requestMetadata.

    Tenant groups traffic by customer for multi-tenant dashboards. Read from a
    configurable key (default "tenant"). Absent or invalid values omit the
    Tenant dimension while preserving model aggregates.
    """
    md = record.get("requestMetadata")
    return _dimension_value(md.get(TENANT_KEY)) if isinstance(md, dict) else None


def normalize_model_id(model_id: str) -> str:
    """Reduce an ARN to its short model or inference-profile ID.

    Invocation logs record `modelId` as whatever the caller passed, which is
    often a full ARN, for example
    `arn:aws:bedrock:us-east-2:123456789012:inference-profile/us.openai.gpt-6-astra`.
    Without normalization the same model appears under two ModelId values,
    which splits its metrics and doubles its billable series.
    """
    if model_id and model_id.startswith("arn:"):
        return model_id.rsplit("/", 1)[-1]
    return model_id


def build_metric_data(record: dict, namespace_hint: str | None = None) -> list[dict]:
    """Turn one log record into PutMetricData entries.

    Publishes six metrics under the [ModelId], [ModelId, Workspace], [Tenant],
    and [ModelId, Tenant] dimension sets (see _fan_out_dimensions). Invalid or
    over-cap tags omit their schemas; the model aggregate always remains.
    """
    model_id = normalize_model_id(record.get("modelId"))
    if not model_id:
        return []

    usage = extract_cache_usage(record)
    hit_rate = compute_hit_rate(usage)
    workspace = _DIMENSION_LIMITER.admit("Workspace", workspace_of(record))
    tenant = _DIMENSION_LIMITER.admit("Tenant", tenant_of(record))

    values = {
        "CacheHitRate": (hit_rate, "Percent"),
        "CacheReadInputTokens": (usage["cacheRead"], "Count"),
        "CacheWriteInputTokens": (usage["cacheWrite"], "Count"),
        "InputTokens": (usage["uncachedInput"], "Count"),
        "OutputTokens": (usage["output"], "Count"),
        "RequestCount": (1, "Count"),
    }

    return _fan_out_dimensions(model_id, workspace, values, tenant=tenant)


def _fan_out_dimensions(model_id, workspace, values, tenant=None):
    """Publish each metric under multiple dimension schemas so the dashboard can
    group by model, workspace, and tenant without double-counting.

    CloudWatch treats each unique dimension set as its own metric, and a SEARCH
    matches only its exact schema. Schemas emitted:
        [ModelId]                     -> per-model
        [ModelId, Workspace]          -> per-workspace (if workspace set)
        [Tenant]                      -> per-tenant     (if tenant set)
        [ModelId, Tenant]             -> per-tenant, per-model (if tenant set)
    """
    model_dim = {"Name": "ModelId", "Value": model_id}
    schemas = [[model_dim]]
    if workspace:
        schemas.append([model_dim, {"Name": "Workspace", "Value": workspace}])
    if tenant:
        tenant_dim = {"Name": "Tenant", "Value": tenant}
        schemas.append([tenant_dim])
        schemas.append([model_dim, tenant_dim])
    data = []
    for name, (value, unit) in values.items():
        for dims in schemas:
            data.append({"MetricName": name, "Value": float(value),
                         "Unit": unit, "Dimensions": dims})
    return data


def iter_log_records(event: dict):
    """Yield ModelInvocationLog records from a CloudWatch Logs Lambda event.

    CloudWatch Logs subscription events arrive as base64-gzipped JSON under
    event['awslogs']['data'], containing a batch of logEvents whose `message`
    is the JSON log line. S3-delivered logs (gzipped JSON lines) can be fed
    through the same record parser via a different trigger.
    """
    data = (event or {}).get("awslogs", {}).get("data")
    if not data:
        return
    payload = json.loads(gzip.decompress(base64.b64decode(data)))
    for entry in payload.get("logEvents", []):
        try:
            record = json.loads(entry["message"])
        except (KeyError, json.JSONDecodeError):
            continue
        if record.get("schemaType") == "ModelInvocationLog":
            yield record


def lambda_handler(event, context=None):
    """Entry point. Parses the log batch and publishes derived cache metrics.

    Returns a small summary dict for logging/testing.
    """
    import boto3
    cw = boto3.client("cloudwatch", region_name=os.environ.get("REGION"))

    metric_data = []
    records = 0
    for record in iter_log_records(event):
        records += 1
        metric_data.extend(build_metric_data(record))

    # CloudWatch caps PutMetricData at 1000 metrics per call; chunk to be safe.
    published = 0
    for i in range(0, len(metric_data), 1000):
        chunk = metric_data[i:i + 1000]
        if chunk:
            try:
                cw.put_metric_data(Namespace=DEFAULT_NAMESPACE, MetricData=chunk)
            except ClientError as error:
                # Error messages can echo rejected values; log no message or payload.
                code = error.response.get("Error", {}).get("Code", "Unknown")
                logger.warning("PutMetricData failed: code=%s datapoints=%d", code, len(chunk))
            else:
                published += len(chunk)

    logger.info("Processed %d log record(s); published %d metric datapoint(s).",
                records, published)
    return {"records": records, "datapoints": published}
