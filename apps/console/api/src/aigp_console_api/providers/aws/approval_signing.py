"""The production approval signer: signs an approval decision with the Console approval KMS key.

``production/hardening.toml`` names ``approval_issuer_factory`` as the production
``AIGP_CONSOLE_APPROVAL_ISSUER``; the demo profile uses ``demo_mode.approval_issuer_factory``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from typing import Any, Protocol

from aigp.shared.aws import sdk_config


class ApprovalIssuer(Protocol):
    """Signs approval decisions."""
    def issue(self, document: dict[str, Any]) -> tuple[str, str]:
        """The issuer reference and the signed proof of the document."""


def canonical(document) -> bytes:
    """Return the document as compact, key-sorted JSON bytes."""
    return json.dumps(document, sort_keys=True, separators=(',', ':')).encode()


class KmsApprovalIssuer:
    """Issues approval tokens signed with the Console approval KMS key."""
    def issue(self, document):
        """Sign the approval document with the Console approval key and return the token."""
        import boto3  # lazy: importing this module makes no AWS call

        config = sdk_config(connect_timeout=2, read_timeout=5, max_attempts=0)
        key = os.environ['AIGP_CONSOLE_APPROVAL_KEY']
        identity = boto3.client('sts', config=config).get_caller_identity()
        envelope = {'decision': document, 'issuer_principal': identity['Arn'],
                    'issuer_authentication_request': identity['ResponseMetadata']['RequestId']}
        response = boto3.client('kms', config=config).sign(KeyId=key, Message=hashlib.sha256(canonical(envelope)).digest(),
                                           MessageType='DIGEST', SigningAlgorithm='ECDSA_SHA_256')
        proof = {'envelope': envelope, 'signature': base64.b64encode(response['Signature']).decode(),
                 'sign_request_id': response['ResponseMetadata']['RequestId']}
        return key, canonical(proof).decode()


def approval_issuer_factory():
    """Return the KMS approval issuer."""
    return KmsApprovalIssuer()
