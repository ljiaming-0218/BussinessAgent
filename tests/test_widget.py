import json
from time import monotonic, sleep

import pytest
from fastapi.testclient import TestClient
from psycopg import connect

from server.main import app
from server.widget import WidgetSite, issue_customer_assertion


STOREFRONT = "http://127.0.0.1:8001"
ORIGIN = {"Origin": STOREFRONT}
SESSIONS = "/api/v1/widget/sessions"


@pytest.fixture
def widget_client(configure_test_database, monkeypatch):
    shop = WidgetSite(shop_id="demo-shop", origins=(STOREFRONT,), customer_assertion_secret="test-fixture-" * 3)
    other_shop = {"shop_id": "demo-shop-b", "origins": [STOREFRONT]}
    monkeypatch.setenv("BUSSINESS_AGENT_WIDGET_SITES", json.dumps({
        "home": {"shop_id": shop.shop_id, "origins": list(shop.origins),
                 "customer_assertion_secret": shop.customer_assertion_secret.get_secret_value()},
        "other": other_shop,
    }))
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_TOKEN", "widget-staff-test")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_SHOP_ID", "demo-shop")
    monkeypatch.setenv("BUSSINESS_AGENT_DEMO_STAFF_ID", "widget-staff")
    with TestClient(app) as client:
        yield client, shop


def _open_session(client, site="home", payload=None):
    response = client.post(SESSIONS, params={"site_key": site}, headers=ORIGIN, json=payload or {})
    assert response.status_code == 201, response.text
    session = response.json()
    return session["conversation_id"], {"Authorization": f"Bearer {session['session_token']}"}


def _reply_text(client, path, headers):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        for message in response.json()["items"]:
            if message["direction"] == "outbound":
                return message["text"]
        sleep(0.05)
    pytest.fail("The original widget conversation did not receive a reply")


def test_embed_policy_and_bootstrap_check_storefront_origin(widget_client):
    client, _ = widget_client
    page = client.get("/widget/chat?site_key=home")
    assert page.status_code == 200
    assert page.headers["Content-Security-Policy"] == f"frame-ancestors {STOREFRONT}"
    assert "data-widget-origins" in page.text and "/static/chat.js" in page.text
    assert 'id="send-btn" type="button"' in page.text
    assert client.get("/widget/chat?site_key=missing").status_code == 404
    assert client.get("/static/widget.js").status_code == 200

    preflight = client.options(f"{SESSIONS}?site_key=home", headers={
        **ORIGIN, "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type",
    })
    assert preflight.status_code == 204 and preflight.headers["Access-Control-Allow-Origin"] == STOREFRONT
    for headers in ({}, {"Origin": "https://store.example"}):
        denied = client.post(f"{SESSIONS}?site_key=home", headers=headers, json={})
        assert denied.status_code == 403 and "Access-Control-Allow-Origin" not in denied.headers
    assert client.post(f"{SESSIONS}?site_key=home", headers=ORIGIN, json={"shop_id": "demo-shop-b"}).status_code == 422


def test_widget_credentials_cannot_access_other_sessions_and_expire(widget_client, test_database_url):
    client, _ = widget_client
    conversation_id, headers = _open_session(client)
    _, other_headers = _open_session(client)
    path = f"/api/v1/conversations/{conversation_id}/messages"
    message = {"client_message_id": "size", "text": "大号多大"}
    for unauthorized in ({}, other_headers):
        assert client.get(path, headers=unauthorized).status_code == 404
        assert client.post(path, headers=unauthorized, json=message).status_code == 404
    first = client.post(path, headers=headers, json=message)
    assert first.status_code == 201
    assert client.post(path, headers=headers, json=message).json() == first.json()
    assert "60 × 40" in _reply_text(client, path, headers)

    with connect(test_database_url) as connection:
        connection.execute("UPDATE widget_sessions SET expires_at = clock_timestamp() WHERE conversation_id = %s",
                           (conversation_id,))
    assert client.get(path, headers=headers).status_code == 401
    assert client.post(path, headers=headers, json=message).status_code == 401
    assert client.get(path).status_code == 404


def test_only_signed_customer_can_lookup_own_orders(widget_client):
    client, shop = widget_client
    proof = issue_customer_assertion("home", shop, "demo-customer")
    damaged = f"{proof[:-43]}{'A' * 43}"
    for site, assertion in (("home", damaged), ("other", proof)):
        response = client.post(f"{SESSIONS}?site_key={site}", headers=ORIGIN, json={"customer_assertion": assertion})
        assert response.status_code == 401

    scenarios = ((None, "当前会话查不到可查询的订单。"), (proof, "你的订单最新物流状态：运输中。"))
    for assertion, expected in scenarios:
        payload = {"customer_assertion": assertion} if assertion else {}
        conversation_id, headers = _open_session(client, payload=payload)
        path = f"/api/v1/conversations/{conversation_id}/messages"
        response = client.post(path, headers=headers, json={"client_message_id": "order", "text": "查物流"})
        assert response.status_code == 201
        assert _reply_text(client, path, headers) == expected


def test_widget_guest_can_receive_a_staff_reply_in_the_original_conversation(widget_client):
    client, _ = widget_client
    staff = {"Authorization": "Bearer widget-staff-test"}
    conversation_id, customer = _open_session(client)
    other_conversation_id, _ = _open_session(client, site="other")
    listed = client.get("/api/v1/desk/conversations", headers=staff).json()["items"]
    assert [item["conversation_id"] for item in listed] == [conversation_id]
    assert client.post(f"/api/v1/conversations/{other_conversation_id}/takeover", headers=staff).status_code == 404

    path = f"/api/v1/conversations/{conversation_id}"
    takeover = client.post(f"{path}/takeover", headers=staff)
    assert takeover.status_code == 200
    text = "你好，这里是人工客服。"
    sent = client.post(f"{path}/human-messages", headers=staff, json={
        "client_message_id": "staff-reply", "text": text, "reception_version": takeover.json()["reception_version"],
    })
    assert sent.status_code == 202
    assert _reply_text(client, f"{path}/messages", customer) == text
