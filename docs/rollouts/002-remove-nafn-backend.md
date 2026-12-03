# 002: Remove NAFN-Backend

**Requires:** `fa66900` (#39) or later on `main`, so that `NAFN-Data` and
`NAFN-Api-<region>` have replaced `NAFN-Backend`. In prod, also rollout 001.

#39 replaced the `NAFN-Backend` stack with `NAFN-Data` and `NAFN-Api-<region>`.
The old stack retained its tables when it was deleted, so they remain under
generated names such as `NAFN-Backend-NafnPartnersTable2A0C2F1B-ABC123`. Nothing
uses them. In dev and staging the stack is already gone and only its tables are
left. In prod the stack is still deployed.

## Status

| Environment | Status | Date | Revision | Notes |
| --- | --- | --- | --- | --- |
| Dev | ☐ | | | Stack already deleted; tables remain |
| Staging | ☐ | | | Stack already deleted; tables remain |
| Prod | ☐ | | | Stack and empty tables remain |

## Before you start

- Dev and staging can do this at any time; it does not depend on rollout 001.
- In prod, rollout 001 must be complete and the prod frontend must already use
  `https://api.nafn.us`. Deleting the stack removes the old `execute-api` URL.
- In dev and staging, the data in these tables was already copied into the
  `NAFN-*` tables. Deleting them removes the last copy of the data as it was
  before that move.

## Steps

This rollout has no deployment. Run the steps at any time once the conditions
above are met, with `<profile>` the account's AWS profile.

1. Prod only: delete the old stack and wait for it.
   ```sh
   aws cloudformation delete-stack --stack-name NAFN-Backend --profile <profile> --region us-east-1
   aws cloudformation wait stack-delete-complete --stack-name NAFN-Backend --profile <profile> --region us-east-1
   ```
2. List the leftover tables. Expect up to three, one each for partners,
   resources, and EIN reservations. Older versions may have fewer.
   ```sh
   aws dynamodb list-tables --profile <profile> --region us-east-1 \
     --query "TableNames[?starts_with(@, 'NAFN-Backend-')]"
   ```
3. Delete each listed table:
   `aws dynamodb delete-table --table-name <name> --profile <profile> --region us-east-1`.
   If deletion protection blocks it, first run
   `aws dynamodb update-table --table-name <name> --no-deletion-protection-enabled --profile <profile> --region us-east-1`.
4. Record the date and the commit deployed in that environment in the status
   table.

Never delete the `NAFN-Partners`, `NAFN-Resources`, or
`NAFN-PartnerEinReservations` tables: those are the live tables.

## Verify

- The list in step 2 comes back empty.
- In prod, `aws cloudformation describe-stacks --stack-name NAFN-Backend` reports
  that the stack does not exist.
- The API still serves: `https://api.<domain_name>/partners` returns 200.

## If something fails

If a table had point-in-time recovery enabled, DynamoDB keeps a system backup
for 35 days after it is deleted, which can be restored to a new table. To keep a
table's data longer, create an on-demand backup before deleting it:
`aws dynamodb create-backup --table-name <name> --backup-name <name>-final --profile <profile> --region us-east-1`.
