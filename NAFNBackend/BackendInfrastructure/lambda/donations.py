"""Donation normalization, idempotent writes, and persistent ornament positions.

Both tables are partitioned by eventId, so event reads need no scan or GSI.
Ornaments also hold SLOT# reservations. Conditional writes make allocation safe
without cross-table transactions; retries finish incomplete assignments.
"""

import os
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import boto3
from boto3.dynamodb.conditions import Attr, Key
from donation_config import timestamp

CENTS = Decimal(".01")


def money(value):
    try:
        amount = Decimal(str(value))
        valid = amount.is_finite() and amount >= 0 and amount == amount.quantize(CENTS)
    except InvalidOperation as error:
        raise ValueError("Invalid donation amount.") from error
    if not valid:
        raise ValueError("Invalid donation amount.")
    return amount


def make_version(moment, sequence=0):
    """Order writes by UTC time, then by Donorbox's numeric event ID."""
    return f"{moment.isoformat(timespec='microseconds')}#{sequence:020d}"


def normalize(donation, event, version):
    """Allowlist storage fields; never persist the complete Donorbox payload."""
    if str(donation["campaign"]["id"]) != event.campaign_id:
        return None
    donor_id = str(donation["donor"]["id"])
    donation_id = str(donation["id"])
    if not donor_id.isdigit() or not donation_id.isdigit():
        raise ValueError("Invalid Donorbox identifier.")
    questions = {
        q["question"]: q.get("answer") for q in donation.get("questions") or []
    }
    anonymous = questions.get(event.consent_question) not in (True, "Yes", "yes")
    display = questions.get(event.display_name_question)
    if not isinstance(display, str) or not display.strip():
        display = donation["donor"].get("first_name") or "Supporter"
    amount = money(donation["amount"])
    refunded = money(donation.get("amount_refunded", "0"))
    if refunded > amount:
        raise ValueError("Refund exceeds donation amount.")
    return {
        "eventId": event.event_id,
        "donationId": donation_id,
        "donorId": donor_id,
        "amount": amount,
        "refunded": refunded,
        "currency": str(donation["currency"]).upper(),
        "status": str(donation["status"]).lower(),
        "donationDate": timestamp(donation["donation_date"]).isoformat(),
        "anonymous": anonymous,
        "displayName": "Anonymous supporter" if anonymous else display.strip()[:80],
        "version": version,
    }


def in_window(donation, event):
    return event.start <= timestamp(donation["donationDate"]) < event.end


def net_amount(donation, event):
    if (
        in_window(donation, event)
        and donation["currency"] == event.currency
        and donation["status"] == "paid"
    ):
        return donation["amount"] - donation["refunded"]
    return Decimal(0)


class DonationStore:
    def __init__(self, event):
        self.event = event
        db = boto3.resource("dynamodb")
        self.donations = db.Table(os.environ["DONATIONS_TABLE_NAME"])
        self.ornaments = db.Table(os.environ["ORNAMENTS_TABLE_NAME"])

    def _items(self, table, *, prefix=None):
        condition = Key("eventId").eq(self.event.event_id)
        if prefix:
            condition &= Key("ornamentKey").begins_with(prefix)
        paginator = table.meta.client.get_paginator("query")
        return [
            item
            for page in paginator.paginate(
                TableName=table.name,
                KeyConditionExpression=condition,
                ConsistentRead=True,
            )
            for item in page.get("Items", [])
        ]

    def _get(self, table, **key):
        return table.get_item(
            Key={"eventId": self.event.event_id, **key}, ConsistentRead=True
        ).get("Item")

    @staticmethod
    def _put_if(table, item, condition):
        """Write item if condition holds; return whether it was written."""
        try:
            table.put_item(Item=item, ConditionExpression=condition)
            return True
        except table.meta.client.exceptions.ConditionalCheckFailedException:
            return False

    def process(self, donation, version):
        item = normalize(donation, self.event, version)
        if item is None:
            return "ignored"
        if in_window(item, self.event):
            newer = Attr("version").not_exists() | Attr("version").lt(version)
        else:
            # Out-of-window updates only correct a stored payment, e.g. a date
            # change that must remove a previously eligible gift from the tree.
            newer = Attr("donationId").exists() & Attr("version").lt(version)
        if not self._put_if(self.donations, item, newer):
            # Even a duplicate/stale delivery must repair partial processing.
            item = self._get(self.donations, donationId=item["donationId"])
            if item is None:
                return "ignored"
        if net_amount(item, self.event) > 0:
            self.ensure_ornament(item["donationId"])
        return "processed"

    def ensure_ornament(self, donation_id):
        key = f"DONATION#{donation_id}"
        ornament = {
            "eventId": self.event.event_id,
            "ornamentKey": key,
            "ornamentId": str(uuid4()),
            "donationId": donation_id,
        }
        if not self._put_if(self.ornaments, ornament, Attr("ornamentKey").not_exists()):
            ornament = self._get(self.ornaments, ornamentKey=key)
        if ornament.get("slot") is not None:
            return
        slot = self._claim_slot(ornament["ornamentId"])
        # Overflow donations keep their ornament identity without a position.
        # A later delivery/import can assign a slot if capacity increases.
        if slot is not None:
            self.ornaments.update_item(
                Key={"eventId": self.event.event_id, "ornamentKey": key},
                UpdateExpression="SET #slot = :slot",
                ExpressionAttributeNames={"#slot": "slot"},
                ExpressionAttributeValues={":slot": slot},
            )

    def _claim_slot(self, owner):
        """Reclaim the owner's earlier reservation, else take the lowest free slot."""
        claims = self._items(self.ornaments, prefix="SLOT#")
        owned = [int(c["slot"]) for c in claims if c["owner"] == owner]
        occupied = {int(c["slot"]) for c in claims}
        candidates = owned or [
            slot for slot in range(self.event.slot_count) if slot not in occupied
        ]
        for slot in candidates:
            claim = {
                "eventId": self.event.event_id,
                "ornamentKey": f"SLOT#{slot:04d}",
                "slot": slot,
                "owner": owner,
            }
            # Concurrent writers race here; losers move on to the next free slot.
            if self._put_if(
                self.ornaments,
                claim,
                Attr("ornamentKey").not_exists() | Attr("owner").eq(owner),
            ):
                return slot
        return None

    def public_view(self):
        eligible = {}
        total = Decimal(0)
        for donation in self._items(self.donations):
            amount = net_amount(donation, self.event)
            if amount > 0:
                eligible[donation["donationId"]] = donation
                total += amount
        public = [
            {
                "ornamentId": ornament["ornamentId"],
                "displayName": eligible[ornament["donationId"]]["displayName"],
                "slot": ornament.get("slot"),
            }
            for ornament in self._items(self.ornaments, prefix="DONATION#")
            if ornament["donationId"] in eligible
        ]
        public.sort(key=lambda o: (o["slot"] is None, o["slot"] or 0, o["ornamentId"]))
        return {
            "ornaments": public,
            "event": {
                **self.event.public(),
                "totalRaised": total,
                "donorCount": len({gift["donorId"] for gift in eligible.values()}),
            },
            "updatedAt": datetime.now(UTC).isoformat(),
        }
