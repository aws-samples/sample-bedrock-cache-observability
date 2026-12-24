from io import BytesIO
import json
from unittest.mock import Mock

import boto3
from botocore.stub import ANY, Stubber
import pytest

from infra.handlers import resource_lifecycle as lifecycle


ROLE = "arn:aws:iam::111111111111:role/test-logging"
PROPERTIES = {"Mode": "managed", "LogGroupName": "/aws/bedrock/test", "RoleArn": ROLE}
DESIRED = {"cloudWatchConfig": {"logGroupName": "/aws/bedrock/test", "roleArn": ROLE},
           "textDataDeliveryEnabled": True, "imageDataDeliveryEnabled": False,
           "embeddingDataDeliveryEnabled": False, "videoDataDeliveryEnabled": False,
           "audioDataDeliveryEnabled": False}


def client(service):
    return boto3.client(service, region_name="us-east-2",
                        aws_access_key_id="testing", aws_secret_access_key="testing")


def event(request_type="Create", properties=None, resource_type="Custom::BedrockInvocationLogging"):
    return {"RequestType": request_type, "ResourceProperties": properties or PROPERTIES,
            "ResourceType": resource_type, "StackId": "test-stack"}


def test_managed_create_enables_logging_with_the_sdk_request_shape(monkeypatch):
    bedrock = client("bedrock")
    monkeypatch.setattr(lifecycle.boto3, "client", lambda *args, **kwargs: bedrock)
    with Stubber(bedrock) as stub:
        stub.add_response("get_model_invocation_logging_configuration", {})
        stub.add_response("put_model_invocation_logging_configuration", {},
                          {"loggingConfig": DESIRED})
        assert lifecycle.on_event(event())["PhysicalResourceId"] == "test-stack/bedrock-logging"
        stub.assert_no_pending_responses()


@pytest.mark.parametrize("current", [
    {**DESIRED, "s3Config": {"bucketName": "existing-archive", "keyPrefix": "logs/"}},
    {**DESIRED, "videoDataDeliveryEnabled": True},
])
def test_managed_create_preserves_an_existing_configuration(current):
    bedrock = client("bedrock")
    with Stubber(bedrock) as stub:
        stub.add_response("get_model_invocation_logging_configuration", {"loggingConfig": current})
        with pytest.raises(ValueError, match="already has another"):
            lifecycle._logging(event(), bedrock)
        stub.assert_no_pending_responses()


def test_create_retry_accepts_text_only_readback():
    bedrock = client("bedrock")
    with Stubber(bedrock) as stub:
        stub.add_response("get_model_invocation_logging_configuration", {"loggingConfig": DESIRED})
        lifecycle._logging(event(), bedrock)
        stub.assert_no_pending_responses()


def test_update_changes_only_the_configuration_previously_owned():
    bedrock = client("bedrock")
    updated = {**PROPERTIES, "LogGroupName": "/aws/bedrock/updated"}
    request = event("Update", updated)
    request["OldResourceProperties"] = PROPERTIES
    with Stubber(bedrock) as stub:
        stub.add_response("get_model_invocation_logging_configuration", {"loggingConfig": DESIRED})
        stub.add_response("put_model_invocation_logging_configuration", {},
                          {"loggingConfig": {**DESIRED, "cloudWatchConfig": {
                              "logGroupName": updated["LogGroupName"], "roleArn": ROLE,
                          }}})
        lifecycle._logging(request, bedrock)
        stub.assert_no_pending_responses()


@pytest.mark.parametrize("current", [
    {**DESIRED, "audioDataDeliveryEnabled": True},
    {**DESIRED, "cloudWatchConfig": {
        "logGroupName": "/aws/bedrock/another-group", "roleArn": ROLE,
    }},
])
def test_managed_update_preserves_operator_changes(current):
    bedrock = client("bedrock")
    request = {**event("Update"), "OldResourceProperties": PROPERTIES,
               "PhysicalResourceId": "test-stack/bedrock-logging"}
    with Stubber(bedrock) as stub:
        stub.add_response("get_model_invocation_logging_configuration", {"loggingConfig": current})
        with pytest.raises(ValueError, match="already has another"):
            lifecycle._logging(request, bedrock)
        stub.assert_no_pending_responses()


@pytest.mark.parametrize("current,should_delete", [
    (DESIRED, True),
    ({**DESIRED, "imageDataDeliveryEnabled": True}, False),
    ({}, False),
])
def test_delete_disables_only_unmodified_stack_owned_logging(current, should_delete):
    bedrock = client("bedrock")
    with Stubber(bedrock) as stub:
        stub.add_response("get_model_invocation_logging_configuration", {"loggingConfig": current})
        if should_delete:
            stub.add_response("delete_model_invocation_logging_configuration", {})
        lifecycle._logging(event("Delete"), bedrock)
        stub.assert_no_pending_responses()


