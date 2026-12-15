from datetime import date, timedelta

from app.services.billing_service import calculate_monthly_bill_fields


def test_rs_revenue_share_higher_of_logic() -> None:
    # Sales = 1,90,000 * 10% = 19,000 <= 20,000 -> fixed 20,000 applies
    low_sales = calculate_monthly_bill_fields(
        shop_name="Cafe Alpha",
        billing_month="2026-01",
        monthly_sales=190000.0,
        fixed_rs_licensing_fee=20000.0,
        revenue_share_percent=10.0,
        gst_licensing_fee=10000.0,
        maintenance=2500.0,
        eb_charges=1500.0,
    )
    assert low_sales["revenue_share_amount"] == 19000.0
    assert low_sales["rs_licensing_fee"] == 20000.0

    # Sales = 5,00,000 * 10% = 50,000 > 20,000 -> revenue share 50,000 applies
    high_sales = calculate_monthly_bill_fields(
        shop_name="Cafe Alpha",
        billing_month="2026-01",
        monthly_sales=500000.0,
        fixed_rs_licensing_fee=20000.0,
        revenue_share_percent=10.0,
        gst_licensing_fee=10000.0,
        maintenance=2500.0,
        eb_charges=1500.0,
    )
    assert high_sales["revenue_share_amount"] == 50000.0
    assert high_sales["rs_licensing_fee"] == 50000.0


def test_full_monthly_total_and_total_balance_formula() -> None:
    result = calculate_monthly_bill_fields(
        shop_name="Spice Hub",
        billing_month="2026-01",
        monthly_sales=0.0,
        fixed_rs_licensing_fee=20021.0,
        revenue_share_percent=10.0,
        gst_licensing_fee=10000.0,
        maintenance=3000.0,
        eb_charges=1450.0,
        previous_outstandings=5000.0,
        eb_paid_online=1450.0,
        paid_acc_and_cash=20000.0,
        paid_gst=11800.0,
    )
    # gst_18_percent = 10000 * 0.18 = 1800
    # cash_amount = 20021 - 10000 = 10021
    # monthly_total = 1800 + 20021 + 10021 + 3000 + 1450 = 36292
    # total_balance = (36292 + 5000) - (1450 + 20000 + 11800) = 41292 - 33250 = 8042
    assert result["gst_18_percent"] == 1800.0
    assert result["cash_amount"] == 10021.0
    assert result["monthly_total"] == 36292.0
    assert result["total_balance"] == 8042.0
    assert result["maintenance_missing_alert"] is False
    assert result["alert_message"] is None


def test_missing_maintenance_alert_and_api_override(api_client) -> None:
    active_start = (date.today() - timedelta(days=30)).isoformat()
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Bakers Point",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": active_start,
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": None,
        },
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    # Generate Jan 2026 bill with sales = 5,00,000 -> RS = 50,000, missing maintenance alert
    gen_resp = api_client.post(
        "/api/v1/bills/generate",
        json={
            "billing_month": "2026-01",
            "shop_id": shop_id,
            "sales_by_shop": {shop_id: 500000.0},
        },
    )
    assert gen_resp.status_code == 200
    gen_data = gen_resp.json()
    assert gen_data["bills_generated"] == 1
    assert len(gen_data["alerts"]) == 1
    bill = gen_data["bills"][0]
    assert bill["rs_licensing_fee"] == 50000.0
    assert bill["maintenance_missing_alert"] is True
    assert "Maintenance amount is missing" in bill["alert_message"]

    # Patch maintenance = 3000 -> clears alert and updates monthly_total & total_balance
    patch_resp = api_client.patch(
        f"/api/v1/bills/{bill['id']}",
        json={"maintenance": 3000.0},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["maintenance"] == 3000.0
    assert patched["maintenance_missing_alert"] is False
    assert patched["alert_message"] is None
    # gst_18 = 1800, rs = 50000, cash = 40000, maint = 3000, eb = 0 -> 94800
    assert patched["monthly_total"] == 94800.0
    assert patched["total_balance"] == 94800.0

    # Generate Feb 2026 bill -> previous_outstandings auto-carries forward 94800.0
    feb_resp = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-02", "shop_id": shop_id},
    )
    assert feb_resp.status_code == 200
    feb_bill = feb_resp.json()["bills"][0]
    assert feb_bill["previous_outstandings"] == 94800.0


