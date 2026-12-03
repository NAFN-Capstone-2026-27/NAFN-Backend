# 001: EIN reservations

#30 added the `PartnerEinReservations` table, and #31 made partner creation
claim an EIN there before writing the partner. The API now treats the table as
the record of which EINs are taken, so every partner that already had an EIN
needs a matching reservation. Otherwise a second partner could be created with
the same EIN.

## Status

| Environment | Status | Date | Notes |
| --- | --- | --- | --- |
| Dev | ✅ | 2026-12-02 | Deployed with #31. Whether existing EINs were backfilled was not recorded |
| Staging | ✅ | 2026-12-02 | Deployed with #31. The tables held only test data |
| Prod | ☐ | | |

## Before you start

- Rollout 000.
- API clients must send an `Idempotency-Key` header (a UUIDv4) with partner
  submissions that include an EIN. Requests without one are rejected with 400.
  Coordinate the frontend change before deploying.
- Partner creation must be paused while existing EINs are backfilled.

## Steps

1. Check whether any existing partner has an EIN. If none does, there is
   nothing to backfill: deploy and skip to **Verify**.
2. Otherwise pause partner creation, for example by disabling the frontend
   form, and deploy.
3. For every partner with an EIN, write one reservation item:
   - `ein`: the EIN with its dash removed, so `12-3456789` becomes `123456789`
   - `partnerId`: the existing partner's ID
   - no `requestId` or `payloadHash`

   Write each one with a condition that the `ein` does not exist yet. A
   condition failure means two partners share an EIN; resolve that by hand
   before continuing. There is no script for this yet.
4. Check that the number of reservations equals the number of partners with an
   EIN, then resume partner creation.

In prod, do this together with rollout 002: the reservations are copied with
the rest of the data, so the backfill can run against the old tables before
step 3 of 002 or against the new tables after step 5 of 002.

## Verify

Submitting a partner with an EIN that is already taken returns 409.

## If something fails

Reservations are separate items, so a partial backfill can be finished by
rerunning it. Writes with the not-exists condition skip reservations that
already exist.
