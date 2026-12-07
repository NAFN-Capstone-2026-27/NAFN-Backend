# Donation tree MVP

The existing Donorbox campaign remains the payment system. Signed v2 webhooks
update local records; the website polls `GET /ornaments` every 30 seconds while
visible. An hourly Lambda reconciles the campaign through the Donorbox API as a
backup to webhook delivery. No Zapier workflow is needed.

## Event settings

Edit `donation_event.json` to change the campaign, event dates, or ornament
capacity. Current settings are campaign **911521** and November 30,
2026 through January 1, 2027 in **America/Denver**.
The start is inclusive; the end is exclusive. These boundaries convert to
`2026-11-30T07:00:00+00:00` and `2027-01-01T07:00:00+00:00`.

`app.py` supplies these settings to every environment. An environment's
`donation_event` object in `cdk.json` can override them; `{}` disables the event.
Deploy the backend after editing configuration. A new year's event must get a new `event_id`.
After changing an existing window, rerun the import to re-evaluate eligibility.

The display goal is owned by the frontend: edit `fundraisingGoal` in
`src/pages/info/Donate/treeLayout.js` (currently **$100 USD**). The frontend
calculates progress from the API's `totalRaised` value. Goal changes require only
a frontend deployment, not a backend deployment or sync. When migrating from the
backend-provided goal, deploy the updated frontend before removing the backend
field so older frontends continue to work during rollout.

The MVP accepts USD payments only, including successful recurring installments
dated within the window. Other currencies, pending/failed payments, and fully
refunded gifts do not count. Partial refunds subtract from the gross gift;
payment processing fees are not subtracted. Donations through any link to the
configured campaign qualify, not just the website's embedded form.

## Storage and consistency

Both new tables use `eventId` as their partition key, so event reads query the
base table directly with strong consistency instead of using a scan or GSI:

| Table | Sort key | Items |
| --- | --- | --- |
| `NAFN-Donations` | `donationId` | One normalized payment per event and Donorbox donation ID |
| `NAFN-Ornaments` | `ornamentKey` | `DONATION#<donationId>` identities/positions and internal `SLOT#<number>` reservations |

Tables use on-demand billing, recovery, retention on stack deletion, and deletion
protection. Deploy the data stack before the API stack, as the existing app does.
The public Lambda has Query permissions; the webhook and sync writers can change donation data.
No existing partner/resource tables are modified.

Conditional writes prevent older v2 notifications from replacing newer records.
Versions order by event creation timestamp and then numeric event ID. Imports use
the time each API page request started as a snapshot version. Equal-version
retries leave the payment unchanged but complete any missing ornament assignment.

An ornament has an opaque random public ID and a permanent slot. Slot reservations
are never deleted or reassigned during normal processing. Conditional claims allow concurrent donations and
retries to finish without cross-table transactions. When capacity is exhausted,
donations retain an ornament identity with no position and still count toward
progress. The MVP frontend has no separate supporter list, so add matching
frontend coordinates before raising capacity.
Increasing capacity and rerunning the import assigns additional available slots.

Names, visibility, donor count, and totals are derived from stored payments when
read, rather than maintained as counters or duplicated mutable ornament fields.
This avoids stale counters/names after refunds or interrupted webhook processing.
Each qualifying donation gets its own ornament, even when the same donor gives
more than once. Each successful recurring installment within the event window
also gets an ornament. Retries of the same donation ID reuse its existing public
ornament ID and slot; updates to that payment change only its own ornament.
`donorCount` still counts unique donors, not ornaments, and totals count each
qualifying payment once.

Each ornament uses its own donation's custom tree-consent and display-name
answers. A later donation never renames or anonymizes earlier ornaments.
Donorbox's built-in anonymous checkbox remains independent of tree recognition.
Missing tree consent produces an anonymous ornament; with tree consent but no
custom display name, the donor's first name is used. A full refund hides only
that payment's ornament; a partial refund reduces progress but keeps it visible.

Email, address, complete webhook bodies, Donorbox donation/donor IDs, and
individual donor amounts are not returned publicly. Contact details and raw
payloads are not persisted in the donation tables.

A public request queries the payments and ornament identities separately; it is
not a transactional snapshot. A request concurrent with processing can briefly
show a total before its new ornament appears. The next refresh catches up.
Strong event reads and per-request aggregation are deliberately simple for this
small campaign; consider a cached public snapshot if traffic or data grows.

## Switching from donor ornaments to donation ornaments

Use a one-time reset, not a migration or compatibility path. Payment records in
`NAFN-Donations` stay intact. The public API ignores old `DONOR#` records, but
their `SLOT#` reservations still occupy positions until the reset.

1. Temporarily disable the Donorbox webhook endpoint and primary hourly schedule.
   Wait for any in-flight webhook/sync invocations to finish.
