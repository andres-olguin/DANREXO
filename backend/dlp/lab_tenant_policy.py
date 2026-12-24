"""Offline, non-production tenant policy binding for synthetic egress tests.

This module does not authenticate real customers, provide durable revocation,
persist data, manage provider credentials, or open any network connection.
Policies MUST be loaded by a trusted test harness, never from a request.
"""
from collections.abc import Iterable
from dataclasses import dataclass, field
import hashlib
import hmac
import re

from backend.dlp.egress_payload import (
    MAX_OUTPUT_TOKENS,
    OutboundPayloadBlocked,
    build_synthetic_outbound_payload,
)
from models.chat import ChatRequest


_DENIAL = "Laboratory egress authorization denied"
_INVALID_POLICY = "Invalid laboratory tenant policy"
_TENANT = re.compile(r"[a-z][a-z0-9-]{2,63}\Z")
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")
_REVISION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class LabAuthorizationDenied(ValueError):
    """Generic rejection: supplied credentials and payloads must not be echoed."""


@dataclass(frozen=True)
class LabTenantPolicy:
    """Test-harness configuration, not an identity claim from the API caller."""

    tenant_id: str
    token_sha256: str = field(repr=False)
    allowed_models: frozenset[str] = field(default_factory=frozenset)
    max_tokens: int = 512
    enabled: bool = True
    block_detected_pii: bool = False
    revision: str = "lab-v1"


@dataclass(frozen=True)
class TenantBoundLabPayload:
    """Immutable offline output: no raw token, input prompt or provider URL."""

    tenant_id: str
    policy_revision: str
    json_bytes: bytes
    finding_count: int
    message_count: int


def _deny() -> None:
    raise LabAuthorizationDenied(_DENIAL)


def hash_lab_token(token: str) -> str:
    """Fingerprint a synthetic test token; do not use SHA-256 alone for real auth."""
    if not isinstance(token, str) or not 24 <= len(token) <= 512:
        _deny()
    if any(char.isspace() or ord(char) < 33 or ord(char) > 126 for char in token):
        _deny()
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class LabTenantAuthorizer:
    """Snapshot of policies supplied by the trusted local test harness.

    A credential selects a configured tenant; a caller-provided tenant hint
    can only narrow it. It can NEVER select a different tenant's policy.
    """

    def __init__(self, policies: Iterable[LabTenantPolicy]):
        rules = tuple(policies)
        seen_tenants: set[str] = set()
        seen_digests: set[str] = set()
        if not rules:
            raise ValueError(_INVALID_POLICY)
        for rule in rules:
            if not isinstance(rule, LabTenantPolicy):
                raise ValueError(_INVALID_POLICY)
            if not isinstance(rule.tenant_id, str) or not _TENANT.fullmatch(rule.tenant_id):
                raise ValueError(_INVALID_POLICY)
            if not isinstance(rule.token_sha256, str) or not _DIGEST.fullmatch(rule.token_sha256):
                raise ValueError(_INVALID_POLICY)
            if (
                not isinstance(rule.allowed_models, frozenset)
                or not rule.allowed_models
                or not all(
                    isinstance(model, str) and _MODEL.fullmatch(model)
                    for model in rule.allowed_models
                )
            ):
                raise ValueError(_INVALID_POLICY)
            if (
                type(rule.max_tokens) is not int
                or not 1 <= rule.max_tokens <= MAX_OUTPUT_TOKENS
                or type(rule.enabled) is not bool
                or type(rule.block_detected_pii) is not bool
                or not isinstance(rule.revision, str)
                or not _REVISION.fullmatch(rule.revision)
            ):
                raise ValueError(_INVALID_POLICY)
            if rule.tenant_id in seen_tenants or rule.token_sha256 in seen_digests:
                raise ValueError(_INVALID_POLICY)
            seen_tenants.add(rule.tenant_id)
            seen_digests.add(rule.token_sha256)
        self._policies = rules

    def prepare(
        self,
        request: ChatRequest,
        *,
        lab_token: str | None,
        tenant_hint: str | None,
    ) -> TenantBoundLabPayload:
        """Resolve local token, verify policy, then construct sanitized bytes.

        No provider transport is provided by this class. Request/headers must
        not be allowed to instantiate or replace the policy registry.
        """
        token_digest = hash_lab_token(lab_token)
        matches = [
            policy
            for policy in self._policies
            if hmac.compare_digest(policy.token_sha256, token_digest)
        ]
        if len(matches) != 1:
            _deny()
        policy = matches[0]
        if (
            not policy.enabled
            or not isinstance(tenant_hint, str)
            or tenant_hint != policy.tenant_id
            or not isinstance(request, ChatRequest)
            or request.model not in policy.allowed_models
            or request.max_tokens is None
            or request.max_tokens > policy.max_tokens
        ):
            _deny()
        try:
            payload = build_synthetic_outbound_payload(request)
        except OutboundPayloadBlocked:
            raise LabAuthorizationDenied(_DENIAL) from None
        if policy.block_detected_pii and payload.finding_count:
            _deny()
        return TenantBoundLabPayload(
            tenant_id=policy.tenant_id,
            policy_revision=policy.revision,
            json_bytes=payload.json_bytes,
            finding_count=payload.finding_count,
            message_count=payload.message_count,
        )
