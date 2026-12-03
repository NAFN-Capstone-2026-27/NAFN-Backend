from aws_cdk import CfnOutput, RemovalPolicy, Stack, aws_dynamodb as dynamodb
from constructs import Construct

# Fixed names, so each regional API stack can find the tables in its own region.
PARTNERS_TABLE_NAME = "NAFN-Partners"
RESOURCES_TABLE_NAME = "NAFN-Resources"
PARTNER_EIN_RESERVATIONS_TABLE_NAME = "NAFN-PartnerEinReservations"


class NafnDataStack(Stack):
    """Owns the DynamoDB tables that every regional API stack reads and writes."""

    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self.partners_table = self._table(
            "NafnPartnersTable", PARTNERS_TABLE_NAME, "partnerId"
        )
        self.resources_table = self._table(
            "NafnResourcesTable", RESOURCES_TABLE_NAME, "resourceId"
        )
        # One item per claimed EIN, keyed by the normalized EIN. Creating a partner
        # with an EIN takes two separate writes. First a PutItem claims the EIN
        # here, and fails if an item for that EIN already exists. Then, only if
        # this request owns the claim, a second write creates the partner. The
        # two writes are not one transaction, because the planned multi-region
        # strongly consistent (MRSC) global tables do not support transactions.
        # Claims never expire, so a creation that fails after claiming leaves
        # the EIN reserved.
        self.partner_ein_reservations_table = self._table(
            "NafnPartnerEinReservationsTable",
            PARTNER_EIN_RESERVATIONS_TABLE_NAME,
            "ein",
        )

        CfnOutput(self, "PartnersTableName", value=self.partners_table.table_name)
        CfnOutput(self, "ResourcesTableName", value=self.resources_table.table_name)
        CfnOutput(
            self,
            "PartnerEinReservationsTableName",
            value=self.partner_ein_reservations_table.table_name,
        )

    def _table(self, construct_id, table_name, key):
        return dynamodb.TableV2(
            self,
            construct_id,
            table_name=table_name,
            partition_key=dynamodb.Attribute(
                name=key, type=dynamodb.AttributeType.STRING
            ),
            billing=dynamodb.Billing.on_demand(),
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=True
            ),
            removal_policy=RemovalPolicy.RETAIN,
        )
