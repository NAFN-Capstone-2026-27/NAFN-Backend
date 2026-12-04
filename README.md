# NAFN Backend

AWS CDK (Python) infrastructure for NAFN.

The donation tree MVP, event settings, Donorbox webhook configuration, and manual
import and hourly sync workflows are documented in [DONATIONS.md](DONATIONS.md).

## Stacks

- **FrontendStack** (`NAFNBackend/FrontendInfrastructure/frontend_stack.py`) hosts the static frontend:
  - A private S3 bucket named after the environment's domain (for example `dev.nafn.us`)
  - A CloudFront distribution that reads from the bucket through Origin Access Control and redirects HTTP to HTTPS. Only `/assets/*` is cached in staging and prod.
  - Route 53 A/AAAA alias records for the website and `*.<domain_name>` where previews are enabled
  - An existing ACM certificate from the environment's `certificate_arn`; the dev certificate also covers preview subdomains
  - A CloudFront Function for React deep links in every environment and PR subdomain routing where previews are enabled
  - Outputs `S3FrontendBucket`
- **NafnDataStack** (`NAFNBackend/BackendInfrastructure/data_stack.py`, stack `<project_name>-Data`) stores partner organizations and resources:
  - DynamoDB tables with fixed names (`NAFN-Partners`, `NAFN-Resources`), keyed by generated `partnerId` and `resourceId` UUIDs
  - An EIN reservations table (`NAFN-PartnerEinReservations`) keyed by `ein`, which holds one item per claimed EIN. Partner creation conditionally claims the EIN here before writing the partner; claims are never released automatically
  - The tables are kept if the stack is deleted. Outputs `PartnersTableName`, `ResourcesTableName`, and `PartnerEinReservationsTableName`
- **NafnApiStack** (`NAFNBackend/BackendInfrastructure/api_stack.py`, stack `<project_name>-Api-<region>`) serves the API in one region:
  - An HTTP API with GET and POST routes for `/partners` and `/resources`, backed by Lambda functions that use the data stack's tables in the same region, found by name
  - A `GET /health` route that returns 200 when the region can make a strongly consistent read of its partners table and 503 when it cannot. It is meant for Route 53 health checks
  - A custom API domain at `api.<domain_name>` (for example `api.dev.nafn.us`), with a Route 53 latency alias record identified by the region, so other regions can later add their own
  - A second custom domain at `api-<region>.<domain_name>` (for example `api-us-east-1.dev.nafn.us`) with a plain alias record, so health checks and tests can reach one region directly
  - A DNS-validated regional ACM certificate covering both hostnames
  - Outputs `ApiUrl`, the shared HTTPS API address, and `RegionalApiUrl`, this region's address
  - Deploys after the data stack
- **GitHubOidcStack** (`NAFNBackend/DeploymentInfrastructure/github_oidc_stack.py`) lets GitHub Actions deploy to the account:
  - The account's GitHub OIDC provider (an account can only have one, so every deploy role shares it)
  - A staging and prod frontend deployment role, restricted to `frontend_github_oidc_subject`, that can upload to and delete from the website bucket
  - A frontend preview role, restricted to `frontend_preview_github_oidc_subject`, that can upload only under `previews/` in the website bucket
  - A CDK deployment role restricted to `cdk_deploy_github_oidc_subject` and the target account's standard CDK deploy, file publishing, and lookup roles
  - Outputs `FrontendDeployRoleArn`, `FrontendPreviewDeployRoleArn`, and `CdkDeployRoleArn` when the corresponding roles exist

The API's routes, request and response formats, and restrictions are documented in [API.md](API.md).

Coordinate the EIN reservation rollout with API clients so they send
`Idempotency-Key` for EIN submissions. Pause and drain partner creation while
switching writers to the reservation flow. Before resuming writes, backfill and
verify a reservation for every EIN already in the partners table. Key each
backfilled reservation by the normalized `ein`, include the existing
`partnerId`, and omit `requestId`. The API uses the reservations table to
enforce EIN uniqueness.
The tables are currently single-region.

## Moving from the NAFN-Backend stack

Earlier versions kept the tables and API together in `NAFN-Backend`. That stack
owns `api.<domain_name>`, so it must be deleted before the API stack can take
the name, and its data must be copied into the data stack's tables. In each
environment, run these steps from this revision with credentials for its
account. The API is unavailable from step 3 until step 5 finishes, which also
stops writes during the copy.

1. `python migrate_tables.py --env <env> --dry-run` finds the old tables, checks
   them against the `NAFN-Backend` outputs, and reports how many items each holds.
2. `cdk deploy NAFN-Data -c env=<env>` creates the new, empty tables.
3. `aws cloudformation delete-stack --stack-name NAFN-Backend`, then
   `aws cloudformation wait stack-delete-complete --stack-name NAFN-Backend`.
   The old tables are kept.
4. `python migrate_tables.py --env <env>` copies every item and verifies both
   sides match. It is safe to rerun.
5. Deploy the API: `cdk deploy --all -c env=<env>`, or the environment's workflow.
   Merging to `main` deploys staging, so complete steps 1-4 in staging first.

After checking the API, the old tables can be deleted by hand.

## Prerequisites

- Python 3.12 or newer
- Node.js and the AWS CDK CLI (`npm install -g aws-cdk`)
- Deployments use AWS credentials for the target account and the standard CDK bootstrap in that account and region.

## Setup

Create and activate a virtualenv:

```
$ python3 -m venv .venv
$ source .venv/bin/activate
```

Install the project and its dependencies (declared in `pyproject.toml`):

