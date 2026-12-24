"""Guard account-wide Bedrock logging and manage the dashboard's lifecycle.

The CDK Provider sends CloudFormation responses; this handler returns its
physical ID and lets exceptions fail the deployment.
"""

import json
import os
import time

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


SDK_CONFIG = Config(retries={"mode": "standard", "max_attempts": 5}, read_timeout=75)


def _normalized(value):
    """Ignore API defaults such as false delivery flags when comparing config."""
    if isinstance(value, dict):
        return {key: _normalized(item) for key, item in value.items()
                if item is not None and item is not False and item != {}}
    return value


def _desired(properties):
    return {
        "cloudWatchConfig": {
            "logGroupName": properties["LogGroupName"],
            "roleArn": properties["RoleArn"],
        },
        "textDataDeliveryEnabled": True,
        "imageDataDeliveryEnabled": False,
        "embeddingDataDeliveryEnabled": False,
        "videoDataDeliveryEnabled": False,
        "audioDataDeliveryEnabled": False,
    }


def _put_logging(client, configuration):
    # IAM roles can take a short time to become assumable after creation.
    for attempt in range(12):
        try:
            client.put_model_invocation_logging_configuration(loggingConfig=configuration)
            return
        except ClientError as error:
            detail = error.response["Error"]
            message = detail.get("Message", "").lower()
            propagation = detail["Code"] == "ValidationException" and (
                "role" in message and ("assume" in message or "permission" in message)
            )
            if not propagation or attempt == 11:
                raise
            time.sleep(5)


def _logging(event, client):
    properties = event["ResourceProperties"]
    request_type = event["RequestType"]
    owned_id = f"{event['StackId']}/bedrock-logging"
    physical_id = event.get("PhysicalResourceId") or owned_id
    result = {"PhysicalResourceId": physical_id}
    if request_type == "Delete" and physical_id != owned_id:
        return result
    previous_properties = event.get("OldResourceProperties", properties)
    if request_type == "Update" and previous_properties.get("Mode") != properties["Mode"]:
        raise ValueError("logging_mode cannot change on an existing stack; use a new stack.")
    if request_type == "Delete" and properties["Mode"] == "existing":
        return result
    current = client.get_model_invocation_logging_configuration().get("loggingConfig", {})
    if properties["Mode"] == "existing":
        if (current.get("cloudWatchConfig", {}).get("logGroupName") != properties["LogGroupName"]
                or not current.get("textDataDeliveryEnabled")):
            raise ValueError("Enable Bedrock text invocation logging to the existing log group first.")
        return result

    current = _normalized(current)
    desired = _desired(properties)
    matches_desired = current == _normalized(desired)
    if request_type == "Delete":
        if matches_desired:
            client.delete_model_invocation_logging_configuration()
        # Preserve settings that another operator modified after deployment.
        return result

    matches_previous = (request_type == "Update" and physical_id == owned_id
                        and current == _normalized(_desired(previous_properties)))
    if current and not (matches_desired or matches_previous):
        raise ValueError("Bedrock invocation logging already has another configuration; use existing mode.")
    if not matches_desired:
        _put_logging(client, desired)
    return result


def _dashboard(event, client):
    name = event["ResourceProperties"]["DashboardName"]
    request_type = event["RequestType"]
    owned_id = f"{event['StackId']}/dashboard/{name}"
    physical_id = event.get("PhysicalResourceId") or owned_id
    if request_type == "Delete":
        if physical_id == owned_id:
            client.delete_dashboards(DashboardNames=[name])
    elif request_type == "Update":
        if event.get("OldResourceProperties", {}).get("DashboardName", name) != name:
            raise ValueError("Dashboard name cannot change on an existing stack.")
        # The generator owns the body after creation; do not overwrite it on update.
    else:
        placeholder = {"widgets": [{
            "type": "text", "x": 0, "y": 0, "width": 24, "height": 3,
            "properties": {"markdown": (
                "# Bedrock prompt-cache monitoring\n"
                "Waiting for invocation metrics. The scheduled generator will refresh this dashboard."
            )},
        }]}
        try:
            existing = client.get_dashboard(DashboardName=name)
        except ClientError as error:
            if error.response["Error"]["Code"] != "ResourceNotFound":
                raise
            client.put_dashboard(DashboardName=name, DashboardBody=json.dumps(placeholder))
        else:
            if json.loads(existing["DashboardBody"]) != placeholder:
                raise ValueError("Dashboard already exists; choose a different stack name.")
    return {"PhysicalResourceId": physical_id}


def _refresh(event, client):
    physical_id = event.get("PhysicalResourceId") or f"{event['StackId']}/dashboard-refresh"
    if event["RequestType"] != "Delete":
        response = client.invoke(
            FunctionName=event["ResourceProperties"]["FunctionName"],
            InvocationType="RequestResponse", Payload=b"{}",
        )
        result = json.loads(response["Payload"].read())
        if "FunctionError" in response or result.get("warnings"):
            raise RuntimeError(f"Initial dashboard generation failed: {result}")
    return {"PhysicalResourceId": physical_id}


def on_event(event, context=None):
    region = os.environ.get("REGION")
    if event["ResourceType"] == "Custom::BedrockInvocationLogging":
        return _logging(event, boto3.client("bedrock", region_name=region, config=SDK_CONFIG))
    if event["ResourceType"] == "Custom::BedrockCacheDashboard":
        return _dashboard(event, boto3.client("cloudwatch", region_name=region, config=SDK_CONFIG))
    if event["ResourceType"] == "Custom::BedrockCacheRefresh":
        return _refresh(event, boto3.client("lambda", region_name=region, config=SDK_CONFIG))
    raise ValueError(f"Unsupported custom resource: {event['ResourceType']}")