def test_payment_upper_bound_validations_and_clamping(api_client) -> None:
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 5,
            "shop_name": "Spice Corner",
            "shop_numbers_raw": "Shop 8",
            "agreement_date": "2026-01-01",
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    # Record EB charges = 1450.0 (100 units * 14.5) for 2026-01
    eb_resp = api_client.post(
        f"/api/v1/eb/{shop_id}/readings",
        json={
            "billing_month": "2026-01",
            "meters": [
                {
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "previous_reading": 0.0,
                    "current_reading": 100.0,
                }
            ],
        },
    )
    assert eb_resp.status_code == 200

    gen_resp = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-01", "shop_id": shop_id},
    )
    assert gen_resp.status_code == 200
    bill = gen_resp.json()["bills"][0]
    bill_id = bill["id"]
    # gst_18=1800, rs=20000, cash=10000, maint=2000, eb=1450 -> monthly_total=35250.0
    assert bill["eb_charges"] == 1450.0
    assert bill["gst_licensing_fee"] == 10000.0
    assert bill["monthly_total"] == 35250.0

    # 1. Fails with 400 if eb_paid_online > eb_charges
    bad_eb = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={"eb_paid_online": 1451.0},
    )
    assert bad_eb.status_code == 400
    assert "EB Paid Online" in bad_eb.json()["detail"]

    # 2. Fails with 400 if paid_acc_cash > monthly_total
    bad_acc = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={"paid_acc_cash": 35251.0},
    )
    assert bad_acc.status_code == 400
    assert "Paid Acc & Cash" in bad_acc.json()["detail"]

    # 3. Fails with 400 if paid_gst > gst_licensing_fee
    bad_gst = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={"paid_gst": 10001.0},
    )
    assert bad_gst.status_code == 400
    assert "Paid GST" in bad_gst.json()["detail"]

    # 4. Fails with 400 on negative payment
    neg_eb = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={"eb_paid_online": -1.0},
    )
    assert neg_eb.status_code == 400

    # 5. Succeeds at exact upper bounds: eb_paid_online == eb_charges, paid_acc_cash == monthly_total, paid_gst == gst_licensing_fee
    exact_ok = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={
            "eb_paid_online": 1450.0,
            "paid_acc_cash": 35250.0,
            "paid_gst": 10000.0,
        },
    )
    assert exact_ok.status_code == 200
    saved = exact_ok.json()
    assert saved["eb_paid_online"] == 1450.0
    assert saved["paid_acc_and_cash"] == 35250.0
    assert saved["paid_gst"] == 10000.0

    # 6. Lowering EB charges and regenerating clamps preserved eb_paid_online safely
    api_client.post(
        f"/api/v1/eb/{shop_id}/readings",
        json={
            "billing_month": "2026-01",
            "meters": [
                {
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "previous_reading": 0.0,
                    "current_reading": 50.0,
                }
            ],
        },
    )
    regen = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-01", "shop_id": shop_id},
    )
    assert regen.status_code == 200
    regen_bill = regen.json()["bills"][0]
    assert regen_bill["eb_charges"] == 725.0
    assert regen_bill["eb_paid_online"] == 725.0
    assert regen_bill["paid_acc_and_cash"] == regen_bill["monthly_total"]


