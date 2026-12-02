import unittest

from NAFNBackend.environment_config import RegionLayout, region_layout


class RegionLayoutTests(unittest.TestCase):
    def test_primary_region_alone_is_single_region(self):
        for config in (
            {"primary_region": "us-east-1"},
            {"primary_region": "us-east-1", "secondary_regions": []},
        ):
            with self.subTest(config=config):
                layout = region_layout(config)
                self.assertEqual(layout, RegionLayout("us-east-1"))
                self.assertFalse(layout.is_multi_region)
                self.assertEqual(layout.api_regions, ("us-east-1",))

    def test_one_secondary_region_with_a_witness(self):
        layout = region_layout(
            {
                "primary_region": "us-east-1",
                "secondary_regions": ["us-east-2"],
                "witness_region": "us-west-2",
            }
        )
        self.assertTrue(layout.is_multi_region)
        self.assertEqual(layout.api_regions, ("us-east-1", "us-east-2"))
        self.assertEqual(layout.witness_region, "us-west-2")

    def test_two_secondary_regions_without_a_witness(self):
        layout = region_layout(
            {
                "primary_region": "us-east-1",
                "secondary_regions": ["us-east-2", "us-west-2"],
            }
        )
        self.assertEqual(layout.api_regions, ("us-east-1", "us-east-2", "us-west-2"))
        self.assertIsNone(layout.witness_region)

    def test_invalid_layouts_are_rejected(self):
        cases = {
            "Rename": {"region": "us-east-1"},
            "primary_region": {},
            "region names": {"primary_region": "us-east1"},
            "must be a list": {
                "primary_region": "us-east-1",
                "secondary_regions": "us-east-2",
            },
            "must not repeat": {
                "primary_region": "us-east-1",
                "secondary_regions": ["us-east-1"],
                "witness_region": "us-west-2",
            },
            "must not repeat a region": {
                "primary_region": "us-east-1",
                "secondary_regions": ["us-east-2", "us-east-2"],
            },
            "requires one secondary": {
                "primary_region": "us-east-1",
                "witness_region": "us-west-2",
            },
            "exactly three regions": {
                "primary_region": "us-east-1",
                "secondary_regions": ["us-east-2"],
            },
            "exactly three": {
                "primary_region": "us-east-1",
                "secondary_regions": ["us-east-2", "us-west-2"],
                "witness_region": "us-west-1",
            },
            "three regions": {
                "primary_region": "us-east-1",
                "secondary_regions": ["us-east-2", "us-west-1", "us-west-2"],
            },
            "differ from the API regions": {
                "primary_region": "us-east-1",
                "secondary_regions": ["us-east-2"],
                "witness_region": "us-east-2",
            },
        }
        for message, config in cases.items():
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(ValueError, message),
            ):
                region_layout(config)


if __name__ == "__main__":
    unittest.main()
