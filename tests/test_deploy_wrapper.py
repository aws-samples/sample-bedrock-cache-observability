import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "scripts" / "deploy.sh"


def test_wrapper_preserves_configuration_paths_profiles_and_extra_options(tmp_path):
    pytest.importorskip("aws_cdk")
    fake_cli = tmp_path / "fake-cdk"
    capture = tmp_path / "arguments.json"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "Path(os.environ['CDK_TEST_CAPTURE']).write_text(json.dumps({"
        "'args': sys.argv[1:], 'cwd': os.getcwd(), 'region': os.environ.get('AWS_REGION')}))\n"
    )
    fake_cli.chmod(0o755)
    config = tmp_path / "configuration with spaces.json"
    config.write_text(json.dumps({"logging_mode": "existing"}))
    result = subprocess.run([
        str(WRAPPER), "synth", "--config", str(config),
        "--profile", "sandbox", "--region", "us-east-2", "--stack-name", "SmokeMonitor",
        "--", "--no-lookups",
    ], cwd=tmp_path, env={
        **os.environ, "CDK_CLI": str(fake_cli), "CDK_PYTHON": sys.executable,
        "CDK_TEST_CAPTURE": str(capture),
    }, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    invocation = json.loads(capture.read_text())
    assert invocation["cwd"] == str(ROOT)
    assert invocation["region"] == "us-east-2"
    assert invocation["args"][0] == "synth"
    assert f"config={config}" in invocation["args"]
    assert "stack_name=SmokeMonitor" in invocation["args"]
    assert "--no-lookups" in invocation["args"]
    index = invocation["args"].index("--profile")
    assert invocation["args"][index + 1] == "sandbox"


@pytest.mark.parametrize("arguments", [
    ["--config"],
    ["--region", "--profile", "sandbox"],
    ["--unrecognized"],
    ["unsupported-action"],
])
def test_wrapper_rejects_invalid_arguments_before_invoking_cdk(arguments):
    result = subprocess.run([str(WRAPPER), *arguments], text=True, capture_output=True)
    assert result.returncode == 2