def test_bills_overview_report_modes_and_validations(api_client) -> None:
    # Empty period returns has_data=False and zero totals without 404/500
    empty_rep = api_client.get(
        "/api/v1/bills/report",
        params={"mode": "monthly", "month": "2026-01"},
    )
    assert empty_rep.status_code == 200
    assert empty_rep.json()["has_data"] is False
    assert empty_rep.json()["bill_count"] == 0
    assert empty_rep.json()["total_billed"] == 0.0

    # Strict validation errors (HTTP 400)
    bad_month = api_client.get(
        "/api/v1/bills/report",
        params={"mode": "monthly", "month": "2026-13"},
    )
    assert bad_month.status_code == 400
    assert "Invalid month format" in bad_month.json()["detail"]

    bad_year = api_client.get(
        "/api/v1/bills/report",
        params={"mode": "yearly", "year": "202"},
    )
    assert bad_year.status_code == 400
    assert "Invalid year format" in bad_year.json()["detail"]

    bad_range = api_client.get(
        "/api/v1/bills/report",
        params={"mode": "range", "start_month": "2026-05", "end_month": "2026-02"},
    )
    assert bad_range.status_code == 400
    assert "Start month cannot be later than end month" in bad_range.json()["detail"]

    # Create shop + EB + two months of bills (2026-01 and 2026-02)
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Report Cafe",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": "2026-01-01",
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    api_client.post(
        f"/api/v1/eb/{shop_id}/readings",
        json={
            "billing_month": "2026-01",
            "meters": [
                {
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "previous_reading": 0.0,
                    "current_reading": 100.0,
                }
            ],
        },
    )
    jan_gen = api_client.post(
        "/api/v1/bills/generate",
        json={
            "billing_month": "2026-01",
            "shop_id": shop_id,
            "sales_by_shop": {shop_id: 100000.0},
        },
    )
    assert jan_gen.status_code == 200
    # Jan monthly_total: 1800 + 20000 + 10000 + 2000 + 1450 = 35250.0
    jan_bill_id = jan_gen.json()["bills"][0]["id"]
    api_client.patch(
        f"/api/v1/bills/{jan_bill_id}",
        json={"eb_paid_online": 1450.0},
    )

    feb_gen = api_client.post(
        "/api/v1/bills/generate",
        json={
            "billing_month": "2026-02",
            "shop_id": shop_id,
            "sales_by_shop": {shop_id: 300000.0},
        },
    )
    assert feb_gen.status_code == 200
    # Feb RS = 30000 (300000 * 10%), cash = 20000, gst18 = 1800, maint = 2000, eb = 0 -> 53800.0

    # Monthly mode
    m_rep = api_client.get(
        "/api/v1/bills/report",
        params={"mode": "monthly", "month": "2026-01"},
    )
    assert m_rep.status_code == 200
    m_data = m_rep.json()
    assert m_data["has_data"] is True
    assert m_data["bill_count"] == 1
    assert m_data["total_eb_charges"] == 1450.0
    assert m_data["total_billed"] == 35250.0
    assert m_data["total_paid"] == 1450.0
    assert m_data["rows"][0]["eb_units"] == 100.0

    # Yearly mode
    y_rep = api_client.get(
        "/api/v1/bills/report",
        params={"mode": "yearly", "year": "2026"},
    )
    assert y_rep.status_code == 200
    y_data = y_rep.json()
    assert y_data["has_data"] is True
    assert y_data["bill_count"] == 2
    assert y_data["total_sales"] == 400000.0
    assert y_data["total_rs_fee"] == 50000.0
    assert y_data["total_billed"] == 89050.0

    # Range mode
    r_rep = api_client.get(
        "/api/v1/bills/report",
        params={"mode": "range", "start_month": "2026-01", "end_month": "2026-02"},
    )
    assert r_rep.status_code == 200
    assert r_rep.json()["bill_count"] == 2
    assert r_rep.json()["total_billed"] == 89050.0

    # Filtering GET /api/v1/bills by shop_id alone returns all historical months sorted
    hist_resp = api_client.get("/api/v1/bills", params={"shop_id": shop_id})
    assert hist_resp.status_code == 200
    hist_bills = hist_resp.json()
    assert len(hist_bills) == 2
    assert [b["billing_month"] for b in hist_bills] == ["2026-01", "2026-02"]


