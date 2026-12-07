"""Runtime secrets and reconciliation use fake clients and in-memory tables only."""

import importlib
import json
import os
import sys
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch

import test_donations as fixtures
from test_donations import CONFIG, LAMBDA_DIR, gift

with patch.object(sys, "path", [str(LAMBDA_DIR), *sys.path]):
    sync = importlib.import_module("sync_donations")
    secrets = importlib.import_module("donorbox_secrets")


class SecretTests(unittest.TestCase):
    def setUp(self):
        secrets._cache.clear()
        self.client = MagicMock()
        client_patch = patch.object(secrets, "_client", self.client)
        client_patch.start()
        self.addCleanup(client_patch.stop)
        self.addCleanup(secrets._cache.clear)

    def test_cache_refreshes_after_five_minutes(self):
        self.client.get_secret_value.side_effect = [
            {"SecretString": '{"signatureSecret":"first"}'},
            {"SecretString": '{"signatureSecret":"rotated"}'},
        ]
        with patch.object(secrets.time, "monotonic", return_value=0):
            self.assertEqual(
                secrets.load_json_secret("test", ("signatureSecret",))[
                    "signatureSecret"
                ],
                "first",
            )
        with patch.object(secrets.time, "monotonic", return_value=299):
            secrets.load_json_secret("test", ("signatureSecret",))
        self.assertEqual(self.client.get_secret_value.call_count, 1)
        with patch.object(secrets.time, "monotonic", return_value=301):
            self.assertEqual(
                secrets.load_json_secret("test", ("signatureSecret",))[
                    "signatureSecret"
                ],
                "rotated",
            )
        self.client.get_secret_value.assert_called_with(SecretId="test")

    def test_expired_cache_never_masks_secret_fetch_failure(self):
        secrets._cache["test"] = (0, {"signatureSecret": "old"})
        self.client.get_secret_value.side_effect = RuntimeError("unavailable")
        with self.assertRaises(RuntimeError):
            secrets.load_json_secret("test", ("signatureSecret",))

    def test_invalid_secrets_are_not_cached(self):
        for value in ("broken", "[]", "{}", '{"email":42}', '{"email":" "}'):
            self.client.get_secret_value.return_value = {"SecretString": value}
            with self.assertRaises(ValueError):
                secrets.load_json_secret("test", ("email",))
            self.assertNotIn("test", secrets._cache)


class SyncTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(
            os.environ,
            {
                "DONATION_EVENT": json.dumps(CONFIG),
                "DONORBOX_API_SECRET_ID": "test-api",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        credentials = patch.object(
            sync,
            "load_json_secret",
            return_value={"email": "test@example.com", "apiKey": "fake-key"},
        )
        self.secret = credentials.start()
        self.addCleanup(credentials.stop)
        store_patch = patch.object(sync, "DonationStore")
        self.store = store_patch.start().return_value
        self.store.process.return_value = "processed"
        self.addCleanup(store_patch.stop)
        self.context = MagicMock()

    def test_manual_empty_event_follows_all_pages_and_uses_shared_processor(self):
        with patch.object(
            sync,
            "urlopen",
            side_effect=[
                BytesIO(json.dumps([gift()] * 100).encode()),
                BytesIO(json.dumps([gift(2)]).encode()),
            ],
        ) as fetch:
            result = sync.handler({}, self.context)
        self.assertEqual(
            result,
            {
                "status": "complete",
                "pages": 2,
                "processed": 101,
                "ignored": 0,
                "failed": 0,
            },
        )
        self.assertEqual(self.store.process.call_count, 101)
        self.assertIn("campaign_id=911521", fetch.call_args_list[0].args[0].full_url)
        self.assertEqual(
            fetch.call_args_list[0].args[0].get_header("User-agent"),
            "NAFN-DonationSync/1.0",
        )
        self.assertIn("page=2", fetch.call_args_list[1].args[0].full_url)
        self.assertIn("per_page=100", fetch.call_args_list[1].args[0].full_url)
        self.assertTrue(
            self.store.process.call_args.args[1].endswith("#00000000000000000000")
        )
        self.secret.assert_called_once_with("test-api", ("email", "apiKey"))

    def test_api_and_database_errors_propagate_for_retry(self):
        with (
            patch.object(sync, "fetch_page", side_effect=RuntimeError("api down")),
            self.assertRaises(RuntimeError),
        ):
            sync.handler({}, self.context)
        self.store.process.side_effect = RuntimeError("database down")
        with (
            patch.object(sync, "fetch_page", return_value=([gift()], "version")),
            self.assertRaises(RuntimeError),
        ):
            sync.handler({}, self.context)

    def test_malformed_record_is_skipped_without_blocking_the_rest(self):
        self.store.process.side_effect = [ValueError("bad"), "processed", "ignored"]
        with (
            patch.object(
                sync, "fetch_page", return_value=([gift(1), gift(2), gift(3)], "v")
            ),
            self.assertLogs(sync.logger, "ERROR") as logs,
        ):
            result = sync.handler({}, self.context)
        self.assertEqual(
            result,
            {
                "status": "complete",
                "pages": 1,
                "processed": 1,
                "ignored": 1,
                "failed": 1,
            },
        )
        self.assertIn("donation 1", logs.output[0])
        self.assertNotIn("private@example.com", "".join(logs.output))


class SyncIntegrationTests(unittest.TestCase):
    def test_repeated_import_keeps_total_and_ornament_identity(self):
        # Reuse the isolated table fixture without duplicating its entire test suite.
        fixture = fixtures.DonationsTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        context = MagicMock()
        with (
            patch.dict(os.environ, {"DONORBOX_API_SECRET_ID": "fake-api"}),
            patch.object(
                sync,
                "load_json_secret",
                return_value={"email": "fake", "apiKey": "fake"},
            ),
            patch.object(
                sync,
                "fetch_page",
                side_effect=[
                    (
                        [gift(anonymous_donation=True), gift(2, questions=[])],
                        "2026-12-05#0",
                    ),
                    (
                        [gift(anonymous_donation=True), gift(2, questions=[])],
                        "2026-12-06#0",
                    ),
                ],
            ),
        ):
            sync.handler({}, context)
            first = fixture.public()
            sync.handler({}, context)
            second = fixture.public()
        self.assertEqual(first["ornaments"], second["ornaments"])
        self.assertEqual(second["ornaments"][0]["displayName"], "Jane S.")
        self.assertEqual(len(second["ornaments"]), 2)
        self.assertEqual(second["ornaments"][1]["displayName"], "Anonymous supporter")
        self.assertEqual(second["event"]["totalRaised"], 50)
        self.assertEqual(second["event"]["donorCount"], 1)
