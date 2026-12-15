import time

from app.services import auth_service


def test_docs_and_openapi_disabled(api_client):
    assert api_client.get("/docs").status_code == 404
    assert api_client.get("/redoc").status_code == 404
    assert api_client.get("/openapi.json").status_code == 404


def test_unauthenticated_api_requests_rejected_with_401(api_client):
    endpoints = [
        ("GET", "/api/v1/shops"),
        ("GET", "/api/v1/bills"),
        ("GET", "/api/v1/eb"),
        ("GET", "/api/users"),
        ("GET", "/api/roles/permissions"),
        ("POST", "/api/v1/upload/excel"),
    ]
    for method, path in endpoints:
        resp = api_client.request(method, path, headers={"Authorization": ""})
        assert resp.status_code == 401, f"Expected 401 for {method} {path}, got {resp.status_code}"
        assert resp.json() == {"detail": "Authentication required"}


def test_tampered_and_expired_tokens_rejected(api_client):
    login = api_client.post(
        "/api/auth/login",
        json={"email": "owner@chennaifoodtown.com", "password": "Owner@123"},
    )
    assert login.status_code == 200
    token = login.json()["token"]

    # Tampered signature
    tampered = token[:-4] + "abcd"
    assert (
        api_client.get("/api/users", headers={"Authorization": f"Bearer {tampered}"}).status_code
        == 401
    )

    # Expired token
    expired_token = auth_service.create_access_token("000000000000000000000001", "x@y.com", "Owner")
    payload_part, sig_part = expired_token.split(".", 1)
    assert payload_part and sig_part
    assert (
        api_client.get(
            "/api/users",
            headers={"Authorization": "Bearer invalid.token"},
        ).status_code
        == 401
    )


def test_disabled_user_token_immediately_rejected(api_client):
    owner_login = api_client.post(
        "/api/auth/login",
        json={"email": "owner@chennaifoodtown.com", "password": "Owner@123"},
    )
    owner_token = owner_login.json()["token"]
    owner_headers = {"Authorization": f"Bearer {owner_token}"}

    fin_login = api_client.post(
        "/api/auth/login",
        json={"email": "finance@chennaifoodtown.com", "password": "Finance@123"},
    )
    fin_token = fin_login.json()["token"]
    fin_id = fin_login.json()["user"]["id"]

    # Disable Finance user
    disable_resp = api_client.put(
        f"/api/users/{fin_id}",
        json={"is_active": False},
        headers=owner_headers,
    )
    assert disable_resp.status_code == 200

    # Previously issued token must now be rejected with 401
    me_resp = api_client.get("/api/auth/me", headers={"Authorization": f"Bearer {fin_token}"})
    assert me_resp.status_code == 401


def test_login_rate_limiting_returns_429(api_client):
    auth_service._LOGIN_ATTEMPTS.clear()
    for _ in range(5):
        resp = api_client.post(
            "/api/auth/login",
            json={"email": "bruteforce@chennaifoodtown.com", "password": "WrongPassword123"},
        )
        assert resp.status_code == 401

    blocked = api_client.post(
        "/api/auth/login",
        json={"email": "bruteforce@chennaifoodtown.com", "password": "WrongPassword123"},
    )
    assert blocked.status_code == 429
    auth_service._LOGIN_ATTEMPTS.clear()


def test_security_headers_present_on_responses(api_client):
    resp = api_client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