def test_persistent_bill_undo_redo_and_branch_truncation(api_client) -> None:
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 9,
            "shop_name": "History Bakery",
            "shop_numbers_raw": "Shop 9",
            "agreement_date": "2026-01-01",
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    # 1. Initial bill creation -> can_undo=False, can_redo=False
    gen_resp = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-01", "shop_id": shop_id},
    )
    assert gen_resp.status_code == 200
    bill = gen_resp.json()["bills"][0]
    bill_id = bill["id"]
    assert bill["monthly_sales"] == 0.0
    assert bill["rs_licensing_fee"] == 20000.0
    assert bill["can_undo"] is False
    assert bill["can_redo"] is False

    # Cannot undo at step 1
    bad_undo = api_client.post(f"/api/v1/bills/{bill_id}/undo")
    assert bad_undo.status_code == 400
    assert "Nothing to undo" in bad_undo.json()["detail"]

    # 2. First edit (monthly_sales = 300,000 -> RS = 30,000)
    edit1 = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={"monthly_sales": 300000.0},
    )
    assert edit1.status_code == 200
    e1 = edit1.json()
    assert e1["rs_licensing_fee"] == 30000.0
    assert e1["can_undo"] is True
    assert e1["can_redo"] is False

    # 3. Second edit (monthly_sales = 500,000 -> RS = 50,000)
    edit2 = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={"monthly_sales": 500000.0},
    )
    assert edit2.status_code == 200
    e2 = edit2.json()
    assert e2["rs_licensing_fee"] == 50000.0
    assert e2["can_undo"] is True
    assert e2["can_redo"] is False

    hist = api_client.get(f"/api/v1/bills/{bill_id}/history").json()
    assert hist == {
        "can_undo": True,
        "can_redo": False,
        "current_step": 3,
        "total_steps": 3,
    }

    # 4. First undo -> restores first edit (300,000 sales / 30,000 RS), can_undo=True, can_redo=True
    undo1 = api_client.post(f"/api/v1/bills/{bill_id}/undo")
    assert undo1.status_code == 200
    u1 = undo1.json()
    assert u1["monthly_sales"] == 300000.0
    assert u1["rs_licensing_fee"] == 30000.0
    assert u1["can_undo"] is True
    assert u1["can_redo"] is True

    # 5. Second undo -> restores original bill (0 sales / 20,000 RS), can_undo=False, can_redo=True
    undo2 = api_client.post(f"/api/v1/bills/{bill_id}/undo")
    assert undo2.status_code == 200
    u2 = undo2.json()
    assert u2["monthly_sales"] == 0.0
    assert u2["rs_licensing_fee"] == 20000.0
    assert u2["can_undo"] is False
    assert u2["can_redo"] is True

    # Verify GET /api/v1/bills persists exact flags (simulating page refresh)
    fetched = api_client.get(f"/api/v1/bills/{bill_id}").json()
    assert fetched["monthly_sales"] == 0.0
    assert fetched["can_undo"] is False
    assert fetched["can_redo"] is True

    # 6. Redo moves forward again to first edit (300,000 sales / 30,000 RS)
    redo1 = api_client.post(f"/api/v1/bills/{bill_id}/redo")
    assert redo1.status_code == 200
    r1 = redo1.json()
    assert r1["monthly_sales"] == 300000.0
    assert r1["rs_licensing_fee"] == 30000.0
    assert r1["can_undo"] is True
    assert r1["can_redo"] is True

    # 7. New edit after undo clears forward redo branch (can_redo=False)
    edit_branch = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={"monthly_sales": 400000.0},
    )
    assert edit_branch.status_code == 200
    eb = edit_branch.json()
    assert eb["rs_licensing_fee"] == 40000.0
    assert eb["can_undo"] is True
    assert eb["can_redo"] is False

    bad_redo = api_client.post(f"/api/v1/bills/{bill_id}/redo")
    assert bad_redo.status_code == 400
    assert "Nothing to redo" in bad_redo.json()["detail"]


