"""Public API for the ownership-based HITL capability."""

from typing import TYPE_CHECKING

from aigp.governance.hitl.certification import (
    HitlCertificationEvidence,
    HitlCertificationScope,
)
from aigp.governance.hitl.contracts import (
    ClaimCommand,
    DecisionCommand,
    DecisionOutcome,
    ReviewEvent,
    ReviewQueueQuery,
    ReviewSource,
    ReviewState,
    ReviewTask,
)
from aigp.governance.hitl.contracts.models import (
    DecisionResult,
    ReviewDecision,
    ReviewOutcome,
    ReviewPage,
    ReviewResumeAcceptance,
    ReviewResumeRequest,
    digest_text,
)
from aigp.governance.hitl.decisions import (
    command_fingerprint,
    prepare_decision,
    prepare_event,
    prepare_transition,
)
from aigp.governance.hitl.decisions.atomic import (
    DecisionCommitPlan,
    transaction_token,
    validate_replay_fingerprint,
)
from aigp.governance.hitl.integrations.image import HITL_API_IMAGE
from aigp.governance.hitl.lifecycle import (
    ReviewConflict,
    ReviewCursorExpired,
    claim,
    reopen,
    resolve,
)
from aigp.governance.hitl.lifecycle.errors import (
    ReviewAlreadyResolved,
    ReviewLeaseDenied,
    ReviewNotFound,
)
from aigp.governance.hitl.lifecycle.transitions import expire, release, request
from aigp.governance.hitl.ports.authorization import (
    ReviewAuthorizationPort,
    ReviewAuthorizationResource,
)
from aigp.governance.hitl.ports.repository import (
    ReviewExpiryIntent,
    ReviewReleaseIntent,
    ReviewRepository,
)
from aigp.governance.hitl.queueing import normalize_queue_query, review_queue_sort_key
from aigp.governance.hitl.streaming import (
    StreamReauthorizationPlan,
    heartbeat_frame,
    parse_last_event_id,
    reconnect_frame,
    review_event_frame,
)

if TYPE_CHECKING:
    from aigp.governance.hitl.telemetry.evidence import HitlEvidence

__all__ = [
    "ClaimCommand",
    "DecisionCommand",
    "DecisionCommitPlan",
    "DecisionOutcome",
    "DecisionResult",
    "HITL_API_IMAGE",
    "HitlCertificationEvidence",
    "HitlCertificationScope",
    "HitlEvidence",
    "ReviewAlreadyResolved",
    "ReviewAuthorizationPort",
    "ReviewAuthorizationResource",
    "ReviewConflict",
    "ReviewCursorExpired",
    "ReviewDecision",
    "ReviewEvent",
    "ReviewExpiryIntent",
    "ReviewLeaseDenied",
    "ReviewNotFound",
    "ReviewOutcome",
    "ReviewPage",
    "ReviewQueueQuery",
    "ReviewReleaseIntent",
    "ReviewRepository",
    "ReviewResumeAcceptance",
    "ReviewResumeRequest",
    "ReviewSource",
    "ReviewState",
    "ReviewTask",
    "StreamReauthorizationPlan",
    "claim",
    "command_fingerprint",
    "digest_text",
    "expire",
    "heartbeat_frame",
    "normalize_queue_query",
    "parse_last_event_id",
    "prepare_decision",
    "prepare_event",
    "prepare_transition",
    "reconnect_frame",
    "release",
    "reopen",
    "request",
    "resolve",
    "review_event_frame",
    "review_queue_sort_key",
    "transaction_token",
    "validate_replay_fingerprint",
]


def __getattr__(name: str):
    """Load the optional Contracts evidence adapter only when requested."""

    if name == "HitlEvidence":
        from aigp.governance.hitl.telemetry.evidence import HitlEvidence

        return HitlEvidence
    raise AttributeError(name)
