"""Non-secret event settings shared by CDK, handlers, and the sync Lambda."""

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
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
    name: str
    start: datetime
    end: datetime
    goal: Decimal
    currency: str
    slot_count: int
    timezone: str
    consent_question: str = CONSENT_QUESTION
    display_name_question: str = DISPLAY_NAME_QUESTION

    @classmethod
    def from_dict(cls, values):
        zone_name = values.get("timezone", "America/Denver")
        zone = ZoneInfo(zone_name)

        def boundary(key):
            parsed = datetime.fromisoformat(values[key])
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=zone)
            return parsed.astimezone(UTC)

        event = cls(
            event_id=str(values["event_id"]).strip(),
            campaign_id=str(values["campaign_id"]).strip(),
            name=values["name"].strip(),
            start=boundary("start"),
            end=boundary("end"),
            goal=Decimal(str(values["goal"])),
            currency=values.get("currency", "USD").upper(),
            slot_count=int(values.get("slot_count", 40)),
            timezone=zone_name,
            consent_question=values.get("consent_question", CONSENT_QUESTION),
            display_name_question=values.get(
                "display_name_question", DISPLAY_NAME_QUESTION
            ),
        )
        if (
            not event.event_id
            or not event.campaign_id.isdigit()
            or not event.name
            or event.end <= event.start
            or not event.goal.is_finite()
            or event.goal <= 0
            or event.currency != "USD"
            or event.slot_count < 1
        ):
            raise ValueError("Invalid donation event configuration (MVP uses USD).")
        return event

    def public(self):
        return {
            "id": self.event_id,
            "name": self.name,
            "currency": self.currency,
            "goal": self.goal,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "timezone": self.timezone,
            "slotCount": self.slot_count,
        }


def configured_event():
    values = json.loads(os.environ.get("DONATION_EVENT", "{}"))
    return DonationEvent.from_dict(values) if values else None