def test_undo_redo_all_nine_ledger_fields_and_legacy_seed(api_client, fake_db) -> None:
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 12,
            "shop_name": "Ledger Grill",
            "shop_numbers_raw": "Shop 12",
            "agreement_date": "2026-01-01",
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    gen_resp = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-01", "shop_id": shop_id},
    )
    bill_id = gen_resp.json()["bills"][0]["id"]

    # Simulate legacy bill without any bill_revisions document
    fake_db["bill_revisions"]._docs.clear()

    patch_resp = api_client.patch(
        f"/api/v1/bills/{bill_id}",
        json={
            "monthly_sales": 250000.0,
            "rs_licensing_fee": 28000.0,
            "gst_licensing_fee": 12000.0,
            "maintenance": 3500.0,
            "eb_charges": 2000.0,
            "previous_outstandings": 1500.0,
            "eb_paid_online": 1000.0,
            "paid_acc_and_cash": 15000.0,
            "paid_gst": 6000.0,
        },
    )
    assert patch_resp.status_code == 200
    edited = patch_resp.json()
    assert edited["can_undo"] is True
    assert edited["can_redo"] is False
    assert edited["current_step"] == 2
    assert edited["total_steps"] == 2
    assert edited["rs_licensing_fee"] == 28000.0
    assert edited["gst_18_percent"] == 2160.0
    assert edited["cash_amount"] == 16000.0

    # Undo restores original pre-edit values across all 9 fields
    undone = api_client.post(f"/api/v1/bills/{bill_id}/undo").json()
    assert undone["can_undo"] is False
    assert undone["can_redo"] is True
    assert undone["current_step"] == 1
    assert undone["monthly_sales"] == 0.0
    assert undone["rs_licensing_fee"] == 20000.0
    assert undone["gst_licensing_fee"] == 10000.0
    assert undone["maintenance"] == 2000.0
    assert undone["eb_charges"] == 0.0
    assert undone["previous_outstandings"] == 0.0
    assert undone["eb_paid_online"] == 0.0
    assert undone["paid_acc_and_cash"] == 0.0
    assert undone["paid_gst"] == 0.0

    # Redo restores all 9 edited fields
    redone = api_client.post(f"/api/v1/bills/{bill_id}/redo").json()
    assert redone["can_undo"] is True
    assert redone["can_redo"] is False
    assert redone["current_step"] == 2
    assert redone["rs_licensing_fee"] == 28000.0
    assert redone["paid_acc_and_cash"] == 15000.0
    assert redone["paid_gst"] == 6000.0


def test_monthly_statement_html_template_structure() -> None:
    from app.services.email_service import (
        build_monthly_statement_html,
        format_statement_month_label,
    )

    assert format_statement_month_label("2026-11") == "NOV'26"
    assert format_statement_month_label("2026-12") == "DEC'26"

    html_out = build_monthly_statement_html(
        "Beef Outlet",
        "2026-11",
        {
            "gst_licensing_fee": 10000.0,
            "rs_licensing_fee": 20000.0,
            "maintenance": 2000.0,
            "eb_charges": 4415.0,
            "monthly_total": 38215.0,
            "previous_outstandings": 1500.0,
            "total_balance": 39715.0,
        },
    )
    assert "#B7D59C" in html_out
    assert "NOV&#x27;26" in html_out
    assert "Beef Outlet" in html_out
    assert "GST Licensing Fee" in html_out
    assert "GST(18%)" in html_out
    assert "1,800" in html_out
    assert "MG &amp; Licensing Fee" in html_out
    assert "Maintenance" in html_out
    assert "EB Charges" in html_out
    assert "Monthly Total" in html_out
    assert "#DC2626" in html_out
    assert "Outstanding" in html_out
    assert "1,500" in html_out
    assert "#FDE68A" in html_out
    assert "TOTAL" in html_out
    assert "39,715" in html_out


