# Rollouts

Some changes need manual steps around their deployment, such as bootstrapping a
region or deleting an old stack. Each of those changes has a rollout file here
describing the steps and recording which environments have completed them.

Apply rollouts in number order. A rollout can assume every lower-numbered one is
already complete in that environment, unless its file says otherwise.

| Rollout | Summary | Dev | Staging | Prod |
| --- | --- | --- | --- | --- |
| [001](001-multi-region.md) | Multi-region strongly consistent tables and regional APIs | ☐ | ☐ | ☐ |
| [002](002-remove-nafn-backend.md) | Delete the old `NAFN-Backend` stack and its leftover tables | ☐ | ☐ | ☐ |

## Prod

Prod has not been deployed by the promotion workflow yet. Before rollout 001,
set it up as described in the README's
[GitHub Actions deployments](../../README.md#github-actions-deployments)
section.

Prod deploys only through **Promote backend to production**, which deploys the
revision of a successful staging run. Anything prod needs in `cdk.json` must be
merged to `main`, and deployed to staging, before promoting.

## Writing a rollout

Copy [TEMPLATE.md](TEMPLATE.md) to the next number, add a row to the table
above, and merge it with, or before, the PR that needs it. When an environment
finishes a rollout, update both its status line in the rollout file and the
table above.
