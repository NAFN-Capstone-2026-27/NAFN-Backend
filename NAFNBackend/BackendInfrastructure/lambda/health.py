"""GET /health: report whether this region can serve strongly consistent reads.

Each region's API is meant to be checked by a Route 53 health check. The handler
does a strongly consistent read of a key that is never written, so it fails when
the region cannot read its DynamoDB table or, on a multi-region strongly
consistent table, cannot coordinate with the other regions.
"""

import os

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from common import json_response

# Route 53 fails a check that does not respond within about two seconds of
# connecting, so fail fast instead of retrying.
client = boto3.client(
    "dynamodb",
    config=Config(
        connect_timeout=1,
        read_timeout=1,
        retries={"mode": "standard", "max_attempts": 1},
    ),
)
TABLE_NAME = os.environ["PARTNERS_TABLE_NAME"]
# Partner IDs are UUIDs, so this key never matches a real partner.
PROBE_KEY = {"partnerId": {"S": "health-check"}}


def handler(event, context):
    region = os.environ.get("AWS_REGION")
    try:
        client.get_item(TableName=TABLE_NAME, Key=PROBE_KEY, ConsistentRead=True)
    except (BotoCoreError, ClientError) as error:
        print(f"Health check read failed: {error!r}")
        return json_response(503, {"status": "unavailable", "region": region})
    return json_response(200, {"status": "ok", "region": region})
