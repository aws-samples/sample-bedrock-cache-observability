"""Live tests require an explicit opt-in and a deployed stack."""

import pytest


@pytest.fixture(autouse=True)
def isolate_processor_dimension_admission(monkeypatch):
    """Each test gets a fresh environment; calls within a test share warm state."""
    from bedrock_cache_monitor import bedrock_log_processor as processor

    monkeypatch.setattr(processor, "_DIMENSION_LIMITER", processor._DimensionValueLimiter(100))


def pytest_addoption(parser):
    parser.addoption("--run-aws-smoke", action="store_true",
                     help="Allow the smoke test to write synthetic logs and refresh a deployed dashboard.")
    parser.addoption("--smoke-stack", help="Name of the deployed CDK stack.")
    parser.addoption("--smoke-region", help="AWS Region containing the deployed stack.")
    parser.addoption("--smoke-timeout", type=int, default=1200,
                     help="Seconds to wait for metric discovery (default: 1200).")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-aws-smoke"):
        if not config.getoption("--smoke-stack") or not config.getoption("--smoke-region"):
            raise pytest.UsageError("--run-aws-smoke requires --smoke-stack and --smoke-region.")
        if config.getoption("--smoke-timeout") < 60:
            raise pytest.UsageError("--smoke-timeout must be at least 60 seconds.")
        return
    skip = pytest.mark.skip(reason="Live AWS smoke test requires --run-aws-smoke.")
    for item in items:
        if "aws_smoke" in item.keywords:
            item.add_marker(skip)
