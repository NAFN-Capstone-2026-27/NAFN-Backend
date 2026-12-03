#!/usr/bin/env python3
"""Copy partner, resource and EIN reservation data into the NAFN-Data tables.

Usage: python -m scripts.migrate_tables --env dev [--profile default] [--dry-run]

Run it from the repository root. See docs/rollouts/002-split-data-and-api-stacks.md.

The old NAFN-Backend stack kept its tables when it was deleted. This copies every
item from those tables into the same-shaped tables in the data stack, then checks
that both sides hold identical items. Run it while the API is down, after
deploying the data stack and before deploying the API stack, so no writes are
missed. Rerunning is safe: identical items are skipped, and an item that differs
stops the copy instead of being overwritten.

--dry-run only reports the tables it found and their item counts. Run it before
deleting the old stack: it also checks that the tables it would copy from are the
ones that stack reports.
"""

import argparse
import json
import sys
from pathlib import Path

import boto3
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import BotoCoreError, ClientError

from NAFNBackend.BackendInfrastructure.data_stack import (
    PARTNER_EIN_RESERVATIONS_TABLE_NAME,
    PARTNERS_TABLE_NAME,
    RESOURCES_TABLE_NAME,
)

CDK_JSON = Path(__file__).resolve().parents[1] / "cdk.json"
# (new table name, partition key, old construct ID, old stack output)
TABLES = (
    (PARTNERS_TABLE_NAME, "partnerId", "NafnPartnersTable", "PartnersTableName"),
    (RESOURCES_TABLE_NAME, "resourceId", "NafnResourcesTable", "ResourcesTableName"),
    (
        PARTNER_EIN_RESERVATIONS_TABLE_NAME,
        "ein",
        "NafnPartnerEinReservationsTable",
        "PartnerEinReservationsTableName",
    ),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env", required=True)
    parser.add_argument("--profile", help="AWS profile; otherwise use the SDK default")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        environments = json.loads(CDK_JSON.read_text())["context"]["environments"]
        if args.env not in environments:
            raise ValueError(f"Unknown environment: {args.env}")
        config = environments[args.env]
        session = boto3.Session(
            profile_name=args.profile, region_name=config["primary_region"]
        )
        account = session.client("sts").get_caller_identity()["Account"]
        if account != config["account"]:
            raise ValueError(
                f"Credentials are for account {account}, not {config['account']}."
            )
        return migrate(session, config["project_name"], dry_run=args.dry_run)
    except (ValueError, RuntimeError, BotoCoreError, ClientError, OSError) as error:
        print(f"Migration failed: {error}", file=sys.stderr)
        return 1


def migrate(session, project_name, *, dry_run):
    db = session.resource("dynamodb")
    old_stack = f"{project_name}-Backend"
    sources = find_source_tables(db.meta.client, old_stack)
    if dry_run:
        check_against_stack_outputs(session, old_stack, sources)

    for new_name, key, _, _ in TABLES:
        source = db.Table(sources[new_name])
        destination = db.Table(new_name)
        print(f"{source.name} -> {destination.name}")
        if dry_run:
            print(f"  {len(scan(source))} items to copy")
            continue
        copied, skipped = copy_items(source, destination, key)
        verify(source, destination, key)
        print(f"  copied {copied}, already present {skipped}, verified")
    return 0


def find_source_tables(client, old_stack):
    """Find the old tables by the names CloudFormation generated for them."""
    names = [
        name
        for page in client.get_paginator("list_tables").paginate()
        for name in page["TableNames"]
    ]
    sources = {}
    for new_name, _, construct_id, _ in TABLES:
        matches = [
            name for name in names if name.startswith(f"{old_stack}-{construct_id}")
        ]
        if len(matches) != 1:
            raise RuntimeError(
                f"Expected one table named {old_stack}-{construct_id}*, found {matches}."
            )
        sources[new_name] = matches[0]
    return sources


def check_against_stack_outputs(session, old_stack, sources):
    cloudformation = session.client("cloudformation")
    try:
        stack = cloudformation.describe_stacks(StackName=old_stack)["Stacks"][0]
    except ClientError as error:
        if "does not exist" not in str(error):
            raise
        print(f"{old_stack} no longer exists; using the tables found by name.")
        return
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    for new_name, _, _, output in TABLES:
        if outputs.get(output) != sources[new_name]:
            raise RuntimeError(
                f"{old_stack} reports {output}={outputs.get(output)}, "
                f"but the table found by name is {sources[new_name]}."
            )
    print(f"Source tables match the {old_stack} outputs.")


def scan(table):
    items = []
    kwargs = {"ConsistentRead": True}
    while True:
        page = table.scan(**kwargs)
        items.extend(page.get("Items", []))
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def copy_items(source, destination, key):
    copied = skipped = 0
    conflicts = []
    for item in scan(source):
        try:
            destination.put_item(Item=item, ConditionExpression=Attr(key).not_exists())
            copied += 1
        except destination.meta.client.exceptions.ConditionalCheckFailedException:
            existing = destination.get_item(
                Key={key: item[key]}, ConsistentRead=True
            ).get("Item")
            if existing != item:
                conflicts.append(item[key])
            else:
                skipped += 1
    if conflicts:
        raise RuntimeError(
            f"{destination.name} already has different items for {key}: {conflicts}"
        )
    return copied, skipped


def verify(source, destination, key):
    expected = {item[key]: item for item in scan(source)}
    actual = {item[key]: item for item in scan(destination)}
    missing = sorted(expected.keys() - actual.keys())
    extra = sorted(actual.keys() - expected.keys())
    different = sorted(
        k for k in expected.keys() & actual.keys() if expected[k] != actual[k]
    )
    if missing or extra or different:
        raise RuntimeError(
            f"{destination.name} does not match {source.name}: "
            f"missing {missing}, extra {extra}, different {different}"
        )


if __name__ == "__main__":
    sys.exit(main())
