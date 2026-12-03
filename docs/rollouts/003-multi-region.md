# 003: Multi-region

#37, #38, #40, and #41 added `/health`, regional hostnames, and support for
`secondary_regions` in `cdk.json`. Listing two secondary regions turns the
tables into multi-region strongly consistent (MRSC) global tables, adds an API
stack per region, and attaches Route 53 health checks to the latency records.
The README's [Multi-region deployments](../../README.md#multi-region-deployments)
section describes how it behaves.

The regions are `us-east-1` (primary), `us-east-2`, and `us-west-2`.

## Status

| Environment | Status | Date | Notes |
| --- | --- | --- | --- |
| Dev | ☐ | | |
| Staging | ☐ | | |
| Prod | ☐ | | Can skip the table conversion; see [Prod](#prod) |

## Before you start

- Rollout 002, except in prod, where this rollout's first step comes before 002.
- DynamoDB only converts an empty table to MRSC, and the conversion fails if
  anything is written during it. Dev and staging hold only test data, so their
  tables are emptied. Converting tables with data worth keeping needs a
  backup and restore, which no script does yet.
- Replicas cannot be added or removed later. Changing the regions again means
  emptying the tables again.
- Each new region needs the CDK bootstrap before its first deployment.

## Dev and staging

These environments already have `NAFN-Data`, so their tables are converted in
place. With `<profile>` the account's AWS profile (`NAFN-Development` or
`NAFN-Staging`) and `<account>` its ID from `cdk.json`:

1. Bootstrap the secondary regions:
   `cdk bootstrap aws://<account>/us-east-2 aws://<account>/us-west-2 --profile <profile>`.
2. Open a PR that sets the environment's `secondary_regions` to
   `["us-east-2", "us-west-2"]` in `cdk.json`.
3. Right before deploying, empty the three tables. This refuses to run with
   prod credentials:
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
4. Deploy. For dev, run **Deploy backend PR to dev** with the PR. For staging,
   merge the PR, which deploys staging. The tables convert first, which can take
   several minutes, then each region's API stack deploys.

The deploy role gains access to the new regions during this deployment. If the
`us-east-2` or `us-west-2` stacks fail as not authorized, rerun the deployment.

## Prod

Prod does not have `NAFN-Data` yet, so it can create MRSC tables from the start
and copy its data straight into them, with no emptying or conversion. With
`<profile>` `NAFN-Production` and `<account>` `892077328991`:

1. Bootstrap the secondary regions:
   `cdk bootstrap aws://892077328991/us-east-2 aws://892077328991/us-west-2 --profile NAFN-Production`.
2. Merge a PR that sets prod's `secondary_regions` to `["us-east-2", "us-west-2"]`.
   This deploys staging, which does not change prod.
3. From that revision, do rollout 002. Its `cdk deploy NAFN-Data` step now
   creates MRSC tables, and its copy fills them.
4. Promote the staging run of that revision with **Promote backend to
   production**.

If prod turns out to already have `NAFN-Data` with data in it, stop: that needs
the backup and restore described under **Before you start**.

## Verify

- In dev and staging, `python post_deployment_tests.py --env <env> --profile <profile>`
  passes all 16 checks: five per region and one for the shared hostname.
- In every environment, `https://api-<region>.<domain_name>/health` returns
  `{"status": "ok", "region": "<region>"}` for each of the three regions.
- The Route 53 console shows three health checks for the environment, all
  healthy after a few minutes.

## If something fails

- If the table conversion fails because something was written during it, empty
  the tables again and rerun the deployment.
- If a secondary region's API stack fails, the other regions keep serving.
  Fix the cause and rerun the deployment.
