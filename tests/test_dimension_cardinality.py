"""Bound tag admission while keeping the complete model aggregate."""

import base64
import gzip
import json

import boto3
from botocore.stub import Stubber
import pytest

from bedrock_cache_monitor import bedrock_log_processor as processor


@pytest.fixture
def limiter(monkeypatch):
    limiter = processor._DimensionValueLimiter(2)
    monkeypatch.setattr(processor, "_DIMENSION_LIMITER", limiter)
    monkeypatch.setattr(processor, "WORKSPACE_KEY", "team")
    monkeypatch.setattr(processor, "TENANT_KEY", "tenant")
    return limiter


def record(workspace=None, tenant=None, model="test-model"):
    return {
        "schemaType": "ModelInvocationLog",
        "modelId": model,
        "requestMetadata": {"team": workspace, "tenant": tenant},
        "output": {"outputBodyJson": {"usage": {
            "cacheReadInputTokens": 800, "cacheWriteInputTokens": 100,
            "inputTokens": 100, "outputTokens": 50,
        }}},
    }


def event(*records):
    payload = {"logEvents": [{"message": json.dumps(value)} for value in records]}
    return {"awslogs": {"data": base64.b64encode(gzip.compress(json.dumps(payload).encode())).decode()}}


def tag_values(data, dimension):
    return {dim["Value"] for metric in data for dim in metric["Dimensions"]
            if dim["Name"] == dimension}


@pytest.mark.parametrize("dimension,key", [("Workspace", "workspace"), ("Tenant", "tenant")])
def test_below_at_and_above_cap_keeps_known_values_and_all_aggregate_metrics(limiter, dimension, key):
    aggregate = processor.build_metric_data(record())
    for value in ("group-a", "group-b"):  # Below the cap, then exactly at it.
        data = processor.build_metric_data(record(**{key: value}))
        assert tag_values(data, dimension) == {value}
        assert [metric for metric in data if metric["Dimensions"] == [
            {"Name": "ModelId", "Value": "test-model"},
        ]] == aggregate
    assert processor.build_metric_data(record(**{key: "group-c"})) == aggregate
    # Neither overflow nor a different model consumes another slot or evicts an ID.
    repeated = processor.build_metric_data(record(**{key: "group-a"}, model="second-model"))
    assert tag_values(repeated, dimension) == {"group-a"}
    assert limiter.values[dimension] == {"group-a", "group-b"}


@pytest.mark.parametrize("dimension,key,other_dimension,other_key", [
    ("Workspace", "workspace", "Tenant", "tenant"),
    ("Tenant", "tenant", "Workspace", "workspace"),
])
def test_overflow_keeps_the_other_dimensions_metrics(limiter, dimension, key, other_dimension, other_key):
    for value in ("group-a", "group-b"):
        processor.build_metric_data(record(**{key: value}))
    actual = processor.build_metric_data(record(**{key: "overflow", other_key: "other-group"}))
    expected = processor.build_metric_data(record(**{other_key: "other-group"}))
    assert actual == expected
    assert not tag_values(actual, dimension)
    assert tag_values(actual, other_dimension) == {"other-group"}


def test_invalid_metadata_and_missing_models_do_not_consume_cap_slots(limiter):
    processor.build_metric_data(record(workspace='invalid"tag', tenant={"id": "invalid"}))
    processor.build_metric_data(record(workspace="unused", tenant="unused", model=None))
    assert limiter.values == {"Workspace": set(), "Tenant": set()}
    data = processor.build_metric_data(record(workspace="valid", tenant="valid"))
    assert tag_values(data, "Workspace") == tag_values(data, "Tenant") == {"valid"}


def test_workspace_and_tenant_have_independent_caps_even_for_identical_ids(limiter):
    processor.build_metric_data(record(workspace="same-id", tenant="same-id"))
    processor.build_metric_data(record(workspace="second-workspace"))
    data = processor.build_metric_data(record(workspace="overflow", tenant="second-tenant"))
    assert tag_values(data, "Workspace") == set()
    assert tag_values(data, "Tenant") == {"second-tenant"}
    assert limiter.values == {
        "Workspace": {"same-id", "second-workspace"}, "Tenant": {"same-id", "second-tenant"},
    }


