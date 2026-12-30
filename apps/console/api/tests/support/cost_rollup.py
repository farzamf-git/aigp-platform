"""Fakes for the cost rollup: a one-partition state table and a Price List client."""

from __future__ import annotations

import json


class FakePartitionTable:
    """The Console state table with the items of one partition; query ignores its key condition."""

    def __init__(self, items: list[dict]) -> None:
        self.items = items

    def get_item(self, Key, **_kwargs):  # noqa: N803 - the boto3 keyword
        return {"Item": next((item for item in self.items if item["sk"] == Key["sk"]), None)}

    def query(self, **_kwargs):
        return {"Items": list(self.items)}


class FakePricing:
    """pricing:GetProducts over ``rows``: (service code, usage type, unit, USD, extra attributes)."""

    def __init__(self, rows: list[tuple[str, str, str, str, dict]]) -> None:
        self.rows, self.calls = rows, []

    def get_paginator(self, _name):
        return self

    def paginate(self, ServiceCode, Filters):  # noqa: N803 - the boto3 keywords
        self.calls.append(ServiceCode)
        products = [json.dumps({"product": {"attributes": {"usagetype": usage, **extra}}, "terms": {"OnDemand": {
            "t": {"priceDimensions": {"d": {"unit": unit, "beginRange": "0", "pricePerUnit": {"USD": usd}}}}}}})
            for service, usage, unit, usd, extra in self.rows if service == ServiceCode]
        return [{"PriceList": products}]