```
$ pip install .
```

To add dependencies, add them to the `dependencies` list in `pyproject.toml` and run `pip install .` again.

## Linting and formatting

Install the development tools into your activated virtualenv:

```bash
pip install -e '.[dev]'
```

Run the same checks as CI from the repository root:

```bash
ruff check .
ruff format --check .
```

To apply automatic fixes and formatting locally:

```bash
ruff check --fix .
ruff format .
```

Shared settings and the pinned Ruff version live in `pyproject.toml`.

## Environments

Per-environment settings live under `context.environments` in `cdk.json`. Each environment needs:

| Key               | Description                                         |
| ----------------- | --------------------------------------------------- |
| `account`         | AWS account ID to deploy into                       |
| `primary_region`  | AWS region to deploy into, such as `us-east-1`      |
| `secondary_regions` | Optional. Empty or omitted means single-region. For a future multi-region deployment, list exactly two other regions: multi-region strongly consistent DynamoDB tables need three. The app currently rejects a nonempty list |
| `certificate_arn` | ARN of the existing ACM certificate in `us-east-1` |
| `hosted_zone_id`  | ID of the existing Route 53 hosted zone             |
| `hosted_zone_name`| Name of the hosted zone (for example `nafn.us`)     |
| `domain_name`     | Domain the frontend is served from                  |
| `project_name`    | Used as the CloudFormation stack name               |
| `frontend_github_oidc_subject` | Optional. Exact GitHub OIDC subject allowed to assume the frontend deployment role |
| `frontend_preview_github_oidc_subject` | Optional. Enables frontend previews and sets the exact GitHub OIDC subject allowed to assume the preview deployment role. Configured in dev only |
| `cdk_deploy_github_oidc_subject` | Optional. Exact GitHub OIDC subject allowed to assume the CDK deployment role |
| `cors_allow_origins` | Optional. List of browser origins allowed by the API. Defaults to `["*"]` |

The configured environments are `dev.nafn.us`, `staging.nafn.us`, and `nafn.us` for dev, staging, and prod.

CloudFront uses the existing certificate configured for each environment. Preview requests
use their PR's files and `index.html`; asset requests stay within that PR's prefix.
The same routing function serves the root `index.html` for extensionless React
routes on each site's domain and CloudFront distribution hostname, preserving asset paths.

Preview URLs use `pr-<number>.dev.nafn.us`.

## GitHub Actions authentication

The frontend deployment role can list the website bucket and upload/delete its objects.
The preview role can list/upload only under `previews/` and trusts the frontend
repo's `dev` GitHub environment. Both roles live in `NAFN-GitHubOidc` and use its
GitHub OIDC provider. The frontend workflow publishes same-repository PRs to
separate prefixes in dev.

When previews are enabled, S3 expires files under `previews/` 30 days after
their last upload, regardless of whether the PR is still open. Expiration is
asynchronous and does not affect the main website files.

The frontend workflow uses `FrontendPreviewDeployRoleArn` in dev and
`FrontendDeployRoleArn` in staging and prod. Its deployment targets correspond
to the environment's `S3FrontendBucket` and `ApiUrl` outputs. Backend workflows
use `CdkDeployRoleArn` and assume the standard CDK bootstrap roles.

## GitHub Actions deployments

The backend workflows run from `main` in the `dev`, `staging`, and `prod` GitHub
environments. Each workflow deploys all stacks in the selected revision.

| Environment variable | Value |
| --- | --- |
| `AWS_ROLE_ARN` | `CdkDeployRoleArn` from the target account's OIDC stack |

The workflows read the AWS account and primary region from `cdk.json` and verify the
authenticated account before deploying.

Before the first workflow run in each environment, use separate AWS credentials
to set up `NAFN-GitHubOidc` and configure `AWS_ROLE_ARN` from the stack output. If a later deployment breaks the role's trust or replaces the role, use separate credentials to restore
access and update `AWS_ROLE_ARN` if the ARN changed.

- **Dev** — **Deploy backend PR to dev** accepts an open same-repo PR number or
  `main` as a restore source. Users with repository write access can run it.
- **Staging** — Pushes to `main` deploy all stacks. A successful run summary
  includes the run ID for production promotion.
- **Prod** — Anyone with repository write access can run **Promote backend to
  production** with a successful staging run ID. It authenticates to prod, logs a
  CDK diff for all stacks in that revision, and deploys them.

## Manual backend smoke tests

`python post_deployment_tests.py --env dev` checks the DynamoDB-backed API.
It requires the stack's `ApiUrl` output to match the environment's custom HTTPS
API address, such as `https://api.dev.nafn.us`, and its `RegionalApiUrl` output
to match the primary region's address, such as `https://api-us-east-1.dev.nafn.us`.
It first checks that `/health` on the regional address reports the primary region as healthy.
It creates a temporary partner and a linked resource, checks validation and list
responses, and cleans up both records. List endpoints are eventually consistent,
so each list check retries for a few seconds before failing. It exits nonzero if a check fails.

Because it creates and deletes records, the script only runs against environments listed in `WRITABLE_ENVIRONMENTS` in `post_deployment_tests.py` (currently `dev` and `staging`). It refuses to run if your AWS credentials are for a different account than the environment's, or if the environment shares a stack or API domain with a disallowed environment.

## Local checks

- `node --test tests/frontend_router.test.cjs` tests SPA and preview routing locally
- `python -m unittest discover -s tests` runs the backend and deployment tests
- `cdk synth -c env=dev` generates the dev CloudFormation templates
