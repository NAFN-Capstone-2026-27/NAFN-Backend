"""Non-secret event settings shared by CDK, handlers, and the sync Lambda."""

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

CONSENT_QUESTION = "May we display your name on our Christmas tree?"
DISPLAY_NAME_QUESTION = "Name to display on your ornament"


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Timestamps must include a timezone.")
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class DonationEvent:
    event_id: str
    campaign_id: str
    start: datetime
    end: datetime
    currency: str
    slot_count: int
    consent_question: str = CONSENT_QUESTION
    display_name_question: str = DISPLAY_NAME_QUESTION

    @classmethod
    def from_dict(cls, values):
        # Boundaries without an offset are local times in the event's zone.
        zone = ZoneInfo(values.get("timezone", "America/Denver"))

        def boundary(key):
            parsed = datetime.fromisoformat(values[key])
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=zone)
            return parsed.astimezone(UTC)

        event = cls(
            event_id=str(values["event_id"]).strip(),
            campaign_id=str(values["campaign_id"]).strip(),
            start=boundary("start"),
            end=boundary("end"),
            currency=values.get("currency", "USD").upper(),
            slot_count=int(values.get("slot_count", 40)),
            consent_question=values.get("consent_question", CONSENT_QUESTION),
            display_name_question=values.get(
                "display_name_question", DISPLAY_NAME_QUESTION
            ),
        )
        if (
            not event.event_id
            or not event.campaign_id.isdigit()
            or event.end <= event.start
            or event.currency != "USD"
            or event.slot_count < 1
        ):
            raise ValueError("Invalid donation event configuration (MVP uses USD).")
        return event


def configured_event():
    values = json.loads(os.environ.get("DONATION_EVENT", "{}"))
    return DonationEvent.from_dict(values) if values else None
