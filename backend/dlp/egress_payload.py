"""Strict, OFFLINE chat payload builder for DANREXO synthetic laboratories.

This module does not authenticate callers, execute tools, send HTTP requests,
store data, or authorize the production proxy. It is not a production DLP gate.
It constructs immutable JSON bytes only from explicitly supported fields.
"""
from dataclasses import dataclass
import json
import re

from backend.dlp.pii import redact
from models.chat import ChatRequest

MAX_MESSAGES = 32
MAX_MESSAGE_CHARS = 20_000
MAX_TOTAL_CHARS = 100_000
MAX_OUTPUT_TOKENS = 4_096

_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")
_ALLOWED_ROLES = frozenset({"system", "user", "assistant"})
_DENIAL = "Synthetic outbound payload blocked"


class OutboundPayloadBlocked(ValueError):
    """Deliberately generic: never include supplied text or tokens in errors."""


@dataclass(frozen=True)
class SyntheticOutboundPayload:
    """Immutable serialized bytes plus non-sensitive counters for lab assertions."""

    json_bytes: bytes
    message_count: int
    finding_count: int


def _deny() -> None:
    raise OutboundPayloadBlocked(_DENIAL)


def build_synthetic_outbound_payload(request: ChatRequest) -> SyntheticOutboundPayload:
    """Redact and serialize an allowlisted chat request without making any IO.

    Unknown provider features are rejected rather than passed through:
    tool-role messages, streaming, arbitrary extras and oversized inputs.
    This is a laboratory component, not a substitute for authenticated
    identity, tenant policy or downstream egress enforcement.
    """
    if not isinstance(request, ChatRequest):
        _deny()
    if not _MODEL_ID.fullmatch(request.model):
        _deny()
    if request.stream or request.extra is not None:
        _deny()
    if request.max_tokens is not None and request.max_tokens > MAX_OUTPUT_TOKENS:
        _deny()
    if not 1 <= len(request.messages) <= MAX_MESSAGES:
        _deny()

    total_chars = 0
    for message in request.messages:
        if message.role not in _ALLOWED_ROLES:
            _deny()
        if len(message.content) > MAX_MESSAGE_CHARS:
            _deny()
        total_chars += len(message.content)
        if total_chars > MAX_TOTAL_CHARS:
            _deny()

    sanitized = []
    count = 0
    for message in request.messages:
        try:
            text, findings = redact(message.content)
        except Exception:
            # The regex detector's error may include raw input; never propagate it.
            raise OutboundPayloadBlocked(_DENIAL) from None
        if not isinstance(text, str) or not isinstance(findings, list):
            _deny()
        count += len(findings)
        sanitized.append({"role": message.role, "content": text})

    body: dict[str, object] = {
        "model": request.model,
        "messages": sanitized,
        "stream": False,
    }
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if request.max_tokens is not None:
        body["max_tokens"] = request.max_tokens

    try:
        immutable_json = json.dumps(
            body, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except Exception:
        raise OutboundPayloadBlocked(_DENIAL) from None

    return SyntheticOutboundPayload(
        json_bytes=immutable_json,
        message_count=len(sanitized),
        finding_count=count,
    )
