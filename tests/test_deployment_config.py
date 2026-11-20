import json

import pytest

from infra.config import DeploymentConfig


KEY_ARN = "arn:aws:kms:us-east-2:111111111111:key/1234abcd-12ab-34cd-56ef-1234567890ab"


@pytest.mark.parametrize("changes", [
    {"logging_mode": "overwrite"},
    {"logging_mode": []},
    {"log_group_name": "aws/reserved"},
    {"metrics_namespace": "AWS/Bedrock"},
    {"metrics_namespace": "invalid'namespace"},
    {"log_retention_days": 2},
    {"refresh_minutes": True},
    {"refresh_minutes": 0},
    {"alarm_models": [""]},
    {"alarm_models": [str(i) for i in range(11)]},
    {"alert_email": "operator@example.com"},
    {"request_threshold": float("nan")},
    {"hitrate_floor": 101},
])
def test_invalid_deployment_inputs_fail_early(changes):
    with pytest.raises(ValueError):
        DeploymentConfig(**changes)


def test_config_file_rejects_typos(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"logging_mod": "managed"}))
    with pytest.raises(ValueError, match="Unknown deployment"):
        DeploymentConfig.from_file(path)


def test_example_configuration_loads_and_deduplicates_alarm_models():
    config = DeploymentConfig.from_file("infra/config.example.json")
    assert config.logging_mode == DeploymentConfig().logging_mode == "existing"
    assert config.kms_key_arn is None
    assert DeploymentConfig(alarm_models=["model-a", "model-a"]).alarm_models == ("model-a",)


@pytest.mark.parametrize("key_arn", [
    KEY_ARN,
    KEY_ARN.replace("key/1234abcd-12ab-34cd-56ef-1234567890ab",
                    "key/mrk-1234abcd12ab34cd56ef1234567890ab"),
    KEY_ARN.replace("arn:aws:", "arn:aws-us-gov:").replace("us-east-2", "us-gov-west-1"),
    KEY_ARN.replace("arn:aws:", "arn:aws-cn:").replace("us-east-2", "cn-north-1"),
])
def test_managed_configuration_accepts_key_arns(tmp_path, key_arn):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"logging_mode": "managed", "kms_key_arn": key_arn}))
    assert DeploymentConfig.from_file(path).kms_key_arn == key_arn


@pytest.mark.parametrize("key_arn", [
    "", True, [], {},
    "alias/invocation-logs",
    "1234abcd-12ab-34cd-56ef-1234567890ab",
    KEY_ARN.replace("key/1234abcd-12ab-34cd-56ef-1234567890ab", "alias/invocation-logs"),
    KEY_ARN.replace(":kms:", ":logs:"),
    KEY_ARN.replace(":us-east-2:", "::"),
    KEY_ARN.replace("111111111111", "11111111111"),
    KEY_ARN.replace("1234abcd-12ab-34cd-56ef-1234567890ab", "*"),
    KEY_ARN.replace("1234abcd-12ab-34cd-56ef-1234567890ab", "mrk-too-short"),
    KEY_ARN + "/extra",
    KEY_ARN + "\n",
])
def test_managed_configuration_rejects_invalid_key_arns(key_arn):
    with pytest.raises(ValueError, match="kms_key_arn must be a KMS key ARN"):
        DeploymentConfig(logging_mode="managed", kms_key_arn=key_arn)


def test_existing_configuration_rejects_an_ignored_key_setting():
    with pytest.raises(ValueError, match="requires managed logging"):
        DeploymentConfig(kms_key_arn=KEY_ARN)


@pytest.mark.parametrize("mode", ["managed", "existing"])
def test_customer_managed_key_is_optional(mode):
    assert DeploymentConfig(logging_mode=mode).kms_key_arn is None


@pytest.mark.parametrize("limit", [0, 1, 1000])
def test_dimension_value_cap_configuration_loads(tmp_path, limit):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"max_dimension_values": limit}))
    assert DeploymentConfig.from_file(path).max_dimension_values == limit


@pytest.mark.parametrize("limit", [None, True, False, -1, 1001, 1.5, "100", [], {}])
def test_dimension_value_cap_rejects_invalid_configuration(limit):
    with pytest.raises(ValueError, match="max_dimension_values must be an integer"):
        DeploymentConfig(max_dimension_values=limit)


def test_dimension_value_cap_defaults_match_the_runtime(monkeypatch):
    from bedrock_cache_monitor import bedrock_log_processor as processor

    monkeypatch.delenv("MAX_DIMENSION_VALUES", raising=False)
    example = DeploymentConfig.from_file("infra/config.example.json")
    assert example.max_dimension_values == DeploymentConfig().max_dimension_values == 100
    assert processor._max_dimension_values() == example.max_dimension_values
