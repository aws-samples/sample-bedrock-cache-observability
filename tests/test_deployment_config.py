import json

import pytest

from infra.config import DeploymentConfig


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
    assert DeploymentConfig(alarm_models=["model-a", "model-a"]).alarm_models == ("model-a",)
