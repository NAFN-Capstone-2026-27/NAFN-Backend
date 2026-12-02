import contextlib
import importlib
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
from botocore.exceptions import ClientError, EndpointConnectionError
from botocore.stub import Stubber

LAMBDA_DIR = (
    Path(__file__).resolve().parents[1] / "NAFNBackend/BackendInfrastructure/lambda"
)
with (
    patch.dict(os.environ, {"PARTNERS_TABLE_NAME": "test-partners"}),
    patch.object(sys, "path", [str(LAMBDA_DIR), *sys.path]),
    patch("boto3.client") as client_factory,
):
    health = importlib.import_module("NAFNBackend.BackendInfrastructure.lambda.health")
CLIENT_CONFIG = client_factory.call_args.kwargs["config"]


class HealthTests(unittest.TestCase):
    def setUp(self):
        self.client = MagicMock()
        for patcher in (
            patch.object(health, "client", self.client),
            patch.dict(os.environ, {"AWS_REGION": "us-east-2"}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_successful_strong_read_reports_healthy_region(self):
        self.client.get_item.return_value = {}
        response = health.handler({}, None)
        self.assertEqual(response["statusCode"], 200)
        self.assertEqual(response["headers"]["Content-Type"], "application/json")
        self.assertEqual(
            json.loads(response["body"]), {"status": "ok", "region": "us-east-2"}
        )
        self.client.get_item.assert_called_once_with(
            TableName="test-partners",
            Key={"partnerId": {"S": "health-check"}},
            ConsistentRead=True,
        )

    def test_dynamodb_errors_and_unreachable_endpoints_report_unavailable(self):
        for error in (
            ClientError(
                {"Error": {"Code": "InternalServerError", "Message": "no quorum"}},
                "GetItem",
            ),
            EndpointConnectionError(endpoint_url="https://dynamodb.example"),
        ):
            with self.subTest(error=type(error).__name__):
                self.client.get_item.side_effect = error
                response = health.handler({}, None)
                self.assertEqual(response["statusCode"], 503)
                self.assertEqual(
                    json.loads(response["body"]),
                    {"status": "unavailable", "region": "us-east-2"},
                )
        self.assertIn("Health check read failed", self.output.getvalue())

    def test_unexpected_errors_are_not_reported_as_healthy(self):
        self.client.get_item.side_effect = RuntimeError("bug")
        with self.assertRaisesRegex(RuntimeError, "bug"):
            health.handler({}, None)

    def test_client_fails_fast_without_retries(self):
        self.assertEqual(CLIENT_CONFIG.connect_timeout, 1)
        self.assertEqual(CLIENT_CONFIG.read_timeout, 1)
        self.assertEqual(CLIENT_CONFIG.retries, {"mode": "standard", "max_attempts": 1})

    def test_real_sdk_sends_a_strongly_consistent_probe_read(self):
        client = boto3.Session(
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
            region_name="us-east-1",
        ).client("dynamodb")
        with Stubber(client) as stubber, patch.object(health, "client", client):
            stubber.add_response(
                "get_item",
                {},
                {
                    "TableName": "test-partners",
                    "Key": {"partnerId": {"S": "health-check"}},
                    "ConsistentRead": True,
                },
            )
            response = health.handler({}, None)
            stubber.assert_no_pending_responses()
        self.assertEqual(response["statusCode"], 200)


if __name__ == "__main__":
    unittest.main()
