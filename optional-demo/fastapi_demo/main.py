"""
Fair Seat Purchase demo API.

Demonstrates the core DynamoDB access patterns from the design document:
  - browsing a section's seat map (Query)
  - holding a seat with optimistic-concurrency locking (conditional UpdateItem)
  - confirming a purchase atomically (TransactWriteItems)
  - releasing a hold, e.g. on payment failure (TransactWriteItems)

Run against DynamoDB Local:
    docker compose -f ../docker-compose.yml up -d
    python create_table.py
    uvicorn main:app --reload
"""
import time
import uuid
from datetime import datetime, timezone

from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from db import client, table

app = FastAPI(title="Fair Seat Purchase Demo")

HOLD_TTL_SECONDS = 15 * 60


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class HoldRequest(BaseModel):
    seatId: str
    sectionId: str
    userId: str


class ReleaseRequest(BaseModel):
    seatId: str
    sectionId: str
    userId: str


class PurchaseRequest(BaseModel):
    seatId: str
    sectionId: str
    userId: str
    orderId: str
    amount: int


@app.get("/sections/{section_id}/seats")
def get_seats(section_id: str):
    resp = table.query(
        KeyConditionExpression=Key("PK").eq(f"SECTION#{section_id}")
        & Key("SK").begins_with("SEAT#")
    )
    return resp["Items"]


@app.get("/sections/{section_id}/seats/{seat_id}")
def get_seat(section_id: str, seat_id: str):
    resp = table.get_item(Key={"PK": f"SECTION#{section_id}", "SK": f"SEAT#{seat_id}"})
    item = resp.get("Item")
    if not item:
        raise HTTPException(404, "seat not found")
    return item


@app.get("/users/{user_id}/holds")
def get_user_holds(user_id: str):
    resp = table.query(
        KeyConditionExpression=Key("PK").eq(f"USER#{user_id}")
        & Key("SK").begins_with("HOLD#")
    )
    return resp["Items"]


@app.get("/users/{user_id}/orders")
def get_user_orders(user_id: str):
    resp = table.query(
        KeyConditionExpression=Key("PK").eq(f"USER#{user_id}")
        & Key("SK").begins_with("ORDER#")
    )
    return resp["Items"]


@app.get("/sections/{section_id}/status/{status}")
def get_seats_by_status(section_id: str, status: str):
    resp = table.query(
        IndexName="SectionStatusIndex",
        KeyConditionExpression=Key("GSI1PK").eq(f"SECTION#{section_id}#STATUS#{status.upper()}"),
    )
    return resp["Items"]


