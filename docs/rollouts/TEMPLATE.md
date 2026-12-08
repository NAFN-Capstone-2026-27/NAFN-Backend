# NNN: Title

**Requires:** `<commit>` (#PR) or later on `main`.
**Run commands from:** `<commit>`. Optional: include this only if the steps use
a script that may later be removed.

What changes, why it needs manual steps, and the PRs involved.

## Status

When an environment finishes, record the commit it was running.

| Environment | Status | Date | Revision | Notes |
| --- | --- | --- | --- | --- |
| Dev | ☐ | | | |
| Staging | ☐ | | | |
| Prod | ☐ | | | |

## Before you start

- Earlier rollouts or other conditions this one needs.
- What is unavailable during the rollout, and for how long.

## Steps

Number the steps straight through all three phases. If the steps differ by
environment, repeat the phases under a heading per environment. If the rollout
has no deployment, say so here and list the steps without phases.

### Before deploying

1. Exact commands, with `<env>` and `<profile>` placeholders. Mark any step
   that must happen immediately before the deployment.

### Deploy

2. Exactly what triggers the deployment in this environment: **Deploy backend
   PR to dev** with a PR number, merging to `main` for staging, or **Promote
   backend to production** with a staging run ID. Never a manual `cdk deploy`
   unless the rollout requires one.

### After deploying

3. Steps that need the deployed code.

## Verify

How to confirm the rollout worked.

## If something fails

What to do if a step fails partway, and how to undo the rollout if needed.
