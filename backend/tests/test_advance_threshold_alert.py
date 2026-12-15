from unittest.mock import MagicMock

from app.services import email_service


def _login_headers(api_client, email: str, password: str) -> dict[str, str]:
    resp = api_client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_advance_50_alert_sends_once_and_filters_by_role(api_client, monkeypatch):
    owner_headers = _login_headers(api_client, "owner@chennaifoodtown.com", "Owner@123")
    mgr_headers = _login_headers(api_client, "manager@chennaifoodtown.com", "Manager@123")
    fin_headers = _login_headers(api_client, "finance@chennaifoodtown.com", "Finance@123")
    sm_headers = _login_headers(api_client, "storemanager@chennaifoodtown.com", "StoreMgr@123")

    monkeypatch.setattr(
        email_service,
        "get_settings",
        lambda: MagicMock(
            SMTP_HOST="smtp.gmail.com",
            SMTP_PORT=587,
            SMTP_SENDER_EMAIL="dna.space.sm@gmail.com",
            SMTP_APP_PASSWORD="test-app-password",
        ),
    )

    sent_calls: list[tuple[str, list[str], str]] = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=20):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def ehlo(self):
            pass

        def starttls(self):
            pass

        def login(self, user, pw):
            pass

        def sendmail(self, sender, recipients, msg_str):
            sent_calls.append((sender, recipients, msg_str))

    monkeypatch.setattr(email_service.smtplib, "SMTP", FakeSMTP)

    # Create a shop with 20,000 Security Advance and 25,000 fixed RS fee (> 50% of 20,000 = 10,000)
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Advance Test Cafe",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": "2025-01-01",
            "email_id": "owner-adv@example.com",
            "advance_amount": 20000.0,
            "fixed_rs_licensing_fee": 25000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 0.0,
            "default_maintenance": 0.0,
        },
        headers=owner_headers,
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    # First generation triggers 1 automatic SMTP email
    gen1 = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-12", "shop_id": shop_id},
        headers=owner_headers,
    )
    assert gen1.status_code == 200
    assert len(sent_calls) == 1
    assert sent_calls[0][1] == ["owner-adv@example.com"]
    assert "Exceeds 50% of Security Advance" in sent_calls[0][2]

    # Re-running generation in the same month must NOT send duplicate email
    gen2 = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-12", "shop_id": shop_id},
        headers=owner_headers,
    )
    assert gen2.status_code == 200
    assert len(sent_calls) == 1

    # Owner and Manager see exceeds_50_percent_advance = True
    for headers in (owner_headers, mgr_headers):
        bills = api_client.get("/api/v1/bills?billing_month=2026-12", headers=headers).json()
        assert len(bills) == 1
        assert bills[0]["exceeds_50_percent_advance"] is True
        assert bills[0]["advance_50_threshold"] == 10000.0
        assert bills[0]["advance_50_alert_sent"] is True

        shops = api_client.get("/api/v1/shops?billing_month=2026-12", headers=headers).json()
        assert shops[0]["exceeds_50_percent_advance"] is True

    # Finance Team and Store Manager must NOT see alert flags
    for headers in (fin_headers, sm_headers):
        bills = api_client.get("/api/v1/bills?billing_month=2026-12", headers=headers).json()
        assert len(bills) == 1
        assert bills[0]["exceeds_50_percent_advance"] is False
        assert bills[0]["advance_50_threshold"] == 0.0
        assert bills[0]["advance_50_alert_sent"] is False

        shops = api_client.get("/api/v1/shops?billing_month=2026-12", headers=headers).json()
        assert shops[0]["exceeds_50_percent_advance"] is False

    # Finance Team (upload == 'view') and Store Manager (upload == 'none') get 403 on upload history
    assert api_client.get("/api/v1/upload/history", headers=fin_headers).status_code == 403
    assert api_client.get("/api/v1/upload/history", headers=sm_headers).status_code == 403
