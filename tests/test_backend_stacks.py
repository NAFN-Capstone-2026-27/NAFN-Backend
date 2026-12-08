import json
import tempfile
import unittest

from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from NAFNBackend.BackendInfrastructure.api_stack import NafnApiStack
from NAFNBackend.BackendInfrastructure.data_stack import (
    DONATIONS_TABLE_NAME,
    ORNAMENT_SLOTS_TABLE_NAME,
    PARTNER_EIN_RESERVATIONS_TABLE_NAME,
    PARTNERS_TABLE_NAME,
    RESOURCES_TABLE_NAME,
    NafnDataStack,
)


class DataStackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output_dir = tempfile.TemporaryDirectory()
        app = App(outdir=cls.output_dir.name)
        cls.stack = NafnDataStack(
            app,
            "DataTest",
            env=Environment(account="123456789012", region="us-east-1"),
        )
        cls.template = Template.from_stack(cls.stack).to_json()

    @classmethod
    def tearDownClass(cls):
        cls.output_dir.cleanup()

    def test_tables_use_fixed_names_and_string_keys_without_indexes(self):
        tables = {
            r["Properties"]["TableName"]: r
            for r in self.template["Resources"].values()
            if r["Type"] == "AWS::DynamoDB::GlobalTable"
        }
        self.assertEqual(
            set(tables),
            {
                "NAFN-Partners",
                "NAFN-Resources",
                "NAFN-PartnerEinReservations",
                "NAFN-Donations",
                "NAFN-OrnamentSlots",
            },
        )
        for name, key in (
            (PARTNERS_TABLE_NAME, "partnerId"),
            (RESOURCES_TABLE_NAME, "resourceId"),
            (PARTNER_EIN_RESERVATIONS_TABLE_NAME, "ein"),
        ):
            with self.subTest(table=name):
                resource = tables[name]
                props = resource["Properties"]
                self.assertEqual(
                    props["KeySchema"], [{"AttributeName": key, "KeyType": "HASH"}]
                )
                self.assertEqual(
                    props["AttributeDefinitions"],
                    [{"AttributeName": key, "AttributeType": "S"}],
                )
                self.assertEqual(props["BillingMode"], "PAY_PER_REQUEST")
                self.assertNotIn("GlobalSecondaryIndexes", props)
                self.assertNotIn("LocalSecondaryIndexes", props)
                self.assertEqual(len(props["Replicas"]), 1)
                self.assertEqual(props["Replicas"][0]["Region"], "us-east-1")
                self.assertTrue(
                    props["Replicas"][0]["PointInTimeRecoverySpecification"][
                        "PointInTimeRecoveryEnabled"
                    ]
                )
                self.assertNotIn("MultiRegionConsistency", props)
                self.assertEqual(resource["DeletionPolicy"], "Retain")

    def test_only_tables_are_created(self):
        self.assertEqual(
            {r["Type"] for r in self.template["Resources"].values()},
            {"AWS::DynamoDB::GlobalTable"},
        )

    def test_event_tables_have_event_partitions_and_retained_protected_storage(self):
        for table, name, sort_key, sort_type in (
            (self.stack.donations_table, DONATIONS_TABLE_NAME, "donationId", "S"),
            (self.stack.ornament_slots_table, ORNAMENT_SLOTS_TABLE_NAME, "slot", "N"),
        ):
            resource = self.template["Resources"][
                self.stack.get_logical_id(table.node.default_child)
            ]
            props = resource["Properties"]
            self.assertEqual(props["TableName"], name)
            self.assertEqual(
                props["KeySchema"],
                [
                    {"AttributeName": "eventId", "KeyType": "HASH"},
                    {"AttributeName": sort_key, "KeyType": "RANGE"},
                ],
            )
            self.assertIn(
                {"AttributeName": sort_key, "AttributeType": sort_type},
                props["AttributeDefinitions"],
            )
            self.assertEqual(props["BillingMode"], "PAY_PER_REQUEST")
            self.assertEqual(resource["DeletionPolicy"], "Retain")
            self.assertTrue(props["Replicas"][0]["DeletionProtectionEnabled"])
            self.assertTrue(
                props["Replicas"][0]["PointInTimeRecoverySpecification"][
                    "PointInTimeRecoveryEnabled"
                ]
            )

    def test_outputs_report_the_table_names(self):
        outputs = self.template["Outputs"]
        for output, table in (
            ("PartnersTableName", self.stack.partners_table),
            ("ResourcesTableName", self.stack.resources_table),
            ("DonationsTableName", self.stack.donations_table),
            ("OrnamentSlotsTableName", self.stack.ornament_slots_table),
            (
                "PartnerEinReservationsTableName",
                self.stack.partner_ein_reservations_table,
            ),
        ):
            with self.subTest(output=output):
                self.assertEqual(
                    outputs[output]["Value"],
                    {"Ref": self.stack.get_logical_id(table.node.default_child)},
                )


