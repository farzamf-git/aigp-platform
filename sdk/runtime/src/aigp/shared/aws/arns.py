"""ARN patterns shared by more than one capability.

Only patterns that were copied verbatim between modules live here, so every
caller keeps the exact match it had. Service-specific patterns used in one
place stay with their owner. No ``__all__``: this is not public API.
"""

from __future__ import annotations

import re

# Any-service ARN with an optional account (control catalog and control bundle fields).
ARN_PATTERN = r"^arn:aws[a-z-]*:[a-z0-9-]+:[a-z0-9-]*:[0-9]{0,12}:.+$"

KMS_KEY_ARN = re.compile(
    r"^arn:(aws|aws-us-gov|aws-cn):kms:([a-z0-9-]+):([0-9]{12}):key/[A-Za-z0-9-]+$"
)
GITHUB_OIDC_PROVIDER_ARN = re.compile(
    r"^arn:(aws|aws-us-gov|aws-cn):iam::([0-9]{12}):"
    r"oidc-provider/token\.actions\.githubusercontent\.com$"
)
OAM_SINK_ARN = re.compile(
    r"^arn:(?:aws|aws-us-gov|aws-cn):oam:"
    r"(?P<region>[a-z0-9-]+):(?P<account>[0-9]{12}):sink/(?P<sink_id>[^/]+)$"
)