2. Deploy the new backend to all configured regions. Verify the webhook endpoint
   and hourly schedule are still disabled before resetting ornaments.
3. In DynamoDB, query **`NAFN-Ornaments`** for the current event partition
   **`eventId = christmas-2026`**. Delete **all items in that partition**, including
   old donor records and slot reservations. Do not delete the table, another
   event's items, or anything in `NAFN-Donations`. Deletion replicates to the other
   regions; do the reset once in the primary region.
4. Invoke the primary sync Lambda with **`{}`**. It reads Donorbox and rebuilds
   one ornament and position per qualifying donation. Names and consent are read
   again from each payment. Public ornament IDs and positions may change once.
5. Re-enable the webhook endpoint and primary hourly schedule. Run the sync once
   more to catch payments made during the reset. This is safe to repeat.

The tree can briefly show no ornaments during this reset. Donorbox still accepts
payments independently; the sync recovers qualifying payments made during the
pause. No new endpoints, DynamoDB tables, migration scripts, or Lambda deletion
permissions are needed.

## Development deployment

The dev environment already references these secret names in `cdk.json`:

| Secret name | JSON keys |
| --- | --- |
| `nafn/dev/donorbox-webhook` | `signatureSecret` |
| `nafn/dev/donorbox-api` | `email`, `apiKey` |

Create them in the dev account **463735866782**, region **us-east-1**, before
deploying. Use real Donorbox values through the AWS console only. Staging and
production are not configured with these references.

Donation tables replicate across the configured regions, and the webhook and
public tree reads work in every region. Only the hourly sync and its API
credentials stay in the primary region.

Before deployment, replicate **only `nafn/dev/donorbox-webhook`** to **us-east-2**
(Ohio) and **us-west-2** (Oregon). In the Secrets Manager console in us-east-1,
open the secret, choose **Replication > Replicate secret**, and add both regions
with their default AWS-managed encryption keys. Wait until both replicas report
successful replication. Secrets Manager keeps the same secret name and propagates
future value updates. Do not create separate webhook endpoints per region or
manually maintain separate signing secrets. Keep `nafn/dev/donorbox-api` only in
us-east-1. For other environments, replicate their webhook secret to every
configured secondary region before enabling webhook delivery.

Secret creation and replication are managed through the AWS console; CDK imports
the regional secrets by name and grants each webhook access to its local copy.
No secret values are read during synthesis or placed in templates.

Open a backend PR targeting `main`, then run the **Deploy backend PR to dev**
GitHub Actions workflow from `main`, with that PR number as `source`.
For a local deployment with dev credentials, use
`cdk deploy --all -c env=dev`. This creates the tables, API handlers, and hourly
schedule together. It updates the shared dev environment.

Open a frontend PR targeting `main` to trigger its automatic preview at
`https://pr-<frontend-PR-number>.dev.nafn.us/donate`. Its `dev` environment's
`API_BASE_URL` variable must point to `https://api.dev.nafn.us`.

## Donorbox setup

1. In campaign 911521, add these custom questions with labels matching the event
   configuration exactly:
   - `May we display your name on our Christmas tree?` - Yes/No selection.
   - `Name to display on your ornament` - optional text.
2. Keep Donorbox's anonymous donation option available. It controls anonymity in
   Donorbox independently of the tree-consent question. A donor can select it
   and still opt into tree recognition under a chosen display name. No form
   changes are required; supporters' individual amounts are never shown on the tree.
3. Register a custom webhook for the target environment's `POST /donations`, for
   example `https://api.dev.nafn.us/donations`. Select **v2**, `donation.created`,
   and `donation.updated`. Use separate endpoints/signing secrets per environment.
4. Store that endpoint's signature secret in AWS Secrets Manager through the
   AWS console, as a JSON field named `signatureSecret`. Never commit or paste
   the secret into source, chat, frontend variables, or command output.
5. Set the environment's `donorbox_signature_secret_name` in `cdk.json` to the
   secret's name, then deploy the backend. Only the secret name is stored in
   Lambda configuration. The webhook reads its value at runtime with a scoped
   IAM grant and caches it for up to five minutes per warm execution environment.
   Rotation takes effect on the next cache refresh without redeployment.
6. Verify a signed donation event in development before configuring production.
   Check that one payment produces one ornament and delivery retries keep its
   position. A separate payment from the same donor must get another ornament.
   The shared hostname can route to any healthy region, so all regional signing
   secret replicas must be ready before enabling the endpoint. If replacing the
   old primary-only endpoint, store the new endpoint's signing secret in the
   primary secret and allow replication/cache refresh before enabling it.

