# Design Document — The Fair Seat Purchase

DynamoDB Football Data Modeling Challenge, Challenge 2 (Jul 17–24, 2026)

## 1. Problem Statement

Fans exit the virtual waiting room (Challenge 1) and land on a live seat map for a 100,000-seat stadium. Hundreds of users can click "buy" on the same seat within milliseconds. The system must guarantee that every seat is sold **exactly once** — no double-sells, no lost holds, no permanently stuck inventory — while still serving a browsable seat map to hundreds of thousands of concurrent readers.

## 2. Functional Requirements

- Browse sections and seats, including live status (`AVAILABLE` / `HELD` / `SOLD`).
- Place a temporary hold on a seat while the user pays (15-minute window).
- Confirm a purchase, converting a hold into a permanent, immutable order.
- Release a hold explicitly (user cancels, payment declines) or automatically (timeout).
- Let a user see their own active holds and order history.
- Let admins see real-time inventory breakdown per section (available / held / sold) without impacting the customer-facing read/write path.

## 3. Non-Functional Requirements

- **Correctness over throughput**: a seat sold twice is a worse outcome than a seat that briefly shows `AVAILABLE` when it is actually gone. The design is optimized to make double-selling structurally impossible, not merely unlikely.
- **No hot partitions**: 100,000 seats and 500,000 users must spread write and read load across many partitions; only the specific seat under contention should ever see concurrent writes.
- **Millisecond reads** for the seat map, even during a "hundreds of clicks in the same second" burst on one popular seat.
- **Self-healing inventory**: an abandoned hold must return its seat to `AVAILABLE` without human intervention or a polling job.

## 4. Access Patterns

See [`access-pattern-matrix.md`](./access-pattern-matrix.md) for the full mapping. In short: browse-by-hierarchy (event → section → seat), point lookups by seat, point lookups by user, and two narrow admin/status queries — nothing that requires scanning the table.

## 5. Data Model

Single table, `FairSeatPurchase`, generic `PK` / `SK` (both String).

| Entity | PK | SK | Notes |
|---|---|---|---|
| Event | `EVENT#<eventId>` | `EVENT#<eventId>` | Root metadata |
| Section | `EVENT#<eventId>` | `SECTION#<sectionId>` | Child of event |
| Seat | `SECTION#<sectionId>` | `SEAT#<seatId>` | The contested resource |
| Hold | `USER#<userId>` | `HOLD#<seatId>` | TTL attribute `expiresAt`; drives cleanup |
| Order | `USER#<userId>` | `ORDER#<orderId>` | Immutable once written; `orderId` is a client-generated idempotency key |
| User | `USER#<userId>` | `PROFILE` | Fan profile |

**Why not one item type per table?** Six tiny tables would mean six round trips (and no way to make the purchase step atomic without cross-table transactions anyway, which DynamoDB supports but which cost the same as single-table transactions while losing the free hierarchical `Query`s that single-table design gives us for browsing sections/seats).

## 6. Key Schema Rationale

- **`SECTION#<sectionId>` as the seat partition key** spreads 100,000 seats across (in this event) dozens of sections. A contested seat only ever creates write pressure on its own item, not on its whole section — DynamoDB throttling is per-item-key for conditional writes, not per-partition, so even a "everyone wants row A101" pile-on doesn't starve other seats in section A.
- **`USER#<userId>` as the hold/order partition key** spreads 500,000 users' activity independently of seat hotness, and gives us "all of this user's stuff" for free via `begins_with(SK, ...)`.
- **`orderId` as a client-supplied idempotency key** (e.g., a UUID generated client-side at "confirm" click) means a retried purchase request (double-click, client timeout-and-retry) lands on the same `PK`/`SK` and is rejected by the `attribute_not_exists(PK)` condition instead of double-charging or double-writing.

## 7. GSIs and Their Purpose

### GSI1 — `SectionStatusIndex`
`GSI1PK = SECTION#<sectionId>#STATUS#<status>`, `GSI1SK = SEAT#<seatId>`

Present **only on Seat items** (sparse index). Lets ops/admin dashboards answer "show me every AVAILABLE/HELD/SOLD seat in section A" with a single `Query`, and "how many seats are left" with `Select: COUNT`, instead of scanning 100,000 items and filtering client-side. Because `GSI1PK` is rewritten every time status changes (part of the same conditional `UpdateItem`), the index is always consistent with the seat's real state (eventually, within GSI propagation latency — acceptable for an admin dashboard, never used for the purchase decision itself).

### GSI2 — `UserActivityIndex`
`GSI2PK = USER#<userId>`, `GSI2SK = HOLD#<isoTimestamp>` or `ORDER#<isoTimestamp>`

Present only on Hold and Order items. Serves "my holds" and "my order history," pre-sorted by time for free — no client-side sorting, no secondary lookup.

