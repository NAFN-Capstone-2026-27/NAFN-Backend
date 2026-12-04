"""Runtime JSON secrets with a five-minute cache; values are never logged."""

import json
import time

import boto3
from botocore.config import Config

CACHE_SECONDS = 300
_cache = {}
_client = None


def load_json_secret(secret_id, required_fields):
    global _client
    cached = _cache.get(secret_id)
    if cached is not None and time.monotonic() < cached[0]:
        return cached[1]
    if _client is None:
        _client = boto3.client(
            "secretsmanager",
            config=Config(
                connect_timeout=3,
                read_timeout=5,
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
        )
    response = _client.get_secret_value(SecretId=secret_id)
    value = json.loads(response["SecretString"])
    if not isinstance(value, dict) or any(
        not isinstance(value.get(field), str) or not value[field].strip()
        for field in required_fields
    ):
        raise ValueError("Donorbox secret is missing required string fields.")
    _cache[secret_id] = (time.monotonic() + CACHE_SECONDS, value)
    return value
