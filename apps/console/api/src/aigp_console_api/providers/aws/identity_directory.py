"""Bounded, read-only projection of the existing Cognito identity provider."""
from __future__ import annotations

from aigp.shared.identity.authentication.cognito import cognito_pool
from aigp_console_api.contracts import utc_now
from aigp_console_api.control_configuration_contracts import IdentityDirectoryUser

_SAFE_CLIENT_FIELDS = ("ClientId", "ClientName", "UserPoolId", "CallbackURLs", "LogoutURLs", "AllowedOAuthFlows",
    "AllowedOAuthScopes", "SupportedIdentityProviders", "AllowedOAuthFlowsUserPoolClient", "PreventUserExistenceErrors",
    "EnableTokenRevocation", "RefreshTokenRotation", "AccessTokenValidity", "IdTokenValidity", "RefreshTokenValidity")


class CognitoIdentityDirectory:
    def __init__(self, client=None):
        self.client = client

    def _client_configuration(self, application_ref, issuer, pool_id, client_id):
        # Only an explicitly injected client reads client metadata; a deployed API has no
        # DescribeUserPoolClient permission and no verifier, so the directory reports unavailable.
        if self.client is None:
            raise ValueError("Cognito client metadata needs an injected client")
        item = self.client.describe_user_pool_client(UserPoolId=pool_id, ClientId=client_id)["UserPoolClient"]
        values = {name: item[name] for name in _SAFE_CLIENT_FIELDS if name in item}
        if isinstance(values.get("RefreshTokenRotation"), dict):
            values["RefreshTokenRotation"] = {
                name: value for name, value in values["RefreshTokenRotation"].items()
                if name in ("Feature", "RetryGracePeriodSeconds")
            }
        return values

    def query(self, *, application_ref, configuration):
        try:
            region, pool_id, _, _ = cognito_pool(configuration.issuer or "")
        except ValueError as error:
            raise ValueError("Directory reads require an exact verified Cognito issuer") from error
        if len(configuration.client_ids) > 10 or len(configuration.groups) > 20:
            raise ValueError("Identity directory bindings exceed the bounded client or group query limit")
        if any(application_ref not in group.scope_refs for group in configuration.groups):
            raise ValueError("Identity directory groups must bind the exact authorized application")
        client = self.client
        if client is None:
            import boto3

            from aigp.shared.aws import sdk_config
            client = boto3.client("cognito-idp", region_name=region,
                config=sdk_config(connect_timeout=2, read_timeout=3, max_attempts=0))
        pool = client.describe_user_pool(UserPoolId=pool_id)["UserPool"]
        if pool.get("Id") != pool_id:
            raise ValueError("Cognito directory does not bind the configured issuer")
        safe_pool = {key: pool[key] for key in ("Id", "Name", "Arn", "MfaConfiguration", "UsernameAttributes",
            "AliasAttributes", "AutoVerifiedAttributes", "UserPoolTier", "Domain", "CustomDomain") if key in pool}
        safe_pool["Policies"] = pool.get("Policies", {})
        safe_pool["AdminCreateUserOnly"] = pool.get("AdminCreateUserConfig", {}).get("AllowAdminCreateUserOnly", False)
        safe_clients = []
        for client_id in configuration.client_ids:
            item = self._client_configuration(
                application_ref, configuration.issuer, pool_id, client_id)
            if item.get("ClientId") != client_id or item.get("UserPoolId") != pool_id:
                raise ValueError("Cognito client does not bind the configured issuer")
            safe_clients.append({key: item[key] for key in ("ClientId", "ClientName", "UserPoolId", "CallbackURLs",
                "LogoutURLs", "AllowedOAuthFlows", "AllowedOAuthScopes", "SupportedIdentityProviders",
                "AllowedOAuthFlowsUserPoolClient", "PreventUserExistenceErrors", "EnableTokenRevocation",
                "RefreshTokenRotation", "AccessTokenValidity", "IdTokenValidity", "RefreshTokenValidity") if key in item})
        assigned_providers = {name for item in safe_clients for name in item.get("SupportedIdentityProviders", [])
                              if name != "COGNITO"}
        providers, token = [], None
        # Native Cognito is represented by the configured client and pool. Read
        # external metadata only until the exact assigned provider set is found.
        for _page in range(2):
            if assigned_providers.issubset(item.get("ProviderName") for item in providers):
                break
            kwargs = {"UserPoolId": pool_id, "MaxResults": 60}
            if token:
                kwargs["NextToken"] = token
            response = client.list_identity_providers(**kwargs)
            providers.extend(response.get("Providers", []))
            token = response.get("NextToken")
            if not token:
                break
        if not assigned_providers.issubset(item.get("ProviderName") for item in providers):
            raise ValueError("Assigned identity provider metadata was absent or exceeded the bounded pagination limit")
        safe_providers = tuple({key: item[key] for key in ("ProviderName", "ProviderType") if key in item}
            for item in providers if item.get("ProviderName") in assigned_providers)
        groups = []
        for group in configuration.groups:
            users, token = [], None
            # One scoped group, at most 120 memberships; incomplete is explicit.
            for _page in range(2):
                kwargs = {"UserPoolId": pool_id, "GroupName": group.group_ref, "Limit": 60}
                if token:
                    kwargs["NextToken"] = token
                response = client.list_users_in_group(**kwargs)
                users.extend(IdentityDirectoryUser(user_ref=item["Username"], enabled=item.get("Enabled", False),
                    status=item.get("UserStatus", "not-reported")) for item in response.get("Users", []))
                token = response.get("NextToken")
                if not token:
                    break
            groups.append(group.model_copy(update={"users": tuple(users), "membership_complete": token is None}))
        return configuration.model_copy(update={"pool_configuration": safe_pool,
            "client_configurations": tuple(safe_clients), "identity_providers": safe_providers,
            "groups": tuple(groups), "directory_status": "available", "observed_at": utc_now(),
            "source": "cognito-read-only-directory",
            "directory_reason": "Live configured pool, application clients and users belonging to this application's assigned groups. Identity administration remains external."})
