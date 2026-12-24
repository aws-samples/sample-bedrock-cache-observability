"""Opt-in live test of the managed-logging custom resource handler."""

import os

import boto3
import pytest

from infra.handlers import resource_lifecycle as lifecycle


@pytest.mark.skipif(
    os.environ.get("RUN_AWS_LOGGING_LIFECYCLE") != "1",
    reason="Live Bedrock logging lifecycle test requires RUN_AWS_LOGGING_LIFECYCLE=1.",
)
def test_managed_logging_create_readback_delete(monkeypatch):
    region = os.environ["LOGGING_TEST_REGION"]
    log_group = os.environ["LOGGING_TEST_GROUP"]
    role = os.environ["LOGGING_TEST_ROLE_ARN"]
    monkeypatch.setenv("REGION", region)
    bedrock = boto3.client("bedrock", region_name=region, config=lifecycle.SDK_CONFIG)
    assert not bedrock.get_model_invocation_logging_configuration().get("loggingConfig"), (
        "Use a dedicated test account and Region with invocation logging disabled."
    )

    event = {
        "ResourceType": "Custom::BedrockInvocationLogging",
        "StackId": "live-logging-lifecycle-test",
        "ResourceProperties": {
            "Mode": "managed", "LogGroupName": log_group, "RoleArn": role,
        },
    }
    delete_event = {**event, "RequestType": "Delete"}
    try:
        created = lifecycle.on_event({**event, "RequestType": "Create"})
        delete_event["PhysicalResourceId"] = created["PhysicalResourceId"]
        current = bedrock.get_model_invocation_logging_configuration()["loggingConfig"]
        assert current == {
            "cloudWatchConfig": {"logGroupName": log_group, "roleArn": role},
            "textDataDeliveryEnabled": True,
            "imageDataDeliveryEnabled": False,
            "embeddingDataDeliveryEnabled": False,
            "videoDataDeliveryEnabled": False,
            "audioDataDeliveryEnabled": False,
        }
    finally:
        lifecycle.on_event(delete_event)
    assert not bedrock.get_model_invocation_logging_configuration().get("loggingConfig")
