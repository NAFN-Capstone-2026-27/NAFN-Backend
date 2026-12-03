#!/usr/bin/env python3
"""Smoke-test the deployed partner/resource API, then delete this run's test records.

Each region's API is tested through its own hostname, then the shared hostname
is checked once.

Usage: python post_deployment_tests.py --env dev --profile default
This script writes to AWS. Only explicitly allowed environments may be tested.
"""

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from uuid import UUID, uuid4

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import BotoCoreError, ClientError

CDK_JSON = Path(__file__).parent / "cdk.json"
WRITABLE_ENVIRONMENTS = {"dev", "staging"}
# List endpoints use eventually consistent reads, so a record created moments
# ago can briefly be missing. Poll for it before failing the check.
LIST_ATTEMPTS = 5
LIST_RETRY_SECONDS = 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", required=True)
    parser.add_argument("--profile", help="AWS profile; otherwise use the SDK default")
    args = parser.parse_args()
    try:
        environments = json.loads(CDK_JSON.read_text())["context"]["environments"]
        if args.env not in environments:
            raise ValueError(f"Unknown environment: {args.env}")
        config = environments[args.env]
        session = boto3.Session(
            profile_name=args.profile, region_name=config["primary_region"]
        )
        check_target_is_writable(args.env, environments, session)
        return run_checks(session, config)
    except (ValueError, RuntimeError, BotoCoreError, ClientError, OSError) as error:
        print(f"Smoke test failed: {error}", file=sys.stderr)
        return 1


def run_checks(session, config):
    project = config["project_name"]
    regions = [config["primary_region"], *config.get("secondary_regions", [])]
    tables = stack_outputs(session, f"{project}-Data", config["primary_region"])
    if not {"PartnersTableName", "ResourcesTableName"}.issubset(tables):
        raise ValueError(
            "Deploy the data and API stacks first: required table/API outputs are missing."
        )
    expected_url = f"https://api.{config['domain_name']}"
    regional_urls = {}
    # Check every region's outputs before sending any request.
    for region in regions:
        outputs = stack_outputs(session, f"{project}-Api-{region}", region)
        if not {"ApiUrl", "RegionalApiUrl"}.issubset(outputs):
            raise ValueError(
                "Deploy the data and API stacks first: required table/API outputs are missing."
            )
        if outputs["ApiUrl"].removesuffix("/") != expected_url:
            raise ValueError(
                f"ApiUrl must match the environment's API URL: {expected_url}"
            )
        expected_regional_url = f"https://api-{region}.{config['domain_name']}"
        if outputs["RegionalApiUrl"].removesuffix("/") != expected_regional_url:
            raise ValueError(
                f"RegionalApiUrl must match the region's API URL: {expected_regional_url}"
            )
        regional_urls[region] = expected_regional_url

    # MRSC tables are strongly consistent everywhere, so the primary region's
    # tables can clean up records created through any region.
    db = session.resource("dynamodb")
    partners_table = db.Table(tables["PartnersTableName"])
    resources_table = db.Table(tables["ResourcesTableName"])
    created = []
    results = []
    try:
        for region, base_url in regional_urls.items():
            print(f"\n{region} ({base_url})")
            results += check_region(
                region, base_url, partners_table, resources_table, created
            )
        print(f"\n{expected_url}")
        status, body = request("GET", f"{expected_url}/health")
        results.append(
            check(
                "Shared hostname reaches a healthy region",
                status == 200
                and body.get("status") == "ok"
                and body.get("region") in regions,
                status,
                body,
            )
        )
    finally:
        # Reverse creation order removes linked resources before partners.
        cleanup_errors = []
        for table, key, identifier, name in reversed(created):
            try:
                delete_test_record(table, key, identifier, name)
            except (BotoCoreError, ClientError, RuntimeError) as error:
                cleanup_errors.append(f"{key}={identifier}: {error}")
        if cleanup_errors:
            raise RuntimeError("Test cleanup incomplete: " + "; ".join(cleanup_errors))

    passed = sum(results)
    print(f"\n{passed}/{len(results)} checks passed")
    return 0 if passed == len(results) else 1


