"""Synthetic, no-network tenant binding tests; not an authentication audit."""
from dataclasses import FrozenInstanceError
import json

import httpx
import pytest

from backend.dlp.lab_tenant_policy import (
    LabAuthorizationDenied,
    LabTenantAuthorizer,
    LabTenantPolicy,
    hash_lab_token,
)
from models.chat import ChatMessage, ChatRequest


TOKEN_A = "synthetic-lab-token-tenant-a-not-production"
TOKEN_B = "synthetic-lab-token-tenant-b-not-production"


def policy(
    tenant="tenant-a",
    token=TOKEN_A,
    models=frozenset({"lab-test"}),
    **kwargs,
):
    return LabTenantPolicy(
        tenant_id=tenant,
        token_sha256=hash_lab_token(token),
        allowed_models=models,
        **kwargs,
    )


def authorizer(**kwargs):
    return LabTenantAuthorizer([policy(**kwargs)])


def chat(text="Ticket ficticio #42", model="lab-test", max_tokens=128, **kwargs):
    return ChatRequest(
        model=model,
        messages=[ChatMessage(role="user", content=text)],
        max_tokens=max_tokens,
        **kwargs,
    )


def build(svc, token=TOKEN_A, tenant="tenant-a", chat_request=None):
    return svc.prepare(
        chat_request if chat_request is not None else chat(),
        lab_token=token,
        tenant_hint=tenant,
    )


def deny(svc, token=TOKEN_A, tenant="tenant-a", chat_request=None):
    with pytest.raises(LabAuthorizationDenied) as exc:
        build(svc, token=token, tenant=tenant, chat_request=chat_request)
    assert str(exc.value) == "Laboratory egress authorization denied"
    assert TOKEN_A not in str(exc.value)
    assert TOKEN_B not in str(exc.value)
    assert "ana@example.invalid" not in str(exc.value)


def test_valid_tenant_token_and_model_produces_sanitized_bytes():
    svc = authorizer()
    original = chat("Contactar ana@example.invalid")
    before = original.model_dump()
    output = build(svc, chat_request=original)
    payload = json.loads(output.json_bytes)

    assert payload["messages"] == [
        {"role": "user", "content": "Contactar [[EMAIL]]"}
    ]
    assert output.tenant_id == "tenant-a"
    assert output.policy_revision == "lab-v1"
    assert output.finding_count == 1
    assert output.message_count == 1
    assert original.model_dump() == before
    assert TOKEN_A.encode() not in output.json_bytes
    assert b"ana@example.invalid" not in output.json_bytes
    assert b"tenant-a" not in output.json_bytes


def test_two_tenants_are_bound_to_distinct_credentials_and_models():
    svc = LabTenantAuthorizer([
        policy(),
        policy("tenant-b", TOKEN_B, frozenset({"model-b"}), max_tokens=300),
    ])
    assert build(svc, chat_request=chat("uno")).tenant_id == "tenant-a"
    assert build(
        svc, token=TOKEN_B, tenant="tenant-b", chat_request=chat("dos", model="model-b")
    ).tenant_id == "tenant-b"
    deny(svc, token=TOKEN_A, tenant="tenant-b", chat_request=chat("otro"))
    deny(svc, token=TOKEN_B, tenant="tenant-a", chat_request=chat("otro", model="model-b"))
    deny(svc, token=TOKEN_A, tenant="tenant-a", chat_request=chat("otro", model="model-b"))


@pytest.mark.parametrize(
    "bad_token",
    [None, "", "short", "invalid token with spaces 123456", "ñ" * 25, "x" * 513,
     "synthetic-lab-token-unknown-not-valid"],
    ids=["missing", "empty", "short", "spaces", "unicode", "oversized", "unknown"],
)
def test_bad_credentials_fail_closed(bad_token):
    deny(authorizer(), token=bad_token)


@pytest.mark.parametrize(
    "bad_hint", [None, "", "tenant-b", "Tenant-A", "tenant-a\n", " tenant-a"],
    ids=["missing", "empty", "cross-tenant", "case-change", "newline", "space"],
)
def test_untrusted_tenant_hint_cannot_change_token_binding(bad_hint):
    deny(authorizer(), tenant=bad_hint)


def test_disabled_policy_rejects_even_valid_credential():
    deny(authorizer(enabled=False))


def test_policy_can_enforce_lower_output_budget():
    svc = authorizer(max_tokens=64)
    assert build(svc, chat_request=chat(max_tokens=64)).tenant_id == "tenant-a"
    deny(svc, chat_request=chat(max_tokens=65))
    deny(svc, chat_request=chat(max_tokens=None))


