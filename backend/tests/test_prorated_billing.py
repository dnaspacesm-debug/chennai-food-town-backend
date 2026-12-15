from app.services.billing_service import calculate_monthly_bill_fields


def _login_headers(api_client, email: str, password: str) -> dict[str, str]:
    resp = api_client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_full_month_vs_partial_month_prorated_and_rev_share_math():
    # 1. Full month (31/31 days in Dec) keeps full base rent when rev-share is lower
    full_month = calculate_monthly_bill_fields(
        shop_name="Test Cafe",
        billing_month="2026-12",
        monthly_sales=100000.0,
        fixed_rs_licensing_fee=20000.0,
        revenue_share_percent=10.0,
    )
    assert full_month["total_days_in_month"] == 31
    assert full_month["billed_days"] == 31
    assert full_month["prorated_rent"] == 20000.0
    assert full_month["revenue_share_amount"] == 10000.0
    assert full_month["effective_rent"] == 20000.0
    assert full_month["rs_licensing_fee"] == 20000.0

    # 2. Partial month (15/31 days): pro-rated rent = round((20000/31)*15, 2) = 9677.42
    # Rev-share (10% of 80,000 = 8,000) < 9677.42 -> keeps prorated_rent
    partial_fixed = calculate_monthly_bill_fields(
        shop_name="Test Cafe",
        billing_month="2026-12",
        monthly_sales=80000.0,
        fixed_rs_licensing_fee=20000.0,
        revenue_share_percent=10.0,
        billed_days=15,
    )
    assert partial_fixed["total_days_in_month"] == 31
    assert partial_fixed["billed_days"] == 15
    assert partial_fixed["prorated_rent"] == 9677.42
    assert partial_fixed["revenue_share_amount"] == 8000.0
    assert partial_fixed["effective_rent"] == 9677.42
    assert partial_fixed["rs_licensing_fee"] == 9677.42

    # 3. Partial month (12/30 days in Nov): pro-rated rent = (30000/30)*12 = 12000.0
    # Rev-share (10% of 150,000 = 15,000) > 12000.0 -> switches to rev_share_amount
    partial_rev = calculate_monthly_bill_fields(
        shop_name="Test Cafe",
        billing_month="2026-11",
        monthly_sales=150000.0,
        fixed_rs_licensing_fee=30000.0,
        revenue_share_percent=10.0,
        billed_days=12,
    )
    assert partial_rev["total_days_in_month"] == 30
    assert partial_rev["billed_days"] == 12
    assert partial_rev["prorated_rent"] == 12000.0
    assert partial_rev["revenue_share_amount"] == 15000.0
    assert partial_rev["effective_rent"] == 15000.0
    assert partial_rev["rs_licensing_fee"] == 15000.0


def test_prorate_endpoint_persists_billed_days_and_effective_rent(api_client):
    owner_headers = _login_headers(api_client, "owner@chennaifoodtown.com", "Owner@123")

    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 10,
            "shop_name": "Prorate Bistro",
            "shop_numbers_raw": "Shop 10",
            "agreement_date": "2026-06-01",
            "advance_amount": 50000.0,
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 0.0,
            "default_maintenance": 1000.0,
        },
        headers=owner_headers,
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    gen_resp = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-12", "shop_id": shop_id},
        headers=owner_headers,
    )
    assert gen_resp.status_code == 200
    bill_id = gen_resp.json()["bills"][0]["id"]

    # Prorate to 15 days with sales 120,000 -> rev share 12,000 > prorated 9,677.42
    prorate_resp = api_client.put(
        f"/api/v1/bills/{bill_id}/prorate",
        json={"billed_days": 15, "monthly_sales": 120000.0},
        headers=owner_headers,
    )
    assert prorate_resp.status_code == 200
    data = prorate_resp.json()
    assert data["total_days_in_month"] == 31
    assert data["billed_days"] == 15
    assert data["prorated_rent"] == 9677.42
    assert data["revenue_share_amount"] == 12000.0
    assert data["effective_rent"] == 12000.0
    assert data["rs_licensing_fee"] == 12000.0
