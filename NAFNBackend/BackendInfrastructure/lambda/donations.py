"""Donation normalization, idempotent writes, and persistent ornament positions.

Both tables are partitioned by eventId, so event reads need no scan or GSI.
Ornaments also hold SLOT# reservations. Conditional writes make allocation safe
without cross-table transactions; retries finish incomplete assignments.
"""

import os
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import boto3
from boto3.dynamodb.conditions import Attr, Key
from donation_config import timestamp


def money(value):
    try:
        amount = Decimal(str(value))
        if (
            not amount.is_finite()
            or amount < 0
            or amount != amount.quantize(Decimal(".01"))
        ):
            raise ValueError("Invalid donation amount.")
        return amount
    except InvalidOperation as error:
        raise ValueError("Invalid donation amount.") from error


def normalize(donation, event, version):
    """Allowlist storage fields; never persist the complete Donorbox payload."""
    if str(donation["campaign"]["id"]) != event.campaign_id:
        return None
    date = timestamp(donation["donation_date"])
    # Keep out-of-window updates as ineligible records too: a correction must
    # be able to remove a previously eligible donation from the public view.
    donor_id = str(donation["donor"]["id"])
    donation_id = str(donation["id"])
    if not donor_id.isdigit() or not donation_id.isdigit():
        raise ValueError("Invalid Donorbox identifier.")
    questions = {q["question"]: q.get("answer") for q in donation.get("questions", [])}
    permission = questions.get(event.consent_question) in (True, "Yes", "yes")
    anonymous = donation.get("anonymous_donation") is not False or not permission
    display = questions.get(event.display_name_question)
    if not isinstance(display, str) or not display.strip():
        display = donation["donor"].get("first_name", "Supporter")
    if not isinstance(display, str):
        display = "Supporter"
    amount = money(donation["amount"])
    refunded = money(donation.get("amount_refunded", "0"))
    if refunded > amount:
        raise ValueError("Refund exceeds donation amount.")
    return {
        "eventId": event.event_id,
        "donationId": donation_id,
        "donorId": donor_id,
        "campaignId": event.campaign_id,
        "amount": amount,
        "refunded": refunded,
        "currency": str(donation["currency"]).upper(),
        "status": str(donation["status"]).lower(),
        "donationDate": date.isoformat(),
        "inWindow": event.start <= date < event.end,
        "anonymous": anonymous,
        "displayName": "Anonymous supporter" if anonymous else display.strip()[:80],
        "version": version,
    }


def net_amount(donation, event):
    if (
        event.start <= timestamp(donation["donationDate"]) < event.end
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

    def process(self, donation, version):
        item = normalize(donation, self.event, version)
        if item is None:
            return "ignored"
        if not item["inWindow"] and not self.donations.get_item(
            Key={"eventId": item["eventId"], "donationId": item["donationId"]},
            ConsistentRead=True,
        ).get("Item"):
            return "ignored"
        try:
            self.donations.put_item(
                Item=item,
                ConditionExpression=Attr("version").not_exists()
                | Attr("version").lt(version),
            )
        except self.donations.meta.client.exceptions.ConditionalCheckFailedException:
            # Even a duplicate/stale delivery must repair partial processing.
            item = self.donations.get_item(
                Key={"eventId": item["eventId"], "donationId": item["donationId"]},
                ConsistentRead=True,
            )["Item"]
        if net_amount(item, self.event) > 0:
            self.ensure_ornament(item["donorId"])
        return "processed"

    def ensure_ornament(self, donor_id):
        key = {"eventId": self.event.event_id, "ornamentKey": f"DONOR#{donor_id}"}
        ornament = {**key, "ornamentId": str(uuid4()), "donorId": donor_id}
        try:
            self.ornaments.put_item(
                Item=ornament, ConditionExpression=Attr("ornamentKey").not_exists()
            )
        except self.ornaments.meta.client.exceptions.ConditionalCheckFailedException:
            ornament = self.ornaments.get_item(Key=key, ConsistentRead=True)["Item"]
        if ornament.get("slot") is not None:
            return ornament
        claims = self._items(self.ornaments, prefix="SLOT#")
        owned = next(
            (int(c["slot"]) for c in claims if c["owner"] == ornament["ornamentId"]),
            None,
        )
        occupied = {int(c["slot"]) for c in claims}
        candidates = (
            [owned]
            if owned is not None
            else [slot for slot in range(self.event.slot_count) if slot not in occupied]
        )
        slot = None
        for candidate in candidates:
            claim = {
                "eventId": self.event.event_id,
                "ornamentKey": f"SLOT#{candidate:04d}",
                "slot": candidate,
                "owner": ornament["ornamentId"],
            }
            try:
                self.ornaments.put_item(
                    Item=claim,
                    ConditionExpression=Attr("ornamentKey").not_exists()
                    | Attr("owner").eq(ornament["ornamentId"]),
                )
                slot = candidate
                break
            except (
                self.ornaments.meta.client.exceptions.ConditionalCheckFailedException
            ):
                continue
        # Overflow supporters retain their ornament identity in the public
        # response. A later delivery/import can assign a slot if capacity increases.
        if slot is not None:
            self.ornaments.update_item(
                Key=key,
                UpdateExpression="SET #slot = :slot",
                ExpressionAttributeNames={"#slot": "slot"},
                ExpressionAttributeValues={":slot": slot},
            )
            ornament["slot"] = slot
        return ornament

    def public_view(self):
        donations = self._items(self.donations)
        ornaments = self._items(self.ornaments, prefix="DONOR#")
        grouped = defaultdict(list)
        total = Decimal(0)
        for donation in donations:
            amount = net_amount(donation, self.event)
            if amount > 0:
                grouped[donation["donorId"]].append(donation)
                total += amount
        public = []
        for ornament in ornaments:
            gifts = grouped.get(ornament["donorId"], [])
            if not gifts:
                continue
            # Any anonymous qualifying gift keeps this donor anonymous. A newer
            # named gift cannot accidentally publish an earlier private donor.
            anonymous = any(gift["anonymous"] for gift in gifts)
            latest = max(
                gifts, key=lambda gift: (gift["donationDate"], gift["donationId"])
            )
            public.append(
                {
                    "ornamentId": ornament["ornamentId"],
                    "displayName": "Anonymous supporter"
                    if anonymous
                    else latest["displayName"],
                    "slot": ornament.get("slot"),
                }
            )
        public.sort(
            key=lambda item: (
                item["slot"] is None,
                item["slot"] or 0,
                item["ornamentId"],
            )
        )
        return {
            "ornaments": public,
            "event": {
                **self.event.public(),
                "totalRaised": total,
                "donorCount": len(grouped),
            },
            "updatedAt": datetime.now(UTC).isoformat(),
        }
