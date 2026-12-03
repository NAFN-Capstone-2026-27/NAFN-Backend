# 002: Split data and API stacks

#39 replaced the single `NAFN-Backend` stack with `NAFN-Data`, which owns
fixed-name tables, and `NAFN-Api-<region>`, which owns the API. The old stack
owns `api.<domain_name>`, so it must be deleted before the API stack can take
the name, and its data must be copied into the new tables.

Deploying any revision from #39 onward without these steps creates `NAFN-Data`,
then fails creating the API stack with `api.<domain_name> already exists in
stack ... NAFN-Backend` and leaves it in `ROLLBACK_COMPLETE`. That is what
happened in dev and staging. Nothing is lost: finish the steps below and
deploy again.

## Status

| Environment | Status | Date | Notes |
| --- | --- | --- | --- |
| Dev | ✅ | 2026-12-03 | |
| Staging | ✅ | 2026-12-03 | |
| Prod | ☐ | | For prod, configure rollout 003's regions first |

## Before you start

- Rollouts 000 and 001.
- For prod, do steps 1 and 2 of [003](003-multi-region.md#prod) first, so
  `NAFN-Data` creates multi-region tables directly.
- The API is unavailable from step 3 until step 5 finishes. That also stops
  writes during the copy.
- Merging to `main` deploys staging, and promoting deploys prod, so do
  steps 1–4 before the deployment that includes #39.

## Steps

With `<profile>` the account's AWS profile:

1. Dry run: `python -m scripts.migrate_tables --env <env> --profile <profile> --dry-run`.
   It finds the old tables, checks them against the `NAFN-Backend` outputs, and
   reports how many items each holds. If the account has no `NAFN-Backend` stack
   and no old tables, there is nothing to copy: skip to step 5.
2. Create the new, empty tables:
   `cdk deploy NAFN-Data -c env=<env> --profile <profile>`.
3. Delete the old stack and wait for it. The old tables are kept.
   ```sh
   aws cloudformation delete-stack --stack-name NAFN-Backend --profile <profile> --region us-east-1
   aws cloudformation wait stack-delete-complete --stack-name NAFN-Backend --profile <profile> --region us-east-1
   ```
4. Copy and verify the data:
   `python -m scripts.migrate_tables --env <env> --profile <profile>`.
   It is safe to rerun.
5. Deploy everything: run the environment's workflow, or
   `cdk deploy --all -c env=<env> --profile <profile>`. For prod, run
   **Promote backend to production** with a successful staging run of a revision
   that includes #39.

## Verify

- `https://api.<domain_name>/partners` and `/resources` return the copied records.
- In dev and staging, `python post_deployment_tests.py --env <env> --profile <profile>`
  passes. It writes test records, so it refuses to run against prod.

## If something fails

- If the API stack is in `ROLLBACK_COMPLETE`, the next deployment usually
  replaces it. If CDK refuses, delete `NAFN-Api-<region>` by hand; it holds no
  data.
- If the copy reports conflicts, the new tables already hold different items
  with the same keys. Inspect them before deleting anything.
- The old tables are retained. Delete them by hand only after the new API has
  been checked.
