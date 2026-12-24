"""Check deployable wiring and ownership, without an AWS account."""

import json
from pathlib import Path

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


def bedrock_logging_role(result):
    roles = result.find_resources("AWS::IAM::Role", {
        "Properties": {
            "AssumeRolePolicyDocument": {
                "Statement": Match.array_with([Match.object_like({
                    "Principal": {"Service": "bedrock.amazonaws.com"},
                })]),
            },
        },
    })
    (role,) = roles.values()
    return role


def cloudwatch_grants(policy_statements):
    """Compare grants independently of statement grouping and CDK ARN tokens."""
    grants = set()
    for statement in policy_statements:
        actions = statement["Action"]
        if isinstance(actions, str):
            actions = [actions]
        resources = statement["Resource"]
        if isinstance(resources, (str, dict)):
            resources = [resources]
        condition = json.dumps(statement.get("Condition", {}), sort_keys=True)
        for action in actions:
            if action != "*" and not action.startswith("cloudwatch:"):
                continue
            for resource in resources:
                if isinstance(resource, dict):
                    separator, parts = resource["Fn::Join"]
                    resource = separator.join(
                        "aws" if part == {"Ref": "AWS::Partition"} else part
                        for part in parts
                    )
                grants.add((statement["Effect"], action, resource, condition))
    return grants


@pytest.mark.parametrize("filename,handler", [
    ("iam_lambda_policy.json", "bedrock_log_processor"),
    ("iam_generator_policy.json", "dashboard_generator"),
])
@pytest.mark.parametrize("metrics_namespace", [None, "Review/PromptCache"])
def test_manual_cloudwatch_permissions_match_the_corresponding_cdk_role(
    tmp_path, filename, handler, metrics_namespace,
):
    config = {} if metrics_namespace is None else {"metrics_namespace": metrics_namespace}
    result = template(tmp_path, **config)
    resources = result.to_json()["Resources"]
    function = next(
        resource["Properties"] for resource in result.find_resources("AWS::Lambda::Function").values()
        if resource["Properties"]["Handler"] == f"bedrock_cache_monitor.{handler}.lambda_handler"
    )
    role_id = function["Role"]["Fn::GetAtt"][0]
    role_statements = list(
        statement
        for policy in result.find_resources("AWS::IAM::Policy").values()
        if {"Ref": role_id} in policy["Properties"]["Roles"]
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]
    )
    for policy in resources[role_id]["Properties"].get("Policies", []):
        role_statements.extend(policy["PolicyDocument"]["Statement"])
    dashboard_name = next(
        resource["Properties"]["Environment"]["Variables"]["DASHBOARD_NAME"]
        for resource in result.find_resources("AWS::Lambda::Function").values()
        if resource["Properties"]["Handler"] == "bedrock_cache_monitor.dashboard_generator.lambda_handler"
    )
    manual = (Path(__file__).resolve().parents[1] / "policies" / filename).read_text()
    manual = manual.replace("ACCOUNT_ID", "111111111111").replace("REGION", "us-east-2")
    manual = manual.replace("DASHBOARD_NAME", dashboard_name)
    if metrics_namespace is not None:
        manual = manual.replace("Bedrock/PromptCaching", metrics_namespace)
    assert cloudwatch_grants(json.loads(manual)["Statement"]) == cloudwatch_grants(role_statements)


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


@pytest.mark.parametrize("mode", ["managed", "existing"])
def test_subscription_forwards_only_model_invocation_logs_to_the_processor(tmp_path, mode):
    result = template(tmp_path, logging_mode=mode)
    processor_id = next(
        key for key, value in result.find_resources("AWS::Lambda::Function").items()
        if value["Properties"]["Handler"] == "bedrock_cache_monitor.bedrock_log_processor.lambda_handler"
    )
    result.has_resource_properties("AWS::Logs::SubscriptionFilter", {
        "FilterPattern": '{ $.schemaType = "ModelInvocationLog" }',
        "DestinationArn": {"Fn::GetAtt": [processor_id, "Arn"]},
    })


def test_managed_logging_destinations_are_retained_and_metric_permissions_are_scoped(tmp_path):
    result = template(tmp_path, logging_mode="managed")
    invocation_group = next(value for value in result.find_resources("AWS::Logs::LogGroup").values()
                            if value["Properties"].get("LogGroupName") == "/aws/bedrock/TestMonitor/invocations")
    assert invocation_group["DeletionPolicy"] == "Retain"
    logging_role = bedrock_logging_role(result)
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


