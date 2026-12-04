import json
from pathlib import Path

from aws_cdk import (
    CfnOutput,
    Duration,
    RemovalPolicy,
    Stack,
    aws_apigatewayv2 as apigw,
    aws_apigatewayv2_integrations as integrations,
    aws_certificatemanager as acm,
    aws_dynamodb as dynamodb,
    aws_lambda as lambda_,
    aws_logs as logs,
    aws_route53 as route53,
    aws_route53_targets as route53_targets,
    aws_scheduler as scheduler,
    aws_scheduler_targets as scheduler_targets,
    aws_secretsmanager as secretsmanager,
)
from constructs import Construct

from NAFNBackend.BackendInfrastructure.data_stack import (
    DONATIONS_TABLE_NAME,
    ORNAMENTS_TABLE_NAME,
    PARTNER_EIN_RESERVATIONS_TABLE_NAME,
    PARTNERS_TABLE_NAME,
    RESOURCES_TABLE_NAME,
)

LAMBDA_DIR = Path(__file__).parent / "lambda"


class NafnApiStack(Stack):
    """One region's HTTP API and Lambda handlers, using that region's tables.

    The shared hostname `api.<domain_name>` is a Route 53 latency record whose
    set identifier is this stack's region, so other regions can add their own.
    `api-<region>.<domain_name>` always reaches this region, so health checks
    and tests can target one region regardless of latency routing.

    With `enable_health_check`, a Route 53 health check calls `/health` on the
    regional hostname and removes this region from the latency record's answers
    while it fails. A single region has nowhere to fail over to, so it skips the
    check and its cost.
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        domain_name: str,
        hosted_zone_id: str,
        hosted_zone_name: str,
        cors_allow_origins: list[str] | None = None,
        donation_event: dict | None = None,
        donorbox_signature_secret_name: str | None = None,
        donorbox_api_secret_name: str | None = None,
        enable_health_check: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        # Imported by name, so table ARNs and grants refer to this stack's region.
        self.partners_table = dynamodb.TableV2.from_table_name(
            self, "NafnPartnersTable", PARTNERS_TABLE_NAME
        )
        self.resources_table = dynamodb.TableV2.from_table_name(
            self, "NafnResourcesTable", RESOURCES_TABLE_NAME
        )
        self.donations_table = dynamodb.TableV2.from_table_name(
            self, "NafnDonationsTable", DONATIONS_TABLE_NAME
        )
        self.ornaments_table = dynamodb.TableV2.from_table_name(
            self, "NafnOrnamentsTable", ORNAMENTS_TABLE_NAME
        )
        self.partner_ein_reservations_table = dynamodb.TableV2.from_table_name(
            self,
            "NafnPartnerEinReservationsTable",
            PARTNER_EIN_RESERVATIONS_TABLE_NAME,
        )
        self.lambda_code = lambda_.Code.from_asset(
            str(LAMBDA_DIR),
            exclude=["__pycache__", "**/__pycache__/**", "*.pyc", "**/*.pyc"],
        )

        self.api = apigw.HttpApi(
            self,
            "NafnApi",
            cors_preflight=apigw.CorsPreflightOptions(
                allow_origins=(
                    cors_allow_origins if cors_allow_origins is not None else ["*"]
                ),
                allow_methods=[apigw.CorsHttpMethod.POST, apigw.CorsHttpMethod.GET],
                allow_headers=["Content-Type", "Idempotency-Key"],
            ),
            create_default_stage=False,
        )
        # The endpoint is public, so cap request rates to limit abuse and cost.
        self.api_stage = self.api.add_stage(
            "NafnApiDefaultStage",
            stage_name="$default",
            auto_deploy=True,
            throttle=apigw.ThrottleSettings(rate_limit=10, burst_limit=20),
        )
        self.api_domain_name = f"api.{domain_name}"
        self.regional_api_domain_name = f"api-{self.region}.{domain_name}"
        hosted_zone = route53.HostedZone.from_hosted_zone_attributes(
            self,
            "ApiHostedZone",
            hosted_zone_id=hosted_zone_id,
            zone_name=hosted_zone_name,
        )
        certificate = acm.Certificate(
            self,
            "ApiCertificate",
            domain_name=self.api_domain_name,
            subject_alternative_names=[self.regional_api_domain_name],
            validation=acm.CertificateValidation.from_dns(hosted_zone),
        )
        api_domain = self._domain("ApiDomain", self.api_domain_name, certificate)
        health_check = None
        if enable_health_check:
            # Checkers in several AWS regions call every 30 seconds. Three failed
            # calls in a row from most of them mark the region unhealthy.
            health_check = route53.HealthCheck(
                self,
                "ApiHealthCheck",
                type=route53.HealthCheckType.HTTPS,
                fqdn=self.regional_api_domain_name,
                resource_path="/health",
                enable_sni=True,
                request_interval=Duration.seconds(30),
                failure_threshold=3,
            )
        route53.ARecord(
            self,
            "ApiLatencyRecord",
            zone=hosted_zone,
            record_name=f"{self.api_domain_name}.",
            region=self.region,
            set_identifier=self.region,
            health_check=health_check,
            target=route53.RecordTarget.from_alias(
                route53_targets.ApiGatewayv2DomainProperties(
                    api_domain.regional_domain_name, api_domain.regional_hosted_zone_id
                )
            ),
        )
        regional_domain = self._domain(
            "RegionalApiDomain", self.regional_api_domain_name, certificate
        )
        route53.ARecord(
            self,
            "RegionalApiRecord",
            zone=hosted_zone,
            record_name=f"{self.regional_api_domain_name}.",
            target=route53.RecordTarget.from_alias(
                route53_targets.ApiGatewayv2DomainProperties(
                    regional_domain.regional_domain_name,
                    regional_domain.regional_hosted_zone_id,
                )
            ),
        )

        self.create_partner_function = self._route(
            "NafnCreatePartner",
            "create_partner.handler",
            apigw.HttpMethod.POST,
            "/partners",
            {
                "PARTNERS_TABLE_NAME": PARTNERS_TABLE_NAME,
                "PARTNER_EIN_RESERVATIONS_TABLE_NAME": (
                    PARTNER_EIN_RESERVATIONS_TABLE_NAME
                ),
            },
        )
        self.partners_table.grant(
            self.create_partner_function, "dynamodb:PutItem", "dynamodb:GetItem"
        )
        # PutItem claims an EIN; GetItem checks who owns a claim when a write's
        # outcome is uncertain or a retry finds the EIN already claimed.
        self.partner_ein_reservations_table.grant(
            self.create_partner_function, "dynamodb:PutItem", "dynamodb:GetItem"
        )

        self.list_partners_function = self._route(
            "NafnListPartners",
            "list_partners.handler",
            apigw.HttpMethod.GET,
            "/partners",
            {"PARTNERS_TABLE_NAME": PARTNERS_TABLE_NAME},
        )
        self.partners_table.grant(self.list_partners_function, "dynamodb:Scan")

        self.create_resource_function = self._route(
            "NafnCreateResource",
            "create_resource.handler",
            apigw.HttpMethod.POST,
            "/resources",
            {
                "RESOURCES_TABLE_NAME": RESOURCES_TABLE_NAME,
                "PARTNERS_TABLE_NAME": PARTNERS_TABLE_NAME,
            },
        )
        self.resources_table.grant(self.create_resource_function, "dynamodb:PutItem")
        self.partners_table.grant(self.create_resource_function, "dynamodb:GetItem")

        self.list_resources_function = self._route(
            "NafnListResources",
            "list_resources.handler",
            apigw.HttpMethod.GET,
            "/resources",
            {"RESOURCES_TABLE_NAME": RESOURCES_TABLE_NAME},
        )
        self.resources_table.grant(self.list_resources_function, "dynamodb:Scan")

        if donation_event:
            # Use the same configuration validation at synthesis and runtime.
            import importlib

            config_module = importlib.import_module(
                "NAFNBackend.BackendInfrastructure.lambda.donation_config"
            )
            config_module.DonationEvent.from_dict(donation_event)
        donation_environment = {
            "DONATIONS_TABLE_NAME": DONATIONS_TABLE_NAME,
            "ORNAMENTS_TABLE_NAME": ORNAMENTS_TABLE_NAME,
            "DONATION_EVENT": json.dumps(donation_event or {}),
        }
        self.list_ornaments_function = self._route(
            "NafnListOrnaments",
            "list_ornaments.handler",
            apigw.HttpMethod.GET,
            "/ornaments",
            donation_environment,
        )
        self.donations_table.grant(self.list_ornaments_function, "dynamodb:Query")
        self.ornaments_table.grant(self.list_ornaments_function, "dynamodb:Query")
        webhook_environment = dict(donation_environment)
        if donorbox_signature_secret_name:
            webhook_environment["DONORBOX_SIGNATURE_SECRET_ID"] = (
                donorbox_signature_secret_name
            )
        self.receive_donation_function = self._route(
            "NafnReceiveDonation",
            "receive_donation.handler",
            apigw.HttpMethod.POST,
            "/donations",
            webhook_environment,
        )
        self._grant_donation_writer(self.receive_donation_function)
        if donorbox_signature_secret_name:
            secretsmanager.Secret.from_secret_name_v2(
                self, "DonorboxWebhookSecret", donorbox_signature_secret_name
            ).grant_read(self.receive_donation_function)

        sync_environment = dict(donation_environment)
        if donorbox_api_secret_name:
            sync_environment["DONORBOX_API_SECRET_ID"] = donorbox_api_secret_name
        self.sync_donations_function = self._function(
            "NafnSyncDonations",
            "sync_donations.handler",
            sync_environment,
            timeout=Duration.minutes(2),
            retry_attempts=2,
            max_event_age=Duration.hours(1),
        )
        self._grant_donation_writer(self.sync_donations_function)
        if donorbox_api_secret_name:
            secretsmanager.Secret.from_secret_name_v2(
                self, "DonorboxApiSecret", donorbox_api_secret_name
            ).grant_read(self.sync_donations_function)
        self.donation_sync_schedule = scheduler.Schedule(
            self,
            "NafnDonationSyncSchedule",
            schedule=scheduler.ScheduleExpression.rate(Duration.hours(1)),
            time_window=scheduler.TimeWindow.off(),
            target=scheduler_targets.LambdaInvoke(
                self.sync_donations_function,
                input=scheduler.ScheduleTargetInput.from_object({}),
                retry_attempts=2,
                max_event_age=Duration.hours(1),
            ),
            enabled=bool(donation_event and donorbox_api_secret_name),
            description="Reconcile Donorbox donations hourly",
        )
        CfnOutput(
            self,
            "DonationSyncFunctionName",
            value=self.sync_donations_function.function_name,
        )

        # Route 53 health checks will call this in every region.
        self.health_function = self._route(
            "NafnHealth",
            "health.handler",
            apigw.HttpMethod.GET,
            "/health",
            {"PARTNERS_TABLE_NAME": PARTNERS_TABLE_NAME},
        )
        self.partners_table.grant(self.health_function, "dynamodb:GetItem")

        CfnOutput(self, "ApiUrl", value=f"https://{self.api_domain_name}")
        CfnOutput(
            self, "RegionalApiUrl", value=f"https://{self.regional_api_domain_name}"
        )

    def _domain(self, construct_id, domain_name, certificate):
        """Serve the API's default stage at a custom domain name."""
        domain = apigw.DomainName(
            self,
            f"{construct_id}Name",
            domain_name=domain_name,
            certificate=certificate,
        )
        apigw.ApiMapping(
            self,
            f"{construct_id}Mapping",
            api=self.api,
            domain_name=domain,
            stage=self.api_stage,
        )
        return domain

    def _grant_donation_writer(self, function):
        self.donations_table.grant(function, "dynamodb:GetItem", "dynamodb:PutItem")
        self.ornaments_table.grant(
            function,
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:Query",
            "dynamodb:UpdateItem",
        )

    def _function(self, name, handler, environment, **options):
        return lambda_.Function(
            self,
            f"{name}Function",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler=handler,
            code=self.lambda_code,
            timeout=options.pop("timeout", Duration.seconds(10)),
            memory_size=256,
            environment=environment,
            **options,
            log_group=logs.LogGroup(
                self,
                f"{name}Logs",
                retention=logs.RetentionDays.ONE_MONTH,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )

    def _route(self, name, handler, method, path, environment):
        """Create a Lambda handler and route `method path` on the API to it."""
        function = self._function(name, handler, environment)
        self.api.add_routes(
            path=path,
            methods=[method],
            integration=integrations.HttpLambdaIntegration(
                f"{name}Integration", function
            ),
        )
        return function
