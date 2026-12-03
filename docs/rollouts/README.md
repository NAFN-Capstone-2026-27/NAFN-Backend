# Rollouts

Some changes need manual steps around their deployment, such as copying data,
bootstrapping a region, or deleting an old stack. Each of those changes has a
rollout file here describing the steps and recording which environments have
completed them.

Apply rollouts in number order. A rollout can assume every lower-numbered one is
already complete in that environment, unless its file says otherwise.

| Rollout | Summary | Dev | Staging | Prod |
| --- | --- | --- | --- | --- |
| [000](000-environment-setup.md) | CDK bootstrap, OIDC stack, and GitHub deploy role | ✅ | ✅ | ☐ |
| [001](001-ein-reservations.md) | EIN reservations table and backfill | ✅ | ✅ | ☐ |
| [002](002-split-data-and-api-stacks.md) | Replace `NAFN-Backend` with `NAFN-Data` and `NAFN-Api-<region>` | ✅ | ✅ | ☐ |
| [003](003-multi-region.md) | Multi-region strongly consistent tables and regional APIs | ☐ | ☐ | ☐ |

## Bringing prod up to date

Prod has not been deployed by the promotion workflow yet, so it needs every
rollout above. Start by checking what prod already has, with read-only commands:

```sh
aws sso login --profile NAFN-Production
aws cloudformation list-stacks --profile NAFN-Production --region us-east-1 \
  --stack-status-filter CREATE_COMPLETE UPDATE_COMPLETE UPDATE_ROLLBACK_COMPLETE \
  --query 'StackSummaries[].StackName'
aws dynamodb list-tables --profile NAFN-Production --region us-east-1
```

Then work through the rollouts in order. Prod is not yet using `NAFN-Data`, so
it can skip converting tables to multi-region: [003](003-multi-region.md)
explains how to configure its regions before doing 002, so the data stack
creates multi-region tables from the start and the data is copied straight
into them.

Prod deploys only through **Promote backend to production**, which deploys the
revision of a successful staging run. Anything prod needs in `cdk.json` must be
merged to `main`, and deployed to staging, before promoting.

## Writing a rollout

Copy [TEMPLATE.md](TEMPLATE.md) to the next number, add a row to the table
above, and merge it with, or before, the PR that needs it. When an environment
finishes a rollout, update both its status line in the rollout file and the
table above.
