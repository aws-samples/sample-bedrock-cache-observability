"""
Dashboard generator for the Bedrock cache metrics dashboard.

Builds the CloudWatch dashboard body programmatically from a list of models
(and optional workspaces), so charts scale to new models without hand-editing
JSON. Two layers stay dynamic vs. the static file:

  - Account-wide KPI tiles use SEARCH expressions, so they are already
    model-agnostic (they pick up any model automatically).
  - Per-model and per-workspace line charts are GENERATED here, one series per
    model/workspace, so a newly seen model gets its own line.

Usage:
  - As a library:   build_dashboard_body(models, workspaces, region) -> dict
  - As a CLI:       python -m bedrock_cache_monitor.dashboard_generator --deploy
                    python -m bedrock_cache_monitor.dashboard_generator --discover --deploy
                    python -m bedrock_cache_monitor.dashboard_generator --models a,b --workspaces x,y
  - As a Lambda:    handler `bedrock_cache_monitor.dashboard_generator.lambda_handler`
                    (discovers models/workspaces from metrics, then put_dashboard)

The generator is pure/testable: build_* functions take plain data and return
plain dicts; only discover_* and deploy touch AWS.
"""

from __future__ import annotations

import argparse
import json
import os

from bedrock_cache_monitor.bedrock_log_processor import _dimension_value

NAMESPACE = os.environ.get("METRICS_NAMESPACE", "Bedrock/PromptCaching")
DEFAULT_REGION = os.environ.get("REGION", "us-east-2")
DASHBOARD_NAME = os.environ.get("DASHBOARD_NAME", "BedrockPromptCacheHitRate")

# ---- small widget builders (pure) ---------------------------------------


def _text(x, y, w, h, markdown):
    return {"type": "text", "x": x, "y": y, "width": w, "height": h,
            "properties": {"markdown": markdown}}


def _agg_search(metric_name):
    """Account-wide Sum over all models for one metric (SEARCH expression)."""
    return (f"SUM(SEARCH('{{{NAMESPACE},ModelId}} "
            f"MetricName=\"{metric_name}\"', 'Sum', 300))")


def _kpi_tile(x, y, title, metric_name, region, expr=None):
    """Account-wide single-value tile with a trend sparkline (SEARCH-based)."""
    expression = expr or _agg_search(metric_name)
    return {
        "type": "metric", "x": x, "y": y, "width": 6, "height": 5,
        "properties": {
            "title": title, "region": region, "view": "singleValue",
            "sparkline": True, "period": 300, "stat": "Sum",
            "setPeriodToTimeRange": True,
            "metrics": [[{"expression": expression, "label": title, "id": "e"}]],
        },
    }


def _cache_read_ratio_tile(x, y, region):
    """100 * reads / (reads + writes + uncached), account-wide."""
    reads = _agg_search("CacheReadInputTokens")
    writes = _agg_search("CacheWriteInputTokens")
    uncached = _agg_search("InputTokens")
    return {
        "type": "metric", "x": x, "y": y, "width": 6, "height": 5,
        "properties": {
            "title": "Cache read ratio", "region": region, "view": "singleValue",
            "sparkline": True, "period": 300, "stat": "Sum",
            "setPeriodToTimeRange": True, "yAxis": {"left": {"min": 0, "max": 100}},
            "metrics": [
                [{"expression": reads, "label": "reads", "id": "agg_read", "visible": False}],
                [{"expression": f"{reads} + {writes} + {uncached}",
                  "label": "total input", "id": "agg_total", "visible": False}],
                [{"expression": "100 * agg_read / agg_total",
                  "label": "Cache read ratio (%)", "id": "e_ratio"}],
            ],
        },
    }


