"""DynamoDB access layer (low-level boto3 client; AWS-compatible calls only).

Single table ``habitloop-analytics`` (on-demand) with keys ``PK``/``SK`` and one GSI
(``GSI1PK``/``GSI1SK``). Key layout (see docs/ANALYTICS_SERVICE.md for the access patterns and
authorisation boundary of each):

====================================  =========================  ================================
item                                   PK                         SK
====================================  =========================  ================================
closed-occurrence fact                 ``T#<t>#U#<u>``            ``H#<habit>#D#<yyyy-mm-dd>``
habit metadata                         ``T#<t>#U#<u>``            ``HM#<habit>``
immutable schedule version             ``T#<t>#U#<u>``            ``HV#<habit>#<number:04d>``
habit summary (derived)                ``T#<t>#U#<u>``            ``HS#<habit>``
dashboard freshness token              ``T#<t>#U#<u>``            ``DASH``
participation marker (per user)        ``T#<t>#U#<u>``            ``CHP#<challenge>``
cohort member / user-week              ``T#<t>#COHORT``           ``M#<u>`` / ``W#<yyyy-Www>#U#<u>``
challenge / participation              ``CH#<c>``                 ``META`` / ``P#<u>`` (GSI1)
event processing record                ``EVT#<event_id>``         ``C#analytics``
rebuild state                          ``RB#<scope>``             ``STATE``
====================================  =========================  ================================

Every read is a GetItem or a key-condition Query; there is no Scan anywhere. Writes that may race
use conditional puts (version guards, compare-and-set on ``rev``) or ``TransactWriteItems``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

log = logging.getLogger("habitloop.analytics.store")
_SER = TypeSerializer()
_DESER = TypeDeserializer()
GSI1 = "GSI1"


def to_dynamo(value: Any) -> Any:
    """Plain Python -> DynamoDB-storable (no floats, ISO strings for dates)."""
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: to_dynamo(v) for k, v in value.items() if v is not None}
    if isinstance(value, list | tuple):
        return [to_dynamo(v) for v in value]
    return value


def from_dynamo(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, set):
        return sorted(value)
    if isinstance(value, dict):
        return {k: from_dynamo(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_dynamo(v) for v in value]
    return value


def user_pk(tenant: str, user: str) -> str:
    return f"T#{tenant}#U#{user}"


def cohort_pk(tenant: str) -> str:
    return f"T#{tenant}#COHORT"


def challenge_pk(challenge: str) -> str:
    return f"CH#{challenge}"


class ConditionFailed(Exception):
    """A conditional write was refused (version guard / compare-and-set / uniqueness)."""


class Store:
    def __init__(
        self,
        client: Any,
        table: str,
        *,
        fault: Callable[[str], None] | None = None,
    ) -> None:
        self._c = client
        self.table = table
        self._fault = fault  # test hook: called with the operation name before every WRITE

    # ---- administration (local emulator / tests; in AWS the table comes from IaC) ----
    def ensure_table(self) -> None:
        try:
            self._c.create_table(
                TableName=self.table,
                BillingMode="PAY_PER_REQUEST",
                AttributeDefinitions=[
                    {"AttributeName": n, "AttributeType": "S"}
                    for n in ("PK", "SK", "GSI1PK", "GSI1SK")
                ],
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                GlobalSecondaryIndexes=[
                    {
                        "IndexName": GSI1,
                        "KeySchema": [
                            {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                            {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                        ],
                        "Projection": {"ProjectionType": "ALL"},
                    }
                ],
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceInUseException":
                raise

    # ---- primitives ------------------------------------------------------------------------------
    def _before(self, op: str) -> None:
        if self._fault is not None:
            self._fault(op)

    def get(self, pk: str, sk: str) -> dict[str, Any] | None:
        r = self._c.get_item(
            TableName=self.table,
            Key={"PK": {"S": pk}, "SK": {"S": sk}},
            ConsistentRead=True,
        )
        item = r.get("Item")
        return from_dynamo({k: _DESER.deserialize(v) for k, v in item.items()}) if item else None

    def put(
        self,
        item: dict[str, Any],
        condition: str | None = None,
        values: dict[str, Any] | None = None,
        op: str = "put",
    ) -> None:
        self._before(op)
        kwargs: dict[str, Any] = {
            "TableName": self.table,
            "Item": {k: _SER.serialize(to_dynamo(v)) for k, v in item.items() if v is not None},
        }
        if condition:
            kwargs["ConditionExpression"] = condition
        if values:
            kwargs["ExpressionAttributeValues"] = {
                k: _SER.serialize(to_dynamo(v)) for k, v in values.items()
            }
        try:
            self._c.put_item(**kwargs)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ConditionFailed(op) from exc
            raise

    def update(
        self,
        pk: str,
        sk: str,
        expression: str,
        values: dict[str, Any],
        condition: str | None = None,
        names: dict[str, str] | None = None,
        op: str = "update",
    ) -> None:
        self._before(op)
        kwargs: dict[str, Any] = {
            "TableName": self.table,
            "Key": {"PK": {"S": pk}, "SK": {"S": sk}},
            "UpdateExpression": expression,
            "ExpressionAttributeValues": {
                k: _SER.serialize(to_dynamo(v)) for k, v in values.items()
            },
        }
        if condition:
            kwargs["ConditionExpression"] = condition
        if names:
            kwargs["ExpressionAttributeNames"] = names
        try:
            self._c.update_item(**kwargs)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ConditionFailed(op) from exc
            raise

    def delete(self, pk: str, sk: str) -> None:
        self._before("delete")
        self._c.delete_item(TableName=self.table, Key={"PK": {"S": pk}, "SK": {"S": sk}})

    def transact_put(self, puts: list[dict[str, Any]], op: str = "transact") -> None:
        """All-or-nothing conditional puts: ``{"item": ..., "condition": ..., "values": ...}``."""
        self._before(op)
        items = []
        for p in puts:
            put: dict[str, Any] = {
                "TableName": self.table,
                "Item": {
                    k: _SER.serialize(to_dynamo(v)) for k, v in p["item"].items() if v is not None
                },
            }
            if p.get("condition"):
                put["ConditionExpression"] = p["condition"]
            if p.get("values"):
                put["ExpressionAttributeValues"] = {
                    k: _SER.serialize(to_dynamo(v)) for k, v in p["values"].items()
                }
            items.append({"Put": put})
        try:
            self._c.transact_write_items(TransactItems=items)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in (
                "TransactionCanceledException",
                "ConditionalCheckFailedException",
            ):
                raise ConditionFailed(op) from exc
            raise

    def _query(
        self,
        pk: str,
        *,
        prefix: str | None = None,
        between: tuple[str, str] | None = None,
        lt: str | None = None,
        index: str | None = None,
        forward: bool = True,
        limit: int | None = None,
        count: bool = False,
    ) -> Any:
        """Key-condition Query (never a Scan); follows pagination; ``count=True`` counts."""
        pk_name, sk_name = ("GSI1PK", "GSI1SK") if index else ("PK", "SK")
        names = {"#p": pk_name}
        values: dict[str, Any] = {":p": {"S": pk}}
        cond = "#p = :p"
        if prefix is not None or between is not None or lt is not None:
            names["#s"] = sk_name
        if prefix is not None:
            cond += " AND begins_with(#s, :a)"
            values[":a"] = {"S": prefix}
        elif between is not None:
            cond += " AND #s BETWEEN :a AND :b"
            values[":a"], values[":b"] = {"S": between[0]}, {"S": between[1]}
        elif lt is not None:
            cond += " AND #s < :a"
            values[":a"] = {"S": lt}
        kwargs: dict[str, Any] = {
            "TableName": self.table,
            "KeyConditionExpression": cond,
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
            "ScanIndexForward": forward,
        }
        if index:
            kwargs["IndexName"] = index
        else:
            kwargs["ConsistentRead"] = True
        if count:
            kwargs["Select"] = "COUNT"
        out: list[dict[str, Any]] = []
        total = 0
        while True:
            if limit is not None and not count:
                kwargs["Limit"] = max(1, limit - len(out))
            r = self._c.query(**kwargs)
            total += r.get("Count", 0)
            for item in r.get("Items", []):
                out.append(from_dynamo({k: _DESER.deserialize(v) for k, v in item.items()}))
            if limit is not None and not count and len(out) >= limit:
                return out[:limit]
            last = r.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return total if count else out

    def query(
        self,
        pk: str,
        *,
        prefix: str | None = None,
        between: tuple[str, str] | None = None,
        lt: str | None = None,
        index: str | None = None,
        forward: bool = True,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = self._query(
            pk,
            prefix=prefix,
            between=between,
            lt=lt,
            index=index,
            forward=forward,
            limit=limit,
            count=False,
        )
        return items

    def count(
        self,
        pk: str,
        *,
        prefix: str | None = None,
        lt: str | None = None,
        index: str | None = None,
    ) -> int:
        """Number of items matching a key condition (Query with ``Select=COUNT``, never a Scan)."""
        return int(self._query(pk, prefix=prefix, lt=lt, index=index, count=True))
