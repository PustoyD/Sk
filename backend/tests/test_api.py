import pytest
from fastapi.testclient import TestClient

from app import create_app

from conftest import FakeProvider, decision, make_registry, node, observation

AUTH = {"Authorization": "Bearer secret-token"}


@pytest.fixture
def client_and_provider(settings):
    gem = FakeProvider("gemini", [decision("tap", node_id=5)])
    return TestClient(create_app(settings, make_registry(settings, gem))), gem


def test_health_is_public_and_hides_secrets(client_and_provider):
    client, _ = client_and_provider
    body = client.get("/health").json()
    assert body["providers"]["gemini"]["configured"] is True and body["providers"]["claude"]["configured"] is False
    assert "secret-token" not in client.get("/health").text


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "secret-token"}])
def test_agent_endpoints_require_token(client_and_provider, headers):
    client, _ = client_and_provider
    assert client.post("/v1/sessions", json={"task": "x"}, headers=headers).status_code == 401


def test_backend_without_configured_token_refuses_everything(settings):
    import dataclasses
    s = dataclasses.replace(settings, api_token=None)
    client = TestClient(create_app(s, make_registry(s, FakeProvider("gemini", []))))
    assert client.post("/v1/sessions", json={"task": "x"}, headers=AUTH).status_code == 503


def test_session_roundtrip_over_http(client_and_provider):
    client, _ = client_and_provider
    created = client.post("/v1/sessions", json={"task": "нажми Wi-Fi", "provider": "auto"}, headers=AUTH).json()
    sid = created["session_id"]
    step = client.post(f"/v1/sessions/{sid}/step", headers=AUTH,
                       json={"observation": observation([node(5, "Wi-Fi")])}).json()
    assert step["status"] == "proposal" and step["action"]["kind"] == "tap" and step["action"]["requires_confirmation"]
    # без результата предыдущего действия — конфликт
    assert client.post(f"/v1/sessions/{sid}/step", headers=AUTH, json={}).status_code == 409
    assert client.delete(f"/v1/sessions/{sid}", headers=AUTH).json() == {"cancelled": True}
    assert client.post(f"/v1/sessions/{sid}/step", headers=AUTH, json={}).status_code == 404


def test_unconfigured_provider_is_503(client_and_provider):
    client, _ = client_and_provider
    assert client.post("/v1/sessions", json={"task": "x", "provider": "openai"}, headers=AUTH).status_code == 503


def test_legacy_plan_endpoint_still_works(client_and_provider):
    client, _ = client_and_provider
    body = client.post("/plan", json={"task": "открой настройки", "device": "android"}, headers=AUTH).json()
    assert body["status"] == "proposal" and body["actions"][0]["kind"] == "open_settings"


def test_invalid_payload_is_422(client_and_provider):
    client, _ = client_and_provider
    assert client.post("/v1/sessions", json={"task": ""}, headers=AUTH).status_code == 422