def _reads_per_write_tile(x, y, region):
    """Cache reads / writes, account-wide."""
    reads = _agg_search("CacheReadInputTokens")
    writes = _agg_search("CacheWriteInputTokens")
    return {
        "type": "metric", "x": x, "y": y, "width": 6, "height": 5,
        "properties": {
            "title": "Cache reads per write", "region": region,
            "view": "singleValue", "sparkline": True, "period": 300, "stat": "Sum",
            "setPeriodToTimeRange": True,
            "metrics": [
                [{"expression": reads, "label": "reads", "id": "rpw_read", "visible": False}],
                [{"expression": writes, "label": "writes", "id": "rpw_write", "visible": False}],
                [{"expression": "rpw_read / rpw_write",
                  "label": "Cache reads per write (x)", "id": "e_rpw"}],
            ],
        },
    }


def build_requests_by_model_widget(x, y, models, region):
    return {
        "type": "metric", "x": x, "y": y, "width": 12, "height": 5,
        "properties": {
            "title": "Requests by Model", "region": region,
            "view": "timeSeries", "stacked": True, "period": 300, "stat": "Sum",
            "metrics": _per_model_series("RequestCount", models),
        },
    }


def _per_model_series(metric_name, models, namespace=NAMESPACE, label_suffix=""):
    """One [namespace, metric, ModelId, <id>] series per model."""
    series = []
    for m in models:
        label = m.split(".")[-1] + label_suffix
        series.append([namespace, metric_name, "ModelId", m, {"label": label}])
    return series


def build_hit_rate_widget(x, y, models, region):
    return {
        "type": "metric", "x": x, "y": y, "width": 12, "height": 8,
        "properties": {
            "title": "Cache Hit Rate (%) by Model",
            "region": region, "view": "timeSeries", "stacked": False,
            "period": 60, "stat": "Average",
            "yAxis": {"left": {"min": 0, "max": 100}},
            "metrics": _per_model_series("CacheHitRate", models),
        },
    }


def build_read_write_widget(x, y, models, region):
    metrics = []
    for m in models:
        short = m.split(".")[-1]
        metrics.append([NAMESPACE, "CacheReadInputTokens", "ModelId", m,
                        {"label": f"{short} read"}])
        metrics.append([NAMESPACE, "CacheWriteInputTokens", "ModelId", m,
                        {"label": f"{short} write"}])
    return {
        "type": "metric", "x": x, "y": y, "width": 12, "height": 8,
        "properties": {
            "title": "Cache Read vs Write Tokens by Model",
            "region": region, "view": "timeSeries", "stacked": False,
            "period": 60, "stat": "Sum", "metrics": metrics,
        },
    }


def build_workspace_hit_rate_widget(x, y, workspaces, region):
    metrics = []
    for ws in workspaces:
        if _dimension_value(ws) is None:
            continue
        expr = (f"AVG(SEARCH('{{{NAMESPACE},ModelId,Workspace}} "
                f"MetricName=\"CacheHitRate\" Workspace=\"{ws}\"', 'Average', 300))")
        metrics.append([{"expression": expr, "label": ws, "id": f"ws{len(metrics)}"}])
    return {
        "type": "metric", "x": x, "y": y, "width": 12, "height": 7,
        "properties": {
            "title": "Cache Hit Rate (%) by Workspace",
            "region": region, "view": "timeSeries", "stacked": False,
            "period": 300, "stat": "Average",
            "yAxis": {"left": {"min": 0, "max": 100}},
            "metrics": metrics,
        },
    }


# ---- full-dashboard assembly (pure) -------------------------------------


def build_tenant_variable(has_tenants: bool):
    """A top-of-dashboard 'Tenant' dropdown, populated from the Tenant dimension.

    CloudWatch renders `variables` with inputType 'select' as a selector at the
    top of the dashboard. `populateFrom` auto-fills the choices from every value
    of the Tenant dimension seen in the search, so new tenants appear in the
    dropdown automatically. Returns None when there are no tenants (so we don't
    render an empty dropdown).
    """
    if not has_tenants:
        return None
    return [{
        "type": "property",
        "property": "Tenant",
        "inputType": "select",
        "id": "tenant",
        "label": "Tenant",
        "search": f"{NAMESPACE} MetricName=\"CacheHitRate\"",
        "populateFrom": "Tenant",
    }]


