"""Initial import and hourly reconciliation share a full campaign pass."""

import base64
import json
import logging
import os
from datetime import UTC, datetime
from itertools import count
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from donation_config import configured_event
from donations import DonationStore, make_version
from donorbox_secrets import load_json_secret

PAGE_SIZE = 100
logger = logging.getLogger(__name__)


def fetch_page(campaign_id, page, authorization):
    query = urlencode(
        {
            "campaign_id": campaign_id,
            "page": page,
            "per_page": PAGE_SIZE,
            "order": "asc",
        }
    )
    # Fetch the whole campaign so refunds and date corrections on known gifts
    # can be repaired. DonationStore applies the configured event window.
    request = Request(
        f"https://donorbox.org/api/v1/donations?{query}",
        headers={
            "Authorization": authorization,
            "Accept": "application/json",
            "User-Agent": "NAFN-DonationSync/1.0",
        },
    )
    # The request start time versions this page as a snapshot.
    version = make_version(datetime.now(UTC))
    with urlopen(request, timeout=20) as response:
        records = json.load(response)
    if not isinstance(records, list):
        raise ValueError("Unexpected Donorbox donation response.")
    return records, version


def handler(event, context):
    config = configured_event()
    secret_id = os.environ.get("DONORBOX_API_SECRET_ID")
    if config is None or not secret_id:
        raise ValueError("Donation sync is not configured.")
    credentials = load_json_secret(secret_id, ("email", "apiKey"))
    token = base64.b64encode(
        f"{credentials['email']}:{credentials['apiKey']}".encode()
    ).decode()
    store = DonationStore(config)
    counts = {"processed": 0, "ignored": 0, "failed": 0}
    for page in count(1):
        records, version = fetch_page(config.campaign_id, page, f"Basic {token}")
        for record in records:
            try:
                counts[store.process(record, version)] += 1
            except (ValueError, TypeError, KeyError, AttributeError):
                # A malformed record must not block reconciliation of every
                # other donation. AWS errors still propagate for a retry.
                counts["failed"] += 1
                record_id = record.get("id") if isinstance(record, dict) else None
                logger.exception("Skipped invalid Donorbox donation %s", record_id)
        if len(records) < PAGE_SIZE:
            return {"status": "complete", "pages": page, **counts}
