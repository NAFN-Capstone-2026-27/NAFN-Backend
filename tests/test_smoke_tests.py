import contextlib
import io
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from boto3.dynamodb.conditions import Attr

import post_deployment_tests as smoke


class ConditionalFailure(Exception):
    pass


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.config = {
            "account": "123456789012",
            "primary_region": "us-east-1",
            "project_name": "Demo",
            "domain_name": "dev.example.org",
        }
        self.environments = {"dev": self.config}
        self.session = MagicMock()
        self.session.client.return_value.get_caller_identity.return_value = {
            "Account": "123456789012"
        }
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_production_is_rejected_before_aws_or_http(self):
        with self.assertRaises(ValueError):
            smoke.check_target_is_writable("prod", {"prod": self.config}, self.session)
        self.session.client.assert_not_called()

    def test_wrong_account_is_rejected(self):
        self.session.client.return_value.get_caller_identity.return_value = {
            "Account": "999999999999"
        }
        with self.assertRaisesRegex(ValueError, "Credentials"):
            smoke.check_target_is_writable("dev", self.environments, self.session)

    def test_environment_cannot_alias_a_production_stack(self):
        with self.assertRaisesRegex(ValueError, "shares a stack"):
            smoke.check_target_is_writable(
                "dev", {**self.environments, "prod": self.config.copy()}, self.session
            )

    def test_allowed_account_and_stack_are_accepted(self):
        smoke.check_target_is_writable("dev", self.environments, self.session)

    def test_environment_cannot_share_a_production_api_domain(self):
        prod = {**self.config, "account": "999999999999"}
        with self.assertRaisesRegex(ValueError, "shares an API domain"):
            smoke.check_target_is_writable(
                "dev", {**self.environments, "prod": prod}, self.session
            )

    def test_cleanup_uses_exact_id_and_unique_name_condition(self):
        table = MagicMock()
        table.meta.client.exceptions.ConditionalCheckFailedException = (
            ConditionalFailure
        )
        identifier = str(uuid4())
        name = f"Post-Deployment Test {uuid4()} Location"
        smoke.delete_test_record(table, "resourceId", identifier, name)
        table.delete_item.assert_called_once_with(
            Key={"resourceId": identifier},
            ConditionExpression=Attr("name").eq(name),
        )

    def test_cleanup_rejects_non_test_records_or_wrong_keys(self):
        table = MagicMock()
        for key, identifier, name in (
            ("ein", "123456789", "Post-Deployment Test Example"),
            ("partnerId", "not-a-uuid", "Post-Deployment Test Example"),
            ("resourceId", str(uuid4()), "Real Resource"),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                smoke.delete_test_record(table, key, identifier, name)
        table.delete_item.assert_not_called()

    def test_cleanup_condition_failure_is_reported(self):
        table = MagicMock()
        table.meta.client.exceptions.ConditionalCheckFailedException = (
            ConditionalFailure
        )
        table.delete_item.side_effect = ConditionalFailure()
        with self.assertRaisesRegex(RuntimeError, "name changed"):
            smoke.delete_test_record(
                table, "partnerId", str(uuid4()), "Post-Deployment Test Example"
            )

    def test_missing_new_table_output_stops_before_requests(self):
        with (
            patch.object(
                smoke, "stack_outputs", return_value={"ApiUrl": "https://example.org"}
            ),
            patch.object(smoke, "request") as request,
        ):
            with self.assertRaisesRegex(ValueError, "required table/API outputs"):
                smoke.run_checks(self.session, self.config)
            request.assert_not_called()

    def test_outputs_are_read_from_the_data_and_primary_api_stacks(self):
        outputs = {
            "Demo-Data": {"PartnersTableName": "p", "ResourcesTableName": "r"},
            "Demo-Api-us-east-1": {
                "ApiUrl": "https://api.example.org",
                "RegionalApiUrl": "https://api-us-east-1.dev.example.org",
            },
        }
        with (
            patch.object(
                smoke,
                "stack_outputs",
                side_effect=lambda _, name, region: outputs[name],
            ) as stack_outputs,
            patch.object(smoke, "request") as request,
        ):
            with self.assertRaisesRegex(ValueError, "https://api.dev.example.org"):
                smoke.run_checks(self.session, self.config)
            request.assert_not_called()
        self.assertEqual(
            [c.args[1:] for c in stack_outputs.call_args_list],
            [("Demo-Data", "us-east-1"), ("Demo-Api-us-east-1", "us-east-1")],
        )

    def test_unexpected_api_endpoint_stops_before_requests(self):
        for api_url in (
            "https://api.example.org",
            "https://example.execute-api.us-east-1.amazonaws.com",
            "http://api.dev.example.org",
            "https://api.dev.example.org/wrong-stage",
        ):
            outputs = {
                "ApiUrl": api_url,
                "RegionalApiUrl": "https://api-us-east-1.dev.example.org",
                "PartnersTableName": "partners",
                "ResourcesTableName": "resources",
            }
            with (
                self.subTest(api_url=api_url),
                patch.object(smoke, "stack_outputs", return_value=outputs),
                patch.object(smoke, "request") as request,
            ):
                with self.assertRaisesRegex(ValueError, "https://api.dev.example.org"):
                    smoke.run_checks(self.session, self.config)
                request.assert_not_called()

    def test_unexpected_regional_endpoint_stops_before_requests(self):
        for regional_url in (
            "https://api.dev.example.org",
            "https://api-us-west-2.dev.example.org",
            "https://example.execute-api.us-east-1.amazonaws.com",
        ):
            outputs = {
                "ApiUrl": "https://api.dev.example.org",
                "RegionalApiUrl": regional_url,
                "PartnersTableName": "partners",
                "ResourcesTableName": "resources",
            }
            with (
                self.subTest(regional_url=regional_url),
                patch.object(smoke, "stack_outputs", return_value=outputs),
                patch.object(smoke, "request") as request,
            ):
                with self.assertRaisesRegex(
                    ValueError, "https://api-us-east-1.dev.example.org"
                ):
                    smoke.run_checks(self.session, self.config)
                request.assert_not_called()

    def exercise_backend(
        self,
        *,
        secondary_regions=(),
        unhealthy_region=None,
        health_body=None,
        unexpected_create_status=False,
        fail_listing=False,
        cleanup_failure=False,
        stale_listings=0,
    ):
        self.config["secondary_regions"] = list(secondary_regions)
        regions = [self.config["primary_region"], *secondary_regions]

        def stack_outputs(_, name, region):
            if name == "Demo-Data":
                self.assertEqual(region, "us-east-1")
                return {
                    "PartnersTableName": "partners",
                    "ResourcesTableName": "resources",
                }
            self.assertEqual(name, f"Demo-Api-{region}")
            return {
                "ApiUrl": "https://api.dev.example.org",
                "RegionalApiUrl": f"https://api-{region}.dev.example.org",
            }

        self.requested_hosts = []
        records = {"partners": [], "resources": []}
        deleted = []
        self.listing_calls = {"partners": 0, "resources": 0}
        tables = {name: MagicMock() for name in records}
        self.tables = tables
        self.session.resource.return_value.Table.side_effect = tables.__getitem__
        for table_name, table in tables.items():
            table.meta.client.exceptions.ConditionalCheckFailedException = (
                ConditionalFailure
            )

            def delete(*, Key, ConditionExpression, table_name=table_name):
                if cleanup_failure and not deleted:
                    deleted.append((table_name, Key, "failed"))
                    raise RuntimeError("cleanup unavailable")
                key, identifier = next(iter(Key.items()))
                match = next(
                    item for item in records[table_name] if item[key] == identifier
                )
                self.assertEqual(ConditionExpression, Attr("name").eq(match["name"]))
                records[table_name].remove(match)
                deleted.append((table_name, Key, "deleted"))

            table.delete_item.side_effect = delete

        def request(method, url, payload=None):
            host, path = url.removeprefix("https://").split("/", 1)
            self.requested_hosts.append(host)
            if path == "health":
                self.assertEqual(method, "GET")
                if host == "api.dev.example.org":
                    return 200, {"status": "ok", "region": regions[-1]}
                region = host.removeprefix("api-").removesuffix(".dev.example.org")
                if region == unhealthy_region:
                    return 503, {"status": "unavailable", "region": region}
                return 200, health_body or {"status": "ok", "region": region}
            self.assertIn(host, [f"api-{r}.dev.example.org" for r in regions])
            name = path
            if method == "GET":
                if fail_listing:
                    raise OSError("HTTP unavailable")
                self.listing_calls[name] += 1
                if self.listing_calls[name] <= stale_listings:
                    return 200, {name: []}
                return 200, {name: records[name].copy()}
            key = "partnerId" if name == "partners" else "resourceId"
            if name == "resources":
                self.assertEqual(
                    payload["partnerId"], records["partners"][-1]["partnerId"]
                )
            item = {
                **payload,
                key: str(uuid4()),
                "createdAt": "2026-10-26T12:00:00+00:00",
            }
            records[name].append(item)
            status = 200 if name == "resources" and unexpected_create_status else 201
            return status, item.copy()

        with (
            patch.object(smoke, "stack_outputs", side_effect=stack_outputs),
            patch.object(smoke, "request", side_effect=request),
            patch.object(smoke.time, "sleep") as sleep,
        ):
            result = smoke.run_checks(self.session, self.config)
        self.sleep = sleep
        return result, records, deleted

    def test_full_smoke_flow_passes_and_removes_resources_before_partners(self):
        result, records, deleted = self.exercise_backend()
        self.assertEqual(result, 0)
        self.assertEqual(records, {"partners": [], "resources": []})
        self.assertEqual(
            [name for name, _, _ in deleted],
            ["resources", "partners"],
        )
        self.assertIn("6/6 checks passed", self.output.getvalue())

    def test_listing_is_polled_until_a_lagging_read_includes_new_records(self):
        result, records, _ = self.exercise_backend(stale_listings=2)
        self.assertEqual(result, 0)
        self.assertEqual(self.listing_calls, {"partners": 3, "resources": 3})
        self.assertEqual(self.sleep.call_count, 4)
        self.assertEqual(records, {"partners": [], "resources": []})
        self.assertIn("6/6 checks passed", self.output.getvalue())

    def test_listing_that_never_includes_new_records_fails_and_cleans_up(self):
        result, records, _ = self.exercise_backend(stale_listings=smoke.LIST_ATTEMPTS)
        self.assertEqual(result, 1)
        self.assertEqual(
            self.listing_calls,
            {"partners": smoke.LIST_ATTEMPTS, "resources": smoke.LIST_ATTEMPTS},
        )
        self.assertEqual(records, {"partners": [], "resources": []})
        self.assertIn("4/6 checks passed", self.output.getvalue())

    def test_unhealthy_region_fails_but_still_runs_and_cleans_up(self):
        for case in (
            {"unhealthy_region": "us-east-1"},
            {"health_body": {"status": "ok", "region": "us-west-2"}},
            {"health_body": {"message": "Not Found"}},
        ):
            with self.subTest(**case):
                self.output.seek(0)
                self.output.truncate()
                result, records, _ = self.exercise_backend(**case)
                self.assertEqual(result, 1)
                self.assertEqual(records, {"partners": [], "resources": []})
                self.assertIn("5/6 checks passed", self.output.getvalue())

    def test_every_region_is_tested_through_its_own_hostname(self):
        regions = ["us-east-1", "us-east-2", "us-west-2"]
        result, records, deleted = self.exercise_backend(secondary_regions=regions[1:])
        self.assertEqual(result, 0)
        self.assertIn("16/16 checks passed", self.output.getvalue())
        self.assertEqual(records, {"partners": [], "resources": []})
        self.assertEqual(len(deleted), 6)
        hosts = [f"api-{region}.dev.example.org" for region in regions]
        # Each region gets health, two creates, and two lists; the shared
        # hostname is checked last.
        self.assertEqual(
            self.requested_hosts,
            [host for host in hosts for _ in range(5)] + ["api.dev.example.org"],
        )

    def test_one_unhealthy_region_does_not_stop_the_others(self):
        result, records, _ = self.exercise_backend(
            secondary_regions=["us-east-2", "us-west-2"],
            unhealthy_region="us-east-2",
        )
        self.assertEqual(result, 1)
        self.assertIn("15/16 checks passed", self.output.getvalue())
        self.assertEqual(records, {"partners": [], "resources": []})

    def test_create_with_unexpected_status_is_also_cleaned_up(self):
        result, records, deleted = self.exercise_backend(unexpected_create_status=True)
        self.assertEqual(result, 1)
        self.assertEqual(records, {"partners": [], "resources": []})
        self.assertEqual(len(deleted), 2)

    def test_http_failure_still_cleans_up_created_partners(self):
        with self.assertRaisesRegex(OSError, "HTTP unavailable"):
            self.exercise_backend(fail_listing=True)
        self.assertEqual(self.tables["partners"].delete_item.call_count, 1)

    def test_cleanup_failure_is_not_reported_as_success(self):
        with self.assertRaisesRegex(RuntimeError, "Test cleanup incomplete"):
            self.exercise_backend(cleanup_failure=True)
        self.assertEqual(self.tables["resources"].delete_item.call_count, 1)
        self.assertEqual(self.tables["partners"].delete_item.call_count, 1)


if __name__ == "__main__":
    unittest.main()