def test_adversarial_churn_keeps_state_bounded_and_warns_without_identifiers(limiter, caplog):
    for index in range(1000):
        data = processor.build_metric_data(record(workspace=f"workspace-{index}", tenant=f"tenant-{index}"))
        if index >= 2:
            assert len(data) == 6
    assert all(len(values) == 2 for values in limiter.values.values())
    warnings = [entry for entry in caplog.records if entry.levelname == "WARNING"]
    assert len(warnings) == 2  # Once per dimension for this execution environment.
    assert all("limit=2" in entry.getMessage() for entry in warnings)
    assert "workspace-" not in caplog.text and "tenant-" not in caplog.text


def test_zero_cap_publishes_model_aggregates_only(monkeypatch):
    limiter = processor._DimensionValueLimiter(0)
    monkeypatch.setattr(processor, "_DIMENSION_LIMITER", limiter)
    assert processor.build_metric_data(record(workspace="group", tenant="customer")) == (
        processor.build_metric_data(record())
    )
    assert limiter.values == {"Workspace": set(), "Tenant": set()}


def test_handler_cap_persists_across_warm_invocations_and_resets_in_a_new_environment(
    monkeypatch, limiter,
):
    cloudwatch = boto3.client("cloudwatch", region_name="us-east-2",
                             aws_access_key_id="testing", aws_secret_access_key="testing")
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: cloudwatch)
    aggregate = processor.build_metric_data(record())
    first = record(workspace="workspace-a", tenant="tenant-a")
    second = record(workspace="workspace-b", tenant="tenant-b")
    third = record(workspace="workspace-c", tenant="tenant-c")
    # Build independent expected schemas so this does not prime the handler's cap.
    values = {
        "CacheHitRate": (80, "Percent"), "CacheReadInputTokens": (800, "Count"),
        "CacheWriteInputTokens": (100, "Count"), "InputTokens": (100, "Count"),
        "OutputTokens": (50, "Count"), "RequestCount": (1, "Count"),
    }

    def expected(workspace, tenant):
        dimensions = [
            [{"Name": "ModelId", "Value": "test-model"}],
            [{"Name": "ModelId", "Value": "test-model"}, {"Name": "Workspace", "Value": workspace}],
            [{"Name": "Tenant", "Value": tenant}],
            [{"Name": "ModelId", "Value": "test-model"}, {"Name": "Tenant", "Value": tenant}],
        ]
        return [{"MetricName": name, "Value": value, "Unit": unit, "Dimensions": dims}
                for name, (value, unit) in values.items() for dims in dimensions]

    with Stubber(cloudwatch) as stub:
        for data in (
            expected("workspace-a", "tenant-a") + expected("workspace-b", "tenant-b"),
            aggregate,
            expected("workspace-a", "tenant-a"),
            expected("workspace-c", "tenant-c"),
        ):
            stub.add_response("put_metric_data", {},
                              {"Namespace": processor.DEFAULT_NAMESPACE, "MetricData": data})
        assert processor.lambda_handler(event(first, second)) == {"records": 2, "datapoints": 48}
        assert processor.lambda_handler(event(third)) == {"records": 1, "datapoints": 6}
        assert processor.lambda_handler(event(first)) == {"records": 1, "datapoints": 24}
        monkeypatch.setattr(processor, "_DIMENSION_LIMITER", processor._DimensionValueLimiter(2))
        assert processor.lambda_handler(event(third)) == {"records": 1, "datapoints": 24}
        stub.assert_no_pending_responses()


@pytest.mark.parametrize("value", ["0", "1", "1000"])
def test_runtime_dimension_cap_accepts_valid_environment_values(monkeypatch, value):
    monkeypatch.setenv("MAX_DIMENSION_VALUES", value)
    assert processor._max_dimension_values() == int(value)


@pytest.mark.parametrize("value", ["", "true", "-1", "1001", "1.5", "unlimited"])
def test_runtime_dimension_cap_rejects_invalid_environment_values(monkeypatch, value):
    monkeypatch.setenv("MAX_DIMENSION_VALUES", value)
    with pytest.raises(ValueError, match="MAX_DIMENSION_VALUES must be an integer"):
        processor._max_dimension_values()
