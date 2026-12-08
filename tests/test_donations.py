"""Exercise donation behavior against an in-memory DynamoDB implementation."""

import base64
import hashlib
import hmac
import importlib
import json
import os
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import boto3
from moto import mock_aws

LAMBDA_DIR = (
    Path(__file__).resolve().parents[1] / "NAFNBackend/BackendInfrastructure/lambda"
)
with patch.object(sys, "path", [str(LAMBDA_DIR), *sys.path]):
    config_module = importlib.import_module("donation_config")
    donations = importlib.import_module("donations")
    receiver = importlib.import_module("receive_donation")
    listing = importlib.import_module("list_ornaments")

CONFIG = {
    "event_id": "christmas-2026",
    "campaign_id": "911521",
    "start": "2026-12-01T00:00:00",
    "end": "2027-01-01T00:00:00",
    "timezone": "America/Denver",
    "currency": "USD",
    "slot_count": 4,
}
VERSION = "2026-12-04T10:00:00.000000+00:00#00000000000000000001"


def gift(donation_id=1, donor_id=10, **changes):
    return {
        "id": donation_id,
        "campaign": {"id": 911521},
        "donor": {"id": donor_id, "first_name": "Jane", "email": "private@example.com"},
        "amount": "25.00",
        "amount_refunded": "0.00",
        "currency": "USD",
        "status": "paid",
        "donation_date": "2026-12-03T20:00:00Z",
        "anonymous_donation": False,
        "questions": [
            {"question": config_module.CONSENT_QUESTION, "answer": "Yes"},
            {"question": config_module.DISPLAY_NAME_QUESTION, "answer": "Jane S."},
        ],
        **changes,
    }


