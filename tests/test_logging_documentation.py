"""Keep the logging disclosure visible before deployment and cleanup."""

from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def section(filename, heading):
    document = (ROOT / filename).read_text()
    _, separator, body = document.partition(f"\n{heading}\n")
    assert separator, f"{filename} is missing {heading}"
    return body.split("\n## ", 1)[0]


def assert_logging_disclosure(text):
    # Ignore Markdown emphasis, quote markers, and line wrapping.
    text = " ".join(text.replace("*", "").replace(">", "").split()).lower()
    for phrase in (
        "account-wide", "region", "full prompts", "model responses",
        "outside this workload", "sensitive content", "data-handling review",
    ):
        assert phrase in text, f"Logging disclosure is missing {phrase!r}"


@pytest.mark.parametrize("heading,first_command", [
    ("## Quickstart", "scripts/deploy.sh synth"),
    ("### 1. Create the log group + enable Bedrock invocation logging",
     "aws logs create-log-group"),
])
def test_readme_discloses_logging_scope_immediately_before_deployment(heading, first_command):
    deployment = section("README.md", heading)
    before_commands, separator, _ = deployment.partition(f"```bash\n{first_command}")
    assert separator, "Deployment commands are missing"
    disclosure = before_commands.strip().rsplit("\n\n", 1)[-1]
    assert_logging_disclosure(disclosure)
    assert "SECURITY.md#invocation-logging-and-sensitive-data" in disclosure


def test_security_guide_discloses_logging_scope_and_data_handling():
    guidance = section("SECURITY.md", "## Invocation logging and sensitive data")
    assert_logging_disclosure(guidance)
    guidance = " ".join(guidance.split())
    for requirement in (
        "log_retention_days", "30 days", "1 day", "retention policy",
        "Existing-mode", "log-read access", "logs:GetLogEvents",
        "customer-managed", "KMS key", "existing",
    ):
        assert requirement in guidance


@pytest.mark.parametrize("filename,heading", [
    ("README.md", "## Cleanup"),
    ("SECURITY.md", "## Removing logged content"),
    ("infra/README.md", "## Destroy"),
])
def test_cleanup_documents_retained_content_and_explicit_deletion(filename, heading):
    cleanup = " ".join(section(filename, heading).replace("*", "").split())
    for requirement in (
        "cdk destroy", "retains", "invocation log group",
        "full prompts and model responses", "InvocationLogGroupName",
        "aws logs delete-log-group", "--region REGION", "--profile PROFILE",
    ):
        assert requirement in cleanup
