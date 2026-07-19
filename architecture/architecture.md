# Architecture — The Fair Seat Purchase

```mermaid
flowchart TD
    Fans["Fans (post-waiting-room)"] --> CF[CloudFront]
    CF --> APIGW[API Gateway]
    APIGW --> L1["Lambda: seat-map / hold / purchase / release"]
    L1 -->|GetItem / Query / UpdateItem / TransactWriteItems| DDB[("DynamoDB\nFairSeatPurchase\n(on-demand)")]
    DDB -->|Streams: TTL REMOVE events| L2["Lambda: hold-expiry-cleanup"]
    L2 -->|conditional UpdateItem: release seat| DDB
    DDB -->|Streams: SOLD / status changes| L3["Lambda: notifications"]
    L3 --> SNS[SNS / WebSocket: order confirmed]
    SNS --> Fans

    Admin["Admin dashboard"] --> APIGW
    L1 -->|Query GSI1 SectionStatusIndex| DDB

    subgraph Observability
        CW[CloudWatch Contributor Insights]
    end
    DDB -.-> CW
```

## Component notes

- **CloudFront + API Gateway**: absorbs and caches static seat-map assets; API Gateway fronts the Lambda handlers with per-route throttling so a burst on `/purchase` can't starve `/seats` reads.
- **Lambda (seat-map / hold / purchase / release)**: stateless request handlers. Hold and purchase/release use `UpdateItem`/`TransactWriteItems` with `ConditionExpression`s as described in the design document — no application-level locking, no queueing.
- **DynamoDB `FairSeatPurchase`**: single table, on-demand capacity, TTL enabled on Hold items' `expiresAt`, Streams enabled (`NEW_AND_OLD_IMAGES`).
- **Streams → Lambda (hold-expiry-cleanup)**: reacts only to TTL-driven `REMOVE` events, conditionally flips an expired seat back to `AVAILABLE`.
- **Streams → Lambda (notifications)**: reacts to seat status transitions to push order confirmations to fans in real time.
- **Admin dashboard**: reads exclusively via GSI1 (`SectionStatusIndex`), fully isolated from the write-heavy purchase path.
