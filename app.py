#!/usr/bin/env python3

import json
from pathlib import Path

from aws_cdk import App, Environment

from NAFNBackend.BackendInfrastructure.api_stack import NafnApiStack
from NAFNBackend.BackendInfrastructure.data_stack import NafnDataStack
from NAFNBackend.DeploymentInfrastructure.github_oidc_stack import GitHubOidcStack
from NAFNBackend.FrontendInfrastructure.frontend_stack import FrontendStack

app = App()

environment_name = app.node.try_get_context("env")

if not environment_name:
    raise ValueError("Environment must be specified.Example: cdk deploy -c env=dev")

environments = app.node.try_get_context("environments")

if environment_name not in environments:
    raise ValueError(f"Unknown environment: {environment_name}")

config = environments[environment_name]

# Intentionally errors if doesn't exist
account = config["account"]
primary_region = config["primary_region"]
secondary_regions = config.get("secondary_regions", [])
# Multi-region strongly consistent DynamoDB tables need exactly three regions.
if secondary_regions and (
    len(secondary_regions) != 2 or len({primary_region, *secondary_regions}) != 3
):
    raise ValueError(
        "secondary_regions must be empty or list two regions that differ from "
        "each other and from primary_region."
    )
# TODO: These parameters should be tied to the account and region.
cert_arn = config["certificate_arn"]
hosted_zone_id = config["hosted_zone_id"]
hosted_zone_name = config["hosted_zone_name"]
domain_name = config["domain_name"]
project_name = config["project_name"]
frontend_preview_github_oidc_subject = config.get(
    "frontend_preview_github_oidc_subject"
)

env = Environment(account=account, region=primary_region)

FrontendStack(
    app,
    f"{project_name}-Frontend",
    environment_name=environment_name,
    cert_arn=cert_arn,
    hosted_zone_id=hosted_zone_id,
    hosted_zone_name=hosted_zone_name,
    domain_name=domain_name,
    env=env,
    enable_previews=bool(frontend_preview_github_oidc_subject),
)

data_stack = NafnDataStack(
    app, f"{project_name}-Data", replica_regions=secondary_regions, env=env
)

GitHubOidcStack(
    app,
    f"{project_name}-GitHubOidc",
    env,
    environment_name=environment_name,
    frontend_bucket_name=domain_name,
    frontend_github_oidc_subject=config.get("frontend_github_oidc_subject"),
    frontend_preview_github_oidc_subject=frontend_preview_github_oidc_subject,
    cdk_deploy_github_oidc_subject=config.get("cdk_deploy_github_oidc_subject"),
    deploy_regions=[primary_region, *secondary_regions],
)

for region in [primary_region, *secondary_regions]:
    api_stack = NafnApiStack(
        app,
        f"{project_name}-Api-{region}",
        domain_name=domain_name,
        hosted_zone_id=hosted_zone_id,
        hosted_zone_name=hosted_zone_name,
        cors_allow_origins=config.get("cors_allow_origins"),
        donation_event=config.get(
            "donation_event",
            json.loads((Path(__file__).parent / "donation_event.json").read_text()),
        ),
        # Keep Donorbox writes and the hourly job in the primary region.
        donorbox_signature_secret_name=(
            config.get("donorbox_signature_secret_name")
            if region == primary_region
            else None
        ),
        donorbox_api_secret_name=(
            config.get("donorbox_api_secret_name") if region == primary_region else None
        ),
        enable_health_check=bool(secondary_regions),
        env=Environment(account=account, region=region),
    )
    # The API finds the tables by name rather than through stack outputs, so
    # declare the dependency to deploy the tables and their replicas first.
    api_stack.add_stack_dependency(data_stack)

app.synth()
