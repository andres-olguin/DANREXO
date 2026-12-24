"""Negative and positive tests for OFFLINE, never-production egress planning."""
import json

import httpx
import pytest

from backend.dlp.egress_payload import (
    MAX_MESSAGE_CHARS,
    MAX_MESSAGES,
    OutboundPayloadBlocked,
    build_synthetic_outbound_payload,
)
from models.chat import ChatMessage, ChatRequest


def make_request(text="Resumen de la reunión.", **kwargs):
    return ChatRequest(
        model="lab-test",
        messages=[ChatMessage(role="user", content=text)],
        **kwargs,
    )


def decode(plan):
    return json.loads(plan.json_bytes)


def test_masks_pii_before_serialization_and_excludes_raw_values():
    request = make_request("Correo ana@example.invalid; RUT 12.345.678-5.")
    before = request.model_dump()
    plan = build_synthetic_outbound_payload(request)
    payload = decode(plan)

    assert plan.message_count == 1
    assert plan.finding_count == 2
    assert payload["messages"] == [
        {"role": "user", "content": "Correo [[EMAIL]]; RUT [[RUT]]."}
    ]
    assert b"ana@example.invalid" not in plan.json_bytes
    assert b"12.345.678-5" not in plan.json_bytes
    assert request.model_dump() == before


def test_no_sensitive_value_leaks_from_synthetic_latin_american_phone():
    plan = build_synthetic_outbound_payload(make_request("Llama al +56 9 8765 4321"))
    assert "[[TELEFONO]]" in decode(plan)["messages"][0]["content"]
    assert b"+56 9 8765 4321" not in plan.json_bytes


def test_clean_text_preserved_and_only_allowlisted_keys_serialized():
    request = make_request(
        "Ticket cerrado correctamente.",
        temperature=0.5,
        max_tokens=128,
    )
    body = decode(build_synthetic_outbound_payload(request))
    assert body == {
        "model": "lab-test",
        "messages": [{"role": "user", "content": "Ticket cerrado correctamente."}],
        "stream": False,
        "temperature": 0.5,
        "max_tokens": 128,
    }


def test_order_and_roles_preserved_for_supported_messages():
    request = ChatRequest(
        model="lab-test",
        messages=[
            ChatMessage(role="system", content="No enviar secretos."),
            ChatMessage(role="user", content="ana@example.invalid"),
            ChatMessage(role="assistant", content="Entendido."),
        ],
    )
    plan = build_synthetic_outbound_payload(request)
    body = decode(plan)
    assert [m["role"] for m in body["messages"]] == ["system", "user", "assistant"]
    assert [m["content"] for m in body["messages"]] == [
        "No enviar secretos.",
        "[[EMAIL]]",
        "Entendido.",
    ]
    assert plan.message_count == 3
    assert plan.finding_count == 1


@pytest.mark.parametrize(
    "chat_request",
    [
        make_request(stream=True),
        make_request(extra={}),
        make_request(extra={"raw_prompt": "ana@example.invalid"}),
        make_request(max_tokens=10_000),
        ChatRequest(model="lab-test", messages=[]),
        ChatRequest(
            model="lab-test",
            messages=[ChatMessage(role="tool", content="ana@example.invalid")],
        ),
        ChatRequest(model="lab-test\nsecret", messages=[ChatMessage(role="user", content="a")]),
        ChatRequest(
            model="lab-test",
            messages=[ChatMessage(role="user", content="a")] * (MAX_MESSAGES + 1),
        ),
        make_request("a" * (MAX_MESSAGE_CHARS + 1)),
        ChatRequest(
            model="lab-test",
            messages=[ChatMessage(role="user", content="a" * MAX_MESSAGE_CHARS)] * 6,
        ),
    ],
    ids=[
        "stream",
        "empty-extras",
        "unverified-extras",
        "large-output-budget",
        "empty-messages",
        "tool-role",
        "model-injection",
        "too-many-messages",
        "single-message-too-large",
        "aggregate-too-large",
    ],
)
def test_unsupported_requests_fail_closed_without_echoing_input(chat_request):
    with pytest.raises(OutboundPayloadBlocked) as exc:
        build_synthetic_outbound_payload(chat_request)
    assert str(exc.value) == "Synthetic outbound payload blocked"
    assert "ana@example.invalid" not in str(exc.value)


def test_detector_failure_is_fail_closed_without_exception_details(monkeypatch):
    def broken_detector(text):
        raise RuntimeError("unexpected sensitive value ana@example.invalid")

    monkeypatch.setattr("backend.dlp.egress_payload.redact", broken_detector)
    with pytest.raises(OutboundPayloadBlocked) as exc:
        build_synthetic_outbound_payload(make_request("ana@example.invalid"))
    assert str(exc.value) == "Synthetic outbound payload blocked"
    assert exc.value.__cause__ is None


def test_incorrect_detector_result_is_rejected(monkeypatch):
    monkeypatch.setattr("backend.dlp.egress_payload.redact", lambda text: (text, None))
    with pytest.raises(OutboundPayloadBlocked):
        build_synthetic_outbound_payload(make_request("ana@example.invalid"))


def test_wrong_input_type_is_denied():
    with pytest.raises(OutboundPayloadBlocked):
        build_synthetic_outbound_payload({"model": "lab-test", "messages": []})


def test_mock_transport_receives_only_exact_immutable_sanitized_bytes():
    plan = build_synthetic_outbound_payload(make_request("Contacto ana@example.invalid"))
    observed = []

    def fake_provider(request):
        observed.append(request.content)
        return httpx.Response(200, json={"lab": True})

    with httpx.Client(transport=httpx.MockTransport(fake_provider)) as client:
        response = client.post(
            "https://sandbox.invalid/chat",
            content=plan.json_bytes,
            headers={"Content-Type": "application/json"},
        )

    assert response.status_code == 200
    assert len(observed) == 1
    assert observed[0] == plan.json_bytes
    assert b"ana@example.invalid" not in observed[0]
    assert b"[[EMAIL]]" in observed[0]


def test_rejected_request_never_invokes_mock_provider():
    observed = []
    with httpx.Client(
        transport=httpx.MockTransport(
            lambda request: observed.append(request) or httpx.Response(200)
        )
    ) as client:
        # No HTTP call is made, because payload preparation fails first.
        with pytest.raises(OutboundPayloadBlocked):
            plan = build_synthetic_outbound_payload(
                make_request(extra={"raw_prompt": "ana@example.invalid"})
            )
            client.post("https://sandbox.invalid/chat", content=plan.json_bytes)
    assert observed == []


def test_production_proxy_remains_disabled_despite_new_lab_builder():
    from fastapi.testclient import TestClient
    from app.main import app

    with TestClient(app) as client:
        response = client.post(
            "/proxy/v1/chat",
            json={
                "model": "lab-test",
                "messages": [{"role": "user", "content": "ana@example.invalid"}],
            },
        )
    assert response.status_code == 503
