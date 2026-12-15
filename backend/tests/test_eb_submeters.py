from datetime import date, timedelta


def test_eb_readings_submeters_and_bill_sync(api_client) -> None:
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 2,
            "shop_name": "Juice Corner",
            "shop_numbers_raw": "shop2'3",
            "agreement_date": "2026-01-01",
            "fixed_rs_licensing_fee": 15000.0,
            "revenue_share_percent": 12.0,
            "default_gst_licensing_fee": 5000.0,
            "default_maintenance": 2000.0,
        },
    )
    assert shop_resp.status_code == 201
    shop = shop_resp.json()
    shop_id = shop["id"]
    assert shop["shop_numbers"] == ["Shop 2", "Shop 3"]

    # Upsert initial main meter readings with default rate 14.5
    eb_resp = api_client.post(
        f"/api/v1/eb/{shop_id}/readings",
        json={
            "billing_month": "2026-01",
            "unit_rate": 14.5,
            "meters": [
                {
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "previous_reading": 100.0,
                    "current_reading": 200.0,
                }
            ],
        },
    )
    assert eb_resp.status_code == 200
    eb_data = eb_resp.json()
    assert eb_data["total_units"] == 100.0
    assert eb_data["total_eb_charges"] == 1450.0

    # Generate bill -> pulls 1450.0 EB charges
    gen_resp = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-01", "shop_id": shop_id},
    )
    assert gen_resp.status_code == 200
    bill = gen_resp.json()["bills"][0]
    assert bill["eb_charges"] == 1450.0
    initial_total = bill["monthly_total"]

    # Dynamically add a sub-meter with custom unit rate 16.0 (50 units * 16 = 800)
    sub_resp = api_client.post(
        f"/api/v1/eb/{shop_id}/sub-meters",
        json={
            "billing_month": "2026-01",
            "meter_name": "Sub-meter 1",
            "previous_reading": 10.0,
            "current_reading": 60.0,
            "unit_rate": 16.0,
        },
    )
    assert sub_resp.status_code == 201
    sub_data = sub_resp.json()
    assert sub_data["total_units"] == 150.0
    assert sub_data["total_eb_charges"] == 2250.0
    sub_meter_id = next(m["meter_id"] for m in sub_data["meters"] if m["meter_type"] == "sub")

    # Verify bill automatically synced EB charges +800
    bill_after_add = api_client.get(f"/api/v1/bills/{bill['id']}").json()
    assert bill_after_add["eb_charges"] == 2250.0
    assert bill_after_add["monthly_total"] == initial_total + 800.0

    # Edit sub-meter reading -> 70 current (60 units * 16 = 960; total EB = 1450 + 960 = 2410)
    patch_sub = api_client.patch(
        f"/api/v1/eb/{shop_id}/sub-meters/{sub_meter_id}",
        json={"billing_month": "2026-01", "current_reading": 70.0},
    )
    assert patch_sub.status_code == 200
    assert patch_sub.json()["total_eb_charges"] == 2410.0

    # Delete sub-meter -> reverts to 1450.0 and syncs bill
    del_sub = api_client.delete(
        f"/api/v1/eb/{shop_id}/sub-meters/{sub_meter_id}",
        params={"billing_month": "2026-01"},
    )
    assert del_sub.status_code == 200
    assert del_sub.json()["total_eb_charges"] == 1450.0
    bill_after_del = api_client.get(f"/api/v1/bills/{bill['id']}").json()
    assert bill_after_del["eb_charges"] == 1450.0
    assert bill_after_del["monthly_total"] == initial_total


