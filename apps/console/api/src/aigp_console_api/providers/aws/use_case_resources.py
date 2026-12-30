"""The use-case delete route's live-resource check (owner grants 12 Dec): the binding stack aigp-<environment>-uc-<id>
(cloudformation:DescribeStacks) and the use case's stage roles (iam:GetRole) that still exist. Fail closed: only
"does not exist" counts as gone; AccessDenied or any other error is unknown and raises, so the route refuses."""
from __future__ import annotations

from aigp_console_api.onboarding.use_case_binding import stack_name, stage_role_name


def _code(error) -> tuple[str, str]:
    detail = getattr(error, "response", {}).get("Error", {})
    return detail.get("Code", ""), detail.get("Message", "")


def stage_role_names(records, environment: str) -> list[str]:
    """Every stage role a record version names: its service role ARNs and the binding's named stage roles."""
    names = {arn.rsplit("/", 1)[1] for record in records for arn in record.stage_service_role_arns}
    names |= {stage_role_name(record.use_case.id, environment, stage) for record in records
              for stage in record.resource_prefixes}
    return sorted(names)


class AwsUseCaseResources:
    """LiveResourceProbe over CloudFormation and IAM (use_case_registry.delete turns a raise into a 503)."""

    def __init__(self, cloudformation, iam, environment: str):
        self._cloudformation, self._iam, self._environment = cloudformation, iam, environment

    def live(self, records) -> tuple[str, ...]:
        """Return the use case's binding stack and stage roles that still exist (an empty tuple: safe to delete)."""
        found = []
        stack = stack_name(records[-1].use_case.id, self._environment)
        try:
            stacks = self._cloudformation.describe_stacks(StackName=stack)["Stacks"]
            found += [f"stack {stack}"] if stacks else []
        except Exception as error:
            code, message = _code(error)
            if not (code == "ValidationError" and "does not exist" in message):
                raise
        for name in stage_role_names(records, self._environment):
            try:
                self._iam.get_role(RoleName=name)
                found.append(f"stage role {name}")
            except Exception as error:
                if _code(error)[0] != "NoSuchEntity":
                    raise
        return tuple(found)


def use_case_resources_from_environment(environ=None) -> AwsUseCaseResources | None:
    """The probe where the provisioning flow exists (the grants' HasProvisioningFlow), else None (the route 503s)."""
    import os

    environ = environ if environ is not None else os.environ
    machine, environment = environ.get("AIGP_PROVISIONING_STATE_MACHINE_ARN"), environ.get("AIGP_CONSOLE_ENVIRONMENT")
    if not machine or not environment:
        return None
    import boto3  # lazy: importing this module makes no AWS client

    from aigp.shared.aws import sdk_config

    config = sdk_config(connect_timeout=2, read_timeout=5, total_max_attempts=2)
    region = machine.split(":")[3]
    return AwsUseCaseResources(boto3.client("cloudformation", region_name=region, config=config),
                               boto3.client("iam", config=config), environment)


__all__ = ["AwsUseCaseResources", "stage_role_names", "use_case_resources_from_environment"]
