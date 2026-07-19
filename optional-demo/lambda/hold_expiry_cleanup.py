"""
DynamoDB Streams consumer that releases a seat when its Hold item expires via TTL.

Trigger: DynamoDB Streams on FairSeatPurchase, filtered (at the event-source-mapping
level, or here) to REMOVE events caused by the TTL sweep (userIdentity.type == "Service").
Deploy as a Lambda with an event source mapping on the table's stream ARN.
"""
import boto3
from botocore.exceptions import ClientError

TABLE_NAME = "FairSeatPurchase"
dynamodb = boto3.client("dynamodb")


def handler(event, context):
    for record in event.get("Records", []):
        if record["eventName"] != "REMOVE":
            continue

        # Only act on TTL-driven deletes, not explicit release/purchase deletes
        # (those already update the seat synchronously within their own transaction).
        user_identity = record.get("userIdentity", {})
        if user_identity.get("type") != "Service" or user_identity.get("principalId") != "dynamodb.amazonaws.com":
            continue

        old_image = record["dynamodb"]["OldImage"]
        pk = old_image["PK"]["S"]          # USER#<userId>
        sk = old_image["SK"]["S"]          # HOLD#<seatId>
        if not sk.startswith("HOLD#"):
            continue

        user_id = pk.removeprefix("USER#")
        seat_id = sk.removeprefix("HOLD#")
        section_id = old_image.get("sectionId", {}).get("S")
        if not section_id:
            continue

        try:
            dynamodb.update_item(
                TableName=TABLE_NAME,
                Key={"PK": {"S": f"SECTION#{section_id}"}, "SK": {"S": f"SEAT#{seat_id}"}},
                UpdateExpression=(
                    "SET #status = :available, GSI1PK = :gsi1pk "
                    "REMOVE heldBy, holdExpiresAt"
                ),
                ConditionExpression="#status = :held AND heldBy = :user",
                ExpressionAttributeNames={"#status": "status"},
                ExpressionAttributeValues={
                    ":available": {"S": "AVAILABLE"},
                    ":held": {"S": "HELD"},
                    ":user": {"S": pk},
                    ":gsi1pk": {"S": f"SECTION#{section_id}#STATUS#AVAILABLE"},
                },
            )
            print(f"Released expired hold: seat {seat_id} (was held by {user_id})")
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                # Seat was already sold or re-held by someone else since expiry -
                # nothing to do, this is the expected race-free outcome.
                print(f"Seat {seat_id} no longer held by {user_id}; skipping")
            else:
                raise

    return {"statusCode": 200}
