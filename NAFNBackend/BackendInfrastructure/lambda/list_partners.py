"""GET /partners: list UUID-keyed organizations, including partners without EINs."""

import os

import boto3
from common import json_response

table = boto3.resource("dynamodb").Table(os.environ["PARTNERS_TABLE_NAME"])


def handler(event, context):
    partners = []
    # Eventually consistent reads cost half as much and, on a multi-region table,
    # are served by the local replica without cross-region coordination. A record
    # written moments ago may briefly be missing from the list. Handlers that
    # check uniqueness or links before writing still use strong reads.
    paginator = table.meta.client.get_paginator("scan")
    for page in paginator.paginate(TableName=table.name, ConsistentRead=False):
        partners.extend(page.get("Items", []))
    return json_response(200, {"partners": partners})
