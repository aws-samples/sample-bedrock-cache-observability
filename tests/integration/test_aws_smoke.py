"""Live log subscription -> Lambda -> metrics -> dashboard smoke test.

Run only against a designated test stack. This injects synthetic log data;
it does not invoke a Bedrock model or deploy infrastructure.
"""

from datetime import datetime, timedelta, timezone
import json
import time
from uuid import uuid4

import boto3
from botocore.config import Config
import pytest


pytestmark = pytest.mark.aws_smoke


def _invoke(client, function_name):
    response = client.invoke(FunctionName=function_name, InvocationType="RequestResponse",
                             Payload=b"{}")
    payload = response["Payload"].read()
    assert "FunctionError" not in response, f"Generator Lambda failed: {payload.decode()}"
    return json.loads(payload)


def test_deployed_log_subscription_publishes_metrics_and_refreshes_dashboard(request):
    region = request.config.getoption("--smoke-region")
    stack_name = request.config.getoption("--smoke-stack")
    session = boto3.Session(region_name=region)
    sdk_config = Config(retries={"mode": "standard", "max_attempts": 3},
                        connect_timeout=10, read_timeout=75)
    clients = {name: session.client(name, config=sdk_config)
               for name in ("cloudformation", "logs", "cloudwatch", "lambda", "events")}
    stack = clients["cloudformation"].describe_stacks(StackName=stack_name)["Stacks"][0]
    assert stack["StackStatus"] in {"CREATE_COMPLETE", "UPDATE_COMPLETE", "UPDATE_ROLLBACK_COMPLETE"}
    outputs = {item["OutputKey"]: item["OutputValue"] for item in stack["Outputs"]}
    required = {"ProcessorFunctionName", "GeneratorFunctionName", "InvocationLogGroupName",
                "DashboardName", "MetricsNamespace", "WorkspaceMetadataKey",
                "TenantMetadataKey", "RefreshRuleName"}
    assert required <= outputs.keys(), f"Stack is missing outputs: {required - outputs.keys()}"
    processor = clients["lambda"].get_function_configuration(
        FunctionName=outputs["ProcessorFunctionName"])
    generator = clients["lambda"].get_function_configuration(
        FunctionName=outputs["GeneratorFunctionName"])
    assert processor["State"] == generator["State"] == "Active"
    filters = clients["logs"].describe_subscription_filters(
        logGroupName=outputs["InvocationLogGroupName"])["subscriptionFilters"]
    subscription = next(item for item in filters
                        if item["destinationArn"] == processor["FunctionArn"])
    assert subscription["filterPattern"] == '{ $.schemaType = "ModelInvocationLog" }'
    rule = clients["events"].describe_rule(Name=outputs["RefreshRuleName"])
    assert rule["State"] == "ENABLED"
    targets = clients["events"].list_targets_by_rule(Rule=outputs["RefreshRuleName"])["Targets"]
    assert any(item["Arn"] == generator["FunctionArn"] for item in targets)

    run_id = uuid4().hex
    model = f"cdk-smoke-{run_id}"
    workspace = f"smoke-workspace-{run_id}"
    tenant = f"smoke-tenant-{run_id}"
    if outputs["WorkspaceMetadataKey"] == outputs["TenantMetadataKey"]:
        workspace = tenant
    stream_name = f"cdk-smoke/{run_id}"
    log_group = outputs["InvocationLogGroupName"]
    started = datetime.now(timezone.utc)
    record = {
        "schemaType": "ModelInvocationLog", "modelId": model,
        "requestMetadata": {
            outputs["WorkspaceMetadataKey"]: workspace,
            outputs["TenantMetadataKey"]: tenant,
        },
        "output": {"outputBodyJson": {"usage": {
            "inputTokens": 100, "outputTokens": 50,
            "cacheReadInputTokens": 800, "cacheWriteInputTokens": 100,
        }}},
    }
    invocation_message = json.dumps(record)
    # Exercise the deployed pattern with AWS's filter engine before testing delivery.
    filter_result = clients["logs"].test_metric_filter(
        filterPattern=subscription["filterPattern"],
        logEventMessages=[
            invocation_message,
            json.dumps({**record, "schemaType": "Other"}),
            json.dumps({**record, "schemaType": "ModelInvocationLogExtra"}),
            json.dumps({key: value for key, value in record.items() if key != "schemaType"}),
            json.dumps({"nested": record}),
            "unrelated non-JSON event",
        ],
    )
    assert [match["eventMessage"] for match in filter_result["matches"]] == [invocation_message]
    dimensions = [
        [{"Name": "ModelId", "Value": model}],
        [{"Name": "ModelId", "Value": model}, {"Name": "Workspace", "Value": workspace}],
        [{"Name": "Tenant", "Value": tenant}],
        [{"Name": "ModelId", "Value": model}, {"Name": "Tenant", "Value": tenant}],
    ]
    metric_checks = [
        (dims, metric, statistic, minimum)
        for dims in dimensions
        for metric, statistic, minimum in (
            ("CacheHitRate", "Average", 80),
            ("RequestCount", "Sum", 1),
            ("CacheReadInputTokens", "Sum", 800),
            ("CacheWriteInputTokens", "Sum", 100),
            ("InputTokens", "Sum", 100),
            ("OutputTokens", "Sum", 50),
        )
    ]
    deadline = time.monotonic() + request.config.getoption("--smoke-timeout")
    clients["logs"].create_log_stream(logGroupName=log_group, logStreamName=stream_name)
    try:
        clients["logs"].put_log_events(
            logGroupName=log_group, logStreamName=stream_name,
            logEvents=[{"timestamp": int(started.timestamp() * 1000), "message": invocation_message}],
        )
        pending = list(metric_checks)
        while pending and time.monotonic() < deadline:
            remaining = []
            for dims, metric, statistic, minimum in pending:
                points = clients["cloudwatch"].get_metric_statistics(
                    Namespace=outputs["MetricsNamespace"], MetricName=metric, Dimensions=dims,
                    StartTime=started - timedelta(minutes=5),
                    EndTime=datetime.now(timezone.utc) + timedelta(minutes=1),
                    Period=60, Statistics=[statistic],
                )["Datapoints"]
                if not points:
                    remaining.append((dims, metric, statistic, minimum))
                elif metric == "CacheHitRate":
                    assert all(point[statistic] == pytest.approx(80) for point in points)
                else:
                    # Logs subscriptions deliver at least once; duplicate counts are acceptable.
                    assert sum(point[statistic] for point in points) >= minimum
            pending = remaining
            if pending:
                time.sleep(min(15, max(0, deadline - time.monotonic())))
        assert not pending, (
            f"Timed out waiting for {len(pending)} metrics. Check the processor logs, "
            f"subscription permission, and namespace {outputs['MetricsNamespace']}."
        )

        # ListMetrics discovery can lag metric retrieval by up to 15 minutes.
        last_result = None
        while time.monotonic() < deadline:
            last_result = _invoke(clients["lambda"], outputs["GeneratorFunctionName"])
            assert not last_result.get("warnings"), f"Dashboard validation: {last_result}"
            dashboard = clients["cloudwatch"].get_dashboard(DashboardName=outputs["DashboardName"])
            body = json.loads(dashboard["DashboardBody"])
            serialized = json.dumps(body)
            if last_result.get("deployed") and model in serialized and workspace in serialized:
                assert outputs["MetricsNamespace"] in serialized
                assert any(variable["property"] == "Tenant" for variable in body.get("variables", []))
                return
            time.sleep(min(20, max(0, deadline - time.monotonic())))
        pytest.fail(f"Generator did not discover the smoke metrics before timeout: {last_result}")
    finally:
        clients["logs"].delete_log_stream(logGroupName=log_group, logStreamName=stream_name)