def test_policy_can_reject_detected_pii_instead_of_masking():
    svc = authorizer(block_detected_pii=True)
    deny(svc, chat_request=chat("Correo ana@example.invalid"))
    clean = build(svc, chat_request=chat("Texto sin datos personales"))
    assert clean.finding_count == 0


def test_unknown_or_unallowed_model_denied_before_builder():
    svc = authorizer()
    deny(svc, chat_request=chat(model="other-model"))
    deny(svc, chat_request=chat(model="lab-Test"))


@pytest.mark.parametrize(
    "chat_request",
    [
        chat(extra={}),
        chat(stream=True),
        ChatRequest(
            model="lab-test",
            max_tokens=64,
            messages=[ChatMessage(role="tool", content="ana@example.invalid")],
        ),
    ],
    ids=["extra", "stream", "tool"],
)
def test_underlying_allowlist_still_rejects_unknown_features(chat_request):
    deny(authorizer(), chat_request=chat_request)


def test_detector_failure_is_denied_with_generic_error(monkeypatch):
    def broken(_):
        raise RuntimeError("SECRET_INPUT_ana@example.invalid")

    monkeypatch.setattr("backend.dlp.egress_payload.redact", broken)
    deny(authorizer(), chat_request=chat("ana@example.invalid"))


def test_wrong_request_type_denied():
    deny(authorizer(), chat_request={"model": "lab-test"})


def test_allowed_plan_can_be_sent_to_in_memory_transport_without_raw_value():
    svc = authorizer()
    observed = []

    def in_memory_upstream(req):
        observed.append(req.content)
        return httpx.Response(200, json={"received": True})

    with httpx.Client(
        transport=httpx.MockTransport(in_memory_upstream), trust_env=False
    ) as client:
        outbound = build(svc, chat_request=chat("Correo ana@example.invalid"))
        reply = client.post(
            "https://sandbox.invalid/chat",
            content=outbound.json_bytes,
            headers={"Content-Type": "application/json"},
        )
    assert reply.status_code == 200
    assert len(observed) == 1
    assert observed[0] == outbound.json_bytes
    assert b"[[EMAIL]]" in observed[0]
    assert b"ana@example.invalid" not in observed[0]


def test_rejected_request_causes_zero_in_memory_network_calls():
    svc = authorizer()
    observed = []

    def in_memory_upstream(req):
        observed.append(req)
        return httpx.Response(200)

    with httpx.Client(transport=httpx.MockTransport(in_memory_upstream)) as client:
        with pytest.raises(LabAuthorizationDenied):
            outbound = svc.prepare(
                chat("ana@example.invalid"),
                lab_token=TOKEN_A,
                tenant_hint="tenant-b",
            )
            client.post("https://sandbox.invalid", content=outbound.json_bytes)
    assert observed == []


def test_policy_and_bound_output_are_frozen_and_token_is_hidden_in_repr():
    rule = policy()
    assert rule.token_sha256 not in repr(rule)
    with pytest.raises(FrozenInstanceError):
        rule.enabled = False
    plan = build(authorizer())
    with pytest.raises(FrozenInstanceError):
        plan.tenant_id = "tenant-b"


@pytest.mark.parametrize(
    "rules",
    [
        [],
        [policy(), policy(tenant="tenant-b")],  # Same credential digest.
        [policy(), policy(token=TOKEN_B)],      # Same tenant.
        [policy(tenant="x")],
        [policy(models=frozenset())],
        [policy(models={"lab-test"})],
        [policy(models=frozenset({"bad\nmodel"}))],
        [policy(max_tokens=0)],
        [policy(max_tokens=5000)],
        [policy(max_tokens=True)],
        [policy(revision="!bad")],
        [policy(enabled="false")],
        [policy(block_detected_pii=1)],
        [LabTenantPolicy(
            tenant_id="tenant-a",
            token_sha256="not-a-digest",
            allowed_models=frozenset({"lab-test"}),
        )],
    ],
    ids=[
        "empty", "duplicate-credential", "duplicate-tenant", "bad-tenant",
        "missing-models", "mutable-models", "bad-model", "zero-budget",
        "oversized-budget", "boolean-budget", "bad-revision", "invalid-enabled",
        "invalid-pii-switch", "invalid-digest",
    ],
)
def test_untrusted_or_ambiguous_policy_configuration_rejected(rules):
    with pytest.raises(ValueError, match="Invalid laboratory tenant policy"):
        LabTenantAuthorizer(rules)


def test_public_proxy_remains_fail_closed_even_with_lab_credential():
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        response = client.post(
            "/proxy/v1/chat",
            json=chat("ana@example.invalid").model_dump(),
            headers={"Authorization": "Bearer " + TOKEN_A, "X-Tenant": "tenant-a"},
        )
    assert response.status_code == 503
