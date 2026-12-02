"""Read and validate an environment's AWS region layout from cdk.json.

An environment runs in `primary_region` alone, or across regions using DynamoDB
multi-region strongly consistent (MRSC) global tables. MRSC needs exactly three
regions: the primary plus two secondary regions, or the primary plus one
secondary region and a witness region. Only the primary and secondary regions
serve the API; a witness only stores replication data.
"""

import re
from dataclasses import dataclass

MRSC_REGION_COUNT = 3
_REGION_PATTERN = re.compile(r"[a-z]{2}(-[a-z]+)+-[0-9]+")


@dataclass(frozen=True)
class RegionLayout:
    primary_region: str
    secondary_regions: tuple[str, ...] = ()
    witness_region: str | None = None

    @property
    def api_regions(self) -> tuple[str, ...]:
        return (self.primary_region, *self.secondary_regions)

    @property
    def is_multi_region(self) -> bool:
        return bool(self.secondary_regions)


def region_layout(config: dict) -> RegionLayout:
    """Return the environment's region layout, or raise ValueError if invalid."""
    if "region" in config:
        raise ValueError("Rename the environment's 'region' key to 'primary_region'.")
    primary = _region(config.get("primary_region"), "primary_region")

    secondaries = config.get("secondary_regions", [])
    if not isinstance(secondaries, list):
        raise ValueError("'secondary_regions' must be a list of regions.")
    secondaries = tuple(_region(r, "secondary_regions") for r in secondaries)
    if len(set(secondaries)) != len(secondaries) or primary in secondaries:
        raise ValueError(
            "'secondary_regions' must not repeat a region or the primary region."
        )

    witness = config.get("witness_region")
    if witness is not None:
        witness = _region(witness, "witness_region")
        if witness in (primary, *secondaries):
            raise ValueError("'witness_region' must differ from the API regions.")

    if secondaries:
        region_count = 1 + len(secondaries) + (witness is not None)
        if region_count != MRSC_REGION_COUNT:
            raise ValueError(
                "Multi-region tables need exactly three regions: two "
                "'secondary_regions', or one with a 'witness_region'."
            )
    elif witness is not None:
        raise ValueError("'witness_region' requires one secondary region.")

    return RegionLayout(primary, secondaries, witness)


def _region(value, field):
    if not isinstance(value, str) or not _REGION_PATTERN.fullmatch(value):
        raise ValueError(f"'{field}' must contain AWS region names like 'us-east-1'.")
    return value