def build_dashboard_body(models, workspaces=None, region=DEFAULT_REGION,
                         tenants=None) -> dict:
    """Assemble the complete dashboard body dict from models + workspaces.

    Layout: header, KPI tiles (account-wide), per-model hit-rate + read/write,
    a "how to read" panel, and a workspace section when workspaces are provided. When `tenants` are present, a top-of-page
    'Tenant' dropdown is added so one dashboard filters by customer.
    """
    models = list(dict.fromkeys(models))          # de-dupe, keep order
    workspaces = list(dict.fromkeys(
        ws for ws in (workspaces or []) if _dimension_value(ws) is not None
    ))
    tenants = list(dict.fromkeys(
        tenant for tenant in (tenants or []) if _dimension_value(tenant) is not None
    ))
    widgets = []

    # Header.
    widgets.append(_text(0, 0, 24, 2,
        "# Bedrock Cache Hit Rate (auto-generated)\nRegenerated from the models "
        "and workspaces currently present in CloudWatch metrics. KPI tiles and "
        "ratios use SEARCH (model-agnostic); "
        "per-model and per-workspace charts render one series per discovered "
        "model/workspace, so new models appear automatically."))

    # KPI row 1 (account-wide).
    widgets.append(_kpi_tile(0, 2, "Uncached input tokens", "InputTokens", region))
    widgets.append(_kpi_tile(6, 2, "Cache read tokens", "CacheReadInputTokens", region))
    widgets.append(_kpi_tile(12, 2, "Cache write tokens", "CacheWriteInputTokens", region))
    widgets.append(_cache_read_ratio_tile(18, 2, region))

    # KPI row 2 + requests-by-model.
    widgets.append(_reads_per_write_tile(0, 7, region))
    widgets.append(_kpi_tile(6, 7, "Total requests", "RequestCount", region))
    widgets.append(build_requests_by_model_widget(12, 7, models, region))

    # Per-model charts.
    widgets.append(build_hit_rate_widget(0, 12, models, region))
    widgets.append(build_read_write_widget(12, 12, models, region))

    next_y = 20

    # "How to read" panel.
    widgets.append(_text(0, next_y, 24, 4,
        "## How to read this dashboard\n"
        "- **KPI tiles**: account-wide totals over the range. **Cache read "
        "ratio** = reads / (reads + writes + uncached). **Cache reads per "
        "write** = reads / writes (higher = better reuse).\n"
        "- **Cache Hit Rate by Model**: higher is better; cold calls ~0% (write), "
        "warm calls climb toward ~100% (read).\n"
        "- **Read vs write tokens**: one write followed by many reads is healthy; "
        "repeated writes mean the cached prefix keeps changing or expiring."))
    next_y += 4

    # Workspace section (only if any workspaces discovered).
    if workspaces:
        widgets.append(_text(0, next_y, 24, 1,
            "# Grouped by Workspace\nOne hit-rate series per discovered workspace."))
        widgets.append(build_workspace_hit_rate_widget(0, next_y + 1, workspaces, region))

    body = {"widgets": widgets}
    tenant_var = build_tenant_variable(bool(tenants))
    if tenant_var:
        # The dropdown binds to widgets whose metrics carry the Tenant dimension.
        # It filters those; account-wide SEARCH tiles remain account-wide.
        body["variables"] = tenant_var
    return body


# ---- AWS-touching helpers (discover + deploy) ---------------------------


