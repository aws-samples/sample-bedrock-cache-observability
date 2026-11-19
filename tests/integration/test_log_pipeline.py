"""Exercise both runtime handlers and the SDK boundary without AWS access."""

import base64
import gzip
import json

import boto3
from botocore.stub import Stubber

from bedrock_cache_monitor import bedrock_log_processor as processor
from bedrock_cache_monitor import dashboard_generator as generator


def test_subscription_payload_flows_into_metrics_discovery_and_dashboard(monkeypatch):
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
        "requestMetadata": {"workspace": "test-workspace", "customer": "test-tenant"},
        "output": {"outputBodyJson": {"usage": {
            "inputTokens": 100, "outputTokens": 50,
            "cacheReadInputTokens": 800, "cacheWriteInputTokens": 100,
        }}},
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
    payload = {"logEvents": [{"message": json.dumps(record)}]}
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
        assert processor.lambda_handler(event) == {"records": 1, "datapoints": 24}
        assert generator.lambda_handler({}) == {
            "deployed": True, "models": 1, "workspaces": 1, "tenants": 1, "warnings": [],
        }
        stub.assert_no_pending_responses()
