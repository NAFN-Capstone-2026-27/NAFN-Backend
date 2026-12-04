"""GET /ornaments: allowlisted public data for the configured event."""

from common import json_response
from donation_config import configured_event
from donations import DonationStore


def handler(event, context):
    config = configured_event()
    payload = (
        DonationStore(config).public_view()
        if config
        else {"ornaments": [], "event": None}
    )
    response = json_response(200, payload)
    response["headers"]["Cache-Control"] = "no-store"
    return response
