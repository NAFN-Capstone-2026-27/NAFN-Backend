"""Donation normalization, idempotent writes, and persistent ornament positions.

Each stored donation is one row in the donations table. A donation that counts
toward the event gets an ornamentId and, while capacity allows, a slot. The
slots table holds one reservation per taken position so no two donations can
share one. Both tables are partitioned by eventId, so event reads are queries.
MRSC tables have no transactions: conditional writes keep allocation safe, and
retries finish any incomplete assignment.
"""

import os
from decimal import Decimal, InvalidOperation
from uuid import uuid4

import boto3
from boto3.dynamodb.conditions import Attr, Key
from donation_config import timestamp

CENTS = Decimal(".01")
ANONYMOUS = "Anonymous supporter"
KEY_FIELDS = ("eventId", "donationId")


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
    donation_id = str(donation["id"])
    if not donation_id.isdigit():
        raise ValueError("Invalid Donorbox identifier.")
    questions = {
        q["question"]: q.get("answer") for q in donation.get("questions") or []
    }
    consented = questions.get(event.consent_question) in (True, "Yes", "yes")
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
        "amount": amount,
        "refunded": refunded,
        "currency": str(donation["currency"]).upper(),
        "status": str(donation["status"]).lower(),
        "donationDate": timestamp(donation["donation_date"]).isoformat(),
        "displayName": display.strip()[:80] if consented else ANONYMOUS,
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
        self.slots = db.Table(os.environ["ORNAMENT_SLOTS_TABLE_NAME"])

    def _items(self, table):
        paginator = table.meta.client.get_paginator("query")
        return [
            item
            for page in paginator.paginate(
                TableName=table.name,
                KeyConditionExpression=Key("eventId").eq(self.event.event_id),
                ConsistentRead=True,
            )
            for item in page.get("Items", [])
        ]

    def _key(self, donation_id):
        return {"eventId": self.event.event_id, "donationId": donation_id}

    @staticmethod
    def _conditional_check_failed(table):
        return table.meta.client.exceptions.ConditionalCheckFailedException

    def process(self, donation, version):
        item = normalize(donation, self.event, version)
        if item is None:
            return "ignored"
        row = self._write_payment(item)
        if row is None:
            return "ignored"
        if net_amount(row, self.event) > 0 and "slot" not in row:
            self.assign_ornament(row)
        return "processed"

    def _write_payment(self, item):
        """Store a newer payment state; return the stored row, or None if absent.

        An update, not a put, so the row's ornamentId and slot survive.
        """
        fields = {k: v for k, v in item.items() if k not in KEY_FIELDS}
        version = item["version"]
        if in_window(item, self.event):
            newer = Attr("version").not_exists() | Attr("version").lt(version)
        else:
            # Out-of-window updates only correct a stored payment, e.g. a date
            # change that must remove a previously eligible gift from the tree.
            newer = Attr("version").exists() & Attr("version").lt(version)
        try:
            return self.donations.update_item(
                Key=self._key(item["donationId"]),
                UpdateExpression="SET " + ", ".join(f"#{k} = :{k}" for k in fields),
                ExpressionAttributeNames={f"#{k}": k for k in fields},
                ExpressionAttributeValues={f":{k}": v for k, v in fields.items()},
                ConditionExpression=newer,
                ReturnValues="ALL_NEW",
            )["Attributes"]
        except self._conditional_check_failed(self.donations):
            # Duplicate/stale deliveries still repair partial processing.
            return self.donations.get_item(
                Key=self._key(item["donationId"]), ConsistentRead=True
            ).get("Item")

    def assign_ornament(self, row):
        """Give a counting donation its public ID and, if one is free, a slot.

        Overflow donations keep an ornamentId with no slot; a later delivery or
        import assigns one if capacity increases.
        """
        slot = self._claim_slot(row["donationId"])
        names = {"#ornamentId": "ornamentId"}
        values = {":ornamentId": str(uuid4())}
        update = "SET #ornamentId = if_not_exists(#ornamentId, :ornamentId)"
        if slot is not None:
            names["#slot"] = "slot"
            values[":slot"] = slot
            update += ", #slot = :slot"
        self.donations.update_item(
            Key=self._key(row["donationId"]),
            UpdateExpression=update,
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )

    def _claim_slot(self, donation_id):
        """Reuse the donation's earlier reservation, else take the lowest free slot."""
        claims = self._items(self.slots)
        owned = [int(c["slot"]) for c in claims if c["donationId"] == donation_id]
        occupied = {int(c["slot"]) for c in claims}
        candidates = owned or [
            slot for slot in range(self.event.slot_count) if slot not in occupied
        ]
        for slot in candidates:
            # Concurrent writers race here; losers move on to the next free slot.
            try:
                self.slots.put_item(
                    Item={
                        "eventId": self.event.event_id,
                        "slot": slot,
                        "donationId": donation_id,
                    },
                    ConditionExpression=Attr("slot").not_exists()
                    | Attr("donationId").eq(donation_id),
                )
                return slot
            except self._conditional_check_failed(self.slots):
                continue
        return None

    def public_view(self):
        total = Decimal(0)
        ornaments = []
        for row in self._items(self.donations):
            amount = net_amount(row, self.event)
            if amount <= 0:
                continue
            total += amount
            if "ornamentId" in row:
                # An admin sets nameHidden on a row to hide an unsuitable name.
                # Payment writes never touch it, so syncs cannot undo it.
                ornaments.append(
                    {
                        "ornamentId": row["ornamentId"],
                        "displayName": (
                            ANONYMOUS if row.get("nameHidden") else row["displayName"]
                        ),
                        "slot": row.get("slot"),
                    }
                )
        ornaments.sort(
            key=lambda o: (o["slot"] is None, o["slot"] or 0, o["ornamentId"])
        )
        return {"ornaments": ornaments, "event": {"totalRaised": total}}
