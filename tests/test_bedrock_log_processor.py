"""Unit tests for the invocation-log processor (no AWS needed)."""

import base64
import gzip
import json

import pytest

from bedrock_cache_monitor.bedrock_log_processor import (
    extract_cache_usage, compute_hit_rate, workspace_of, tenant_of,
    build_metric_data, iter_log_records, normalize_model_id,
)


def test_normalize_model_id_strips_arn():
    arn = "arn:aws:bedrock:us-east-2:123456789012:inference-profile/us.openai.gpt-6-astra"
    assert normalize_model_id(arn) == "us.openai.gpt-6-astra"
    assert normalize_model_id("us.openai.gpt-6-astra") == "us.openai.gpt-6-astra"
    assert normalize_model_id(None) is None


def _record(cache_read=0, cache_write=0, uncached=100, output=50,
            model="anthropic.claude-sonnet-4-20250514-v1:0", metadata=None):
    rec = {
        "schemaType": "ModelInvocationLog",
        "modelId": model,
        "input": {"inputTokenCount": uncached, "cacheReadInputTokenCount": cache_read,
                  "cacheWriteInputTokenCount": cache_write},
        "output": {"outputTokenCount": output},
    }
    if metadata:
        rec["requestMetadata"] = metadata
    return rec


@pytest.mark.parametrize("operation,body", [
    ("Converse", {"usage": {"inputTokens": 300, "cacheReadInputTokens": 300}}),
    ("ConverseStream", {"usage": {"outputTokens": 300, "cacheWriteInputTokens": 300}}),
    ("InvokeModel", {"usage": {"cache_read_input_tokens": 300, "cache_creation_input_tokens": 300}}),
    ("InvokeModelWithResponseStream", [
        {"type": "message_start", "message": {"usage": {"input_tokens": 300}}},
        {"type": "message_delta", "usage": {"output_tokens": 300}},
    ]),
    ("ChatCompletions", {"usage": {"prompt_tokens_details": {"cached_tokens": 300}}}),
    ("Responses", {"usage": {"input_tokens_details": {"cached_tokens": 300}}}),
    ("InvokeModel", "serialized response"),
    ("InvokeModel", None),
])
def test_extract_uses_log_count_fields_across_api_body_shapes(operation, body):
    record = _record(cache_read=900, cache_write=100, uncached=20)
    record["operation"] = operation
    if body is not None:
        record["output"]["outputBodyJson"] = body
    usage = extract_cache_usage(record)
    assert usage == {"cacheRead": 900, "cacheWrite": 100, "uncachedInput": 20, "output": 50}


def test_extract_handles_missing_cache_counts_gracefully():
    rec = {"schemaType": "ModelInvocationLog", "modelId": "m",
           "input": {"inputTokenCount": 10}, "output": {"outputTokenCount": 5}}
    u = extract_cache_usage(rec)
    assert u == {"cacheRead": 0, "cacheWrite": 0, "uncachedInput": 10, "output": 5}


def test_extract_treats_missing_and_invalid_counts_as_zero():
    record = {"input": {"inputTokenCount": -1, "cacheReadInputTokenCount": float("inf"),
                        "cacheWriteInputTokenCount": 2**361}, "output": None}
    assert extract_cache_usage(record) == {
        "cacheRead": 0, "cacheWrite": 0, "uncachedInput": 0, "output": 0,
    }


def test_hit_rate_computation():
    assert compute_hit_rate({"cacheRead": 900, "cacheWrite": 100,
                             "uncachedInput": 0}) == 90.0
    assert compute_hit_rate({"cacheRead": 0, "cacheWrite": 0,
                             "uncachedInput": 0}) == 0.0


def test_workspace_from_request_metadata():
    assert workspace_of(_record(metadata={"team": "payments"})) == "payments"
    assert workspace_of(_record()) is None


@pytest.mark.parametrize("key,dimension_of,other_key", [
    ("team", workspace_of, "tenant"),
    ("tenant", tenant_of, "team"),
])
@pytest.mark.parametrize("value", [
    None, "", True, False, 42, 3.14, {}, {"name": "team"}, [], ["team"],
    'team"one', "team'one", "a" * 2000, "a" * 65, "café", "团队",
    "team\n", "team\t", "team\x00", "team\x1f", "team\x7f",
    " team", "team ", "team\\one", "team,one",
])
def test_invalid_dimension_is_dropped_without_losing_valid_metrics(
    key, dimension_of, other_key, value,
):
    record = _record(cache_read=900, cache_write=100,
                     metadata={key: value, other_key: "valid-group"})
    assert dimension_of(record) is None
    expected = _record(cache_read=900, cache_write=100, metadata={other_key: "valid-group"})
    assert build_metric_data(record) == build_metric_data(expected)


@pytest.mark.parametrize("dimension_of,key", [
    (workspace_of, "team"), (tenant_of, "tenant"),
])
@pytest.mark.parametrize("value", ["a", "a" * 64, "Team_1.alpha:prod/ops+cache@example-01"])
def test_valid_dimension_keeps_its_exact_identifier(dimension_of, key, value):
    assert dimension_of(_record(metadata={key: value})) == value


@pytest.mark.parametrize("metadata", [None, False, True, 42, "team", [], ["team"]])
def test_malformed_metadata_preserves_model_aggregates(metadata):
    record = _record()
    record["requestMetadata"] = metadata
    assert workspace_of(record) is None
    assert tenant_of(record) is None
    assert build_metric_data(record) == build_metric_data(_record())


def test_both_invalid_dimensions_preserve_model_aggregates():
    record = _record(cache_read=900, metadata={"team": 'bad"team', "tenant": {"id": "bad"}})
    assert build_metric_data(record) == build_metric_data(_record(cache_read=900))


def test_build_metric_data_no_workspace_single_schema():
    data = build_metric_data(_record(cache_read=900, cache_write=100, uncached=0))
    names = {d["MetricName"] for d in data}
    assert {"CacheHitRate", "CacheReadInputTokens", "RequestCount"} <= names
    # No workspace -> every datapoint has only ModelId.
    assert all(len(d["Dimensions"]) == 1 for d in data)


def test_build_metric_data_with_workspace_dual_schema():
    data = build_metric_data(_record(cache_read=900, metadata={"team": "search"}))
    # Each metric published under [ModelId] and [ModelId, Workspace].
    hitrate = [d for d in data if d["MetricName"] == "CacheHitRate"]
    dim_lens = sorted(len(d["Dimensions"]) for d in hitrate)
    assert dim_lens == [1, 2]


def test_build_metric_data_skips_records_without_model():
    assert build_metric_data({"schemaType": "ModelInvocationLog"}) == []


def test_iter_log_records_parses_cloudwatch_logs_event():
    payload = {"logEvents": [
        None,                                         # skipped
        {"message": [1, 2]},                          # skipped
        {"message": "not json"},                       # skipped
        {"message": "[1, 2]"},                         # skipped
        {"message": json.dumps({"schemaType": "Other"})},  # skipped
        {"message": json.dumps(_record(cache_read=5))},
    ]}
    gz = gzip.compress(json.dumps(payload).encode())
    event = {"awslogs": {"data": base64.b64encode(gz).decode()}}
    records = list(iter_log_records(event))
    assert len(records) == 1
    assert records[0]["modelId"].startswith("anthropic")


if __name__ == "__main__":
    import sys
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for fn in fns:
        try:
            fn()
            print(f"PASS {fn.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {fn.__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed")
    sys.exit(1 if failed else 0)
