"""Run with ``python -m infra.app`` or the deployment wrapper."""

import os
from pathlib import Path
import re

import aws_cdk as cdk

from infra.config import DeploymentConfig
from infra.stack import BedrockCacheStack


def main():
    app = cdk.App()
    config_file = app.node.try_get_context("config")
    config = DeploymentConfig.from_file(Path(config_file)) if config_file else DeploymentConfig()
    stack_name = app.node.try_get_context("stack_name") or "BedrockCacheMonitor"
    if not isinstance(stack_name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,95}", stack_name):
        raise ValueError("stack_name must start with a letter and contain <=96 letters, digits, or hyphens.")
    BedrockCacheStack(
        app,
        stack_name,
        config=config,
        env=cdk.Environment(
            account=os.environ.get("CDK_DEFAULT_ACCOUNT"),
            region=os.environ.get("CDK_DEFAULT_REGION") or os.environ.get("AWS_REGION"),
        ),
    )
    app.synth()


if __name__ == "__main__":
    main()
