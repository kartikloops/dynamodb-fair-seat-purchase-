# DynamoDB Fair Seat Purchase

**AWS Builder Center — DynamoDB Football Data Modeling Challenge, Challenge 2**
*"100,000 seats. Hundreds of fans clicking buy at the same instant. Every seat must be sold exactly once."*

## The problem

Fans exit the virtual waiting room (Challenge 1) onto a live seat map for a 100,000-seat stadium.
This repo designs and implements the inventory control and concurrency-control system that
guarantees a seat is never sold twice, models the full lifecycle
(browse → select → hold → pay → confirm), and holds up under extreme concurrency —
using nothing but DynamoDB's native conditional writes and transactions, no external lock service.

## Repository structure

```
README.md                      you are here
design-document.md             full write-up: requirements, data model, locking strategy,
                                failure handling, scaling & cost analysis, trade-offs
access-pattern-matrix.md       every access pattern -> table/index, key condition, operation
architecture/
  architecture.md              system architecture (mermaid)
  sequence-diagrams.md         happy path, contention, payment failure, TTL expiry (mermaid)
nosql-workbench/
  FairSeatPurchase.json        NoSQL Workbench data model export (table + 2 GSIs + sample data)
sample-data/
  stadium.json                 Event / Section / Seat items
  users.json                   User items
  reservations.json            Hold / Order items
optional-demo/
  docker-compose.yml           DynamoDB Local
  fastapi_demo/                FastAPI app implementing hold / purchase / release / browse
  lambda/hold_expiry_cleanup.py  production TTL-expiry cleanup consumer (Streams-triggered)
```

## Start here

1. [`access-pattern-matrix.md`](./access-pattern-matrix.md) — what the system needs to do, and exactly how each request is served.
2. [`design-document.md`](./design-document.md) — why the table looks the way it does, especially §9 (locking strategy) and §11 (preventing double-selling), which are the heart of this challenge.
3. [`architecture/`](./architecture) — diagrams for the system and the four key flows.
4. [`nosql-workbench/FairSeatPurchase.json`](./nosql-workbench/FairSeatPurchase.json) — importable into NoSQL Workbench.
5. [`optional-demo/`](./optional-demo) — run it and race two `curl` requests against the same seat to watch the conditional write pick exactly one winner.

## The core idea in one paragraph

One table, `FairSeatPurchase`. Seats live under `PK = SECTION#<id>`, holds and orders live under
`PK = USER#<id>`. There is no lock table and no distributed mutex: acquiring a seat is a single
`UpdateItem` with `ConditionExpression: status = AVAILABLE` — DynamoDB serializes concurrent
writes to the same item natively, so of 300 simultaneous "buy" clicks on one seat, exactly one
succeeds and 299 fail fast with `ConditionalCheckFailedException`. Confirming a purchase touches
three items (seat, hold, order) atomically via `TransactWriteItems`. Abandoned holds expire via
TTL on the Hold item, and a DynamoDB Streams consumer releases the seat back to `AVAILABLE` when
that TTL delete fires. Two sparse GSIs (`SectionStatusIndex`, `UserActivityIndex`) serve admin and
"my activity" queries without ever touching a `Scan`.

## Submission checklist

- [x] NoSQL Workbench export — `nosql-workbench/FairSeatPurchase.json`
- [x] Design document — `design-document.md`
- [x] Access pattern matrix — `access-pattern-matrix.md`
- [x] Sample data — `sample-data/`
- [x] Architecture + sequence diagrams — `architecture/`
- [x] Optional working demo — `optional-demo/`