@pytest.mark.parametrize("log_group_name", [None, "/custom/invocations"])
def test_managed_invocation_logs_use_the_imported_key_only(tmp_path, log_group_name):
    key_arn = "arn:aws:kms:us-east-2:111111111111:key/1234abcd-12ab-34cd-56ef-1234567890ab"
    result = template(tmp_path, logging_mode="managed", log_group_name=log_group_name,
                      kms_key_arn=key_arn)
    groups = result.find_resources("AWS::Logs::LogGroup").values()
    invocation_name = log_group_name or "/aws/bedrock/TestMonitor/invocations"
    invocation_group = next(value for value in groups
                            if value["Properties"].get("LogGroupName") == invocation_name)
    assert invocation_group["Properties"]["KmsKeyId"] == key_arn
    assert invocation_group["DeletionPolicy"] == "Retain"
    assert all("KmsKeyId" not in value["Properties"]
               for value in groups if value is not invocation_group)
    result.resource_count_is("AWS::KMS::Key", 0)
    result.resource_count_is("AWS::KMS::Alias", 0)

    logging_role = bedrock_logging_role(result)
    # Keep these permissions inline so the retained logging role can still deliver.
    key_statement = next(
        statement for policy in logging_role["Properties"]["Policies"]
        for statement in policy["PolicyDocument"]["Statement"]
        if "kms:Encrypt" in statement["Action"]
    )
    assert logging_role["DeletionPolicy"] == "Retain"
    assert key_statement["Resource"] == key_arn
    assert set(key_statement["Action"]) == {
        "kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:Describe*",
    }
    assert key_statement["Condition"] == {"StringEquals": {
        "kms:ViaService": {"Fn::Join": ["", ["logs.us-east-2.", {"Ref": "AWS::URLSuffix"}]]},
    }}


@pytest.mark.parametrize("mode", ["managed", "existing"])
def test_no_key_preserves_default_log_encryption(tmp_path, mode):
    result = template(tmp_path, logging_mode=mode)
    assert all("KmsKeyId" not in value["Properties"]
               for value in result.find_resources("AWS::Logs::LogGroup").values())
    result.resource_count_is("AWS::KMS::Key", 0)
    assert "kms:" not in json.dumps(result.to_json())


@pytest.mark.parametrize("limit", [0, 2, 1000])
def test_dimension_value_cap_is_configured_on_the_processor(tmp_path, limit):
    result = template(tmp_path, max_dimension_values=limit)
    for function in result.find_resources("AWS::Lambda::Function").values():
        properties = function["Properties"]
        environment = properties.get("Environment", {}).get("Variables", {})
        if properties["Handler"] == "bedrock_cache_monitor.bedrock_log_processor.lambda_handler":
            assert environment["MAX_DIMENSION_VALUES"] == str(limit)
        else:
            assert "MAX_DIMENSION_VALUES" not in environment


def test_optional_alarms_use_only_model_rollups(tmp_path):
    result = template(tmp_path, alarm_models=["model-a", "model-b"],
                      alert_email="operator@example.com")
    result.resource_count_is("AWS::CloudWatch::Alarm", 3)
    result.has_resource_properties("AWS::SNS::Subscription", {
        "Protocol": "email", "Endpoint": "operator@example.com",
    })
    topic_id, topic = next(iter(result.find_resources("AWS::SNS::Topic").items()))
    assert "KmsMasterKeyId" not in topic.get("Properties", {})
    alarms = result.find_resources("AWS::CloudWatch::Alarm")
    for alarm in alarms.values():
        assert alarm["Properties"]["AlarmActions"] == [{"Ref": topic_id}]
        assert alarm["Properties"]["OKActions"] == [{"Ref": topic_id}]
    volume = next(value["Properties"] for value in alarms.values()
                  if value["Properties"].get("Metrics"))
    assert volume["Metrics"][0]["Expression"] == "m0 + m1"
    for query in volume["Metrics"][1:]:
        assert query["MetricStat"]["Metric"]["Dimensions"] in (
            [{"Name": "ModelId", "Value": "model-a"}],
            [{"Name": "ModelId", "Value": "model-b"}],
        )
