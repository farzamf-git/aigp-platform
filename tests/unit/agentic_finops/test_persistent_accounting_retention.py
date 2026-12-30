"""Conditional in-memory DynamoDB adapter; no provider clients are created."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from aigp.governance.finops.retention import validate_persistent_storage_retention

NOW = datetime.now(UTC).replace(microsecond=0)


class ConditionalFailure(Exception):
    pass


class TransactionCancelled(Exception):
    response = {"CancellationReasons": [{"Code": "ConditionalCheckFailed"}]}


class Table:
    """Atomic conditional key writes plus an independent physical TTL sweep."""

    name = "accounting"

    def __init__(self):
        self.items = {}
        self.meta = SimpleNamespace(client=self)
        self.exceptions = SimpleNamespace(
            ConditionalCheckFailedException=ConditionalFailure,
            TransactionCanceledException=TransactionCancelled,
        )

    @staticmethod
    def key(value):
        if "request_id" in value:
            return ("request_id", value["request_id"])
        return (value["pk"], value["sk"])

    def get_item(self, *, Key, ConsistentRead=True):
        assert ConsistentRead is True
        row = self.items.get(self.key(Key))
        return {} if row is None else {"Item": copy.deepcopy(row)}

    def put_item(self, *, Item, ConditionExpression):
        assert ConditionExpression in (
            "attribute_not_exists(pk)", "attribute_not_exists(request_id)",
        )
        key = self.key(Item)
        if key in self.items:
            raise ConditionalFailure
        self.items[key] = copy.deepcopy(Item)

    def update_item(self, *, Key, UpdateExpression, ConditionExpression,
                    ExpressionAttributeValues, ExpressionAttributeNames=None, **_kwargs):
        key = self.key(Key)
        row = self.items.get(key)
        values = ExpressionAttributeValues
        names = ExpressionAttributeNames or {}
        if row is None:
            raise ConditionalFailure
        if "expires_at_epoch > :now" in ConditionExpression and row["expires_at_epoch"] <= values[":now"]:
            raise ConditionalFailure
        if "expires_at_epoch <= :now" in ConditionExpression and row["expires_at_epoch"] > values[":now"]:
            raise ConditionalFailure
        if "#status = :reserved OR" in ConditionExpression:
            available = row["status"] == values[":reserved"] or (
                row["status"] == values[":settling"] and row["lease_until"] < values[":now"]
            )
            if not available:
                raise ConditionalFailure
        else:
            for placeholder in (":current_status", ":settling"):
                if f"#status = {placeholder}" in ConditionExpression and row["status"] != values[placeholder]:
                    raise ConditionalFailure
        if "lease_token = :lease_token" in ConditionExpression and row.get("lease_token") != values[":lease_token"]:
            raise ConditionalFailure
        changed = copy.deepcopy(row)
        set_part = UpdateExpression.removeprefix("SET ").split(" REMOVE ", 1)[0].split(" ADD ", 1)[0]
        for assignment in set_part.split(", "):
            attribute, value = assignment.split(" = ", 1)
            changed[names.get(attribute, attribute)] = copy.deepcopy(values[value])
        if " ADD " in UpdateExpression:
            attribute, value = UpdateExpression.split(" ADD ", 1)[1].split()
            changed[attribute] = changed.get(attribute, Decimal("0")) + values[value]
        if " REMOVE " in UpdateExpression:
            for attribute in UpdateExpression.split(" REMOVE ", 1)[1].split(", "):
                changed.pop(names.get(attribute, attribute), None)
        self.items[key] = changed
        return {"Attributes": copy.deepcopy(changed)}

    def transact_write_items(self, *, TransactItems):
        before = copy.deepcopy(self.items)
        try:
            for action in TransactItems:
                operation, request = next(iter(action.items()))
                parameters = {key: value for key, value in request.items() if key != "TableName"}
                if operation == "Put":
                    self.put_item(**parameters)
                else:
                    assert operation == "Update"
                    self.update_item(**parameters)
        except ConditionalFailure:
            self.items = before
            raise TransactionCancelled from None

    def sweep_physical_ttl(self, epoch):
        self.items = {key: row for key, row in self.items.items()
                      if "ttl" not in row or row["ttl"] > epoch}


@pytest.mark.parametrize("version", [True, 1.0, 0, 2, Decimal("NaN"), Decimal("1.5")])
def test_unknown_or_ambiguous_persistent_retention_versions_fail_closed(version):
    with pytest.raises(ValueError):
        validate_persistent_storage_retention({"storage_retention_version": version})


def test_native_decimal_version_is_valid_but_physical_ttl_is_not():
    validate_persistent_storage_retention({"storage_retention_version": Decimal("1")})
    with pytest.raises(ValueError):
        validate_persistent_storage_retention({"storage_retention_version": 1, "ttl": 9999999999})
