"""An in-memory identity directory (the admin_routes.IdentityAdmin reads current_actor makes) for tests.

The real CognitoIdentityAdmin runs over a shaped fake Cognito client, so the reads are the calls boto3 accepts.
"""
from __future__ import annotations

from botocore.exceptions import ClientError

from aigp_console_api.providers.aws.admin_identity import CognitoIdentityAdmin
from apps.console.api.tests.aws_shapes import shaped


@shaped("cognito-idp")
class FakeCognitoIdp:
    """The two Cognito reads the directory makes, over its users and groups."""

    def __init__(self, directory: FakeDirectory) -> None:
        self.directory = directory

    def _read(self) -> dict[str, list[str]]:
        if self.directory.broken:
            raise RuntimeError("directory unreadable")
        return self.directory.groups

    def admin_get_user(self, *, UserPoolId: str, Username: str) -> dict:
        if Username not in self._read():
            raise ClientError({"Error": {"Code": "UserNotFoundException", "Message": "no"}}, "AdminGetUser")
        return {"Username": Username, "Enabled": True,
                "UserAttributes": [{"Name": "sub", "Value": f"sub-{Username}"}]}

    def admin_list_groups_for_user(self, *, UserPoolId: str, Username: str, Limit: int) -> dict:
        return {"Groups": [{"GroupName": name} for name in self._read().get(Username, ())]}


class FakeDirectory(CognitoIdentityAdmin):
    """Users by username with their current groups; ``broken`` makes every read raise (an unreadable directory)."""

    def __init__(self, groups: dict[str, list[str]], *, broken: bool = False) -> None:
        self.groups, self.broken = groups, broken
        super().__init__(client=FakeCognitoIdp(self), region="local", user_pool_id="local_pool")