def test_previous_month_carry_forward_and_zero_defaults(api_client) -> None:
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 3,
            "shop_name": "Dosa Plaza",
            "shop_numbers_raw": "Shop 5",
            "agreement_date": "2026-01-01",
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    # 1. Selecting a month with no prior or current EB data returns 0 defaults cleanly (never 404)
    empty_get = api_client.get(
        f"/api/v1/eb/{shop_id}",
        params={"billing_month": "2026-04"},
    )
    assert empty_get.status_code == 200
    empty_records = empty_get.json()
    assert len(empty_records) == 1
    assert empty_records[0]["id"] == ""
    assert empty_records[0]["meters"][0]["previous_reading"] == 0.0
    assert empty_records[0]["meters"][0]["current_reading"] == 0.0
    assert empty_records[0]["total_units"] == 0.0
    assert empty_records[0]["total_eb_charges"] == 0.0

    # All-shops endpoint for empty month also returns 0 defaults cleanly
    all_empty = api_client.get("/api/v1/eb", params={"billing_month": "2026-04"})
    assert all_empty.status_code == 200
    assert len(all_empty.json()) == 1
    assert all_empty.json()[0]["total_eb_charges"] == 0.0

    # 2. Save May (2026-05) closing reading = 1400
    may_save = api_client.post(
        f"/api/v1/eb/{shop_id}/readings",
        json={
            "billing_month": "2026-05",
            "unit_rate": 14.5,
            "meters": [
                {
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "previous_reading": 1000.0,
                    "current_reading": 1400.0,
                }
            ],
        },
    )
    assert may_save.status_code == 200
    assert may_save.json()["total_units"] == 400.0

    # 3. Fetching June (2026-06) automatically carries forward May closing reading 1400
    june_template = api_client.get(
        f"/api/v1/eb/{shop_id}",
        params={"billing_month": "2026-06"},
    )
    assert june_template.status_code == 200
    june_meter = june_template.json()[0]["meters"][0]
    assert june_meter["previous_reading"] == 1400.0
    assert june_meter["current_reading"] == 0.0
    assert june_meter["units"] == 0.0
    assert june_meter["amount"] == 0.0

    # Generate June bill before entering June reading (starts with 0 EB charges)
    gen_june = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-06", "shop_id": shop_id},
    )
    assert gen_june.status_code == 200
    june_bill_id = gen_june.json()["bills"][0]["id"]
    assert gen_june.json()["bills"][0]["eb_charges"] == 0.0

    # 4. Inline-edit June current_reading = 1800 via PATCH on template meter -> 400 units * 14.5 = 5800.0
    june_patch = api_client.patch(
        f"/api/v1/eb/{shop_id}/sub-meters/main_1",
        json={"billing_month": "2026-06", "current_reading": 1800.0},
    )
    assert june_patch.status_code == 200
    june_saved = june_patch.json()
    assert june_saved["meters"][0]["previous_reading"] == 1400.0
    assert june_saved["meters"][0]["current_reading"] == 1800.0
    assert june_saved["total_units"] == 400.0
    assert june_saved["total_eb_charges"] == 5800.0

    # Verify monthly_bills synced automatically
    synced_bill = api_client.get(f"/api/v1/bills/{june_bill_id}").json()
    assert synced_bill["eb_charges"] == 5800.0
    # gst_18=1800, rs=20000, cash=10000, maint=2000, eb=5800 -> 39600
    assert synced_bill["monthly_total"] == 39600.0

    # 5. POST /readings for July (2026-07) omitting previous_reading -> auto-carries 1800
    july_post = api_client.post(
        f"/api/v1/eb/{shop_id}/readings",
        json={
            "billing_month": "2026-07",
            "meters": [
                {
                    "meter_id": "main_1",
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "current_reading": 2000.0,
                }
            ],
        },
    )
    assert july_post.status_code == 200
    july_data = july_post.json()
    assert july_data["meters"][0]["previous_reading"] == 1800.0
    assert july_data["total_units"] == 200.0
    assert july_data["total_eb_charges"] == 2900.0


def test_eb_agreement_start_date_guard_and_month_progression(api_client) -> None:
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 4,
            "shop_name": "Kebab Nation",
            "shop_numbers_raw": "Shop 6",
            "agreement_date": "2025-04-01",
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    # Pre-agreement month (2025-03 < 2025-04) returns 0 charges & eb_active=False
    march_resp = api_client.get(
        f"/api/v1/eb/{shop_id}",
        params={"billing_month": "2025-03"},
    )
    assert march_resp.status_code == 200
    march_data = march_resp.json()[0]
    assert march_data["eb_active"] is False
    assert march_data["agreement_start_month"] == "2025-04"
    assert march_data["note"] == "Agreement starts from 2025-04"
    assert march_data["total_units"] == 0.0
    assert march_data["total_eb_charges"] == 0.0

    # Attempting to post readings before agreement start fails cleanly with 400
    bad_post = api_client.post(
        f"/api/v1/eb/{shop_id}/readings",
        json={
            "billing_month": "2025-03",
            "meters": [
                {
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "current_reading": 50.0,
                }
            ],
        },
    )
    assert bad_post.status_code == 400

    # Opening month (2025-04) starts at prev=0 -> 100 units = 1450.0
    april_post = api_client.post(
        f"/api/v1/eb/{shop_id}/readings",
        json={
            "billing_month": "2025-04",
            "meters": [
                {
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "current_reading": 100.0,
                }
            ],
        },
    )
    assert april_post.status_code == 200
    april_data = april_post.json()
    assert april_data["eb_active"] is True
    assert april_data["agreement_start_month"] == "2025-04"
    assert april_data["meters"][0]["previous_reading"] == 0.0
    assert april_data["total_units"] == 100.0
    assert april_data["total_eb_charges"] == 1450.0

    # Next month (2025-05) carries forward 100 -> entering 150 gives 50 units = 725.0
    may_patch = api_client.patch(
        f"/api/v1/eb/{shop_id}/sub-meters/main_1",
        json={"billing_month": "2025-05", "current_reading": 150.0},
    )
    assert may_patch.status_code == 200
    may_data = may_patch.json()
    assert may_data["meters"][0]["previous_reading"] == 100.0
    assert may_data["total_units"] == 50.0
    assert may_data["total_eb_charges"] == 725.0