@app.post("/holds", status_code=201)
def create_hold(req: HoldRequest):
    """Optimistic-concurrency lock: only succeeds if the seat is AVAILABLE."""
    seat_pk = f"SECTION#{req.sectionId}"
    seat_sk = f"SEAT#{req.seatId}"
    hold_pk = f"USER#{req.userId}"
    hold_sk = f"HOLD#{req.seatId}"
    expires_epoch = int(time.time()) + HOLD_TTL_SECONDS
    created_at = now_iso()

    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": table.name,
                        "Key": {"PK": {"S": seat_pk}, "SK": {"S": seat_sk}},
                        "UpdateExpression": (
                            "SET #status = :held, heldBy = :user, "
                            "holdExpiresAt = :expires, GSI1PK = :gsi1pk"
                        ),
                        "ConditionExpression": "#status = :available",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":held": {"S": "HELD"},
                            ":available": {"S": "AVAILABLE"},
                            ":user": {"S": f"USER#{req.userId}"},
                            ":expires": {"N": str(expires_epoch)},
                            ":gsi1pk": {"S": f"SECTION#{req.sectionId}#STATUS#HELD"},
                        },
                    }
                },
                {
                    "Put": {
                        "TableName": table.name,
                        "Item": {
                            "PK": {"S": hold_pk},
                            "SK": {"S": hold_sk},
                            "entityType": {"S": "HOLD"},
                            "userId": {"S": req.userId},
                            "seatId": {"S": req.seatId},
                            "sectionId": {"S": req.sectionId},
                            "createdAt": {"S": created_at},
                            "expiresAt": {"N": str(expires_epoch)},
                            "GSI2PK": {"S": hold_pk},
                            "GSI2SK": {"S": f"HOLD#{created_at}"},
                        },
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
            ]
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException":
            raise HTTPException(409, "seat is not available") from e
        raise

    return {"seatId": req.seatId, "status": "HELD", "expiresAt": expires_epoch}


@app.post("/purchase", status_code=200)
def purchase(req: PurchaseRequest):
    """Atomically: seat HELD->SOLD, delete the hold, create the order (idempotent)."""
    seat_pk = f"SECTION#{req.sectionId}"
    seat_sk = f"SEAT#{req.seatId}"
    user_pk = f"USER#{req.userId}"
    hold_sk = f"HOLD#{req.seatId}"
    order_sk = f"ORDER#{req.orderId}"
    created_at = now_iso()

    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": table.name,
                        "Key": {"PK": {"S": seat_pk}, "SK": {"S": seat_sk}},
                        "UpdateExpression": (
                            "SET #status = :sold, GSI1PK = :gsi1pk "
                            "REMOVE heldBy, holdExpiresAt"
                        ),
                        "ConditionExpression": "#status = :held AND heldBy = :user",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":sold": {"S": "SOLD"},
                            ":held": {"S": "HELD"},
                            ":user": {"S": user_pk},
                            ":gsi1pk": {"S": f"SECTION#{req.sectionId}#STATUS#SOLD"},
                        },
                    }
                },
                {
                    "Delete": {
                        "TableName": table.name,
                        "Key": {"PK": {"S": user_pk}, "SK": {"S": hold_sk}},
                        "ConditionExpression": "attribute_exists(PK)",
                    }
                },
                {
                    "Put": {
                        "TableName": table.name,
                        "Item": {
                            "PK": {"S": user_pk},
                            "SK": {"S": order_sk},
                            "entityType": {"S": "ORDER"},
                            "userId": {"S": req.userId},
                            "orderId": {"S": req.orderId},
                            "seatId": {"S": req.seatId},
                            "sectionId": {"S": req.sectionId},
                            "amount": {"N": str(req.amount)},
                            "status": {"S": "CONFIRMED"},
                            "createdAt": {"S": created_at},
                            "GSI2PK": {"S": user_pk},
                            "GSI2SK": {"S": f"ORDER#{created_at}"},
                        },
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                },
            ]
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException":
            raise HTTPException(
                409, "purchase failed: hold expired, already sold, or duplicate order"
            ) from e
        raise

    return {"orderId": req.orderId, "seatId": req.seatId, "status": "CONFIRMED"}


@app.delete("/holds/{seat_id}", status_code=200)
def release_hold(seat_id: str, req: ReleaseRequest):
    """Explicit release (user cancels, or payment declined)."""
    seat_pk = f"SECTION#{req.sectionId}"
    seat_sk = f"SEAT#{seat_id}"
    user_pk = f"USER#{req.userId}"
    hold_sk = f"HOLD#{seat_id}"

    try:
        client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": table.name,
                        "Key": {"PK": {"S": seat_pk}, "SK": {"S": seat_sk}},
                        "UpdateExpression": (
                            "SET #status = :available, GSI1PK = :gsi1pk "
                            "REMOVE heldBy, holdExpiresAt"
                        ),
                        "ConditionExpression": "#status = :held AND heldBy = :user",
                        "ExpressionAttributeNames": {"#status": "status"},
                        "ExpressionAttributeValues": {
                            ":available": {"S": "AVAILABLE"},
                            ":held": {"S": "HELD"},
                            ":user": {"S": user_pk},
                            ":gsi1pk": {"S": f"SECTION#{req.sectionId}#STATUS#AVAILABLE"},
                        },
                    }
                },
                {
                    "Delete": {
                        "TableName": table.name,
                        "Key": {"PK": {"S": user_pk}, "SK": {"S": hold_sk}},
                        "ConditionExpression": "attribute_exists(PK)",
                    }
                },
            ]
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "TransactionCanceledException":
            raise HTTPException(409, "no active hold for this user/seat") from e
        raise

    return {"seatId": seat_id, "status": "AVAILABLE"}