def check_region(region, base_url, partners_table, resources_table, created):
    """Check one region's API through its regional hostname.

    Records it creates are appended to `created` for the caller to clean up.
    """
    partners_url = f"{base_url}/partners"
    resources_url = f"{base_url}/resources"
    prefix = f"Post-Deployment Test {uuid4()}"
    partner = {
        "name": f"{prefix} Organization",
        "address": "1 Test St, Denver CO 80202",
        "email": "post-deployment-test@example.com",
        "phone": "(303) 555-0100",
        "focusAreas": ["Domestic Violence", "Climate Emergency"],
    }
    resource = {
        "name": f"{prefix} Location",
        "category": "Temporary Foster Services",
        "address": "1 Test St, Denver CO 80202",
        "lat": 39.7392,
        "lng": -104.9903,
    }

    def post(url, payload, table, key):
        status, body = request("POST", url, payload)
        identifier = body.get(key)
        if is_uuid(identifier) and body.get("name") == payload["name"]:
            created.append((table, key, identifier, payload["name"]))
            return status, body, identifier
        return status, body, None

    status, body = request("GET", f"{base_url}/health")
    results = [
        check(
            f"Health check in {region}",
            status == 200 and body == {"status": "ok", "region": region},
            status,
            body,
        )
    ]

    status, body, partner_id = post(partners_url, partner, partners_table, "partnerId")
    partner_created = check(
        "Create partner",
        status == 201 and partner_id is not None and bool(body.get("createdAt")),
        status,
        body,
    )
    results.append(partner_created)
    if not partner_created:
        return results

    status, body, found = list_until_found(
        partners_url,
        "partners",
        lambda item: item.get("partnerId") == partner_id,
    )
    results.append(check("List the new partner", found, status, body))

    status, body, resource_id = post(
        resources_url,
        {**resource, "partnerId": partner_id},
        resources_table,
        "resourceId",
    )
    results.append(
        check(
            "Create a resource linked to the new partner",
            status == 201
            and resource_id is not None
            and bool(body.get("createdAt"))
            and body.get("partnerId") == partner_id,
            status,
            body,
        )
    )

    status, body, found = list_until_found(
        resources_url,
        "resources",
        lambda item: (
            resource_id is not None
            and item.get("resourceId") == resource_id
            and item.get("lat") == resource["lat"]
            and item.get("lng") == resource["lng"]
        ),
    )
    results.append(
        check("List the new resource with its coordinates", found, status, body)
    )
    return results


def list_until_found(url, field, matches):
    """GET a listing until an item matches; return the last response and result."""
    for attempt in range(LIST_ATTEMPTS):
        if attempt:
            time.sleep(LIST_RETRY_SECONDS)
        status, body = request("GET", url)
        found = status == 200 and any(
            matches(item) for item in body.get(field, []) if isinstance(item, dict)
        )
        if found:
            break
    return status, body, found


def is_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        UUID(value)
        return True
    except ValueError:
        return False


def check_target_is_writable(env_name, environments, session):
    if env_name not in WRITABLE_ENVIRONMENTS:
        raise ValueError(
            f"Refusing to write to '{env_name}'; allowed: {sorted(WRITABLE_ENVIRONMENTS)}."
        )
    config = environments[env_name]
    account = session.client("sts").get_caller_identity()["Account"]
    if account != config["account"]:
        raise ValueError(
            f"Credentials are for account {account}, not {config['account']} ({env_name})."
        )
    for other_name, other in environments.items():
        if other_name in WRITABLE_ENVIRONMENTS:
            continue
        if all(
            other.get(key) == config[key]
            for key in ("account", "primary_region", "project_name")
        ):
            raise ValueError(
                f"'{env_name}' shares a stack with disallowed environment '{other_name}'."
            )
        if other["domain_name"].lower() == config["domain_name"].lower():
            raise ValueError(
                f"'{env_name}' shares an API domain with disallowed environment '{other_name}'."
            )


def delete_test_record(table, key, identifier, name):
    if (
        key not in {"partnerId", "resourceId"}
        or not is_uuid(identifier)
        or not name.startswith("Post-Deployment Test ")
    ):
        raise ValueError("Refusing to delete a record without a valid test identity.")
    try:
        table.delete_item(
            Key={key: identifier}, ConditionExpression=Attr("name").eq(name)
        )
        print(f"Cleaned up {key}={identifier}")
    except table.meta.client.exceptions.ConditionalCheckFailedException as error:
        raise RuntimeError(
            f"Cleanup skipped: {key}={identifier} is missing or its name changed."
        ) from error


def stack_outputs(session, stack_name, region):
    cloudformation = session.client("cloudformation", region_name=region)
    stack = cloudformation.describe_stacks(StackName=stack_name)["Stacks"][0]
    return {
        output["OutputKey"]: output["OutputValue"]
        for output in stack.get("Outputs", [])
    }


def request(method, url, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    try:
        parsed = json.loads(raw or b"{}")
        return status, parsed if isinstance(parsed, dict) else {"unexpected": parsed}
    except json.JSONDecodeError:
        return status, {"raw": raw.decode(errors="replace")}


def check(name, ok, status, body):
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
    if not ok:
        print(f"      status={status}, body={json.dumps(body)[:500]}")
    return bool(ok)


if __name__ == "__main__":
    sys.exit(main())
