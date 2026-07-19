# Optional Demo — Fair Seat Purchase

A minimal FastAPI service exercising the real access patterns and locking strategy from
[`design-document.md`](../design-document.md) against DynamoDB Local.

## Run it

```bash
# 1. Start DynamoDB Local
docker compose -f docker-compose.yml up -d

# 2. Create the table + GSIs and load sample-data/
cd fastapi_demo
pip install -r requirements.txt
python create_table.py

# 3. Start the API
uvicorn main:app --reload
```

Docs at http://localhost:8000/docs.

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/sections/{sectionId}/seats` | Browse the seat map (Query) |
| GET | `/sections/{sectionId}/seats/{seatId}` | View one seat (GetItem) |
| GET | `/sections/{sectionId}/status/{status}` | Admin: seats by status (GSI1) |
| GET | `/users/{userId}/holds` | A user's active holds (GSI2) |
| GET | `/users/{userId}/orders` | A user's order history (GSI2) |
| POST | `/holds` | Hold a seat — conditional `TransactWriteItems` |
| POST | `/purchase` | Confirm purchase — atomic `TransactWriteItems` |
| DELETE | `/holds/{seatId}` | Release a hold explicitly |

## Try the race condition

Open two terminals and fire the same hold request at once:

```bash
curl -X POST localhost:8000/holds -H 'content-type: application/json' \
  -d '{"seatId":"A-101","sectionId":"A","userId":"6001"}' &
curl -X POST localhost:8000/holds -H 'content-type: application/json' \
  -d '{"seatId":"A-101","sectionId":"A","userId":"6002"}' &
wait
```

One request returns `201` with `status: HELD`; the other returns `409 seat is not available` —
DynamoDB's conditional write, not application code, decided the winner.

## `lambda/hold_expiry_cleanup.py`

The production DynamoDB Streams consumer referenced in the design document (§10). Not wired up
in this local demo — DynamoDB Local's TTL sweep and Streams support are limited — but included
to show the actual cleanup logic that would run in AWS.
