"""Validated deployment inputs. No credentials or account IDs belong here."""

from dataclasses import dataclass, fields
import json
import math
from pathlib import Path
import re


RETENTION_DAYS = {1, 7, 14, 30, 90, 365}
KMS_KEY_ARN = (
    r"arn:aws(?:-[a-z0-9-]+)?:kms:[a-z0-9]+(?:-[a-z0-9]+)+-[0-9]+:[0-9]{12}:key/"
    r"(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|mrk-[0-9a-f]{32})"
)


@dataclass(frozen=True)
class DeploymentConfig:
    logging_mode: str = "existing"
    log_group_name: str | None = None
    kms_key_arn: str | None = None
    metrics_namespace: str = "Bedrock/PromptCaching"
    workspace_metadata_key: str = "team"
    tenant_metadata_key: str = "tenant"
    max_dimension_values: int = 100
    log_retention_days: int = 30
    refresh_minutes: int = 60
    alarm_models: tuple[str, ...] = ()
    alert_email: str | None = None
    request_threshold: float = 1000
    hitrate_floor: float = 50

    def __post_init__(self):
        if not isinstance(self.logging_mode, str) or self.logging_mode not in {"existing", "managed"}:
            raise ValueError("logging_mode must be 'existing' or 'managed'.")
        if self.log_group_name is not None and (
            not isinstance(self.log_group_name, str)
            or not re.fullmatch(r"[A-Za-z0-9_./#-]{1,512}", self.log_group_name)
            or self.log_group_name.startswith("aws/")
        ):
            raise ValueError("log_group_name must be a valid CloudWatch log group name.")
        if self.kms_key_arn is not None:
            if not isinstance(self.kms_key_arn, str) or not re.fullmatch(KMS_KEY_ARN, self.kms_key_arn):
                raise ValueError("kms_key_arn must be a KMS key ARN (not an alias) or null.")
            if self.logging_mode != "managed":
                raise ValueError("kms_key_arn requires managed logging; configure existing-group encryption separately.")
        for key in ("metrics_namespace", "workspace_metadata_key", "tenant_metadata_key"):
            value = getattr(self, key)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{key} must be a nonempty string.")
        if (not re.fullmatch(r"[A-Za-z0-9_./-]{1,255}", self.metrics_namespace)
                or self.metrics_namespace.startswith("AWS/")):
            raise ValueError("metrics_namespace must use <=255 letters, digits, _, ., /, or - and not start with AWS/.")
        if type(self.max_dimension_values) is not int or not 0 <= self.max_dimension_values <= 1000:
            raise ValueError("max_dimension_values must be an integer between 0 and 1000.")
        if type(self.log_retention_days) is not int or self.log_retention_days not in RETENTION_DAYS:
            raise ValueError(f"log_retention_days must be one of {sorted(RETENTION_DAYS)}.")
        if type(self.refresh_minutes) is not int or not 1 <= self.refresh_minutes <= 1440:
            raise ValueError("refresh_minutes must be an integer between 1 and 1440.")
        if not isinstance(self.alarm_models, (list, tuple)) or any(
            not isinstance(model, str) or not model.strip() for model in self.alarm_models
        ):
            raise ValueError("alarm_models must be a list of nonempty model IDs.")
        models = tuple(dict.fromkeys(self.alarm_models))
        if len(models) > 10:
            raise ValueError("alarm_models supports at most 10 models per metric-math alarm.")
        object.__setattr__(self, "alarm_models", models)
        if self.alert_email is not None:
            if not isinstance(self.alert_email, str) or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", self.alert_email):
                raise ValueError("alert_email must be a valid email address or null.")
            if not models:
                raise ValueError("Set alarm_models when supplying alert_email.")
        for key in ("request_threshold", "hitrate_floor"):
            value = getattr(self, key)
            if type(value) not in (float, int) or not math.isfinite(value):
                raise ValueError(f"{key} must be a finite number.")
        if self.request_threshold <= 0 or not 0 <= self.hitrate_floor <= 100:
            raise ValueError("request_threshold must be positive and hitrate_floor must be 0..100.")

    @classmethod
    def from_file(cls, filename):
        data = json.loads(Path(filename).read_text())
        if not isinstance(data, dict):
            raise ValueError("Deployment configuration must be a JSON object.")
        unknown = set(data) - {field.name for field in fields(cls)}
        if unknown:
            raise ValueError(f"Unknown deployment configuration keys: {sorted(unknown)}.")
        return cls(**data)