def test_send_bill_emails_endpoint_mocks_smtp_and_skips_missing_email(
    api_client, monkeypatch
) -> None:
    from unittest.mock import MagicMock, patch
    from app.config.settings import get_settings

    monkeypatch.setattr(get_settings(), "SMTP_APP_PASSWORD", "abcd1234efgh5678")

    s1 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Oh my Cakes",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": "2026-06-01",
            "email_id": "ohmycakes@gmail.com",
            "fixed_rs_licensing_fee": 20000.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    ).json()
    s2 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 2,
            "shop_name": "No Email Stall",
            "shop_numbers_raw": "Shop 2",
            "agreement_date": "2026-06-01",
            "fixed_rs_licensing_fee": 15000.0,
            "default_gst_licensing_fee": 5000.0,
            "default_maintenance": 1000.0,
        },
    ).json()

    api_client.post("/api/v1/bills/generate", json={"billing_month": "2026-11"})

    mock_smtp_instance = MagicMock()
    mock_smtp_cls = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = mock_smtp_instance

    with patch("app.services.email_service.smtplib.SMTP", mock_smtp_cls):
        resp = api_client.post(
            "/api/v1/bills/send-emails",
            json={
                "billing_month": "2026-11",
                "shop_ids": [s1["id"], s2["id"]],
            },
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["sent_count"] == 1
    assert data["sent_to"] == ["Oh my Cakes <ohmycakes@gmail.com>"]
    assert len(data["skipped_shops"]) == 1
    assert "No Email Stall" in data["skipped_shops"][0]
    assert data["failed_shops"] == []
    mock_smtp_instance.starttls.assert_called_once()
    mock_smtp_instance.login.assert_called_once_with(
        "dna.space.sm@gmail.com", "abcd1234efgh5678"
    )
    mock_smtp_instance.sendmail.assert_called_once()
    sender_arg, recipients_arg, _ = mock_smtp_instance.sendmail.call_args[0]
    assert sender_arg == "dna.space.sm@gmail.com"
    assert recipients_arg == ["ohmycakes@gmail.com"]


def test_send_bill_emails_template_type_gst_vs_invoice(api_client, monkeypatch) -> None:
    from unittest.mock import MagicMock, patch
    from app.config.settings import get_settings

    monkeypatch.setattr(get_settings(), "SMTP_APP_PASSWORD", "abcd1234efgh5678")

    s1 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 107,
            "shop_name": "Bubble Bliss",
            "shop_numbers_raw": "Shop 14",
            "agreement_date": "2026-06-01",
            "email_id": "bubble@example.com",
            "gst_number": "33AMVPJ0368B2Z5",
            "fixed_rs_licensing_fee": 20000.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    ).json()

    api_client.post("/api/v1/bills/generate", json={"billing_month": "2026-11"})

    mock_smtp = MagicMock()
    mock_smtp_cls = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = mock_smtp

    with patch("app.services.email_service.smtplib.SMTP", mock_smtp_cls):
        # 1. template_type = "invoice" -> attaches PDF
        resp_inv = api_client.post(
            "/api/v1/bills/send-emails",
            json={
                "billing_month": "2026-11",
                "shop_ids": [s1["id"]],
                "template_type": "invoice",
            },
        )
        assert resp_inv.status_code == 200
        assert resp_inv.json()["template_type"] == "invoice"
        assert resp_inv.json()["sent_count"] == 1
        raw_inv_msg = mock_smtp.sendmail.call_args[0][2]
        assert "application/pdf" in raw_inv_msg
        from datetime import datetime
        from zoneinfo import ZoneInfo
        today_slug = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d-%m-%y")
        assert f"Invoice_108-Bubble-Bliss-{today_slug}.pdf" in raw_inv_msg

        # 2. template_type = "gst" -> sends green-header HTML table
        resp_gst = api_client.post(
            "/api/v1/bills/send-emails",
            json={
                "billing_month": "2026-11",
                "shop_ids": [s1["id"]],
                "template_type": "gst",
            },
        )
        assert resp_gst.status_code == 200
        assert resp_gst.json()["template_type"] == "gst"
        assert resp_gst.json()["sent_count"] == 1
        raw_gst_msg = mock_smtp.sendmail.call_args[0][2]
        assert "Monthly Billing Statement" in raw_gst_msg
        import email
        parsed_gst = email.message_from_string(raw_gst_msg)
        html_payload = parsed_gst.get_payload()[1].get_payload(decode=True).decode("utf-8")
        assert "#B7D59C" in html_payload


