"""The SHA-256 audit hash chain of Control decisions (T11, demo mode: no KMS signing).

Each record is create-only (``commit_records`` with no expected version), keyed ``<scope_ref>@<sequence>``, and names
the previous record's digest. ``record_digest = sha256(canonical {previous_digest, payload_digest, sequence, action,
subject_ref, actor_ref, recorded_at})``, so changing or dropping any record breaks every later digest. ``verify``
recomputes the chain from its first record; a record that cannot be read is UNKNOWN, never a pass. The payload itself
(settings, rendered statements, entries, approved digests) is kept in ``audit_payloads`` by its own digest.
"""
from __future__ import annotations

from typing import Any

from aigp.shared.config.canonical import content_digest
from aigp.shared.contracts import ImmutableSchema
from aigp_console_api.contracts import utc_now
from aigp_console_api.native_contracts import AuditChain, AuditChainVerification, AuditRecord
from aigp_console_api.onboarding_contracts import LiveCheckOutcome


class AuditPayload(ImmutableSchema):
    """The canonical content one audit record names by ``payload_digest`` (= ``content_digest(content)``)."""
    content: dict[str, Any]


def _key(scope_ref: str, sequence: int) -> str:
    return f"{scope_ref}@{sequence:08d}"


def record_digest(record: AuditRecord) -> str:
    return content_digest(record.model_dump(mode="json", exclude={"record_digest"}))


def chain(state, scope_ref: str, *, limit: int | None = None, before: int | None = None) -> AuditChain:
    """The whole chain oldest first, or with ``limit`` the newest ``limit`` records before sequence ``before`` (default
    the head). A page reads its records by key, so it costs ``limit`` reads, not the chain's length."""
    if limit is None and before is None:
        records = sorted((item for key, item in state.audit_records.items() if key.rsplit("@", 1)[0] == scope_ref),
                         key=lambda item: item.sequence)
        return AuditChain(scope_ref=scope_ref, records=tuple(records))
    if before is None:  # the head: one pass over the keys, no record sorted or copied
        before = 1 + max((int(key.rsplit("@", 1)[1]) for key in state.audit_records if key.rsplit("@", 1)[0] == scope_ref),
                         default=-1)
    low = max(0, before - (limit if limit is not None else before))
    records = [state.audit_records.get(_key(scope_ref, sequence)) for sequence in range(low, before)]
    return AuditChain(scope_ref=scope_ref, records=tuple(item for item in records if item is not None))


def append(state, *, scope_ref: str, action: str, subject_ref: str, actor_ref: str, payload: dict,
           extra: tuple = ()) -> AuditRecord:
    """Append one record (and commit ``extra`` writes in the same transaction). A concurrent append loses with 409."""
    from aigp_console_api.work import commit_records

    head = chain(state, scope_ref).records[-1:] or None
    sequence = head[0].sequence + 1 if head else 0
    payload_digest = content_digest(payload)
    draft = AuditRecord(sequence=sequence, record_digest="sha256:" + "0" * 64,
                        previous_digest=head[0].record_digest if head else None, payload_digest=payload_digest,
                        action=action, subject_ref=subject_ref, actor_ref=actor_ref, recorded_at=utc_now())
    record = draft.model_copy(update={"record_digest": record_digest(draft)})
    commit_records(state, (("audit_records", _key(scope_ref, sequence), record, None),
                           *((("audit_payloads", payload_digest, AuditPayload(content=payload), None),)
                             if payload_digest not in state.audit_payloads else ()), *extra))
    return record


def verify(state, scope_ref: str) -> AuditChainVerification:
    now = utc_now()
    try:
        records = chain(state, scope_ref).records
    except Exception as error:  # noqa: BLE001 - an unreadable or unlinked chain is UNKNOWN/FAIL with its reason
        return AuditChainVerification(scope_ref=scope_ref, outcome=LiveCheckOutcome.FAIL, records_checked=0,
                                      reason=f"{type(error).__name__}: {error}", verified_at=now)
    if not records:
        return AuditChainVerification(scope_ref=scope_ref, outcome=LiveCheckOutcome.UNKNOWN, records_checked=0,
                                      reason="The scope has no audit records", verified_at=now)
    if records[0].sequence != 0:
        return AuditChainVerification(scope_ref=scope_ref, outcome=LiveCheckOutcome.FAIL, records_checked=0,
                                      first_broken_sequence=records[0].sequence,
                                      reason="The chain does not start at sequence 0", verified_at=now)
    for index, record in enumerate(records):
        payload = state.audit_payloads.get(record.payload_digest)
        if payload is None:
            return AuditChainVerification(scope_ref=scope_ref, outcome=LiveCheckOutcome.UNKNOWN,
                                          records_checked=index, first_broken_sequence=record.sequence,
                                          reason=f"Payload {record.payload_digest} is not readable", verified_at=now)
        if record_digest(record) != record.record_digest or content_digest(payload.content) != record.payload_digest:
            return AuditChainVerification(scope_ref=scope_ref, outcome=LiveCheckOutcome.FAIL, records_checked=index,
                                          first_broken_sequence=record.sequence,
                                          reason=f"Record {record.sequence} does not match its digest",
                                          verified_at=now)
    return AuditChainVerification(scope_ref=scope_ref, outcome=LiveCheckOutcome.PASS, records_checked=len(records),
                                  head_digest=records[-1].record_digest, verified_at=now)


def payload(state, record: AuditRecord) -> dict | None:
    found = state.audit_payloads.get(record.payload_digest)
    return None if found is None else found.content


__all__ = ["AuditPayload", "append", "chain", "payload", "record_digest", "verify"]
