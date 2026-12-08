# NAFN Backend

AWS CDK (Python) infrastructure for NAFN.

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
  - Deploys to `primary_region`. With `secondary_regions`, each table is a multi-region strongly consistent (MRSC) global table with a full replica in all three regions
- **NafnApiStack** (`NAFNBackend/BackendInfrastructure/api_stack.py`, stack `<project_name>-Api-<region>`) serves the API in one region. There is one per region:
  - An HTTP API with GET and POST routes for `/partners` and `/resources`, backed by Lambda functions that use the data stack's tables in the same region, found by name
  - A `GET /health` route that returns 200 when the region can make a strongly consistent read of its partners table and 503 when it cannot. It is meant for Route 53 health checks
  - A custom API domain at `api.<domain_name>` (for example `api.dev.nafn.us`), with a Route 53 latency alias record identified by the region, so other regions can later add their own
  - A second custom domain at `api-<region>.<domain_name>` (for example `api-us-east-1.dev.nafn.us`) with a plain alias record, so health checks and tests can reach one region directly
  - A DNS-validated regional ACM certificate covering both hostnames
  - With `secondary_regions`, a Route 53 HTTPS health check on `api-<region>.<domain_name>/health`, attached to the latency record. A region that fails it for about 90 seconds stops appearing in DNS answers for `api.<domain_name>`; clients that cached its address keep using it for up to the record's 60-second TTL. If every region fails, Route 53 answers with all of them. A single region has no health check
  - Outputs `ApiUrl`, the shared HTTPS API address, and `RegionalApiUrl`, this region's address
  - Deploys after the data stack
- **GitHubOidcStack** (`NAFNBackend/DeploymentInfrastructure/github_oidc_stack.py`) lets GitHub Actions deploy to the account:
  - The account's GitHub OIDC provider (an account can only have one, so every deploy role shares it)
  - A staging and prod frontend deployment role, restricted to `frontend_github_oidc_subject`, that can upload to and delete from the website bucket
  - A frontend preview role, restricted to `frontend_preview_github_oidc_subject`, that can upload only under `previews/` in the website bucket
  - A CDK deployment role restricted to `cdk_deploy_github_oidc_subject` and the target account's standard CDK deploy, file publishing, and lookup roles in the primary and secondary regions
  - Outputs `FrontendDeployRoleArn`, `FrontendPreviewDeployRoleArn`, and `CdkDeployRoleArn` when the corresponding roles exist

The API's routes, request and response formats, and restrictions are documented in [API.md](API.md).

## Rollouts

Changes that need manual steps around their deployment, such as copying data or
bootstrapping a region, have a runbook in [docs/rollouts](docs/rollouts/README.md).
Its index records which environments have completed each one. Check it before
deploying to an environment, especially before promoting to prod.

## Multi-region deployments

Setting `secondary_regions` to two regions, such as `["us-east-2", "us-west-2"]`,
turns on the multi-region setup described above. Turning it on needs a CDK
bootstrap in each new region and empty tables; follow
[rollout 001](docs/rollouts/001-multi-region.md). Replicas cannot be added to or
removed from an MRSC table later, so changing `secondary_regions` means emptying
the tables again.

MRSC tables do not support transactions or TTL. Each region reads and writes its
own replica. A region cut off from the other two fails strongly consistent
reads and writes, which fails its health check, but can keep serving stale
eventually consistent list reads to clients that still reach it.

## Prerequisites

- Python 3.12 or newer
- Node.js and the AWS CDK CLI (`npm install -g aws-cdk`)
- Deployments use AWS credentials for the target account and the standard CDK bootstrap in that account's primary and secondary regions.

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
| `secondary_regions` | Optional. Empty or omitted means single-region. For a multi-region deployment, list exactly two other regions: multi-region strongly consistent DynamoDB tables need three. See [Multi-region deployments](#multi-region-deployments) before changing it |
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
Dev runs in `us-east-1`, `us-east-2`, and `us-west-2`; staging and prod run only in `us-east-1`.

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

Before the first workflow run in each environment, use separate administrator
credentials for its account, for example `--profile NAFN-Production`:

1. Bootstrap CDK in the primary region: `cdk bootstrap aws://<account>/<primary_region>`.
   Secondary regions are bootstrapped when they are added; see
   [rollout 001](docs/rollouts/001-multi-region.md).
2. Deploy the OIDC stack: `cdk deploy NAFN-GitHubOidc -c env=<env>`.
3. Set the backend repository's `AWS_ROLE_ARN` for that GitHub environment to
   the stack's `CdkDeployRoleArn` output, and the frontend repository's role
   ARN to `FrontendDeployRoleArn` (`FrontendPreviewDeployRoleArn` in dev).

If a later deployment breaks the role's trust or replaces the role, use separate credentials to restore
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
It requires each API stack's `ApiUrl` output to match the environment's custom
HTTPS API address, such as `https://api.dev.nafn.us`, and its `RegionalApiUrl`
output to match that region's address, such as `https://api-us-east-1.dev.nafn.us`.
For each region, through its regional address, it checks that `/health` reports
the region as healthy, creates a temporary partner and a linked resource, and
checks that the list responses include them. It then checks that `/health` on the
shared address reaches a healthy region, and cleans up the records it created.
List endpoints are eventually consistent,
so each list check retries for a few seconds before failing. It exits nonzero if a check fails.

Because it creates and deletes records, the script only runs against environments listed in `WRITABLE_ENVIRONMENTS` in `post_deployment_tests.py` (currently `dev` and `staging`). It refuses to run if your AWS credentials are for a different account than the environment's, or if the environment shares a stack or API domain with a disallowed environment.

## Local checks

- `node --test tests/frontend_router.test.cjs` tests SPA and preview routing locally
- `python -m unittest discover -s tests` runs the backend and deployment tests
- `cdk synth -c env=dev` generates the dev CloudFormation templates
