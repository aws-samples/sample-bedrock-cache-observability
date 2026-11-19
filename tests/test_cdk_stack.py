"""Check deployable wiring and ownership, without an AWS account."""

import json

import pytest

cdk = pytest.importorskip("aws_cdk", reason="Install .[infra] to run CDK tests.")
from aws_cdk.assertions import Match, Template

from infra.config import DeploymentConfig
from infra.stack import BedrockCacheStack


def template(tmp_path, **config):
    app = cdk.App(outdir=str(tmp_path / "cdk.out"))
    stack = BedrockCacheStack(app, "TestMonitor", config=DeploymentConfig(**config),
                             env=cdk.Environment(account="111111111111", region="us-east-2"))
    return Template.from_stack(stack)


def statements(result):
    for policy in result.find_resources("AWS::IAM::Policy").values():
        yield from policy["Properties"]["PolicyDocument"]["Statement"]


def test_managed_stack_wires_the_log_pipeline_and_schedule(tmp_path):
    result = template(tmp_path, logging_mode="managed", metrics_namespace="Smoke/Cache")
    for handler in ("bedrock_log_processor", "dashboard_generator"):
        result.has_resource_properties("AWS::Lambda::Function", {
            "Runtime": "python3.13",
            "Handler": f"bedrock_cache_monitor.{handler}.lambda_handler",
            "Environment": {"Variables": Match.object_like({"METRICS_NAMESPACE": "Smoke/Cache"})},
        })
    result.resource_count_is("AWS::Logs::SubscriptionFilter", 1)
    result.has_resource_properties("AWS::Lambda::Permission", {
        "Principal": "logs.amazonaws.com", "Action": "lambda:InvokeFunction",
        "SourceArn": Match.any_value(),
    })
    result.has_resource_properties("AWS::Events::Rule", {
        "ScheduleExpression": "rate(1 hour)",
        "Targets": [Match.object_like({"Arn": Match.any_value()})],
    })
    result.has_resource_properties("Custom::BedrockInvocationLogging", {
        "Mode": "managed", "LogGroupName": Match.any_value(),
    })
    resources = result.to_json()["Resources"]
    invocation_id = next(key for key, value in resources.items()
                         if value["Type"] == "AWS::Logs::LogGroup"
                         and value["Properties"].get("LogGroupName") == "/aws/bedrock/TestMonitor/invocations")
    logging_id = next(key for key, value in resources.items()
                      if value["Type"] == "Custom::BedrockInvocationLogging")
    assert resources[logging_id]["Properties"]["LogGroupName"] == {"Ref": invocation_id}
    subscription = next(value for value in resources.values()
                        if value["Type"] == "AWS::Logs::SubscriptionFilter")
    assert logging_id in subscription["DependsOn"]
    result.resource_count_is("Custom::BedrockCacheRefresh", 1)
    result.resource_count_is("AWS::Lambda::Url", 0)


def test_existing_stack_has_no_rights_to_modify_bedrock_logging(tmp_path):
    result = template(tmp_path, log_group_name="/existing/invocations")
    result.has_resource_properties("Custom::BedrockInvocationLogging", {
        "Mode": "existing", "LogGroupName": "/existing/invocations",
    })
    assert not any(value["Properties"].get("LogGroupName") == "/existing/invocations"
                   for value in result.find_resources("AWS::Logs::LogGroup").values())
    document = json.dumps(result.to_json())
    assert "bedrock:PutModelInvocationLoggingConfiguration" not in document
    assert "bedrock:DeleteModelInvocationLoggingConfiguration" not in document
    assert "iam:PassRole" not in document


def test_managed_logging_destinations_are_retained_and_metric_permissions_are_scoped(tmp_path):
    result = template(tmp_path, logging_mode="managed")
    invocation_group = next(value for value in result.find_resources("AWS::Logs::LogGroup").values()
                            if value["Properties"].get("LogGroupName") == "/aws/bedrock/TestMonitor/invocations")
    assert invocation_group["DeletionPolicy"] == "Retain"
    logging_role = next(value for value in result.find_resources("AWS::IAM::Role").values()
                        if "bedrock.amazonaws.com" in json.dumps(value))
    assert logging_role["DeletionPolicy"] == "Retain"
    assert "Policies" in logging_role["Properties"]
    result.has_resource_properties("AWS::IAM::Role", {
        "AssumeRolePolicyDocument": Match.object_like({
            "Statement": [Match.object_like({
                "Principal": {"Service": "bedrock.amazonaws.com"},
                "Condition": Match.object_like({"StringEquals": {"aws:SourceAccount": "111111111111"}}),
            })],
        }),
    })
    publish = next(value for value in statements(result)
                   if value["Action"] == "cloudwatch:PutMetricData")
    assert publish["Condition"] == {"StringEquals": {"cloudwatch:namespace": "Bedrock/PromptCaching"}}
    assert "*:log-stream" not in json.dumps(logging_role)


def test_optional_alarms_use_only_model_rollups(tmp_path):
    result = template(tmp_path, alarm_models=["model-a", "model-b"],
                      alert_email="operator@example.com")
    result.resource_count_is("AWS::CloudWatch::Alarm", 3)
    result.has_resource_properties("AWS::SNS::Subscription", {
        "Protocol": "email", "Endpoint": "operator@example.com",
    })
    alarms = result.find_resources("AWS::CloudWatch::Alarm")
    volume = next(value["Properties"] for value in alarms.values()
                  if value["Properties"].get("Metrics"))
    assert volume["Metrics"][0]["Expression"] == "m0 + m1"
    for query in volume["Metrics"][1:]:
        assert query["MetricStat"]["Metric"]["Dimensions"] in (
            [{"Name": "ModelId", "Value": "model-a"}],
            [{"Name": "ModelId", "Value": "model-b"}],
        )
