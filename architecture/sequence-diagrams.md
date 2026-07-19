# Sequence Diagrams — The Fair Seat Purchase

## 1. Happy path: browse → hold → pay → confirm

```mermaid
sequenceDiagram
    actor U as Fan
    participant API as API Gateway / Lambda
    participant DDB as DynamoDB

    U->>API: GET /sections/A/seats
    API->>DDB: Query PK=SECTION#A, begins_with(SK,"SEAT#")
    DDB-->>API: seat list (status per seat)
    API-->>U: seat map

    U->>API: POST /holds {seatId: A101}
    API->>DDB: TransactWriteItems: Update seat (cond status=AVAILABLE) + Put Hold
    DDB-->>API: success
    API-->>U: 200 hold created, expires in 15 min

    U->>API: POST /purchase {seatId: A101, orderId}
    API->>DDB: TransactWriteItems: Update seat->SOLD (cond HELD & heldBy=user) + Delete Hold + Put Order (cond not exists)
    DDB-->>API: success
    API-->>U: 200 purchase confirmed
```

## 2. Contention: two fans, one seat

```mermaid
sequenceDiagram
    actor U1 as Fan A
    actor U2 as Fan B
    participant API as Lambda
    participant DDB as DynamoDB

    U1->>API: POST /holds {seatId: A101}
    U2->>API: POST /holds {seatId: A101}
    par concurrent
        API->>DDB: UpdateItem cond status=AVAILABLE (Fan A)
        API->>DDB: UpdateItem cond status=AVAILABLE (Fan B)
    end
    DDB-->>API: Fan A: success (status now HELD)
    DDB-->>API: Fan B: ConditionalCheckFailedException
    API-->>U1: 200 hold created
    API-->>U2: 409 seat just taken, pick another
```

## 3. Failure path: payment declines

```mermaid
sequenceDiagram
    actor U as Fan
    participant API as Lambda
    participant Pay as Payment provider
    participant DDB as DynamoDB

    U->>API: POST /purchase {seatId: A101}
    API->>Pay: charge card
    Pay-->>API: declined
    API->>DDB: TransactWriteItems: Update seat->AVAILABLE (cond HELD & heldBy=user) + Delete Hold
    DDB-->>API: success
    API-->>U: 402 payment failed, seat released
```

## 4. Failure path: hold expires unattended (TTL)

```mermaid
sequenceDiagram
    participant DDB as DynamoDB
    participant TTL as TTL background sweep
    participant Streams as DynamoDB Streams
    participant L as Lambda: hold-expiry-cleanup

    Note over DDB: Hold item expiresAt has passed
    TTL->>DDB: delete expired Hold item
    DDB->>Streams: REMOVE event (userIdentity=Service)
    Streams->>L: invoke with old image (userId, seatId)
    L->>DDB: UpdateItem seat: status->AVAILABLE (cond status=HELD & heldBy=user)
    alt still held by that user
        DDB-->>L: success, seat released
    else already sold/released
        DDB-->>L: ConditionalCheckFailedException (ignored, logged)
    end
```
