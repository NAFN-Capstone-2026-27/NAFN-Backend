"""Initial import and hourly reconciliation share a full campaign pass."""

import base64
import json
import os
from datetime import UTC, datetime
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from donation_config import configured_event
from donations import DonationStore
from donorbox_secrets import load_json_secret

PAGE_SIZE = 100


def fetch_page(campaign_id, page, credentials):
    authorization = base64.b64encode(
        f"{credentials['email']}:{credentials['apiKey']}".encode()
    ).decode()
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
            "Authorization": f"Basic {authorization}",
            "Accept": "application/json",
            "User-Agent": "NAFN-DonationSync/1.0",
        },
    )
    observed = datetime.now(UTC).isoformat(timespec="microseconds")
    with urlopen(request, timeout=20) as response:
        records = json.load(response)
    if not isinstance(records, list):
        raise ValueError("Unexpected Donorbox donation response.")
    return records, f"{observed}#{0:020d}"


def handler(event, context):
    config = configured_event()
    secret_id = os.environ.get("DONORBOX_API_SECRET_ID")
    if config is None or not secret_id:
        raise ValueError("Donation sync is not configured.")
    credentials = load_json_secret(secret_id, ("email", "apiKey"))
    store = DonationStore(config)
    processed = 0
    ignored = 0
    page = 1
    while True:
        records, version = fetch_page(config.campaign_id, page, credentials)
        for record in records:
            status = store.process(record, version)
            if status == "processed":
                processed += 1
            else:
                ignored += 1
        if len(records) < PAGE_SIZE:
            return {
                "status": "complete",
                "pages": page,
                "processed": processed,
                "ignored": ignored,
            }
        page += 1
