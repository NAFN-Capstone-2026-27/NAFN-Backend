# 000: Environment setup

The one-time setup an environment needs before GitHub Actions can deploy it:
the CDK bootstrap, the `NAFN-GitHubOidc` stack, and the `AWS_ROLE_ARN`
variable for the GitHub environment. The workflows came from #17, and the OIDC
deploy role from later PRs.

## Status

| Environment | Status | Date | Notes |
| --- | --- | --- | --- |
| Dev | ✅ | before 2026-12 | |
| Staging | ✅ | before 2026-12 | |
| Prod | ☐ | | The promotion workflow has never run |

## Before you start

- Administrator credentials for the account, separate from the GitHub role.
- Nothing is unavailable: this only adds deployment infrastructure.

## Steps

With `<profile>` the account's AWS profile and `<account>` its ID from `cdk.json`:

1. Bootstrap CDK in the primary region:
   `cdk bootstrap aws://<account>/us-east-1 --profile <profile>`.
   Rollout 003 bootstraps the secondary regions.
2. Deploy the OIDC stack:
   `cdk deploy NAFN-GitHubOidc -c env=<env> --profile <profile>`.
3. In the backend repository's GitHub environment (`dev`, `staging`, or `prod`),
   set the variable `AWS_ROLE_ARN` to the stack's `CdkDeployRoleArn` output.
4. In the frontend repository's GitHub environment, set the role ARN to
   `FrontendDeployRoleArn` (`FrontendPreviewDeployRoleArn` in dev).

For prod, `<env>` is `prod`, `<profile>` is `NAFN-Production`, and `<account>`
is `892077328991`.

## Verify

The stack outputs `CdkDeployRoleArn`. The first workflow run for the
environment gets past its **Authenticate to AWS** step.

## If something fails

If a later deployment breaks the role's trust policy or replaces the role, use
administrator credentials to redeploy `NAFN-GitHubOidc`, then update
`AWS_ROLE_ARN` if the ARN changed.
