# 001: Multi-region

**Requires:** `691a60e` (#41) or later on `main`.

#37, #38, #40, and #41 added `/health`, regional hostnames, and support for
`secondary_regions` in `cdk.json`. Listing two secondary regions turns the
tables into multi-region strongly consistent (MRSC) global tables, adds an API
stack per region, and attaches Route 53 health checks to the latency records.
The README's [Multi-region deployments](../../README.md#multi-region-deployments)
section describes how it behaves.

The regions are `us-east-1` (primary), `us-east-2`, and `us-west-2`.

## Status

| Environment | Status | Date | Revision | Notes |
| --- | --- | --- | --- | --- |
| Dev | ☐ | | | |
| Staging | ☐ | | | |
| Prod | ☐ | | | Creates the tables fresh; see [Prod](#prod) |

## Before you start

- DynamoDB only converts an empty table to MRSC, and the conversion fails if
  anything is written during it. Dev and staging hold only test data, so their
  tables are emptied. Prod has no `NAFN-Data` tables yet, so they are created
  as MRSC from the start.
- Replicas cannot be added or removed later. Changing the regions again means
  emptying the tables again.
- Dev and staging lose their test data. Prod's API is unavailable from step 4
  of [Prod](#prod) until its frontend uses the new URL in step 7.

## Dev and staging

These environments already have `NAFN-Data`, so their tables are converted in
place. With `<profile>` the account's AWS profile (`NAFN-Development` or
`NAFN-Staging`) and `<account>` its ID from `cdk.json`:

### Before deploying

1. Bootstrap the secondary regions. This is needed once per account:
   `cdk bootstrap aws://<account>/us-east-2 aws://<account>/us-west-2 --profile <profile>`.
2. Open a PR that sets the environment's `secondary_regions` to
   `["us-east-2", "us-west-2"]` in `cdk.json`. Do not deploy or merge it yet.
3. **Immediately before step 4**, empty the three tables. Anything written
   between this step and the deployment makes the conversion fail. This refuses
   to run with prod credentials:
   ```sh
   PROFILE=<profile> python - <<'EOF'
   import os, boto3
   session = boto3.Session(profile_name=os.environ["PROFILE"], region_name="us-east-1")
   if session.client("sts").get_caller_identity()["Account"] == "892077328991":
       raise SystemExit("Refusing to empty prod tables.")
   db = session.resource("dynamodb")
   for name, key in (
       ("NAFN-Partners", "partnerId"),
       ("NAFN-Resources", "resourceId"),
       ("NAFN-PartnerEinReservations", "ein"),
   ):
       table = db.Table(name)
       kwargs = {"ProjectionExpression": "#k", "ExpressionAttributeNames": {"#k": key}}
       with table.batch_writer() as batch:
           while True:
               page = table.scan(**kwargs)
               for item in page["Items"]:
                   batch.delete_item(Key=item)
               if "LastEvaluatedKey" not in page:
                   break
               kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
       left = table.scan(Select="COUNT", ConsistentRead=True)["Count"]
       print(f"{name}: {left} items left")
   EOF
   ```

### Deploy

4. - Dev: run **Deploy backend PR to dev** with the PR from step 2.
   - Staging: merge the PR from step 2. Merging deploys staging.

   The tables convert first, which can take several minutes, then each
   region's API stack deploys. The deploy role gains access to the new regions
   during this deployment. If the `us-east-2` or `us-west-2` stacks fail as not
   authorized, rerun the deployment.

### After deploying

5. Run the checks under [Verify](#verify), then record the deployed commit in
   the status table.

## Prod

Prod's old `NAFN-Backend` stack is still deployed. Its tables are empty, so
nothing needs to be copied. Every version since #26 owns `api.nafn.us`, which
the new API stack needs, so the old stack is deleted before deploying. With
`NAFN-Production` as the profile:

### Before deploying

1. Set up prod for GitHub Actions, as described in the README's
   [GitHub Actions deployments](../../README.md#github-actions-deployments)
   section. This is needed once.
2. Bootstrap the secondary regions:
   `cdk bootstrap aws://892077328991/us-east-2 aws://892077328991/us-west-2 --profile NAFN-Production`.
3. Merge a PR that sets prod's `secondary_regions` to `["us-east-2", "us-west-2"]`.
   This deploys staging, which does not change prod. Wait for that staging run
   to succeed and note its run ID.
4. **Immediately before step 5**, delete the old stack and wait for it. This
   takes the prod API down until step 7. Any tables it keeps are removed by
   rollout 002.
   ```sh
   aws cloudformation delete-stack --stack-name NAFN-Backend --profile NAFN-Production --region us-east-1
   aws cloudformation wait stack-delete-complete --stack-name NAFN-Backend --profile NAFN-Production --region us-east-1
   ```

### Deploy

5. Run **Promote backend to production** with the staging run ID from step 3.
   It creates `NAFN-Data` with MRSC tables and an API stack in each region.

### After deploying

6. Run the checks under [Verify](#verify).
7. Point the prod frontend at `https://api.nafn.us`, and record the deployed
   commit in the status table.
8. Do rollout 002 to remove the old stack's leftover tables.

## Verify

- In dev and staging, `python post_deployment_tests.py --env <env> --profile <profile>`
  passes all 16 checks: five per region and one for the shared hostname.
- In every environment, `https://api-<region>.<domain_name>/health` returns
  `{"status": "ok", "region": "<region>"}` for each of the three regions.
- The Route 53 console shows three health checks for the environment, all
  healthy after a few minutes.

## If something fails

- If the table conversion fails because something was written during it,
  repeat steps 3 and 4 under [Dev and staging](#dev-and-staging).
- If a secondary region's API stack fails, the other regions keep serving.
  Fix the cause and rerun the deployment.
