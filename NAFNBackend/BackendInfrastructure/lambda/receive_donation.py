"""POST /donations: authenticated Donorbox v2 notifications only."""

import base64
import binascii
import hashlib
import hmac
import json
import os
import time

from common import json_response
from donation_config import configured_event, timestamp
from donations import DonationStore
from donorbox_secrets import load_json_secret


def verify_signature(body, header, secret, now=None):
    try:
        sent_at, signature = header.split(",")
        if abs((time.time() if now is None else now) - int(sent_at)) > 60:
            return False
        expected = hmac.new(
            secret.encode(), sent_at.encode() + b"." + body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, signature)
    except (ValueError, AttributeError, TypeError):
        return False


def handler(event, context):
    config = configured_event()
    secret_id = os.environ.get("DONORBOX_SIGNATURE_SECRET_ID")
    if config is None or not secret_id:
        return json_response(503, {"error": "Donation integration is not configured."})
    secret = load_json_secret(secret_id, ("signatureSecret",))["signatureSecret"]
    try:
        raw = event.get("body", "")
        body = (
            base64.b64decode(raw, validate=True)
            if event.get("isBase64Encoded")
            else raw.encode()
        )
    except (ValueError, binascii.Error, AttributeError):
        return json_response(400, {"error": "Invalid request body."})
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    if not verify_signature(body, headers.get("donorbox-signature"), secret):
        return json_response(401, {"error": "Invalid Donorbox signature."})
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("Use Donorbox webhook version v2.")
        if payload.get("event_name") not in ("donation.created", "donation.updated"):
            return json_response(200, {"status": "ignored"})
        event_id = int(payload["event_id"])
        if event_id < 0 or event_id >= 10**20:
            raise ValueError("Invalid event ID.")
        version = f"{timestamp(payload['created_at']).isoformat(timespec='microseconds')}#{event_id:020d}"
        # Processing validates before writing; AWS failures propagate for retry.
        status = DonationStore(config).process(payload["donation"], version)
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeDecodeError):
        return json_response(400, {"error": "Invalid Donorbox v2 donation event."})
    return json_response(200, {"status": status})
