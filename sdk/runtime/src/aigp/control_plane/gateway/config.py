"""Gateway-owned routing-boundary and quota configuration contracts."""

from __future__ import annotations

from pydantic import Field, model_validator

from aigp.shared.config.base import ConfigModel


class BaseGatewayConfig(ConfigModel):
    """Portable AgentCore Gateway routing and policy controls."""

    enabled: bool = False
    gateway_url: str | None = None
    inference_endpoint: str | None = None
    policy_engine_arn: str | None = None
    gateway_arn: str | None = None
    workload_identity_directory_arn: str | None = None
    gateway_workload_identity_arn: str | None = None
    temporal_policy_enabled: bool = False
    session_budget_enabled: bool = True
    session_budget_backend: str = Field(
        default="native",
        pattern=r"^(native|host)$",
        description=(
            "Single enforcement owner for session budgets. Use native when the "
            "AgentCore action schema supports temporal aggregates; use host for "
            "authoritative durable-history enforcement when it does not."
        ),
    )
    session_budget_window: str = Field(default="1h", pattern=r"^[1-9][0-9]{0,3}[mh]$")
    session_decision_updates: int = Field(default=3, ge=1, le=100)
    policy_engine_mode: str = Field(default="LOG_ONLY", pattern=r"^(LOG_ONLY|ENFORCE)$")
    authorization_policy_mode: str = Field(
        default="LOG_ONLY",
        pattern=r"^(LOG_ONLY|ACTIVE)$",
    )
    iam_authorizer_mode: str = Field(
        default="AWS_IAM",
        pattern=r"^(AWS_IAM|AUTHENTICATE_ONLY)$",
    )
    downstream_authorization_enforced: bool = False
    authorization_boundary_ref: str | None = None
    policy_principal_id_patterns: list[str] = Field(default_factory=list)
    rate_limits_enabled: bool = True
    # A JWT claim by default: sourceIdentity needs an attributed caller role (validator below).
    rate_limit_user_dimension: str = Field(
        default="$.context.jwt.sub",
        pattern=(
            r"^(\$\.context\.iam\.sourceIdentity|"
            r"\$\.context\.jwt\.[A-Za-z_][A-Za-z0-9_.-]{0,61}[A-Za-z0-9_])$"
        ),
    )
    source_identity_role_arn: str | None = None
    source_identity_role_name: str | None = None
    rate_limit_user_dimension_trusted: bool = False
    target_requests_per_minute: float = Field(default=600, gt=0, le=10_000_000)
    target_tokens_per_minute: float = Field(default=500_000, gt=0, le=10_000_000)
    agent_requests_per_minute: float = Field(default=180, gt=0, le=10_000_000)
    agent_tokens_per_minute: float = Field(default=200_000, gt=0, le=10_000_000)
    user_requests_per_minute: float = Field(default=120, gt=0, le=10_000_000)
    user_tokens_per_minute: float = Field(default=100_000, gt=0, le=10_000_000)
    request_interceptor_arn: str | None = None
    response_interceptor_arn: str | None = None
    interceptor_pass_request_headers: bool = False
    agentic_document_buckets: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_gateway_identity_controls(self) -> BaseGatewayConfig:
        """Reject quota and authorizer settings that cannot identify the caller."""

        if (
            self.rate_limits_enabled
            and self.rate_limit_user_dimension == "$.context.iam.sourceIdentity"
            and not (self.source_identity_role_arn or self.source_identity_role_name)
        ):
            raise ValueError(
                "sourceIdentity rate limiting requires an attributed STS caller-role ARN"
            )
        if self.iam_authorizer_mode == "AUTHENTICATE_ONLY":
            interceptor_enforces = bool(self.request_interceptor_arn)
            if not (interceptor_enforces or self.downstream_authorization_enforced):
                raise ValueError(
                    "AUTHENTICATE_ONLY requires a request interceptor or explicit "
                    "downstream authorization; typed native Policy cannot recover "
                    "a caller principal from authentication-only mode"
                )
            if self.policy_engine_arn and self.policy_engine_mode == "ENFORCE":
                raise ValueError(
                    "AUTHENTICATE_ONLY cannot use typed native Cedar enforcement; "
                    "use AWS_IAM/CUSTOM_JWT or a principal-agnostic policy adapter"
                )
        return self


__all__ = ["BaseGatewayConfig"]