We deliberately did **not** add a GSI to find "who currently holds seat X" from the seat side — the seat item itself carries `heldBy` and `holdExpiresAt` denormalized directly on it (see §8), so that check is a `GetItem`/conditional `UpdateItem` on the seat, not a fan-out query.

## 8. Seat Lifecycle

```
AVAILABLE --(hold, conditional)--> HELD --(purchase, transactional)--> SOLD
    ^                                 |
    |___________(release / TTL expiry, conditional)___________|
```

The seat item stores `status`, and while `HELD` also stores `heldBy` (userId) and `holdExpiresAt`. These are cleared when the seat returns to `AVAILABLE`. `SOLD` is terminal — no transition leaves `SOLD`.

## 9. Distributed Locking Strategy

We do **not** use a lock service, Redis mutex, or DynamoDB "lock table" pattern. We use DynamoDB's native **conditional write** as an optimistic-concurrency lock:

```
UpdateItem
  Key: { PK: SECTION#A, SK: SEAT#A101 }
  UpdateExpression: SET #status = :held, heldBy = :user, holdExpiresAt = :ttl,
                         GSI1PK = :newGsi1pk
  ConditionExpression: #status = :available
```

If 300 users click "hold" on seat A101 in the same millisecond, DynamoDB serializes the writes at the storage-partition level (it always did — every write to an item is internally sequential); exactly one `UpdateItem` sees `status = AVAILABLE` and succeeds, the other 299 get `ConditionalCheckFailedException` synchronously and immediately, in single-digit milliseconds, with no retry storm, no queueing, no external coordinator.

**Why this beats a centralized lock (e.g., a Redis `SETNX` mutex or a dedicated "locks" table with acquire/release semantics):**
- No separate infrastructure to run, monitor, or fail over.
- No lock can be "held" and forgotten — there's no lock object at all, just item state, so there's nothing to leak except the seat staying `HELD`, which TTL already handles (§10).
- No network round-trip to acquire before you even attempt the real write — the "acquire" and the "mutate" are the same atomic operation.
- Losers fail fast with a typed exception instead of blocking on a lock queue, which is exactly the UX we want ("sorry, already taken" beats a spinner).

The purchase confirmation step needs **more than one item** to change atomically (seat → SOLD, hold → deleted, order → created), so that step uses `TransactWriteItems`, DynamoDB's ACID multi-item primitive — still no external lock manager, just a slightly heavier native primitive reserved for the one step that actually needs cross-item atomicity.

## 10. Hold Expiration & Failure Handling

- Hold items carry a TTL attribute `expiresAt` (epoch seconds, now + 15 min).
- DynamoDB's background TTL sweep deletes expired Hold items (typically within minutes of expiry — TTL is best-effort, not a real-time SLA, which is fine for this use case; a 15-minute hold expiring at 15:00–15:05 real time is an acceptable slop, and see §14 for how we bound the worst case).
- **DynamoDB Streams** on the table is configured with `NEW_AND_OLD_IMAGES`. A Lambda consumer filters for `REMOVE` events where `userIdentity.type == "Service"` (i.e., a TTL-driven delete, not a user-initiated `DeleteItem` — those are already handled synchronously inside the release/purchase transactions and would otherwise cause the Lambda to redundantly re-check an already-`SOLD` seat, which the condition below simply no-ops on).
- The Lambda issues: `UpdateItem` on the seat with `ConditionExpression: #status = :held AND heldBy = :expiredUser`. If the seat is still `HELD` by that exact user, it flips back to `AVAILABLE`. If the seat was already released explicitly or (impossible under this design, but defensively handled) re-held by someone else, the condition fails harmlessly and the Lambda logs and exits — this is the same optimistic-concurrency principle applied to cleanup, so cleanup can never clobber a newer, valid state.

**Payment failure path**: identical to explicit release — `TransactWriteItems` (Update seat → AVAILABLE, Delete hold), triggered synchronously by the payment webhook/callback rather than waiting for TTL. This is the common case in practice (most abandoned checkouts fail fast, not via timeout) and gives the seat back to inventory in milliseconds instead of minutes.

## 11. Preventing Double-Selling

Two buyers, same seat, same instant:
1. Both send `UpdateItem` with `ConditionExpression: status = AVAILABLE`.
2. DynamoDB serializes writes to a single item; one succeeds, one gets `ConditionalCheckFailedException`.
3. The loser's client shows "seat just taken, pick another" — no retry-on-the-same-seat, since retrying the same conditional write against a now-`HELD` seat will simply fail again (correctly).

**Idempotency**: the `ORDER#<orderId>` sort key combined with `attribute_not_exists(PK)` inside the purchase transaction means a client that times out and retries the same purchase request (same idempotency key) cannot create two orders or double-decrement inventory — the retry either succeeds once genuinely, or fails harmlessly against an already-completed order.

