"""Exercise both runtime handlers and the SDK boundary without AWS access."""

import base64
import gzip
import json

import boto3
from botocore.stub import Stubber

from bedrock_cache_monitor import bedrock_log_processor as processor
from bedrock_cache_monitor import dashboard_generator as generator


def test_discovery_skips_unsafe_historical_workspace_and_tenant_values(monkeypatch):
    cloudwatch = boto3.client("cloudwatch", region_name="us-east-2",
                             aws_access_key_id="testing", aws_secret_access_key="testing")
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: cloudwatch)
    historical = [
        ("Workspace", 'team" OR MetricName="RequestCount'),
        ("Workspace", "team'one"), ("Workspace", "a" * 2000),
        ("Workspace", "café"), ("Workspace", "team\n"),
        ("Workspace", "team-a"), ("Workspace", "team-b"),
        ("Tenant", 'tenant"one'), ("Tenant", "tenant-a"),
    ]
    metrics = [
        {"Namespace": generator.NAMESPACE, "MetricName": "CacheHitRate", "Dimensions": [
            {"Name": "ModelId", "Value": "safe-model"}, {"Name": name, "Value": value},
        ]}
        for name, value in historical
    ]
    with Stubber(cloudwatch) as stub:
        stub.add_response(
            "list_metrics", {"Metrics": metrics},
            {"Namespace": generator.NAMESPACE, "MetricName": "CacheHitRate"},
        )
        assert generator.discover_models_and_workspaces() == (
            ["safe-model"], ["team-a", "team-b"], ["tenant-a"],
        )
        stub.assert_no_pending_responses()


def test_subscription_payload_flows_into_metrics_discovery_and_dashboard(monkeypatch, caplog):
    cloudwatch = boto3.client("cloudwatch", region_name="us-east-2",
                             aws_access_key_id="testing", aws_secret_access_key="testing")
    namespace = "Smoke/PromptCache"
    monkeypatch.setattr(processor, "DEFAULT_NAMESPACE", namespace)
    monkeypatch.setattr(generator, "NAMESPACE", namespace)
    monkeypatch.setattr(generator, "DASHBOARD_NAME", "smoke-dashboard")
    monkeypatch.setenv("REGION", "us-east-2")
    monkeypatch.setattr(processor, "WORKSPACE_KEY", "workspace")
    monkeypatch.setattr(processor, "TENANT_KEY", "customer")
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: cloudwatch)
    record = {
        "schemaType": "ModelInvocationLog", "modelId": "test-model",
        "operation": "InvokeModelWithResponseStream",
        "requestMetadata": {"workspace": "test-workspace", "customer": "test-tenant"},
        "input": {"inputTokenCount": 100, "cacheReadInputTokenCount": 800,
                  "cacheWriteInputTokenCount": 100},
        "output": {"outputTokenCount": 50, "outputBodyJson": [
            {"type": "message_delta", "usage": {"output_tokens": 50}},
        ]},
    }
    dimensions = [
        [{"Name": "ModelId", "Value": "test-model"}],
        [{"Name": "ModelId", "Value": "test-model"}, {"Name": "Workspace", "Value": "test-workspace"}],
        [{"Name": "Tenant", "Value": "test-tenant"}],
        [{"Name": "ModelId", "Value": "test-model"}, {"Name": "Tenant", "Value": "test-tenant"}],
    ]
    values = {
        "CacheHitRate": (80, "Percent"), "CacheReadInputTokens": (800, "Count"),
        "CacheWriteInputTokens": (100, "Count"), "InputTokens": (100, "Count"),
        "OutputTokens": (50, "Count"), "RequestCount": (1, "Count"),
    }
    expected_metrics = [
        {"MetricName": name, "Value": value, "Unit": unit, "Dimensions": dims}
        for name, (value, unit) in values.items() for dims in dimensions
    ]
    expected_metrics.append({"MetricName": "SkippedLogRecords", "Value": 2, "Unit": "Count"})
    # Keep the runtime's schema check even though the subscription filters upstream.
    unrelated = [
        {**record, "schemaType": "Other"},
        {**record, "schemaType": "ModelInvocationLogExtra"},
        {key: value for key, value in record.items() if key != "schemaType"},
        {"nested": record},
    ]
    malformed = [
        {**record, "requestId": "bad-output", "operation": "InvokeModel",
         "output": ["sensitive-payload"]},
        {**record, "requestId": "bad-model", "modelId": {"id": "sensitive-model"}},
    ]
    payload = {"logEvents": [
        {"message": json.dumps(item)} for item in [*malformed, record, *unrelated]
    ]}
    event = {"awslogs": {"data": base64.b64encode(gzip.compress(json.dumps(payload).encode())).decode()}}
    body = generator.build_dashboard_body(["test-model"], ["test-workspace"], "us-east-2",
                                          tenants=["test-tenant"])
    with Stubber(cloudwatch) as stub:
        stub.add_response("put_metric_data", {},
                          {"Namespace": namespace, "MetricData": expected_metrics})
        stub.add_response("list_metrics", {"Metrics": [
            {"Namespace": namespace, "MetricName": "CacheHitRate", "Dimensions": dims}
            for dims in dimensions
        ]}, {"Namespace": namespace, "MetricName": "CacheHitRate"})
        stub.add_response("put_dashboard", {"DashboardValidationMessages": []},
                          {"DashboardName": "smoke-dashboard", "DashboardBody": json.dumps(body)})
        assert processor.lambda_handler(event) == {"records": 3, "datapoints": 25}
        assert generator.lambda_handler({}) == {
            "deployed": True, "models": 1, "workspaces": 1, "tenants": 1, "warnings": [],
        }
        stub.assert_no_pending_responses()
    assert "bad-output" in caplog.text
    assert "InvokeModel" in caplog.text
    assert "bad-model" in caplog.text
    assert "sensitive-" not in caplog.text
