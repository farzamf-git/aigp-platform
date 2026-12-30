"""Fake AWS clients validate every call against botocore's bundled request shapes (no network).

Incident 2026-11-12: a hand-written fake accepted RequiredMinimumPollIntervalInSeconds=10, which
the real client refuses before sending (minimum 15). `shaped` and `check` make every fake call
fail the way boto3 would when the kwargs do not match the operation's input shape.
"""

from __future__ import annotations

import copy
import functools

import botocore.session
from botocore import xform_name
from botocore.exceptions import ParamValidationError
from botocore.validate import ParamValidator


@functools.cache
def _operations(service: str) -> tuple[object, dict[str, str]]:
    model = botocore.session.get_session().get_service_model(service)
    return model, {xform_name(name): name for name in model.operation_names}


def is_operation(service: str, operation: str) -> bool:
    """Whether `operation` (snake_case) is an operation of the botocore `service` model."""
    return operation in _operations(service)[1]


def _as_client_call(operation_model, params: dict) -> dict:
    """A DynamoDB resource Table call as the client call boto3 sends: TableName added, conditions built, values typed."""
    # Lazy: only resource-table fakes need boto3.
    from boto3.dynamodb.transform import TransformationInjector

    params = {"TableName": "fake", **copy.deepcopy(params)}
    injector = TransformationInjector()
    injector.inject_condition_expressions(params, operation_model)
    injector.inject_attribute_value_input(params, operation_model)
    return params


def check(service: str, operation: str, params: dict, *, paginated: bool = False,
          resource: bool = False) -> None:
    """Raise ParamValidationError, as boto3 would, when `params` do not fit the operation.

    resource=True checks a DynamoDB resource Table call (plain values, condition objects, no TableName).
    """
    model, names = _operations(service)
    if operation not in names:
        raise AssertionError(f"{service} has no operation {operation}")
    if paginated:
        params = {key: value for key, value in params.items() if key != "PaginationConfig"}
    if resource:
        params = _as_client_call(model.operation_model(names[operation]), params)
    shape = model.operation_model(names[operation]).input_shape
    report = ParamValidator().validate(params, shape) if shape else None
    if report is not None and report.has_errors():
        raise ParamValidationError(report=report.generate_report())
    if shape is None and params:
        raise ParamValidationError(report=f"{operation} takes no parameters, got {sorted(params)}")


def shaped(*services: str, resource: bool = False):
    """Class decorator: methods named like an operation of `services` (first match) check kwargs.

    resource=True: the fake stands in for a boto3 DynamoDB resource Table (see `check`).
    """

    def wrap(service, name, method):
        @functools.wraps(method)
        def call(self, *args, **kwargs):
            if args:
                raise TypeError(f"{name}() only accepts keyword arguments.")  # as botocore does
            check(service, name, kwargs, resource=resource)
            return method(self, **kwargs)
        return call

    def decorate(cls):
        for name, member in list(vars(cls).items()):
            service = next((service for service in services if is_operation(service, name)), None)
            if callable(member) and not name.startswith("_") and service:
                setattr(cls, name, wrap(service, name, member))
        return cls
    return decorate
