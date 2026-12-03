import contextlib
import copy
import io
import unittest
from decimal import Decimal
from unittest.mock import MagicMock

from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from scripts import migrate_tables

OLD = {
    "partners": "NAFN-Backend-NafnPartnersTable2A0C2F1B-ABC123",
    "resources": "NAFN-Backend-NafnResourcesTableF3C4E5D6-DEF456",
    "partner_ein_reservations": (
        "NAFN-Backend-NafnPartnerEinReservationsTable9A8B7C6D-GHI789"
    ),
}
NEW = {
    "partners": "NAFN-Partners",
    "resources": "NAFN-Resources",
    "partner_ein_reservations": "NAFN-PartnerEinReservations",
}
KEYS = {
    "partners": "partnerId",
    "resources": "resourceId",
    "partner_ein_reservations": "ein",
}


class ConditionalFailure(Exception):
    pass


class FakeTable:
    """In-memory table whose scans return two items per page."""

    def __init__(self, name, key, items=()):
        self.name = name
        self.key = key
        self.items = {item[key]: copy.deepcopy(item) for item in items}
        self.puts = 0
        self.meta = MagicMock()
        self.meta.client.exceptions.ConditionalCheckFailedException = ConditionalFailure

    def scan(self, ConsistentRead, ExclusiveStartKey=None):
        assert ConsistentRead is True
        keys = sorted(self.items)
        start = 0
        if ExclusiveStartKey is not None:
            start = keys.index(ExclusiveStartKey[self.key]) + 1
        page = keys[start : start + 2]
        result = {"Items": [copy.deepcopy(self.items[k]) for k in page]}
        if start + 2 < len(keys):
            result["LastEvaluatedKey"] = {self.key: page[-1]}
        return result

    def put_item(self, Item, ConditionExpression):
        assert ConditionExpression == Attr(self.key).not_exists()
        if Item[self.key] in self.items:
            raise ConditionalFailure()
        self.items[Item[self.key]] = copy.deepcopy(Item)
        self.puts += 1

    def get_item(self, Key, ConsistentRead):
        assert ConsistentRead is True
        item = self.items.get(Key[self.key])
        return {"Item": copy.deepcopy(item)} if item is not None else {}