def discover_models_and_workspaces(region=DEFAULT_REGION):
    """Scan existing metrics to find every ModelId, Workspace and Tenant in use.

    Looks at CacheHitRate in the prompt-caching namespace. Returns
    (models, workspaces, tenants) sorted for stable output. Invalid historical
    workspace/tenant values are omitted.
    """
    import boto3
    cw = boto3.client("cloudwatch", region_name=region)
    models, workspaces, tenants = set(), set(), set()

    paginator = cw.get_paginator("list_metrics")
    for page in paginator.paginate(Namespace=NAMESPACE, MetricName="CacheHitRate"):
        for m in page.get("Metrics", []):
            dims = {d["Name"]: d["Value"] for d in m.get("Dimensions", [])}
            # Skip legacy ARN-form IDs; the processor now publishes short IDs.
            if "ModelId" in dims and not dims["ModelId"].startswith("arn:"):
                models.add(dims["ModelId"])
            workspace = _dimension_value(dims.get("Workspace"))
            tenant = _dimension_value(dims.get("Tenant"))
            if workspace is not None:
                workspaces.add(workspace)
            if tenant is not None:
                tenants.add(tenant)

    return sorted(models), sorted(workspaces), sorted(tenants)


def deploy(body: dict, name=DASHBOARD_NAME, region=DEFAULT_REGION):
    import boto3
    cw = boto3.client("cloudwatch", region_name=region)
    resp = cw.put_dashboard(DashboardName=name, DashboardBody=json.dumps(body))
    return resp.get("DashboardValidationMessages", [])


# ---- CLI + Lambda entry points ------------------------------------------


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--models", help="comma-separated model IDs")
    p.add_argument("--workspaces", help="comma-separated workspace names")
    p.add_argument("--tenants", help="comma-separated tenant names")
    p.add_argument("--discover", action="store_true",
                   help="auto-discover models/workspaces/tenants from existing metrics")
    p.add_argument("--deploy", action="store_true", help="put_dashboard to CloudWatch")
    p.add_argument("--region", default=DEFAULT_REGION)
    p.add_argument("--out", help="write the dashboard body JSON to this file")
    args = p.parse_args(argv)

    models = [m.strip() for m in args.models.split(",")] if args.models else []
    workspaces = [w.strip() for w in args.workspaces.split(",")] if args.workspaces else []
    tenants = [t.strip() for t in args.tenants.split(",")] if args.tenants else []

    if args.discover:
        dm, dw, dt = discover_models_and_workspaces(args.region)
        models = list(dict.fromkeys(models + dm))
        workspaces = list(dict.fromkeys(workspaces + dw))
        tenants = list(dict.fromkeys(tenants + dt))
        print(f"Discovered {len(dm)} model(s), {len(dw)} workspace(s), {len(dt)} tenant(s).")

    if not models:
        print("No models given or discovered; nothing to build.")
        return 1

    body = build_dashboard_body(models, workspaces, args.region, tenants=tenants)
    print(f"Built dashboard with {len(body['widgets'])} widget(s) "
          f"for {len(models)} model(s), {len(workspaces)} workspace(s), "
          f"{len(tenants)} tenant(s).")

    if args.out:
        with open(args.out, "w") as f:
            json.dump(body, f, indent=2)
        print(f"Wrote {args.out}")

    if args.deploy:
        msgs = deploy(body, region=args.region)
        print("Deployed." if not msgs else f"Deployed with warnings: {msgs}")

    return 0


def lambda_handler(event, context=None):
    """Discover models/workspaces from metrics and (re)deploy the dashboard.

    Intended for a low-frequency schedule (e.g. hourly EventBridge), NOT per
    log event -- put_dashboard replaces the whole body and shouldn't run hot.
    """
    region = os.environ.get("REGION", DEFAULT_REGION)
    models, workspaces, tenants = discover_models_and_workspaces(region)
    if not models:
        return {"deployed": False, "reason": "no models found"}
    body = build_dashboard_body(models, workspaces, region, tenants=tenants)
    msgs = deploy(body, name=DASHBOARD_NAME, region=region)
    return {"deployed": True, "models": len(models),
            "workspaces": len(workspaces), "tenants": len(tenants),
            "warnings": msgs}


if __name__ == "__main__":
    import sys
    sys.exit(main())