class MultiRegionDataStackTests(unittest.TestCase):
    def test_tables_are_strongly_consistent_with_a_replica_in_each_region(self):
        with tempfile.TemporaryDirectory() as output_dir:
            stack = NafnDataStack(
                App(outdir=output_dir),
                "DataTest",
                replica_regions=["us-east-2", "us-west-2"],
                env=Environment(account="123456789012", region="us-east-1"),
            )
            template = Template.from_stack(stack).to_json()
        tables = [
            r["Properties"]
            for r in template["Resources"].values()
            if r["Type"] == "AWS::DynamoDB::GlobalTable"
        ]
        self.assertEqual(len(tables), 5)
        for props in tables:
            with self.subTest(table=props["TableName"]):
                self.assertEqual(props["MultiRegionConsistency"], "STRONG")
                self.assertNotIn("WitnessRegion", str(props))
                self.assertNotIn("TimeToLiveSpecification", props)
                self.assertEqual(
                    {r["Region"] for r in props["Replicas"]},
                    {"us-east-1", "us-east-2", "us-west-2"},
                )
                for replica in props["Replicas"]:
                    self.assertTrue(
                        replica["PointInTimeRecoverySpecification"][
                            "PointInTimeRecoveryEnabled"
                        ]
                    )


class ApiStackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.output_dir = tempfile.TemporaryDirectory()
        app = App(outdir=cls.output_dir.name)
        cls.stack = NafnApiStack(
            app,
            "ApiTest",
            domain_name="example.com",
            hosted_zone_id="Z123456789",
            hosted_zone_name="example.com",
            env=Environment(account="123456789012", region="us-east-2"),
        )
        cls.checked_stack = NafnApiStack(
            app,
            "CheckedApiTest",
            domain_name="example.com",
            hosted_zone_id="Z123456789",
            hosted_zone_name="example.com",
            enable_health_check=True,
            env=Environment(account="123456789012", region="us-east-2"),
        )
        # Synthesis freezes the app, so build both stacks first.
        cls.template = Template.from_stack(cls.stack).to_json()
        cls.checked_template = Template.from_stack(cls.checked_stack).to_json()

    @classmethod
    def tearDownClass(cls):
        cls.output_dir.cleanup()

    def resource(self, construct):
        return self.template["Resources"][
            self.stack.get_logical_id(construct.node.default_child)
        ]

    def policy_statements(self, function):
        role_id = self.stack.get_logical_id(function.role.node.default_child)
        return [
            statement
            for resource in self.template["Resources"].values()
            if resource["Type"] == "AWS::IAM::Policy"
            and {"Ref": role_id} in resource["Properties"]["Roles"]
            for statement in resource["Properties"]["PolicyDocument"]["Statement"]
        ]

    @staticmethod
    def table_arn(name):
        return {
            "Fn::Join": [
                "",
                [
                    "arn:",
                    {"Ref": "AWS::Partition"},
                    f":dynamodb:us-east-2:123456789012:table/{name}",
                ],
            ]
        }

    def test_api_stack_does_not_own_tables(self):
        self.assertNotIn(
            "AWS::DynamoDB::GlobalTable",
            {r["Type"] for r in self.template["Resources"].values()},
        )

    def test_donation_handlers_are_disabled_without_configuration_and_have_scoped_grants(
        self,
    ):
        for function in (
            self.stack.list_ornaments_function,
            self.stack.receive_donation_function,
        ):
            variables = self.resource(function)["Properties"]["Environment"][
                "Variables"
            ]
            self.assertEqual(
                variables,
                {
                    "DONATIONS_TABLE_NAME": DONATIONS_TABLE_NAME,
                    "ORNAMENT_SLOTS_TABLE_NAME": ORNAMENT_SLOTS_TABLE_NAME,
                    "DONATION_EVENT": "{}",
                },
            )
            for statement in self.policy_statements(function):
                self.assertIn(
                    statement["Resource"],
                    (
                        self.table_arn(DONATIONS_TABLE_NAME),
                        self.table_arn(ORNAMENT_SLOTS_TABLE_NAME),
                    ),
                )
        read_actions = {
            action
            for statement in self.policy_statements(self.stack.list_ornaments_function)
            for action in (
                statement["Action"]
                if isinstance(statement["Action"], list)
                else [statement["Action"]]
            )
        }
        self.assertEqual(read_actions, {"dynamodb:Query"})

    def test_configured_handlers_load_separate_secrets_at_runtime(self):
        with tempfile.TemporaryDirectory() as outdir:
            stack = NafnApiStack(
                App(outdir=outdir),
                "ConfiguredDonations",
                domain_name="example.com",
                hosted_zone_id="Z123456789",
                hosted_zone_name="example.com",
                donation_event={
                    "event_id": "christmas-2026",
                    "campaign_id": "911521",
                    "start": "2026-12-01",
                    "end": "2027-01-01",
                },
                donorbox_signature_secret_name="nafn/test-webhook",
                donorbox_api_secret_name="nafn/test-api",
                env=Environment(account="123456789012", region="us-east-2"),
            )
            template = Template.from_stack(stack).to_json()

            def variables(function):
                logical_id = stack.get_logical_id(function.node.default_child)
                return template["Resources"][logical_id]["Properties"]["Environment"][
                    "Variables"
                ]

            webhook = variables(stack.receive_donation_function)
            public = variables(stack.list_ornaments_function)
            self.assertEqual(
                webhook["DONORBOX_SIGNATURE_SECRET_ID"], "nafn/test-webhook"
            )
            sync = variables(stack.sync_donations_function)
            self.assertEqual(sync["DONORBOX_API_SECRET_ID"], "nafn/test-api")
            self.assertNotIn("DONORBOX_API_SECRET_ID", webhook)
            self.assertNotIn("DONORBOX_SIGNATURE_SECRET_ID", sync)
            self.assertFalse(any("SECRET" in key for key in public))
            self.assertNotIn("{{resolve:secretsmanager:", json.dumps(template))
            schedules = [
                r["Properties"]
                for r in template["Resources"].values()
                if r["Type"] == "AWS::Scheduler::Schedule"
            ]
            self.assertEqual(schedules[0]["State"], "ENABLED")
            for function, own_secret, other_secret in (
                (stack.receive_donation_function, "nafn/test-webhook", "nafn/test-api"),
                (stack.sync_donations_function, "nafn/test-api", "nafn/test-webhook"),
            ):
                role_id = stack.get_logical_id(function.role.node.default_child)
                statements = [
                    statement
                    for resource in template["Resources"].values()
                    if resource["Type"] == "AWS::IAM::Policy"
                    and {"Ref": role_id} in resource["Properties"]["Roles"]
                    for statement in resource["Properties"]["PolicyDocument"][
                        "Statement"
                    ]
                ]
                secret_grants = [
                    statement
                    for statement in statements
                    if "secretsmanager:GetSecretValue" in statement["Action"]
                ]
                self.assertEqual(len(secret_grants), 1)
                grant = json.dumps(secret_grants[0]["Resource"])
                self.assertIn(own_secret + "-??????", grant)
                self.assertNotIn(other_secret, grant)

            self.assertEqual(
                json.loads(public["DONATION_EVENT"])["campaign_id"], "911521"
            )

    def test_sync_runs_hourly_and_unconfigured_schedule_is_disabled(self):
        props = self.resource(self.stack.sync_donations_function)["Properties"]
        self.assertEqual(props["Timeout"], 120)
        schedules = [
            r["Properties"]
            for r in self.template["Resources"].values()
            if r["Type"] == "AWS::Scheduler::Schedule"
        ]
        self.assertEqual(len(schedules), 1)
        schedule = schedules[0]
        self.assertEqual(schedule["State"], "DISABLED")
        self.assertEqual(schedule["ScheduleExpression"], "rate(1 hour)")
        self.assertEqual(schedule["FlexibleTimeWindow"], {"Mode": "OFF"})
        self.assertEqual(schedule["Target"]["Input"], "{}")
        self.assertEqual(
            schedule["Target"]["RetryPolicy"],
            {"MaximumEventAgeInSeconds": 3600, "MaximumRetryAttempts": 2},
        )
        function_arn = {
            "Fn::GetAtt": [
                self.stack.get_logical_id(
                    self.stack.sync_donations_function.node.default_child
                ),
                "Arn",
            ]
        }
        self.assertEqual(schedule["Target"]["Arn"], function_arn)
        invoke_statements = [
            s
            for s in self.policy_statements(self.stack.sync_donations_function)
            if s["Action"] == "lambda:InvokeFunction"
        ]
        self.assertEqual(invoke_statements, [])
        self.assertFalse(
            any(
                r["Type"] == "AWS::CloudWatch::Alarm"
                for r in self.template["Resources"].values()
            )
        )

    def test_handlers_receive_only_the_table_names_they_use(self):
        expected = {
            self.stack.create_partner_function: {
                "PARTNERS_TABLE_NAME": PARTNERS_TABLE_NAME,
                "PARTNER_EIN_RESERVATIONS_TABLE_NAME": PARTNER_EIN_RESERVATIONS_TABLE_NAME,
            },
            self.stack.list_partners_function: {
                "PARTNERS_TABLE_NAME": PARTNERS_TABLE_NAME
            },
            self.stack.create_resource_function: {
                "PARTNERS_TABLE_NAME": PARTNERS_TABLE_NAME,
                "RESOURCES_TABLE_NAME": RESOURCES_TABLE_NAME,
            },
            self.stack.list_resources_function: {
                "RESOURCES_TABLE_NAME": RESOURCES_TABLE_NAME
            },
            self.stack.health_function: {"PARTNERS_TABLE_NAME": PARTNERS_TABLE_NAME},
        }
        for function, variables in expected.items():
            with self.subTest(function=function.node.id):
                props = self.resource(function)["Properties"]
                self.assertEqual(props["Environment"]["Variables"], variables)
                self.assertEqual(props["Runtime"], "python3.13")
                self.assertEqual(props["Architectures"], ["arm64"])
                self.assertEqual(props["MemorySize"], 256)
                self.assertEqual(props["Timeout"], 10)
                self.assertIn("LogGroup", props["LoggingConfig"])

    def test_permissions_are_limited_to_this_regions_tables(self):
        expected = {
            self.stack.create_partner_function: [
                {
                    "Effect": "Allow",
                    "Action": ["dynamodb:PutItem", "dynamodb:GetItem"],
                    "Resource": self.table_arn(PARTNERS_TABLE_NAME),
                },
                {
                    "Effect": "Allow",
                    "Action": ["dynamodb:PutItem", "dynamodb:GetItem"],
                    "Resource": self.table_arn(PARTNER_EIN_RESERVATIONS_TABLE_NAME),
                },
            ],
            self.stack.list_partners_function: [
                {
                    "Effect": "Allow",
                    "Action": "dynamodb:Scan",
                    "Resource": self.table_arn(PARTNERS_TABLE_NAME),
                },
            ],
            self.stack.create_resource_function: [
                {
                    "Effect": "Allow",
                    "Action": "dynamodb:PutItem",
                    "Resource": self.table_arn(RESOURCES_TABLE_NAME),
                },
                {
                    "Effect": "Allow",
                    "Action": "dynamodb:GetItem",
                    "Resource": self.table_arn(PARTNERS_TABLE_NAME),
                },
            ],
            self.stack.list_resources_function: [
                {
                    "Effect": "Allow",
                    "Action": "dynamodb:Scan",
                    "Resource": self.table_arn(RESOURCES_TABLE_NAME),
                },
            ],
            self.stack.health_function: [
                {
                    "Effect": "Allow",
                    "Action": "dynamodb:GetItem",
                    "Resource": self.table_arn(PARTNERS_TABLE_NAME),
                },
            ],
        }
        for function, statements in expected.items():
            with self.subTest(function=function.node.id):
                self.assertCountEqual(self.policy_statements(function), statements)

    def test_each_route_integrates_with_the_correct_handler(self):
        resources = self.template["Resources"]
        routes = {
            r["Properties"]["RouteKey"]: r["Properties"]
            for r in resources.values()
            if r["Type"] == "AWS::ApiGatewayV2::Route"
        }
        expected = {
            "POST /partners": self.stack.create_partner_function,
            "GET /partners": self.stack.list_partners_function,
            "POST /resources": self.stack.create_resource_function,
            "GET /resources": self.stack.list_resources_function,
            "GET /health": self.stack.health_function,
            "GET /ornaments": self.stack.list_ornaments_function,
            "POST /donations": self.stack.receive_donation_function,
        }
        self.assertEqual(set(routes), set(expected))
        api_ref = {"Ref": self.stack.get_logical_id(self.stack.api.node.default_child)}
        for route_key, function in expected.items():
            with self.subTest(route=route_key):
                function_id = self.stack.get_logical_id(function.node.default_child)
                integrations = [
                    key
                    for key, r in resources.items()
                    if r["Type"] == "AWS::ApiGatewayV2::Integration"
                    and r["Properties"]["IntegrationUri"]
                    == {"Fn::GetAtt": [function_id, "Arn"]}
                ]
                self.assertEqual(len(integrations), 1)
                self.assertEqual(routes[route_key]["ApiId"], api_ref)
                self.assertEqual(
                    routes[route_key]["Target"],
                    {"Fn::Join": ["", ["integrations/", {"Ref": integrations[0]}]]},
                )

    def test_certificate_covers_shared_and_regional_hostnames(self):
        Template.from_json(self.template).has_resource_properties(
            "AWS::CertificateManager::Certificate",
            {
                "DomainName": "api.example.com",
                "SubjectAlternativeNames": ["api-us-east-2.example.com"],
                "ValidationMethod": "DNS",
            },
        )

    def test_hostnames_route_to_this_regions_api(self):
        records = {
            r["Properties"]["Name"]: r["Properties"]
            for r in self.template["Resources"].values()
            if r["Type"] == "AWS::Route53::RecordSet"
        }
        self.assertEqual(
            set(records), {"api.example.com.", "api-us-east-2.example.com."}
        )
        shared = records["api.example.com."]
        self.assertEqual(shared["Region"], "us-east-2")
        self.assertEqual(shared["SetIdentifier"], "us-east-2")
        # The regional hostname always answers with this region.
        regional = records["api-us-east-2.example.com."]
        self.assertNotIn("Region", regional)
        self.assertNotIn("SetIdentifier", regional)

        api_ref = {"Ref": self.stack.get_logical_id(self.stack.api.node.default_child)}
        for hostname, construct_id in (
            ("api.example.com", "ApiDomain"),
            ("api-us-east-2.example.com", "RegionalApiDomain"),
        ):
            with self.subTest(hostname=hostname):
                record = records[f"{hostname}."]
                self.assertEqual(record["Type"], "A")
                domain = self.stack.node.find_child(f"{construct_id}Name")
                domain_id = self.stack.get_logical_id(domain.node.default_child)
                self.assertEqual(
                    self.template["Resources"][domain_id]["Properties"]["DomainName"],
                    hostname,
                )
                self.assertEqual(
                    record["AliasTarget"]["DNSName"],
                    {"Fn::GetAtt": [domain_id, "RegionalDomainName"]},
                )
                mapping = self.resource(
                    self.stack.node.find_child(f"{construct_id}Mapping")
                )["Properties"]
                self.assertEqual(mapping["DomainName"], {"Ref": domain_id})
                self.assertEqual(mapping["ApiId"], api_ref)
                self.assertEqual(mapping["Stage"], "$default")

    def test_latency_record_has_no_health_check_by_default(self):
        types = {r["Type"] for r in self.template["Resources"].values()}
        self.assertNotIn("AWS::Route53::HealthCheck", types)
        for r in self.template["Resources"].values():
            if r["Type"] == "AWS::Route53::RecordSet":
                self.assertNotIn("HealthCheckId", r["Properties"])

    def test_health_check_calls_the_regional_health_route(self):
        resources = self.checked_template["Resources"]
        checks = {
            key: r["Properties"]["HealthCheckConfig"]
            for key, r in resources.items()
            if r["Type"] == "AWS::Route53::HealthCheck"
        }
        self.assertEqual(len(checks), 1)
        check_id, config = next(iter(checks.items()))
        self.assertEqual(
            {k: config[k] for k in config if k not in ("Inverted", "MeasureLatency")},
            {
                "Type": "HTTPS",
                "FullyQualifiedDomainName": "api-us-east-2.example.com",
                "Port": 443,
                "ResourcePath": "/health",
                "EnableSNI": True,
                "RequestInterval": 30,
                "FailureThreshold": 3,
            },
        )
        records = {
            r["Properties"]["Name"]: r["Properties"]
            for r in resources.values()
            if r["Type"] == "AWS::Route53::RecordSet"
        }
        self.assertEqual(
            records["api.example.com."]["HealthCheckId"], {"Ref": check_id}
        )
        # The regional hostname must keep answering so the check can reach it.
        self.assertNotIn("HealthCheckId", records["api-us-east-2.example.com."])

    def test_outputs_report_shared_and_regional_urls(self):
        outputs = self.template["Outputs"]
        self.assertEqual(outputs["ApiUrl"]["Value"], "https://api.example.com")
        self.assertEqual(
            outputs["RegionalApiUrl"]["Value"], "https://api-us-east-2.example.com"
        )


if __name__ == "__main__":
    unittest.main()
