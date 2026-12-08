import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from aws_cdk.assertions import Template

ROOT = Path(__file__).resolve().parents[1]


class AppEnvironmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.config = json.loads((ROOT / "cdk.json").read_text())["context"][
            "environments"
        ]

    def run_app(self, environment, environments, directory):
        return subprocess.run(
            [sys.executable, str(ROOT / "app.py")],
            cwd=directory,
            env={
                **os.environ,
                "CDK_OUTDIR": directory,
                "CDK_CONTEXT_JSON": json.dumps(
                    {"env": environment, "environments": environments}
                ),
            },
            capture_output=True,
            text=True,
            timeout=60,
        )

    def synthesize(self, environment):
        with tempfile.TemporaryDirectory() as directory:
            self.run_app(environment, self.config, directory).check_returncode()
            root = Path(directory)
            manifest = json.loads((root / "manifest.json").read_text())
            stacks = {
                name: artifact
                for name, artifact in manifest["artifacts"].items()
                if artifact["type"] == "aws:cloudformation:stack"
            }
            templates = {
                name: json.loads(
                    (root / artifact["properties"]["templateFile"]).read_text()
                )
                for name, artifact in stacks.items()
            }
            return stacks, templates

    def test_each_environment_synthesizes_data_and_regional_api_stacks(self):
        for name, account, domain_name, regions in (
            (
                "dev",
                "463735866782",
                "dev.nafn.us",
                ["us-east-1", "us-east-2", "us-west-2"],
            ),
            ("staging", "689508754428", "staging.nafn.us", ["us-east-1"]),
            ("prod", "892077328991", "nafn.us", ["us-east-1"]),
        ):
            with self.subTest(environment=name):
                stacks, templates = self.synthesize(name)
                api_stacks = {f"NAFN-Api-{region}": region for region in regions}
                self.assertEqual(
                    set(stacks),
                    {"NAFN-Frontend", "NAFN-Data", "NAFN-GitHubOidc", *api_stacks},
                )
                for stack, artifact in stacks.items():
                    region = api_stacks.get(stack, "us-east-1")
                    self.assertEqual(
                        artifact["environment"], f"aws://{account}/{region}"
                    )
                for stack, region in api_stacks.items():
                    template = templates[stack]
                    self.assertIn("NAFN-Data", stacks[stack]["dependencies"])
                    self.assert_api_domains(template, domain_name, region)
                    # Only a multi-region environment has somewhere to fail over to.
                    Template.from_json(template).resource_count_is(
                        "AWS::Route53::HealthCheck", 1 if len(regions) > 1 else 0
                    )
                    donation_functions = {
                        r["Properties"]["Handler"]: r["Properties"]["Environment"][
                            "Variables"
                        ]
                        for r in template["Resources"].values()
                        if r["Type"] == "AWS::Lambda::Function"
                        and r["Properties"]["Handler"]
                        in (
                            "receive_donation.handler",
                            "sync_donations.handler",
                            "list_ornaments.handler",
                        )
                    }
                    for variables in donation_functions.values():
                        self.assertEqual(
                            json.loads(variables["DONATION_EVENT"])["campaign_id"],
                            "911521",
                        )
                    # Secrets follow cdk.json: the webhook secret in every region,
                    # the API secret and its sync schedule in the primary only.
                    environment = self.config[name]
                    webhook_secret = environment.get("donorbox_signature_secret_name")
                    api_secret = (
                        environment.get("donorbox_api_secret_name")
                        if region == environment["primary_region"]
                        else None
                    )
                    integration_enabled = api_secret is not None
                    self.assertEqual(
                        donation_functions["receive_donation.handler"].get(
                            "DONORBOX_SIGNATURE_SECRET_ID"
                        ),
                        webhook_secret,
                    )
                    self.assertEqual(
                        donation_functions["sync_donations.handler"].get(
                            "DONORBOX_API_SECRET_ID"
                        ),
                        api_secret,
                    )
                    self.assertFalse(
                        any(
                            "SECRET" in key
                            for key in donation_functions["list_ornaments.handler"]
                        )
                    )
                    schedule = next(
                        r["Properties"]
                        for r in template["Resources"].values()
                        if r["Type"] == "AWS::Scheduler::Schedule"
                    )
                    self.assertEqual(
                        schedule["State"],
                        "ENABLED" if integration_enabled else "DISABLED",
                    )
                    api = template["Resources"]["NafnApi5CAE70CD"]
                    cors = api["Properties"]["CorsConfiguration"]
                    self.assertEqual(cors["AllowOrigins"], ["*"])
                    self.assertEqual(
                        set(cors["AllowHeaders"]), {"Content-Type", "Idempotency-Key"}
                    )
                for table in templates["NAFN-Data"]["Resources"].values():
                    self.assertEqual(
                        {r["Region"] for r in table["Properties"]["Replicas"]},
                        set(regions),
                    )

    def test_secondary_regions_stop_synthesis(self):
        invalid = "secondary_regions must be empty or list two regions"
        cases = (
            (["us-east-2"], invalid),
            (["us-east-2", "us-west-2", "us-west-1"], invalid),
            (["us-east-2", "us-east-2"], invalid),
            (["us-east-1", "us-east-2"], invalid),
        )
        for secondary_regions, message in cases:
            dev = {**self.config["dev"], "secondary_regions": secondary_regions}
            with (
                self.subTest(secondary_regions=secondary_regions),
                tempfile.TemporaryDirectory() as out,
            ):
                result = self.run_app("dev", {"dev": dev}, out)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse((Path(out) / "manifest.json").exists())

    def test_secondary_regions_add_replicas_and_an_api_stack_per_region(self):
        regions = ["us-east-1", "us-east-2", "us-west-2"]
        dev = {**self.config["dev"], "secondary_regions": regions[1:]}
        with tempfile.TemporaryDirectory() as directory:
            self.run_app("dev", {"dev": dev}, directory).check_returncode()
            root = Path(directory)
            manifest = json.loads((root / "manifest.json").read_text())
            stacks = {
                name: artifact
                for name, artifact in manifest["artifacts"].items()
                if artifact["type"] == "aws:cloudformation:stack"
            }
            templates = {
                name: json.loads(
                    (root / artifact["properties"]["templateFile"]).read_text()
                )
                for name, artifact in stacks.items()
            }
        api_stacks = [f"NAFN-Api-{region}" for region in regions]
        self.assertEqual(
            set(stacks), {"NAFN-Frontend", "NAFN-Data", "NAFN-GitHubOidc", *api_stacks}
        )
        for region in regions:
            name = f"NAFN-Api-{region}"
            with self.subTest(stack=name):
                self.assertEqual(
                    stacks[name]["environment"], f"aws://463735866782/{region}"
                )
                checks = [
                    r["Properties"]["HealthCheckConfig"]
                    for r in templates[name]["Resources"].values()
                    if r["Type"] == "AWS::Route53::HealthCheck"
                ]
                self.assertEqual(
                    [c["FullyQualifiedDomainName"] for c in checks],
                    [f"api-{region}.dev.nafn.us"],
                )
        for name in api_stacks:
            self.assertEqual(
                {d for d in stacks[name]["dependencies"] if not d.endswith(".assets")},
                {"NAFN-Data"},
            )
        for table in templates["NAFN-Data"]["Resources"].values():
            props = table["Properties"]
            self.assertEqual(props["MultiRegionConsistency"], "STRONG")
            self.assertEqual({r["Region"] for r in props["Replicas"]}, set(regions))
        statements = [
            statement
            for r in templates["NAFN-GitHubOidc"]["Resources"].values()
            if r["Type"] == "AWS::IAM::Policy"
            for statement in r["Properties"]["PolicyDocument"]["Statement"]
            if statement["Action"] == "sts:AssumeRole"
        ]
        self.assertEqual(len(statements), 1)
        roles = {
            part["Fn::Join"][1][2].rsplit(":role/", 1)[1]
            for part in statements[0]["Resource"]
        }
        self.assertEqual(
            roles,
            {
                f"cdk-hnb659fds-{purpose}-role-463735866782-{region}"
                for region in regions
                for purpose in ("deploy", "file-publishing", "lookup")
            },
        )

    def assert_api_domains(self, template, domain_name, region):
        shared = f"api.{domain_name}"
        regional = f"api-{region}.{domain_name}"
        assertions = Template.from_json(template)
        assertions.has_resource_properties(
            "AWS::CertificateManager::Certificate",
            {
                "DomainName": shared,
                "SubjectAlternativeNames": [regional],
                "ValidationMethod": "DNS",
            },
        )
        for hostname in (shared, regional):
            assertions.has_resource_properties(
                "AWS::ApiGatewayV2::DomainName", {"DomainName": hostname}
            )
        assertions.resource_properties_count_is(
            "AWS::ApiGatewayV2::ApiMapping", {"ApiId": {"Ref": "NafnApi5CAE70CD"}}, 2
        )
        assertions.has_resource_properties(
            "AWS::Route53::RecordSet",
            {
                "Name": f"{shared}.",
                "Type": "A",
                "Region": region,
                "SetIdentifier": region,
            },
        )
        assertions.has_resource_properties(
            "AWS::Route53::RecordSet", {"Name": f"{regional}.", "Type": "A"}
        )
        outputs = template["Outputs"]
        self.assertEqual(outputs["ApiUrl"]["Value"], f"https://{shared}")
        self.assertEqual(outputs["RegionalApiUrl"]["Value"], f"https://{regional}")


if __name__ == "__main__":
    unittest.main()