class MigrateTablesTests(unittest.TestCase):
    def setUp(self):
        partner = {
            "partnerId": "c215a75a-31e9-4a44-8f9f-936ec54ca928",
            "name": "Partner",
            "ein": "123456789",
            "focusAreas": ["Domestic Violence"],
            "createdAt": "2026-10-26T12:00:00+00:00",
        }
        self.source_items = {
            "partners": [
                partner,
                # Partners without an EIN have no reservation.
                *(
                    {"partnerId": f"partner-{i}", "name": f"Partner {i}"}
                    for i in range(4)
                ),
            ],
            "resources": [
                {
                    "resourceId": f"resource-{i}",
                    "lat": Decimal("39.7392"),
                    "lng": Decimal("-104.9903"),
                    "partnerId": partner["partnerId"],
                }
                for i in range(3)
            ],
            "partner_ein_reservations": [
                {
                    "ein": "123456789",
                    "partnerId": partner["partnerId"],
                    "requestId": "8a0c9c9e-5d41-4b0f-9a55-3cba3c8a8f0e",
                    "payloadHash": "abc",
                },
                # A claim whose partner creation never finished must be kept.
                {"ein": "987654321", "partnerId": "pending", "payloadHash": "def"},
            ],
        }
        self.tables = {}
        for field, key in KEYS.items():
            self.tables[OLD[field]] = FakeTable(
                OLD[field], key, self.source_items[field]
            )
            self.tables[NEW[field]] = FakeTable(NEW[field], key)
        self.table_names = list(self.tables) + ["Unrelated-Table"]
        self.session = MagicMock()
        db = self.session.resource.return_value
        db.Table.side_effect = self.tables.__getitem__
        db.meta.client.get_paginator.return_value.paginate.side_effect = lambda: [
            {"TableNames": self.table_names[:3]},
            {"TableNames": self.table_names[3:]},
        ]
        self.cloudformation = self.session.client.return_value
        self.cloudformation.describe_stacks.return_value = {
            "Stacks": [
                {
                    "Outputs": [
                        {
                            "OutputKey": "PartnersTableName",
                            "OutputValue": OLD["partners"],
                        },
                        {
                            "OutputKey": "ResourcesTableName",
                            "OutputValue": OLD["resources"],
                        },
                        {
                            "OutputKey": "PartnerEinReservationsTableName",
                            "OutputValue": OLD["partner_ein_reservations"],
                        },
                    ]
                }
            ]
        }
        self.output = io.StringIO()
        redirect = contextlib.redirect_stdout(self.output)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def new_items(self, field):
        return list(self.tables[NEW[field]].items.values())

    def test_copies_every_item_unchanged_across_pages(self):
        self.assertEqual(migrate_tables.migrate(self.session, "NAFN", dry_run=False), 0)
        for field in KEYS:
            with self.subTest(table=field):
                self.assertCountEqual(self.new_items(field), self.source_items[field])
        self.assertIn("copied 5, already present 0, verified", self.output.getvalue())

    def test_rerun_skips_identical_items_without_writing(self):
        migrate_tables.migrate(self.session, "NAFN", dry_run=False)
        puts = {name: table.puts for name, table in self.tables.items()}
        self.assertEqual(migrate_tables.migrate(self.session, "NAFN", dry_run=False), 0)
        self.assertEqual({n: t.puts for n, t in self.tables.items()}, puts)
        self.assertIn("copied 0, already present 5, verified", self.output.getvalue())

    def test_different_existing_item_stops_without_overwriting(self):
        changed = {**self.source_items["partners"][0], "name": "Changed"}
        self.tables[NEW["partners"]].items[changed["partnerId"]] = changed
        with self.assertRaisesRegex(RuntimeError, "already has different items"):
            migrate_tables.migrate(self.session, "NAFN", dry_run=False)
        self.assertEqual(
            self.tables[NEW["partners"]].items[changed["partnerId"]]["name"], "Changed"
        )

    def test_extra_destination_item_fails_verification(self):
        self.tables[NEW["partners"]].items["new-write"] = {"partnerId": "new-write"}
        with self.assertRaisesRegex(RuntimeError, r"extra \['new-write'\]"):
            migrate_tables.migrate(self.session, "NAFN", dry_run=False)

    def test_source_tables_must_be_found_exactly_once(self):
        for names, found in (
            ([n for n in self.table_names if n != OLD["resources"]], "found \\[\\]"),
            (self.table_names + [OLD["resources"] + "-copy"], "found \\["),
        ):
            self.table_names = names
            with self.subTest(found=found):
                with self.assertRaisesRegex(RuntimeError, "Expected one table"):
                    migrate_tables.migrate(self.session, "NAFN", dry_run=False)
        self.assertEqual(sum(t.puts for t in self.tables.values()), 0)

    def test_dry_run_checks_old_stack_outputs_and_writes_nothing(self):
        self.assertEqual(migrate_tables.migrate(self.session, "NAFN", dry_run=True), 0)
        self.cloudformation.describe_stacks.assert_called_once_with(
            StackName="NAFN-Backend"
        )
        self.assertIn(
            "Source tables match the NAFN-Backend outputs", self.output.getvalue()
        )
        self.assertIn("5 items to copy", self.output.getvalue())
        self.assertEqual(sum(t.puts for t in self.tables.values()), 0)

    def test_dry_run_rejects_tables_that_differ_from_old_stack_outputs(self):
        outputs = self.cloudformation.describe_stacks.return_value["Stacks"][0][
            "Outputs"
        ]
        outputs[0]["OutputValue"] = "Some-Other-Table"
        with self.assertRaisesRegex(RuntimeError, "PartnersTableName=Some-Other-Table"):
            migrate_tables.migrate(self.session, "NAFN", dry_run=True)

    def test_dry_run_after_old_stack_deletion_uses_tables_found_by_name(self):
        self.cloudformation.describe_stacks.side_effect = ClientError(
            {
                "Error": {
                    "Code": "ValidationError",
                    "Message": "Stack with id NAFN-Backend does not exist",
                }
            },
            "DescribeStacks",
        )
        self.assertEqual(migrate_tables.migrate(self.session, "NAFN", dry_run=True), 0)
        self.assertIn("no longer exists", self.output.getvalue())


if __name__ == "__main__":
    unittest.main()
