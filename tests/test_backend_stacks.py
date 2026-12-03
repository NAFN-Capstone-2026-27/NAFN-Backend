import tempfile
import unittest

from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from NAFNBackend.BackendInfrastructure.api_stack import NafnApiStack
from NAFNBackend.BackendInfrastructure.data_stack import (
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
            {"NAFN-Partners", "NAFN-Resources", "NAFN-PartnerEinReservations"},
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
                self.assertTrue(
                    props["Replicas"][0]["PointInTimeRecoverySpecification"][
                        "PointInTimeRecoveryEnabled"
                    ]
                )
                self.assertEqual(resource["DeletionPolicy"], "Retain")

    def test_only_tables_are_created(self):
        self.assertEqual(
            {r["Type"] for r in self.template["Resources"].values()},
            {"AWS::DynamoDB::GlobalTable"},
        )

    def test_outputs_report_the_table_names(self):
        outputs = self.template["Outputs"]
        for output, table in (
            ("PartnersTableName", self.stack.partners_table),
            ("ResourcesTableName", self.stack.resources_table),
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
        cls.template = Template.from_stack(cls.stack).to_json()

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

    def test_health_route_has_its_own_throttle(self):
        stage = self.resource(self.stack.api_stage)
        self.assertEqual(
            stage["Properties"]["RouteSettings"],
            {"GET /health": {"ThrottlingRateLimit": 5, "ThrottlingBurstLimit": 10}},
        )
        self.assertEqual(
            stage["Properties"]["DefaultRouteSettings"],
            {"ThrottlingRateLimit": 10, "ThrottlingBurstLimit": 20},
        )
        route_id = next(
            key
            for key, r in self.template["Resources"].items()
            if r["Type"] == "AWS::ApiGatewayV2::Route"
            and r["Properties"]["RouteKey"] == "GET /health"
        )
        self.assertIn(route_id, stage["DependsOn"])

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

    def test_outputs_report_shared_and_regional_urls(self):
        outputs = self.template["Outputs"]
        self.assertEqual(outputs["ApiUrl"]["Value"], "https://api.example.com")
        self.assertEqual(
            outputs["RegionalApiUrl"]["Value"], "https://api-us-east-2.example.com"
        )


if __name__ == "__main__":
    unittest.main()