class DonationsTests(unittest.TestCase):
    def setUp(self):
        secret = patch.object(
            receiver,
            "load_json_secret",
            return_value={"signatureSecret": "test-only-signing-key"},
        )
        secret.start()
        self.addCleanup(secret.stop)
        self.aws = mock_aws()
        self.aws.start()
        self.addCleanup(self.aws.stop)
        env = patch.dict(
            os.environ,
            {
                "AWS_DEFAULT_REGION": "us-east-1",
                "DONATIONS_TABLE_NAME": "test-donations",
                "ORNAMENT_SLOTS_TABLE_NAME": "test-slots",
                "DONATION_EVENT": json.dumps(CONFIG),
                "DONORBOX_SIGNATURE_SECRET_ID": "test-webhook",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        db = boto3.resource("dynamodb", region_name="us-east-1")
        for name, sort_key, sort_type in (
            ("test-donations", "donationId", "S"),
            ("test-slots", "slot", "N"),
        ):
            db.create_table(
                TableName=name,
                KeySchema=[
                    {"AttributeName": "eventId", "KeyType": "HASH"},
                    {"AttributeName": sort_key, "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "eventId", "AttributeType": "S"},
                    {"AttributeName": sort_key, "AttributeType": sort_type},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        self.config = config_module.DonationEvent.from_dict(CONFIG)
        self.store = donations.DonationStore(self.config)

    def public(self):
        return json.loads(listing.handler({}, None)["body"])

    def test_retries_reuse_ornament_but_repeat_gifts_get_separate_slots(self):
        self.store.process(gift(), VERSION)
        first = self.public()["ornaments"][0]
        self.store.process(gift(), VERSION)
        self.store.process(gift(2), VERSION)
        result = self.public()
        self.assertEqual(len(result["ornaments"]), 2)
        self.assertEqual(result["ornaments"][0], first)
        self.assertNotEqual(result["ornaments"][1]["ornamentId"], first["ornamentId"])
        self.assertEqual([o["slot"] for o in result["ornaments"]], [0, 1])
        self.assertEqual(result["event"]["totalRaised"], 50)
        self.assertEqual(first["slot"], 0)
        self.assertEqual(first["displayName"], "Jane S.")

    def test_december_boundaries_use_denver_time_and_end_is_exclusive(self):
        for number, date in enumerate(
            (
                "2026-12-01T06:59:59Z",
                "2026-12-01T07:00:00Z",
                "2027-01-01T06:59:59Z",
                "2027-01-01T07:00:00Z",
            ),
            start=1,
        ):
            self.store.process(gift(number, number, donation_date=date), VERSION)
        self.assertEqual(self.public()["event"]["totalRaised"], 50)
        self.assertEqual(len(self.public()["ornaments"]), 2)

    def test_wrong_campaign_currency_and_unpaid_gifts_do_not_count(self):
        self.store.process(gift(1, campaign={"id": 999}), VERSION)
        self.store.process(gift(2, currency="EUR"), VERSION)
        self.store.process(gift(3, status="pending"), VERSION)
        self.assertEqual(self.public()["ornaments"], [])
        self.assertEqual(self.public()["event"]["totalRaised"], 0)

    def test_refunds_hide_ornament_but_never_reuse_its_position(self):
        self.store.process(gift(), VERSION)
        newer = VERSION.replace("00000000000000000001", "00000000000000000002")
        self.store.process(gift(amount_refunded="10.00"), newer)
        self.assertEqual(self.public()["event"]["totalRaised"], 15)
        self.store.process(gift(amount_refunded="25.00"), newer.replace("02", "03"))
        self.assertEqual(self.public()["ornaments"], [])
        self.store.process(gift(2, 20), VERSION)
        self.assertEqual(self.public()["ornaments"][0]["slot"], 1)

    def test_older_event_cannot_restore_name_or_amount(self):
        self.store.process(gift(), VERSION)
        newer = VERSION.replace("00000000000000000001", "00000000000000000002")
        self.store.process(gift(questions=[], amount="10.00"), newer)
        self.store.process(gift(), VERSION)
        result = self.public()
        self.assertEqual(result["event"]["totalRaised"], 10)
        self.assertEqual(result["ornaments"][0]["displayName"], "Anonymous supporter")

    def test_privacy_defaults_and_private_fields_never_escape(self):
        for number, changes in enumerate(
            (
                {"questions": []},
                {
                    "questions": [
                        {"question": config_module.CONSENT_QUESTION, "answer": "No"}
                    ]
                },
                {
                    "questions": [
                        {
                            "question": config_module.DISPLAY_NAME_QUESTION,
                            "answer": "Private name",
                        }
                    ]
                },
            ),
            start=1,
        ):
            self.store.process(gift(number, number, **changes), VERSION)
        result = self.public()
        self.assertTrue(
            all(o["displayName"] == "Anonymous supporter" for o in result["ornaments"])
        )
        for ornament in result["ornaments"]:
            self.assertEqual(set(ornament), {"ornamentId", "displayName", "slot"})
        self.assertNotIn("private@example.com", json.dumps(result))
        self.assertNotIn(
            "private@example.com", str(self.store._items(self.store.donations))
        )

    def test_tree_consent_is_independent_of_donorbox_anonymity(self):
        for donorbox_anonymous in (False, True, None):
            for answer in ("Yes", "No", None):
                with self.subTest(
                    donorbox_anonymous=donorbox_anonymous, tree_answer=answer
                ):
                    questions = [
                        {
                            "question": config_module.DISPLAY_NAME_QUESTION,
                            "answer": "Tree alias",
                        }
                    ]
                    if answer is not None:
                        questions.append(
                            {
                                "question": config_module.CONSENT_QUESTION,
                                "answer": answer,
                            }
                        )
                    item = donations.normalize(
                        gift(
                            anonymous_donation=donorbox_anonymous, questions=questions
                        ),
                        self.config,
                        VERSION,
                    )
                    self.assertEqual(
                        item["displayName"],
                        "Tree alias" if answer == "Yes" else "Anonymous supporter",
                    )

    def test_signed_donorbox_anonymous_gift_with_tree_consent_shows_custom_name(self):
        request = self.signed_request(
            {
                "event_id": 1,
                "event_name": "donation.created",
                "created_at": "2026-12-04T10:00:00Z",
                "donation": gift(anonymous_donation=True),
            }
        )
        self.assertEqual(receiver.handler(request, None)["statusCode"], 200)
        self.assertEqual(self.public()["ornaments"][0]["displayName"], "Jane S.")

    def test_tree_consent_without_custom_name_uses_first_name_independently(self):
        self.store.process(
            gift(
                anonymous_donation=True,
                questions=[
                    {"question": config_module.CONSENT_QUESTION, "answer": "Yes"},
                ],
            ),
            VERSION,
        )
        self.assertEqual(self.public()["ornaments"][0]["displayName"], "Jane")

    def test_later_anonymous_gift_does_not_anonymize_earlier_ornament(self):
        self.store.process(gift(), VERSION)
        original = self.public()["ornaments"][0]
        self.store.process(
            gift(2, questions=[], donation_date="2026-12-04T20:00:00Z"), VERSION
        )
        result = self.public()
        self.assertEqual(result["ornaments"][0], original)
        self.assertEqual(result["ornaments"][1]["displayName"], "Anonymous supporter")
        self.assertEqual(result["event"]["totalRaised"], 50)

    def test_later_named_gift_does_not_reveal_earlier_anonymous_ornament(self):
        self.store.process(gift(questions=[]), VERSION)
        original = self.public()["ornaments"][0]
        self.store.process(gift(2, donation_date="2026-12-04T20:00:00Z"), VERSION)
        ornaments = self.public()["ornaments"]
        self.assertEqual(ornaments[0], original)
        self.assertEqual(ornaments[1]["displayName"], "Jane S.")

    def test_two_names_create_independent_ornaments_even_with_reverse_delivery(self):
        self.store.process(
            gift(
                2,
                donation_date="2026-12-04T20:00:00Z",
                questions=[
                    {"question": config_module.CONSENT_QUESTION, "answer": "Yes"},
                    {
                        "question": config_module.DISPLAY_NAME_QUESTION,
                        "answer": "New name",
                    },
                ],
            ),
            VERSION,
        )
        self.store.process(gift(), VERSION)
        result = self.public()
        self.assertEqual(
            [o["displayName"] for o in result["ornaments"]], ["New name", "Jane S."]
        )

    def test_same_timestamp_donations_get_independent_ornaments(self):
        self.store.process(gift(9, questions=[]), VERSION)
        self.store.process(gift(10), VERSION)
        self.assertEqual(
            [o["displayName"] for o in self.public()["ornaments"]],
            ["Anonymous supporter", "Jane S."],
        )

    def test_custom_name_without_consent_does_not_change_earlier_ornament(self):
        self.store.process(gift(), VERSION)
        original = self.public()["ornaments"][0]
        self.store.process(
            gift(
                2,
                questions=[
                    {
                        "question": config_module.DISPLAY_NAME_QUESTION,
                        "answer": "Unapproved name",
                    },
                ],
            ),
            VERSION,
        )
        ornaments = self.public()["ornaments"]
        self.assertEqual(ornaments[0], original)
        self.assertEqual(ornaments[1]["displayName"], "Anonymous supporter")

    def test_refunding_one_gift_does_not_hide_other_gift_from_same_donor(self):
        self.store.process(gift(), VERSION)
        self.store.process(gift(2, questions=[]), VERSION)
        original = self.public()["ornaments"][0]
        self.store.process(
            gift(2, questions=[], amount_refunded="10.00"), VERSION + "1"
        )
        self.assertEqual(len(self.public()["ornaments"]), 2)
        self.assertEqual(self.public()["ornaments"][0], original)
        self.assertEqual(self.public()["event"]["totalRaised"], 40)
        self.store.process(
            gift(2, questions=[], amount_refunded="25.00"), VERSION + "2"
        )
        self.assertEqual(self.public()["ornaments"], [original])
        self.assertEqual(self.public()["event"]["totalRaised"], 25)
        self.store.process(gift(3), VERSION)
        self.assertEqual(self.public()["ornaments"][1]["slot"], 2)

    def test_updating_one_donations_name_keeps_both_ornament_ids_and_slots(self):
        self.store.process(gift(), VERSION)
        self.store.process(gift(2), VERSION)
        original = self.public()["ornaments"]
        self.store.process(
            gift(
                2,
                questions=[
                    {"question": config_module.CONSENT_QUESTION, "answer": "Yes"},
                    {
                        "question": config_module.DISPLAY_NAME_QUESTION,
                        "answer": "Changed name",
                    },
                ],
            ),
            VERSION + "1",
        )
        updated = self.public()["ornaments"]
        self.assertEqual(updated[0], original[0])
        self.assertEqual(updated[1], {**original[1], "displayName": "Changed name"})

    def test_retry_repairs_donation_saved_before_ornament_creation(self):
        with patch.object(
            self.store, "assign_ornament", side_effect=RuntimeError("interrupted")
        ):
            with self.assertRaises(RuntimeError):
                self.store.process(gift(), VERSION)
        self.assertEqual(self.public()["ornaments"], [])
        self.store.process(gift(), VERSION)
        self.assertEqual(len(self.public()["ornaments"]), 1)
        self.assertEqual(self.public()["event"]["totalRaised"], 25)

    def test_retry_reuses_slot_claim_when_assignment_write_fails(self):
        payment_write = self.store.donations.update_item

        def fail_slot_assignment(**request):
            if "#slot" in request["ExpressionAttributeNames"]:
                raise RuntimeError("interrupted")
            return payment_write(**request)

        with patch.object(
            self.store.donations, "update_item", side_effect=fail_slot_assignment
        ):
            with self.assertRaises(RuntimeError):
                self.store.process(gift(), VERSION)
        self.assertEqual(self.public()["ornaments"], [])
        self.store.process(gift(), VERSION)
        self.assertEqual(self.public()["ornaments"][0]["slot"], 0)
        self.assertEqual(len(self.store._items(self.store.slots)), 1)

    def test_concurrent_donors_have_distinct_slots_and_overflow_stays_in_list(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(
                pool.map(
                    lambda number: self.store.process(gift(number, number), VERSION),
                    range(1, 9),
                )
            )
        ornaments = self.public()["ornaments"]
        self.assertEqual(len(ornaments), 8)
        occupied = [o["slot"] for o in ornaments if o["slot"] is not None]
        self.assertEqual(sorted(occupied), [0, 1, 2, 3])

    def test_same_donor_concurrent_gifts_reserve_separate_positions(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(
                pool.map(
                    lambda number: self.store.process(gift(number), VERSION),
                    range(1, 5),
                )
            )
        self.assertEqual(len(self.public()["ornaments"]), 4)
        self.assertEqual(len(self.store._items(self.store.slots)), 4)
        self.assertEqual(self.public()["event"]["totalRaised"], 100)

    def test_concurrent_retries_of_same_donation_reserve_one_position(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.store.process(gift(), VERSION), range(4)))
        self.assertEqual(len(self.public()["ornaments"]), 1)
        self.assertEqual(len(self.store._items(self.store.slots)), 1)
        self.assertEqual(self.public()["event"]["totalRaised"], 25)

    def test_replay_rebuilds_a_cleared_event(self):
        self.store.process(gift(), VERSION)
        self.store.process(gift(2), VERSION)
        for table, sort_key in (
            (self.store.donations, "donationId"),
            (self.store.slots, "slot"),
        ):
            for item in self.store._items(table):
                table.delete_item(
                    Key={"eventId": item["eventId"], sort_key: item[sort_key]}
                )
        self.assertEqual(self.public()["ornaments"], [])
        self.store.process(gift(), VERSION)
        self.store.process(gift(2), VERSION)
        self.assertEqual(len(self.public()["ornaments"]), 2)
        self.assertEqual([o["slot"] for o in self.public()["ornaments"]], [0, 1])
        self.assertEqual(self.public()["event"]["totalRaised"], 50)

    def test_date_correction_removes_previously_eligible_gift(self):
        self.store.process(gift(), VERSION)
        self.store.process(gift(donation_date="2026-11-01T00:00:00Z"), VERSION + "1")
        self.assertEqual(self.public()["ornaments"], [])
        self.assertEqual(self.public()["event"]["totalRaised"], 0)

    def signed_request(self, payload=None, *, encoded=False, sent_at=None):
        payload = (
            payload
            if payload is not None
            else {
                "event_id": 1,
                "event_name": "donation.created",
                "created_at": "2026-12-04T10:00:00Z",
                "donation": gift(),
            }
        )
        body = json.dumps(payload).encode()
        sent_at = str(int(time.time()) if sent_at is None else sent_at)
        signature = hmac.new(
            b"test-only-signing-key", sent_at.encode() + b"." + body, hashlib.sha256
        ).hexdigest()
        return {
            "body": base64.b64encode(body).decode() if encoded else body.decode(),
            "headers": {"Donorbox-Signature": f"{sent_at},{signature}"},
            "isBase64Encoded": encoded,
        }

    def test_valid_signed_base64_v2_event_runs_end_to_end(self):
        result = receiver.handler(self.signed_request(encoded=True), None)
        self.assertEqual(result["statusCode"], 200)
        self.assertEqual(self.public()["event"]["totalRaised"], 25)
        self.assertNotIn("goal", self.public()["event"])
        self.assertEqual(
            listing.handler({}, None)["headers"]["Cache-Control"], "no-store"
        )

    def test_missing_tampered_expired_and_future_signatures_are_rejected(self):
        valid = self.signed_request()
        missing = deepcopy(valid)
        missing["headers"] = {}
        tampered = deepcopy(valid)
        tampered["body"] += " "
        for request in (
            missing,
            tampered,
            self.signed_request(sent_at=int(time.time()) - 61),
            self.signed_request(sent_at=int(time.time()) + 61),
        ):
            self.assertEqual(receiver.handler(request, None)["statusCode"], 401)
        self.assertEqual(self.store._items(self.store.donations), [])

    def test_signed_invalid_payload_fails_before_any_write(self):
        for payload in (
            [],
            {"event_name": "donation.created"},
            {
                "event_id": 1,
                "event_name": "donation.created",
                "created_at": "2026-12-04T10:00:00Z",
                "donation": gift(amount="invalid"),
            },
        ):
            self.assertEqual(
                receiver.handler(self.signed_request(payload), None)["statusCode"], 400
            )
        self.assertEqual(self.store._items(self.store.donations), [])

    def test_webhook_database_failure_propagates_for_retry(self):
        error_type = self.store.donations.meta.client.exceptions.ProvisionedThroughputExceededException
        error = error_type(
            {
                "Error": {
                    "Code": "ProvisionedThroughputExceededException",
                    "Message": "Try again",
                }
            },
            "UpdateItem",
        )
        with (
            patch.object(receiver, "DonationStore", return_value=self.store),
            patch.object(self.store.donations, "update_item", side_effect=error),
            self.assertRaises(error_type),
        ):
            receiver.handler(self.signed_request(), None)

    def test_unconfigured_webhook_fails_closed_and_get_is_empty(self):
        with patch.dict(os.environ, {"DONATION_EVENT": "{}"}):
            self.assertEqual(receiver.handler({}, None)["statusCode"], 503)
            self.assertEqual(self.public(), {"ornaments": [], "event": None})

    def test_invalid_money_is_rejected(self):
        for value in ("NaN", "Infinity", "-1", "1.001", "bad"):
            with self.assertRaises(ValueError):
                donations.money(value)
        self.assertEqual(donations.money("0.10"), Decimal("0.10"))

    def test_public_response_and_stored_rows_hold_only_used_fields(self):
        self.store.process(gift(), VERSION)
        self.assertEqual(set(self.public()), {"ornaments", "event"})
        self.assertEqual(self.public()["event"], {"totalRaised": 25})
        (row,) = self.store._items(self.store.donations)
        self.assertEqual(
            set(row),
            {
                "eventId",
                "donationId",
                "amount",
                "refunded",
                "currency",
                "status",
                "donationDate",
                "displayName",
                "version",
                "ornamentId",
                "slot",
            },
        )
        self.assertEqual(
            self.store._items(self.store.slots),
            [{"eventId": "christmas-2026", "slot": 0, "donationId": "1"}],
        )

    def test_donation_that_never_counts_gets_no_ornament_or_slot(self):
        self.store.process(gift(status="pending"), VERSION)
        (row,) = self.store._items(self.store.donations)
        self.assertNotIn("ornamentId", row)
        self.assertNotIn("slot", row)
        self.assertEqual(self.store._items(self.store.slots), [])

    def test_newer_refund_delivered_first_blocks_the_older_paid_state(self):
        self.store.process(gift(amount_refunded="25.00"), VERSION + "1")
        self.store.process(gift(), VERSION)
        self.assertEqual(self.public()["ornaments"], [])
        self.assertEqual(self.public()["event"]["totalRaised"], 0)

    def test_hidden_name_stays_anonymous_through_later_writes(self):
        self.store.process(gift(), VERSION)
        original = self.public()["ornaments"][0]
        key = {"eventId": "christmas-2026", "donationId": "1"}

        def set_hidden(hidden):
            self.store.donations.update_item(
                Key=key,
                UpdateExpression="SET nameHidden = :h",
                ExpressionAttributeValues={":h": hidden},
            )

        set_hidden(True)
        self.assertEqual(
            self.public()["ornaments"],
            [{**original, "displayName": "Anonymous supporter"}],
        )
        self.store.process(gift(), VERSION + "1")
        self.assertEqual(
            self.public()["ornaments"][0]["displayName"], "Anonymous supporter"
        )
        self.assertEqual(self.public()["event"]["totalRaised"], 25)
        set_hidden(False)
        self.assertEqual(self.public()["ornaments"], [original])

    def test_null_questions_produce_an_anonymous_ornament(self):
        self.store.process(gift(questions=None), VERSION)
        self.assertEqual(
            self.public()["ornaments"][0]["displayName"], "Anonymous supporter"
        )

    def test_changing_window_rechecks_stored_dates_without_stale_eligibility(self):
        self.store.process(gift(), VERSION)
        changed = config_module.DonationEvent.from_dict(
            {**CONFIG, "start": "2026-12-10T00:00:00"}
        )
        self.assertEqual(
            donations.DonationStore(changed).public_view()["ornaments"], []
        )

    def test_import_snapshot_cannot_be_overwritten_by_delayed_older_webhook(self):
        self.store.process(
            gift(amount="10"), "2026-12-05T00:00:00.000000+00:00#00000000000000000000"
        )
        self.store.process(gift(), VERSION)
        self.assertEqual(self.public()["event"]["totalRaised"], 10)


if __name__ == "__main__":
    unittest.main()
