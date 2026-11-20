"""Exercise rejected metric chunks at the SDK boundary without AWS access."""

import base64
import gzip
import json
import logging

import boto3
from botocore.stub import Stubber

from bedrock_cache_monitor import bedrock_log_processor as processor


def test_rejected_chunk_does_not_block_later_chunks_or_log_payload(monkeypatch, caplog):
    cloudwatch = boto3.client("cloudwatch", region_name="us-east-2",
                             aws_access_key_id="testing", aws_secret_access_key="testing")
    monkeypatch.setattr(boto3, "client", lambda *args, **kwargs: cloudwatch)
    record = {
        "schemaType": "ModelInvocationLog", "modelId": "private-model",
        "input": {"inputTokenCount": 100, "inputBodyJson": {"prompt": "private-prompt"}},
        "output": {"outputTokenCount": 50},
    }
    # Six datapoints per record: 167 records cross the 1000-datapoint boundary.
    payload = {"logEvents": [{"message": json.dumps(record)} for _ in range(167)]}
    event = {"awslogs": {"data": base64.b64encode(gzip.compress(json.dumps(payload).encode())).decode()}}
    values = {
        "CacheHitRate": (0, "Percent"), "CacheReadInputTokens": (0, "Count"),
        "CacheWriteInputTokens": (0, "Count"), "InputTokens": (100, "Count"),
        "OutputTokens": (50, "Count"), "RequestCount": (1, "Count"),
    }
    metric_data = [
        {"MetricName": name, "Value": value, "Unit": unit,
         "Dimensions": [{"Name": "ModelId", "Value": "private-model"}]}
        for _ in range(167) for name, (value, unit) in values.items()
    ]
    with Stubber(cloudwatch) as stub, caplog.at_level(logging.WARNING):
        stub.add_client_error(
            "put_metric_data", service_error_code="InvalidParameterValue",
            service_message="Rejected payload: private-model private-prompt",
            expected_params={"Namespace": processor.DEFAULT_NAMESPACE, "MetricData": metric_data[:1000]},
        )
        stub.add_response(
            "put_metric_data", {},
            {"Namespace": processor.DEFAULT_NAMESPACE, "MetricData": metric_data[1000:]},
        )
        assert processor.lambda_handler(event) == {"records": 167, "datapoints": 2}
        stub.assert_no_pending_responses()

    warnings = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert len(warnings) == 1
    assert "InvalidParameterValue" in warnings[0].getMessage()
    assert "1000" in warnings[0].getMessage()
    assert warnings[0].exc_info is None
    assert warnings[0].args == ("InvalidParameterValue", 1000)
    for sensitive in ("private-model", "private-prompt", "Rejected payload", "Dimensions"):
        assert sensitive not in caplog.text
