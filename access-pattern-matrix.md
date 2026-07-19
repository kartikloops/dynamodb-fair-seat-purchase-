# Access Pattern Matrix — The Fair Seat Purchase

Table name: `FairSeatPurchase`. All patterns are served by `Query` or `GetItem`/`UpdateItem`/`TransactWriteItems`. **No `Scan` appears anywhere in this system.**

| # | Access Pattern | Table / Index | Key Condition | Filter / Notes | Operation |
|---|---|---|---|---|---|
| 1 | Get event details | Base table | `PK = EVENT#<eventId>` AND `SK = EVENT#<eventId>` | — | `GetItem` |
| 2 | List all sections for an event | Base table | `PK = EVENT#<eventId>` AND `begins_with(SK, "SECTION#")` | — | `Query` |
| 3 | Browse all seats in a section (seat map) | Base table | `PK = SECTION#<sectionId>` AND `begins_with(SK, "SEAT#")` | — | `Query` |
| 4 | View a single seat's current status | Base table | `PK = SECTION#<sectionId>` AND `SK = SEAT#<seatId>` | — | `GetItem` |
| 5 | Hold a seat (optimistic lock) | Base table | `PK = SECTION#<sectionId>`, `SK = SEAT#<seatId>` | `ConditionExpression: attribute_not_exists(PK) OR #status = :available` | `UpdateItem` |
| 6 | Record the hold (for TTL cleanup + "my holds") | Base table | `PK = USER#<userId>`, `SK = HOLD#<seatId>` | `ConditionExpression: attribute_not_exists(PK)` (no duplicate hold) | `PutItem` (as part of the same `TransactWriteItems` as #5) |
| 7 | Get a user's currently held seats | GSI2 – `UserActivityIndex` | `GSI2PK = USER#<userId>` AND `begins_with(GSI2SK, "HOLD#")` | — | `Query` |
| 8 | Get a user's past & pending orders | GSI2 – `UserActivityIndex` | `GSI2PK = USER#<userId>` AND `begins_with(GSI2SK, "ORDER#")` | Naturally time-ordered because `GSI2SK` embeds an ISO-8601 timestamp | `Query` |
| 9 | Release a hold explicitly (user cancels / payment declined) | Base table | Seat: `PK=SECTION#<sectionId>`, `SK=SEAT#<seatId>`; Hold: `PK=USER#<userId>`, `SK=HOLD#<seatId>` | Seat `ConditionExpression: #status = :held AND heldBy = :userId`; Hold `ConditionExpression: attribute_exists(PK)` | `TransactWriteItems` (Update + Delete) |
| 10 | Confirm purchase (payment succeeded) | Base table | Seat: `PK=SECTION#<sectionId>`, `SK=SEAT#<seatId>`; Hold: `PK=USER#<userId>`, `SK=HOLD#<seatId>`; Order: `PK=USER#<userId>`, `SK=ORDER#<orderId>` | Seat `ConditionExpression: #status = :held AND heldBy = :userId`; Hold `ConditionExpression: attribute_exists(PK)`; Order `ConditionExpression: attribute_not_exists(PK)` (idempotency) | `TransactWriteItems` (Update + Delete + Put) |
| 11 | Automatic hold expiry release (no payment within 15 min) | DynamoDB Streams on Hold TTL delete → Lambda | Stream record gives `PK=USER#<userId>`, `SK=HOLD#<seatId>` | Lambda issues `UpdateItem` on the seat with `ConditionExpression: #status = :held AND heldBy = :userId` (no-op / conditional-check-failure swallowed if seat was already sold or re-held) | `UpdateItem` (via Lambda) |
| 12 | Admin: view all AVAILABLE seats in a section | GSI1 – `SectionStatusIndex` | `GSI1PK = SECTION#<sectionId>#STATUS#AVAILABLE` | — | `Query` |
| 13 | Admin: view all HELD seats in a section (fraud/monitoring) | GSI1 – `SectionStatusIndex` | `GSI1PK = SECTION#<sectionId>#STATUS#HELD` | — | `Query` |
| 14 | Admin: view all SOLD seats in a section (revenue/inventory) | GSI1 – `SectionStatusIndex` | `GSI1PK = SECTION#<sectionId>#STATUS#SOLD` | — | `Query` |
| 15 | Admin: count remaining inventory per section | GSI1 – `SectionStatusIndex` | `GSI1PK = SECTION#<sectionId>#STATUS#AVAILABLE`, `Select: COUNT` | — | `Query` |
| 16 | Get a user's profile | Base table | `PK = USER#<userId>` AND `SK = PROFILE` | — | `GetItem` |
| 17 | Idempotent re-submit of a purchase request | Base table | `PK = USER#<userId>`, `SK = ORDER#<orderId>` (client-generated idempotency key) | `ConditionExpression: attribute_not_exists(PK)` inside the transaction (pattern #10) causes retries to safely no-op | `TransactWriteItems` |

## Index summary

| Index | Partition Key | Sort Key | Projection | Type | Purpose |
|---|---|---|---|---|---|
| Base table | `PK` | `SK` | — | — | Entity storage, hierarchical browse (event→section→seat), user's own holds/orders by prefix |
| `SectionStatusIndex` (GSI1) | `GSI1PK` (`SECTION#<id>#STATUS#<status>`) | `GSI1SK` (`SEAT#<seatId>`) | `ALL` | Sparse — only present on Seat items | Admin/ops dashboards without scanning; naturally sparse since only seats carry it |
| `UserActivityIndex` (GSI2) | `GSI2PK` (`USER#<userId>`) | `GSI2SK` (`<TYPE>#<ISO-timestamp>`) | `ALL` | Sparse — only present on Hold and Order items | "My holds" / "My orders" time-ordered without a table scan |

Every pattern above resolves to a single `Query`/`GetItem` against one partition, or a single `TransactWriteItems` call touching at most 3 items in 2 partitions — nothing here requires a `Scan`, an application-side join, or a distributed lock service.
