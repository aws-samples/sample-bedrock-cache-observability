"""One stack for the monitoring resources and their lifecycle."""

from pathlib import Path

from aws_cdk import (
    ArnFormat, CfnOutput, CustomResource, Duration, RemovalPolicy, Stack,
    aws_cloudwatch as cloudwatch,
    aws_cloudwatch_actions as cloudwatch_actions,
    aws_events as events,
    aws_events_targets as targets,
    aws_iam as iam,
    aws_kms as kms,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_logs_destinations as destinations,
    aws_sns as sns,
    aws_sns_subscriptions as subscriptions,
    custom_resources,
)
from constructs import Construct

from infra.config import DeploymentConfig


ROOT = Path(__file__).resolve().parents[1]
RETENTION = {
    1: logs.RetentionDays.ONE_DAY,
    7: logs.RetentionDays.ONE_WEEK,
    14: logs.RetentionDays.TWO_WEEKS,
    30: logs.RetentionDays.ONE_MONTH,
    90: logs.RetentionDays.THREE_MONTHS,
    365: logs.RetentionDays.ONE_YEAR,
}


class BedrockCacheStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, *, config: DeploymentConfig, **kwargs):
        super().__init__(scope, construct_id, **kwargs)
        self.config = config
        dashboard_name = f"{self.stack_name}-{self.region}-PromptCache"
        dashboard_arn = self.format_arn(
            service="cloudwatch", region="", resource="dashboard",
            resource_name=dashboard_name, arn_format=ArnFormat.SLASH_RESOURCE_NAME,
        )

        if config.logging_mode == "existing":
            invocation_logs = logs.LogGroup.from_log_group_name(
                self, "InvocationLogs",
                config.log_group_name or "/aws/bedrock/invocations",
            )
            logging_role = None
        else:
            invocation_key = (
                kms.Key.from_key_arn(self, "InvocationLogsKey", config.kms_key_arn)
                if config.kms_key_arn else None
            )
            invocation_logs = logs.LogGroup(
                self, "InvocationLogs",
                log_group_name=config.log_group_name or f"/aws/bedrock/{self.stack_name}/invocations",
                retention=RETENTION[config.log_retention_days],
                removal_policy=RemovalPolicy.RETAIN,
                encryption_key=invocation_key,
            )
            logging_statements = [iam.PolicyStatement(
                actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                resources=[self.format_arn(
                    service="logs", resource="log-group",
                    resource_name=f"{invocation_logs.log_group_name}:log-stream:*",
                    arn_format=ArnFormat.COLON_RESOURCE_NAME,
                )],
            )]
            if invocation_key:
                # The key owner must also permit CloudWatch Logs in the key policy.
                logging_statements.append(iam.PolicyStatement(
                    actions=[
                        "kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*",
                        "kms:GenerateDataKey*", "kms:Describe*",
                    ],
                    resources=[invocation_key.key_arn],
                    conditions={"StringEquals": {
                        "kms:ViaService": f"logs.{self.region}.{self.url_suffix}",
                    }},
                ))
            logging_role = iam.Role(
                self, "BedrockLoggingRole",
                assumed_by=iam.ServicePrincipal(
                    "bedrock.amazonaws.com",
                    conditions={
                        "StringEquals": {"aws:SourceAccount": self.account},
                        "ArnLike": {"aws:SourceArn": self.format_arn(
                            service="bedrock", resource="*", arn_format=ArnFormat.NO_RESOURCE_NAME,
                        )},
                    },
                ),
                inline_policies={
                    "InvocationLogs": iam.PolicyDocument(statements=logging_statements),
                },
            )
            # Retaining both keeps an externally modified logging configuration usable.
            logging_role.apply_removal_policy(RemovalPolicy.RETAIN)

        runtime_env = {
            "REGION": self.region,
            "METRICS_NAMESPACE": config.metrics_namespace,
            "WORKSPACE_METADATA_KEY": config.workspace_metadata_key,
            "TENANT_METADATA_KEY": config.tenant_metadata_key,
        }
        runtime_code = lambda_.Code.from_asset(
            str(ROOT / "src"), exclude=["**/__pycache__/**", "**/*.pyc", "**/*.egg-info/**"],
        )
        self.processor = self._function(
            "Processor", "bedrock_cache_monitor.bedrock_log_processor.lambda_handler",
            runtime_code, {**runtime_env, "MAX_DIMENSION_VALUES": str(config.max_dimension_values)},
        )
        self.processor.add_to_role_policy(iam.PolicyStatement(
            actions=["cloudwatch:PutMetricData"], resources=["*"],
            conditions={"StringEquals": {"cloudwatch:namespace": config.metrics_namespace}},
        ))
        self.generator = self._function(
            "Generator", "bedrock_cache_monitor.dashboard_generator.lambda_handler",
            runtime_code, {**runtime_env, "DASHBOARD_NAME": dashboard_name},
        )
        self.generator.add_to_role_policy(iam.PolicyStatement(
            actions=["cloudwatch:ListMetrics"], resources=["*"],
        ))
        self.generator.add_to_role_policy(iam.PolicyStatement(
            actions=["cloudwatch:PutDashboard", "cloudwatch:GetDashboard"],
            resources=[dashboard_arn],
        ))

        lifecycle = self._function(
            "Lifecycle", "resource_lifecycle.on_event",
            lambda_.Code.from_asset(str(ROOT / "infra" / "handlers"),
                                   exclude=["**/__pycache__/**", "**/*.pyc"]),
            {"REGION": self.region}, timeout=Duration.minutes(3),
        )
        bedrock_actions = ["bedrock:GetModelInvocationLoggingConfiguration"]
        if logging_role:
            bedrock_actions += [
                "bedrock:PutModelInvocationLoggingConfiguration",
                "bedrock:DeleteModelInvocationLoggingConfiguration",
            ]
            lifecycle.add_to_role_policy(iam.PolicyStatement(
                actions=["iam:PassRole"], resources=[logging_role.role_arn],
                conditions={"StringEquals": {"iam:PassedToService": "bedrock.amazonaws.com"}},
            ))
        lifecycle.add_to_role_policy(iam.PolicyStatement(actions=bedrock_actions, resources=["*"]))
        lifecycle.add_to_role_policy(iam.PolicyStatement(
            actions=["cloudwatch:GetDashboard", "cloudwatch:PutDashboard", "cloudwatch:DeleteDashboards"],
            resources=[dashboard_arn],
        ))
        lifecycle.add_to_role_policy(iam.PolicyStatement(
            actions=["lambda:InvokeFunction"], resources=[self.generator.function_arn],
        ))
        provider = custom_resources.Provider(
            self, "LifecycleProvider", on_event_handler=lifecycle,
            log_group=logs.LogGroup(
                self, "ProviderLogs", retention=RETENTION[config.log_retention_days],
                removal_policy=RemovalPolicy.RETAIN,
            ),
        )
        properties = {
            "Mode": config.logging_mode,
            "LogGroupName": invocation_logs.log_group_name,
        }
        if logging_role:
            properties["RoleArn"] = logging_role.role_arn
        logging_configuration = CustomResource(
            self, "LoggingConfiguration", service_token=provider.service_token,
            resource_type="Custom::BedrockInvocationLogging", properties=properties,
        )
        logging_configuration.node.add_dependency(invocation_logs)
        if logging_role:
            logging_configuration.node.add_dependency(logging_role)
        subscription = logs.SubscriptionFilter(
            self, "InvocationSubscription", log_group=invocation_logs,
            destination=destinations.LambdaDestination(self.processor),
            filter_pattern=logs.FilterPattern.string_value(
                "$.schemaType", "=", "ModelInvocationLog",
            ),
        )
        subscription.node.add_dependency(logging_configuration)

        dashboard = CustomResource(
            self, "Dashboard", service_token=provider.service_token,
            resource_type="Custom::BedrockCacheDashboard",
            properties={"DashboardName": dashboard_name},
        )
        refresh = CustomResource(
            self, "InitialDashboardRefresh", service_token=provider.service_token,
            resource_type="Custom::BedrockCacheRefresh",
            properties={
                "FunctionName": self.generator.function_name,
                "Version": self.generator.current_version.version,
            },
        )
        refresh.node.add_dependency(dashboard)
        refresh.node.add_dependency(subscription)
        rule = events.Rule(
            self, "DashboardRefresh",
            schedule=events.Schedule.rate(Duration.minutes(config.refresh_minutes)),
        )
        rule.add_target(targets.LambdaFunction(
            self.generator, retry_attempts=2, max_event_age=Duration.hours(2),
        ))
        rule.node.add_dependency(dashboard)
        if config.alarm_models:
            self._alarms(config)

        for key, value in {
            "ProcessorFunctionName": self.processor.function_name,
            "GeneratorFunctionName": self.generator.function_name,
            "InvocationLogGroupName": invocation_logs.log_group_name,
            "DashboardName": dashboard_name,
            "MetricsNamespace": config.metrics_namespace,
            "WorkspaceMetadataKey": config.workspace_metadata_key,
            "TenantMetadataKey": config.tenant_metadata_key,
            "LoggingMode": config.logging_mode,
            "RefreshRuleName": rule.rule_name,
        }.items():
            CfnOutput(self, key, value=value)

    def _function(self, name, handler, code, environment, timeout=Duration.seconds(60)):
        log_group = logs.LogGroup(
            self, f"{name}Logs", retention=RETENTION[self.config.log_retention_days],
            removal_policy=RemovalPolicy.RETAIN,
        )
        role = iam.Role(self, f"{name}Role", assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"))
        log_group.grant_write(role)
        return lambda_.Function(
            self, name, runtime=lambda_.Runtime.PYTHON_3_13,
            handler=handler, code=code, environment=environment,
            timeout=timeout, memory_size=256, role=role, log_group=log_group,
        )

    def _alarms(self, config):
        topic = sns.Topic(self, "AlarmTopic")
        if config.alert_email:
            topic.add_subscription(subscriptions.EmailSubscription(config.alert_email))
        action = cloudwatch_actions.SnsAction(topic)
        metrics = {
            f"m{i}": cloudwatch.Metric(
                namespace=config.metrics_namespace, metric_name="RequestCount",
                dimensions_map={"ModelId": model}, statistic="Sum", period=Duration.minutes(5),
            )
            for i, model in enumerate(config.alarm_models)
        }
        volume_alarm = cloudwatch.Alarm(
            self, "TotalRequestsHigh",
            metric=cloudwatch.MathExpression(
                expression=" + ".join(metrics), using_metrics=metrics, period=Duration.minutes(5),
            ),
            threshold=config.request_threshold, evaluation_periods=1,
            comparison_operator=cloudwatch.ComparisonOperator.GREATER_THAN_THRESHOLD,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        volume_alarm.add_alarm_action(action)
        volume_alarm.add_ok_action(action)
        for i, model in enumerate(config.alarm_models):
            alarm = cloudwatch.Alarm(
                self, f"LowHitRate{i}",
                metric=cloudwatch.Metric(
                    namespace=config.metrics_namespace, metric_name="CacheHitRate",
                    dimensions_map={"ModelId": model}, statistic="Average", period=Duration.minutes(5),
                ),
                threshold=config.hitrate_floor, evaluation_periods=3, datapoints_to_alarm=3,
                comparison_operator=cloudwatch.ComparisonOperator.LESS_THAN_THRESHOLD,
                treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
            )
            alarm.add_alarm_action(action)
            alarm.add_ok_action(action)
        CfnOutput(self, "AlarmTopicArn", value=topic.topic_arn)