def test_existing_mode_validates_text_logging_without_mutating_it():
    bedrock = client("bedrock")
    properties = {"Mode": "existing", "LogGroupName": PROPERTIES["LogGroupName"]}
    with Stubber(bedrock) as stub:
        stub.add_response("get_model_invocation_logging_configuration", {"loggingConfig": DESIRED})
        lifecycle._logging(event(properties=properties), bedrock)
        lifecycle._logging(event("Delete", properties), bedrock)
        stub.assert_no_pending_responses()


def test_existing_mode_fails_when_logging_is_not_enabled():
    bedrock = client("bedrock")
    with Stubber(bedrock) as stub:
        stub.add_response("get_model_invocation_logging_configuration", {})
        with pytest.raises(ValueError, match="Enable Bedrock"):
            lifecycle._logging(event(properties={"Mode": "existing",
                                                "LogGroupName": PROPERTIES["LogGroupName"]}), bedrock)


@pytest.mark.parametrize("old_mode,new_mode", [("managed", "existing"), ("existing", "managed")])
def test_logging_mode_changes_fail_before_aws_calls(old_mode, new_mode):
    request = event("Update", {**PROPERTIES, "Mode": new_mode})
    request["OldResourceProperties"] = {**PROPERTIES, "Mode": old_mode}
    unused_client = Mock()
    with pytest.raises(ValueError, match="cannot change"):
        lifecycle._logging(request, unused_client)
    unused_client.get_model_invocation_logging_configuration.assert_not_called()


def test_iam_propagation_retries_are_bounded(monkeypatch):
    bedrock = client("bedrock")
    sleep = Mock()
    monkeypatch.setattr(lifecycle.time, "sleep", sleep)
    with Stubber(bedrock) as stub:
        stub.add_client_error("put_model_invocation_logging_configuration",
                              service_error_code="ValidationException",
                              service_message="Unable to assume role",
                              expected_params={"loggingConfig": DESIRED})
        stub.add_response("put_model_invocation_logging_configuration", {},
                          {"loggingConfig": DESIRED})
        lifecycle._put_logging(bedrock, DESIRED)
    sleep.assert_called_once_with(5)


def test_dashboard_is_created_once_and_updates_preserve_generator_body():
    cloudwatch = client("cloudwatch")
    properties = {"DashboardName": "test-dashboard"}
    with Stubber(cloudwatch) as stub:
        stub.add_client_error("get_dashboard", service_error_code="ResourceNotFound",
                              expected_params={"DashboardName": "test-dashboard"})
        stub.add_response("put_dashboard", {"DashboardValidationMessages": []},
                          {"DashboardName": "test-dashboard", "DashboardBody": ANY})
        lifecycle._dashboard(event(properties=properties), cloudwatch)
        request = event("Update", properties)
        request["OldResourceProperties"] = properties
        lifecycle._dashboard(request, cloudwatch)
        stub.add_response("delete_dashboards", {}, {"DashboardNames": ["test-dashboard"]})
        lifecycle._dashboard(event("Delete", properties), cloudwatch)
        stub.assert_no_pending_responses()


def test_dashboard_create_refuses_to_overwrite_an_existing_dashboard():
    cloudwatch = client("cloudwatch")
    with Stubber(cloudwatch) as stub:
        stub.add_response("get_dashboard", {"DashboardBody": json.dumps({"widgets": []})},
                          {"DashboardName": "existing"})
        with pytest.raises(ValueError, match="already exists"):
            lifecycle._dashboard(event(properties={"DashboardName": "existing"}), cloudwatch)


@pytest.mark.parametrize("handler,properties", [
    (lifecycle._dashboard, {"DashboardName": "existing"}),
    (lifecycle._logging, PROPERTIES),
])
def test_failed_creation_cleanup_does_not_delete_external_resources(handler, properties):
    request = event("Delete", properties)
    request["PhysicalResourceId"] = "failed-create-request-id"
    unused_client = Mock()
    handler(request, unused_client)
    assert not unused_client.mock_calls


def test_initial_refresh_accepts_a_stack_without_metrics_and_delete_does_not_invoke():
    function = Mock()
    function.invoke.return_value = {"Payload": BytesIO(json.dumps({
        "deployed": False, "reason": "no models found",
    }).encode())}
    properties = {"FunctionName": "generator"}
    lifecycle._refresh(event(properties=properties), function)
    lifecycle._refresh(event("Delete", properties), function)
    function.invoke.assert_called_once_with(
        FunctionName="generator", InvocationType="RequestResponse", Payload=b"{}",
    )


def test_initial_refresh_propagates_lambda_failure_to_cloudformation():
    function = Mock()
    function.invoke.return_value = {
        "FunctionError": "Unhandled",
        "Payload": BytesIO(json.dumps({"errorMessage": "denied"}).encode()),
    }
    with pytest.raises(RuntimeError, match="Initial dashboard generation failed"):
        lifecycle._refresh(event(properties={"FunctionName": "generator"}), function)