def _extract_reportlab_stream_text(pdf_bytes: bytes) -> str:
    import base64
    import re
    import zlib

    streams = re.findall(rb"stream\r?\n(.*?)endstream", pdf_bytes, re.DOTALL)
    assert len(streams) >= 1
    parts: list[str] = []
    for raw_stream in streams:
        try:
            decoded = zlib.decompress(base64.a85decode(raw_stream.strip(), adobe=True))
            parts.append(decoded.decode("latin-1", errors="ignore"))
        except Exception:
            continue
    return "\n".join(parts)


def test_gst_tax_invoice_pdf_respects_empty_vs_valid_gstin_and_dates() -> None:
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    from app.services.invoice_pdf_service import generate_gst_tax_invoice_pdf

    today_ist = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    due_ist = today_ist + timedelta(days=17)
    today_slug = today_ist.strftime("%d-%m-%y")

    bill = {"gst_licensing_fee": 10000.0}

    # 1. Empty gst_number -> no customer GSTIN/PAN inserted
    pdf_empty, fname_empty = generate_gst_tax_invoice_pdf(
        {"shop_name": "Plain Stall", "gst_number": ""},
        bill,
        "2026-12",
        invoice_no=108,
    )
    assert fname_empty == f"Invoice_108-Plain-Stall-{today_slug}.pdf"
    assert pdf_empty.startswith(b"%PDF")
    text_empty = _extract_reportlab_stream_text(pdf_empty)
    assert "33CFLPR8977P1Z5" in text_empty
    assert today_ist.strftime("%d-%b-%Y") in text_empty
    assert due_ist.strftime("%d-%b-%Y") in text_empty
    assert "33AMVPJ0368B2Z5" not in text_empty

    # 2. Valid gst_number -> exact GSTIN and PAN appear
    pdf_valid, fname_valid = generate_gst_tax_invoice_pdf(
        {"shop_name": "Bubble Bliss", "gst_number": "33AMVPJ0368B2Z5"},
        bill,
        "2026-12",
        invoice_no=109,
    )
    assert fname_valid == f"Invoice_109-Bubble-Bliss-{today_slug}.pdf"
    text_valid = _extract_reportlab_stream_text(pdf_valid)
    assert "33AMVPJ0368B2Z5" in text_valid
    assert "AMVPJ0368B" in text_valid
    assert "KOTAK MAHINDRA BANK" in text_valid


def test_daily_invoice_numbering_increments_and_records_audit_fields(
    api_client, fake_db, monkeypatch
) -> None:
    from unittest.mock import MagicMock, patch
    from app.config.settings import get_settings

    monkeypatch.setattr(get_settings(), "SMTP_APP_PASSWORD", "abcd1234efgh5678")

    s1 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Oh my Cakes",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": "2026-06-01",
            "email_id": "cakes@example.com",
            "fixed_rs_licensing_fee": 20000.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    ).json()
    api_client.post("/api/v1/bills/generate", json={"billing_month": "2026-12"})

    mock_smtp = MagicMock()
    mock_smtp_cls = MagicMock()
    mock_smtp_cls.return_value.__enter__.return_value = mock_smtp

    with patch("app.services.email_service.smtplib.SMTP", mock_smtp_cls):
        r1 = api_client.post(
            "/api/v1/bills/send-emails",
            json={
                "billing_month": "2026-12",
                "shop_ids": [s1["id"]],
                "template_type": "invoice",
            },
        )
        assert r1.status_code == 200
        bill_after_1 = fake_db["monthly_bills"].find_one({"shop_id": s1["id"]})
        assert bill_after_1["last_invoice_no"] == 108
        assert bill_after_1["last_invoice_date"] is not None

        r2 = api_client.post(
            "/api/v1/bills/send-emails",
            json={
                "billing_month": "2026-12",
                "shop_ids": [s1["id"]],
                "template_type": "invoice",
            },
        )
        assert r2.status_code == 200
        bill_after_2 = fake_db["monthly_bills"].find_one({"shop_id": s1["id"]})
        assert bill_after_2["last_invoice_no"] == 109