Without a signature secret the webhook fails closed with 503. It never falls
back to accepting unsigned requests. A missing/invalid signature returns 401;
signed invalid v2 data returns 400. The signature covers the exact original body
and timestamp. Requests more than 60 seconds old or in the future are rejected.
Database failures propagate as 5xx; an operator can rerun the import for recovery.

Donorbox usually dispatches webhooks promptly, but documents delays of up to
approximately an hour at peak processing times. The public page adds up to one
polling interval. Do not promise immediate ornament placement.

References: [webhook setup and payloads](https://donorbox.zendesk.com/hc/en-us/articles/4733681068820-Custom-Webhooks),
[signature verification](https://donorbox.zendesk.com/hc/en-us/articles/17982194843028-Verify-Donorbox-webhook-notifications),
[API and filters](https://github.com/donorbox/donorbox-api).

## Initial import, hourly sync, and manual recovery

The `sync_donations.handler` Lambda is both the initial importer and hourly
reconciliation job. There is no separate import script or public sync route.
It uses the same normalization, conditional writes, and slot allocation as the
webhook. It fetches the complete campaign in pages of 100 so date corrections
and refunds on known records can be repaired. Historical out-of-window gifts
are not newly imported. Rerunning does not duplicate gifts or ornament slots.

1. In the target AWS account/region, create a separate Secrets Manager secret
   through the console with JSON string fields `email` (Donorbox organization
   login email) and `apiKey` (API key). Use the standard AWS-managed encryption
   key; a custom KMS key would also need an explicit decrypt grant.
2. Set `donorbox_api_secret_name` in that environment's `cdk.json` configuration
   to the secret name and deploy. The sync Lambda can read this API secret;
   the webhook can read only its own signing secret. Values never enter the
   synthesized template or Lambda environment. Runtime values are cached for
   up to five minutes; failed refreshes propagate rather than use expired values.
3. Deployment enables an EventBridge Scheduler **rate of one hour** when both
   the event and API secret name are configured. Otherwise the schedule is
   disabled. The sync uses a two-minute timeout for this low-volume campaign.
   Scheduler delivery and Lambda execution each allow two retries, with a
   one-hour maximum event age.
4. For the initial import, open the function named by the stack's
   `DonationSyncFunctionName` output in the AWS Lambda console and invoke it with
   a test event containing **`{}`**. This immediately performs the same work as
   a scheduled run. No credentials belong in the event. The event must be a
   plain object, not the HTTP API test format.

Alternatively, invoke it through the CLI using the target environment's profile:

```bash
aws lambda invoke --function-name <DonationSyncFunctionName-output> \
  --invocation-type RequestResponse --cli-binary-format raw-in-base64-out \
  --payload '{}' /tmp/donation-sync-result.json
```

Check the CLI response for `FunctionError` and inspect the result file. A
`status: complete` response includes per-invocation page and record counts.
Every run starts at page one. Execution failures are retried for asynchronous
runs; a failed synchronous console/CLI run can be invoked again safely.
The schedule keeps running after the event window to catch later refunds.

For regional verification, read `/ornaments` through each of
`https://api-us-east-1.dev.nafn.us`, `https://api-us-east-2.dev.nafn.us`, and
`https://api-us-west-2.dev.nafn.us` after a donation. Inspect each regional
webhook Lambda's environment for `DONORBOX_SIGNATURE_SECRET_ID`; only the primary
sync Lambda should have `DONORBOX_API_SECRET_ID` and an enabled hourly schedule.
Unsigned POST requests should return 401 from every regional `/donations` route.
This checks regional wiring; an end-to-end failover test also requires a valid
signed event reaching a secondary region while the primary is unavailable.

No failure alarms or notification infrastructure are included. Lambda logs and
invocation errors remain available for manual investigation. After import, verify
`GET /ornaments`, then make a test donation and check the webhook updates the same
records. Confirm that running the sync again preserves totals and ornament IDs.

## Local checks

```bash
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m unittest discover -s tests
.venv/bin/ruff check .
.venv/bin/ruff format --check .
cdk synth -c env=dev --output /tmp/nafn-donation-tree-synth
```

Donation tests use Moto with isolated in-memory tables and test-only signatures;
they make no live AWS or Donorbox requests. Coverage includes replay rejection,
runtime cache refresh, paginated sync, duplicate/stale
delivery, date boundaries, refunds, privacy, concurrent slot
claims, overflow, and partial-write recovery.

For an optional reproducible IAM analysis of the new SDK calls:

```bash
uvx iam-policy-autopilot@latest generate-policies \
  NAFNBackend/BackendInfrastructure/lambda/donations.py \
  --region us-east-1 --account 463735866782 --service-hints dynamodb --pretty
```

Use the selected environment's account when reviewing grants. The CDK grants
are scoped to the two exact table ARNs; no wildcard table writes are granted.