**Eventual consistency considerations**: GSI1/GSI2 are eventually consistent by nature (propagation typically <1s). We never make a purchase-path decision by reading a GSI — the buy/hold path always reads and conditionally writes the base-table seat item directly (strongly consistent `GetItem`/`UpdateItem`). GSIs are used exclusively for admin/analytics reads where a sub-second staleness window is irrelevant.

## 12. Scaling Analysis

- **No scans, anywhere.** Every access pattern in §4 is a `Query` on a known partition key or a `GetItem`/`UpdateItem` on a known key — cost and latency are flat regardless of table size.
- **Partition key distribution**: seats spread across ~dozens of `SECTION#<id>` partitions; users spread across 500,000 `USER#<id>` partitions. No single partition key is shared by more than one seat's worth of write contention at a time.
- **Write contention is bounded to the single contested item.** DynamoDB's per-item internal sequencing means a hot seat throttles conditional-write losers on *that item only*; it never throttles unrelated `GetItem`s on other seats in the same section, because DynamoDB's throughput allocation (with on-demand + adaptive capacity) isolates hot keys rather than degrading the whole partition.
- **Read-heavy seat map traffic** (hundreds of thousands of fans browsing) is served by `Query`s on `SECTION#<id>`, which DynamoDB can scale near-linearly by adding partitions — since sections are a natural, pre-existing shard boundary, no artificial write-sharding is needed on the read side (unlike Challenge 1's waiting room, this workload isn't a single hot key).

## 13. Cost Considerations

- **On-demand capacity mode** for the launch week — spiky, hard-to-forecast traffic (ticket on-sale) is exactly what on-demand is priced for; provisioned capacity would mean either paying for peak 24/7 or under-provisioning and throttling real buyers.
- **Sparse GSIs** (GSI1 only on Seat items, GSI2 only on Hold/Order items) mean we pay GSI storage/throughput only for items that actually need the index, not for User/Event/Section items that never appear there.
- **TTL deletes are free** — no write capacity is consumed for TTL-driven deletions, so expired holds cost nothing to clean up beyond the one downstream Lambda invocation.
- **`TransactWriteItems` used exactly once** (purchase confirmation) where multi-item atomicity is a genuine business requirement; the release path also uses it (2 items) since a seat released without its hold record deleted, or vice versa, is a real correctness bug. Everywhere else (holds, reads, admin queries) uses single-item operations, which are roughly half the cost of transactional writes (transactions consume 2x the capacity of the equivalent non-transactional operation).
- No provisioned Auto Scaling policies to tune for this table — on-demand mode already scales instantaneously up to the traffic; adaptive capacity handles any residual per-partition imbalance without operator intervention.

## 14. Trade-offs

- **TTL is best-effort (up to ~48 min documented worst case in rare situations, typically under a few minutes)** rather than exact-to-the-second. We accept this because the business requirement is "release abandoned holds reasonably promptly," not "release at exactly T+15:00.000." If a tighter SLA were required, an EventBridge Scheduler one-shot timer per hold (created alongside the hold, cancelled on purchase/release) would give sub-second precision at the cost of an extra API call and a scheduler resource per hold — we judged that complexity unjustified for a "worst case a seat sits idle a few extra minutes" outcome.
- **Denormalizing `heldBy`/`holdExpiresAt` onto the seat item** (rather than only in the Hold item) means the seat item, the hottest-contended item in the whole system, carries a couple of extra attributes that must be kept in sync. We accept this because it lets the hold-acquisition path be a single conditional `UpdateItem` instead of a `TransactWriteItems` — cheaper and lower-latency exactly where contention is highest, at the cost of one extra field to keep consistent (which the transaction in §9/§10 already guarantees).
- **Sections, not individual seats, are the partition boundary for browsing.** A section with an unusually large seat count (e.g., a 5,000-seat general-admission "section") would have a larger-than-average partition. Acceptable at this event's scale (100,000 seats / dozens of sections ≈ low thousands of seats per section, well within a single partition's practical item-count and 10GB soft limits), but a future stadium with far larger sections might need to shard by `SECTION#<id>#<subrange>`.

## 15. Future Improvements

- Push admin inventory counts (§7, GSI1) into a **DynamoDB Streams → aggregator** that maintains running counters in a small separate item, so "seats remaining" for the public-facing seat map doesn't even need a `Query`+`COUNT` — just a `GetItem`.
- Add **CloudWatch Contributor Insights** on the base table to automatically surface which seat items are experiencing the most `ConditionalCheckFailedException`s in real time — useful operational signal during an on-sale spike, distinct from a correctness need.
- If a future event needs harder real-time hold expiry, replace the TTL+Streams cleanup with **EventBridge Scheduler** one-shot per-hold timers, trading a small amount of extra cost/complexity for tighter timing guarantees.
